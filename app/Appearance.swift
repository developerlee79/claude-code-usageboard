import AppKit
import SwiftUI

let lightPopoverFill = NSColor(srgbRed: 0.965, green: 0.973, blue: 0.984, alpha: 1)

let popoverFill = NSColor(name: nil) { appearance in
    appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua ? .clear : lightPopoverFill
}

final class PopoverFillView: NSView {
    override func viewDidChangeEffectiveAppearance() {
        needsDisplay = true
    }

    override func draw(_ dirtyRect: NSRect) {
        popoverFill.setFill()
        dirtyRect.fill()
    }
}

extension NSColor {
    convenience init?(hex: String) {
        let digits = hex.hasPrefix("#") ? String(hex.dropFirst()) : hex
        guard digits.count == 6, let value = UInt32(digits, radix: 16) else { return nil }
        self.init(srgbRed: CGFloat((value >> 16) & 0xFF) / 255,
                  green: CGFloat((value >> 8) & 0xFF) / 255,
                  blue: CGFloat(value & 0xFF) / 255,
                  alpha: 1)
    }

    var hexString: String {
        let rgb = usingColorSpace(.sRGB) ?? self
        let channel: (CGFloat) -> Int = { Int((min(max($0, 0), 1) * 255).rounded()) }
        return String(format: "#%02X%02X%02X", channel(rgb.redComponent), channel(rgb.greenComponent), channel(rgb.blueComponent))
    }
}

@MainActor
final class AccentPanel: NSObject {
    static let shared = AccentPanel()
    private var key: String?

    func open(key: String, title: String, current: NSColor, clickedAt point: NSPoint, beside anchor: NSRect?) {
        let panel = NSColorPanel.shared
        panel.setTarget(nil)
        panel.showsAlpha = false
        panel.color = current
        panel.title = title
        self.key = key
        panel.setTarget(self)
        panel.setAction(#selector(colorChanged(_:)))
        panel.level = .floating
        place(panel, clickedAt: point, beside: anchor)
        NSApp.activate()
        panel.makeKeyAndOrderFront(nil)
        place(panel, clickedAt: point, beside: anchor)
    }

    private func place(_ panel: NSPanel, clickedAt point: NSPoint, beside anchor: NSRect?) {
        guard let screen = NSScreen.screens.first(where: { $0.frame.contains(point) }) else { return }
        let visible = screen.visibleFrame
        let size = panel.frame.size
        let reference = anchor ?? NSRect(origin: point, size: .zero)
        let leftX = reference.minX - size.width - panelSpacing
        let x = leftX >= visible.minX ? leftX : reference.maxX + panelSpacing
        let top = point.y + panelTitleOffset
        let origin = NSPoint(x: min(max(x, visible.minX), visible.maxX - size.width),
                             y: min(max(top - size.height, visible.minY), visible.maxY - size.height))
        panel.setFrameOrigin(origin)
    }

    func close() {
        guard key != nil else { return }
        key = nil
        NSColorPanel.shared.setTarget(nil)
        NSColorPanel.shared.orderOut(nil)
    }

    @objc private func colorChanged(_ sender: NSColorPanel) {
        guard let key else { return }
        UserDefaults.standard.set(sender.color.hexString, forKey: key)
    }
}
