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

Passt etwas nicht, hilft meist eine Regel in `extra_rules`.

## 6. Live schalten

Sichere deine Dokumente einmal und stelle dann `mode: live`. Jetzt legt Ablagebiber ab:

- `Verträge/<Absender>/…`
- `Persönliches/<Person>/…`
- sonst `<Ordner>/<Jahr>/…`

Der Dateiname besteht aus Kurzname oder Typ, Personen, Absender, Zeitraum und Datum, zum Beispiel
`Kontoauszug März 2026 Max Sparkasse Musterstadt - 14.03.2026.pdf`.

Die Reihenfolge ist immer: erst ablegen, Prüfsumme vergleichen, dann die Eingangsdatei in den Papierkorb.

## Im Alltag

- Dokumente mit dem Tag **Prüfen** kurz ansehen.
- Falsch abgelegt? Einfach umbenennen oder verschieben. Ablagebiber lernt beim nächsten Einlesen, welche Absender in welchen Ordner gehören.
- Unter **Absender** kannst du Schreibweisen zusammenführen.

![Statistik](bilder/statistik.png)

## Wenn etwas klemmt

| Anzeige | Bedeutung |
|---|---|
| Ablage nicht erreichbar | Ordner, Google-Verbindung oder Mac-Bridge prüfen |
| LLM nicht bereit | API-Key, Modellname oder Adresse prüfen |
| Token-Grenze erreicht | `llm_monthly_token_limit` erhöhen oder auf den nächsten Monat warten |

Details stehen im Panel unter „Fehler“ und im Protokoll der App.
