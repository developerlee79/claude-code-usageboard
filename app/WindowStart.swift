import Foundation
import SwiftUI

let windowSettingsPath = "\(home)/.claude/usageboard-window.json"
let defaultWindowStart = (hour: 7, minute: 0)
let scheduleLookaheadDays = 7
let weekdayRange = 2...6

enum WindowDays: String, CaseIterable, Codable {
    case weekdays, everyday

    var title: String { self == .weekdays ? "Weekdays" : "Every day" }

    func includes(_ date: Date, calendar: Calendar = .current) -> Bool {
        self == .everyday || weekdayRange.contains(calendar.component(.weekday, from: date))
    }
}

struct WindowNote: Equatable {
    let text: String
    let failure: String?
}

struct WindowSettings: Codable, Equatable {
    var startAt: String
    var days: WindowDays
    var accounts: [String]

    static let initial = WindowSettings(
        startAt: String(format: "%02d:%02d", defaultWindowStart.hour, defaultWindowStart.minute),
        days: .weekdays, accounts: [])

    var hourMinute: (hour: Int, minute: Int) {
        let parts = startAt.split(separator: ":").compactMap { Int($0) }
        return parts.count == 2 ? (parts[0], parts[1]) : defaultWindowStart
    }

    func nextStart(after now: Date, calendar: Calendar = .current) -> Date? {
        let (hour, minute) = hourMinute
        for offset in 0...scheduleLookaheadDays {
            guard let day = calendar.date(byAdding: .day, value: offset, to: now),
                  let start = calendar.date(bySettingHour: hour, minute: minute, second: 0, of: day),
                  start > now, days.includes(start, calendar: calendar) else { continue }
            return start
        }
        return nil
    }

    func note(for account: Account, now: Date = Date(), calendar: Calendar = .current) -> WindowNote? {
        guard accounts.contains(account.label), account.usage.ok, !account.signInNeeded else { return nil }
        if let resetsAt = Format.date(account.usage.windows["five_hour"]?.resetsAt), resetsAt > now { return nil }
        if let failure = account.windowStartError {
            return WindowNote(text: "couldn't start", failure: failure)
        }
        guard let next = nextStart(after: now, calendar: calendar) else { return nil }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.calendar = calendar
        formatter.timeZone = calendar.timeZone
        formatter.dateFormat = calendar.isDate(next, inSameDayAs: now) ? "HH:mm" : "EEE HH:mm"
        return WindowNote(text: "starts \(formatter.string(from: next))", failure: nil)
    }
}

@MainActor
final class WindowSchedule: ObservableObject {
    static let shared = WindowSchedule()
    @Published private(set) var settings: WindowSettings
    @Published private(set) var failure: String?

    init() {
        let data = FileManager.default.contents(atPath: windowSettingsPath)
        settings = data.flatMap { try? JSONDecoder().decode(WindowSettings.self, from: $0) } ?? .initial
    }

    func update(_ change: (inout WindowSettings) -> Void) {
        var next = settings
        change(&next)
        guard next != settings else { return }
        do {
            let encoder = JSONEncoder()
            encoder.outputFormatting = [.sortedKeys]
            try encoder.encode(next).write(to: URL(fileURLWithPath: windowSettingsPath), options: .atomic)
            settings = next
            failure = nil
        } catch {
            failure = "Couldn't save: \(error.localizedDescription)"
        }
    }
}

struct WindowStartForm: View {
    let accounts: [Account]
    @ObservedObject var schedule = WindowSchedule.shared

    var body: some View {
        Form {
            Section {
                DatePicker("Start at", selection: startBinding, displayedComponents: .hourAndMinute)
                    .environment(\.locale, Locale(identifier: "en_GB"))
                Picker("Days", selection: Binding(get: { schedule.settings.days },
                                                  set: { days in schedule.update { $0.days = days } })) {
                    ForEach(WindowDays.allCases, id: \.self) { Text($0.title).tag($0) }
                }
                ForEach(accounts) { account in
                    Toggle(isOn: accountBinding(account.label)) {
                        HStack(spacing: 6) {
                            Circle().fill(Color(nsColor: account.accent)).frame(width: 8, height: 8)
                            Text(account.alias)
                            Text(account.command).font(.system(size: 11, design: .monospaced))
                                .foregroundStyle(.secondary)
                        }
                    }
                }
                if let failure = schedule.failure {
                    Text(failure).font(.callout).foregroundStyle(.red)
                }
            } header: {
                Text("Start 5-hour window early")
            }
        }
        .settingsFormStyle()
    }

    private var startBinding: Binding<Date> {
        Binding(
            get: {
                let (hour, minute) = schedule.settings.hourMinute
                return Calendar.current.date(bySettingHour: hour, minute: minute, second: 0, of: Date()) ?? Date()
            },
            set: { date in
                let parts = Calendar.current.dateComponents([.hour, .minute], from: date)
                schedule.update { $0.startAt = String(format: "%02d:%02d", parts.hour ?? 0, parts.minute ?? 0) }
            })
    }

    private func accountBinding(_ label: String) -> Binding<Bool> {
        Binding(
            get: { schedule.settings.accounts.contains(label) },
            set: { on in
                schedule.update { settings in
                    settings.accounts = on ? settings.accounts + [label] : settings.accounts.filter { $0 != label }
                }
            })
    }
}
