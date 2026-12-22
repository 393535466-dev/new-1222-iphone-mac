import AppKit
import Foundation

// A local child process for the opt-in test server. It shares the product's
// NativeActions implementation without replacing or restarting the installed app.
@main
struct NativeTaskHost {
    @MainActor
    static func main() async {
        let app = NSApplication.shared
        app.setActivationPolicy(.prohibited)
        let actions = NativeActions()
        while let line = await Task.detached(operation: { readLine() }).value {
            guard line.utf8.count <= 1_048_576,
                  let data = line.data(using: .utf8),
                  let request = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let id = request["id"] as? String,
                  let action = request["action"] as? [String: Any] else { break }
            let result: [String: Any]
            if action["op"] as? String == "configure" {
                if let raw = action["weChatSendShortcut"] as? String, let shortcut = WeChatSendShortcut(rawValue: raw) {
                    actions.weChatSendShortcut = shortcut
                }
                result = ["ok": true, "message": "测试设置已就绪。", "data": [:], "verification": "verified"]
            } else {
                result = await actions.execute(action)
            }
            guard let response = try? JSONSerialization.data(withJSONObject: ["id": id, "result": result]),
                  var text = String(data: response, encoding: .utf8) else { break }
            text += "\n"
            let bytes = Data(text.utf8)
            // Keep writes smaller than the FIFO buffer, including app lists
            // and icon responses. The JSONL reader reconstructs the full frame.
            for offset in stride(from: 0, to: bytes.count, by: 4096) {
                FileHandle.standardOutput.write(bytes.subdata(in: offset..<min(offset + 4096, bytes.count)))
            }
        }
        actions.shutdown()
    }
}
