<p align="center"><img src="ablagebiber/logo.png" alt="Ablagebiber" width="250"></p>

# Ablagebiber

Ablagebiber sortiert deine Unterlagen. Du legst Scans, PDFs oder Handyfotos in einen Eingangsordner, Ablagebiber liest sie per Texterkennung, ordnet sie ein, gibt ihnen einen sprechenden Namen und legt sie in Ordnern ab. Es läuft als App in Home Assistant.

*Ablagebiber is a Home Assistant app that OCRs, classifies and files household documents (German documents, German UI). Bring your own LLM API key or use a local Ollama model.*

![Übersicht im Panel](docs/bilder/uebersicht.png)

## Was es kann

- **Texterkennung lokal** (Tesseract/OCRmyPDF). Aus Fotos werden durchsuchbare PDFs, das Original bleibt daneben liegen.
- **Einordnung** in über 30 Dokumenttypen mit Absender, Datum, Personen und Steuer-Tag. Feste Regeln prüfen die Antwort des Sprachmodells.
- **Ablage wahlweise** in Google Drive, in iCloud Drive (über einen Mac), in OneDrive (über Mac, PC oder direkt) oder in einem Ordner von Home Assistant.
- **Eigenes Sprachmodell:** Mistral, OpenAI oder kompatible Dienste, oder lokal mit Ollama.
- **Alles in der Konfiguration:** Personen, Ordnernamen, eigene Regeln, Modelle, Token-Grenze.
- **Vorsichtig:** Zuerst ein Schattenmodus ohne Änderungen. Gelöscht wird nie endgültig und nur mit nachgewiesener Kopie.
- **Lernt aus Korrekturen:** Fehler im Panel ändern, der Ablagebiber merkt sich die Regel. Jede Regel ist sichtbar und löschbar.
- Panel mit Hochladen, Prüfliste, Verlauf und Statistik, Sensoren für Home Assistant.

## Installation

[![Repository in Home Assistant hinzufügen](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fteteroon%2Fablagebiber)

1. *Einstellungen → Apps → App installieren → ⋮ → Repositories* (ältere Versionen: *Add-ons → Add-on-Store*): `https://github.com/teteroon/ablagebiber` hinzufügen.
2. **Ablagebiber** installieren, Konfiguration ausfüllen, starten.
3. Der [Anleitung](docs/ANLEITUNG.md) folgen.

Voraussetzung ist Home Assistant OS oder Supervised auf `amd64` oder `aarch64`.

## Datenschutz

Die Texterkennung läuft auf deinem Gerät. Zur Einordnung gehen **Textauszüge und bei Bedarf Bilder der ersten Seite an den Anbieter, den du einstellst**, auch bei Gesundheits- und Finanzunterlagen und schon im Schattenmodus. Mit Ollama bleibt alles im Haus, mit `send_images: false` geht nur Text raus. Details: [docs/DATENSCHUTZ.md](docs/DATENSCHUTZ.md).

## Doku

| | |
|---|---|
| [Anleitung](docs/ANLEITUNG.md) | Einrichten und benutzen |
| [Ablage einrichten](docs/ABLAGE.md) | Google Drive, OneDrive, Mac/iCloud, lokaler Ordner |
| [Konfiguration](ablagebiber/DOCS.md) | alle Optionen |
| [Architektur](docs/ARCHITEKTUR.md) | Aufbau und Verhalten bei Ausfall |
| [Entwicklung](CONTRIBUTING.md) | Tests und Mitmachen |

## Lizenz

[AGPL-3.0](LICENSE). Ohne Gewähr: Prüfe im Schattenmodus, ob die Einordnung für deine Unterlagen passt, und halte eine Sicherung deiner Dokumente.
