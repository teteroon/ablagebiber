# Changelog

## 1.2.0
- Neue Ablage: OneDrive (`storage: onedrive`), für private Konten und für Firmenkonten. Noch nicht mit einem echten Konto erprobt.
- Anmeldung im Panel unter „Werkzeuge“: Seite von Microsoft öffnen, Code eingeben, fertig. Du brauchst dafür eine eigene, kostenlose App-Registrierung bei Microsoft, die Schritte stehen in der Anleitung „Ablage einrichten“.
- Word-, Excel- und PowerPoint-Dateien wandelt OneDrive in PDF um. Gelöschtes landet im Papierkorb von OneDrive.
- Tags speichert die App bei OneDrive intern, in OneDrive selbst siehst du sie nicht.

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
