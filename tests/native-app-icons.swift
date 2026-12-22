// Read-only integration check against real installed apps; never opens or controls them.
import AppKit

enum IconCheckError: Error { case failed(String) }
@main
struct IconCheck {
    @MainActor static func main() async throws {
        let actions = NativeActions()
        let started = Date()
        let list = await actions.execute(["op": "apps.list"])
        guard let data = list["data"] as? [String: Any], let apps = data["apps"] as? [[String: Any]] else {
            throw IconCheckError.failed("Missing app list")
        }
        let listBytes = try JSONSerialization.data(withJSONObject: list).count
        var found = 0, largest = 0, total = 0, missing: [String] = []
        for offset in stride(from: 0, to: apps.count, by: 9) {
            let ids = apps[offset..<min(offset + 9, apps.count)].compactMap { $0["id"] as? String }
            let result = await actions.execute(["op": "apps.icons", "appIDs": ids])
            let bytes = try JSONSerialization.data(withJSONObject: result).count
            largest = max(largest, bytes); total += bytes
            guard bytes < 256 * 1024, let resultData = result["data"] as? [String: Any],
                  let icons = resultData["icons"] as? [[String: Any]], icons.count == ids.count else {
                throw IconCheckError.failed("Invalid icon page")
            }
            for item in icons {
                let id = item["id"] as? String ?? "unknown"
                guard let icon = item["icon"] as? String, icon.hasPrefix("data:image/png;base64,"),
                      icon.utf8.count <= 24 * 1024,
                      let png = Data(base64Encoded: String(icon.dropFirst("data:image/png;base64,".count))),
                      let bitmap = NSBitmapImageRep(data: png), bitmap.pixelsWide == 64, bitmap.pixelsHigh == 64 else {
                    missing.append(id); continue
                }
                var visible = false
                for y in 0..<64 where !visible {
                    for x in 0..<64 where !visible { visible = (bitmap.colorAt(x: x, y: y)?.alphaComponent ?? 0) > 0 }
                }
                guard visible else { throw IconCheckError.failed("Blank image: " + id) }
                found += 1
            }
        }
        let checked = ["com.tencent.xinWeChat", "com.apple.iWork.Pages", "com.apple.systempreferences"]
            .filter { id in apps.contains { $0["id"] as? String == id } && !missing.contains(id) }
        print(String(data: try JSONSerialization.data(withJSONObject: ["apps": apps.count, "icons": found,
            "missing": missing, "reportedAppsWithIcons": checked, "listBytes": listBytes,
            "largestPageBytes": largest, "allPageBytes": total,
            "elapsedSeconds": Date().timeIntervalSince(started)], options: [.sortedKeys]), encoding: .utf8)!)
        guard missing.isEmpty else { throw IconCheckError.failed("Some installed app icons were unavailable") }
        let rejected = await actions.execute(["op": "apps.icons", "appIDs": Array(repeating: "com.apple.finder", count: 10)])
        guard rejected["ok"] as? Bool == false else { throw IconCheckError.failed("Unbounded request accepted") }
    }
}
