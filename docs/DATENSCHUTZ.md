# Datenschutz

Ablagebiber hat keinen eigenen Server, keine Telemetrie und kein Konto. Daten verlassen dein Netz nur an die Dienste, die du selbst einstellst.

| Was | Wohin |
|---|---|
| Texterkennung | bleibt in Home Assistant |
| Textauszüge (bis 10.000 Zeichen je Aufruf), Personenliste, eigene Regeln, bei Bedarf Bild der ersten Seite | Anbieter unter `llm_provider` |
| Dokumente und Ordner | deine Ablage (lokal, Google Drive, OneDrive oder iCloud) |
| Sensoren und Ereignisse ohne Dateinamen | Home Assistant |

- Das gilt auch im Schattenmodus und für Gesundheits- und Finanzunterlagen.
- Korrekturen und gelernte Regeln bleiben auf dem Gerät. Die Namen bekannter Absender, die in einem Dokument vorkommen, stehen wie bisher in der Anfrage an den Anbieter.
- Der Verbindungstest sendet eine kurze Probefrage ohne Dokument.
- Prüfe die Bedingungen deines Anbieters (Speicherdauer, Training, Auftragsverarbeitung).
- `send_images: false` sendet nie Bilder. `ollama` hält alles im Haus.
- In den App-Daten liegen die Datenbank (Absender, Verlauf mit Dateinamen, eingeordnete Werte wie Typ, Personen und Datum, gelernte Regeln) und gegebenenfalls das Anmelde-Token für Google Drive oder OneDrive. Beides ist in Sicherungen enthalten.
- Dateinamen und Modellantworten stehen nur bei `log_level: DEBUG` im Protokoll.
