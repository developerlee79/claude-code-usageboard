#!/usr/bin/env bash
set -euo pipefail

SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
APP="${USAGEBOARD_APP:-$HOME/Applications/Usageboard.app}"
BUNDLE_ID="${USAGEBOARD_BUNDLE_ID:-io.github.developerlee79.claude-code-usageboard}"
MIN_MACOS=14.0

BIN="$(mktemp -d)/Usageboard"
swiftc -O -parse-as-library -target "$(uname -m)-apple-macos$MIN_MACOS" "$SRC_DIR"/*.swift -o "$BIN"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS"
mv "$BIN" "$APP/Contents/MacOS/Usageboard"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleExecutable</key><string>Usageboard</string>
    <key>CFBundleIdentifier</key><string>${BUNDLE_ID}</string>
    <key>CFBundleName</key><string>Usageboard</string>
    <key>CFBundleDisplayName</key><string>Claude Code Usageboard</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleShortVersionString</key><string>1.0</string>
    <key>LSMinimumSystemVersion</key><string>${MIN_MACOS}</string>
    <key>LSUIElement</key><true/>
</dict>
</plist>
PLIST
codesign --force -s - "$APP"
echo "$APP"
