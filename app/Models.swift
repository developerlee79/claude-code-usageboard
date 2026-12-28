import AppKit
import SwiftUI

struct Snapshot: Decodable {
    let usageUpdatedAt: String?
    let usageStale: Bool
    let accounts: [Account]
    let alerts: [AlertEvent]?
}

struct Account: Decodable, Identifiable {
    let label: String
    let configDir: String
    let command: String
    let managed: Bool
    let renamable: Bool
    let aliasCommand: String?
    let signInNeeded: Bool
    let signInReason: SignInReason?
    let email: String?
    let organization: String?
    let usage: Usage
    let windowStartError: String?
    var id: String { label }

    var fiveHour: Double? { !signInNeeded ? usage.windows["five_hour"]?.utilization : nil }
    var weekly: Double? { !signInNeeded ? usage.windows["seven_day"]?.utilization : nil }
    var defaultAlias: String { label.uppercased() }
    var signInTitle: String { (signInReason ?? .signedOut).title }
    var aliasKey: String { "alias.\(label)" }

    var alias: String {
        let stored = UserDefaults.standard.string(forKey: aliasKey) ?? ""
        return stored.isEmpty ? defaultAlias : stored
    }

    var accentKey: String { "color.\(label)" }
    var defaultAccentHex: String {
        defaultAccents[label] ?? accentPalette[label.unicodeScalars.reduce(0) { $0 + Int($1.value) } % accentPalette.count]
    }

    var accent: NSColor {
        UserDefaults.standard.string(forKey: accentKey).flatMap(NSColor.init(hex:))
            ?? NSColor(hex: defaultAccentHex) ?? .systemBlue
    }
}

enum SignInReason: String, Decodable {
    case signedOut = "signed_out"
    case expired
    case rejected

    var title: String {
        switch self {
        case .signedOut: "Signed out"
        case .expired: "Sign-in expired"
        case .rejected: "Sign-in rejected"
        }
    }
}

struct ScopedLimit: Decodable, Identifiable {
    let name: String
    let utilization: Double
    let resetsAt: String?
    var id: String { name }
}

struct Usage: Decodable {
    let ok: Bool
    let stale: Bool
    let error: String?
    let windows: [String: Window]
    let scoped: [ScopedLimit]

    var problemTitle: String? {
        if stale { return "Showing last known value" }
        return ok ? nil : "Usage unavailable"
    }

    func recoveryHint(command: String) -> String {
        switch error {
        case "token_expired":
            "Run \u{201C}\(command)\u{201D} in Terminal to refresh this account's token."
        case "keychain_timeout":
            "The keychain didn't respond in time. If macOS asks for access, allow it. Retrying automatically."
        case "keychain_unreadable":
            "Couldn't read the keychain. Unlock it or allow access, then retry."
        case "no_data":
            "Waiting for the first usage check."
        case "no_window_data":
            "Anthropic returned no usage limits for this account."
        case let code? where code.hasPrefix("http_"):
            "Anthropic returned HTTP \(code.dropFirst("http_".count)). Retrying automatically."
        default:
            "Couldn't get usage from Anthropic. Check your connection. Retrying automatically."
        }
    }
}

struct Window: Decodable {
    let utilization: Double?
    let resetsAt: String?
}
