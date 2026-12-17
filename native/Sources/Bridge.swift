import Foundation
import Darwin

typealias Row = [String: Any]
extension Dictionary where Key == String, Value == Any {
    func text(_ key: String, _ fallback: String = "") -> String {
        guard let value = self[key] as? String, !value.isEmpty else { return fallback }
        return value
    }
    func int(_ key: String) -> Int { (self[key] as? NSNumber)?.intValue ?? 0 }
    func double(_ key: String, _ fallback: Double = 0) -> Double { (self[key] as? NSNumber)?.doubleValue ?? fallback }
    func flag(_ key: String) -> Bool { self[key] as? Bool ?? false }
    func rows(_ key: String) -> [Row] { self[key] as? [Row] ?? [] }
    func strings(_ key: String) -> [String] { self[key] as? [String] ?? [] }
    func row(_ key: String) -> Row { self[key] as? Row ?? [:] }
    func adding(_ data: Row) -> Row { merging(data) { _, new in new } }
}
extension String {
    var clean: String { trimmingCharacters(in: .whitespacesAndNewlines) }
    var fields: [String] { split(separator: ",").map { String($0).clean }.filter { !$0.isEmpty } }
}
struct Problem: LocalizedError {
    var errorDescription: String?
    init(_ reason: String) { errorDescription = reason }
}
enum Bridge {
    static let runtime = Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers/Baton")
    static func run(_ op: String, _ values: Row = [:], prompt: ((String) -> Void)? = nil) throws -> Row {
        #if DEBUG
        if CommandLine.arguments.contains("--snapshot") { return sample(op) }
        #endif
        let p = Process(), input = Pipe(), output = Pipe(), errors = Pipe()
        p.executableURL = runtime
        p.arguments = ["-I", "-B", "-m", "exchange_mail.desktop"]
        p.currentDirectoryURL = URL(fileURLWithPath: "/")
        p.standardInput = input
        p.standardOutput = output
        p.standardError = errors
        let data = try JSONSerialization.data(withJSONObject: values.adding(["op":op]))
        errors.fileHandleForReading.readabilityHandler = { pipe in
            let chunk = pipe.availableData
            if chunk.isEmpty { pipe.readabilityHandler = nil; return }
            if let prompt, let line = String(data: chunk, encoding: .utf8),
               line.contains("https://"), line.count < 1024 {
                DispatchQueue.main.async { prompt(line.clean) }
            }
        }
        defer { errors.fileHandleForReading.readabilityHandler = nil }
        try p.run()
        try input.fileHandleForWriting.write(contentsOf: data)
        try input.fileHandleForWriting.close()
        let result = output.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        guard p.terminationStatus == 0,
              let row = (try? JSONSerialization.jsonObject(with: result)) as? Row else {
            throw Problem("The Baton helper stopped unexpectedly. Check your mailbox before repeating any changes.")
        }
        if row["error"] != nil { throw Problem(row.text("message", "The mail helper could not finish.")) }
        return row
    }
    static func request(_ op: String, _ values: Row = [:], prompt: ((String) -> Void)? = nil) async throws -> Row {
        try await Task.detached(priority: .userInitiated) { try run(op, values, prompt: prompt) }.value
    }
}

/// A single, user-local connection for ephemeral prompts. No decision is replayed on reconnect.
final class ReviewChannel {
    private var file: FileHandle?
    private let lock = NSLock()
    func send(_ row: Row) {
        lock.lock(); defer { lock.unlock() }
        if let bytes = try? JSONSerialization.data(withJSONObject: row) {
            try? file?.write(contentsOf: bytes + Data([10]))
        }
    }
    private func connect(_ path: String) throws -> FileHandle {
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        addr.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
        let chars = Array(path.utf8) + [UInt8(0)]
        guard chars.count <= MemoryLayout.size(ofValue: addr.sun_path) else { throw Problem("Invalid socket path.") }
        withUnsafeMutableBytes(of: &addr.sun_path) { $0.copyBytes(from: chars) }
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { throw Problem("Local socket unavailable.") }
        let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        var yes: Int32 = 1, uid: uid_t = 0, gid: gid_t = 0
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &yes, socklen_t(MemoryLayout.size(ofValue: yes)))
        let result = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        guard result == 0, getpeereid(fd, &uid, &gid) == 0, uid == getuid() else {
            throw Problem("Could not connect to the private review service.")
        }
        return handle
    }
    func listen(_ handler: @escaping (Row) -> Void) {
        DispatchQueue.global(qos: .utility).async { [self] in
            var delay = 1.0
            while true {
                do {
                    let status = try Bridge.run("connect")
                    let handle = try connect(status.text("socket"))
                    lock.lock(); file = handle; lock.unlock()
                    send(["op":"review-ui"])
                    var buffer = Data()
                    while true {
                        let chunk = handle.availableData
                        if chunk.isEmpty { break }
                        buffer.append(chunk)
                        while let end = buffer.firstIndex(of: 10) {
                            guard let row = try JSONSerialization.jsonObject(with: buffer[..<end]) as? Row else {
                                throw Problem("Invalid review message.")
                            }
                            buffer.removeSubrange(...end)
                            delay = 1
                            DispatchQueue.main.async { handler(row) }
                        }
                        if buffer.count > 8 * 1024 * 1024 { break }
                    }
                } catch { /* A service upgrade drops the socket. Reconnect without retrying a send. */ }
                lock.lock(); try? file?.close(); file = nil; lock.unlock()
                DispatchQueue.main.async { handler(["event":"disconnected"]) }
                Thread.sleep(forTimeInterval: delay)
                delay = min(delay * 2, 30)
            }
        }
    }
}
