# Entwicklung

```bash
pip install -r ablagebiber/requirements.txt pytest xattr
# für die OCR-Tests: tesseract (deu, eng) und ghostscript
python -m pytest -q tests
python tools/panel_preview.py   # Panel mit Demodaten ohne Home Assistant
```

Branches: je Thema einer, von `main` abgezweigt und danach benannt, etwa `feature/onedrive`, `fix/mac-bridge-start` oder `docs/anleitung`. Nach `main` geht es nur per Pull Request mit grünen Tests, danach wird der Branch gelöscht. `release/<Version>` gibt es nur, wenn eine ältere Version noch eine Korrektur braucht.

Veröffentlicht wird nur von dort und nur, wenn die Tests grün sind. Eine veröffentlichte Version wird nicht überschrieben: Wer App oder Bridge ändert, erhöht die Version und ergänzt das Changelog.

Bitte in Issues, Tests und Pull Requests nur **erfundene** Dokumente, Namen und Adressen verwenden. Nie echte Unterlagen oder Zugangsdaten hochladen.

Beiträge stehen unter der AGPL-3.0.
