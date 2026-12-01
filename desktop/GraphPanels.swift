import SwiftUI

private let stageGroups = ["准备", "复现与审计", "终审", "判断", "输出", "扩展"]

private func matchingStages(_ stages: [StageDefinition], _ query: String) -> [StageDefinition] {
    let terms = query.split(whereSeparator: \.isWhitespace)
    return stages.filter { stage in
        !["start", "parse"].contains(stage.id) && terms.allSatisfy { term in
            [stage.title, stage.id, stage.group, stage.detail].contains { $0.localizedCaseInsensitiveContains(term) }
        }
    }
}

struct StudioToolbarStyle: ButtonStyle {
    var active = false
    var prominent = false
    @Environment(\.isEnabled) private var enabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 12, weight: .medium))
            .foregroundStyle(prominent ? Color.white : (active ? Color.accentColor : Color.primary))
            .padding(.horizontal, prominent ? 12 : 8)
            .padding(.vertical, 6)
            .background {
                RoundedRectangle(cornerRadius: 6)
                    .fill(prominent ? Color.indigo.opacity(configuration.isPressed ? 0.72 : 0.9)
                          : (active ? Color.accentColor.opacity(0.14) : Color.primary.opacity(configuration.isPressed ? 0.14 : 0.045)))
            }
            .opacity(enabled ? 1 : 0.43)
            .contentShape(Rectangle())
    }
}

struct GraphNodeLibrary: View {
    let stages: [StageDefinition]
    let readOnly: Bool
    let add: (StageDefinition) -> Void
    @State private var query = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            Label("节点库", systemImage: "square.grid.2x2").font(.headline)
                .padding(.horizontal, 11)
            TextField("搜索名称、类型…", text: $query)
                .textFieldStyle(.roundedBorder).padding(.horizontal, 10)
            ScrollView {
                VStack(alignment: .leading, spacing: 13) {
                    let matches = matchingStages(stages, query)
                    if matches.isEmpty {
                        Text("没有匹配的节点").font(.caption).foregroundStyle(.secondary)
                    }
                    ForEach(stageGroups, id: \.self) { group in
                        let items = matches.filter { $0.group == group }
                        if !items.isEmpty {
                            VStack(alignment: .leading, spacing: 3) {
                                Text(group).font(.caption.bold()).foregroundStyle(.secondary)
                                ForEach(items) { stage in
                                    if readOnly {
                                        CatalogRow(stage: stage).opacity(0.55)
                                    } else {
                                        Button { add(stage) } label: { CatalogRow(stage: stage) }
                                            .buttonStyle(.plain)
                                            .onDrag { NSItemProvider(object: (GraphNavigation.dragPrefix + stage.id) as NSString) }
                                            .help(stage.detail)
                                    }
                                }
                            }
                        }
                    }
                }
                .padding(.horizontal, 10).padding(.bottom, 10)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            Text("点击添加，或拖到画布指定位置。")
                .font(.caption2).foregroundStyle(.secondary)
                .padding(.horizontal, 10).padding(.bottom, 9)
        }
        .padding(.top, 12).background(.background)
    }
}

struct GraphSearchPanel: View {
    let stages: [StageDefinition]
    let request: GraphNodeSearch
    let add: (StageDefinition) -> Void
    let dismiss: () -> Void
    @State private var query = ""
    @State private var cursor = 0
    @FocusState private var fieldFocused: Bool

    private var matches: [StageDefinition] { matchingStages(stages, query) }

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack {
                Image(systemName: "magnifyingglass").foregroundStyle(.secondary)
                TextField(request.connection == nil ? "搜索节点…" : "搜索要连接的节点…", text: $query)
                    .textFieldStyle(.plain)
                    .focused($fieldFocused)
                    .onSubmit(selectCurrent)
                Button(action: dismiss) { Image(systemName: "xmark.circle.fill").foregroundStyle(.secondary) }
                    .buttonStyle(.plain).accessibilityLabel("关闭节点搜索")
            }
            .padding(.horizontal, 10).padding(.top, 11)
            Divider()
            ScrollViewReader { reader in
                ScrollView {
                    VStack(spacing: 2) {
                        if matches.isEmpty {
                            Text("没有匹配的节点").foregroundStyle(.secondary).padding(12)
                        }
                        ForEach(Array(matches.enumerated()), id: \.element.id) { index, stage in
                            Button { add(stage) } label: {
                                CatalogRow(stage: stage, showsGroup: true)
                                    .background(index == cursor ? .indigo.opacity(0.16) : .clear,
                                                in: RoundedRectangle(cornerRadius: 6))
                            }
                            .buttonStyle(.plain)
                            .id(index)
                            .onHover { if $0 { cursor = index } }
                        }
                    }.padding(.horizontal, 6)
                }
                .onChange(of: cursor) { _, index in reader.scrollTo(index) }
            }
            Divider()
            Text(hint)
                .font(.caption2).foregroundStyle(.secondary).padding(.leading, 10).padding(.bottom, 8)
        }
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 12))
        .overlay { RoundedRectangle(cornerRadius: 12).strokeBorder(.secondary.opacity(0.28)).allowsHitTesting(false) }
        .shadow(color: .black.opacity(0.25), radius: 18, y: 6)
        .onAppear { fieldFocused = true }
        .onChange(of: query) { cursor = 0 }
        .onKeyPress(.downArrow) { move(1); return .handled }
        .onKeyPress(.upArrow) { move(-1); return .handled }
        .onExitCommand(perform: dismiss)
    }

    private func move(_ amount: Int) {
        cursor = (cursor + amount).clamped(to: 0...max(0, matches.count - 1))
    }

    private var hint: String {
        switch request.connection {
        case .none: return "↵ 添加  ·  Esc 关闭"
        case let .output(_, _, target) where target != nil: return "↵ 插入原连线  ·  Esc 关闭"
        default: return "↵ 添加并连接  ·  Esc 关闭"
        }
    }

    private func selectCurrent() {
        if matches.indices.contains(cursor) { add(matches[cursor]) }
    }
}

private struct CatalogRow: View {
    let stage: StageDefinition
    var showsGroup = false

    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: stage.icon)
                .foregroundStyle(stage.color)
                .frame(width: 17)
            Text(stage.title).font(.callout).lineLimit(1)
            Spacer(minLength: 0)
            if showsGroup { Text(stage.group).font(.caption2).foregroundStyle(.secondary).lineLimit(1) }
        }
        .padding(.horizontal, 6).padding(.vertical, 5)
        .contentShape(Rectangle())
    }
}

struct GraphToolbar: View {
    @ObservedObject var navigation: GraphNavigation

    var body: some View {
        HStack(spacing: 10) {
            tool("arrow.up.left", "选择模式 · V", active: !navigation.hand) { navigation.hand = false }
            tool("hand.draw", "抓手模式 · H", active: navigation.hand) { navigation.hand = true }
            Divider().frame(height: 14)
            tool("viewfinder", "适配整个画布") { navigation.fit() }
            tool("minus.magnifyingglass", "缩小") { navigation.zoom(1 / 1.16) }
            Text("\(navigation.percent)%").font(.caption.monospacedDigit()).frame(minWidth: 33)
            tool("plus.magnifyingglass", "放大") { navigation.zoom(1.16) }
            Divider().frame(height: 14)
            tool("map", "显示小地图", active: navigation.minimap) { navigation.minimap.toggle() }
            tool(navigation.links ? "link" : "link.badge.plus", "显示或隐藏连线", active: navigation.links) { navigation.links.toggle() }
            tool("grid", "拖动时吸附网格", active: navigation.snap) { navigation.snap.toggle() }
        }
        .padding(.horizontal, 10).padding(.vertical, 8)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 8))
    }

    private func tool(_ image: String, _ label: String, active: Bool? = nil, action: @escaping () -> Void) -> some View {
        Button {
            action()
            navigation.focus()
        } label: {
            Image(systemName: image)
                .font(.system(size: 13, weight: .medium))
                .foregroundStyle(active == true ? Color.accentColor : Color.primary)
        }
        .buttonStyle(.borderless)
        .help(label)
        .accessibilityLabel(label)
    }
}

struct GraphLogPanel: View {
    @ObservedObject var run: Reproduction
    let hide: () -> Void
    let focusNode: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack {
                Label("运行日志", systemImage: "waveform.path").font(.headline)
                Spacer()
                if run.currentNode != nil { Button("定位运行节点", action: focusNode).buttonStyle(.link) }
                Button(action: hide) { Image(systemName: "xmark") }.buttonStyle(.borderless)
                    .accessibilityLabel("关闭日志")
            }
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(alignment: .leading, spacing: 4) {
                        if run.activity.isEmpty { Text("等待运行").foregroundStyle(.secondary) }
                        ForEach(Array(run.activity.enumerated()), id: \.offset) { index, line in
                            Text(line).id(index)
                        }
                        if let error = run.error { Text(error).foregroundStyle(.red) }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .textSelection(.enabled)
                    .font(.system(.caption, design: .monospaced))
                }
                .onChange(of: run.activity.count, initial: true) { _, count in
                    if count > 0 { proxy.scrollTo(count - 1, anchor: .bottom) }
                }
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 9)
    }
}
