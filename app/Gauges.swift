import AppKit
import SwiftUI

func statusTooltip(_ accounts: [Account]) -> String {
    let percent: (Double?) -> String = { $0.map { "\(Int($0.rounded()))%" } ?? "–" }
    let condition: (Account) -> String = { account in
        if account.signInNeeded { return " · \(account.signInTitle.lowercased())" }
        if account.usage.stale { return " · last known value" }
        if !account.usage.ok { return " · unavailable" }
        return ""
    }
    return accounts
        .map { "\($0.alias)  5-hour \(percent($0.fiveHour)) · Weekly \(percent($0.weekly))\(condition($0))" }
        .joined(separator: "\n")
}

struct GaugeStyle {
    let size: CGFloat
    let ringWidth: CGFloat
    let ringGap: CGFloat
    let badgeSize: CGFloat
    var badgeAlignment = Alignment.topTrailing

    static let menu = GaugeStyle(size: 22, ringWidth: 3, ringGap: 1, badgeSize: 9)
    static func card(size: CGFloat) -> GaugeStyle {
        GaugeStyle(size: size, ringWidth: size * cardRingRatio, ringGap: size * cardGapRatio,
                   badgeSize: size * (1 - 4 * (cardRingRatio + cardGapRatio)), badgeAlignment: .center)
    }
}

struct SignedOutBadge: View {
    let size: CGFloat

    var body: some View {
        ZStack {
            Circle().fill(Color.red)
            Text("!").font(.system(size: size * 0.72, weight: .heavy)).foregroundStyle(.white)
        }
        .frame(width: size, height: size)
    }
}

struct Ring: View {
    let percent: Double?
    let width: CGFloat

    var body: some View {
        let value = min(max(percent ?? 0, 0), 100)
        let color = percent.map(Format.color) ?? .gray
        ZStack {
            Circle().stroke(Color.gray.opacity(0.45), lineWidth: width)
            Circle().trim(from: 0, to: value / 100)
                .stroke(color, style: StrokeStyle(lineWidth: width, lineCap: .butt))
                .rotationEffect(.degrees(-90))
        }
        .padding(width / 2)
    }
}

struct Gauge: View {
    let fiveHour: Double?
    let weekly: Double?
    let accent: Color
    var style: GaugeStyle = .menu
    var signedOut = false

    var body: some View {
        let step = style.ringWidth + style.ringGap
        ZStack {
            Ring(percent: fiveHour, width: style.ringWidth)
            Ring(percent: weekly, width: style.ringWidth).padding(step)
            Circle().fill(accent).padding(2 * step)
        }
        .frame(width: style.size, height: style.size)
        .overlay(alignment: style.badgeAlignment) {
            if signedOut {
                SignedOutBadge(size: style.badgeSize)
            }
        }
    }
}

struct MenuGauges: View {
    let accounts: [Account]

    var body: some View {
        HStack(spacing: 4) {
            if accounts.isEmpty {
                Gauge(fiveHour: nil, weekly: nil, accent: .gray)
            }
            ForEach(accounts) {
                Gauge(fiveHour: $0.fiveHour, weekly: $0.weekly, accent: Color(nsColor: $0.accent), signedOut: $0.signInNeeded)
            }
        }
    }
}
