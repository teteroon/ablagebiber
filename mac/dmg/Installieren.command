#!/bin/bash
# Doppelklick: richtet die Ablagebiber-Bridge auf diesem Mac ein.
cd "$(dirname "$0")" || exit 1
if ! xcode-select -p >/dev/null 2>&1 && ! command -v /opt/homebrew/bin/python3 >/dev/null 2>&1; then
  echo "Es fehlt Python 3. macOS bietet jetzt die Installation der Entwicklerwerkzeuge an."
  echo "Danach diese Datei noch einmal öffnen."
  xcode-select --install
  exit 1
fi
if [ ! -f "$HOME/.ablagebiber-bridge/config.json" ]; then
  read -r -p "IP-Adresse von Home Assistant: " HA_IP
  if ! [[ "$HA_IP" =~ ^[0-9a-fA-F.:]+$ ]]; then echo "Das ist keine IP-Adresse."; exit 1; fi
  export HA_IP
  read -r -p "Wo sollen die Dokumente liegen? 1 = iCloud Drive, 2 = OneDrive [1]: " WO
  if [ "$WO" = "2" ]; then export ABLAGE=onedrive; fi
fi
./install.sh bridge && ./install.sh copy-token && \
  echo "Fertig. Das Token in der App unter bridge_token einfügen."
