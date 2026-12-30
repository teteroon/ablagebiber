# Architektur

```
Home Assistant (App Ablagebiber)
  Worker ── Pipeline ── OCR (OCRmyPDF/Tesseract)
     │          │
     │          └── Classifier ── LLM (Mistral · OpenAI-kompatibel · Ollama)
     │
     ├── Ablage ── lokaler Ordner · Google Drive · OneDrive · Bridge auf Mac (iCloud, OneDrive) oder Windows (OneDrive)
     └── Panel (Ingress) · MQTT/REST-Sensoren
```

| Modul | Aufgabe |
|---|---|
| `worker.py` | Schleife, Sperren, erneute Versuche |
| `pipeline.py` | ein Dokument von Anfang bis Ende |
| `ocr.py`, `dedup.py` | Texterkennung, Duplikate |
| `extract.py` | Datum, Personen, Schlüsselwörter ohne Sprachmodell |
| `classifier.py` | Modellaufrufe und feste Regeln |
| `taxonomy.py`, `household.py` | Typen, Ordner, Namen, Personen |
| `documents.py` | Stand je Dokument, gelernte Regeln |
| `desk.py` | Eingriffe im Panel: bestätigen, ändern, zurücknehmen, hochladen |
| `institutions.py`, `memory.py` | bekannte Absender, Lernen aus der Ablage |
| `storage/` | die Ablagen |

## Sicherheitsregeln

- Erst ablegen und Prüfsumme vergleichen, dann die Eingangsdatei entfernen.
- Entfernt wird nur in einen Papierkorb und nur mit nachgewiesener Kopie derselben Datei.
- Nichts wird überschrieben.
- Ein Absturz mitten in der Ablage wird beim Start über ein Protokoll sauber abgeschlossen.
- Das gilt auch für Änderungen im Panel. Im Schattenmodus bleiben abgelegte Dateien unberührt.
- Das Panel ist nur über Home Assistant (Ingress) erreichbar.

## Verhalten bei Ausfall

| Störung | Verhalten |
|---|---|
| Ablage nicht erreichbar | Durchlauf wird übersprungen, nach 15 Minuten Meldung |
| Modell nicht erreichbar oder Token-Grenze | Dokumente bleiben im Eingang |
| Eine Datei macht Fehler | die übrigen werden weiter verarbeitet, die Datei mit wachsendem Abstand erneut |
| Datei noch nicht geladen (iCloud, OneDrive über Bridge) | nächster Durchlauf, nach einer Stunde Meldung |
