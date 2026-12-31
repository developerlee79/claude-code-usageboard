import AppKit
import SwiftUI

let accountsScript = "\(home)/.claude/scripts/cc_accounts.py"
let defaultConfigDir = "\(home)/.claude"
let commandFieldWidth: CGFloat = 220
let commandFieldHeight: CGFloat = 24

struct NewAccount: Decodable {
    let label: String
    let configDir: String
    let command: String
}

struct RemovedAccount: Decodable {
    let removed: String
    let warnings: [String]
}

enum AccountActions {
    static func add(_ command: String) async throws -> NewAccount {
        let data = try await Task.detached { try Loader.run([accountsScript, "add", command]) }.value
        return try JSONDecoder().decode(NewAccount.self, from: data)
    }

    static func remove(_ label: String) async throws -> RemovedAccount {
        let data = try await Task.detached { try Loader.run([accountsScript, "remove", label]) }.value
        return try JSONDecoder().decode(RemovedAccount.self, from: data)
    }

    static func signIn(command: String, configDir: String) throws {
        var lines = ["#!/bin/zsh", "echo \(shellQuote("Signing in to Claude for '\(command)'"))"]
        if configDir != defaultConfigDir {
            lines.append("export CLAUDE_CONFIG_DIR=\(shellQuote(configDir))")
        }
        lines.append(#"claude="$(command -v claude || echo "$HOME/.local/bin/claude")""#)
        lines.append(#""$claude" auth login"#)
        lines.append(#"echo "Updating usage...""#)
        lines.append("\(shellQuote(python)) \(shellQuote(pollScript)) >/dev/null")
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("usageboard-login-\(command).command")
        try (lines.joined(separator: "\n") + "\n").write(to: url, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: url.path)
        guard NSWorkspace.shared.open(url) else {
            throw ScriptError(script: "Terminal", status: 1, stderr: "Could not open Terminal for sign-in")
        }
    }

    static func shellQuote(_ value: String) -> String {
        "'" + value.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }
}

func errorMessage(_ error: Error) -> String {
    (error as? ScriptError)?.message ?? error.localizedDescription
}

@MainActor
func showAlert(_ title: String, _ message: String, style: NSAlert.Style = .warning) {
    let alert = NSAlert()
    alert.alertStyle = style
    alert.messageText = title
    alert.informativeText = message
    NSApp.activate()
    alert.runModal()
}

extension Model {
    func promptAddAccount(draft: String = "") {
        guard let command = askForCommand(
            title: "Add a Claude account",
            message: "Choose the CLI command for the new account (e.g. claude-team). Terminal opens next so you can sign in.",
            current: draft,
            placeholder: "claude-team",
            confirm: "Add"
        ), !command.isEmpty else { return }
        Task {
            let account: NewAccount
            do {
                account = try await AccountActions.add(command)
            } catch {
                showAlert("Couldn't add \u{201C}\(command)\u{201D}", errorMessage(error))
                promptAddAccount(draft: command)
                return
            }
            reload()
            do {
                try AccountActions.signIn(command: account.command, configDir: account.configDir)
            } catch {
                showAlert("Added \u{201C}\(account.command)\u{201D}",
                          "Couldn't open Terminal for sign-in (\(errorMessage(error))). Right-click the account to sign in.")
            }
        }
    }

    func signIn(_ account: Account) {
        do {
            try AccountActions.signIn(command: account.command, configDir: account.configDir)
        } catch {
            showAlert("Couldn't start sign-in", errorMessage(error))
        }
    }

    func changeCommand(_ account: Account) {
        guard let command = askForCommand(
            title: "Change command for \u{201C}\(account.alias)\u{201D}",
            message: "Creates ~/.local/bin/<new command> for this account. Sign-in, settings and history stay as they are.",
            current: account.command
        ), command != account.command, !command.isEmpty else { return }
        runAccountScript(["rename", account.label, command], failureTitle: "Couldn't change the command")
    }

    func changeAlias(_ account: Account) {
        guard let command = askForCommand(
            title: "Command alias for \u{201C}\(account.alias)\u{201D}",
            message: "Opens the same account as \u{201C}claude\u{201D}. Leave empty to remove the alias.",
            current: account.aliasCommand ?? "",
            placeholder: "claude-main"
        ), command != (account.aliasCommand ?? "") else { return }
        runAccountScript(command.isEmpty ? ["clear-alias"] : ["set-alias", command],
                         failureTitle: "Couldn't change the alias")
    }

    private func askForCommand(title: String, message: String, current: String,
                               placeholder: String? = nil, confirm: String = "Save") -> String? {
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = message
        let field = NSTextField(string: current)
        field.placeholderString = placeholder
        field.frame = NSRect(x: 0, y: 0, width: commandFieldWidth, height: commandFieldHeight)
        alert.accessoryView = field
        alert.addButton(withTitle: confirm)
        alert.addButton(withTitle: "Cancel")
        alert.window.initialFirstResponder = field
        NSApp.activate()
        guard alert.runModal() == .alertFirstButtonReturn else { return nil }
        return field.stringValue.trimmingCharacters(in: .whitespaces)
    }

    private func runAccountScript(_ arguments: [String], failureTitle: String) {
        Task {
            do {
                _ = try await Task.detached { try Loader.run([accountsScript] + arguments) }.value
                reload()
            } catch {
                showAlert(failureTitle, errorMessage(error))
            }
        }
    }

    func confirmRemove(_ account: Account) {
        let alert = NSAlert()
        alert.messageText = "Remove \u{201C}\(account.alias)\u{201D}?"
        alert.informativeText = """
            This signs the account out, deletes ~/.local/bin/\(account.command) \
            and moves \(account.configDir.replacingOccurrences(of: home, with: "~")) to the Trash. \
            Shared settings, skills and project history are not touched.
            """
        alert.addButton(withTitle: "Remove").hasDestructiveAction = true
        alert.addButton(withTitle: "Cancel")
        NSApp.activate()
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        Task {
            do {
                let result = try await AccountActions.remove(account.label)
                UserDefaults.standard.removeObject(forKey: account.aliasKey)
                UserDefaults.standard.removeObject(forKey: account.accentKey)
                reload()
                if !result.warnings.isEmpty {
                    showAlert("Removed with warnings", result.warnings.joined(separator: "\n"), style: .informational)
                }
            } catch {
                showAlert("Couldn't remove \u{201C}\(account.alias)\u{201D}", errorMessage(error))
            }
        }
    }
}
