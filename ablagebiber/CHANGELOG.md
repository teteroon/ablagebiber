# Changelog

## 1.2.1
- Windows-Bridge: Sie startet auch in Netzen sofort, in denen die Namensauflösung hängt. Bisher meldete der Installer dort „Die Bridge antwortet nicht“. Er wartet jetzt außerdem bis zu einer Minute auf den Start.
- Zum Aktualisieren das neue Windows-Paket entpacken und **Installieren.cmd** noch einmal starten. Token und Ordner bleiben. An der App in Home Assistant und an der Mac-Bridge ändert sich nichts.

## 1.2.0
- Neue Ablage: OneDrive. Mit einem Mac oder Windows-PC, der immer an ist, reicht dein normales Microsoft-Konto. Die Schritte stehen in der Anleitung „Ablage einrichten“.
- Neu: Windows-Bridge (`storage: windows_bridge`) für den OneDrive-Ordner auf einem Windows-PC, mit Installationspaket. Office-Dateien wandelt sie nicht um.
- Mac-Bridge: Bei der Installation wählst du iCloud Drive oder OneDrive.
- Direkte Verbindung ohne Computer (`storage: onedrive`): Anmeldung per Code im Panel. Dafür brauchst du eine eigene App-Registrierung bei Microsoft.
- Mac-Bridge: Dateien, deren Inhalt nur in der Cloud liegt, lädt sie im Eingang erst nach. In der Ablage lädt sie sie nicht mehr nur für die Prüfsumme herunter.
- Noch nicht erprobt: keiner dieser Wege lief bisher mit einem echten OneDrive. Die Windows-Bridge ist auf einem Windows-Testrechner ohne OneDrive geprüft.

## 1.1.1
- „Sonstiges“: Eine Bestätigung geht nicht mehr verloren, wenn gleichzeitig ein neuer Versuch läuft. Wer das Tag „Prüfen“ von Hand entfernt, bestätigt damit auch hier.
- Zusammengeführte oder umbenannte Absender kommen beim nächsten Ändern eines Dokuments nicht mehr zurück.
- Ausfälle des Sprachmodells zählen nicht mehr als Fehlversuch eines Dokuments.
- Dateien mit einem Datum in der Zukunft (falsche Uhr im Scanner) bleiben nicht mehr liegen.
- „Erneut versuchen“ wirkt auch im Schattenmodus.
- „Heute“ und die Monatsstatistik rechnen in Ortszeit.
- Lange Dateinamen behalten ihr Datum. Geburtsdaten in der Schreibweise JJJJ-MM-TT gelten nicht mehr als Dokumentdatum.
- Die Fehlermeldung zur Ablage verschwindet, sobald sie wieder erreichbar ist. Absender ohne Namen werden abgelehnt.
- Lokaler Ordner: Eine gerade verschwundene Datei oder ein nicht löschbarer Ordner stoppt den Durchlauf nicht mehr.
- Google Drive: Eine Office-Umwandlung scheitert nicht mehr, wenn sich nur die Hilfskopie nicht löschen lässt.
- Mac-Bridge: startet auch dann sofort, wenn die Namensauflösung im Netz hängt.

## 1.1.0
- Vorschläge und abgelegte Dokumente im Panel ändern: Typ, Absender, Personen, Datum, Zeitraum, Bezeichnung und Steuer. Abgelegte Dateien ziehen um.
- Liste „Prüfen“ mit Vorschau und dem Knopf „Stimmt“.
- Aus Korrekturen lernen: Regeln je Absender und Typ, sichtbar und löschbar unter „Gelernt“.
- Abgelegte Dokumente zurück in den Eingang holen.
- Dateien und Fotos im Panel hochladen (bis 50 MB).
- Erste Schritte und Verbindungstest im Panel.
- Im Schattenmodus bestätigte oder geänderte Werte gelten auch nach dem Umschalten auf `live`.

## 1.0.0
- Erste öffentliche Version.
- Ablage: Google Drive, iCloud Drive über die Mac-Bridge oder lokaler Ordner.
- Sprachmodell: Mistral, OpenAI-kompatible Dienste oder Ollama, mit monatlicher Token-Grenze.
- Personen, Ordnernamen und eigene Regeln in der App-Konfiguration.
