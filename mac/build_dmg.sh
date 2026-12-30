#!/bin/bash
# Baut das DMG der Mac-Bridge (auf macOS): dist/Ablagebiber-Bridge-<Version>.dmg
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
V=$(sed -n 's/^version: *"\(.*\)"/\1/p' "$ROOT/ablagebiber/config.yaml")
STAGE="$(mktemp -d)/Ablagebiber-Bridge"
mkdir -p "$STAGE" "$ROOT/dist"
cp -R "$ROOT/mac/bridge" "$ROOT/mac/launchd" "$ROOT/mac/install.sh" "$STAGE/"
cp "$ROOT/mac/dmg/Installieren.command" "$ROOT/mac/dmg/Entfernen.command" "$ROOT/mac/dmg/LIES MICH.txt" "$STAGE/"
cp "$ROOT/LICENSE" "$STAGE/LIZENZ.txt"
chmod +x "$STAGE/install.sh" "$STAGE/"*.command
hdiutil create -volname "Ablagebiber-Bridge" -srcfolder "$STAGE" -ov -format UDZO "$ROOT/dist/Ablagebiber-Bridge-$V.dmg"
