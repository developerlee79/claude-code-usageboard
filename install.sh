#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
BUNDLE_ID="${USAGEBOARD_BUNDLE_ID:-io.github.developerlee79.claude-code-usageboard}"
AGENT_LABEL="$BUNDLE_ID.poll"
SCRIPTS_DIR="$HOME/.claude/scripts"
APP="${USAGEBOARD_APP:-$HOME/Applications/Usageboard.app}"
AGENT_PLIST="$HOME/Library/LaunchAgents/$AGENT_LABEL.plist"
LOG_PATH="$HOME/.claude/usage-poll.log"
SCRIPTS=(cc_accounts.py cc_alerts.py cc_dashboard_data.py cc_window_start.py cc-usage-poll.py cc_usage_render.py cc_statusline.py cclimits)
GUI_DOMAIN="gui/$(id -u)"

find_python() {
    local candidate
    for candidate in "${PYTHON_BIN:-}" /opt/homebrew/bin/python3 /usr/local/bin/python3 "$(command -v python3 || true)"; do
        [ -n "$candidate" ] && [ -x "$candidate" ] || continue
        if "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
            echo "$candidate"
            return 0
        fi
    done
    return 1
}

unload_agent() {
    launchctl bootout "$GUI_DOMAIN/$1" 2>/dev/null || true
    rm -f "$HOME/Library/LaunchAgents/$1.plist"
}

PY="$(find_python)" || { echo "Python 3.10 or newer is required. Set PYTHON_BIN to its path." >&2; exit 1; }
command -v swiftc >/dev/null || { echo "swiftc not found. Run: xcode-select --install" >&2; exit 1; }

mkdir -p "$SCRIPTS_DIR" "$(dirname "$APP")" "$(dirname "$AGENT_PLIST")"
for name in "${SCRIPTS[@]}"; do
    install -m 0644 "$REPO_DIR/scripts/$name" "$SCRIPTS_DIR/$name"
done
chmod +x "$SCRIPTS_DIR/cc-usage-poll.py" "$SCRIPTS_DIR/cclimits"

echo "Compiling the app with swiftc, which takes up to a minute..."
USAGEBOARD_APP="$APP" USAGEBOARD_BUNDLE_ID="$BUNDLE_ID" "$REPO_DIR/app/build.sh" >/dev/null
pkill -x Usageboard 2>/dev/null || true

if [ -n "${MIGRATE_FROM_BUNDLE_ID:-}" ] && defaults read "$MIGRATE_FROM_BUNDLE_ID" >/dev/null 2>&1; then
    defaults export "$MIGRATE_FROM_BUNDLE_ID" - | defaults import "$BUNDLE_ID" -
fi
defaults write "$BUNDLE_ID" pythonPath "$PY"

if [ -n "${LEGACY_AGENT_LABEL:-}" ]; then
    unload_agent "$LEGACY_AGENT_LABEL"
fi
unload_agent "$AGENT_LABEL"
sed -e "s#@LABEL@#$AGENT_LABEL#" \
    -e "s#@PYTHON@#$PY#" \
    -e "s#@SCRIPT@#$SCRIPTS_DIR/cc-usage-poll.py#" \
    -e "s#@LOG@#$LOG_PATH#" \
    "$REPO_DIR/launchd/poll.plist.template" > "$AGENT_PLIST"
launchctl bootstrap "$GUI_DOMAIN" "$AGENT_PLIST"

open "$APP"
echo "Installed $APP"
echo "Poller: $AGENT_LABEL (every 3 minutes, log: $LOG_PATH)"
echo "Python: $PY"
