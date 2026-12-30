#!/bin/bash
# Legt das Release der aktuellen Version als Vorabversion an, falls es fehlt, und hängt Dateien an.
# Die Release Notes kommen aus dem Changelog. Aufruf in der CI: tools/release.sh <Datei> …
set -euo pipefail
cd "$(dirname "$0")/.."
V=$(sed -n 's/^version: *"\(.*\)"/\1/p' ablagebiber/config.yaml | tr -d '\r')
NOTES=$(mktemp)
awk -v v="## $V" '{sub(/\r$/,"")} $0==v{on=1;next} /^## /{on=0} on' ablagebiber/CHANGELOG.md > "$NOTES"
[ -s "$NOTES" ] || { echo "Keine Release Notes für $V im Changelog"; exit 1; }
cat >> "$NOTES" <<TEXT

Vorabversion (Beta). Mit echtem Google Drive und OneDrive, echten Sprachmodell-Anbietern und in einer echten
Home-Assistant-Installation ist sie noch nicht erprobt. Starte im Schattenmodus und halte eine Sicherung.

- App installieren: Repository https://github.com/teteroon/ablagebiber in Home Assistant hinzufügen
- Die Dateien unten brauchst du nur für die Bridge: DMG für einen Mac (iCloud Drive oder OneDrive), ZIP für einen Windows-PC (OneDrive). Beide sind nicht signiert, siehe docs/ABLAGE.md
TEXT
# Mac- und Windows-Lauf können gleichzeitig hier ankommen: Wer zu spät kommt, hängt nur an.
gh release view "v$V" >/dev/null 2>&1 || \
  gh release create "v$V" --target "$GITHUB_SHA" --prerelease --title "Ablagebiber $V (Beta)" --notes-file "$NOTES" || \
  gh release view "v$V" >/dev/null
# Schon veröffentlichte Dateien bleiben, wie sie sind: Eine Änderung braucht eine neue Version.
HAVE=$(gh release view "v$V" --json assets --jq '.assets[].name')
for f in "$@"; do
  if grep -qxF "$(basename "$f")" <<<"$HAVE"; then echo "$(basename "$f") ist schon veröffentlicht"
  else gh release upload "v$V" "$f"; fi
done
