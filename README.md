# Claude Code Usageboard

A macOS menu-bar dashboard for people who run more than one Claude Code account on the same Mac.
It shows each account's 5-hour and weekly usage as rings, warns you before a limit runs out,
and can open the next 5-hour window early so it resets when you need it.

<img src="docs/usageboard.png" width="340" alt="Usageboard dashboard with three accounts">

This is an unofficial tool. It is not affiliated with or endorsed by Anthropic.

## Features

- **Rings in the menu bar** — one gauge per account: the outer ring is the 5-hour window, the inner ring the weekly limit, the dot in the middle is the account's color (green under 60%, orange from 60%, red from 80%).
- **Account cards** — 5-hour and weekly usage with time to reset (click to switch to the reset clock time), plus model-specific weekly caps such as Fable when your plan has them.
- **Several accounts** — each extra account gets its own config folder (`~/.claude-<name>`) and launcher command (`~/.local/bin/<command>`), sharing your settings, agents, skills and hooks through symlinks. Add, rename or remove accounts from the app.
- **Sign-in status** — accounts that are signed out, whose login expired, or whose token is rejected are marked, with a Sign In button that opens Terminal on `claude auth login` for that account.
- **Recovery hints** — when usage can't be fetched, the card keeps the last known values, says what to do and offers **Retry Now**, or **Refresh** when the access token couldn't be renewed. Signing in from the app updates the card as soon as the login finishes. Right-click an account to sign in again at any time.
- **Alerts** — macOS notifications when a limit runs low (30/20/10% left), hits 100%, becomes available again, or an account signs out.
- **Start the 5-hour window early** — at a time you choose (weekdays or every day), selected accounts with no window running get one short Haiku message, so the window resets five hours later. Uses a little usage; runs only if the Mac is awake then.
- **Statusline and CLI** — `cclimits` prints a usage report in the terminal, and `cc_statusline.py` can be used as a Claude Code statusline (`L 41%·74% A 20%·50%`).
- Light, dark or system appearance; opens at login if you want.

## Requirements

- macOS 14 or later
- Python 3.10 or later (Homebrew's `python3` works)
- Xcode Command Line Tools (`xcode-select --install`) to build the app
- Claude Code installed and signed in (`claude`)

## Install

```sh
git clone https://github.com/developerlee79/claude-code-usageboard.git
cd claude-code-usageboard
./install.sh
```

`install.sh`:

1. copies the Python scripts and `cclimits` to `~/.claude/scripts`,
2. builds `~/Applications/Usageboard.app`,
3. installs a LaunchAgent that polls usage every 3 minutes,
4. opens the app.

Set `PYTHON_BIN` to pick a specific Python. On first run macOS may ask whether Python can read the Claude Code keychain items; choose **Always Allow**.

## Using it

- **Left-click** the menu-bar icon to open the dashboard.
- **Right-click** for *Add account…*, *Settings…* and *Exit*.
- On a card: click the ring to pick the account color, click the name to rename it, click the reset time to switch between time left and clock time, right-click for the account's command, sign-in, command changes and removal.
- **Settings**: open at login, appearance, model-specific limits, alerts, and the early 5-hour window schedule.

### Accounts from the command line

```sh
python3 ~/.claude/scripts/cc_accounts.py list
python3 ~/.claude/scripts/cc_accounts.py add claude-team        # creates ~/.claude-team and the `claude-team` command
python3 ~/.claude/scripts/cc_accounts.py rename <label> <command>
python3 ~/.claude/scripts/cc_accounts.py remove <label>         # signs out, removes the command, moves the folder to Trash
python3 ~/.claude/scripts/cc_accounts.py set-alias <command>    # extra command name for the default account
python3 ~/.claude/scripts/cc_accounts.py clear-alias
```

The registry lives in `~/.claude/accounts.json`. Without it, the default account (`~/.claude`) is used. An optional `"short"` field on an account sets its one-letter statusline label.

### Statusline

To show usage in Claude Code's statusline, add to `~/.claude/settings.json`:

```json
"statusLine": { "type": "command", "command": "python3 ~/.claude/scripts/cc_statusline.py" }
```

The usage part hides itself when the session has been idle for 30 minutes.

## How it works

```
LaunchAgent (every 3 min)
  cc-usage-poll.py --start-windows
    reads each account's OAuth token from the keychain
    renews an expired token by running claude -p "/usage"
    GET https://api.anthropic.com/api/oauth/usage
    writes ~/.claude/usage-windows.json and usage-statusline.txt
    opens scheduled 5-hour windows (cc_window_start.py)

Usageboard.app (every 15 s)
  cc_dashboard_data.py --alerts <settings>
    merges the registry, sign-in state and cached usage into one JSON snapshot
    evaluates alerts (cc_alerts.py)
  renders the menu-bar rings, cards and notifications
```

The usage endpoint is the one behind Claude Code's `/usage` command. It is not a documented public API and may change. The poller reads access tokens from the keychain and sends them only to `api.anthropic.com`; it never prints them or writes them to disk.

Access tokens expire after about eight hours. When the poller finds an expired one, it runs `claude -p "/usage"` for that account so Claude Code renews its own keychain item; this makes no model call. The poller never uses the refresh token itself. Signed-out accounts and logins that have ended are skipped and need a new sign-in. Each attempt by the background poller leaves one `token renewal` line in the poller log.

### Files

| Path | Contents |
|---|---|
| `~/.claude/accounts.json` | account registry |
| `~/.claude/usage-windows.json` | latest usage per account |
| `~/.claude/usage-statusline.txt` | rendered statusline segment |
| `~/.claude/usageboard-alerts.json` | alert state (what was already sent) |
| `~/.claude/usageboard-window.json` | early-start schedule |
| `~/.claude/usageboard-window-state.json` | early-start results per day |
| `~/.claude/usage-poll.log` | poller log |
| `~/.claude/usage-poll.lock` | empty lock file, so polls run one at a time |

## Uninstall

```sh
./uninstall.sh
```

Removes the app, the LaunchAgent and the installed scripts. Your data files and account folders are kept.

## Development

```sh
(cd scripts && for t in test_*.py; do python3 "$t"; done)

./app/build.sh                                            # builds ~/Applications/Usageboard.app
~/Applications/Usageboard.app/Contents/MacOS/Usageboard --snapshot /tmp/board.png   # renders the dashboard, menu icon and settings to PNG
```

The app is plain SwiftUI + AppKit compiled with `swiftc`; there is no Xcode project.

## License

MIT. See [LICENSE](LICENSE).
