import AppKit
import SwiftUI

extension Comparable {
    func clamped(to range: ClosedRange<Self>) -> Self {
        min(max(self, range.lowerBound), range.upperBound)
    }
}

enum GraphEndpoint: Equatable {
    case output(String, Int, String?)
    case input(String)
}

struct GraphNodeSearch: Identifiable {
    let id = UUID()
    let world: CGPoint
    let screen: CGPoint
    let connection: GraphEndpoint?
}

struct GraphViewport {
    var scale: CGFloat = 0.72
    var offset = CGPoint(x: 18, y: 18)

    func world(_ point: CGPoint) -> CGPoint {
        CGPoint(x: (point.x - offset.x) / scale, y: (point.y - offset.y) / scale)
    }

    func screen(_ point: CGPoint) -> CGPoint {
        CGPoint(x: point.x * scale + offset.x, y: point.y * scale + offset.y)
    }

    var limits: ClosedRange<CGFloat> { 0.10...2.8 }

    mutating func zoom(_ amount: CGFloat, about anchor: CGPoint) {
        let stable = world(anchor)
        scale = amount.clamped(to: limits)
        center(stable, at: anchor)
    }

    mutating func center(_ world: CGPoint, at anchor: CGPoint) {
        offset = CGPoint(x: anchor.x - world.x * scale, y: anchor.y - world.y * scale)
    }

    mutating func fit(_ graph: CGRect, in size: CGSize, maxScale: CGFloat = 1.1) {
        let available = CGSize(width: max(size.width - 60, 1), height: max(size.height - 60, 1))
        scale = min(maxScale, available.width / max(graph.width, 1), available.height / max(graph.height, 1))
            .clamped(to: limits)
        center(CGPoint(x: graph.midX, y: graph.midY), at: CGPoint(x: size.width / 2, y: size.height / 2))
    }
}

@MainActor
final class GraphNavigation: ObservableObject {
    static let dragPrefix = "local.paper-reproduction.node/"
    @Published var hand = false
    @Published var minimap = false
    @Published var links = true
    @Published var snap = true
    @Published var percent = 72
    @Published var search: GraphNodeSearch?
    weak var canvas: WorkflowGraphView?

    func focus() { if let canvas { canvas.window?.makeFirstResponder(canvas) } }
    func fit(selection: Bool = false) { canvas?.fit(selection: selection) }
    func zoom(_ factor: CGFloat) { canvas?.zoom(factor) }
    func fitNode(_ id: String) { canvas?.fitNode(id) }
    func openSearch() { canvas?.openSearch() }
    func add(_ stage: StageDefinition) { canvas?.add(stage) }
    func markOutput(_ source: String, port: Int) { canvas?.markOutput(source, port: port) }

    func supports(_ stage: StageDefinition, for connection: GraphEndpoint?) -> Bool {
        guard !["start", "parse"].contains(stage.id) else { return false }
        switch connection {
        case nil: return true
        case let .output(_, _, existing):
            return stage.id != "hook" && stage.id != "skill"
                && (existing == nil || !stage.ports.isEmpty)
        case let .input(target):
            return !stage.ports.isEmpty && !["hook", "skill"].contains(stage.id)
                && canvas?.node(target)?.stage != "start"
        }
    }

    func choose(_ stage: StageDefinition, from request: GraphNodeSearch) {
        guard supports(stage, for: request.connection) else { return }
        canvas?.add(stage, at: request.world, connection: request.connection)
        search = nil
        focus()
    }
}

struct PaperGraphCanvas: NSViewRepresentable {
    @ObservedObject var studio: WorkspaceStudio
    @ObservedObject var run: Reproduction
    @ObservedObject var navigation: GraphNavigation
    var openPrompts: (String) -> Void

    func makeNSView(context: Context) -> WorkflowGraphView {
        let view = WorkflowGraphView()
        view.studio = studio
        view.run = run
        view.navigation = navigation
        view.openPrompts = openPrompts
        view.definitions = studio.byStage
        navigation.canvas = view
        return view
    }

    func updateNSView(_ view: WorkflowGraphView, context: Context) {
        view.openPrompts = openPrompts
        view.definitions = studio.byStage
        if run.running { view.dismissTransientControls() }
        view.needsDisplay = true
        view.window?.invalidateCursorRects(for: view)
    }
}

final class WorkflowGraphView: NSView {
    weak var studio: WorkspaceStudio?
    weak var run: Reproduction?
    weak var navigation: GraphNavigation?
    var openPrompts: ((String) -> Void)?
    private var viewport = GraphViewport()
    private var hasInitialView = false
    private var spaceHeld = false
    private var cursor = CGPoint.zero
    private var moving: [String: CGPoint] = [:]
    private var marked: GraphEndpoint?
    private var action: PointerAction?
    private var contextPoint = CGPoint.zero

    private enum PointerAction {
        case pan(CGPoint, CGPoint)
        case marquee(CGPoint, Set<String>, Bool)
        case move(CGPoint, [String: CGPoint])
        case link(CGPoint, GraphEndpoint)
        case minimap
    }

    private static let cardWidth: CGFloat = 186
    private static let headingHeight: CGFloat = 33
    private static let rowHeight: CGFloat = 20
    private static let grid: CGFloat = 24
    private static let clipboardType = NSPasteboard.PasteboardType("local.paper-reproduction.graph")
    private var nodes: [StudioNode] { studio?.workspace.nodes ?? [] }
    private var wires: [StudioLink] { studio?.workspace.links ?? [] }
    var definitions: [String: StageDefinition] = [:]
    private var readOnly: Bool { run?.running == true }
    private var selects: Bool { navigation?.hand != true && !spaceHeld }
    private var center: CGPoint { CGPoint(x: bounds.midX, y: bounds.midY) }
    override var isFlipped: Bool { true }
    override var isOpaque: Bool { true }
    override var acceptsFirstResponder: Bool { true }

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        registerForDraggedTypes([.string])
        setAccessibilityElement(true)
        setAccessibilityRole(.group)
        setAccessibilityLabel("n8n 流程画布")
    }

    required init?(coder: NSCoder) { fatalError("Use PaperGraphCanvas") }

    override func layout() {
        super.layout()
        if !hasInitialView, !nodes.isEmpty, bounds.width > 100, bounds.height > 100 {
            hasInitialView = true
            fit()
        }
    }

    override func setFrameSize(_ newSize: NSSize) {
        let oldSize = bounds.size
        let midpoint = viewport.world(CGPoint(x: oldSize.width / 2, y: oldSize.height / 2))
        super.setFrameSize(newSize)
        if hasInitialView, oldSize != newSize {
            viewport.center(midpoint, at: center)
            needsDisplay = true
        }
    }

    override func viewDidChangeEffectiveAppearance() {
        needsDisplay = true
    }

    override func resetCursorRects() {
        addCursorRect(bounds, cursor: selects ? .arrow : .openHand)
    }

    override func accessibilityChildren() -> [Any]? {
        guard let window else { return [] }
        return nodes.compactMap { node -> AccessibleGraphNode? in
            let frame = card(node)
            let screenFrame = CGRect(origin: viewport.screen(frame.origin),
                                     size: CGSize(width: frame.width * viewport.scale, height: frame.height * viewport.scale))
            guard bounds.intersects(screenFrame) else { return nil }
            let element = AccessibleGraphNode()
            element.setAccessibilityParent(self)
            element.setAccessibilityRole(.button)
            element.setAccessibilityLabel(node.name)
            element.setAccessibilityIdentifier("canvas-node-\(node.id)")
            element.setAccessibilityHelp(definitions[node.stage]?.detail)
            element.setAccessibilitySelected(studio?.selection.contains(node.id) == true)
            element.setAccessibilityFrame(window.convertToScreen(convert(screenFrame, to: nil)))
            element.activate = { [weak self] in
                self?.studio?.select([node.id])
                self?.window?.makeFirstResponder(self)
                self?.needsDisplay = true
            }
            return element
        }
    }

    override func resignFirstResponder() -> Bool {
        spaceHeld = false
        window?.invalidateCursorRects(for: self)
        return super.resignFirstResponder()
    }

    func node(_ id: String) -> StudioNode? { nodes.first { $0.id == id } }

    func fit(selection: Bool = false) {
        let ids = selection ? studio?.selection ?? [] : []
        let included = ids.isEmpty ? nodes : nodes.filter { ids.contains($0.id) }
        guard let rect = worldBounds(included) else { return }
        let frames = ids.isEmpty ? groupFrames.map(\.1).reduce(rect) { $0.union($1) } : rect
        viewport.fit(frames, in: bounds.size)
        publishZoom()
    }

    func fitNode(_ id: String) {
        guard let node = node(id) else { return }
        let frame = card(node)
        viewport.center(CGPoint(x: frame.midX, y: frame.midY), at: center)
        needsDisplay = true
    }

    func dismissTransientControls() {
        if marked != nil || action != nil {
            marked = nil
            action = nil
            moving.removeAll()
            needsDisplay = true
        }
    }

    func zoom(_ factor: CGFloat) { zoom(factor, about: center) }

    func openSearch() {
        guard !readOnly else { return }
        let location = CGPoint(x: bounds.midX, y: bounds.midY - 50)
        showSearch(at: location, position: freeSpot(near: viewport.world(location)))
    }

    func add(_ stage: StageDefinition, at point: CGPoint? = nil, connection: GraphEndpoint? = nil) {
        guard !readOnly else { return }
        let topLeft = point ?? freeSpot(near: viewport.world(CGPoint(x: center.x - 70, y: center.y - 35)))
        studio?.add(stage, at: snapped(topLeft), connection: connection)
        needsDisplay = true
    }

    private func freeSpot(near point: CGPoint) -> CGPoint {
        let current = nodes.map(card)
        for row in 0..<5 {
            for column in [0, 1, -1, 2, -2] {
                let spot = snapped(CGPoint(x: max(0, point.x + CGFloat(column) * 212),
                                           y: max(0, point.y + CGFloat(row) * 110)))
                let candidate = CGRect(origin: spot, size: CGSize(width: Self.cardWidth, height: 86))
                if !current.contains(where: { $0.insetBy(dx: -12, dy: -10).intersects(candidate) }) {
                    return spot
                }
            }
        }
        return point
    }

    func markOutput(_ id: String, port: Int) {
        guard !readOnly else { return }
        marked = .output(id, port, wires.first { $0.source == id && $0.port == port }?.target)
        cursor = viewport.world(center)
        updateTrackingAreas()
        window?.makeFirstResponder(self)
        needsDisplay = true
    }

    private func zoom(_ factor: CGFloat, about point: CGPoint) {
        viewport.zoom(viewport.scale * factor, about: point)
        publishZoom()
    }

    private func publishZoom() {
        needsDisplay = true
        let value = Int((viewport.scale * 100).rounded())
        DispatchQueue.main.async { [weak self] in
            guard let navigation = self?.navigation, navigation.percent != value else { return }
            navigation.percent = value
        }
    }

    private func screenPoint(_ event: NSEvent) -> CGPoint { convert(event.locationInWindow, from: nil) }
    private func worldPoint(_ event: NSEvent) -> CGPoint { viewport.world(screenPoint(event)) }

    private func snapped(_ point: CGPoint) -> CGPoint {
        guard navigation?.snap == true else { return point }
        let step = Self.grid / 2
        return CGPoint(x: (point.x / step).rounded() * step, y: (point.y / step).rounded() * step)
    }

    private func showSearch(at location: CGPoint, from endpoint: GraphEndpoint? = nil, position: CGPoint? = nil) {
        guard !readOnly else { return }
        let world = position ?? viewport.world(location)
        navigation?.search = GraphNodeSearch(world: world, screen: location, connection: endpoint)
        marked = nil
        needsDisplay = true
    }

    // MARK: Sockets and geometry

    private func card(_ node: StudioNode) -> CGRect {
        let ports = definitions[node.stage]?.ports.count ?? 0
        let point = moving[node.id] ?? CGPoint(x: node.x, y: node.y)
        return CGRect(origin: point, size: CGSize(width: Self.cardWidth,
                      height: Self.headingHeight + CGFloat(max(2, ports + 1)) * Self.rowHeight + 7))
    }

    private func worldBounds(_ nodes: [StudioNode]) -> CGRect? {
        nodes.map(card).reduce(nil as CGRect?) { previous, rect in previous?.union(rect) ?? rect }
    }

    private var groupFrames: [(StudioGroup, CGRect)] {
        let groups = studio?.workspace.groups ?? []
        return groups.compactMap { group in
            let ids = Set(group.nodes)
            guard let members = worldBounds(nodes.filter { ids.contains($0.id) }) else { return nil }
            return (group, CGRect(x: members.minX - 20, y: members.minY - 40,
                                  width: members.width + 40, height: members.height + 60))
        }
    }

    private func input(_ node: StudioNode) -> CGPoint? {
        guard node.stage != "start", !node.attachment else { return nil }
        let rect = card(node)
        return CGPoint(x: rect.minX, y: rect.minY + Self.headingHeight + 12)
    }

    private func output(_ node: StudioNode, _ index: Int) -> CGPoint {
        let rect = card(node)
        return CGPoint(x: rect.maxX, y: rect.minY + Self.headingHeight + 12 + CGFloat(index) * Self.rowHeight)
    }

    private func promptButton(_ node: StudioNode) -> CGRect? {
        guard definitions[node.stage]?.prompts.isEmpty == false else { return nil }
        let frame = card(node)
        return CGRect(x: frame.maxX - 30, y: frame.minY + 5, width: 23, height: 23)
    }

    private func endpoint(at point: CGPoint) -> GraphEndpoint? {
        let hit = max(9, 7 / viewport.scale)
        for node in nodes.reversed() {
            if let start = input(node), distance(start, point) < hit { return .input(node.id) }
            for port in (definitions[node.stage]?.ports ?? []).indices {
                if distance(output(node, port), point) < hit {
                    return .output(node.id, port, wires.first { $0.source == node.id && $0.port == port }?.target)
                }
            }
        }
        return nil
    }

    private func distance(_ a: CGPoint, _ b: CGPoint) -> CGFloat {
        hypot(a.x - b.x, a.y - b.y)
    }

    private func accepts(_ source: String, _ target: String) -> Bool {
        source != target && node(source) != nil && node(target).flatMap(input) != nil
    }

    private func destination(_ drag: GraphEndpoint, at point: CGPoint) -> GraphEndpoint? {
        if let found = endpoint(at: point) {
            switch (drag, found) {
            case let (.output(source, _, _), .input(target)) where accepts(source, target),
                 let (.input(target), .output(source, _, _)) where accepts(source, target):
                return found
            default: return nil
            }
        }
        if case let .output(source, _, _) = drag,
           let candidate = nodes.reversed().first(where: { card($0).contains(point) && accepts(source, $0.id) }) {
            return .input(candidate.id)
        }
        return nil
    }

    private func connect(_ a: GraphEndpoint, _ b: GraphEndpoint, replacing: StudioLink? = nil) {
        switch (a, b) {
        case let (.output(source, port, _), .input(target)),
             let (.input(target), .output(source, port, _)):
            guard accepts(source, target) else { return }
            studio?.connect(source: source, port: port, target: target, replacing: replacing)
        default: break
        }
    }

    private func linkPath(_ link: StudioLink) -> CGPath? {
        guard let source = node(link.source), let destination = node(link.target), let end = input(destination) else { return nil }
        let start = output(source, link.port)
        let throughOtherNodes = destination.stage == "report" && end.x - start.x > Self.cardWidth && abs(end.y - start.y) < 45
        let lane = throughOtherNodes ? max(card(source).maxY, card(destination).maxY) + (link.port == 0 ? 33 : 20) : nil
        return cable(from: start, to: end, lane: lane)
    }

    private func cable(from: CGPoint, to: CGPoint, lane preferred: CGFloat? = nil) -> CGPath {
        let path = CGMutablePath()
        path.move(to: from)
        if from.x <= to.x && preferred == nil {
            let distance = max((to.x - from.x) * 0.53, 24)
            path.addCurve(to: to, control1: CGPoint(x: from.x + distance, y: from.y),
                          control2: CGPoint(x: to.x - distance, y: to.y))
            return path
        }
        let dy = to.y - from.y
        let lane = preferred ?? (abs(dy) > 95 ? (from.y + to.y) / 2 : max(from.y, to.y) + 65)
        let outX = from.x + 18
        let inX = to.x - 18
        return roundedRoute([from, CGPoint(x: outX, y: from.y), CGPoint(x: outX, y: lane),
                             CGPoint(x: inX, y: lane), CGPoint(x: inX, y: to.y), to])
    }

    private func roundedRoute(_ points: [CGPoint]) -> CGPath {
        let path = CGMutablePath()
        path.move(to: points[0])
        for index in 1..<(points.count - 1) {
            let pivot = points[index]
            let before = points[index - 1]
            let after = points[index + 1]
            func inset(towards point: CGPoint) -> CGPoint {
                let length = distance(pivot, point)
                guard length > 0 else { return pivot }
                let ratio = min(9 / length, 0.5)
                return CGPoint(x: pivot.x + (point.x - pivot.x) * ratio, y: pivot.y + (point.y - pivot.y) * ratio)
            }
            path.addLine(to: inset(towards: before))
            path.addQuadCurve(to: inset(towards: after), control: pivot)
        }
        path.addLine(to: points[points.count - 1])
        return path
    }

    private func hitWire(_ position: CGPoint) -> StudioLink? {
        guard navigation?.links == true else { return nil }
        return wires.reversed().first { link in
            linkPath(link)?.copy(strokingWithWidth: 13 / viewport.scale, lineCap: .round,
                                 lineJoin: .round, miterLimit: 1).contains(position) == true
        }
    }

    // MARK: Pointer and keyboard

    override func mouseDown(with event: NSEvent) {
        window?.makeFirstResponder(self)
        let location = screenPoint(event)
        let position = viewport.world(location)
        cursor = position
        navigation?.search = nil
        if navigation?.minimap == true, mapFrame.contains(location) {
            action = .minimap
            navigateMap(location)
            return
        }
        if !selects {
            beginPan(location)
            return
        }
        if let marked, let target = destination(marked, at: position), !readOnly {
            connect(marked, target)
            self.marked = nil
            needsDisplay = true
            return
        }
        marked = nil
        if let target = nodes.reversed().first(where: { promptButton($0)?.contains(position) == true }) {
            openPrompts?(target.id)
            needsDisplay = true
            return
        }
        let extend = !event.modifierFlags.intersection([.shift, .command]).isEmpty
        if let pin = endpoint(at: position), !readOnly {
            action = .link(position, pin)
        } else if let hit = nodes.reversed().first(where: { card($0).contains(position) }) {
            let current = studio?.selection ?? []
            var chosen = extend || current.contains(hit.id) ? current : []
            if extend && current.contains(hit.id) { chosen.remove(hit.id) } else { chosen.insert(hit.id) }
            studio?.select(chosen, primary: hit.id)
            if chosen.contains(hit.id), !readOnly { prepareMove(position, nodes: chosen) }
        } else if let group = groupFrames.reversed().first(where: { CGRect(x: $0.1.minX, y: $0.1.minY, width: $0.1.width, height: 28).contains(position) }) {
            let chosen = Set(group.0.nodes)
            studio?.select(chosen)
            if !readOnly { prepareMove(position, nodes: chosen) }
        } else if let hit = hitWire(position) {
            studio?.selectWire(hit)
        } else if event.clickCount == 2, !readOnly {
            showSearch(at: location)
        } else {
            let initial = extend ? studio?.selection ?? [] : []
            studio?.select(initial)
            action = .marquee(position, initial, extend)
        }
        needsDisplay = true
    }

    override func mouseDragged(with event: NSEvent) {
        let location = screenPoint(event)
        cursor = viewport.world(location)
        switch action {
        case let .pan(start, offset):
            viewport.offset = CGPoint(x: offset.x + location.x - start.x, y: offset.y + location.y - start.y)
        case let .move(start, origins):
            let dx = cursor.x - start.x
            let dy = cursor.y - start.y
            let minX = origins.values.map(\.x).min() ?? 0
            let maxX = origins.values.map(\.x).max() ?? 0
            let minY = origins.values.map(\.y).min() ?? 0
            let maxY = origins.values.map(\.y).max() ?? 0
            let step: CGFloat = navigation?.snap == true ? Self.grid / 2 : 1
            let x = ((dx / step).rounded() * step).clamped(to: -minX...(4000 - maxX))
            let y = ((dy / step).rounded() * step).clamped(to: -minY...(4000 - maxY))
            moving = origins.mapValues { CGPoint(x: $0.x + x, y: $0.y + y) }
        case .minimap: navigateMap(location)
        case .link, .marquee, nil: break
        }
        needsDisplay = true
    }

    override func mouseUp(with event: NSEvent) {
        let position = worldPoint(event)
        switch action {
        case let .link(start, pin) where !readOnly:
            let moved = distance(start, position) * viewport.scale > 5
            let (origin, replacing) = rewiring(pin, at: position)
            if moved, let target = destination(origin, at: position) {
                connect(origin, target, replacing: replacing)
            } else if moved, !nodes.contains(where: { card($0).insetBy(dx: -8, dy: -8).contains(position) }) {
                showSearch(at: screenPoint(event), from: origin)
            } else if !moved {
                switch pin {
                case let .output(id, port, _):
                    if let link = wires.first(where: { $0.source == id && $0.port == port }) { studio?.selectWire(link) }
                case let .input(id):
                    let incoming = wires.filter { $0.target == id }
                    if incoming.count == 1, let link = incoming.first { studio?.selectWire(link) }
                }
            }
        case .move:
            if !readOnly, !moving.isEmpty { studio?.move(moving) }
            moving.removeAll()
        case let .marquee(start, initial, extend):
            let frame = box(start, position)
            if frame.width * viewport.scale > 4 || frame.height * viewport.scale > 4 {
                let chosen = Set(nodes.filter { frame.intersects(card($0)) }.map(\.id))
                studio?.select(extend && event.modifierFlags.contains(.command) ? initial.symmetricDifference(chosen) : initial.union(chosen))
            }
        case .pan, .minimap, .link, nil: break
        }
        action = nil
        window?.invalidateCursorRects(for: self)
        needsDisplay = true
    }

    private func rewiring(_ pin: GraphEndpoint, at point: CGPoint) -> (GraphEndpoint, StudioLink?) {
        guard case let .input(id) = pin else { return (pin, nil) }
        let incoming = wires.filter { $0.target == id }
        guard incoming.count == 1, let wire = incoming.first else { return (pin, nil) }
        if case .output = destination(pin, at: point) { return (pin, wire) }
        return (.output(wire.source, wire.port, id), nil)
    }

    override func mouseMoved(with event: NSEvent) {
        if marked != nil { cursor = worldPoint(event); needsDisplay = true }
    }

    override func updateTrackingAreas() {
        for track in trackingAreas { removeTrackingArea(track) }
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseMoved, .activeInKeyWindow, .inVisibleRect],
                                      owner: self, userInfo: nil))
        super.updateTrackingAreas()
    }

    override func otherMouseDown(with event: NSEvent) {
        guard event.buttonNumber == 2 else { return super.otherMouseDown(with: event) }
        window?.makeFirstResponder(self)
        beginPan(screenPoint(event))
    }

    override func otherMouseDragged(with event: NSEvent) {
        if event.buttonNumber == 2 { mouseDragged(with: event) }
    }

    override func otherMouseUp(with event: NSEvent) {
        if event.buttonNumber == 2 { mouseUp(with: event) }
    }

    override func scrollWheel(with event: NSEvent) {
        if !event.hasPreciseScrollingDeltas || event.modifierFlags.contains(.option) {
            let exponent = (event.scrollingDeltaY * (event.hasPreciseScrollingDeltas ? 0.008 : 0.055)).clamped(to: -0.3...0.3)
            zoom(exp(exponent), about: screenPoint(event))
        } else {
            viewport.offset.x += event.scrollingDeltaX
            viewport.offset.y += event.scrollingDeltaY
            needsDisplay = true
        }
    }

    override func magnify(with event: NSEvent) {
        zoom(max(0.6, 1 + event.magnification), about: screenPoint(event))
    }

    override func smartMagnify(with event: NSEvent) {
        fit(selection: true)
    }

    override func keyDown(with event: NSEvent) {
        let key = event.charactersIgnoringModifiers ?? ""
        let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        if key == " ", flags.isDisjoint(with: [.command, .control, .option]) {
            spaceHeld = true
            window?.invalidateCursorRects(for: self)
            return
        }
        if flags.contains(.command), handleCommand(key, flags) { return }
        if flags.contains(.command) { return super.keyDown(with: event) }
        switch key {
        case ".": fit(selection: true)
        case "h": navigation?.hand = true
        case "v": navigation?.hand = false
        case "n": openSearch()
        case "=", "+": zoom(1.16)
        case "-": zoom(1 / 1.16)
        case "\u{1b}":
            marked = nil
            navigation?.search = nil
            studio?.select([])
            needsDisplay = true
        case "\u{7f}", "\u{f728}":
            if !readOnly { studio?.deleteSelection() }
        default: super.keyDown(with: event)
        }
    }

    override func keyUp(with event: NSEvent) {
        if event.charactersIgnoringModifiers == " " {
            spaceHeld = false
            window?.invalidateCursorRects(for: self)
        } else { super.keyUp(with: event) }
    }

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        if window?.firstResponder === self, event.modifierFlags.contains(.command),
           handleCommand(event.charactersIgnoringModifiers ?? "", event.modifierFlags) { return true }
        return super.performKeyEquivalent(with: event)
    }

    private func handleCommand(_ key: String, _ flags: NSEvent.ModifierFlags) -> Bool {
        if key == "a" { studio?.select(Set(nodes.map(\.id))); return true }
        if key == "c" { copyNodes(); return true }
        guard !readOnly else { return false }
        switch key.lowercased() {
        case "z": flags.contains(.shift) ? studio?.redo() : studio?.undo()
        case "y": studio?.redo()
        case "g": studio?.groupSelection()
        case "v": pasteNodes()
        default: return false
        }
        needsDisplay = true
        return true
    }

    private func copyNodes() {
        guard let fragment = studio?.copySelection(), let data = try? JSONEncoder().encode(fragment) else { return }
        let clipboard = NSPasteboard.general
        clipboard.clearContents()
        clipboard.setData(data, forType: Self.clipboardType)
    }

    private func pasteNodes(at location: CGPoint? = nil) {
        guard let data = NSPasteboard.general.data(forType: Self.clipboardType),
              data.count <= 512 * 1024, let fragment = try? JSONDecoder().decode(GraphClipboard.self, from: data) else { return }
        let position = viewport.world(location ?? center)
        let placement = location == nil
            ? freeSpot(near: CGPoint(x: position.x - Self.cardWidth / 2, y: position.y - 40))
            : snapped(position)
        studio?.paste(fragment, at: placement)
    }

    override func menu(for event: NSEvent) -> NSMenu? {
        let point = worldPoint(event)
        contextPoint = screenPoint(event)
        let menu = NSMenu()
        if let hit = nodes.reversed().first(where: { card($0).contains(point) }) {
            if studio?.selection.contains(hit.id) != true { studio?.select([hit.id]) }
            if promptButton(hit) != nil {
                menu.addItem(actionItem("打开／关闭提示词", #selector(promptMenu), object: hit.id))
            }
            menu.addItem(actionItem("复制所选节点", #selector(copyMenu)))
            if !readOnly {
                menu.addItem(actionItem("将选中节点装入分组", #selector(groupMenu)))
                if hit.stage != "start" || (studio?.selection.count ?? 0) > 1 {
                    menu.addItem(actionItem("删除所选", #selector(deleteMenu)))
                }
            }
            menu.addItem(actionItem("适配选中节点", #selector(fitSelectedMenu)))
        } else if let hit = hitWire(point) {
            studio?.selectWire(hit)
            if !readOnly { menu.addItem(actionItem("断开连线", #selector(deleteMenu))) }
        } else if let group = groupFrames.reversed().first(where: { $0.1.contains(point) }) {
            let id = group.0.id
            studio?.select(Set(group.0.nodes))
            if !readOnly {
                menu.addItem(actionItem("重命名分组…", #selector(renameGroupMenu), object: id))
                menu.addItem(actionItem("移除分组框", #selector(removeGroupMenu), object: id))
            }
            menu.addItem(actionItem("适配分组", #selector(fitSelectedMenu)))
        } else {
            if !readOnly {
                menu.addItem(actionItem("搜索节点…", #selector(searchMenu)))
                if NSPasteboard.general.availableType(from: [Self.clipboardType]) != nil {
                    menu.addItem(actionItem("粘贴节点", #selector(pasteMenu)))
                }
            }
            menu.addItem(actionItem("适配整个画布", #selector(fitMenu)))
        }
        return menu.items.isEmpty ? nil : menu
    }

    private func actionItem(_ title: String, _ action: Selector, object: String? = nil) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: action, keyEquivalent: "")
        item.target = self
        item.representedObject = object
        return item
    }

    @objc private func searchMenu() { showSearch(at: contextPoint) }
    @objc private func promptMenu(_ item: NSMenuItem) {
        if let id = item.representedObject as? String { openPrompts?(id) }
    }
    @objc private func copyMenu() { copyNodes() }
    @objc private func pasteMenu() { pasteNodes(at: contextPoint) }
    @objc private func fitMenu() { fit() }
    @objc private func fitSelectedMenu() { fit(selection: true) }
    @objc private func groupMenu() { studio?.groupSelection() }
    @objc private func deleteMenu() { studio?.deleteSelection() }
    @objc private func removeGroupMenu(_ item: NSMenuItem) {
        if let id = item.representedObject as? String { studio?.editGroup(id, title: nil) }
    }
    @objc private func renameGroupMenu(_ item: NSMenuItem) {
        guard let id = item.representedObject as? String,
              let group = studio?.workspace.groups?.first(where: { $0.id == id }) else { return }
        let alert = NSAlert()
        alert.messageText = "重命名分组"
        let input = NSTextField(string: group.name)
        input.frame.size = CGSize(width: 270, height: 24)
        alert.accessoryView = input
        alert.addButton(withTitle: "保存")
        alert.addButton(withTitle: "取消")
        if alert.runModal() == .alertFirstButtonReturn { studio?.editGroup(id, title: input.stringValue) }
    }

    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        availableDrop(sender) == nil ? [] : .copy
    }

    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        guard let stage = availableDrop(sender) else { return false }
        add(stage, at: viewport.world(convert(sender.draggingLocation, from: nil)))
        return true
    }

    private func availableDrop(_ sender: NSDraggingInfo) -> StageDefinition? {
        guard !readOnly, let value = sender.draggingPasteboard.string(forType: .string),
              value.hasPrefix(GraphNavigation.dragPrefix) else { return nil }
        let identifier = String(value.dropFirst(GraphNavigation.dragPrefix.count))
        guard !["start", "parse"].contains(identifier) else { return nil }
        return definitions[identifier]
    }

    private func prepareMove(_ point: CGPoint, nodes IDs: Set<String>) {
        let origins = Dictionary(uniqueKeysWithValues: nodes.filter { IDs.contains($0.id) }.map { ($0.id, card($0).origin) })
        action = .move(point, origins)
    }

    private func beginPan(_ point: CGPoint) {
        action = .pan(point, viewport.offset)
        NSCursor.closedHand.set()
    }

    private func box(_ a: CGPoint, _ b: CGPoint) -> CGRect {
        CGRect(x: min(a.x, b.x), y: min(a.y, b.y), width: abs(a.x - b.x), height: abs(a.y - b.y))
    }

    // MARK: Drawing

    override func draw(_ dirtyRect: NSRect) {
        guard let context = NSGraphicsContext.current?.cgContext else { return }
        NSColor(named: .background, in: effectiveAppearance).setFill()
        bounds.fill()
        drawGrid(context)
        context.saveGState()
        context.translateBy(x: viewport.offset.x, y: viewport.offset.y)
        context.scaleBy(x: viewport.scale, y: viewport.scale)
        drawGroups()
        if navigation?.links == true {
            drawBindings(context)
            drawWires(context)
        }
        for node in nodes { drawNode(node, context) }
        drawActive(context)
        context.restoreGState()
        if navigation?.minimap == true { drawMinimap(context) }
    }

    private func drawGrid(_ context: CGContext) {
        var every = Self.grid * viewport.scale
        while every < 12 { every *= 2 }
        let x0 = viewport.offset.x.truncatingRemainder(dividingBy: every)
        let y0 = viewport.offset.y.truncatingRemainder(dividingBy: every)
        context.setFillColor(NSColor.secondaryLabelColor.withAlphaComponent(0.32).cgColor)
        for x in stride(from: x0, to: bounds.width, by: every) {
            for y in stride(from: y0, to: bounds.height, by: every) {
                context.fillEllipse(in: CGRect(x: x, y: y, width: 1.45, height: 1.45))
            }
        }
    }

    private func drawGroups() {
        for (group, frame) in groupFrames {
            let selected = Set(group.nodes).isSubset(of: studio?.selection ?? [])
            let outline = NSBezierPath(roundedRect: frame, xRadius: 9, yRadius: 9)
            NSColor.systemIndigo.withAlphaComponent(0.08).setFill()
            outline.fill()
            NSColor.systemIndigo.withAlphaComponent(selected ? 0.90 : 0.45).setStroke()
            outline.lineWidth = selected ? 2 : 1
            outline.stroke()
            text(group.name, at: CGRect(x: frame.minX + 12, y: frame.minY + 7, width: frame.width - 24, height: 20),
                 size: 13, color: .labelColor, weight: .semibold)
        }
    }

    private func drawWires(_ context: CGContext) {
        for wire in wires {
            guard let path = linkPath(wire), let source = node(wire.source), let target = node(wire.target) else { continue }
            let selected = studio?.selectedLink == wire.id
            let typed = definitions[source.stage]?.ports.count == 2
            let back = (source.stage == "feedback" && target.stage == "runner") || (source.stage == "wait" && target.stage == "poll")
            let color: NSColor = selected ? .systemIndigo : (back ? .systemPurple : (typed ? (wire.port == 0 ? .systemTeal : .systemOrange) : .secondaryLabelColor))
            if selected {
                stroke(path, using: context, color: .systemIndigo.withAlphaComponent(0.24), width: 9)
            }
            stroke(path, using: context, color: color,
                   width: selected ? 3.5 : 2.3, dash: back ? [7, 5] : [])
            if let end = input(target) {
                let marker = CGMutablePath()
                marker.move(to: CGPoint(x: end.x - 6, y: end.y))
                marker.addLine(to: CGPoint(x: end.x - 12, y: end.y - 4))
                marker.addLine(to: CGPoint(x: end.x - 12, y: end.y + 4))
                marker.closeSubpath()
                context.setFillColor(color.cgColor)
                context.addPath(marker)
                context.fillPath()
            }
        }
    }

    private func drawBindings(_ context: CGContext) {
        guard let studio else { return }
        let definitions = self.definitions
        for node in nodes where node.attachment && node.enabled {
            let destinations: [StudioNode]
            if node.stage == "hook" {
                destinations = nodes.filter { studio.hookBindings[node.id]?[$0.id] != nil }
            } else {
                destinations = nodes.filter { target in definitions[target.stage]?.prompts.contains { node.targets.contains($0) } == true }
            }
            let start = card(node)
            for target in destinations {
                let end = card(target)
                let forward = start.midX < end.midX
                let a = CGPoint(x: forward ? start.maxX : start.minX, y: start.midY)
                let b = CGPoint(x: forward ? end.minX : end.maxX, y: end.midY)
                let x = (a.x + b.x) / 2
                let path = CGMutablePath()
                path.move(to: a)
                path.addCurve(to: b, control1: CGPoint(x: x, y: a.y), control2: CGPoint(x: x, y: b.y))
                let focused = studio.selection.contains(node.id) || studio.selection.contains(target.id)
                let color: NSColor = node.stage == "hook" ? .systemPink : .systemMint
                stroke(path, using: context, color: color.withAlphaComponent(focused ? 0.93 : 0.64),
                       width: focused ? 2.5 : 1.65, dash: [3, 6])
            }
        }
    }

    private func drawNode(_ node: StudioNode, _ context: CGContext) {
        guard let stage = definitions[node.stage] else { return }
        let frame = card(node)
        let selected = studio?.selection.contains(node.id) == true
        let active = run?.running == true && run?.currentNode == node.id
        let visited = run?.visitedNodes.contains(node.id) == true
        let color = NSColor(stage.color).withAlphaComponent(node.extensionNode && !node.enabled ? 0.42 : 1)

        let round = NSBezierPath(roundedRect: frame, xRadius: 9, yRadius: 9)
        NSGraphicsContext.saveGraphicsState()
        let shadow = NSShadow()
        shadow.shadowColor = NSColor.black.withAlphaComponent(selected ? 0.24 : 0.12)
        shadow.shadowOffset = CGSize(width: 0, height: -2)
        shadow.shadowBlurRadius = selected ? 8 : 4
        shadow.set()
        NSColor(named: .node, in: effectiveAppearance).setFill()
        round.fill()
        NSGraphicsContext.restoreGraphicsState()

        NSGraphicsContext.saveGraphicsState()
        round.addClip()
        color.withAlphaComponent(0.17).setFill()
        CGRect(x: frame.minX, y: frame.minY, width: frame.width, height: Self.headingHeight).fill()
        NSGraphicsContext.restoreGraphicsState()

        let appearance = active ? NSColor.systemBlue : (selected ? .systemIndigo : color.withAlphaComponent(0.35))
        appearance.setStroke()
        round.lineWidth = active || selected ? 2.7 : 1.15
        round.stroke()

        if let icon = NSImage(systemSymbolName: stage.icon, accessibilityDescription: nil)?
            .withSymbolConfiguration(.init(pointSize: 15, weight: .semibold).applying(.init(paletteColors: [color]))) {
            icon.draw(in: CGRect(x: frame.minX + 9, y: frame.minY + 8, width: 18, height: 18))
        }
        let button = promptButton(node)
        text(node.name, at: CGRect(x: frame.minX + 33, y: frame.minY + 8, width: frame.width - (button == nil ? 55 : 68), height: 20),
             size: 13.0, color: .labelColor, weight: .semibold)

        if let button {
            let backing = NSBezierPath(roundedRect: button, xRadius: 5, yRadius: 5)
            NSColor.labelColor.withAlphaComponent(0.09).setFill()
            backing.fill()
            if let icon = NSImage(systemSymbolName: "text.alignleft", accessibilityDescription: nil)?
                .withSymbolConfiguration(.init(pointSize: 12, weight: .semibold).applying(.init(paletteColors: [.labelColor]))) {
                icon.draw(in: button.insetBy(dx: 5, dy: 5))
            }
        }
        if active || visited {
            let point = CGPoint(x: frame.maxX - 12, y: frame.minY + (button == nil ? 16 : 28))
            socket(point, color: .systemBlue, filled: true, context, radius: active ? 4.8 : 3.2)
        }
        if node.attachment {
            let caption = node.stage == "hook" ? "\(studio?.hookBindings[node.id]?.count ?? 0) 个触发目标" : "\(node.targets.count) 个绑定角色"
            text(node.enabled ? caption : "已停用", at: CGRect(x: frame.minX + 11, y: frame.minY + 45, width: frame.width - 22, height: 23),
                 size: 12, color: .secondaryLabelColor)
        } else {
            if let pin = input(node) {
                let connected = wires.contains { $0.target == node.id }
                socket(pin, color: color, filled: connected, context)
                text("输入", at: CGRect(x: pin.x + 10, y: pin.y - 7, width: 48, height: 17),
                     size: 10.5, color: .secondaryLabelColor)
            }
            for (port, name) in stage.ports.enumerated() {
                let pin = output(node, port)
                let connected = wires.contains { $0.source == node.id && $0.port == port }
                let tint = stage.ports.count == 2 ? (port == 0 ? NSColor.systemTeal : .systemOrange) : color
                socket(pin, color: tint, filled: connected, context)
                text(name, at: CGRect(x: pin.x - 91, y: pin.y - 7, width: 81, height: 17),
                     size: 10.5, color: .secondaryLabelColor, alignment: .right)
            }
        }
    }

    private func drawActive(_ context: CGContext) {
        if case let .marquee(start, _, _) = action {
            let rect = box(start, cursor)
            context.setFillColor(NSColor.systemIndigo.withAlphaComponent(0.13).cgColor)
            context.fill(rect)
            context.setStrokeColor(NSColor.systemIndigo.cgColor)
            context.setLineWidth(1.2 / viewport.scale)
            context.stroke(rect)
        }
        var drag = marked
        if case let .link(start, pin) = action, distance(start, cursor) * viewport.scale > 4 {
            drag = rewiring(pin, at: cursor).0
        }
        guard let drag else { return }
        let destination = destination(drag, at: cursor)
        let color: NSColor = destination != nil ? .systemGreen : .systemIndigo
        let end: CGPoint
        switch destination {
        case let .input(id): end = node(id).flatMap(input) ?? cursor
        case let .output(id, port, _): end = node(id).map { output($0, port) } ?? cursor
        case nil: end = cursor
        }
        let path: CGPath
        switch drag {
        case let .output(id, port, _):
            guard let node = node(id) else { return }
            path = cable(from: output(node, port), to: end)
        case let .input(id):
            guard let pin = node(id).flatMap(input) else { return }
            path = cable(from: end, to: pin)
        }
        stroke(path, using: context, color: color, width: 3.25)
        socket(end, color: color, filled: true, context, radius: 5)
    }

    private func socket(_ center: CGPoint, color: NSColor, filled: Bool, _ context: CGContext, radius: CGFloat = 4.9) {
        let circle = CGRect(x: center.x - radius, y: center.y - radius, width: radius * 2, height: radius * 2)
        context.setFillColor((filled ? color : NSColor(named: .node, in: effectiveAppearance)).cgColor)
        context.fillEllipse(in: circle)
        context.setStrokeColor(color.cgColor)
        context.setLineWidth(1.6)
        context.strokeEllipse(in: circle)
    }

    private func stroke(_ path: CGPath, using context: CGContext, color: NSColor, width: CGFloat, dash: [CGFloat] = []) {
        context.saveGState()
        context.setStrokeColor(color.cgColor)
        context.setLineWidth(width)
        context.setLineCap(.round)
        context.setLineJoin(.round)
        context.setLineDash(phase: 0, lengths: dash)
        context.addPath(path)
        context.strokePath()
        context.restoreGState()
    }

    private func text(_ string: String, at rect: CGRect, size: CGFloat, color: NSColor,
                      weight: NSFont.Weight = .regular, alignment: NSTextAlignment = .left) {
        let style = NSMutableParagraphStyle()
        style.lineBreakMode = .byTruncatingTail
        style.alignment = alignment
        NSAttributedString(string: string, attributes: [
            .font: NSFont.systemFont(ofSize: size, weight: weight), .foregroundColor: color, .paragraphStyle: style,
        ]).draw(with: rect, options: [.usesLineFragmentOrigin, .truncatesLastVisibleLine])
    }

    private var mapFrame: CGRect { CGRect(x: max(8, bounds.maxX - 183), y: max(8, bounds.maxY - 151), width: 168, height: 104) }

    private func mapGeometry() -> (CGRect, CGFloat)? {
        guard let graph = worldBounds(nodes) else { return nil }
        let expanded = graph.insetBy(dx: -30, dy: -30)
        let available = mapFrame.insetBy(dx: 9, dy: 9)
        let scale = min(available.width / expanded.width, available.height / expanded.height)
        let mapContent = CGRect(x: available.midX - expanded.width * scale / 2,
                                y: available.midY - expanded.height * scale / 2,
                                width: expanded.width * scale, height: expanded.height * scale)
        return (CGRect(x: mapContent.minX - expanded.minX * scale,
                       y: mapContent.minY - expanded.minY * scale, width: 0, height: 0), scale)
    }

    private func drawMinimap(_ context: CGContext) {
        guard let (mapOrigin, scale) = mapGeometry() else { return }
        let background = NSBezierPath(roundedRect: mapFrame, xRadius: 9, yRadius: 9)
        NSColor(named: .node, in: effectiveAppearance).withAlphaComponent(0.94).setFill()
        background.fill()
        NSColor.separatorColor.setStroke()
        background.stroke()
        context.saveGState()
        context.clip(to: mapFrame.insetBy(dx: 3, dy: 3))
        func scaled(_ world: CGRect) -> CGRect {
            CGRect(x: world.minX * scale + mapOrigin.minX, y: world.minY * scale + mapOrigin.minY,
                   width: world.width * scale, height: world.height * scale)
        }
        for node in nodes {
            guard let definition = definitions[node.stage] else { continue }
            context.setFillColor(NSColor(definition.color).withAlphaComponent(0.62).cgColor)
            context.fill(scaled(card(node)))
        }
        let topLeft = viewport.world(.zero)
        let visible = CGRect(origin: topLeft, size: CGSize(width: bounds.width / viewport.scale, height: bounds.height / viewport.scale))
        let indicator = scaled(visible)
        context.setFillColor(NSColor.systemIndigo.withAlphaComponent(0.12).cgColor)
        context.fill(indicator)
        context.setStrokeColor(NSColor.systemIndigo.withAlphaComponent(0.82).cgColor)
        context.setLineWidth(1.5)
        context.stroke(indicator)
        context.restoreGState()
    }

    private func navigateMap(_ point: CGPoint) {
        guard let (origin, scale) = mapGeometry() else { return }
        let world = CGPoint(x: (point.x - origin.minX) / scale, y: (point.y - origin.minY) / scale)
        viewport.center(world, at: center)
        needsDisplay = true
    }
}

private final class AccessibleGraphNode: NSAccessibilityElement {
    var activate: (() -> Void)?

    override func accessibilityPerformPress() -> Bool {
        activate?()
        return activate != nil
    }
}

private extension NSColor {
    enum GraphColor { case background, node }

    convenience init(named key: GraphColor, in appearance: NSAppearance) {
        let dark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
        switch key {
        case .background: self.init(white: dark ? 0.104 : 0.938, alpha: 1)
        case .node: self.init(white: dark ? 0.166 : 0.995, alpha: 1)
        }
    }
}
