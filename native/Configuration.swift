import Foundation
import Darwin

struct AIConfiguration: Codable {
    var provider = "deepseek"
    var baseURL = "https://api.deepseek.com/v1"
    var model = "deepseek-flash"
    var apiKey = ""
}
struct SpeechConfiguration: Codable {
    var provider = "aliyun"
    var model = "qwen3-asr-flash-realtime"
    var apiKey = ""
    var workspace = ""
    var endpoint = ""
    init() {}
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        provider = try c.decodeIfPresent(String.self, forKey: .provider) ?? "aliyun"
        model = try c.decodeIfPresent(String.self, forKey: .model) ?? "qwen3-asr-flash-realtime"
        apiKey = try c.decodeIfPresent(String.self, forKey: .apiKey) ?? ""
        workspace = try c.decodeIfPresent(String.self, forKey: .workspace) ?? ""
        endpoint = try c.decodeIfPresent(String.self, forKey: .endpoint) ?? ""
    }
}
enum WeChatSendShortcut: String, Codable {
    case returnKey
    case commandReturn
}

struct RebuildConfiguration: Codable {
    var ai = AIConfiguration()
    var speech = SpeechConfiguration()
    var allowShell = false
    var weChatSendShortcut: WeChatSendShortcut?
}

enum ConfigurationStore {
    static var directory: URL {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("PhoneMacRebuild", isDirectory: true)
    }
    static var file: URL { directory.appendingPathComponent("config.json") }
    static func prepare() throws {
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true,
                                               attributes: [.posixPermissions: 0o700])
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: directory.path)
    }
    static func load() throws -> RebuildConfiguration {
        try prepare()
        guard FileManager.default.fileExists(atPath: file.path) else { return RebuildConfiguration() }
        var result = try JSONDecoder().decode(RebuildConfiguration.self, from: Data(contentsOf: file))
        result.allowShell = false
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file.path)
        return result
    }
    static func save(_ configuration: RebuildConfiguration) throws {
        try prepare()
        var safe = configuration
        safe.allowShell = false
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        let data = try encoder.encode(safe)
        if FileManager.default.fileExists(atPath: file.path) {
            let previous = try Data(contentsOf: file)
            try atomicPrivateWrite(previous, to: directory.appendingPathComponent("config.previous.json"))
        }
        try atomicPrivateWrite(data, to: file)
    }
    // Create with 0600 before writing any key; rename only after a complete fsync.
    private static func atomicPrivateWrite(_ data: Data, to destination: URL) throws {
        let temp = directory.appendingPathComponent(".config-\(UUID().uuidString).tmp")
        let fd = open(temp.path, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0o600)
        guard fd >= 0 else { throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
        var closed = false
        defer {
            if !closed { close(fd) }
            unlink(temp.path)
        }
        try data.withUnsafeBytes { (bytes: UnsafeRawBufferPointer) in
            guard let base = bytes.baseAddress else { return }
            var offset = 0
            while offset < bytes.count {
                let count = Darwin.write(fd, base.advanced(by: offset), bytes.count - offset)
                if count < 0 && errno == EINTR { continue }
                guard count > 0 else { throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
                offset += count
            }
        }
        guard fsync(fd) == 0 else { throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
        guard close(fd) == 0 else { closed = true; throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
        closed = true
        guard rename(temp.path, destination.path) == 0 else { throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
    }
}
