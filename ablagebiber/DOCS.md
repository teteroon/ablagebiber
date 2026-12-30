# Ablagebiber

Sortiert Dokumente aus einem Eingangsordner in deine Ablage.

**Erste Schritte:** Ablage wählen, API-Key eintragen, Personen eintragen, im Modus `shadow` starten. Wenn die Vorschläge im Panel passen, auf `live` stellen. Ausführlich: <https://github.com/teteroon/ablagebiber/blob/main/docs/ANLEITUNG.md>

## Allgemein

| Option | Bedeutung |
|---|---|
| `mode` | `shadow`: nur Vorschläge, nichts wird verschoben oder gelöscht. `live`: einsortieren. |

## Ablage

| Option | Bedeutung |
|---|---|
| `storage` | `local`, `google_drive`, `mac_bridge` (iCloud Drive oder OneDrive über einen Mac), `windows_bridge` (OneDrive über einen Windows-PC) oder `onedrive` (direkt, mit eigener App-Registrierung) |
| `local_inbox`, `local_archive` | Nur `local`: Ordner unter `/share` oder `/media` |
| `gdrive_client_id`, `gdrive_client_secret` | Nur `google_drive`: eigener OAuth-Client. Danach im Panel unter „Werkzeuge“ verbinden. |
| `gdrive_inbox_folder`, `gdrive_archive_folder` | Ordnerpfade ab „Meine Ablage“, werden angelegt |
| `onedrive_client_id` | Nur `onedrive`: Anwendungs-ID deiner App-Registrierung. Danach im Panel unter „Werkzeuge“ verbinden. |
| `onedrive_tenant` | `consumers` für private Konten, bei Firmenkonten die Verzeichnis-ID |
| `onedrive_inbox_folder`, `onedrive_archive_folder` | Ordnerpfade ab „Meine Dateien“, werden angelegt |
| `bridge_url`, `bridge_token` | Nur `mac_bridge` und `windows_bridge`: Adresse und Token der Bridge auf dem Rechner |

## Sprachmodell

| Option | Bedeutung |
|---|---|
| `llm_provider` | `mistral`, `openai` (auch kompatible Dienste) oder `ollama` |
| `llm_api_key` | Schlüssel deines Anbieters |
| `llm_base_url` | Nur bei abweichender Adresse. Bei `openai` mit `/v1`, bei `ollama` ohne, z. B. `http://<rechner>:11434`. Ohne HTTPS gehen Schlüssel und Texte unverschlüsselt durchs Netz. |
| `llm_model` | Modellname, Standard `mistral-small-latest` |
| `llm_escalation_model` | Anderes Modell für unsichere Fälle |
| `llm_review_model` | Zweites Modell, das jedes Dokument gegenprüft |
| `llm_num_ctx` | Kontextlänge, nur Ollama |
| `llm_monthly_token_limit` | Grenze pro Monat, Standard 2.000.000, `0` = keine |
| `send_images` | `false`: es gehen nie Seitenbilder an das Modell |

## Haushalt und Regeln

| Option | Bedeutung |
|---|---|
| `family_name` | Familienname |
| `household` | Liste der Personen: `name` (Vorname), `former_names` (frühere Nachnamen, mit Komma), `role` (`erwachsen`/`kind`), `salutation` (`herr`/`frau`) |
| `extra_rules` | Eigene Regeln in normalen Sätzen, z. B. „Schreiben vom Sportverein sind Persönliches.“ |
| `tax_tag` | Steuerrelevante Dokumente mit „Steuer“ markieren |
| `folder_contracts`, `folder_statements`, `folder_payroll_tax`, `folder_invoices`, `folder_authorities`, `folder_health`, `folder_personal`, `folder_other` | Eigene Ordnernamen |

Beispiel:

```yaml
family_name: Mustermann
household:
  - name: Max
    role: erwachsen
    salutation: herr
  - name: Erika
    former_names: Beispiel
    role: erwachsen
    salutation: frau
  - name: Mia
    role: kind
```

## Verarbeitung

| Option | Bedeutung |
|---|---|
| `ocr_languages` | Standard `deu+eng` (im Image enthalten sind Deutsch und Englisch) |
| `poll_interval_s` | Abstand der Durchläufe in Sekunden |
| `confidence_threshold` | Darunter folgt ein zweiter Durchlauf mit mehr Text |
| `sonstiges_threshold`, `sonstiges_reprocess_days` | Ab wann etwas unter „Sonstiges“ landet und wann es erneut versucht wird |
| `sensors`, `notify_service`, `log_level` | Sensoren in HA, Benachrichtigungen, Protokollstufe |

## Tags

- **Prüfen:** unsichere Einordnung. Im Panel unter „Prüfen“ bestätigen oder ändern.
- **Duplikat?:** sieht einem vorhandenen Dokument sehr ähnlich. Wird nie automatisch gelöscht.
- **Steuer:** für die Steuererklärung relevant.
- **Nicht verarbeitbar:** defekt, verschlüsselt oder leer. Im Panel „Erneut versuchen“.

Bei Google Drive stehen die Tags in der Dateibeschreibung, auf dem Mac sind es Finder-Tags. Beim lokalen Ordner, bei `onedrive` und bei `windows_bridge` siehst du sie dort nicht; „Prüfen“ und Duplikate siehst du dann im Panel unter „Prüfen“.

## Gut zu wissen

- Nach fünf Fehlversuchen oder wiederholtem Abbruch steht eine Datei im Panel unter „Zurückgehalten“ und wird erst auf Knopfdruck erneut versucht.
- Aus Änderungen im Panel entstehen Regeln. Sie stehen unter „Gelernt“ und haben Vorrang vor `extra_rules`.
- Hochladen im Panel legt Dateien bis 50 MB in den Eingang, auch im Schattenmodus.
- Der Papierkorb des lokalen Ordners wird nicht automatisch geleert. Räume `Ablagebiber-Papierkorb` gelegentlich auf.
- Die App darf `/share` und `/media` lesen und schreiben und Home Assistant ansprechen (für Sensoren und Benachrichtigungen).
- Dokumente sind fremde Eingaben. Sie können das Sprachmodell zu falschen Einordnungen verleiten, aber nichts ausführen und nichts endgültig löschen.

## Sensoren und Ereignis

Mit MQTT legt die App ein Gerät „Ablagebiber“ an (Status, Dokumente heute, Warteschlange, Fehler, Index, letzte Ablage, Tokens, Verbindungen, Schalter „Pause“, Knöpfe „Jetzt prüfen“ und „Unterlagen neu einlesen“). Ohne MQTT gibt es drei Sensoren `sensor.ablagebiber_*`. Nach jedem Dokument feuert das Ereignis `ablagebiber_dokument` mit Ergebnis, Typ, Ordner, Steuer, Prüfen und Konfidenz, ohne Namen und Absender.
