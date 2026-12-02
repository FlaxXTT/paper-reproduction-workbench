import AppKit
import SwiftUI
import UniformTypeIdentifiers

struct StageDefinition: Decodable, Identifiable {
    let id: String
    let title: String
    let group: String
    let icon: String
    let detail: String
    let ports: [String]
    let prompts: [String]

    var color: Color {
        switch group {
        case "准备": .blue
        case "复现与审计": .teal
        case "终审": .purple
        case "判断": .orange
        case "扩展": .pink
        default: .green
        }
    }
}

struct StudioNode: Codable, Identifiable, Equatable {
    let id: String
    let stage: String
    var name: String
    var x: Int
    var y: Int
    var delay = 2
    var enabled = true
    var config = ""
    var script = ""
    var targets: [String] = []

    var attachment: Bool { stage == "skill" || stage == "hook" }
    var extensionNode: Bool { attachment || stage == "mcp" }
}

struct StudioLink: Codable, Identifiable, Hashable {
    let source: String
    let port: Int
    let target: String
    var id: String { "\(source):\(port)" }
}

struct StudioGroup: Codable, Identifiable, Equatable {
    let id: String
    var name: String
    var nodes: [String]
}

struct StudioWorkspace: Codable, Equatable {
    var version = 1
    var nodes: [StudioNode] = []
    var links: [StudioLink] = []
    var prompts: [String: String] = [:]
    var groups: [StudioGroup]? = []
    var agent_routes: [String: AgentRoute]? = nil
}

struct AgentRoute: Codable, Equatable {
    var provider = "api"
    var model = ""
}

struct GraphClipboard: Codable {
    let nodes: [StudioNode]
    let links: [StudioLink]
}

struct PromptDefinition: Decodable {
    let title: String
    let group: String
    let context: String
    let text: String
    let schema: String?
}

private struct StudioResponse: Decodable {
    let workspace: StudioWorkspace
    let defaults: StudioWorkspace
    let stages: [StageDefinition]
    let prompts: [String: PromptDefinition]
    let starters: [String: String]
    let path: String
    let text: String?
}

private struct WorkspaceResponse: Decodable { let workspace: StudioWorkspace }
private struct HookPreview: Decodable {
    let bindings: [String: [String: [String]]]
    let errors: [String: String]
}
private struct CommandError: LocalizedError {
    var message: String
    var errorDescription: String? { message }
}

@MainActor
final class WorkspaceStudio: ObservableObject {
    @Published var workspace = StudioWorkspace() {
        didSet {
            guard ready, !restoring, workspace != oldValue else { return }
            undoStack.append(oldValue)
            if undoStack.count > 80 { undoStack.removeFirst() }
            redoStack.removeAll()
        }
    }
    @Published var selected: String?
    @Published var selection: Set<String> = []
    @Published var selectedLink: String?
    @Published var prompt = "goals"
    @Published var stages: [StageDefinition] = []
    @Published var definitions: [String: PromptDefinition] = [:]
    @Published var message: String?
    @Published var busy = false
    @Published var saved = StudioWorkspace()
    @Published var mcpTools: String?
    @Published var listedMCP: String?
    @Published private var hookPreview: HookPreview?
    @Published private(set) var undoStack: [StudioWorkspace] = []
    @Published private(set) var redoStack: [StudioWorkspace] = []
    private var restoring = false
    private var defaults = StudioWorkspace()
    private var starters: [String: String] = [:]
    private var storage: URL?

    static let project = if let path = Bundle.main.object(forInfoDictionaryKey: "PaperReproductionProject") as? String {
        URL(fileURLWithPath: path, isDirectory: true)
    } else {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Desktop/Essaycheck/n8n-paper-reproduction", isDirectory: true)
    }

    static let python = if let path = Bundle.main.object(forInfoDictionaryKey: "PaperReproductionPython") as? String {
        URL(fileURLWithPath: path)
    } else {
        FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".local/bin/python3")
    }

    var ready: Bool { storage != nil }
    var edited: Bool { workspace != saved }
    var byStage: [String: StageDefinition] { Dictionary(uniqueKeysWithValues: stages.map { ($0.id, $0) }) }
    var hookBindings: [String: [String: [String]]] { hookPreview?.bindings ?? [:] }
    var hookErrors: [String: String] { hookPreview?.errors ?? [:] }
    var hookPreviewKey: [String] {
        workspace.nodes.map { node in
            if node.stage == "hook" || node.stage == "mcp" {
                return "\(node.id)\n\(node.enabled)\n\(node.targets.joined(separator: ","))\n\(node.config)"
            }
            return node.id
        }
    }

    func load() async {
        guard !ready, !busy else { return }
        busy = true
        defer { busy = false }
        do {
            let data = try await Self.engine("--studio")
            let payload = try JSONDecoder().decode(StudioResponse.self, from: data)
            replace(with: payload.workspace)
            saved = payload.workspace
            defaults = payload.defaults
            stages = payload.stages
            definitions = payload.prompts
            starters = payload.starters
            storage = URL(fileURLWithPath: payload.path)
            message = payload.text
        } catch {
            message = error.localizedDescription
        }
    }

    func snapshot() throws -> Data {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        return try encoder.encode(workspace)
    }

    func replace(with workspace: StudioWorkspace) {
        self.workspace = workspace
        select([])
        mcpTools = nil
        listedMCP = nil
    }

    func reset() { replace(with: defaults) }

    func select(_ ids: Set<String>, primary: String? = nil) {
        selection = ids
        selected = primary.flatMap { ids.contains($0) ? $0 : nil } ?? workspace.nodes.first { ids.contains($0.id) }?.id
        selectedLink = nil
    }

    func selectWire(_ link: StudioLink) {
        select([])
        selectedLink = link.id
    }

    func undo() {
        guard let old = undoStack.popLast() else { return }
        redoStack.append(workspace)
        restore(old)
    }

    func redo() {
        guard let newer = redoStack.popLast() else { return }
        undoStack.append(workspace)
        restore(newer)
    }

    private func restore(_ value: StudioWorkspace) {
        restoring = true
        workspace = value
        restoring = false
        select(selection.intersection(value.nodes.map(\.id)), primary: selected)
    }

    func add(_ stage: StageDefinition, at position: CGPoint? = nil,
             connection: GraphEndpoint? = nil) {
        guard workspace.nodes.count < 60 else {
            message = "画布最多支持 60 个节点。"
            return
        }
        let offset = workspace.nodes.filter { $0.stage == stage.id }.count
        var title = stage.title
        var suffix = 2
        let names = Set(workspace.nodes.map(\.name))
        while names.contains(title) {
            title = "\(stage.title) \(suffix)"
            suffix += 1
        }
        let attachment = stage.id == "hook" || stage.id == "skill"
        let bottom = attachment || stage.id == "mcp"
        var node = StudioNode(
            id: UUID().uuidString, stage: stage.id, name: title,
            x: bottom ? 40 + (workspace.nodes.filter(\.extensionNode).count % 6) * 220 : 40 + offset * 18,
            y: bottom ? 710 + 112 * (workspace.nodes.filter(\.extensionNode).count / 6) : 710 + offset * 22
        )
        node.config = starters[stage.id] ?? ""
        if stage.id == "hook" { node.script = starters["script"] ?? "" }
        if stage.id == "skill" { node.targets = ["goals"] }
        if stage.id == "mcp" { node.enabled = false }
        if let position {
            node.x = Int(position.x.rounded()).clamped(to: 0...4000)
            node.y = Int(position.y.rounded()).clamped(to: 0...4000)
        }
        var edit = workspace
        edit.nodes.append(node)
        if let connection {
            let wire: StudioLink
            switch connection {
            case let .output(source, port, downstream):
                wire = StudioLink(source: source, port: port, target: node.id)
                if let downstream, !stage.ports.isEmpty {
                    edit.links.append(StudioLink(source: node.id, port: 0, target: downstream))
                }
            case let .input(target): wire = StudioLink(source: node.id, port: 0, target: target)
            }
            edit.links.removeAll { $0.id == wire.id }
            edit.links.append(wire)
        }
        workspace = edit
        select([node.id])
    }

    func remove(_ id: String) {
        removeNodes([id])
    }

    func deleteSelection() {
        if let wire = selectedLink {
            workspace.links.removeAll { $0.id == wire }
            selectedLink = nil
        } else {
            removeNodes(selection)
        }
    }

    private func removeNodes(_ ids: Set<String>) {
        let removed = ids.subtracting(workspace.nodes.filter { $0.stage == "start" }.map(\.id))
        guard !removed.isEmpty else { return }
        var edit = workspace
        edit.nodes.removeAll { removed.contains($0.id) }
        edit.links.removeAll { removed.contains($0.source) || removed.contains($0.target) }
        for index in edit.nodes.indices where edit.nodes[index].stage == "hook" {
            let hadTargets = !edit.nodes[index].targets.isEmpty
            edit.nodes[index].targets.removeAll { removed.contains($0) }
            if hadTargets && edit.nodes[index].targets.isEmpty {
                edit.nodes[index].enabled = false
            }
        }
        edit.groups = edit.groups?.compactMap { group in
            var remaining = group
            remaining.nodes.removeAll { removed.contains($0) }
            return remaining.nodes.isEmpty ? nil : remaining
        }
        workspace = edit
        select(selection.subtracting(removed))
    }

    func connect(source: String, port: Int, target: String?, replacing: StudioLink? = nil) {
        let current = workspace.links.first { $0.source == source && $0.port == port }
        let removesOtherWire = replacing.map { $0.id != "\(source):\(port)" } ?? false
        guard current?.target != target || removesOtherWire else { return }
        var edit = workspace
        edit.links.removeAll { $0.id == replacing?.id || ($0.source == source && $0.port == port) }
        if let target {
            edit.links.append(StudioLink(source: source, port: port, target: target))
        }
        workspace = edit
    }

    func move(_ positions: [String: CGPoint]) {
        var edit = workspace
        for index in edit.nodes.indices {
            if let position = positions[edit.nodes[index].id] {
                edit.nodes[index].x = Int(position.x.rounded()).clamped(to: 0...4000)
                edit.nodes[index].y = Int(position.y.rounded()).clamped(to: 0...4000)
            }
        }
        workspace = edit
    }

    func copySelection() -> GraphClipboard? {
        let nodes = workspace.nodes.filter { selection.contains($0.id) && $0.stage != "start" }
        guard !nodes.isEmpty else { return nil }
        let ids = Set(nodes.map(\.id))
        return GraphClipboard(nodes: nodes, links: workspace.links.filter { ids.contains($0.source) && ids.contains($0.target) })
    }

    func paste(_ fragment: GraphClipboard, at position: CGPoint) {
        guard !fragment.nodes.isEmpty, workspace.nodes.count + fragment.nodes.count <= 60,
              workspace.links.count + fragment.links.count <= 120 else {
            message = "粘贴会超过画布容量。"
            return
        }
        let definitions = byStage
        let nodes = fragment.nodes
        guard Set(nodes.map(\.id)).count == nodes.count, nodes.allSatisfy({
            $0.stage != "start" && definitions[$0.stage] != nil && (0...4000).contains($0.x) &&
                (0...4000).contains($0.y) && (1...30).contains($0.delay) &&
                !$0.name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
                $0.name.count <= 80 && $0.config.count <= 48_000 && $0.script.count <= 48_000
        }) else { message = "剪贴板中的节点格式无效。"; return }

        let original = Dictionary(uniqueKeysWithValues: nodes.map { ($0.id, $0) })
        var usedPorts = Set<String>()
        guard fragment.links.allSatisfy({ link in
            guard let source = original[link.source], let target = original[link.target],
                  let ports = definitions[source.stage]?.ports else { return false }
            return link.source != link.target && !target.attachment && ports.indices.contains(link.port)
                && usedPorts.insert(link.id).inserted
        }) else { message = "剪贴板中的连线格式无效。"; return }

        let remapped = original.mapValues { _ in UUID().uuidString }
        let minX = nodes.map(\.x).min()!, maxX = nodes.map(\.x).max()!
        let minY = nodes.map(\.y).min()!, maxY = nodes.map(\.y).max()!
        let offsetX = (Int(position.x.rounded()) - minX).clamped(to: -minX...(4000 - maxX))
        let offsetY = (Int(position.y.rounded()) - minY).clamped(to: -minY...(4000 - maxY))
        var names = Set(workspace.nodes.map(\.name))
        var edit = workspace
        for node in nodes {
            let base = String(node.name.prefix(68))
            var name = base
            var counter = 2
            while names.contains(name) { name = "\(base) \(counter)"; counter += 1 }
            names.insert(name)
            var targets = node.targets
            if node.stage == "hook" { targets = targets.compactMap { remapped[$0] } }
            let enabled = node.enabled && !(node.stage == "hook" && !node.targets.isEmpty && targets.isEmpty)
            edit.nodes.append(StudioNode(id: remapped[node.id]!, stage: node.stage, name: name,
                                         x: node.x + offsetX, y: node.y + offsetY, delay: node.delay, enabled: enabled,
                                         config: node.config, script: node.script, targets: targets))
        }
        edit.links += fragment.links.map { StudioLink(source: remapped[$0.source]!, port: $0.port, target: remapped[$0.target]!) }
        workspace = edit
        select(Set(remapped.values))
    }

    func groupSelection() {
        guard !selection.isEmpty else { return }
        let previous = workspace.groups ?? []
        var groups = previous.compactMap { group -> StudioGroup? in
            var remaining = group
            remaining.nodes.removeAll { selection.contains($0) }
            return remaining.nodes.isEmpty ? nil : remaining
        }
        guard groups.count < 20 else { message = "工作区最多支持 20 个分组。"; return }
        let names = Set(groups.map(\.name))
        var number = 1
        while names.contains("分组 \(number)") { number += 1 }
        groups.append(StudioGroup(id: UUID().uuidString, name: "分组 \(number)",
                                  nodes: workspace.nodes.map(\.id).filter { selection.contains($0) }))
        workspace.groups = groups
    }

    func editGroup(_ id: String, title: String?) {
        guard var groups = workspace.groups, let index = groups.firstIndex(where: { $0.id == id }) else { return }
        if let title {
            let name = title.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !name.isEmpty else { return }
            groups[index].name = String(name.prefix(50))
        } else {
            groups.remove(at: index)
        }
        workspace.groups = groups
    }

    func save() async {
        guard let storage else { return }
        let current = workspace
        await command {
            _ = try await Self.engine("--validate", data: try snapshot())
            try FileManager.default.createDirectory(
                at: storage.deletingLastPathComponent(), withIntermediateDirectories: true,
                attributes: [.posixPermissions: 0o700]
            )
            let encoder = JSONEncoder()
            encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
            try encoder.encode(current).write(to: storage, options: .atomic)
            try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: storage.path)
            saved = current
            message = "已保存本机工作区。"
        }
    }

    func importWorkspace() async {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.json]
        guard panel.runModal() == .OK, let url = panel.url else { return }
        await command {
            let input = try readFile(url, limit: 512 * 1024)
            let data = try await Self.engine("--validate", data: input)
            replace(with: try JSONDecoder().decode(WorkspaceResponse.self, from: data).workspace)
            message = "已载入工作区。确认扩展的脚本和服务后再启用执行。"
        }
    }

    func export(asN8n: Bool) async {
        if asN8n && (workspace.nodes.contains(where: \.attachment) || workspace.prompts != defaults.prompts) {
            let alert = NSAlert()
            alert.messageText = "导出独立 n8n 节点图？"
            alert.informativeText = "独立 n8n JSON 只包含流程节点与执行连线。请另导出完整工作区 JSON，以保留提示词、Skill 和 Hook。"
            alert.addButton(withTitle: "导出节点图")
            alert.addButton(withTitle: "取消")
            guard alert.runModal() == .alertFirstButtonReturn else { return }
        }
        let panel = NSSavePanel()
        panel.allowedContentTypes = [.json]
        panel.nameFieldStringValue = asN8n ? "paper-reproduction.n8n.json" : "paper-reproduction.workspace.json"
        guard panel.runModal() == .OK, let url = panel.url else { return }
        await command {
            let workspaceData = try snapshot()
            let content: Data
            if asN8n {
                let response = try await Self.engine("--export-n8n", data: workspaceData)
                guard let body = try JSONSerialization.jsonObject(with: response) as? [String: Any],
                      let graph = body["workflow"] else {
                    throw CommandError(message: "没有收到可导出的 n8n 工作流。")
                }
                content = try JSONSerialization.data(withJSONObject: graph, options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes])
            } else {
                _ = try await Self.engine("--validate", data: workspaceData)
                content = workspaceData
            }
            try content.write(to: url, options: .atomic)
            message = asN8n ? "已导出 n8n 节点图。" : "已导出连线、提示词和扩展源码。"
        }
    }

    func importText(into id: String, script: Bool = false, folder: Bool = false) {
        let panel = NSOpenPanel()
        panel.canChooseFiles = !folder
        panel.canChooseDirectories = folder
        guard panel.runModal() == .OK, var url = panel.url else { return }
        if folder { url.appendPathComponent("SKILL.md") }
        _ = importText(url, into: id, script: script)
    }

    @discardableResult
    func importText(_ url: URL, into id: String, script: Bool = false) -> Bool {
        guard url.isFileURL else { return false }
        do {
            let data = try readFile(url, limit: 48_000)
            guard let text = String(data: data, encoding: .utf8),
                  let index = workspace.nodes.firstIndex(where: { $0.id == id }) else {
                throw CommandError(message: "文件必须为 UTF-8 文本。")
            }
            if script { workspace.nodes[index].script = text }
            else { workspace.nodes[index].config = text }
            if workspace.nodes[index].stage == "mcp" { mcpTools = nil }
            message = "已载入 \(url.lastPathComponent)。"
            return true
        } catch {
            message = error.localizedDescription
            return false
        }
    }

    func listTools(_ node: StudioNode) async {
        let warning = NSAlert()
        warning.messageText = "连接 MCP 并读取工具列表？"
        warning.informativeText = "此操作会启动节点配置的本机进程或连接远端服务。"
        warning.addButton(withTitle: "连接")
        warning.addButton(withTitle: "取消")
        guard warning.runModal() == .alertFirstButtonReturn else { return }
        await command {
            let data = try await Self.engine("--list-mcp", rawInput: Data(node.config.utf8))
            let result = try JSONSerialization.jsonObject(with: data) as? [String: Any]
            let tools = result?["tools"] as? [[String: Any]] ?? []
            let formatted = try JSONSerialization.data(
                withJSONObject: tools, options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
            )
            mcpTools = String(decoding: formatted, as: UTF8.self)
            listedMCP = node.id
            message = "MCP 返回 \(tools.count) 个工具。"
        }
    }

    func previewHooks() async {
        guard workspace.nodes.contains(where: { $0.stage == "hook" && $0.enabled }) else {
            hookPreview = nil
            return
        }
        do {
            try await Task.sleep(for: .milliseconds(260))
            let data = try await Self.engine("--preview-hooks", data: try snapshot())
            let result = try JSONDecoder().decode(HookPreview.self, from: data)
            guard !Task.isCancelled else { return }
            hookPreview = result
        } catch {
            guard !Task.isCancelled else { return }
            hookPreview = nil
        }
    }

    func promptPreview(_ role: String, phase: String) async throws -> String {
        let data = try await Self.engine("--preview-prompt", data: try snapshot(),
                                         options: [role, "--prompt-phase", phase])
        let event = try JSONDecoder().decode(EngineEvent.self, from: data)
        return event.text ?? ""
    }

    private func command(_ action: () async throws -> Void) async {
        guard !busy else { return }
        busy = true
        defer { busy = false }
        do { try await action() }
        catch { message = error.localizedDescription }
    }

    private func readFile(_ url: URL, limit: Int) throws -> Data {
        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }
        let data = try handle.read(upToCount: limit + 1) ?? Data()
        guard data.count <= limit else { throw CommandError(message: "文件大小超出限制。") }
        return data
    }

    private static func engine(_ argument: String, data: Data? = nil, rawInput: Data? = nil,
                               options: [String] = []) async throws -> Data {
        let script = project.appendingPathComponent("desktop_engine.py")
        let python = Self.python
        return try await Task.detached(priority: .userInitiated) {
            let process = Process()
            let output = Pipe()
            let input = Pipe()
            process.executableURL = python
            process.arguments = [script.path, argument] + options + (data == nil ? [] : ["--workspace-stdin"])
            process.standardOutput = output
            process.standardError = output
            process.standardInput = input
            try process.run()
            let body = data ?? rawInput ?? Data()
            DispatchQueue.global().async {
                try? input.fileHandleForWriting.write(contentsOf: body)
                try? input.fileHandleForWriting.close()
            }
            let result = output.fileHandleForReading.readDataToEndOfFile()
            process.waitUntilExit()
            if process.terminationStatus != 0 {
                if let event = try? JSONDecoder().decode(EngineEvent.self, from: result), let text = event.text {
                    throw CommandError(message: text)
                }
                throw CommandError(message: String(String(decoding: result, as: UTF8.self).suffix(700)))
            }
            return result
        }.value
    }
}

struct StudioView: View {
    @StateObject private var studio = WorkspaceStudio()
    @StateObject private var run = Reproduction()
    @StateObject private var navigation = GraphNavigation()
    @State private var showLibrary = false
    @State private var showInspector = true
    @State private var showReport = false
    @State private var showPrompts = false
    @State private var promptOwner: String?
    @State private var showLog = false
    @State private var showHelp = false
    @State private var showAgentConnection = false
    @State private var askReset = false
    @State private var demoWithExtensions = false

    var body: some View {
        VStack(spacing: 0) {
            header
            Divider()
            if !studio.ready {
                VStack(spacing: 12) {
                    if studio.busy { ProgressView("加载工作区…") }
                    else {
                        Text(studio.message ?? "正在读取工作区").textSelection(.enabled)
                        Button("重试") { Task { await studio.load() } }
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                canvasPage
            }
            footer
        }
        .frame(minWidth: 950, minHeight: 650)
        .task { await studio.load() }
        .onChange(of: studio.ready) { _, ready in
            if ready { DispatchQueue.main.async { navigation.focus() } }
        }
        .task(id: studio.hookPreviewKey) { await studio.previewHooks() }
        .onChange(of: run.result?.status) { _, status in
            if status != nil { showReport = true }
        }
        .onChange(of: run.error) { _, error in
            if error != nil { showReport = true }
        }
        .onChange(of: studio.selected) { _, id in
            if let id, showPrompts, promptOwner != nil, !promptRoles(for: id).isEmpty {
                setPromptOwner(id)
            }
        }
        .alert("恢复内置画布和提示词？", isPresented: $askReset) {
            Button("恢复", role: .destructive) { studio.reset(); clearCanvasSearchAndFit() }
            Button("取消", role: .cancel) {}
        } message: {
            Text("会替换当前编辑。你可以先导出工作区备份。")
        }
        .sheet(isPresented: $showHelp) {
            VStack(alignment: .leading, spacing: 11) {
                HStack {
                    Text("画布快捷操作").font(.title2.bold())
                    Spacer()
                    Button("完成") { showHelp = false }
                }
                shortcut("双击空白处", "按名称或类型搜索节点")
                shortcut("从插口拖线", "相连；拖到空白处时，添加并连接节点")
                shortcut("空格 + 拖动 / 中键", "平移画布；触控板也可双指平移、捏合缩放")
                shortcut("V / H", "选择模式 / 抓手模式")
                shortcut("框选 / ⇧ 点击", "选择多个节点")
                shortcut("⌘G / .", "将所选装入分组 / 适配所选或整个画布")
                shortcut("⌘C / ⌘V", "复制与粘贴选中节点及其内部连线")
                shortcut("⌘Z / ⇧⌘Z", "撤销 / 重做")
                shortcut("Delete", "删除所选节点或断开所选连线")
                shortcut("⌘S / ⌘↵", "保存 / 试跑")
            }.padding(24).frame(minWidth: 490)
        }
        .sheet(isPresented: $showAgentConnection) {
            let root = WorkspaceStudio.project.path
            let entry = #"{"mcpServers":{"paper-reproduction":{"command":"\#(root)/runtime/node24/bin/node","args":["\#(root)/desktop/agent-mcp.mjs"]}}}"#
            VStack(alignment: .leading, spacing: 14) {
                Text("连接外部 Agent").font(.headline)
                Text("将本机 MCP 服务器加到支持 stdio 的 Agent。它可管理已保存的流程、提交材料、启动/停止并读取报告。").fixedSize(horizontal: false, vertical: true)
                ScrollView(.horizontal) { Text(entry).font(.system(.callout, design: .monospaced)).textSelection(.enabled) }
                HStack {
                    Button("复制通用配置") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(entry, forType: .string)
                    }
                    Button("查看接入说明") { NSWorkspace.shared.open(WorkspaceStudio.project.appendingPathComponent("docs/configuration.md")) }
                    Spacer()
                    Button("完成") { showAgentConnection = false }.keyboardShortcut(.defaultAction)
                }
            }.padding(20).frame(width: 650)
        }
    }

    private func shortcut(_ key: String, _ action: String) -> some View {
        LabeledContent(action) { Text(key).monospaced().foregroundStyle(.secondary) }
    }

    private var header: some View {
        HStack(spacing: 18) {
            Image(systemName: "point.3.connected.trianglepath.dotted")
                .font(.system(size: 24, weight: .semibold))
                .foregroundStyle(.white)
                .frame(width: 43, height: 43)
                .background(.indigo.gradient, in: RoundedRectangle(cornerRadius: 12))
            VStack(alignment: .leading, spacing: 3) {
                Text("论文复现工作台").font(.title2.bold())
                Text("本机 n8n · 可编辑工作区").font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
            Button {
                showInspector = true
                if let entry = studio.workspace.nodes.first(where: { $0.stage == "start" }) {
                    studio.select([entry.id])
                    navigation.fitNode(entry.id)
                }
                run.chooseMaterials()
            } label: {
                Label(run.primary?.lastPathComponent ?? "添加论文材料…", systemImage: "doc.badge.plus")
                    .lineLimit(1).truncationMode(.middle)
            }
            .help("Markdown 或 LaTeX 正文，以及图表、参考文献和附件")
            .disabled(!studio.ready || run.running)
            .frame(maxWidth: 235)
            Spacer()
            Button { run.openConfig() } label: { Label("模型配置", systemImage: "gearshape") }
            Button { start(true) } label: { Label("试跑", systemImage: "play.fill") }
                .buttonStyle(StudioToolbarStyle(prominent: true))
                .keyboardShortcut(.return, modifiers: .command)
                .disabled(!studio.ready || run.running || studio.busy)
            Menu {
                Button("添加论文材料…") { run.chooseMaterials() }
                Button("选择验收计划…") { run.chooseAcceptancePlan() }
                Button("复现所选论文") { start(false) }.disabled(run.primary == nil || run.acceptancePlan == nil)
            } label: {
                Image(systemName: "chevron.down").accessibilityLabel("真实运行")
            }
            .menuStyle(.borderlessButton).menuIndicator(.hidden).fixedSize()
            .help("选择论文或运行真实复现")
            .disabled(!studio.ready || run.running || studio.busy)
        }
        .buttonStyle(StudioToolbarStyle())
        .background(Color(nsColor: .windowBackgroundColor))
        .padding(.horizontal, 20).padding(.vertical, 14)
    }

    private var canvasPage: some View {
        VStack(spacing: 0) {
            HStack(spacing: 14) {
                Button { showLibrary.toggle() } label: { Label("节点库", systemImage: "sidebar.left") }
                    .buttonStyle(StudioToolbarStyle(active: showLibrary)).help("打开节点库；节点可以拖入画布")
                Button { navigation.openSearch() } label: { Label("添加节点", systemImage: "plus") }
                    .disabled(run.running || studio.busy).help("也可双击画布空白处")
                Menu {
                    ForEach(studio.stages.filter { $0.group == "扩展" }) { stage in
                        Button { navigation.add(stage) } label: { Label(stage.title, systemImage: stage.icon) }
                    }
                } label: { Label("扩展", systemImage: "puzzlepiece.extension") }
                .menuStyle(.borderlessButton).fixedSize()
                .disabled(run.running)
                Button { Task { await studio.save() } } label: { Label("保存", systemImage: "square.and.arrow.down") }
                    .keyboardShortcut("s")
                    .disabled(run.running || studio.busy || !studio.edited)
                Menu {
                    Button("导入工作区…") { Task { await studio.importWorkspace(); clearCanvasSearchAndFit() } }
                    Button("导出工作区 JSON…") { Task { await studio.export(asN8n: false) } }
                    Button("导出 n8n 节点图…") { Task { await studio.export(asN8n: true) } }
                    Button("连接外部 Agent…") { showAgentConnection = true }
                    Button("打开源码文件夹") { NSWorkspace.shared.open(WorkspaceStudio.project) }
                    Divider()
                    Button("恢复内置工作区…") { askReset = true }
                } label: { Label("工作区", systemImage: "ellipsis.circle") }
                .menuStyle(.borderlessButton).fixedSize()
                .disabled(studio.busy || run.running)
                Button { studio.undo(); navigation.focus() } label: { Image(systemName: "arrow.uturn.backward") }
                    .disabled(run.running || studio.undoStack.isEmpty).help("撤销 ⌘Z").accessibilityLabel("撤销")
                Button { studio.redo(); navigation.focus() } label: { Image(systemName: "arrow.uturn.forward") }
                    .disabled(run.running || studio.redoStack.isEmpty).help("重做 ⇧⌘Z").accessibilityLabel("重做")
                Spacer()
                Toggle("试跑时启用扩展", isOn: $demoWithExtensions).controlSize(.small).disabled(run.running)
                Button {
                    if showPrompts { closePrompts() }
                    else { openPrompts(node: studio.selected) }
                } label: { Label("提示词", systemImage: "text.alignleft") }
                    .buttonStyle(StudioToolbarStyle(active: showPrompts))
                    .keyboardShortcut("p", modifiers: [.command, .shift])
                    .help("在画布中打开或关闭提示词编辑器")
                Button { showReport.toggle() } label: { Label("报告", systemImage: "chart.bar.doc.horizontal") }
                    .buttonStyle(StudioToolbarStyle(active: showReport))
                Button { showInspector.toggle() } label: { Label("属性", systemImage: "sidebar.right") }
                    .buttonStyle(StudioToolbarStyle(active: showInspector)).help("显示所选节点的属性")
            }
            .buttonStyle(StudioToolbarStyle())
            .controlSize(.small)
            .padding(.horizontal, 16).padding(.vertical, 10)
            .background(Color(nsColor: .windowBackgroundColor))
            Divider()
            HStack(spacing: 0) {
                if showLibrary {
                    GraphNodeLibrary(stages: studio.stages, readOnly: run.running, add: navigation.add)
                        .frame(width: 200)
                    Divider()
                }
                graphPanel
                if showInspector || showReport {
                    Divider()
                    rightSidebar.frame(width: 310)
                }
            }
            if showLog {
                Divider()
                GraphLogPanel(run: run, hide: { showLog = false }, focusNode: focusRunningNode)
                    .frame(height: 146)
            }
        }
    }

    private var graphPanel: some View {
        VStack(spacing: 0) {
            graphSurface
            if showPrompts {
                Divider()
                CanvasPromptEditor(
                    studio: studio, roles: promptRoles(for: promptOwner), ownerName: studio.workspace.nodes
                        .first { $0.id == promptOwner }?.name,
                    readOnly: run.running, allRoles: { setPromptOwner(nil) }, close: closePrompts
                )
                .frame(height: 245)
            }
        }
    }

    private var graphSurface: some View {
        PaperGraphCanvas(studio: studio, run: run, navigation: navigation, openPrompts: toggleNodePrompts)
            .clipped()
            .overlay(alignment: .topLeading) {
                HStack(spacing: 8) {
                    Text("\(studio.workspace.nodes.count) 节点 · \(studio.workspace.links.count) 连线")
                    if !studio.selection.isEmpty { Text("已选 \(studio.selection.count)") }
                    if navigation.hand { Label("抓手", systemImage: "hand.draw") }
                }
                .font(.caption.monospacedDigit())
                .foregroundStyle(.secondary)
                .padding(.horizontal, 9).padding(.vertical, 5)
                .background(.regularMaterial, in: Capsule())
                .padding(10)
                .allowsHitTesting(false)
            }
            .overlay(alignment: .bottomLeading) {
                HStack(spacing: 9) {
                    Button { showHelp = true } label: { Image(systemName: "questionmark.circle") }
                        .help("画布快捷操作").accessibilityLabel("快捷操作")
                    Button { showLog.toggle() } label: { Label("运行日志", systemImage: "rectangle.bottomthird.inset.filled") }
                        .help("显示底部日志")
                    if run.currentNode != nil {
                        Button(action: focusRunningNode) { Image(systemName: "location.viewfinder") }
                            .help("定位最近执行的节点").accessibilityLabel("定位运行节点")
                    }
                }
                .buttonStyle(.borderless)
                .padding(8)
                .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 8))
                .padding(10)
            }
            .overlay(alignment: .bottomTrailing) {
                GraphToolbar(navigation: navigation)
                    .padding(10)
            }
            .overlay {
                GeometryReader { proxy in
                    if let request = navigation.search {
                        GraphSearchPanel(
                            stages: studio.stages.filter { navigation.supports($0, for: request.connection) },
                            request: request,
                            add: { navigation.choose($0, from: request) },
                            dismiss: { navigation.search = nil; navigation.focus() }
                        )
                        .id(request.id)
                        .frame(width: 310, height: 286)
                        .offset(x: request.screen.x.clamped(to: 8...max(8, proxy.size.width - 318)),
                                y: request.screen.y.clamped(to: 8...max(8, proxy.size.height - 294)))
                    }
                }
            }
    }

    private var rightSidebar: some View {
        VStack(spacing: 0) {
            if showInspector { inspector.frame(maxHeight: .infinity) }
            if showReport {
                if showInspector { Divider() }
                VStack(alignment: .leading, spacing: 0) {
                    HStack {
                        Button { showReport = false } label: {
                            Label("运行报告", systemImage: "chevron.down").font(.headline)
                        }
                        .buttonStyle(.plain).help("折叠运行报告")
                        Spacer()
                        if run.running { ProgressView().controlSize(.small) }
                    }
                    .padding(.horizontal, 14).padding(.vertical, 9)
                    Divider()
                    ScrollView {
                        RunReportView(model: run).padding(14)
                    }
                }
                .frame(maxHeight: .infinity)
            }
        }
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private func promptRoles(for node: String?) -> [String] {
        guard let node, let item = studio.workspace.nodes.first(where: { $0.id == node }) else { return [] }
        return studio.byStage[item.stage]?.prompts ?? []
    }

    private func setPromptOwner(_ node: String?) {
        let roles = promptRoles(for: node)
        promptOwner = roles.isEmpty ? nil : node
        if let first = roles.first, !roles.contains(studio.prompt) { studio.prompt = first }
        if studio.prompt == "parse" { studio.prompt = "goals" }
    }

    private func openPrompts(node: String?, role: String? = nil) {
        setPromptOwner(node)
        if let role { studio.prompt = role }
        navigation.search = nil
        showPrompts = true
    }

    private func closePrompts() {
        showPrompts = false
        promptOwner = nil
        navigation.focus()
    }

    private func toggleNodePrompts(_ id: String) {
        if showPrompts, promptOwner == id { closePrompts() }
        else {
            studio.select([id])
            openPrompts(node: id)
        }
    }

    private var inspector: some View {
        Group {
            if let link = studio.workspace.links.first(where: { $0.id == studio.selectedLink }) {
                selectionInspector(title: "连线", icon: "link") {
                    let from = studio.workspace.nodes.first { $0.id == link.source }
                    let to = studio.workspace.nodes.first { $0.id == link.target }
                    Text("\(from?.name ?? link.source) → \(to?.name ?? link.target)").foregroundStyle(.secondary)
                    Button("断开连线", role: .destructive) { studio.deleteSelection(); navigation.focus() }
                        .disabled(run.running)
                }
            } else if studio.selection.count > 1 {
                selectionInspector(title: "\(studio.selection.count) 个节点", icon: "square.stack") {
                    Button("适配所选") { navigation.fit(selection: true) }
                    Button("将所选装入分组") { studio.groupSelection() }.disabled(run.running)
                    Text("拖动任一选中的节点可整体移动。").foregroundStyle(.secondary)
                }
            } else if let selected = studio.selected,
               let index = studio.workspace.nodes.firstIndex(where: { $0.id == selected }),
               let stage = studio.byStage[studio.workspace.nodes[index].stage] {
                NodeInspector(
                    studio: studio, node: nodeBinding(index), stage: stage, readOnly: run.running,
                    traces: run.traces[selected] ?? [],
                    run: run,
                    startWire: { navigation.markOutput(selected, port: $0) },
                    showPrompt: { openPrompts(node: selected, role: $0) }
                )
                .id(selected)
            } else {
                selectionInspector(title: "节点属性", icon: "sidebar.right") {
                    Text("点节点上的提示词图标，可在画布下方打开编辑器。")
                    Text("从右侧输出口向左侧输入口拖线，或将线拉到空白处添加下一步。")
                    Text("双击空白处打开节点搜索。")
                }
            }
        }
    }

    private func selectionInspector<Content: View>(title: String, icon: String,
                                                    @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Label(title, systemImage: icon).font(.headline)
            content()
        }
        .foregroundStyle(.secondary)
        .padding(18).frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private func clearCanvasSearchAndFit() {
        navigation.search = nil
        navigation.canvas?.dismissTransientControls()
        DispatchQueue.main.async { navigation.fit() }
    }

    private func focusRunningNode() {
        if let node = run.currentNode { navigation.fitNode(node) }
    }

    private func nodeBinding(_ index: Int) -> Binding<StudioNode> {
        let node = studio.workspace.nodes[index]
        return Binding(
            get: { studio.workspace.nodes.first { $0.id == node.id } ?? node },
            set: { value in
                if let entry = studio.workspace.nodes.firstIndex(where: { $0.id == node.id }) {
                    studio.workspace.nodes[entry] = value
                }
            }
        )
    }

    private var footer: some View {
        VStack(spacing: 0) {
            Divider()
            HStack(spacing: 12) {
                if run.running {
                    ProgressView().controlSize(.small)
                    Text(run.activity.last ?? "运行中").lineLimit(1)
                } else if let error = run.error {
                    Label(error, systemImage: "exclamationmark.triangle").foregroundStyle(.red).lineLimit(1)
                    Button("查看") { showReport = true }
                } else if let message = studio.message {
                    Text(message).lineLimit(1).help(message)
                    Button { studio.message = nil } label: { Image(systemName: "xmark.circle") }
                        .buttonStyle(.plain).accessibilityLabel("关闭消息")
                } else if let report = run.result {
                    Label(report.status == "passed" ? "第 \(report.round) 轮终审通过" : "本轮待人工复核",
                          systemImage: report.status == "passed" ? "checkmark.circle" : "exclamationmark.circle")
                    Button("查看报告") { showReport = true }
                } else {
                    Text("双击添加节点 · 拖拽插口连线 · 空格平移 · . 适配视图")
                }
                Spacer()
                Text(studio.edited ? "有未保存编辑" : "本机工作区").foregroundStyle(.secondary)
            }
            .font(.caption).padding(.horizontal, 16).frame(height: 32)
        }
    }

    private func start(_ demo: Bool) {
        guard studio.ready, !studio.busy, !run.running else { return }
        navigation.search = nil
        showReport = true
        let extensions = studio.workspace.nodes.filter { $0.enabled && $0.extensionNode }
        let enable = !extensions.isEmpty && (!demo || demoWithExtensions)
        if enable {
            let alert = NSAlert()
            alert.messageText = "允许本次运行启用扩展？"
            let names = extensions.map(\.name).joined(separator: "、")
            alert.informativeText = "启用：\(names)。Hook 会执行脚本；MCP 可能启动本机进程或发送工具请求；Skill 会加入模型提示词。请确认你信任这些配置。"
            alert.addButton(withTitle: "启用并运行")
            alert.addButton(withTitle: "取消")
            guard alert.runModal() == .alertFirstButtonReturn else { return }
        }
        do { run.run(demo: demo, workspace: try studio.snapshot(), extensions: enable) }
        catch { studio.message = error.localizedDescription }
    }
}

private struct NodeInspector: View {
    @ObservedObject var studio: WorkspaceStudio
    @Binding var node: StudioNode
    let stage: StageDefinition
    let readOnly: Bool
    let traces: [Trace]
    @ObservedObject var run: Reproduction
    let startWire: (Int) -> Void
    let showPrompt: (String) -> Void
    @State private var showDelete = false
    @State private var editor: EditorSheet?

    private struct EditorSheet: Identifiable {
        let title: String
        let binding: Binding<String>
        var id: String { title }
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                Label(stage.title, systemImage: stage.icon).font(.title3.bold()).foregroundStyle(stage.color)
                TextField("节点名称", text: $node.name).textFieldStyle(.roundedBorder).disabled(readOnly)
                Text(stage.detail).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                if !node.extensionNode {
                    LabeledContent("触发名 / 节点类型") { Text(stage.id).font(.system(.caption, design: .monospaced)) }
                }
                Divider()
                if node.stage == "start" {
                    MaterialPickerView(model: run)
                }
                if node.stage == "wait" {
                    Stepper("等待 \(node.delay) 秒", value: $node.delay, in: 1...30).disabled(readOnly)
                }
                if node.extensionNode { extensionControls }
                if !traces.isEmpty { extensionTraces }
                if !stage.ports.isEmpty { outputs }
                if !stage.prompts.isEmpty {
                    Text("使用的提示词").font(.headline)
                    ForEach(stage.prompts, id: \.self) { key in
                        Button { showPrompt(key) } label: {
                            Label(studio.definitions[key]?.title ?? key, systemImage: "text.alignleft")
                        }
                        .buttonStyle(.link)
                    }
                }
                if node.stage != "start" {
                    Divider()
                    Button("删除节点…", role: .destructive) { showDelete = true }
                        .disabled(readOnly)
                }
            }
            .padding(18)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .alert("删除「\(node.name)」？", isPresented: $showDelete) {
            Button("删除", role: .destructive) { studio.remove(node.id) }
            Button("取消", role: .cancel) {}
        } message: {
            Text("该节点与相关连线会从当前工作区移除。")
        }
        .sheet(item: $editor) { file in
            VStack(alignment: .leading, spacing: 12) {
                HStack {
                    Text(file.title).font(.headline)
                    Spacer()
                    Button("完成") { editor = nil }.keyboardShortcut(.defaultAction)
                }
                TextEditor(text: file.binding).font(.system(.body, design: .monospaced))
                    .border(.secondary.opacity(0.2))
                    .disabled(readOnly)
            }
            .padding(20).frame(minWidth: 660, minHeight: 480)
        }
        .onChange(of: node.config) {
            if studio.listedMCP == node.id {
                studio.mcpTools = nil
                studio.listedMCP = nil
            }
        }
    }

    private var outputs: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("输出连线").font(.headline)
            ForEach(Array(stage.ports.enumerated()), id: \.offset) { port, label in
                HStack {
                    Picker(label, selection: Binding(
                        get: { studio.workspace.links.first { $0.source == node.id && $0.port == port }?.target ?? "" },
                        set: { studio.connect(source: node.id, port: port, target: $0.isEmpty ? nil : $0) }
                    )) {
                        Text("未连接").tag("")
                        ForEach(studio.workspace.nodes.filter { $0.id != node.id && $0.stage != "start" && !$0.attachment }) { target in
                            Text(target.name).tag(target.id)
                        }
                    }
                    Button { startWire(port) } label: { Image(systemName: "point.topleft.down.to.point.bottomright.curvepath") }
                        .help("用画布选择连接目标")
                }
            }
        }
        .disabled(readOnly)
    }

    private var extensionControls: some View {
        VStack(alignment: .leading, spacing: 11) {
            Toggle("启用此扩展", isOn: $node.enabled)
            if node.stage == "skill" {
                Text("绑定模型角色").font(.headline)
                Menu("编辑角色绑定（\(node.targets.count)）") {
                    ForEach(studio.definitions.keys.sorted().filter { $0 != "parse" && !$0.hasPrefix("audit_") }, id: \.self) { role in
                        Toggle(studio.definitions[role]?.title ?? role, isOn: binding(for: role))
                    }
                }
                fileControls("SKILL.md", text: $node.config)
                Button("从 Skill 文件夹导入…") { studio.importText(into: node.id, folder: true) }
                Text("只载入 Markdown 指令。Skill 的脚本可另接 Hook。").font(.caption).foregroundStyle(.secondary)
            } else if node.stage == "hook" {
                Menu("限定触发节点（\(node.targets.isEmpty ? "由 matcher 决定" : "\(node.targets.count) 个")）") {
                    ForEach(studio.workspace.nodes.filter { !$0.attachment }) { target in
                        Toggle(target.name, isOn: binding(for: target.id))
                    }
                }
                fileControls("触发 JSON", text: $node.config)
                fileControls("本机脚本 · hook.sh", text: $node.script, script: true)
                Text("事件与 matcher 仍须匹配。标准 JSON 从 stdin 传入；先审阅脚本再试跑。")
                    .font(.caption).foregroundStyle(.secondary)
                if let error = studio.hookErrors[node.id] {
                    Label(error, systemImage: "exclamationmark.triangle").font(.caption).foregroundStyle(.red)
                } else if node.enabled {
                    Text("触发预览").font(.headline)
                    if let matches = studio.hookBindings[node.id], !matches.isEmpty {
                        ForEach(studio.workspace.nodes.filter { matches[$0.id] != nil }) { target in
                            VStack(alignment: .leading, spacing: 2) {
                                Text(target.name)
                                Text(matches[target.id]?.joined(separator: " / ") ?? "")
                                    .font(.system(.caption, design: .monospaced)).foregroundStyle(.pink)
                            }
                        }
                    } else {
                        Text("暂无匹配节点。").font(.caption).foregroundStyle(.secondary)
                    }
                }
            } else {
                fileControls("MCP 配置 JSON", text: $node.config)
                Button("连接并列出工具…") {
                    let current = node
                    Task { await studio.listTools(current) }
                }.disabled(studio.busy)
                if studio.listedMCP == node.id, let tools = studio.mcpTools {
                    DisclosureGroup("工具名称和参数结构") {
                        ScrollView { Text(tools).font(.system(.caption, design: .monospaced)).textSelection(.enabled) }
                            .frame(maxHeight: 200)
                    }
                }
                Text("可粘贴 .mcp.json；补充 server、tool、arguments。凭据使用本机 PAPER_MCP_* 配置。")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
        .disabled(readOnly)
    }

    private var extensionTraces: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("本次触发记录").font(.headline)
            ForEach(Array(traces.suffix(15).reversed())) { trace in
                DisclosureGroup("第 \(trace.round) 轮 · \(trace.event)\(trace.status.map { " · \($0)" } ?? "")") {
                    VStack(alignment: .leading, spacing: 6) {
                        if let target = trace.target { Text(target).bold() }
                        if !trace.stdout.isEmpty { Text(trace.stdout).textSelection(.enabled) }
                        if !trace.stderr.isEmpty { Text(trace.stderr).foregroundStyle(.red).textSelection(.enabled) }
                    }
                    .font(.system(.caption, design: .monospaced))
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
        }
    }

    private func fileControls(_ title: String, text: Binding<String>, script: Bool = false) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(title).font(.headline)
            HStack {
                Button("编辑 / 粘贴…") { editor = EditorSheet(title: title, binding: text) }
                Button("导入文件…") { studio.importText(into: node.id, script: script) }
            }
            VStack(alignment: .leading, spacing: 4) {
                if !text.wrappedValue.isEmpty {
                    Text(String(text.wrappedValue.prefix(135))).lineLimit(3)
                        .font(.system(.caption, design: .monospaced))
                }
                Label("可拖入文本文件", systemImage: "arrow.down.document").font(.caption2)
            }
            .foregroundStyle(.secondary)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(7)
            .background(.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 6))
            .dropDestination(for: URL.self) { urls, _ in
                guard !readOnly, urls.count == 1, let url = urls.first else { return false }
                return studio.importText(url, into: node.id, script: script)
            }
        }
    }

    private func binding(for target: String) -> Binding<Bool> {
        Binding(
            get: { node.targets.contains(target) },
            set: { selected in
                node.targets.removeAll { $0 == target }
                if selected { node.targets.append(target) }
            })
    }
}

private struct CanvasPromptEditor: View {
    @ObservedObject var studio: WorkspaceStudio
    let roles: [String]
    let ownerName: String?
    let readOnly: Bool
    let allRoles: () -> Void
    let close: () -> Void
    @State private var showingPreview = false
    @State private var phase = "candidate"
    @State private var preview = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 8) {
                Label(ownerName ?? "全部提示词", systemImage: "text.alignleft").font(.headline).lineLimit(1)
                Picker("角色", selection: $studio.prompt) {
                    ForEach(roles.isEmpty ? studio.definitions.keys.sorted().filter { $0 != "parse" } : roles, id: \.self) { role in
                        Text(studio.definitions[role]?.title ?? role).tag(role)
                    }
                }
                .labelsHidden().frame(maxWidth: 185)
                if ownerName != nil { Button("全部角色", action: allRoles).buttonStyle(.link) }
                Spacer(minLength: 0)
                Button(showingPreview ? "返回编辑" : "预览") { showingPreview.toggle() }
                    .help("预览将发送给模型的组合提示词")
                Button(action: close) { Image(systemName: "xmark") }
                    .accessibilityLabel("关闭提示词").help("关闭提示词 ⌘⇧P")
            }
            .controlSize(.small)
            if let definition = studio.definitions[studio.prompt] {
                let role = studio.prompt
                if ["goals", "search", "method", "experiment", "result", "skeptic", "triage", "judge", "final", "runner"].contains(role) {
                    routeControls(role)
                }
                Text(definition.context).font(.caption).foregroundStyle(.secondary).lineLimit(2)
                    .help(definition.schema.map { definition.context + "\n固定输出：" + $0 } ?? definition.context)
                if showingPreview { previewEditor(role) }
                else {
                    TextEditor(text: Binding(
                        get: { studio.workspace.prompts[role] ?? definition.text },
                        set: { studio.workspace.prompts[role] = $0 }
                    ))
                    .id(role)
                    .font(.system(size: 13, design: .monospaced))
                    .padding(4)
                    .overlay { RoundedRectangle(cornerRadius: 6).strokeBorder(.secondary.opacity(0.25)) }
                    .disabled(readOnly)
                }
                HStack {
                    let skills = studio.workspace.nodes.filter { $0.stage == "skill" && $0.enabled && $0.targets.contains(role) }
                    if !skills.isEmpty {
                        Label(skills.map(\.name).joined(separator: "、"), systemImage: "book.closed")
                            .font(.caption).lineLimit(1).foregroundStyle(.teal)
                    }
                    Spacer(minLength: 0)
                    Button("恢复默认") { studio.workspace.prompts[role] = definition.text }.disabled(readOnly)
                    Button("保存") { Task { await studio.save() } }
                        .disabled(readOnly || studio.busy || !studio.edited)
                }
                .controlSize(.small)
            }
        }
        .padding(12)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private func routeControls(_ role: String) -> some View {
        let canUseNative = role != "runner" && role != "search"
        let route = Binding<AgentRoute>(
            get: { studio.workspace.agent_routes?[role] ?? AgentRoute() },
            set: { updated in
                var routes = studio.workspace.agent_routes ?? [:]
                if updated == AgentRoute() { routes.removeValue(forKey: role) } else { routes[role] = updated }
                studio.workspace.agent_routes = routes.isEmpty ? nil : routes
            }
        )
        return HStack(spacing: 8) {
            Picker("来源", selection: route.provider) {
                Text("API / 已配置执行器").tag("api")
                if canUseNative {
                    Text("Codex").tag("codex")
                    Text("Claude Code").tag("claude")
                    Text("Antigravity").tag("antigravity")
                    Text("OpenCode").tag("opencode")
                }
                Text("通用 Agent Bridge").tag("bridge")
            }.frame(maxWidth: 210)
            TextField("模型（留空用默认）", text: route.model).frame(maxWidth: 185)
            Label(role == "runner" ? "持续工作区" : "每次新会话", systemImage: role == "runner" ? "archivebox" : "sparkle")
                .foregroundStyle(.secondary)
        }.font(.caption).controlSize(.small).disabled(readOnly)
    }

    private func previewEditor(_ role: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            if ["method", "experiment", "result"].contains(role) {
                Picker("审计阶段", selection: $phase) {
                    Text("候选").tag("candidate")
                    Text("设计").tag("design")
                    Text("退回讨论").tag("feedback")
                }
                .pickerStyle(.segmented).controlSize(.small).frame(maxWidth: 280)
            }
            ScrollView {
                Text(preview).font(.system(size: 13, design: .monospaced))
                    .textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading).padding(5)
            }
        }
        .task(id: "\(role):\(phase):\(studio.workspace.prompts[role] ?? "")") {
            preview = "正在组合…"
            do {
                let text = try await studio.promptPreview(role, phase: phase)
                if !Task.isCancelled { preview = text }
            } catch {
                if !Task.isCancelled { preview = error.localizedDescription }
            }
        }
    }
}
