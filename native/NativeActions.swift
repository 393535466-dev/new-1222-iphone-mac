import AppKit
import ApplicationServices
import CoreAudio
import AudioToolbox

@MainActor
final class NativeActions {
    private struct HeldButton {
        let count: Int64
        let origin: CGPoint
        let began: TimeInterval
        var dragged = false
    }
    private var buttons: [String: HeldButton] = [:]
    private var clickHistory: [String: (time: TimeInterval, point: CGPoint, count: Int64)] = [:]
    private var catalog: [String: (String, URL)] = [:]
    private var catalogDate = Date.distantPast
    private var iconCache: [String: String] = [:]
    private var shortcuts: [UUID: Process] = [:]
    var paused = false
    var weChatSendShortcut: WeChatSendShortcut = .returnKey
    var onLog: ((String) -> Void)?

    private func result(_ ok: Bool, _ message: String, _ data: [String: Any] = [:], verified: Bool = false) -> [String: Any] {
        ["ok": ok, "message": message, "data": data, "verification": verified ? "verified" : "unverified"]
    }
    private func finite(_ value: Any?) -> Double? {
        guard let n = value as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID(), n.doubleValue.isFinite else { return nil }
        return n.doubleValue
    }
    private func inputAllowed() -> Bool { AXIsProcessTrusted() && !paused }
    private var location: CGPoint { CGEvent(source: nil)?.location ?? .zero }
    private func postMouse(_ type: CGEventType, _ button: CGMouseButton, at point: CGPoint, clickCount: Int64 = 0) -> Bool {
        guard let e = CGEvent(mouseEventSource: nil, mouseType: type, mouseCursorPosition: point, mouseButton: button) else { return false }
        e.setIntegerValueField(.mouseEventClickState, value: clickCount)
        e.post(tap: .cghidEventTap)
        return true
    }
    @discardableResult
    func releaseInput() -> Bool {
        let p = location
        for name in Array(buttons.keys) {
            guard let held = buttons[name] else { continue }
            let button: CGMouseButton = name == "left" ? .left : .right
            let type: CGEventType = name == "left" ? .leftMouseUp : .rightMouseUp
            if postMouse(type, button, at: p, clickCount: held.count) { buttons.removeValue(forKey: name) }
        }
        clickHistory.removeAll()
        return buttons.isEmpty
    }
    func shutdown() {
        releaseInput()
        for process in shortcuts.values where process.isRunning { process.terminate() }
    }

    func execute(_ a: [String: Any]) async -> [String: Any] {
        guard let op = a["op"] as? String else { return result(false, "缺少动作名称。") }
        if op == "input.release" {
            let released = releaseInput()
            return result(released, released ? "已发送释放远程按住按钮的事件。" : "部分鼠标释放事件创建失败，已保留记录等待重试。")
        }
        if paused && !["status", "apps.list", "apps.icons", "apps.front", "volume.get"].contains(op) {
            return result(false, "电脑控制已暂停，请在 Mac 菜单栏恢复。")
        }
        switch op {
        case "status":
            return result(true, "已读取本机状态。", ["permissions": ["accessibility": AXIsProcessTrusted()], "paused": paused, "host": Host.current().localizedName ?? "Mac"], verified: true)
        case "pointer.move":
            guard inputAllowed() else { return permissionFailure() }
            guard let dx = finite(a["dx"]), let dy = finite(a["dy"]), abs(dx) <= 10000, abs(dy) <= 10000 else { return result(false, "鼠标位移无效。") }
            var p = location
            p.x += dx; p.y += dy
            var displays = [CGDirectDisplayID](repeating: 0, count: 32)
            var count: UInt32 = 0
            if CGGetActiveDisplayList(UInt32(displays.count), &displays, &count) == .success {
                let bounds = displays.prefix(Int(count)).map { CGDisplayBounds($0) }
                if !bounds.contains(where: { $0.contains(p) }), let nearest = bounds.min(by: { distance(p, $0) < distance(p, $1) }) {
                    p.x = min(max(p.x, nearest.minX), nearest.maxX - 1)
                    p.y = min(max(p.y, nearest.minY), nearest.maxY - 1)
                }
            }
            for name in Array(buttons.keys) {
                if let held = buttons[name], hypot(p.x - held.origin.x, p.y - held.origin.y) > 4 {
                    buttons[name]?.dragged = true
                }
            }
            let type: CGEventType = buttons["left"] != nil ? .leftMouseDragged : (buttons["right"] != nil ? .rightMouseDragged : .mouseMoved)
            let button: CGMouseButton = buttons["left"] != nil ? .left : .right
            let sent = postMouse(type, button, at: p)
            return result(sent, sent ? "已发送鼠标移动事件，实际效果尚未核验。" : "无法创建鼠标移动事件。")
        case "pointer.button":
            guard inputAllowed() else { return permissionFailure() }
            guard let button = a["button"] as? String, ["left", "right"].contains(button), let state = a["state"] as? String, ["down", "up", "click"].contains(state) else { return result(false, "鼠标按钮或状态无效。") }
            let b: CGMouseButton = button == "left" ? .left : .right
            let down: CGEventType = button == "left" ? .leftMouseDown : .rightMouseDown
            let up: CGEventType = button == "left" ? .leftMouseUp : .rightMouseUp
            let p = location
            if buttons[button] != nil && state == "down" { return result(true, "该按钮已由远程按住，没有重复发送按下事件。") }
            if buttons[button] != nil && state == "click" { return result(false, "该按钮仍处于拖动状态，请先释放再点击。") }
            if state == "down" || state == "click" {
                let now = ProcessInfo.processInfo.systemUptime
                var count: Int64 = 1
                if let previous = clickHistory[button], now - previous.time <= NSEvent.doubleClickInterval,
                   hypot(p.x - previous.point.x, p.y - previous.point.y) <= 4, previous.count < 3 {
                    count = previous.count + 1
                }
                guard postMouse(down, b, at: p, clickCount: count) else { return result(false, "无法创建鼠标按下事件。") }
                buttons[button] = HeldButton(count: count, origin: p, began: now)
            }
            if state == "up" || state == "click" {
                guard let held = buttons[button] else { return result(true, "该按钮当前没有远程按住状态。") }
                guard postMouse(up, b, at: p, clickCount: held.count) else {
                    return result(false, "无法创建鼠标释放事件；已保留按住记录，将在暂停或断连时重试释放。")
                }
                buttons.removeValue(forKey: button)
                if !held.dragged && hypot(p.x - held.origin.x, p.y - held.origin.y) <= 4 {
                    clickHistory[button] = (held.began, p, held.count)
                } else { clickHistory.removeValue(forKey: button) }
            }
            return result(true, "已发送鼠标按钮事件，实际效果尚未核验。")
        case "pointer.scroll":
            guard inputAllowed() else { return permissionFailure() }
            guard let dx = finite(a["dx"]), let dy = finite(a["dy"]), abs(dx) <= 10000, abs(dy) <= 10000 else { return result(false, "滚动距离无效。") }
            guard let e = CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 2, wheel1: Int32(dy.rounded()), wheel2: Int32(dx.rounded()), wheel3: 0) else { return result(false, "无法创建滚动事件。") }
            e.post(tap: .cghidEventTap)
            return result(true, "已发送滚动事件，实际效果尚未核验。")
        case "keyboard.key":
            guard let key = a["key"] as? String else { return result(false, "缺少按键。") }
            guard a["modifiers"] == nil || a["modifiers"] is [String] else { return result(false, "组合键格式无效。") }
            return sendKey(key, modifiers: a["modifiers"] as? [String] ?? [])
        case "dialog.send":
            // The local native test bridge can inspect the route without sending.
            let preview = a["_qaPreview"] as? Bool == true
            guard !preview || ProcessInfo.processInfo.environment["REBUILD_SERVER_EXECUTABLE"] != nil else {
                return result(false, "不支持该发送参数。")
            }
            return await sendCurrentDialog(expectedAppID: a["appID"] as? String, preview: preview)
        case "keyboard.text":
            guard inputAllowed() else { return permissionFailure() }
            guard let text = a["text"] as? String, text.utf8.count <= 65536 else { return result(false, "文本无效或超过 64KB。") }
            let units = Array(text.utf16)
            var start = 0
            while start < units.count {
                var end = min(start + 128, units.count)
                if end < units.count && (0xD800...0xDBFF).contains(units[end - 1]) { end -= 1 }
                let chunk = Array(units[start..<end])
                guard let down = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: true), let up = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: false) else { return result(false, "无法创建文本输入事件，已发送部分文本。") }
                down.flags = []; up.flags = []
                chunk.withUnsafeBufferPointer { buffer in
                    down.keyboardSetUnicodeString(stringLength: buffer.count, unicodeString: buffer.baseAddress)
                    up.keyboardSetUnicodeString(stringLength: buffer.count, unicodeString: buffer.baseAddress)
                }
                down.post(tap: .cghidEventTap); up.post(tap: .cghidEventTap)
                start = end
            }
            return result(true, "已原样发送文本，没有附加回车；目标应用接收情况尚未核验。", ["characters": text.count])
        case "clipboard.get":
            let text = NSPasteboard.general.string(forType: .string)
            return result(true, text == nil ? "剪贴板当前没有文本。" : "已读取剪贴板文本。", ["text": text as Any? ?? NSNull()], verified: true)
        case "clipboard.set":
            guard let text = a["text"] as? String, text.utf8.count <= 65536 else { return result(false, "剪贴板文本无效或超过 64KB。") }
            NSPasteboard.general.clearContents()
            let set = NSPasteboard.general.setString(text, forType: .string)
            let confirmed = set && NSPasteboard.general.string(forType: .string) == text
            return result(set, set ? "已写入剪贴板。" : "无法写入剪贴板。", verified: confirmed)
        case "apps.list": return result(true, "已读取常用安装目录及当前运行的应用。", ["apps": appList(), "coverage": "常用安装目录及正在运行的应用；安装目录最多缓存60秒"], verified: true)
        case "apps.icons":
            guard let ids = a["appIDs"] as? [String], (1...9).contains(ids.count), Set(ids).count == ids.count,
                  ids.allSatisfy({ $0.range(of: "^[A-Za-z0-9_.-]{1,255}$", options: .regularExpression) != nil }) else {
                return result(false, "每次只能读取当前九宫格中一至九个应用图标。")
            }
            let icons: [[String: Any]] = ids.map { id in
                let url = NSRunningApplication.runningApplications(withBundleIdentifier: id).first?.bundleURL ?? applicationURL(id)
                let icon = url.flatMap { smallAppIcon(at: $0) }
                return ["id": id, "icon": icon as Any? ?? NSNull()]
            }
            return result(true, "已读取当前页面的应用图标。", ["icons": icons], verified: true)
        case "apps.front":
            guard let app = NSWorkspace.shared.frontmostApplication else { return result(false, "无法确定前台应用。") }
            return result(true, "已读取前台应用。", ["app": appInfo(app)], verified: true)
        case "app.open", "app.hide", "app.quit":
            guard let id = a["appID"] as? String, !id.isEmpty, id != Bundle.main.bundleIdentifier else { return result(false, "应用标识无效，或正在尝试控制本应用。") }
            let running = NSRunningApplication.runningApplications(withBundleIdentifier: id)
            if op == "app.hide" {
                guard !running.isEmpty else { return result(false, "该应用当前没有运行。") }
                let accepted = running.map { $0.hide() }.allSatisfy { $0 }
                return result(accepted, accepted ? "已请求隐藏应用。" : "应用拒绝隐藏请求。", verified: accepted && running.allSatisfy { $0.isHidden })
            }
            if op == "app.quit" {
                guard !running.isEmpty else { return result(true, "该应用当前没有运行。", verified: true) }
                let accepted = running.map { $0.terminate() }.allSatisfy { $0 }
                return result(accepted, accepted ? "已请求退出应用；未保存文档可能需要在 Mac 上确认。" : "应用未接受退出请求。", verified: accepted && running.allSatisfy { $0.isTerminated })
            }
            guard let url = applicationURL(id) else { return result(false, "没有找到该应用。") }
            let error = await openApplication(url)
            if let error { return result(false, "打开应用失败：\(error)") }
            return result(true, "已打开应用。", ["appID": id], verified: !NSRunningApplication.runningApplications(withBundleIdentifier: id).isEmpty)
        case "url.open":
            guard let raw = a["url"] as? String, raw.utf8.count <= 8192, let url = URL(string: raw), let scheme = url.scheme?.lowercased(), ["https", "http", "mailto"].contains(scheme), url.user == nil, url.password == nil, scheme == "mailto" || (url.host != nil && !url.host!.isEmpty) else { return result(false, "只支持有效的 HTTP、HTTPS 或邮件链接。") }
            guard a["appID"] == nil || a["appID"] is String else { return result(false, "指定应用的标识格式无效。") }
            if let id = a["appID"] as? String {
                guard let app = applicationURL(id) else { return result(false, "没有找到指定应用。") }
                let error = await openURL(url, with: app)
                return result(error == nil, error.map { "打开链接失败：\($0)" } ?? "已交给指定应用打开链接，页面内容尚未核验。")
            }
            let accepted = NSWorkspace.shared.open(url)
            return result(accepted, accepted ? "已交给系统打开链接，页面内容尚未核验。" : "系统无法打开此链接。")
        case "file.open":
            guard let path = a["path"] as? String, path.hasPrefix("/"), path.utf8.count <= 8192,
                  ["pdf", "txt", "docx", "xlsx", "png", "jpg"].contains(URL(fileURLWithPath: path).pathExtension.lowercased()),
                  let values = try? URL(fileURLWithPath: path).resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey]),
                  values.isRegularFile == true, values.isSymbolicLink != true else {
                return result(false, "只能打开本次查找结果中支持的普通文件。")
            }
            let accepted = NSWorkspace.shared.open(URL(fileURLWithPath: path))
            return result(accepted, accepted ? "已交给系统打开文件，文档窗口尚未核验。" : "系统未接受打开文件请求。")
        case "files.dates":
            guard let paths = a["paths"] as? [String], paths.count <= 500,
                  paths.allSatisfy({ $0.hasPrefix("/") && $0.utf8.count <= 8192 }) else {
                return result(false, "文件时间读取请求无效或超出上限。")
            }
            let entries: [[String: Any]] = paths.map { path in
                let value = try? URL(fileURLWithPath: path).resourceValues(forKeys: [.addedToDirectoryDateKey])
                return ["path": path, "added": value?.addedToDirectoryDate.map { $0.timeIntervalSince1970 } as Any? ?? NSNull()]
            }
            return result(true, "已读取文件添加时间。", ["entries": entries], verified: true)
        case "folder.open":
            guard let name = a["name"] as? String else { return result(false, "缺少文件夹名称。") }
            let directory: URL?
            switch name {
            case "home": directory = FileManager.default.homeDirectoryForCurrentUser
            case "desktop": directory = FileManager.default.urls(for: .desktopDirectory, in: .userDomainMask).first
            case "documents": directory = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first
            case "downloads": directory = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first
            default: directory = nil
            }
            guard let directory, FileManager.default.fileExists(atPath: directory.path) else { return result(false, "该文件夹不存在或不在允许的列表中。") }
            let accepted = NSWorkspace.shared.open(directory)
            return result(accepted, accepted ? "已请求在访达打开文件夹，窗口状态尚未核验。" : "无法打开文件夹。")
        case "system.key":
            guard let name = a["name"] as? String, let shortcut = Self.systemKeys[name] else { return result(false, "不支持这个系统操作。") }
            return sendKey(shortcut.0, modifiers: shortcut.1)
        case "media.key":
            guard inputAllowed() else { return permissionFailure() }
            guard let name = a["key"] as? String, let code = ["playPause": 16, "next": 17, "previous": 18][name] else { return result(false, "不支持这个媒体按键。") }
            for state in [0xA, 0xB] {
                guard let e = NSEvent.otherEvent(with: .systemDefined, location: .zero, modifierFlags: NSEvent.ModifierFlags(rawValue: UInt(state << 8)), timestamp: 0, windowNumber: 0, context: nil, subtype: 8, data1: (code << 16) | (state << 8), data2: -1)?.cgEvent else { return result(false, "无法创建媒体按键。") }
                e.post(tap: .cghidEventTap)
            }
            return result(true, "已发送媒体按键，播放器响应尚未核验。")
        case "volume.get": return volume(action: nil)
        case "volume.set": return volume(action: a)
        case "shortcut.run":
            guard let name = a["name"] as? String, !name.isEmpty, !name.hasPrefix("-"), name.utf8.count <= 512 else { return result(false, "快捷指令名称无效。") }
            guard shortcuts.count < 4 else { return result(false, "已有 4 个快捷指令运行中，请稍后再试。") }
            let process = Process()
            process.executableURL = URL(fileURLWithPath: "/usr/bin/shortcuts")
            process.arguments = ["run", name]
            process.standardOutput = FileHandle.nullDevice
            process.standardError = FileHandle.nullDevice
            process.standardInput = FileHandle.nullDevice
            let id = UUID()
            process.terminationHandler = { [weak self] p in
                let code = p.terminationStatus
                Task { @MainActor [weak self] in
                    self?.shortcuts.removeValue(forKey: id)
                    self?.onLog?("快捷指令子进程结束，退出码 \(code)。")
                }
            }
            do { try process.run(); shortcuts[id] = process; return result(true, "已启动快捷指令；运行结果和外部效果尚未核验。") }
            catch { return result(false, "无法启动快捷指令：\(error.localizedDescription)") }
        default: return result(false, "未允许的原生动作：\(op)")
        }
    }

    private func permissionFailure() -> [String: Any] { result(false, paused ? "电脑控制已暂停。" : "请在 Mac 的系统设置中为本应用开启辅助功能权限。") }

    private func accessibilityValue<T>(_ element: AXUIElement, _ attribute: String) -> T? {
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, attribute as CFString, &value) == .success else { return nil }
        return value as? T
    }

    private func isNamedSendButton(_ element: AXUIElement) -> Bool {
        let role: String? = accessibilityValue(element, kAXRoleAttribute)
        guard role == kAXButtonRole else { return false }
        return [kAXTitleAttribute, kAXDescriptionAttribute, kAXHelpAttribute].contains { attribute in
            guard let label: String = accessibilityValue(element, attribute) else { return false }
            return ["发送", "发送消息", "发送提示词", "send", "send message", "send prompt"]
                .contains(label.trimmingCharacters(in: .whitespacesAndNewlines).lowercased())
        }
    }

    private func isUsableButton(_ element: AXUIElement) -> Bool {
        let enabled: Bool? = accessibilityValue(element, kAXEnabledAttribute)
        let hidden: Bool? = accessibilityValue(element, "AXHidden")
        return enabled != false && hidden != true
    }

    private func isSecureInput(_ element: AXUIElement) -> Bool {
        let subrole: String? = accessibilityValue(element, kAXSubroleAttribute)
        return subrole == kAXSecureTextFieldSubrole
    }

    private func isEditableInput(_ element: AXUIElement) -> Bool {
        let enabled: Bool? = accessibilityValue(element, kAXEnabledAttribute)
        guard enabled != false, !isSecureInput(element) else { return false }
        if let editable: Bool = accessibilityValue(element, "AXEditable") { return editable }
        if let root: AXUIElement = accessibilityValue(element, "AXEditableAncestor"), CFEqual(root, element) {
            return true
        }
        guard let role: String = accessibilityValue(element, kAXRoleAttribute),
              [kAXTextFieldRole, kAXTextAreaRole, kAXComboBoxRole].contains(role) else { return false }
        var settable = DarwinBoolean(false)
        return AXUIElementIsAttributeSettable(element, kAXValueAttribute as CFString, &settable) == .success && settable.boolValue
    }

    private func editor(containing focus: AXUIElement) -> AXUIElement? {
        if isEditableInput(focus) { return focus }
        // Chromium may report a text node inside a contenteditable region.
        if let root: AXUIElement = accessibilityValue(focus, "AXEditableAncestor"), isEditableInput(root) {
            return root
        }
        var node = focus
        for _ in 0..<3 {
            guard let parent: AXUIElement = accessibilityValue(node, kAXParentAttribute),
                  !CFEqual(parent, node) else { break }
            if isEditableInput(parent) { return parent }
            node = parent
        }
        return nil
    }

    private struct DialogFocus {
        let element: AXUIElement?
        let editor: AXUIElement?
    }

    private func dialogFocus(_ app: AXUIElement, window: AXUIElement, pid: pid_t) -> DialogFocus {
        let local: AXUIElement? = accessibilityValue(app, kAXFocusedUIElementAttribute)
        if let local {
            if let editor = editor(containing: local) { return DialogFocus(element: local, editor: editor) }
            if isSecureInput(local) || isNamedSendButton(local) {
                return DialogFocus(element: local, editor: nil)
            }
        }
        for source in [local, window, AXUIElementCreateSystemWide()].compactMap({ $0 }) {
            guard let candidate: AXUIElement = accessibilityValue(source, kAXFocusedUIElementAttribute),
                  local.map({ !CFEqual($0, candidate) }) ?? true else { continue }
            var candidatePID: pid_t = 0
            guard AXUIElementGetPid(candidate, &candidatePID) == .success, candidatePID == pid else { continue }
            if let candidateWindow: AXUIElement = accessibilityValue(candidate, kAXWindowAttribute),
               !CFEqual(candidateWindow, window) { continue }
            if let editor = editor(containing: candidate) {
                return DialogFocus(element: candidate, editor: editor)
            }
        }
        return DialogFocus(element: local, editor: nil)
    }

    private func requestWebAccessibility(_ element: AXUIElement, attribute: String) -> Bool {
        let alreadyEnabled: Bool? = accessibilityValue(element, attribute)
        return alreadyEnabled != true
            && AXUIElementSetAttributeValue(element, attribute as CFString, kCFBooleanTrue) == .success
    }

    private enum SendControl {
        case missing, disabled, ambiguous, incomplete
        case found(AXUIElement)
    }

    private func sendChildren(_ element: AXUIElement) -> [AXUIElement] {
        if let visible: [AXUIElement] = accessibilityValue(element, kAXVisibleChildrenAttribute),
           !visible.isEmpty { return visible }
        return accessibilityValue(element, kAXChildrenAttribute) ?? []
    }

    private func findSendControl(in scope: AXUIElement, visited: inout Set<AXUIElement>,
                                 deadline: TimeInterval, elementLimit: Int = 320) -> SendControl {
        var pending = [scope]
        var target: AXUIElement?
        var hasDisabledControl = false
        var index = 0
        while index < pending.count {
            let item = pending[index]
            index += 1
            guard visited.insert(item).inserted else { continue }
            guard visited.count <= elementLimit, ProcessInfo.processInfo.systemUptime < deadline else { return .incomplete }
            AXUIElementSetMessagingTimeout(item, 0.12)
            if isNamedSendButton(item) {
                let hidden: Bool? = accessibilityValue(item, "AXHidden")
                if hidden != true {
                    let enabled: Bool? = accessibilityValue(item, kAXEnabledAttribute)
                    if enabled != false {
                        guard target == nil else { return .ambiguous }
                        target = item
                    } else {
                        hasDisabledControl = true
                    }
                }
            }
            pending.append(contentsOf: sendChildren(item))
        }
        if let target { return .found(target) }
        return hasDisabledControl ? .disabled : .missing
    }

    private func findComposerSendControl(near editor: AXUIElement, within scope: AXUIElement,
                                         visited: inout Set<AXUIElement>, deadline: TimeInterval,
                                         elementLimit: Int = 320) -> SendControl {
        var node = editor
        for _ in 0..<4 {
            guard let parent: AXUIElement = accessibilityValue(node, kAXParentAttribute),
                  !CFEqual(parent, scope), !CFEqual(parent, node) else { break }
            let role: String? = accessibilityValue(parent, kAXRoleAttribute)
            if role == "AXWebArea" || role == kAXWindowRole { break }
            let control = findSendControl(in: parent, visited: &visited, deadline: deadline,
                                          elementLimit: elementLimit)
            guard case .missing = control else { return control }
            node = parent
        }
        return .missing
    }

    private func workBuddyComposer(windowChildren: [AXUIElement], focus: AXUIElement?,
                                  role: String?) -> (editor: AXUIElement, webArea: AXUIElement)? {
        // WorkBuddy may report the web view as focused. Ask Chromium for its
        // on-screen text fields in one query instead of walking chat history.
        guard role == nil || ["AXWebArea", kAXWindowRole, kAXGroupRole].contains(role ?? "") else { return nil }
        let webAreas = windowChildren.filter { item in
            let itemRole: String? = accessibilityValue(item, kAXRoleAttribute)
            return itemRole == "AXWebArea"
        }
        guard webAreas.count == 1, let webArea = webAreas.first else { return nil }
        if role == "AXWebArea", let focus, !CFEqual(focus, webArea) { return nil }
        AXUIElementSetMessagingTimeout(webArea, 0.12)
        let resultLimit = 24
        let parameters: [String: Any] = [
            "AXSearchKey": "AXTextFieldSearchKey",
            "AXVisibleOnly": true,
            "AXResultsLimit": resultLimit,
        ]
        var value: CFTypeRef?
        guard AXUIElementCopyParameterizedAttributeValue(webArea, "AXUIElementsForSearchPredicate" as CFString,
                                                          parameters as CFDictionary, &value) == .success,
              let matches = value as? [AXUIElement], matches.count < resultLimit else { return nil }
        let editors = matches.filter { item in
            let itemRole: String? = accessibilityValue(item, kAXRoleAttribute)
            let hidden: Bool? = accessibilityValue(item, "AXHidden")
            return itemRole == kAXTextAreaRole && hidden != true && isEditableInput(item)
        }
        guard editors.count == 1, let editor = editors.first else { return nil }
        return (editor, webArea)
    }

    private func sendCurrentDialog(expectedAppID: String?, preview: Bool) async -> [String: Any] {
        let previewStarted = preview ? ProcessInfo.processInfo.systemUptime : 0
        guard inputAllowed() else { return permissionFailure() }
        guard let app = NSWorkspace.shared.frontmostApplication else { return result(false, "没有找到当前应用。") }
        if let expectedAppID, app.bundleIdentifier != expectedAppID {
            return result(false, "前台应用已变化，请回到要发送的对话框后重试。")
        }
        let accessibilityApp = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(accessibilityApp, 0.15)
        guard let window: AXUIElement = accessibilityValue(accessibilityApp, kAXFocusedWindowAttribute) else {
            return result(false, "请先在电脑上打开要发送的对话框。")
        }
        func windowIsCurrent() -> Bool {
            guard NSWorkspace.shared.frontmostApplication?.processIdentifier == app.processIdentifier,
                  let activeWindow: AXUIElement = accessibilityValue(accessibilityApp, kAXFocusedWindowAttribute)
            else { return false }
            return CFEqual(activeWindow, window)
        }

        let isWorkBuddy = app.bundleIdentifier == "com.tencent.workbuddy.mac"
        var focus = dialogFocus(accessibilityApp, window: window, pid: app.processIdentifier)
        let initialFocusRole: String? = focus.element.flatMap { accessibilityValue($0, kAXRoleAttribute) }
        if focus.element.map(isSecureInput) == true {
            return result(false, "请先选中要发送内容的输入框。")
        }
        // Electron and Chromium may initially expose only the web view.
        if focus.editor == nil, focus.element.map(isNamedSendButton) != true,
           !(isWorkBuddy && initialFocusRole == "AXWebArea") {
            let knownWebApp = isWorkBuddy || app.bundleIdentifier == "com.work.pc.doubao"
            let modes = knownWebApp ? ["AXManualAccessibility", "AXEnhancedUserInterface"] : ["AXManualAccessibility"]
            for mode in modes where requestWebAccessibility(accessibilityApp, attribute: mode) {
                try? await Task.sleep(for: .milliseconds(120))
                guard !Task.isCancelled, windowIsCurrent() else {
                    return result(false, "当前窗口已变化，请确认后重试。")
                }
                focus = dialogFocus(accessibilityApp, window: window, pid: app.processIdentifier)
                if focus.editor != nil || focus.element.map(isSecureInput) == true { break }
            }
        }
        let focused = focus.element
        if focused.map(isSecureInput) == true { return result(false, "请先选中要发送内容的输入框。") }
        let windowChildren: [AXUIElement] = accessibilityValue(window, kAXChildrenAttribute) ?? []
        let sheets = windowChildren.filter { child in
            let role: String? = accessibilityValue(child, kAXRoleAttribute)
            return role == kAXSheetRole
        }
        guard sheets.count <= 1 else { return result(false, "当前有多个对话框，请先选中要操作的对话框。") }
        let scope = sheets.first ?? window
        var control = SendControl.missing
        var searchedElements = 0
        var recoveredComposer = false
        if let focused, sheets.isEmpty, isNamedSendButton(focused), isUsableButton(focused) {
            control = .found(focused)
        } else {
            let deadline = ProcessInfo.processInfo.systemUptime + 0.6
            var visited = Set<AXUIElement>()
            // Start with the composer, before traversing long histories and sidebars.
            if let editor = focus.editor, sheets.isEmpty {
                control = findComposerSendControl(near: editor, within: scope, visited: &visited, deadline: deadline)
            }
            if case .missing = control {
                if isWorkBuddy, focus.editor == nil, sheets.isEmpty {
                    let role: String? = focused.flatMap { accessibilityValue($0, kAXRoleAttribute) }
                    if let composer = workBuddyComposer(windowChildren: windowChildren, focus: focused, role: role) {
                        control = findComposerSendControl(near: composer.editor, within: composer.webArea,
                                                         visited: &visited, deadline: deadline, elementLimit: 64)
                        recoveredComposer = true
                    }
                } else {
                    control = findSendControl(in: scope, visited: &visited, deadline: deadline)
                }
            }
            searchedElements = visited.count
        }
        func contextIsCurrent() -> Bool {
            guard inputAllowed(), windowIsCurrent() else { return false }
            let active = dialogFocus(accessibilityApp, window: window, pid: app.processIdentifier)
            if let editor = focus.editor {
                return active.editor.map { CFEqual($0, editor) } ?? false
            }
            let activeFocus = active.element
            if let focused, let activeFocus { return CFEqual(focused, activeFocus) }
            return focused == nil && activeFocus == nil
        }
        func previewResult(_ message: String, route: String) -> [String: Any] {
            let milliseconds = (ProcessInfo.processInfo.systemUptime - previewStarted) * 1000
            return result(true, message, ["route": route, "recoveredComposer": recoveredComposer,
                                          "searchedElements": searchedElements, "elapsedMs": milliseconds], verified: true)
        }
        switch control {
        case .found(let target):
            guard isNamedSendButton(target), isUsableButton(target), contextIsCurrent() else {
                return result(false, "发送按钮已变化，请确认后重试。")
            }
            if preview { return previewResult("已定位发送按钮。", route: "button") }
            let outcome = AXUIElementPerformAction(target, kAXPressAction as CFString)
            if outcome == .success {
                return result(true, "已点击当前对话框的发送按钮，请在电脑上查看发送结果。")
            }
            if outcome == .cannotComplete {
                return result(false, "无法确认发送按钮是否已响应，请先查看电脑上的对话框。")
            }
            guard outcome == .actionUnsupported else {
                return result(false, "当前应用没有接受发送按钮操作，请先查看电脑上的对话框。")
            }
        case .disabled:
            return result(false, "当前发送按钮不可用，请先检查输入内容和应用状态。")
        case .ambiguous, .incomplete, .missing:
            break
        }

        let isWeChat = app.bundleIdentifier == "com.tencent.xinWeChat"
        var legacyWeChatComposer = false
        if case .missing = control, isWeChat, sheets.isEmpty {
            let title: String? = accessibilityValue(window, kAXTitleAttribute)
            legacyWeChatComposer = title == "微信" || title == "WeChat"
        }
        guard sheets.isEmpty, focus.editor != nil || legacyWeChatComposer else {
            let role: String? = focused.flatMap { accessibilityValue($0, kAXRoleAttribute) }
            let details: [String: Any] = preview ? ["focusRole": role ?? "unavailable", "searchedElements": searchedElements,
                                                       "recoveredComposer": recoveredComposer] : [:]
            return result(false, "请先把光标放在要发送内容的输入框里，再说“发送”。", details)
        }
        guard contextIsCurrent() else { return result(false, "当前窗口或输入位置已变化，请确认后重试。") }
        let modifiers = isWeChat && weChatSendShortcut == .commandReturn ? ["command"] : []
        if preview { return previewResult("已定位可接收回车的输入框。", route: "return") }
        return sendKey("return", modifiers: modifiers, pid: app.processIdentifier)
    }
    private func distance(_ p: CGPoint, _ r: CGRect) -> CGFloat {
        let x = p.x - min(max(p.x, r.minX), r.maxX)
        let y = p.y - min(max(p.y, r.minY), r.maxY)
        return x * x + y * y
    }
    private func sendKey(_ key: String, modifiers: [String], pid: pid_t? = nil) -> [String: Any] {
        guard inputAllowed() else { return permissionFailure() }
        guard let code = Self.keycodes[key.lowercased()] else { return result(false, "不支持该按键。") }
        var flags: CGEventFlags = []
        for modifier in modifiers {
            switch modifier {
            case "command": flags.insert(.maskCommand)
            case "shift": flags.insert(.maskShift)
            case "option": flags.insert(.maskAlternate)
            case "control": flags.insert(.maskControl)
            default: return result(false, "不支持该组合键修饰符。")
            }
        }
        guard let down = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: true), let up = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: false) else { return result(false, "无法创建键盘事件。") }
        down.flags = flags; up.flags = flags
        if let pid {
            down.postToPid(pid); up.postToPid(pid)
        } else {
            down.post(tap: .cghidEventTap); up.post(tap: .cghidEventTap)
        }
        return result(true, "已发送按键；当前应用的响应尚未核验。")
    }
    private static let keycodes: [String: CGKeyCode] = ["a":0,"s":1,"d":2,"f":3,"h":4,"g":5,"z":6,"x":7,"c":8,"v":9,"b":11,"q":12,"w":13,"e":14,"r":15,"y":16,"t":17,"1":18,"2":19,"3":20,"4":21,"6":22,"5":23,"=":24,"9":25,"7":26,"-":27,"8":28,"0":29,"]":30,"o":31,"u":32,"[":33,"i":34,"p":35,"return":36,"enter":36,"l":37,"j":38,"'":39,"k":40,";":41,"\\":42,",":43,"/":44,"n":45,"m":46,".":47,"tab":48,"space":49,"`":50,"backspace":51,"escape":53,"f5":96,"f6":97,"f7":98,"f3":99,"f8":100,"f9":101,"f11":103,"f10":109,"f12":111,"home":115,"pageup":116,"delete":117,"f4":118,"end":119,"f2":120,"pagedown":121,"f1":122,"left":123,"right":124,"down":125,"up":126]
    private static let systemKeys: [String: (String, [String])] = ["copy":("c",["command"]),"paste":("v",["command"]),"cut":("x",["command"]),"undo":("z",["command"]),"redo":("z",["command","shift"]),"selectAll":("a",["command"]),"newTab":("t",["command"]),"closeTab":("w",["command"]),"newWindow":("n",["command"]),"closeWindow":("w",["command","shift"]),"showDesktop":("f11",[]),"missionControl":("up",["control"]),"lockScreen":("q",["command","control"])]

    private func appInfo(_ app: NSRunningApplication) -> [String: Any] {
        ["id": app.bundleIdentifier as Any? ?? NSNull(), "name": app.localizedName ?? "未知应用", "running": !app.isTerminated, "active": app.isActive]
    }
    // /Applications can contain hidden symlinks to OS-managed apps (for example
    // Safari in Cryptexes). Include app entries before filtering hidden folders,
    // then resolve once so discovery and opening share the same bundle identity.
    private func refreshCatalogIfNeeded() {
        guard Date().timeIntervalSince(catalogDate) > 60 else { return }
        catalog.removeAll()
        iconCache.removeAll()
        let roots = [URL(fileURLWithPath: "/Applications"), URL(fileURLWithPath: "/System/Applications"), FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Applications")]
        for root in roots {
            guard let enumerator = FileManager.default.enumerator(at: root, includingPropertiesForKeys: [.isHiddenKey, .isSymbolicLinkKey], options: [.skipsPackageDescendants]) else { continue }
            var examined = 0
            while let url = enumerator.nextObject() as? URL {
                examined += 1
                if examined > 4000 { break }
                if url.pathExtension.lowercased() == "app" {
                    enumerator.skipDescendants()
                    if let app = catalogEntry(at: url), catalog[app.id] == nil {
                        catalog[app.id] = (app.name, app.url)
                    }
                } else {
                    let values = try? url.resourceValues(forKeys: [.isHiddenKey, .isSymbolicLinkKey])
                    if values?.isHidden == true || values?.isSymbolicLink == true || url.pathComponents.count - root.pathComponents.count >= 2 {
                        enumerator.skipDescendants()
                    }
                }
            }
        }
        catalogDate = Date()
    }
    private func catalogEntry(at source: URL) -> (id: String, name: String, url: URL)? {
        let url = source.resolvingSymlinksInPath()
        guard let bundle = Bundle(url: url), let id = bundle.bundleIdentifier, id != Bundle.main.bundleIdentifier else { return nil }
        let name = (bundle.object(forInfoDictionaryKey: "CFBundleDisplayName") as? String) ?? (bundle.object(forInfoDictionaryKey: "CFBundleName") as? String) ?? source.deletingPathExtension().lastPathComponent
        return (id, name, url)
    }
    private func appList() -> [[String: Any]] {
        refreshCatalogIfNeeded()
        let running = NSWorkspace.shared.runningApplications.filter { $0.activationPolicy == .regular && $0.bundleIdentifier != Bundle.main.bundleIdentifier }
        var ids = Set(catalog.keys)
        for app in running { if let id = app.bundleIdentifier { ids.insert(id) } }
        // 列表仅含元数据；图标按当前九宫格请求，不再截掉列表后半段的图标。
        return ids.sorted { (catalog[$0]?.0 ?? $0).localizedStandardCompare(catalog[$1]?.0 ?? $1) == .orderedAscending }.map { id in
            let app = running.first { $0.bundleIdentifier == id }
            return ["id": id, "name": app?.localizedName ?? catalog[id]?.0 ?? id, "running": app != nil, "active": app?.isActive ?? false]
        }
    }
    private func smallAppIcon(at url: URL) -> String? {
        if let cached = iconCache[url.path] { return cached }
        guard let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 64, pixelsHigh: 64, bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0), let context = NSGraphicsContext(bitmapImageRep: bitmap) else { return nil }
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = context
        NSWorkspace.shared.icon(forFile: url.path).draw(in: NSRect(x: 0, y: 0, width: 64, height: 64), from: .zero, operation: .copy, fraction: 1)
        NSGraphicsContext.restoreGraphicsState()
        guard let png = bitmap.representation(using: .png, properties: [:]) else { return nil }
        let value = "data:image/png;base64," + png.base64EncodedString()
        // 9 × 24 KiB 加上元数据仍小于 256 KiB；128 个缓存图标最多约 3 MiB。
        guard value.utf8.count <= 24 * 1024 else { return nil }
        if iconCache.count >= 128, let evicted = iconCache.keys.first { iconCache.removeValue(forKey: evicted) }
        iconCache[url.path] = value
        return value
    }
    private func applicationURL(_ id: String) -> URL? {
        guard !id.isEmpty, id.utf8.count <= 512, id != Bundle.main.bundleIdentifier else { return nil }
        refreshCatalogIfNeeded()
        if let known = catalog[id], FileManager.default.fileExists(atPath: known.1.path) { return known.1 }
        guard let resolved = NSWorkspace.shared.urlForApplication(withBundleIdentifier: id), let app = catalogEntry(at: resolved), app.id == id else { return nil }
        catalog[id] = (app.name, app.url)
        return app.url
    }
    private func openApplication(_ url: URL) async -> String? {
        await withCheckedContinuation { continuation in
            let config = NSWorkspace.OpenConfiguration()
            config.activates = true
            NSWorkspace.shared.openApplication(at: url, configuration: config) { _, error in
                continuation.resume(returning: error?.localizedDescription)
            }
        }
    }
    private func openURL(_ url: URL, with app: URL) async -> String? {
        await withCheckedContinuation { continuation in
            NSWorkspace.shared.open([url], withApplicationAt: app, configuration: NSWorkspace.OpenConfiguration()) { _, error in
                continuation.resume(returning: error?.localizedDescription)
            }
        }
    }

    private func volume(action: [String: Any]?) -> [String: Any] {
        var targetVolume: Double?
        var targetMute: Bool?
        if let action {
            guard action["value"] != nil || action["muted"] != nil else { return result(false, "音量设置至少需要音量或静音状态。") }
            if let raw = action["value"] {
                guard let value = finite(raw), (0...1).contains(value) else { return result(false, "音量应为 0 到 1。") }
                targetVolume = value
            }
            if let raw = action["muted"] {
                guard let value = raw as? NSNumber, CFGetTypeID(value) == CFBooleanGetTypeID() else { return result(false, "静音状态应为布尔值。") }
                targetMute = value.boolValue
            }
        }
        var address = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyDefaultOutputDevice, mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        var device: AudioDeviceID = 0
        var size = UInt32(MemoryLayout<AudioDeviceID>.size)
        guard AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, &size, &device) == noErr, device != 0 else { return result(false, "没有可用的音频输出设备。") }
        func scalar(_ channel: UInt32) -> Float32? {
            var a = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyVolumeScalar, mScope: kAudioDevicePropertyScopeOutput, mElement: channel)
            var v: Float32 = 0; var n = UInt32(MemoryLayout<Float32>.size)
            return AudioObjectGetPropertyData(device, &a, 0, nil, &n, &v) == noErr ? v : nil
        }
        func writable(_ selector: AudioObjectPropertySelector, _ channel: UInt32) -> Bool {
            var a = AudioObjectPropertyAddress(mSelector: selector, mScope: kAudioDevicePropertyScopeOutput, mElement: channel)
            var settable = DarwinBoolean(false)
            return AudioObjectIsPropertySettable(device, &a, &settable) == noErr && settable.boolValue
        }
        func mute() -> Bool? {
            var a = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyMute, mScope: kAudioDevicePropertyScopeOutput, mElement: kAudioObjectPropertyElementMain)
            var v: UInt32 = 0; var n = UInt32(MemoryLayout<UInt32>.size)
            return AudioObjectGetPropertyData(device, &a, 0, nil, &n, &v) == noErr ? v != 0 : nil
        }
        var failures: [String] = []
        var changed = false
        var writtenChannels: [UInt32] = []
        if let value = targetVolume {
            let channels: [UInt32] = writable(kAudioDevicePropertyVolumeScalar, 0) ? [0] : [1, 2].filter { writable(kAudioDevicePropertyVolumeScalar, $0) }
            if channels.isEmpty { failures.append("当前设备不支持软件音量调整。") }
            for channel in channels {
                var a = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyVolumeScalar, mScope: kAudioDevicePropertyScopeOutput, mElement: channel)
                var v = Float32(value)
                if AudioObjectSetPropertyData(device, &a, 0, nil, UInt32(MemoryLayout<Float32>.size), &v) == noErr {
                    changed = true; writtenChannels.append(channel)
                } else { failures.append("音频设备拒绝调整声道 \(channel) 的音量。") }
            }
        }
        if let muted = targetMute {
            var a = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyMute, mScope: kAudioDevicePropertyScopeOutput, mElement: kAudioObjectPropertyElementMain)
            var v: UInt32 = muted ? 1 : 0
            if writable(kAudioDevicePropertyMute, kAudioObjectPropertyElementMain), AudioObjectSetPropertyData(device, &a, 0, nil, UInt32(MemoryLayout<UInt32>.size), &v) == noErr {
                changed = true
            } else { failures.append("当前音频设备拒绝或不支持静音设置。") }
        }
        let readings = scalar(0).map { [$0] } ?? [1, 2].compactMap { scalar($0) }
        let currentMute = mute()
        var data: [String: Any] = ["value": NSNull(), "muted": currentMute as Any? ?? NSNull()]
        if !readings.isEmpty { data["value"] = readings.reduce(0, +) / Float(readings.count) }
        if !failures.isEmpty {
            return result(false, (changed ? "部分设置可能已经生效。" : "") + failures.joined(), data)
        }
        if action != nil {
            let levelConfirmed = targetVolume.map { target in
                !readings.isEmpty && readings.allSatisfy { abs(Double($0) - target) < 0.02 } && !writtenChannels.isEmpty && writtenChannels.allSatisfy { channel in scalar(channel).map { abs(Double($0) - target) < 0.02 } ?? false }
            } ?? true
            let muteConfirmed = targetMute.map { currentMute == $0 } ?? true
            let confirmed = levelConfirmed && muteConfirmed
            return result(true, confirmed ? "已设置并读回所请求的音量或静音状态。" : "已提交设置，读回结果尚未确认。", data, verified: confirmed)
        }
        let known = !readings.isEmpty || currentMute != nil
        return result(known, !readings.isEmpty ? "已读取当前音量与可用的静音状态。" : (currentMute != nil ? "已读取静音状态；设备不支持软件音量读取。" : "当前设备不支持软件音量和静音状态读取。"), data, verified: known)
    }
}
