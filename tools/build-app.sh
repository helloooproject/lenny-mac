#!/bin/sh
# Builds Lenny.app next to this folder's README: his own window, Dock icon, and View > Keep on Top.
#   tools/build-app.sh              -> ./Lenny.app (uses this Lenny folder, port 8181)
#   PORT=8282 tools/build-app.sh    -> a different port
# Needs the Xcode command line tools (xcode-select --install). Move Lenny.app anywhere; it remembers this folder.
set -e
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
PORT="${PORT:-8181}"
VERSION="$(tr -d '[:space:]' < VERSION)"
APP="$ROOT/Lenny.app"
XML_ROOT=$(printf '%s' "$ROOT" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g')   # a folder name with & or < can't break the plist
case "$PORT" in *[!0-9]*|"") echo "PORT must be a number"; exit 1;; esac
case "$VERSION" in *[!0-9.]*|"") echo "VERSION must look like 1.2.3"; exit 1;; esac

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
swiftc -O -target "$(uname -m)-apple-macos12.0" -o "$APP/Contents/MacOS/Lenny" tools/LennyApp.swift -framework Cocoa -framework WebKit
# his hands: clicking buttons by name, and Apple's on-device model for loosely worded commands. Optional: without it
# (an old Xcode), the exact phrases still work
swiftc -O -target "$(uname -m)-apple-macos12.0" -o "$APP/Contents/MacOS/lenny-hands" tools/LennyHands.swift -framework Cocoa 2>/dev/null \
  || echo "Note: skipped lenny-hands (needs a newer Xcode); clicking by name and loose wording are off"

# icon from the favicon (sips + iconutil ship with macOS)
SET="$(mktemp -d)/Lenny.iconset"; mkdir -p "$SET"
for s in 16 32 64 128 256 512; do
  sips -z $s $s assets/app-icon.png --out "$SET/icon_${s}x${s}.png" >/dev/null
  d=$((s * 2)); sips -z $d $d assets/app-icon.png --out "$SET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$SET" -o "$APP/Contents/Resources/Lenny.icns"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Lenny</string>
  <key>CFBundleDisplayName</key><string>Lenny</string>
  <key>CFBundleIdentifier</key><string>io.github.helloooproject.lenny</string>
  <key>CFBundleExecutable</key><string>Lenny</string>
  <key>CFBundleIconFile</key><string>Lenny</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSContactsUsageDescription</key><string>Lenny looks up who you want to email or text.</string>
  <key>NSCalendarsFullAccessUsageDescription</key><string>Lenny tells you what's next on your calendar.</string>
  <key>NSCalendarsUsageDescription</key><string>Lenny tells you what's next on your calendar.</string>
  <key>NSRemindersFullAccessUsageDescription</key><string>Lenny puts your reminders in Reminders so they stick.</string>
  <key>NSRemindersUsageDescription</key><string>Lenny puts your reminders in Reminders so they stick.</string>
  <key>NSMicrophoneUsageDescription</key><string>Lenny listens so he can answer you.</string>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
  <key>LennyRoot</key><string>$XML_ROOT</string>
  <key>LennyPort</key><string>$PORT</string>
</dict></plist>
PLIST

# a Developer ID (if you have one) keeps the mic permission across rebuilds; otherwise ad-hoc
IDENTITY=$(security find-identity -v -p codesigning 2>/dev/null | grep "Developer ID Application" | head -1 | awk '{print $2}')
[ -f "$APP/Contents/MacOS/lenny-hands" ] && codesign --force --sign "${IDENTITY:--}" "$APP/Contents/MacOS/lenny-hands" >/dev/null
codesign --force --sign "${IDENTITY:--}" "$APP" >/dev/null
echo "Built $APP"
