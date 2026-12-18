import AppKit
import Combine
import SwiftUI

@MainActor
final class StatusController: NSObject, NSApplicationDelegate, NSPopoverDelegate {
    private let model = Model()
    private let popover = NSPopover()
    private var statusItem: NSStatusItem?
    private var subscriptions: [AnyCancellable] = []
    private var outsideClickMonitor: Any?

    func applicationDidFinishLaunching(_ notification: Notification) {
        Notifier.shared.activate()
        Notifier.shared.onOpen = { [weak self] in self?.openPopover() }
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        item.button?.target = self
        item.button?.action = #selector(handleClick(_:))
        item.button?.sendAction(on: [.leftMouseUp, .rightMouseUp])
        statusItem = item

        let host = NSHostingController(rootView: DashboardView(model: model))
        host.sizingOptions = .preferredContentSize
        popover.contentViewController = host
        popover.behavior = .semitransient
        popover.animates = true
        popover.delegate = self

        subscriptions = [
            Publishers.CombineLatest3(model.$snapshot, model.$error, Notifier.shared.$problem)
                .sink { [weak self] snapshot, error, problem in
                    self?.updateIcon(snapshot: snapshot, error: error, alertProblem: problem)
                },
            NotificationCenter.default.publisher(for: UserDefaults.didChangeNotification)
                .throttle(for: .milliseconds(iconThrottleMilliseconds), scheduler: DispatchQueue.main, latest: true)
                .sink { [weak self] _ in
                    guard let self else { return }
                    self.popover.appearance = AppearanceMode.stored.appearance
                    self.updateIcon(snapshot: self.model.snapshot, error: self.model.error,
                                    alertProblem: Notifier.shared.problem)
                },
        ]
    }

    private func updateIcon(snapshot: Snapshot?, error: String?, alertProblem: String?) {
        let accounts = snapshot?.accounts ?? []
        let scale = NSScreen.screens.map(\.backingScaleFactor).max() ?? 2
        let isDegraded = error != nil || snapshot?.usageStale == true
            || accounts.contains { !$0.signInNeeded && ($0.usage.stale || !$0.usage.ok) }
        statusItem?.button?.image = Model.menuImage(accounts: accounts, scale: scale)
        statusItem?.button?.appearsDisabled = isDegraded
        statusItem?.button?.toolTip = [
            statusTooltip(accounts),
            error.map { "Data load failed: \($0)" },
            Model.staleUsageMessage(snapshot),
            alertProblem,
        ]
            .compactMap { $0 }
            .filter { !$0.isEmpty }
            .joined(separator: "\n")
    }

    @objc private func handleClick(_ sender: NSStatusBarButton) {
        if NSApp.currentEvent?.type == .rightMouseUp {
            showExitMenu(from: sender)
        } else {
            togglePopover(from: sender)
        }
    }

    private func openPopover() {
        guard !popover.isShown, let button = statusItem?.button else { return }
        togglePopover(from: button)
    }

    private func togglePopover(from button: NSStatusBarButton) {
        if popover.isShown {
            popover.performClose(nil)
            return
        }
        NSApp.activate()
        popover.appearance = AppearanceMode.stored.appearance
        popover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
        installPopoverFill()
        popover.contentViewController?.view.window?.makeKey()
        outsideClickMonitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak self] _ in
            MainActor.assumeIsolated { self?.popover.performClose(nil) }
        }
    }

    private func installPopoverFill() {
        guard let contentView = popover.contentViewController?.view.window?.contentView,
              let frameView = contentView.superview,
              !frameView.subviews.contains(where: { $0 is PopoverFillView }) else { return }
        let fill = PopoverFillView(frame: frameView.bounds)
        fill.autoresizingMask = [.width, .height]
        frameView.addSubview(fill, positioned: .below, relativeTo: contentView)
    }

    func popoverDidClose(_ notification: Notification) {
        AccentPanel.shared.close()
        if let monitor = outsideClickMonitor {
            NSEvent.removeMonitor(monitor)
            outsideClickMonitor = nil
        }
    }

    private func showExitMenu(from button: NSStatusBarButton) {
        popover.performClose(nil)
        let menu = NSMenu()
        let add = NSMenuItem(title: "Add account\u{2026}", action: #selector(addAccount), keyEquivalent: "")
        add.target = self
        menu.addItem(add)
        let settings = NSMenuItem(title: "Settings\u{2026}", action: #selector(openSettings), keyEquivalent: "")
        settings.target = self
        menu.addItem(settings)
        menu.addItem(.separator())
        let exit = NSMenuItem(title: "Exit", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "")
        exit.target = NSApp
        menu.addItem(exit)
        statusItem?.menu = menu
        button.performClick(nil)
        statusItem?.menu = nil
    }

    @objc private func addAccount() {
        model.promptAddAccount()
    }

    @objc private func openSettings() {
        SettingsWindow.shared.show(model: model)
    }
}
