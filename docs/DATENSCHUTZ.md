# Datenschutz

Ablagebiber hat keinen eigenen Server, keine Telemetrie und kein Konto. Daten verlassen dein Netz nur an die Dienste, die du selbst einstellst.

| Was | Wohin |
|---|---|
| Texterkennung | bleibt in Home Assistant |
| Textauszüge (bis 10.000 Zeichen je Aufruf), Personenliste, eigene Regeln, bei Bedarf Bild der ersten Seite | Anbieter unter `llm_provider` |
| Dokumente und Ordner | deine Ablage (lokal, Google Drive oder iCloud) |
| Sensoren und Ereignisse ohne Dateinamen | Home Assistant |

- Das gilt auch im Schattenmodus und für Gesundheits- und Finanzunterlagen.
- Prüfe die Bedingungen deines Anbieters (Speicherdauer, Training, Auftragsverarbeitung).
- `send_images: false` sendet nie Bilder. `ollama` hält alles im Haus.
- In den App-Daten liegen die Datenbank (Absender, Verlauf mit Dateinamen) und gegebenenfalls das Google-Token. Beides ist in Sicherungen enthalten.
- Dateinamen und Modellantworten stehen nur bei `log_level: DEBUG` im Protokoll.
