#!/bin/bash
# Installiert die Ablagebiber-Bridge auf einem Mac (für die Ablage in iCloud Drive oder OneDrive).
#   HA_IP=<Adresse von Home Assistant> ./install.sh bridge   – installieren oder aktualisieren
#   ABLAGE=onedrive HA_IP=<Adresse> ./install.sh bridge     – Ordner der OneDrive-App statt iCloud Drive
#   ./install.sh copy-token                                  – Token in die Zwischenablage
#   ./install.sh uninstall                                   – Dienst entfernen
# Das Token liegt nur im Schlüsselbund, niemals im Repo.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
PY="${ABLAGEBIBER_PYTHON:-$(command -v python3 || true)}"
LA="$HOME/Library/LaunchAgents"
BR_HOME="$HOME/.ablagebiber-bridge"
LABEL="app.ablagebiber.bridge"

install_bridge() {
  [ -n "$PY" ] && [ -x "$PY" ] || { echo "Python 3 nicht gefunden (ABLAGEBIBER_PYTHON setzen)"; exit 1; }
  if [ ! -f "$BR_HOME/config.json" ] && [ -z "${HA_IP:-}" ]; then
    echo "Bitte die IP-Adresse von Home Assistant angeben: HA_IP=<Adresse> $0 bridge"; exit 1
  fi
  mkdir -p "$BR_HOME/logs" "$LA"
  # Eigene Umgebung: Homebrew-Python erlaubt kein "pip install --user".
  [ -x "$BR_HOME/venv/bin/python" ] || "$PY" -m venv "$BR_HOME/venv"
  PY="$BR_HOME/venv/bin/python"
  "$PY" -c 'import xattr' 2>/dev/null || "$PY" -m pip install --quiet xattr
  chmod 700 "$BR_HOME" "$BR_HOME/logs"; ( umask 077; touch "$BR_HOME/logs/stdout.log" "$BR_HOME/logs/stderr.log" )
  cp "$HERE/bridge/ablagebiber_bridge.py" "$BR_HOME/ablagebiber_bridge.py"
  if ! security find-generic-password -s ablagebiber-bridge-token -w >/dev/null 2>&1; then
    security add-generic-password -s ablagebiber-bridge-token -a "$USER" \
      -w "$("$PY" -c 'import secrets; print(secrets.token_urlsafe(32))')" -U
    echo "Neues Bridge-Token im Schlüsselbund angelegt (ablagebiber-bridge-token)."
  fi
  [ -f "$BR_HOME/config.json" ] || cat > "$BR_HOME/config.json" <<CONF
{
  "host": "0.0.0.0",
  "port": 8765,
  "allowed_clients": ["127.0.0.1", "${HA_IP:-}"]
}
CONF
  [ -z "${ABLAGE:-}" ] || "$PY" "$BR_HOME/ablagebiber_bridge.py" ablage "$ABLAGE"
  sed -e "s#__PYTHON__#$PY#g" -e "s#__HOME__#$HOME#g" "$HERE/launchd/$LABEL.plist" > "$LA/$LABEL.plist"
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$LA/$LABEL.plist"
  curl -fsS --retry 20 --retry-delay 1 --retry-connrefused --max-time 5 "http://127.0.0.1:8765/v1/health" && echo && echo "Bridge läuft."
}

case "${1:-}" in
  bridge) install_bridge ;;
  copy-token)
    security find-generic-password -s ablagebiber-bridge-token -w | tr -d '\n' | pbcopy
    echo "Token liegt in der Zwischenablage (wird nicht angezeigt)." ;;
  uninstall)
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    rm -f "${LA:?}/${LABEL:?}.plist"
    echo "Dienst entfernt. Einstellungen bleiben in $BR_HOME." ;;
  *) echo "Aufruf: $0 bridge|copy-token|uninstall"; exit 1 ;;
esac
