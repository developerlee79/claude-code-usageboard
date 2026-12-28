import AppKit
import SwiftUI

struct ScriptError: LocalizedError {
    let script: String
    let status: Int32
    let stderr: String

    var message: String {
        let trimmed = stderr.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? "\(script) failed (exit \(status))" : String(trimmed.suffix(300))
    }

    var errorDescription: String? { "\(script) failed: \(message)" }
}

enum Loader {
    static func run(_ arguments: [String]) throws -> Data {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: python)
        process.arguments = arguments
        let out = Pipe()
        let err = Pipe()
        process.standardOutput = out
        process.standardError = err
        try process.run()
        let data = out.fileHandleForReading.readDataToEndOfFile()
        let errData = err.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        guard process.terminationStatus == 0 else {
            throw ScriptError(script: URL(fileURLWithPath: arguments.first ?? "").lastPathComponent,
                              status: process.terminationStatus,
                              stderr: String(data: errData, encoding: .utf8) ?? "")
        }
        return data
    }

    static func snapshot(alertSettings: String? = nil) throws -> Snapshot {
        let arguments = [dataScript] + (alertSettings.map { ["--alerts", $0] } ?? [])
        return try JSONDecoder().decode(Snapshot.self, from: run(arguments))
    }
}

@MainActor
final class Model: ObservableObject {
    @Published var snapshot: Snapshot?
    @Published var error: String?
    @Published private(set) var isPolling = false
    private var timer: Timer?

    init(autoRefresh: Bool = true) {
        guard autoRefresh else { return }
        reload()
        timer = Timer.scheduledTimer(withTimeInterval: refreshInterval, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.reload() }
        }
    }

    func reload() {
        let alertSettings: String
        do {
            alertSettings = try AlertPreferences.json()
        } catch {
            self.error = "Couldn't read alert settings: \(error.localizedDescription)"
            return
        }
        Task.detached {
            let result = Result { try Loader.snapshot(alertSettings: alertSettings) }
            await MainActor.run {
                self.apply(result)
                if case .success(let snapshot) = result {
                    Notifier.shared.post(snapshot.alerts ?? [], accounts: snapshot.accounts)
                }
            }
            await Notifier.shared.refreshPermission()
        }
    }

    func pollNow() {
        guard !isPolling else { return }
        isPolling = true
        Task {
            do {
                _ = try await Task.detached { try Loader.run([pollScript]) }.value
            } catch {
                showAlert("Couldn't refresh usage", errorMessage(error))
            }
            isPolling = false
            reload()
        }
    }

    static func staleUsageMessage(_ snapshot: Snapshot?) -> String? {
        guard let snapshot, snapshot.usageStale else { return nil }
        guard let age = Format.ago(snapshot.usageUpdatedAt) else {
            return "No usage data yet: the usage poller hasn't run."
        }
        return "Usage hasn't updated for \(age): the usage poller may have stopped. Alerts are paused."
    }

    func apply(_ result: Result<Snapshot, Error>) {
        switch result {
        case .success(let snapshot):
            self.snapshot = snapshot
            self.error = nil
        case .failure(let failure):
            self.error = failure.localizedDescription
        }
    }

    static func menuImage(accounts: [Account], scale: CGFloat) -> NSImage {
        let renderer = ImageRenderer(content: MenuGauges(accounts: accounts))
        renderer.scale = scale
        let image = renderer.nsImage ?? NSImage()
        image.isTemplate = false
        return image
    }
}

enum Format {
    static func date(_ iso: String?) -> Date? {
        guard let iso else { return nil }
        let fractional = ISO8601DateFormatter()
        fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return ISO8601DateFormatter().date(from: iso) ?? fractional.date(from: iso)
    }

    static func duration(_ iso: String?, now: Date = Date()) -> String? {
        date(iso).map { span(minutes: max(0, Int($0.timeIntervalSince(now) / 60))) }
    }

    static func ago(_ iso: String?, now: Date = Date()) -> String? {
        date(iso).map { span(minutes: max(0, Int(now.timeIntervalSince($0) / 60))) }
    }

    private static func span(minutes: Int) -> String {
        let days = minutes / 1440
        let hours = (minutes % 1440) / 60
        let mins = minutes % 60
        if days > 0 { return "\(days)d \(hours)h" }
        if hours > 0 { return "\(hours)h \(mins)m" }
        return "\(mins)m"
    }

    static func until(_ iso: String?, now: Date = Date()) -> String {
        duration(iso, now: now).map { "resets in \($0)" } ?? "reset time unknown"
    }

    static func resetsAt(_ iso: String?, now: Date = Date()) -> String {
        guard let target = date(iso) else { return "reset time unknown" }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = Calendar.current.isDate(target, inSameDayAs: now) ? "HH:mm" : "EEE HH:mm"
        return "resets at \(formatter.string(from: target))"
    }

    static func color(_ percent: Double) -> Color {
        percent >= 80 ? .red : percent >= 60 ? .orange : .green
    }

    static func tint(_ percent: Double) -> AnyShapeStyle {
        percent >= 80 ? AnyShapeStyle(.red) : percent >= 60 ? AnyShapeStyle(.orange) : AnyShapeStyle(.primary)
    }
}
