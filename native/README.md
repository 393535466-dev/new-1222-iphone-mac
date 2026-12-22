# 原生 Mac 宿主

本目录从空白实现，Swift 6、SwiftUI/AppKit、macOS 15 起，使用系统 Framework。应用标识为 `dev.iphonecomputer.zhangkong`，产品名“掌控 / Palm Control”。品牌标识使用用户提供的蓝色图形及中英文组合；功能图标使用系统 SF Symbols，不含旧产品的代码或素材。

## 构建与服务布局

由根目录构建脚本调用 `swiftc -swift-version 6 -parse-as-library -target arm64-apple-macos15.0 -sdk /Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk native/*.swift`。建议显式给编译器设置可写的 `-module-cache-path`。原生可执行名为 `PhoneMacRebuild`，配套 `Info.plist` 已提供。

应用启动自己的 `Contents/Resources/server/PhoneMacServer`，手机页面来自 `Contents/Resources/phone`。子进程工作目录和数据目录均为 `~/Library/Application Support/PhoneMacRebuild`，端口为 HTTP 18892、HTTPS 18893。

连接页优先显示活动 Wi-Fi 的局域网 IPv4 地址，没有 Wi-Fi 时使用活动有线网络地址。后端每 2 秒检查地址变化，使用同一 CA 更新新连接的证书，并同步发布二维码、复制地址和允许的 HTTP Host。新握手选用新的 [Python SSL 上下文](https://docs.python.org/3.9/library/ssl.html#ssl.SSLContext.sni_callback)，服务端口和已配对设备记录保留。

固定入口使用 macOS 的 Bonjour 本机名。它有独立的 CA，签发范围限于该名称。IP 入口继续使用原先的 CA。两个入口共用手机页面、配对服务和操作队列。

未打包开发时可指定绝对路径环境变量 `REBUILD_SERVER_EXECUTABLE`，并用 `REBUILD_WEB_ROOT` 指向本工程 `phone`。前者必须是可以直接执行的文件；需要 Python 时请自己提供本工程的可执行启动脚本，不接受 shell 字符串或复合命令。开发模式同样只使用掌控自己的数据目录。

父子通过 UTF-8 JSONL 通信。stdout 只解析机器事件，stderr 仅进入自己的 `native.log`，不会作为协议或弹窗内容。退出时释放自己记录的鼠标按钮、关闭管道读取，并 terminate 本次 `Process` 对象，不按进程名查找或杀其它应用。快捷指令也只清理本次创建的子进程。

## 已实现

- 原生菜单栏和全中文连接、设备、权限、模型与语音设置页。
- ready 事件提供的 QR/PIN/HTTPS/证书地址；刷新配对码、暂停/恢复、逐设备撤销。
- 系统辅助功能与麦克风设置入口。手机语音在手机上录制，本机不申请麦克风授权。
- 指令模型和阿里语音的 SecureField Key 输入，以及可选 workspace、endpoint。
- 本机 config.json 和 config.previous.json 均先以 0600 创建，再原子替换；数据目录 0700，allowShell 始终为 false。不会读取其它应用的配置或 Key。
- 白名单鼠标移动/拖动/单击双击及三击/按键/滚动、键盘和原样 Unicode 文本、剪贴板、应用列表/前台/打开/隐藏/退出、URL、固定用户文件夹、系统组合键、音量、媒体键、快捷指令。
- 暂停、断连和退出释放按住的按钮。断连/暂停同时取消尚未执行的控制动作，避免恢复后执行过期请求；已提交给系统的动作无法回滚。

## 核验和实际限制

已在本机用明确的 MacOSX26.5.sdk、Swift 6 和 arm64/macOS15 目标完成全部源码的编译与链接。该检查没有启动应用、操作真实桌面或申请系统权限。实际的辅助功能授权、指针拖动、文本输入、媒体键、音频设备读写、快捷指令、扫码及 iPhone 证书安装，仍需用户在最终应用中验收，不能算作已通过真实设备测试。

合成输入、系统组合键、媒体键、URL 与文件夹打开、快捷指令启动，回执均为 unverified；启动进程成功只表示请求启动，不能证明外部效果。应用运行状态、剪贴板、音量等只在确实读回时标记 verified。某些 HDMI/外接音频设备不提供软件音量，会给出中文失败原因。音量和静音允许分别设置，静音单独读回确认即可标记 verified，不依赖设备提供音量控制。

应用列表扫描 /Applications、/System/Applications、~/Applications 的常用目录并加入当前运行的普通应用，安装目录最多缓存 60 秒，不保证覆盖任意自定义磁盘中的全部应用。系统快捷键使用 macOS 常见默认映射，用户改键或目标应用拦截后可能没有效果。快捷指令要求已有准确名称，最多同时启动 4 个，不通过 shell 执行。

PhoneMacRebuild 是保留的内部工程代号和数据目录名；用户界面统一显示“掌控”。应用图标、签名与打包由根目录脚本负责。辅助功能权限依赖最终安装路径和签名；更换构建或位置后，可能需要在系统设置中移除旧授权条目并重新添加本次应用。


## 2026-11-07 联调修复

系统 Safari 的 /Applications 入口可能是隐藏的符号链接，真实 Bundle 位于 Cryptexes。发现应用时先识别 .app 入口，再跳过隐藏的普通目录；统一解析链接后读取 Bundle 标识和名称，打开应用也复用这个已发现的路径，不再只依赖 LaunchServices 查询。目录缓存仍为 60 秒。

再次从 Finder 打开已在菜单栏后台运行的掌控时，应用显式重读本机配置、通知服务 reload，并显示设置窗口。此操作不写回默认配置或覆盖用户刚保存的文件；读取失败时保留当前状态并显示中文错误。原样 Unicode 文本事件明确清空 down/up 修饰键 flags，避免实体键盘上按住 Command/Shift 等时污染文本输入。

只读 Swift smoke 在本机确认隐藏 Safari 链接原先被跳过，修复后 apps.list 包含 com.apple.Safari。此 smoke 仅读取系统应用元数据，不启动 Safari、不发送输入、不申请权限。重新打开应用的窗口行为和实体修饰键组合仍需最终应用中的界面联调验证。
