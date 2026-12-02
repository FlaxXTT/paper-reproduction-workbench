import AppKit
import SwiftUI
import UniformTypeIdentifiers

struct Check: Decodable, Identifiable {
    let id: String
    let actual: Double?
    let expected: Double
    let tolerance: Double
    let passed: Bool
    let source: String?
    let reported: Double?
}

struct Report: Decodable {
    struct Action: Decodable {
        let location: String
        let finding: String
        let action: String
    }
    struct Assertion: Decodable, Identifiable {
        let id: String
        let passed: Bool
        let requirement: String
    }
    struct Retest: Decodable, Identifiable {
        let id: String
        let finding: String
        let passed: Bool
    }
    struct Comparison: Decodable {
        let checks: [Check]
        let method: String?
        let assertions: [String: Assertion]?
    }
    struct CIStop: Decodable {
        let cause: String?
        let next_check: String?
    }
    let ci_stop: CIStop?
    struct Review: Decodable {
        let approved: Bool?
        let feedback: [String]
        let retests: [Retest]?
    }
    struct Round: Decodable, Identifiable {
        let round: Int
        let comparison: Comparison
        let review: Review
        let adversarial_actions: [Action]?
        var id: Int { round }
        var passed: Bool { review.approved == true && comparison.checks.allSatisfy(\.passed) }
    }
    let status: String
    let mode: String?
    let round: Int
    let comparison: Comparison
    let review: Review
    let rounds: [Round]?
    let verified_claims: [String]?
    let adversarial_actions: [Action]?
    let execution_visibility: String?
}

struct EngineEvent: Decodable {
    let kind: String
    let text: String?
    let path: String?
    let round: Int?
    let report: Report?
    let node: String?
    let trace: Trace?
}

struct Trace: Decodable, Identifiable {
    let event: String
    let round: Int
    let status: Int?
    let target: String?
    let stdout: String
    let stderr: String
    let id = UUID()

    private enum CodingKeys: String, CodingKey { case event, round, status, target, stdout, stderr }
}

@MainActor
final class Reproduction: ObservableObject {
    @Published private(set) var materials: [URL] = []
    @Published private(set) var acceptancePlan: URL?
    @Published private(set) var maskPreview: String?
    @Published private(set) var running = false
    @Published private(set) var activity: [String] = []
    @Published private(set) var result: Report?
    @Published private(set) var error: String?
    @Published private(set) var directory: URL?
    @Published private(set) var currentNode: String?
    @Published private(set) var visitedNodes: Set<String> = []
    @Published private(set) var traces: [String: [Trace]] = [:]
    private var process: Process?

    private let project = WorkspaceStudio.project

    private static let mainExtensions = ["md", "markdown", "tex", "latex"]
    private static let materialExtensions = mainExtensions + ["bib", "csv", "tsv", "txt", "png", "jpg", "jpeg", "webp"]

    var primary: URL? {
        materials.first { ["md", "markdown"].contains($0.pathExtension.lowercased()) }
            ?? materials.first { ["tex", "latex"].contains($0.pathExtension.lowercased()) }
    }

    func chooseMaterials() {
        guard !running else { return }
        let panel = NSOpenPanel()
        panel.title = "添加论文材料"
        panel.message = "选择 Markdown 或 LaTeX 正文，可多选图表、引文和其他附件。"
        panel.allowsMultipleSelection = true
        panel.allowedContentTypes = Self.materialExtensions.compactMap { UTType(filenameExtension: $0) }
        if panel.runModal() == .OK { addMaterials(panel.urls) }
    }

    @discardableResult
    func addMaterials(_ urls: [URL]) -> Bool {
        guard !running, !urls.isEmpty else { return false }
        guard urls.allSatisfy({ $0.isFileURL && Self.materialExtensions.contains($0.pathExtension.lowercased()) }) else {
            error = "仅支持 Markdown、LaTeX、参考文献、表格和 PNG/JPEG/WebP 图片。"
            return false
        }
        let additions = urls.filter { !materials.contains($0) }
        guard materials.count + additions.count <= 32,
              Set((materials + additions).map { $0.lastPathComponent.lowercased() }).count == materials.count + additions.count else {
            error = "一次最多添加 32 个文件；同名材料请先改名。"
            return false
        }
        materials.append(contentsOf: additions)
        maskPreview = nil
        return true
    }

    func removeMaterial(_ url: URL) {
        if !running {
            materials.removeAll { $0 == url }
            maskPreview = nil
        }
    }

    func chooseAcceptancePlan() {
        guard !running else { return }
        let panel = NSOpenPanel()
        panel.title = "选择独立验收计划"
        panel.allowedContentTypes = [.json]
        if panel.runModal() == .OK {
            acceptancePlan = panel.url
            maskPreview = nil
        }
    }

    func previewMask() async {
        guard let paper = primary, let plan = acceptancePlan else { return }
        let executable = WorkspaceStudio.python
        let script = project.appendingPathComponent("desktop_engine.py")
        let options = [script.path, "--preview-mask", paper.path, "--acceptance-plan", plan.path]
        let message = await Task.detached(priority: .userInitiated) {
            let process = Process()
            let output = Pipe()
            process.executableURL = executable
            process.arguments = options
            process.standardOutput = output
            process.standardError = FileHandle.nullDevice
            do {
                try process.run()
                let data = output.fileHandleForReading.readDataToEndOfFile()
                process.waitUntilExit()
                return (try? JSONDecoder().decode(EngineEvent.self, from: data))?.text ?? "无法生成盲态材料预览。"
            } catch {
                return error.localizedDescription
            }
        }.value
        if primary == paper && acceptancePlan == plan { maskPreview = message }
    }

    func openConfig() {
        let folder = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".config/paper-reproduction", isDirectory: true)
        let file = folder.appendingPathComponent("config.json")
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            if !FileManager.default.fileExists(atPath: file.path) {
                let template = """
                {
                  "PAPER_ENABLE_LIVE": "1",
                  "PAPER_MODEL_BASE_URL": "",
                  "PAPER_MODEL_API_KEY": "",
                  "PAPER_MODEL": "",
                  "PAPER_SEARCH_MODEL": "",
                  "PAPER_SKEPTIC_MODEL": "gpt-6.2-astra",
                  "PAPER_TRIAGE_MODEL": "gpt-6.2-sol",
                  "PAPER_RUNNER_URL": "",
                  "PAPER_VERIFIER_URL": ""
                }

                """
                let created = FileManager.default.createFile(
                    atPath: file.path, contents: Data(template.utf8),
                    attributes: [.posixPermissions: 0o600]
                )
                guard created else { throw CocoaError(.fileWriteUnknown) }
            }
            NSWorkspace.shared.open(file)
        } catch {
            self.error = "无法打开配置文件：\(error.localizedDescription)"
        }
    }

    func revealResult() {
        guard let directory else { return }
        NSWorkspace.shared.open(directory)
    }

    func run(demo: Bool, workspace: Data, extensions: Bool) {
        guard !running else { return }
        let engine = project.appendingPathComponent("desktop_engine.py")
        let python = WorkspaceStudio.python
        let task = Process()
        task.executableURL = python
        task.currentDirectoryURL = project
        task.arguments = ["-u", engine.path, "--workspace-stdin"]
        if extensions { task.arguments?.append("--extensions") }
        if !demo {
            guard primary != nil, let acceptancePlan else { return }
            task.arguments?.append(contentsOf: ["--acceptance-plan", acceptancePlan.path])
            task.arguments?.append(contentsOf: ["--materials"] + materials.map(\.path))
        }
        let output = Pipe()
        let input = Pipe()
        task.standardOutput = output
        task.standardError = output
        task.standardInput = input

        result = nil
        directory = nil
        error = nil
        currentNode = nil
        visitedNodes = []
        traces = [:]
        activity = [demo ? "正在启动 n8n 合成演示…" : "正在启动 n8n 论文复现…"]
        do {
            try task.run()
        } catch {
            self.error = "无法启动复现引擎：\(error.localizedDescription)"
            return
        }
        process = task
        running = true
        let reader = output.fileHandleForReading
        DispatchQueue.global(qos: .userInitiated).async {
            try? input.fileHandleForWriting.write(contentsOf: workspace)
            try? input.fileHandleForWriting.close()
        }
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            var pending = Data()
            var diagnostic: String?
            let decoder = JSONDecoder()
            while true {
                let chunk = reader.availableData
                if chunk.isEmpty { break }
                pending.append(chunk)
                while let newline = pending.firstIndex(of: 10) {
                    let line = Data(pending[..<newline])
                    pending.removeSubrange(...newline)
                    if let event = try? decoder.decode(EngineEvent.self, from: line) {
                        DispatchQueue.main.async { self?.receive(event) }
                    } else if let lineText = String(data: line, encoding: .utf8), !lineText.isEmpty {
                        diagnostic = String(lineText.prefix(500))
                    }
                }
            }
            task.waitUntilExit()
            let lastDiagnostic = diagnostic
            DispatchQueue.main.async {
                guard let self else { return }
                self.running = false
                self.process = nil
                if self.result == nil && self.error == nil {
                    self.error = lastDiagnostic ?? "复现引擎已结束，没有返回报告。"
                }
            }
        }
    }

    private func receive(_ event: EngineEvent) {
        if let node = event.node {
            currentNode = node
            visitedNodes.insert(node)
        }
        if event.kind == "started", let path = event.path {
            directory = URL(fileURLWithPath: path, isDirectory: true)
            activity.append("已归档论文，正在准备 n8n 工作流")
        } else if event.kind == "progress", let text = event.text {
            let label = event.round.map { "第 \($0) 轮 · " } ?? ""
            activity.append(label + text)
        } else if event.kind == "complete" {
            result = event.report
        } else if event.kind == "error" {
            error = event.text
        } else if let node = event.node, let trace = event.trace {
            traces[node, default: []].append(trace)
        }
    }
}

struct MaterialPickerView: View {
    @ObservedObject var model: Reproduction
    @State private var showMask = false

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            Text("论文材料").font(.headline)
            Text("正文：Markdown（.md、.markdown）或 LaTeX（.tex、.latex）。可附 .bib、CSV/TSV、文本和 PNG/JPEG/WebP。")
                .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            Button { model.chooseMaterials() } label: { Label("添加文件…", systemImage: "plus") }
                .disabled(model.running)
            if model.materials.isEmpty {
                Text("也可将文件拖到这里").font(.caption).foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, alignment: .leading).padding(6)
            }
            ForEach(model.materials, id: \.self) { file in
                HStack(spacing: 5) {
                    Image(systemName: file == model.primary ? "doc.text.fill" : "paperclip")
                        .foregroundStyle(.secondary)
                    Text(file.lastPathComponent).lineLimit(1).truncationMode(.middle)
                    if file == model.primary {
                        Text("主文档").font(.caption2).foregroundStyle(.secondary)
                    }
                    Spacer(minLength: 0)
                    Button { model.removeMaterial(file) } label: { Image(systemName: "xmark.circle") }
                        .buttonStyle(.plain).help("移除此文件").disabled(model.running)
                }.font(.caption)
            }
            if !model.materials.isEmpty && model.primary == nil {
                Text("还缺一份 Markdown 或 LaTeX 正文。").font(.caption).foregroundStyle(.orange)
            }
            Divider()
            Text("独立验收计划").font(.headline)
            Text(model.acceptancePlan?.lastPathComponent ?? "真实运行需要锁定论文出处、数据划分、指标及容差的 JSON。")
                .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            Button("选择验收计划…") { model.chooseAcceptancePlan() }.disabled(model.running)
            Button("预览发送给复现模型的方法材料…") {
                showMask = true
                Task { await model.previewMask() }
            }.disabled(model.running || model.primary == nil || model.acceptancePlan == nil)
        }
        .dropDestination(for: URL.self) { urls, _ in model.addMaterials(urls) }
        .sheet(isPresented: $showMask) {
            VStack(alignment: .leading, spacing: 12) {
                Text("盲态方法材料").font(.headline)
                Text("仅显示复现方将收到的论文文本。原始摘要、结果、附图及预期指标不会附带发送。")
                    .font(.callout).foregroundStyle(.secondary)
                ScrollView {
                    Text(model.maskPreview ?? "正在生成…").font(.system(.callout, design: .monospaced))
                        .textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                }
                Button("关闭") { showMask = false }.keyboardShortcut(.defaultAction)
            }.padding(20).frame(width: 680, height: 440)
        }
    }
}

struct RunReportView: View {
    @ObservedObject var model: Reproduction

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if let error = model.error {
                Label(error, systemImage: "exclamationmark.triangle.fill")
                    .foregroundStyle(.red).textSelection(.enabled)
            } else if model.running {
                ProgressView(model.activity.last ?? "正在执行").controlSize(.small)
            } else if model.result == nil {
                Text("运行后在此查看各轮结论、指标与证据。")
                    .foregroundStyle(.secondary).font(.callout)
            }
            if let report = model.result {
                let success = report.status == "passed"
                if report.mode == "demo" {
                    Label("合成演示", systemImage: "flask")
                        .font(.caption).foregroundStyle(.secondary)
                }
                if report.execution_visibility == "methods_only" {
                    Label("首轮与重跑仅见方法；归档后揭盲", systemImage: "eye.slash")
                        .font(.caption).foregroundStyle(.secondary)
                }
                let verdict = report.mode == "live" && report.verified_claims?.isEmpty == false
                    ? "所列主张通过" : "通过"
                Label(success ? "\(verdict) · 第 \(report.round) 轮" : "待人工复核 · 第 \(report.round) 轮",
                      systemImage: success ? "checkmark.seal" : "exclamationmark.circle")
                    .font(.headline).foregroundStyle(success ? Color.green : Color.orange)
                if let stop = report.ci_stop {
                    Text("连续两轮 CI 失败，已停止自动重试。").font(.headline)
                    Text(stop.cause ?? "诊断未返回可用结果，请查看报告中的失败断言。")
                    if let next = stop.next_check { Text(next) }
                }
                checks(report.comparison, review: report.review)
                adversarialActions(report.adversarial_actions)
                if let earlier = report.rounds?.filter({ $0.round < report.round }), !earlier.isEmpty {
                    Divider()
                    ForEach(earlier) { round in
                        DisclosureGroup("第 \(round.round) 轮 · \(round.passed ? "通过" : "未通过")") {
                            checks(round.comparison, review: round.review).padding(.top, 5)
                            adversarialActions(round.adversarial_actions)
                        }
                    }
                }
            }
            if let directory = model.directory {
                Divider()
                Button("打开证据目录") { model.revealResult() }
                if model.result != nil {
                    if FileManager.default.fileExists(atPath: directory.appendingPathComponent("report.html").path) {
                        Button("打开图表对照 HTML") { NSWorkspace.shared.open(directory.appendingPathComponent("report.html")) }
                    }
                    Button("打开 report.json") { NSWorkspace.shared.open(directory.appendingPathComponent("report.json")) }
                }
                if !model.traces.isEmpty {
                    Button("查看扩展日志") {
                        NSWorkspace.shared.activateFileViewerSelecting([directory.appendingPathComponent("extensions/events.jsonl")])
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func checks(_ comparison: Report.Comparison, review: Report.Review) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            ForEach(comparison.checks) { check in
                let actual = check.actual?.formatted() ?? "缺失"
                Label("\(check.id)：\(actual) / 目标 \(check.expected.formatted())（容差 \(check.tolerance.formatted())）",
                      systemImage: check.passed ? "checkmark.circle" : "xmark.circle")
                if let source = check.source { Text(source).font(.caption).foregroundStyle(.secondary) }
                if let reported = check.reported, reported != check.actual {
                    Text("执行器上报：\(reported.formatted())").font(.caption).foregroundStyle(.secondary)
                }
            }
            if let assertions = comparison.assertions {
                let failed = assertions.values.filter { !$0.passed }.sorted { $0.id < $1.id }
                if !failed.isEmpty {
                    DisclosureGroup("未通过的验收断言（\(failed.count)）") {
                        ForEach(failed) { Label($0.requirement, systemImage: "xmark.circle") }
                    }
                }
            }
            if let retests = review.retests, !retests.isEmpty {
                DisclosureGroup("上轮问题复验（\(retests.filter(\.passed).count)/\(retests.count)）") {
                    ForEach(retests) { Label($0.finding, systemImage: $0.passed ? "checkmark.circle" : "xmark.circle") }
                }
            }
            ForEach(Array(review.feedback.enumerated()), id: \.offset) { _, feedback in
                Text(feedback).textSelection(.enabled)
            }
        }.font(.callout)
    }

    @ViewBuilder
    private func adversarialActions(_ items: [Report.Action]?) -> some View {
        if let items, !items.isEmpty {
            DisclosureGroup("对抗审阅保留项（\(items.count)）") {
                ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                    LabeledContent(item.location, value: item.finding + "\n" + item.action)
                        .font(.callout).textSelection(.enabled)
                }
            }
        }
    }
}

@main
struct PaperReproductionApp: App {
    var body: some Scene {
        WindowGroup("论文复现工作台") {
            StudioView()
        }
        .defaultSize(width: 1380, height: 810)
    }
}
