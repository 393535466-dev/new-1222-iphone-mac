import AppKit
import SwiftUI
import Combine
import ApplicationServices

struct PairedDevice: Identifiable {
    let id: String
    let name: String
    let lastSeen: String
}

@MainActor
final class ServerHost: ObservableObject {
    static let shared = ServerHost()
    @Published var configuration = RebuildConfiguration()
    @Published var configurationMessage = ""
    @Published var running = false
    @Published var paused = false
    @Published var connected = false
    @Published var httpURL = ""
    @Published var httpsURL = ""
    @Published var pairURL = ""
    @Published var certificateURL = ""
    @Published var fixedHTTPSURL = ""
    @Published var fixedPairURL = ""
    @Published var fixedCertificateURL = ""
    @Published var pin = ""
    @Published var devices: [PairedDevice] = []
    @Published var errorMessage = ""
    @Published var anotherInstanceRunning = false
    @Published var accessibility = AXIsProcessTrusted()
    private var process: Process?
    private var input: FileHandle?
    private var output: FileHandle?
    private var errors: FileHandle?
    private var log: FileHandle?
    private var lineBuffer = Data()
    private let actions = NativeActions()
    private var pending: [(String, [String: Any])] = []
    private var processing = false
    private var stopping = false
    private var settingsWindow: NSWindow?
    private var permissionTimer: Timer?
    private var generation = UUID()

    @Published var desktopStatus = "智能执行 · 正在准备"
    // Polling observes health. Only startup, explicit reconnect or a permission
    // transition initiated by this same helper may start a new process.
    private var launchRequested = true
    private var lastDesktopPID: pid_t?
    private var launchingDesktop = false
    private var desktopLaunches: [Date] = []
    private let desktopID = "dev.iphonecomputer.zhangkong.desktop"
    private let desktopBundle = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Applications/ZhangKongDesktop.app")

    private func desktopApp() -> NSRunningApplication? {
        NSRunningApplication.runningApplications(withBundleIdentifier: desktopID).first {
            !$0.isTerminated && $0.bundleURL?.standardizedFileURL.path == desktopBundle.standardizedFileURL.path
        }
    }

    @Published private(set) var desktopStopped = false

    func stopDesktop() {
        desktopStopped = true
        launchRequested = false
        lastDesktopPID = nil
        desktopStatus = "智能执行 · 已停止"
        desktopApp()?.terminate()
    }

    func refreshDesktop() {
        desktopStopped = false
        guard !launchingDesktop else { return }
        launchRequested = true
        desktopLaunches.removeAll()
        if let agent = desktopApp() {
            desktopStatus = "智能执行 · 正在重新连接"
            agent.terminate()
        } else {
            ensureDesktop()
        }
    }

    private func ensureDesktop() {
        guard running, !stopping, !desktopStopped, !launchingDesktop, !paused else { return }
        let file = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".palm-skydive/zhangkong-status")
        if let agent = desktopApp() {
            if lastDesktopPID != agent.processIdentifier {
                lastDesktopPID = agent.processIdentifier
                launchRequested = false
            }
            let status = (try? String(contentsOf: file, encoding: .utf8)) ?? ""
            let prefix = String(agent.processIdentifier) + " "
            let kind = status.hasPrefix(prefix) ? String(status.dropFirst(prefix.count)) : ""
            let message = ["ready":"智能执行 · 已就绪", "permissions":"智能执行 · 请检查权限",
                           "model_offline":"智能执行 · 正在准备本机模型", "busy":"智能执行 · 操作中"]
            desktopStatus = message[kind] ?? "智能执行 · 正在连接"
            return
        }
        if let previous = lastDesktopPID {
            lastDesktopPID = nil
            if (try? String(contentsOf: file, encoding: .utf8)) == "\(previous) permissions_granted" {
                launchRequested = true
            }
            if !launchRequested { desktopStopped = true; desktopStatus = "智能执行 · 已停止" }
        }
        guard launchRequested else { return }
        launchRequested = false
        guard FileManager.default.isExecutableFile(atPath: desktopBundle.appendingPathComponent("Contents/MacOS/ZhangKongDesktop").path) else {
            desktopStatus = "智能执行 · 未安装读屏组件"
            return
        }
        desktopLaunches = desktopLaunches.filter { Date().timeIntervalSince($0) < 60 }
        guard desktopLaunches.count < 3 else {
            desktopStatus = "智能执行 · 请检查组件"
            return
        }
        desktopLaunches.append(Date())
        launchingDesktop = true
        let config = NSWorkspace.OpenConfiguration()
        config.activates = false
        config.addsToRecentItems = false
        config.environment = ["ZHANGKONG_PARENT": String(ProcessInfo.processInfo.processIdentifier)]
        Task { @MainActor in
            defer { self.launchingDesktop = false }
            do {
                let app = try await NSWorkspace.shared.openApplication(at: self.desktopBundle, configuration: config)
                if self.desktopStopped || self.stopping {
                    app.terminate()
                    return
                }
                self.lastDesktopPID = app.processIdentifier
            } catch {
                self.desktopStatus = "智能执行 · 组件启动失败"
            }
        }
    }

    func start() {
        guard process == nil else { return }
        errorMessage = ""
        anotherInstanceRunning = false
        if let bundleID = Bundle.main.bundleIdentifier,
           NSRunningApplication.runningApplications(withBundleIdentifier: bundleID).contains(where: {
               $0.processIdentifier != ProcessInfo.processInfo.processIdentifier && !$0.isTerminated
           }) {
            anotherInstanceRunning = true
            errorMessage = "检测到另一个掌控正在运行。请先退出另一个版本，再点击重新启动；同一时间只打开一个掌控。"
            return
        }
        stopping = false
        do {
            configuration = try ConfigurationStore.load()
            actions.weChatSendShortcut = configuration.weChatSendShortcut ?? .returnKey
            if !FileManager.default.fileExists(atPath: ConfigurationStore.file.path) { try ConfigurationStore.save(configuration) }
            try openLog()
        } catch {
            errorMessage = "无法准备本机配置：\(error.localizedDescription)"
            return
        }
        let env = ProcessInfo.processInfo.environment
        let resources = Bundle.main.resourceURL ?? Bundle.main.bundleURL
        let executable = env["REBUILD_SERVER_EXECUTABLE"].map { URL(fileURLWithPath: $0) }
            ?? resources.appendingPathComponent("server/PhoneMacServer")
        let web = env["REBUILD_WEB_ROOT"].map { URL(fileURLWithPath: $0) } ?? resources.appendingPathComponent("phone", isDirectory: true)
        guard FileManager.default.isExecutableFile(atPath: executable.path) else {
            errorMessage = "找不到内置服务，请使用完整构建的应用。开发时可指定 REBUILD_SERVER_EXECUTABLE。"
            return
        }
        guard FileManager.default.fileExists(atPath: web.appendingPathComponent("index.html").path) else {
            errorMessage = "缺少手机网页资源，请重新构建应用。"
            return
        }
        let child = Process()
        let stdinPipe = Pipe(), stdoutPipe = Pipe(), stderrPipe = Pipe()
        child.executableURL = executable
        child.arguments = ["--web-root", web.path, "--data-dir", ConfigurationStore.directory.path, "--port", "18892", "--tls-port", "18893"]
        child.currentDirectoryURL = ConfigurationStore.directory
        child.standardInput = stdinPipe
        child.standardOutput = stdoutPipe
        child.standardError = stderrPipe
        // Inherit only in memory. The environment is never serialized or logged.
        child.environment = env.merging(["PYTHONUNBUFFERED": "1"]) { _, new in new }
        let token = UUID()
        generation = token
        output = stdoutPipe.fileHandleForReading
        errors = stderrPipe.fileHandleForReading
        input = stdinPipe.fileHandleForWriting
        output?.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            DispatchQueue.main.async { [weak self] in
                guard let self, self.generation == token else { return }
                self.accept(data)
            }
        }
        errors?.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty else { handle.readabilityHandler = nil; return }
            DispatchQueue.main.async { [weak self] in
                guard let self, self.generation == token else { return }
                self.writeLog(data)
            }
        }
        child.terminationHandler = { [weak self] p in
            let status = p.terminationStatus
            Task { @MainActor [weak self] in
                guard let self, self.generation == token else { return }
                self.generation = UUID()
                self.actions.releaseInput()
                self.running = false
                self.connected = false
                self.pairURL = ""; self.pin = ""
                self.httpURL = ""; self.httpsURL = ""; self.certificateURL = ""
                self.fixedHTTPSURL = ""; self.fixedPairURL = ""; self.fixedCertificateURL = ""
                self.output?.readabilityHandler = nil
                self.errors?.readabilityHandler = nil
                self.input = nil; self.output = nil; self.errors = nil; self.process = nil
                self.pending.removeAll()
                self.processing = false
                if !self.stopping {
                    // 69 与 backend.server.PORT_IN_USE_EXIT_CODE 是明确的启动失败契约。
                    if status == 69 {
                        self.anotherInstanceRunning = true
                        self.errorMessage = "连接端口被占用，可能有另一个掌控正在运行。请先退出另一个版本，再点击重新启动。"
                    } else {
                        self.errorMessage = "本机服务已结束（退出码 \(status)）。可以点击重新启动。"
                    }
                }
                self.writeLog(Data("本机服务结束，退出码 \(status)。\n".utf8))
            }
        }
        actions.onLog = { [weak self] message in self?.writeLog(Data((message + "\n").utf8)) }
        process = child
        do {
            try child.run()
            if permissionTimer == nil {
                permissionTimer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in
                    Task { @MainActor [weak self] in
                        self?.accessibility = AXIsProcessTrusted()
                        self?.ensureDesktop()
                    }
                }
            }
        } catch {
            output?.readabilityHandler = nil; errors?.readabilityHandler = nil
            input = nil; output = nil; errors = nil; process = nil
            errorMessage = "启动本机服务失败：\(error.localizedDescription)"
        }
    }

    func stop() {
        stopping = true
        stopDesktop()
        actions.shutdown()
        pending.removeAll()
        permissionTimer?.invalidate(); permissionTimer = nil
        output?.readabilityHandler = nil
        errors?.readabilityHandler = nil
        try? input?.close()
        if let process, process.isRunning { process.terminate() }
    }
    func restart() {
        guard process == nil else { return }
        lineBuffer.removeAll()
        start()
    }
    func setPaused(_ value: Bool) {
        paused = value
        actions.paused = value
        if value {
            releasePendingControl()
            stopDesktop()
        } else if desktopStopped {
            refreshDesktop()
        }
        send(["type": "pause", "paused": value])
    }
    func rotatePair() { send(["type": "rotate-pair"]) }
    func copyPairLink(fixed: Bool) { send(["type": "copy-pair", "fixed": fixed]) }
    func revoke(_ id: String) { send(["type": "revoke", "deviceID": id]) }
    func reloadConfigurationFromDisk() {
        do {
            let loaded = try ConfigurationStore.load()
            configuration = loaded
            actions.weChatSendShortcut = loaded.weChatSendShortcut ?? .returnKey
            send(["type": "reload"])
            configurationMessage = process == nil ? "已从本机文件重新加载设置，启动服务后生效。" : "已从本机文件重新加载设置，并通知服务重读。"
        } catch {
            configurationMessage = "重新读取本机设置失败，保留当前设置：\(error.localizedDescription)"
            errorMessage = configurationMessage
        }
    }
    func saveConfiguration() {
        guard let aiURL = URL(string: configuration.ai.baseURL), aiURL.host != nil,
              aiURL.scheme == "https" || (aiURL.scheme == "http" && ["localhost", "127.0.0.1", "::1"].contains(aiURL.host ?? "")) else {
            configurationMessage = "模型地址需使用 HTTPS；本机模型允许 HTTP localhost。"; return
        }
        if !configuration.speech.endpoint.isEmpty {
            guard let url = URL(string: configuration.speech.endpoint), url.scheme == "wss", url.host != nil else {
                configurationMessage = "语音服务地址需使用有效的 wss:// 地址，或留空使用默认值。"; return
            }
        }
        do {
            try ConfigurationStore.save(configuration)
            actions.weChatSendShortcut = configuration.weChatSendShortcut ?? .returnKey
            configurationMessage = "已安全保存到本机并通知服务重读。Key 不会发送给手机。"
            send(["type": "reload"])
        } catch { configurationMessage = "保存失败：\(error.localizedDescription)" }
    }
    func openPermission(_ kind: String) {
        let pane = kind == "accessibility" ? "Privacy_Accessibility" : "Privacy_Microphone"
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?\(pane)") { NSWorkspace.shared.open(url) }
    }
    func openLogs() { NSWorkspace.shared.activateFileViewerSelecting([ConfigurationStore.directory.appendingPathComponent("native.log")]) }
    func copy(_ string: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(string, forType: .string)
    }
    func showSettings() {
        if settingsWindow == nil {
            let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 790, height: 720), styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
            window.title = "掌控"
            window.contentView = NSHostingView(rootView: SettingsView(model: self))
            window.minSize = NSSize(width: 700, height: 620)
            window.isReleasedWhenClosed = false
            window.center()
            settingsWindow = window
        }
        settingsWindow?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    private func send(_ object: [String: Any]) {
        guard let input, let data = try? JSONSerialization.data(withJSONObject: object) else { return }
        do { try input.write(contentsOf: data + Data([10])) }
        catch { errorMessage = "本机服务通信中断：\(error.localizedDescription)"; actions.releaseInput() }
    }
    private func accept(_ data: Data) {
        guard !data.isEmpty else { output?.readabilityHandler = nil; return }
        lineBuffer.append(data)
        guard lineBuffer.count <= 2 * 1024 * 1024 else {
            lineBuffer.removeAll(); errorMessage = "服务事件过大，已停止本次连接。"; stop(); return
        }
        while let newline = lineBuffer.firstIndex(of: 10) {
            let line = lineBuffer.prefix(upTo: newline)
            lineBuffer.removeSubrange(...newline)
            guard !line.isEmpty else { continue }
            guard let event = try? JSONSerialization.jsonObject(with: line) as? [String: Any] else {
                errorMessage = "收到无法解析的服务事件，详情请查看本机日志。"
                writeLog(Data("丢弃格式不正确的服务事件。\n".utf8))
                continue
            }
            handle(event)
        }
    }
    private func handle(_ event: [String: Any]) {
        switch event["event"] as? String {
        case "ready":
            running = true
            ensureDesktop()
            httpURL = event["httpURL"] as? String ?? ""
            httpsURL = event["httpsURL"] as? String ?? ""
            pairURL = event["pairURL"] as? String ?? ""
            certificateURL = event["certificateURL"] as? String ?? ""
            fixedHTTPSURL = event["fixedHTTPSURL"] as? String ?? ""
            fixedPairURL = event["fixedPairURL"] as? String ?? ""
            fixedCertificateURL = event["fixedCertificateURL"] as? String ?? ""
            pin = event["pin"] as? String ?? ""
            errorMessage = ""
            if event["copyPair"] as? Bool == true { copy(pairURL) }
            if event["copyFixedPair"] as? Bool == true { copy(fixedPairURL) }
        case "status":
            if let value = event["paused"] as? Bool { paused = value; actions.paused = value }
            if let value = event["connected"] as? Bool { connected = value }
            if paused || !connected { releasePendingControl() }
            if let items = event["devices"] as? [[String: Any]] {
                devices = items.compactMap { d in
                    guard let id = d["id"] as? String else { return nil }
                    let last: String
                    if let number = d["lastSeen"] as? NSNumber {
                        let seconds = number.doubleValue > 100_000_000_000 ? number.doubleValue / 1000 : number.doubleValue
                        last = Date(timeIntervalSince1970: seconds).formatted(date: .abbreviated, time: .shortened)
                    } else { last = d["lastSeen"] as? String ?? "暂无记录" }
                    return PairedDevice(id: id, name: d["name"] as? String ?? "未命名手机", lastSeen: last)
                }
            }
        case "native":
            guard let id = event["id"] as? String, let action = event["action"] as? [String: Any] else { return }
            guard pending.count < 256 else {
                send(["type": "native.result", "id": id, "result": ["ok": false, "message": "本机动作队列繁忙，请稍后再试。", "data": [:], "verification": "unverified"]]); return
            }
            if action["op"] as? String == "input.release" { releasePendingControl() }
            pending.append((id, action))
            if !processing {
                processing = true
                let token = generation
                Task { @MainActor [weak self] in await self?.drain(token) }
            }
        case "release-input": releasePendingControl()
        case "error": errorMessage = event["message"] as? String ?? "本机服务报告未知错误。"
        default: break
        }
    }
    private func drain(_ token: UUID) async {
        while generation == token && !pending.isEmpty && !stopping {
            let item = pending.removeFirst()
            let result = await actions.execute(item.1)
            guard generation == token && !stopping else { return }
            send(["type": "native.result", "id": item.0, "result": result])
        }
        if generation == token { processing = false }
    }
    private func releasePendingControl() {
        actions.releaseInput()
        let reads = Set(["status", "apps.list", "apps.icons", "apps.front", "volume.get", "clipboard.get", "input.release"])
        var retained: [(String, [String: Any])] = []
        for item in pending {
            let op = item.1["op"] as? String ?? ""
            if !reads.contains(op) {
                send(["type": "native.result", "id": item.0, "result": ["ok": false, "message": "连接或暂停状态已变化，尚未执行的控制动作已取消。", "data": [:], "verification": "unverified"]])
            } else { retained.append(item) }
        }
        pending = retained
    }
    private func openLog() throws {
        let url = ConfigurationStore.directory.appendingPathComponent("native.log")
        if let attrs = try? FileManager.default.attributesOfItem(atPath: url.path), let size = attrs[.size] as? NSNumber, size.intValue > 2 * 1024 * 1024 {
            let previous = ConfigurationStore.directory.appendingPathComponent("native.previous.log")
            try? FileManager.default.removeItem(at: previous)
            try FileManager.default.moveItem(at: url, to: previous)
        }
        if !FileManager.default.fileExists(atPath: url.path) { FileManager.default.createFile(atPath: url.path, contents: nil, attributes: [.posixPermissions: 0o600]) }
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
        log = try FileHandle(forWritingTo: url)
        try log?.seekToEnd()
    }
    private func writeLog(_ data: Data) { try? log?.write(contentsOf: data) }
}
