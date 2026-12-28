import AppKit
import Combine
import SwiftUI

let home = FileManager.default.homeDirectoryForCurrentUser.path
let pythonPathKey = "pythonPath"
let pythonCandidates = ["/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"]
let python = UserDefaults.standard.string(forKey: pythonPathKey)
    ?? pythonCandidates.first { FileManager.default.isExecutableFile(atPath: $0) }
    ?? pythonCandidates[pythonCandidates.count - 1]
let dataScript = "\(home)/.claude/scripts/cc_dashboard_data.py"
let pollScript = "\(home)/.claude/scripts/cc-usage-poll.py"
let refreshInterval: TimeInterval = 15
let dashboardWidth: CGFloat = 340
let cardGaugeSpacing: CGFloat = 12
let cardGaugeMinSize: CGFloat = 40
let scopedLineIndent: CGFloat = 10
let usageColumnSpacing: CGFloat = 8
let usageRowSpacing: CGFloat = 3
let dashboardPadding: CGFloat = 14
let cardDividerSpacing: CGFloat = 10
let usageLabelOpacity = 0.8

let cardRingRatio: CGFloat = 0.1375
let cardGapRatio: CGFloat = 0.05
let cardBadgeRatio: CGFloat = 0.35
let snapshotSettleSeconds = 0.2
let iconThrottleMilliseconds = 50
let showResetTimeKey = "showResetTime"
let defaultAccents = ["local": "#007AFF"]
let accentPalette = ["#30B0C7", "#5856D6", "#A2845E", "#32ADE6", "#00C7BE", "#FF2D55"]
let panelSpacing: CGFloat = 8
let panelTitleOffset: CGFloat = 14

@main
enum Entry {
    static func main() {
        let arguments = CommandLine.arguments
        if let flag = arguments.firstIndex(of: "--snapshot") {
            guard flag + 1 < arguments.count else {
                FileHandle.standardError.write(Data("usage: Usageboard --snapshot <output.png>\n".utf8))
                exit(64)
            }
            let code = MainActor.assumeIsolated { writeSnapshot(to: arguments[flag + 1]) }
            exit(code)
        }
        AlertPreferences.registerDefaults()
        MainActor.assumeIsolated {
            let app = NSApplication.shared
            let controller = StatusController()
            app.delegate = controller
            app.setActivationPolicy(.accessory)
            app.mainMenu = makeKeyboardMenu()
            AppearanceMode.applyStored()
            app.run()
        }
    }

    @MainActor
    static func writeSnapshot(to path: String) -> Int32 {
        let model = Model(autoRefresh: false)
        model.apply(Result { try Loader.snapshot() })
        let accounts = model.snapshot?.accounts ?? []
        let background = Color(nsColor: popoverFill)
        let menu = HStack(spacing: 0) {
            MenuGauges(accounts: accounts).padding(4).background(Color.white)
            MenuGauges(accounts: accounts).padding(4).background(Color.black)
        }
        let saved = saveHosted(DashboardView(model: model).background(background), to: path)
            && save(menu, scale: 8, to: path.replacingOccurrences(of: ".png", with: "-menu.png"))
            && saveHosted(SettingsView(loginItem: LoginItem(), model: model),
                          to: path.replacingOccurrences(of: ".png", with: "-settings.png"))
            && saveHosted(AlertsForm(isBlocked: true),
                          to: path.replacingOccurrences(of: ".png", with: "-settings-blocked.png"))
        guard saved else { return 1 }
        print(statusTooltip(accounts))
        return model.error == nil ? 0 : 2
    }

    @MainActor
    static func saveHosted(_ view: some View, to path: String) -> Bool {
        let host = NSHostingView(rootView: view)
        host.frame.size = host.fittingSize
        let window = NSWindow(contentRect: host.frame, styleMask: [.borderless], backing: .buffered, defer: false)
        window.contentView = host
        host.layoutSubtreeIfNeeded()
        RunLoop.current.run(until: Date(timeIntervalSinceNow: snapshotSettleSeconds))
        host.frame.size = host.fittingSize
        host.layoutSubtreeIfNeeded()
        host.display()
        guard let bitmap = host.bitmapImageRepForCachingDisplay(in: host.bounds) else {
            FileHandle.standardError.write(Data("Render failed: \(path)\n".utf8))
            return false
        }
        host.cacheDisplay(in: host.bounds, to: bitmap)
        guard let png = bitmap.representation(using: .png, properties: [:]) else { return false }
        do {
            try png.write(to: URL(fileURLWithPath: path))
            return true
        } catch {
            FileHandle.standardError.write(Data("Save failed: \(error.localizedDescription)\n".utf8))
            return false
        }
    }

    @MainActor
    static func save(_ view: some View, scale: CGFloat, to path: String) -> Bool {
        let renderer = ImageRenderer(content: view)
        renderer.scale = scale
        guard let tiff = renderer.nsImage?.tiffRepresentation,
              let png = NSBitmapImageRep(data: tiff)?.representation(using: .png, properties: [:]) else {
            FileHandle.standardError.write(Data("Render failed: \(path)\n".utf8))
            return false
        }
        do {
            try png.write(to: URL(fileURLWithPath: path))
            return true
        } catch {
            FileHandle.standardError.write(Data("Save failed: \(error.localizedDescription)\n".utf8))
            return false
        }
    }
}
