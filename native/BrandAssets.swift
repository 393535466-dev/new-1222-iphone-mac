import AppKit

@MainActor
enum BrandAssets {
    private static func image(_ name: String) -> NSImage {
        guard let url = Bundle.main.url(forResource: name, withExtension: "png"),
              let image = NSImage(contentsOf: url) else {
            return NSImage(size: NSSize(width: 1, height: 1))
        }
        return image
    }

    static let lockup = image("BrandLockup")
    static let menuIcon: NSImage = {
        let icon = image("MenuBarIcon")
        icon.size = NSSize(width: 18, height: 18)
        icon.isTemplate = false
        return icon
    }()
}
