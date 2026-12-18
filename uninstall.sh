#!/usr/bin/env bash
set -euo pipefail

BUNDLE_ID="${USAGEBOARD_BUNDLE_ID:-io.github.developerlee79.claude-code-usageboard}"
AGENT_LABEL="$BUNDLE_ID.poll"
SCRIPTS_DIR="$HOME/.claude/scripts"
APP="${USAGEBOARD_APP:-$HOME/Applications/Usageboard.app}"
SCRIPTS=(cc_accounts.py cc_alerts.py cc_dashboard_data.py cc_window_start.py cc-usage-poll.py cc_usage_render.py cc_statusline.py cclimits)

launchctl bootout "gui/$(id -u)/$AGENT_LABEL" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/$AGENT_LABEL.plist"
pkill -x Usageboard 2>/dev/null || true
rm -rf "$APP"
for name in "${SCRIPTS[@]}"; do
    rm -f "$SCRIPTS_DIR/$name"
done

echo "Removed the app, the poller and the scripts."
echo "Kept your data: ~/.claude/accounts.json, usage-windows.json, usage-statusline.txt,"
echo "usageboard-alerts.json, usageboard-window.json, usageboard-window-state.json and app settings ($BUNDLE_ID)."
