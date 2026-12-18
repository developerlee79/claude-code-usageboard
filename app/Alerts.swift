import AppKit
@preconcurrency import UserNotifications

let notificationSettingsURL = URL(string: "x-apple.systempreferences:com.apple.Notifications-Settings.extension")!

enum AlertKind: String, Decodable {
    case low, reached, back
    case signedOut = "signed_out"
}

enum UsageWindow: String, Decodable {
    case fiveHour = "five_hour"
    case sevenDay = "seven_day"

    var title: String { self == .sevenDay ? "Weekly" : "5-hour" }
}

struct AlertEvent: Decodable {
    let label: String
    let kind: AlertKind
    let window: UsageWindow?
    let percent: Double?
    let resetsAt: String?
    let reason: SignInReason?

    var identifier: String { "\(label).\(window?.rawValue ?? "account").\(kind.rawValue)" }
}

enum AlertPreferences {
    static let lowKey = "alerts.low"
    static let thresholdKey = "alerts.threshold"
    static let reachedKey = "alerts.reached"
    static let backKey = "alerts.back"
    static let signedOutKey = "alerts.signedOut"
    static let thresholds = [30, 20, 10]
    static let defaultThreshold = 20

    private struct Payload: Encodable {
        let low: Bool
        let threshold: Int
        let reached: Bool
        let back: Bool
        let signedOut: Bool
    }

    static func registerDefaults() {
        UserDefaults.standard.register(defaults: [
            lowKey: true, thresholdKey: defaultThreshold, reachedKey: true, backKey: true, signedOutKey: true,
        ])
    }

    static var anyEnabled: Bool {
        [lowKey, reachedKey, backKey, signedOutKey].contains { UserDefaults.standard.bool(forKey: $0) }
    }

    static func json() throws -> String {
        let defaults = UserDefaults.standard
        let payload = Payload(low: defaults.bool(forKey: lowKey), threshold: defaults.integer(forKey: thresholdKey),
                              reached: defaults.bool(forKey: reachedKey), back: defaults.bool(forKey: backKey),
                              signedOut: defaults.bool(forKey: signedOutKey))
        return String(decoding: try JSONEncoder().encode(payload), as: UTF8.self)
    }
}

@MainActor
final class Notifier: NSObject, ObservableObject, UNUserNotificationCenterDelegate {
    static let shared = Notifier()
    static let deniedMessage = "Alerts are off: allow notifications for Usageboard in System Settings \u{2192} Notifications."

    enum Permission: Equatable {
        case allowed
        case notAsked
        case denied
        case failed(String)
    }

    @Published private(set) var permission = Permission.notAsked
    @Published private(set) var problem: String?
    var onOpen: (() -> Void)?

    var isBlocked: Bool {
        switch permission {
        case .denied, .failed: true
        case .allowed, .notAsked: false
        }
    }

    func activate() {
        UNUserNotificationCenter.current().delegate = self
        Task { update(await currentPermission(asking: AlertPreferences.anyEnabled)) }
    }

    func refreshPermission() async {
        update(await currentPermission(asking: false))
    }

    func post(_ events: [AlertEvent], accounts: [Account]) {
        guard !events.isEmpty else { return }
        Task {
            let permission = await currentPermission(asking: true)
            update(permission)
            guard permission == .allowed else { return }
            for event in events {
                let alias = accounts.first { $0.label == event.label }?.alias ?? event.label
                await deliver(id: event.identifier, title: Self.title(event, alias: alias), body: Self.body(event))
            }
        }
    }

    func confirmEnabled() async {
        let permission = await currentPermission(asking: true)
        update(permission)
        switch permission {
        case .allowed, .notAsked:
            return
        case .denied:
            Self.showPermissionDialog(detail: "Turn on notifications for Usageboard in System Settings so alerts can appear.")
        case .failed(let message):
            Self.showPermissionDialog(detail: message)
        }
    }

    static func makePermissionDialog(detail: String) -> NSAlert {
        let alert = NSAlert()
        alert.messageText = "Notifications are off for Usageboard"
        alert.informativeText = detail
        alert.addButton(withTitle: "Open System Settings")
        alert.addButton(withTitle: "Not Now")
        return alert
    }

    private static func showPermissionDialog(detail: String) {
        let alert = makePermissionDialog(detail: detail)
        NSApp.activate()
        if alert.runModal() == .alertFirstButtonReturn {
            NSWorkspace.shared.open(notificationSettingsURL)
        }
    }

    private func update(_ permission: Permission) {
        self.permission = permission
        guard AlertPreferences.anyEnabled else {
            problem = nil
            return
        }
        switch permission {
        case .allowed, .notAsked: problem = nil
        case .denied: problem = Self.deniedMessage
        case .failed(let message): problem = message
        }
    }

    private func currentPermission(asking: Bool) async -> Permission {
        let center = UNUserNotificationCenter.current()
        switch await center.notificationSettings().authorizationStatus {
        case .authorized, .provisional:
            return .allowed
        case .notDetermined:
            guard asking else { return .notAsked }
            do {
                return try await center.requestAuthorization(options: [.alert, .sound]) ? .allowed : .denied
            } catch {
                return .failed("Couldn't ask for notification permission: \(error.localizedDescription)")
            }
        default:
            return .denied
        }
    }

    private func deliver(id: String, title: String, body: String) async {
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        content.sound = .default
        do {
            try await UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: id, content: content, trigger: nil))
        } catch {
            problem = "Couldn't show an alert: \(error.localizedDescription)"
        }
    }

    static func title(_ event: AlertEvent, alias: String) -> String {
        let window = event.window?.title ?? ""
        switch event.kind {
        case .low: return "\(alias) \u{00B7} \(window) limit running low"
        case .reached: return "\(alias) \u{00B7} \(window) limit reached"
        case .back: return "\(alias) \u{00B7} \(window) limit is back"
        case .signedOut: return "\(alias) \u{00B7} \((event.reason ?? .signedOut).title)"
        }
    }

    static func body(_ event: AlertEvent) -> String {
        let when = Format.duration(event.resetsAt).map { "\(Format.resetsAt(event.resetsAt)) (in \($0))" }
        switch event.kind {
        case .low:
            let left = event.percent.map { "\(Int((100 - $0).rounded()))% left" }
            return [left, when].compactMap { $0 }.joined(separator: " \u{00B7} ")
        case .reached:
            return when.map { $0.prefix(1).uppercased() + $0.dropFirst() } ?? "Reset time unknown"
        case .back:
            return event.percent.map { "The window reset. Usage is at \(Int($0.rounded()))%." } ?? "The window reset."
        case .signedOut:
            return "Click Sign In on the account in Usageboard to sign in again."
        }
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
                                            willPresent notification: UNNotification) async -> UNNotificationPresentationOptions {
        [.banner, .sound]
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
                                            didReceive response: UNNotificationResponse) async {
        await MainActor.run { onOpen?() }
    }
}
