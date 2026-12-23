import SwiftUI
import AppKit
import CoreImage.CIFilterBuiltins

@main
struct PhoneMacRebuildApp: App {
    @NSApplicationDelegateAdaptor(RebuildAppDelegate.self) private var delegate
    @ObservedObject private var model = ServerHost.shared
    var body: some Scene {
        MenuBarExtra {
            Text(model.running ? (model.paused ? "控制已暂停" : (model.connected ? "手机已连接" : "等待手机连接")) : "服务未就绪")
            Button("连接与设置…") { model.showSettings() }
            Divider()
            Button(model.paused ? "恢复电脑控制" : "暂停电脑控制") { model.setPaused(!model.paused) }
                .disabled(!model.running)
            Button("刷新配对码") { model.rotatePair() }.disabled(!model.running || model.httpsURL.isEmpty)
            Text(model.desktopStatus)
            Button(model.desktopStopped ? "启动智能执行" : "停止智能执行") {
                if model.desktopStopped { model.refreshDesktop() } else { model.stopDesktop() }
            }.disabled(!model.running || model.paused)
            Button("查看本机日志") { model.openLogs() }
            Divider()
            Button("退出掌控") { NSApp.terminate(nil) }
        } label: {
            Image(nsImage: BrandAssets.menuIcon)
                .opacity(model.paused ? 0.5 : 1)
                .accessibilityLabel(model.paused ? "掌控 · 控制已暂停" : "掌控 · Palm Control")
        }
        .menuBarExtraStyle(.menu)
    }
}

@MainActor
final class RebuildAppDelegate: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        ServerHost.shared.start()
        ServerHost.shared.showSettings()
    }
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        ServerHost.shared.reloadConfigurationFromDisk()
        ServerHost.shared.showSettings()
        return false
    }
    func applicationWillTerminate(_ notification: Notification) { ServerHost.shared.stop() }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }
}

struct SettingsView: View {
    @ObservedObject var model: ServerHost
    @State private var certificateQR = false
    @State private var preferFixedLink = true
    private var connectionReady: Bool { model.running && !model.httpsURL.isEmpty }
    private var usingFixedLink: Bool { preferFixedLink && !model.fixedHTTPSURL.isEmpty }
    private var phoneURL: String { usingFixedLink ? model.fixedHTTPSURL : model.httpsURL }
    private var pairingURL: String { usingFixedLink ? model.fixedPairURL : model.pairURL }
    private var certificateURL: String { usingFixedLink ? model.fixedCertificateURL : model.certificateURL }
    private var certificateName: String { usingFixedLink ? "掌控 固定链接 CA" : "掌控 Local CA" }
    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 12) {
                // The lockup has transparent padding at its right edge.
                HStack(alignment: .bottom, spacing: -12) {
                    Image(nsImage: BrandAssets.lockup).resizable().scaledToFit()
                        .frame(width: 260, height: 104)
                        .accessibilityLabel("掌控 · Palm Control")
                    Text("本机运行 · 同一 Wi-Fi · 中文控制")
                        .font(.callout).foregroundStyle(.secondary).padding(.bottom, 24)
                        .lineLimit(1).minimumScaleFactor(0.85)
                }
                Spacer()
                Label(model.paused ? "已暂停" : (connectionReady ? "服务已就绪" : (model.running ? "等待局域网" : "等待服务")), systemImage: model.paused ? "pause.circle.fill" : "circle.fill")
                    .foregroundStyle(connectionReady && !model.paused ? Color.green : Color.orange)
                Button(model.paused ? "恢复" : "暂停") { model.setPaused(!model.paused) }.disabled(!model.running)
            }.padding(20)
            Divider()
            if !model.errorMessage.isEmpty {
                HStack(alignment: .top) {
                    Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange)
                    Text(model.errorMessage).textSelection(.enabled)
                    Spacer()
                    if !model.running { Button("重新启动") { model.restart() } }
                    if model.anotherInstanceRunning { Button("退出这个版本") { NSApp.terminate(nil) } }
                }.padding(12).background(.orange.opacity(0.08))
            }
            TabView {
                connection.tabItem { Label("手机连接", systemImage: "qrcode") }
                devices.tabItem { Label("已配对设备", systemImage: "iphone.gen3") }
                permissions.tabItem { Label("权限说明", systemImage: "hand.raised") }
                modelSettings.tabItem { Label("模型与语音", systemImage: "waveform") }
            }.padding(16)
        }.frame(minWidth: 680, minHeight: 600)
    }
    private var connection: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                HStack(alignment: .top, spacing: 24) {
                    VStack(spacing: 8) {
                        if let image = qrImage(certificateQR ? certificateURL : pairingURL) {
                            Image(nsImage: image).interpolation(.none).resizable().scaledToFit().frame(width: 182, height: 182).padding(8).background(.white).clipShape(RoundedRectangle(cornerRadius: 10))
                        } else {
                            RoundedRectangle(cornerRadius: 10).fill(.quaternary).frame(width: 198, height: 198).overlay { VStack { Image(systemName: "qrcode").font(.largeTitle); Text("等待配对码") } }
                        }
                        Text(certificateQR ? "先扫码下载本次证书" : "用 iPhone 相机扫码配对").font(.caption).foregroundStyle(.secondary)
                        Button(certificateQR ? "返回配对二维码" : "显示证书下载二维码") { certificateQR.toggle() }.disabled(certificateURL.isEmpty)
                    }
                    VStack(alignment: .leading, spacing: 12) {
                        if !model.fixedHTTPSURL.isEmpty {
                            Picker("手机入口", selection: $preferFixedLink) {
                                Text("固定链接").tag(true)
                                Text("局域网 IP").tag(false)
                            }.pickerStyle(.segmented).frame(maxWidth: 340)
                                .onChange(of: preferFixedLink) { certificateQR = false }
                        }
                        Text("先信任证书，再扫码连接").font(.headline)
                        Text("Mac 与手机连接同一 Wi-Fi。配对码有效期 5 分钟，扫码码使用一次即失效。请只让自己的手机配对。")
                            .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                        HStack {
                            Text("配对 PIN").foregroundStyle(.secondary)
                            Text(model.pin.isEmpty ? "••••••" : model.pin).font(.system(size: 28, weight: .semibold, design: .monospaced)).textSelection(.enabled)
                        }
                        HStack {
                            Button("刷新二维码和 PIN") { model.rotatePair() }.disabled(!connectionReady)
                            Button("复制配对链接") { model.copyPairLink(fixed: usingFixedLink) }.disabled(!connectionReady)
                        }
                        Text(usingFixedLink ? "首次使用固定链接时，配对并添加到主屏幕一次。两台设备一起换 Wi-Fi 后，继续打开同一个入口。" : "扫描后的网页也可以手动输入 PIN。连接后请在 Safari 分享菜单选择“添加到主屏幕”。").font(.caption).foregroundStyle(.secondary)
                    }
                }
                GroupBox("iPhone HTTPS 与语音准备") {
                    VStack(alignment: .leading, spacing: 10) {
                        Text("1. 在手机 Safari 打开下方证书下载地址，允许下载描述文件。")
                        addressRow("证书下载", certificateURL)
                        Text("2. 打开 iPhone 设置 → 通用 → VPN 与设备管理，安装刚下载的证书描述文件。")
                        Text("3. 打开设置 → 通用 → 关于本机 → 证书信任设置，为本次生成的“\(certificateName)”证书开启完全信任。证书名称以手机实际显示为准。")
                        Text("4. 扫描上方配对码或打开下方手机控制地址，配对后允许网页使用麦克风。")
                        addressRow(usingFixedLink ? "固定地址" : "手机控制", phoneURL, copyTitle: "复制 HTTPS 链接")
                        Text(usingFixedLink ? "固定链接需要同一个 Wi-Fi 允许设备互访和 Bonjour 名称解析。" : "换 Wi-Fi 后请使用更新后的 IP 地址。普通 HTTP 用于下载证书和排查连接。")
                            .font(.caption).foregroundStyle(.secondary)
                    }.frame(maxWidth: .infinity, alignment: .leading).padding(5)
                }
                addressRow("HTTP 地址", model.httpURL)
            }.padding(10)
        }
    }
    private var devices: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("撤销设备后，它保存的登录令牌立即失效，需要重新扫码或输入 PIN。").foregroundStyle(.secondary)
            if model.devices.isEmpty {
                ContentUnavailableView("还没有已配对设备", systemImage: "iphone.gen3", description: Text("在“手机连接”页面完成第一次配对。"))
            } else {
                List(model.devices) { device in
                    HStack {
                        Image(systemName: "iphone.gen3").font(.title2)
                        VStack(alignment: .leading, spacing: 4) {
                            Text(device.name).fontWeight(.medium)
                            Text("最近连接：\(device.lastSeen)").font(.caption).foregroundStyle(.secondary)
                        }
                        Spacer()
                        Button("撤销设备", role: .destructive) { model.revoke(device.id) }
                    }.padding(.vertical, 6)
                }
            }
        }.padding(10)
    }
    private var permissions: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                GroupBox("辅助功能") {
                    VStack(alignment: .leading, spacing: 10) {
                        Label(model.accessibility ? "本应用已获得辅助功能权限" : "尚未获得辅助功能权限", systemImage: model.accessibility ? "checkmark.circle.fill" : "exclamationmark.circle")
                            .foregroundStyle(model.accessibility ? .green : .orange)
                        Text("触控板、键盘、组合键和媒体按键需要此权限。点击打开系统设置，在列表中添加或勾选“掌控”。如果更换了应用位置或重建后权限无效，请移除旧条目后重新添加本次应用。")
                        Button("打开辅助功能设置") { model.openPermission("accessibility") }
                    }.frame(maxWidth: .infinity, alignment: .leading).padding(6)
                }
                GroupBox("手机语音与麦克风") {
                    VStack(alignment: .leading, spacing: 10) {
                        Text("录音由手机 Safari 完成，Mac 不录音。请先按连接页安装并信任本次 HTTPS 证书，再在手机允许麦克风。若 Safari 曾被拒绝，请在 iPhone 设置中的 Safari 网站麦克风权限中调整。")
                        Text("Mac 麦克风设置入口仅用于检查本机权限；本应用不会在后台请求录音权限。")
                            .foregroundStyle(.secondary)
                        Button("打开 Mac 麦克风设置") { model.openPermission("microphone") }
                    }.frame(maxWidth: .infinity, alignment: .leading).padding(6)
                }
                GroupBox("智能执行") {
                    VStack(alignment: .leading, spacing: 10) {
                        Text("打开掌控后直接在手机上说话。常用指令直接执行，读屏任务先在 Mac 确认，再由本机视觉模型处理。语音仍使用已配置的转写服务。")
                        Text("首次使用需为 ZhangKongDesktop 授予辅助功能、屏幕录制和输入监控。按两次 Esc 可停止任务，已执行的操作无法撤销。")
                            .foregroundStyle(.secondary)
                        Text(model.desktopStatus)
                        Button("重新连接智能执行服务") { model.refreshDesktop() }
                            .disabled(!model.running || model.paused)
                    }.frame(maxWidth: .infinity, alignment: .leading).padding(6)
                }
                GroupBox("执行结果说明") {
                    Text("应用列表、当前音量与剪贴板可直接读取核验。鼠标、文字、系统和媒体按键发送后，无法保证目标应用接受，因此会明确显示“尚未核验”。文字原样输入，不自动按回车；暂停、断连和退出时会释放按住的鼠标。电脑任务能操作前台应用，请先关闭敏感窗口。")
                        .frame(maxWidth: .infinity, alignment: .leading).padding(6)
                }
                Button("查看本机日志") { model.openLogs() }
                Text("配置和日志保存在本机应用支持目录，可通过“查看本机日志”定位。").font(.caption).foregroundStyle(.secondary)
            }.padding(10)
        }
    }
    private var modelSettings: some View {
        ScrollView {
            Form {
                Section("指令理解模型") {
                    TextField("服务商", text: $model.configuration.ai.provider)
                    TextField("API 地址", text: $model.configuration.ai.baseURL)
                    TextField("模型名称", text: $model.configuration.ai.model)
                    SecureField("模型 API Key", text: $model.configuration.ai.apiKey)
                }
                Section("阿里云实时语音") {
                    TextField("语音模型", text: $model.configuration.speech.model)
                    SecureField("阿里云语音 API Key", text: $model.configuration.speech.apiKey)
                    TextField("阿里云工作空间（可选）", text: $model.configuration.speech.workspace)
                    TextField("语音服务地址（可选）", text: $model.configuration.speech.endpoint)
                    Text("语音地址留空使用默认值。工作空间按阿里云控制台填写；Key 只保存在当前 Mac。语音和模型服务可能计费，请使用自己的 Key。")
                        .font(.caption).foregroundStyle(.secondary)
                }
                Section("聊天发送") {
                    Picker("微信发送键", selection: Binding(
                        get: { model.configuration.weChatSendShortcut ?? .returnKey },
                        set: { model.configuration.weChatSendShortcut = $0 }
                    )) {
                        Text("回车").tag(WeChatSendShortcut.returnKey)
                        Text("⌘ + 回车").tag(WeChatSendShortcut.commandReturn)
                    }
                    Text("请与微信里的发送快捷键一致。说“发送”时，掌控会操作当前对话框。").font(.caption).foregroundStyle(.secondary)
                }
                Section {
                    Button("安全保存并立即生效") { model.saveConfiguration() }.buttonStyle(.borderedProminent)
                    if !model.configurationMessage.isEmpty { Text(model.configurationMessage).font(.callout) }
                    Text("配置文件和上一版备份仅本机用户可读写（0600），以原子方式保存；没有开启任意 shell。首次运行不读取其它应用的 Key 或数据。")
                        .font(.caption).foregroundStyle(.secondary)
                }
            }.formStyle(.grouped).padding(4)
        }
    }
    private func addressRow(_ title: String, _ value: String, copyTitle: String = "复制") -> some View {
        HStack(alignment: .top) {
            Text(title).foregroundStyle(.secondary).frame(width: 82, alignment: .leading)
            Text(value.isEmpty ? (model.running ? "等待局域网地址" : "等待服务就绪") : value).font(.system(.callout, design: .monospaced)).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
            Button(copyTitle) { model.copy(value) }.disabled(value.isEmpty)
        }
    }
    private func qrImage(_ text: String) -> NSImage? {
        guard !text.isEmpty else { return nil }
        let filter = CIFilter.qrCodeGenerator()
        filter.message = Data(text.utf8)
        filter.correctionLevel = "M"
        guard let output = filter.outputImage?.transformed(by: CGAffineTransform(scaleX: 8, y: 8)), let cgImage = CIContext().createCGImage(output, from: output.extent) else { return nil }
        return NSImage(cgImage: cgImage, size: NSSize(width: output.extent.width, height: output.extent.height))
    }
}
