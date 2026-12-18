import AppKit
import ServiceManagement
import SwiftUI

let settingsWidth: CGFloat = 460
let blockedOpacity = 0.35
let formJoinTrim: CGFloat = 10
let settingsHeight: CGFloat = 560

@MainActor
final class LoginItem: ObservableObject {
    @Published private(set) var status = SMAppService.mainApp.status
    @Published private(set) var failure: String?

    var isEnabled: Bool { status == .enabled }
    var needsApproval: Bool { status == .requiresApproval }

    func refresh() {
        status = SMAppService.mainApp.status
    }

    func set(_ enabled: Bool) {
        do {
            if enabled {
                try SMAppService.mainApp.register()
            } else {
                try SMAppService.mainApp.unregister()
            }
            failure = nil
        } catch {
            failure = error.localizedDescription
        }
        refresh()
    }
}

struct AlertsForm: View {
    let isBlocked: Bool
    @AppStorage(AlertPreferences.lowKey) private var low = true
    @AppStorage(AlertPreferences.thresholdKey) private var threshold = AlertPreferences.defaultThreshold
    @AppStorage(AlertPreferences.reachedKey) private var reached = true
    @AppStorage(AlertPreferences.backKey) private var back = true
    @AppStorage(AlertPreferences.signedOutKey) private var signedOut = true

    var body: some View {
        Form {
            Section {
                Toggle(isOn: $low) {
                    Text("Running low")
                    Text("When a 5-hour or weekly limit drops below the level you pick")
                }
                Picker("Alert when", selection: $threshold) {
                    ForEach(AlertPreferences.thresholds, id: \.self) { Text("\($0)% left").tag($0) }
                }
                .disabled(!low)
                Toggle(isOn: $reached) {
                    Text("Limit reached")
                    Text("When a limit hits 100%")
                }
                Toggle(isOn: $back) {
                    Text("Limit available again")
                    Text("When a limit you hit resets")
                }
                Toggle(isOn: $signedOut) {
                    Text("Signed out")
                    Text("When an account's sign-in disappears")
                }
            } header: {
                Text("Alerts")
            } footer: {
                Text("Alerts work while Usageboard is running.").font(.caption).foregroundStyle(.secondary)
            }
            .disabled(isBlocked)
            .opacity(isBlocked ? blockedOpacity : 1)
        }
        .settingsFormStyle()
        .overlay {
            if isBlocked {
                blockedCard
            }
        }
        .onChange(of: low) { _, on in confirmIfTurnedOn(on) }
        .onChange(of: reached) { _, on in confirmIfTurnedOn(on) }
        .onChange(of: back) { _, on in confirmIfTurnedOn(on) }
        .onChange(of: signedOut) { _, on in confirmIfTurnedOn(on) }
    }

    private var blockedCard: some View {
        VStack(spacing: 10) {
            Image(systemName: "bell.slash.fill").font(.system(size: 26)).foregroundStyle(.orange)
            Text("Notifications are off").font(.headline)
            Text("Turn them on in System Settings to use alerts.").font(.callout).foregroundStyle(.secondary)
            Button("Open System Settings") { NSWorkspace.shared.open(notificationSettingsURL) }
                .controlSize(.large)
        }
        .padding(20)
        .background(RoundedRectangle(cornerRadius: 12).fill(Color(nsColor: .windowBackgroundColor))
            .shadow(color: .black.opacity(0.18), radius: 8, y: 2))
    }

    private func confirmIfTurnedOn(_ on: Bool) {
        guard on else { return }
        Task { await Notifier.shared.confirmEnabled() }
    }
}

extension View {
    func settingsFormStyle() -> some View {
        formStyle(.grouped)
            .scrollDisabled(true)
            .frame(width: settingsWidth)
            .fixedSize(horizontal: false, vertical: true)
    }
}

enum DisplayPreferences {
    static let modelLimitsKey = "display.modelLimits"
    static let appearanceKey = "display.appearance"
}

enum AppearanceMode: String, CaseIterable {
    case system, light, dark

    var title: String { rawValue.capitalized }

    var appearance: NSAppearance? {
        switch self {
        case .system: nil
        case .light: NSAppearance(named: .aqua)
        case .dark: NSAppearance(named: .darkAqua)
        }
    }

    static var stored: AppearanceMode {
        AppearanceMode(rawValue: UserDefaults.standard.string(forKey: DisplayPreferences.appearanceKey) ?? "") ?? .system
    }

    @MainActor
    static func applyStored() {
        NSApp.appearance = stored.appearance
    }
}

struct DisplaySettings: View {
    @AppStorage(DisplayPreferences.modelLimitsKey) private var showModelLimits = true
    @AppStorage(DisplayPreferences.appearanceKey) private var appearance = AppearanceMode.system

    var body: some View {
        Picker("Appearance", selection: $appearance) {
            ForEach(AppearanceMode.allCases, id: \.self) { Text($0.title).tag($0) }
        }
        .pickerStyle(.segmented)
        .onChange(of: appearance) { _, _ in AppearanceMode.applyStored() }
        Toggle(isOn: $showModelLimits) {
            Text("Model-specific weekly limits")
            Text("Show caps like Fable under Weekly when your plan has them")
        }
    }
}

struct SettingsView: View {
    @ObservedObject var loginItem: LoginItem
    @ObservedObject var model: Model
    @ObservedObject var notifier = Notifier.shared

    var body: some View {
        ScrollView {
            content
        }
        .frame(width: settingsWidth, height: settingsHeight)
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            loginItem.refresh()
            Task { await notifier.refreshPermission() }
        }
    }

    private var content: some View {
        VStack(spacing: 0) {
            Form {
                Section("General") {
                    Toggle("Open at login", isOn: Binding(get: { loginItem.isEnabled }, set: { loginItem.set($0) }))
                    if loginItem.needsApproval {
                        HStack {
                            Text("macOS needs your approval in Login Items.")
                                .font(.callout).foregroundStyle(.secondary)
                            Spacer()
                            Button("Open Login Items") { SMAppService.openSystemSettingsLoginItems() }
                        }
                    }
                    if let failure = loginItem.failure {
                        Text(failure).font(.callout).foregroundStyle(.red)
                    }
                    DisplaySettings()
                }
            }
            .settingsFormStyle()
            AlertsForm(isBlocked: notifier.isBlocked)
                .padding(.top, -formJoinTrim)
            WindowStartForm(accounts: model.snapshot?.accounts ?? [])
                .padding(.top, -formJoinTrim)
        }
    }
}

@MainActor
final class SettingsWindow {
    static let shared = SettingsWindow()
    private let loginItem = LoginItem()
    private var window: NSWindow?

    func show(model: Model) {
        let window = self.window ?? makeWindow(model: model)
        self.window = window
        loginItem.refresh()
        if !window.isVisible {
            center(window, onScreenAt: NSEvent.mouseLocation)
        }
        NSApp.activate()
        window.makeKeyAndOrderFront(nil)
    }

    private func makeWindow(model: Model) -> NSWindow {
        let host = NSHostingController(rootView: SettingsView(loginItem: loginItem, model: model))
        host.sizingOptions = .preferredContentSize
        let window = NSWindow(contentViewController: host)
        window.title = "Settings"
        window.styleMask = [.titled, .closable]
        window.isReleasedWhenClosed = false
        return window
    }

    private func center(_ window: NSWindow, onScreenAt point: NSPoint) {
        guard let screen = NSScreen.screens.first(where: { $0.frame.contains(point) }) ?? NSScreen.main else { return }
        let visible = screen.visibleFrame
        let size = window.frame.size
        window.setFrameOrigin(NSPoint(x: visible.midX - size.width / 2, y: visible.midY - size.height / 2))
    }
}

@MainActor
func makeKeyboardMenu() -> NSMenu {
    let main = NSMenu()
    let shortcuts: [(String, Selector, String, NSEvent.ModifierFlags)] = [
        ("Close Window", #selector(NSWindow.performClose(_:)), "w", [.command]),
        ("Undo", Selector(("undo:")), "z", [.command]),
        ("Redo", Selector(("redo:")), "z", [.command, .shift]),
        ("Cut", #selector(NSText.cut(_:)), "x", [.command]),
        ("Copy", #selector(NSText.copy(_:)), "c", [.command]),
        ("Paste", #selector(NSText.paste(_:)), "v", [.command]),
        ("Select All", #selector(NSText.selectAll(_:)), "a", [.command]),
    ]
    let submenu = NSMenu(title: "Edit")
    for (title, action, key, modifiers) in shortcuts {
        let item = NSMenuItem(title: title, action: action, keyEquivalent: key)
        item.keyEquivalentModifierMask = modifiers
        submenu.addItem(item)
    }
    let holder = NSMenuItem()
    holder.submenu = submenu
    main.addItem(holder)
    return main
}
