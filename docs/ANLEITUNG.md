# Anleitung

## 1. Installieren

*Einstellungen → Apps → App installieren → ⋮ → Repositories* (ältere Versionen: *Add-ons → Add-on-Store*), `https://github.com/teteroon/ablagebiber` hinzufügen, **Ablagebiber** installieren. Home Assistant lädt dabei ein fertiges Image. Noch nicht starten.

## 2. Ablage wählen

Unter *Konfiguration* die Option `storage` setzen und [die passende Anleitung](ABLAGE.md) befolgen.

## 3. Sprachmodell eintragen

| Anbieter | `llm_provider` | Was du brauchst |
|---|---|---|
| Mistral | `mistral` | API-Key aus der Mistral-Konsole, Modell z. B. `mistral-small-latest` |
| OpenAI oder kompatibel | `openai` | API-Key, Modellname, bei anderen Diensten `llm_base_url` |
| Ollama (lokal) | `ollama` | `llm_base_url` und ein geladenes Modell mit genug Kontext |

Lege beim Anbieter zusätzlich ein Ausgabenlimit fest. `llm_monthly_token_limit` ist eine zweite Grenze in der App, sie zählt Tokens, nicht Euro. Ob Seitenbilder verstanden werden, hängt vom Modell ab. Kann deines das nicht, stelle `send_images: false`.

## 4. Haushalt eintragen

`family_name` und `household` ausfüllen (Beispiel in der [Konfiguration](../ablagebiber/DOCS.md)). Ohne Personen vergibt Ablagebiber keine Personen-Tags.

## 5. Im Schattenmodus testen

`mode: shadow` lassen, App starten, **Ablagebiber** in der Seitenleiste öffnen und ein paar Dokumente in den Eingang legen. Im Schattenmodus wird nichts verschoben oder gelöscht. Unter „Zuletzt verarbeitet“ siehst du, wohin Ablagebiber jedes Dokument legen würde. Die Texte gehen dabei bereits an den Anbieter.

![Verlauf](bilder/verlauf.png)

Dokumente kannst du auch im Panel über **Hochladen** in den Eingang legen. Unter **Werkzeuge → Verbindung testen** siehst du, ob Ablage und Sprachmodell antworten.

Passt ein Vorschlag nicht, ändere ihn mit **Ändern**. Das gilt später auch im Live-Modus. Für allgemeine Vorgaben gibt es `extra_rules`.

## 6. Live schalten

Sichere deine Dokumente einmal und stelle dann `mode: live`. Jetzt legt Ablagebiber ab:

- `Verträge/<Absender>/…`
- `Persönliches/<Person>/…`
- sonst `<Ordner>/<Jahr>/…`

Der Dateiname besteht aus Kurzname oder Typ, Personen, Absender, Zeitraum und Datum, zum Beispiel
`Kontoauszug März 2026 Max Sparkasse Musterstadt - 14.03.2026.pdf`.

Die Reihenfolge ist immer: erst ablegen, Prüfsumme vergleichen, dann die Eingangsdatei in den Papierkorb.

## Im Alltag

- Unter **Prüfen** stehen alle unsicheren Dokumente mit Vorschau. „Stimmt“ bestätigt, „Ändern“ öffnet das Formular. Entfernst du das Tag „Prüfen“ selbst in Google Drive oder im Finder, zählt das auch.
- Falsch abgelegt? **Ändern** gibt es auch in der Übersicht und im Verlauf. Die Datei zieht dabei um. Mit **Zurücknehmen** liegt sie wieder im Eingang und wartet dort unter „Zurückgehalten“.
- Umbenennen und Verschieben von Hand geht weiterhin, daraus entsteht aber keine Regel. Bei Kontoauszügen sowie Lohn und Steuer merkt sich der Ablagebiber daraus, welche Absender dort vorkommen.
- Unter **Absender** kannst du Schreibweisen zusammenführen.

### Was er sich merkt

![Vorschlag ändern](bilder/aendern.png)

Eine Regel gilt für einen Absender mit einem bestimmten erkannten Typ, zum Beispiel: „Musterfunk Kundenservice“ mit Typ „Rechnung“ erkannt, dann Typ „Vertrag“, Absender „Musterfunk“. Das Formular zeigt sie vor dem Speichern, und du kannst das Merken abwählen.

- Unter **Gelernt** stehen alle Regeln. Dort kannst du sie löschen.
- Datum, Zeitraum und Bezeichnung gelten nur für das eine Dokument.
- Personen merkt er sich nur, wenn keine erkannt wurde. Sonst landete Post für andere bei der falschen Person.
- War kein Absender erkannt, entsteht keine Regel. Der eingetragene Absender ist danach aber bekannt.
- Ändert ein Absender sein Schreiben so, dass die Regel nicht mehr passt, korrigiere erneut. Stimmt das Erkannte doch, verschwindet die Regel.

### Grenzen beim Zurücknehmen

Fotos und Office-Dateien kommen als Original zurück. Bei PDFs ist es die abgelegte, durchsuchbare Fassung, das ursprüngliche PDF liegt weiter im Papierkorb. Pages-, Numbers- und Keynote-Pakete und Google-Dokumente lassen sich nur von Hand zurücklegen, beim Ändern bleibt ihr Original am alten Platz.

![Statistik](bilder/statistik.png)

## Wenn etwas klemmt

| Anzeige | Bedeutung |
|---|---|
| Ablage nicht erreichbar | Ordner, Google-Verbindung oder Mac-Bridge prüfen |
| LLM nicht bereit | API-Key, Modellname oder Adresse prüfen |
| Token-Grenze erreicht | `llm_monthly_token_limit` erhöhen oder auf den nächsten Monat warten |

Details stehen im Panel unter „Fehler“ und im Protokoll der App.
