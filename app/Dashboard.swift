import AppKit
import SwiftUI

struct ScopedLine: View {
    let limit: ScopedLimit

    var body: some View {
        GridRow {
            Text(limit.name).foregroundStyle(.secondary).padding(.leading, scopedLineIndent)
            Text("\(Int(limit.utilization.rounded()))%").monospacedDigit()
                .foregroundStyle(Color.primary.opacity(usageLabelOpacity))
            Text("own weekly cap").foregroundStyle(.secondary)
        }
        .font(.system(size: 11))
    }
}

struct UsageLine: View {
    let title: String
    let window: Window?
    var note: WindowNote?
    @AppStorage(showResetTimeKey) private var showsResetTime = false

    var body: some View {
        let percent = window?.utilization
        GridRow {
            Text(title).font(.system(size: 11)).foregroundStyle(Color.primary.opacity(usageLabelOpacity))
            Text(percent.map { "\(Int($0.rounded()))%" } ?? "–")
                .font(.system(size: 12, weight: .medium)).monospacedDigit()
                .foregroundStyle(percent.map(Format.tint) ?? AnyShapeStyle(.secondary))
                .gridColumnAlignment(.trailing)
            trailing(hasPercent: percent != nil).font(.system(size: 11))
        }
    }

    @ViewBuilder private func trailing(hasPercent: Bool) -> some View {
        if let note {
            HStack(spacing: 3) {
                Text(note.text)
                Image(systemName: note.failure == nil ? "alarm" : "exclamationmark.triangle").font(.system(size: 10))
            }
            .foregroundStyle(note.failure == nil ? AnyShapeStyle(.secondary) : AnyShapeStyle(.orange))
            .help(note.failure.map { "Couldn't start the 5-hour window today: \($0)" } ?? "Starts early from Settings")
        } else if hasPercent {
            Text(showsResetTime ? Format.resetsAt(window?.resetsAt) : Format.until(window?.resetsAt))
                .foregroundStyle(.secondary)
                .onTapGesture { showsResetTime.toggle() }
                .help("Click to switch between time left and reset time")
        }
    }
}

struct PollButton: View {
    let title: String
    @ObservedObject var model: Model

    var body: some View {
        Button(model.isPolling ? "Checking\u{2026}" : title) { model.pollNow() }
            .controlSize(.small)
            .disabled(model.isPolling)
    }
}

struct UsageProblem: View {
    let title: String
    let hint: String
    let model: Model

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Label(title, systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
            Text(hint).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            PollButton(title: "Retry Now", model: model)
        }
        .font(.system(size: 11))
    }
}

struct TokenProblem: View {
    let account: Account
    @ObservedObject var model: Model

    var body: some View {
        HStack(spacing: 8) {
            if model.refreshingTokens.contains(account.label) {
                ProgressView().controlSize(.small)
                Text("Refreshing token\u{2026}").foregroundStyle(.secondary)
            } else if let reason = model.refreshFailures[account.label] {
                Label("Couldn't refresh", systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
                    .help(reason)
                Button("Retry") { model.refreshToken(account) }
                Button("Sign In\u{2026}") { model.signIn(account) }
            } else {
                Label("Token expired", systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
                Button("Refresh") { model.refreshToken(account) }
            }
        }
        .controlSize(.small)
        .font(.system(size: 11))
    }
}

struct AccountCard: View {
    let account: Account
    let model: Model
    @AppStorage private var storedAlias: String
    @State private var isEditingAlias = false
    @State private var aliasDraft = ""
    @FocusState private var isAliasFocused: Bool
    @AppStorage private var storedAccent: String
    @AppStorage(DisplayPreferences.modelLimitsKey) private var showModelLimits = true
    @ObservedObject private var windowSchedule = WindowSchedule.shared
    @State private var detailsHeight = cardGaugeMinSize

    init(account: Account, model: Model) {
        self.account = account
        self.model = model
        _storedAlias = AppStorage(wrappedValue: "", account.aliasKey)
        _storedAccent = AppStorage(wrappedValue: "", account.accentKey)
    }

    private var alias: String { storedAlias.isEmpty ? account.defaultAlias : storedAlias }
    private var accent: NSColor {
        NSColor(hex: storedAccent) ?? NSColor(hex: account.defaultAccentHex) ?? .systemBlue
    }

    private var gauge: some View {
        Gauge(fiveHour: account.usage.windows["five_hour"]?.utilization,
              weekly: account.usage.windows["seven_day"]?.utilization, accent: Color(nsColor: accent), style: .card(size: detailsHeight),
              signedOut: account.signInNeeded)
            .contentShape(Circle())
            .onTapGesture {
                AccentPanel.shared.open(key: account.accentKey, title: "\(alias) Color", current: accent,
                                        clickedAt: NSEvent.mouseLocation,
                                        beside: NSApp.currentEvent?.window?.frame)
            }
            .help("Click to change account color")
    }

    @ViewBuilder private var aliasLabel: some View {
        if isEditingAlias {
            TextField(account.defaultAlias, text: $aliasDraft)
                .textFieldStyle(.roundedBorder)
                .font(.system(size: 13, weight: .semibold))
                .frame(width: 96)
                .focused($isAliasFocused)
                .onAppear { isAliasFocused = true }
                .onSubmit(commitAlias)
                .onExitCommand { isEditingAlias = false }
                .onChange(of: isAliasFocused) { _, focused in
                    if !focused && isEditingAlias { commitAlias() }
                }
        } else {
            Text(alias)
                .font(.system(size: 13, weight: .semibold))
                .lineLimit(1)
                .onTapGesture {
                    aliasDraft = storedAlias
                    isEditingAlias = true
                }
                .help("Click to rename · leave empty to reset to \(account.defaultAlias) · command: \(account.command)")
        }
    }

    private func commitAlias() {
        storedAlias = aliasDraft.trimmingCharacters(in: .whitespacesAndNewlines)
        isEditingAlias = false
    }

    private var details: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                aliasLabel
                if account.signInNeeded {
                    Text(account.signInTitle).font(.system(size: 11, weight: .semibold)).foregroundStyle(.red)
                } else {
                    Text(account.email ?? "No email")
                        .font(.system(size: 11)).foregroundStyle(.secondary).lineLimit(1)
                        .help(account.organization ?? "")
                }
            }
            Grid(alignment: .leading, horizontalSpacing: usageColumnSpacing, verticalSpacing: usageRowSpacing) {
                UsageLine(title: "5-hour", window: account.usage.windows["five_hour"],
                          note: windowSchedule.settings.note(for: account))
                UsageLine(title: "Weekly", window: account.usage.windows["seven_day"])
                if showModelLimits {
                    ForEach(account.usage.scoped) { ScopedLine(limit: $0) }
                }
            }
        }
    }

    private var signInPrompt: some View {
        HStack(spacing: 8) {
            Button("Sign In\u{2026}") { model.signIn(account) }
                .controlSize(.small)
            if !account.usage.windows.isEmpty {
                Text("Last known usage").font(.system(size: 11)).foregroundStyle(.secondary)
                    .lineLimit(1).fixedSize()
            }
        }
    }

    @ViewBuilder private var footer: some View {
        if account.signInNeeded {
            signInPrompt
        } else if account.usage.isTokenExpired {
            TokenProblem(account: account, model: model)
        } else if let title = account.usage.problemTitle {
            UsageProblem(title: title, hint: account.usage.recoveryHint, model: model)
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top, spacing: cardGaugeSpacing) {
                gauge
                details
                    .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { detailsHeight = max($0, cardGaugeMinSize) }
                Spacer(minLength: 0)
            }
            footer
        }
        .contentShape(Rectangle())
        .contextMenu {
            Text("Command: \(account.command)")
            if let alias = account.aliasCommand {
                Text("Alias: \(alias)")
            }
            Button(account.signInNeeded ? "Sign in\u{2026}" : "Sign in again\u{2026}") { model.signIn(account) }
            if account.configDir == defaultConfigDir {
                Button(account.aliasCommand.map { "Change command alias (\($0))\u{2026}" } ?? "Add command alias\u{2026}") {
                    model.changeAlias(account)
                }
            }
            if account.renamable {
                Button("Change command (\(account.command))\u{2026}") { model.changeCommand(account) }
            }
            if account.managed {
                Divider()
                Button("Remove account\u{2026}", role: .destructive) { model.confirmRemove(account) }
            }
        }
    }
}

struct Notice: View {
    let text: String
    let color: Color

    var body: some View {
        Text(text).font(.system(size: 11)).foregroundStyle(color)
            .fixedSize(horizontal: false, vertical: true)
            .padding(.bottom, 10)
    }
}

struct DashboardView: View {
    @ObservedObject var model: Model

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if let error = model.error {
                Notice(text: error, color: .red)
            }
            if let stale = Model.staleUsageMessage(model.snapshot) {
                Notice(text: stale, color: .orange)
            }
            ForEach(Array((model.snapshot?.accounts ?? []).enumerated()), id: \.element.id) { index, account in
                if index > 0 {
                    Divider().padding(.vertical, cardDividerSpacing)
                }
                AccountCard(account: account, model: model)
            }
        }
        .padding(dashboardPadding)
        .frame(width: dashboardWidth)
        .fixedSize(horizontal: false, vertical: true)
        .contentShape(Rectangle())
        .onTapGesture { NSApp.keyWindow?.makeFirstResponder(nil) }
    }
}
