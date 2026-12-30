# Ablage einrichten

Ablagebiber braucht zwei Ordner: den **Eingang** und die **Ablage**. Der Eingang darf in der Ablage liegen, aber nicht umgekehrt. Beim lokalen Ordner müssen beide Unterordner von `/share` oder `/media` sein.

## Lokaler Ordner (`storage: local`)

Standard: `/share/ablagebiber/Eingang` und `/share/ablagebiber/Unterlagen`. Erreichbar zum Beispiel über die Samba-App oder ein in Home Assistant eingebundenes Netzlaufwerk unter `/share` oder `/media`. Gelöschtes landet in `Ablagebiber-Papierkorb` neben der Ablage. Office-Dateien kann diese Variante nicht verarbeiten.

## Google Drive (`storage: google_drive`)

Du legst einen eigenen OAuth-Client an, damit kein Dritter Zugriff auf deine Daten bekommt.

1. In der [Google Cloud Console](https://console.cloud.google.com/) ein Projekt anlegen.
2. Die **Google Drive API** aktivieren.
3. Unter *Google Auth Platform* die App einrichten (Zielgruppe: extern) und den Veröffentlichungsstatus auf **In Produktion** stellen. Im Status „Test“ läuft die Anmeldung nach sieben Tagen ab. Eine Verifizierung ist für die eigene Nutzung nicht nötig, Google zeigt beim Anmelden einen Warnhinweis.
4. Unter *Clients* einen OAuth-Client vom Typ **Desktop-App** anlegen. Client-ID und Client-Secret in die App-Konfiguration eintragen und die App neu starten.
5. Im Panel unter **Werkzeuge → Google Drive** auf „Anmeldung starten“, die Anmeldeseite öffnen und bestätigen.
6. Der Browser springt auf eine Adresse, die mit `http://127.0.0.1:8766/` beginnt und **nicht lädt**. Das ist richtig so. Die komplette Adresse aus der Adresszeile kopieren, im Panel einfügen, „Verbinden“.

Die App bittet um den Zugriff `drive` (alle Dateien), weil sie auch Dateien sehen muss, die du selbst hochlädst. Sie arbeitet nur in den beiden eingestellten Ordnern. Das Anmelde-Token liegt in den App-Daten und ist damit auch in deinen Home-Assistant-Sicherungen enthalten.

Gut zu wissen: Office-Dateien und Google-Dokumente wandelt Google Drive selbst in PDF um. Tags stehen in der Dateibeschreibung. Gelöschtes liegt im Drive-Papierkorb.

## OneDrive

| Weg | Was du brauchst |
|---|---|
| [Über einen Mac](#onedrive-über-einen-mac-storage-mac_bridge) | einen Mac, der immer an ist, mit angemeldeter OneDrive-App |
| [Über einen Windows-PC](#onedrive-über-einen-windows-pc-storage-windows_bridge) | einen PC, der immer an ist, mit angemeldeter OneDrive-App |
| [Direkt](#onedrive-direkt-storage-onedrive) | keinen Computer, aber eine eigene App-Registrierung bei Microsoft (Azure) |

Für die ersten beiden Wege reicht dein normales Microsoft-Konto. Keiner der drei Wege ist bisher mit einem echten OneDrive erprobt. Die OneDrive-Integration von Home Assistant hilft hier nicht, sie sieht nur ihren eigenen Ordner für Sicherungen.

### OneDrive über einen Mac (`storage: mac_bridge`)

1. Die OneDrive-App auf dem Mac einrichten und anmelden.
2. Die Mac-Bridge installieren wie unter [iCloud Drive über einen Mac](#icloud-drive-über-einen-mac-storage-mac_bridge) und bei der Frage nach dem Ort **OneDrive** wählen. Aus dem Quellcode: `ABLAGE=onedrive HA_IP=<Adresse von Home Assistant> ./install.sh bridge`. Mit `ABLAGE=onedrive ./install.sh bridge` stellst du eine vorhandene Installation um, Dokumente ziehen dabei nicht mit um.
3. In OneDrive liegt danach der Ordner `Ablagebiber`. Im Finder mit der rechten Maustaste darauf klicken und **Immer auf diesem Gerät behalten** wählen. Sonst kann OneDrive Dateien wieder auslagern, und Tags und Prüfsummen gehen verloren.
4. In der App `storage` auf `mac_bridge` stellen, dazu `bridge_url` und `bridge_token` wie bei iCloud.

Gelöschtes liegt im Papierkorb der Bridge auf dem Mac (`~/.ablagebiber-bridge/papierkorb`).

### OneDrive über einen Windows-PC (`storage: windows_bridge`)

1. Die OneDrive-App auf dem PC anmelden. Windows 10 und 11 bringen sie mit.
2. Unter [Releases](https://github.com/teteroon/ablagebiber/releases) die Datei `Ablagebiber-Bridge-Windows-….zip` laden, **vollständig entpacken** und **Installieren.cmd** doppelklicken. Das Paket ist nicht signiert. Warnt Windows, auf *Weitere Informationen → Trotzdem ausführen* klicken.
3. Die IP-Adresse von Home Assistant eingeben. Für die Firewall-Regel fragt Windows nach Administratorrechten. Sie lässt nur Home Assistant zu. Am Ende liegt das Token in der Zwischenablage.
4. In OneDrive liegt danach der Ordner `Ablagebiber`. Mit der rechten Maustaste darauf klicken und **Immer auf diesem Gerät behalten** wählen. Sonst kann OneDrive Dateien wieder auslagern, und Tags und Prüfsummen gehen womöglich verloren.
5. In der App `storage` auf `windows_bridge` stellen, `bridge_url` auf `http://<Adresse des PC>:8765` setzen und das Token als `bridge_token` einfügen.

Gut zu wissen:

- Die Bridge startet mit deiner Anmeldung und läuft, solange du angemeldet bist. Ein gesperrter Bildschirm stört nicht, der Ruhezustand schon.
- Office-Dateien wandelt sie nicht um. Sie bleiben mit dem Tag „Nicht verarbeitbar“ im Eingang.
- Tags siehst du im Explorer nicht. Sie hängen unsichtbar an der Datei und gelten nur auf diesem PC.
- Gelöschtes liegt in `.ablagebiber-bridge\papierkorb` in deinem Benutzerordner. Dort liegt auch das Protokoll (`logs`).
- Sehr lange Dateinamen kürzt die Bridge, damit Windows sie noch öffnen kann.
- Hat sich die Adresse von Home Assistant geändert oder gibt es eine neue Version, starte **Installieren.cmd** noch einmal. Token und Ordner bleiben. **Entfernen.cmd** entfernt den Dienst.
- Wie beim Mac gilt: Die Verbindung ist unverschlüsselt. Nutze sie nur in einem Netz, dem du vertraust.

### OneDrive direkt (`storage: onedrive`)

Du legst eine eigene App-Registrierung bei Microsoft an, damit kein Dritter Zugriff auf deine Daten bekommt.

1. Im [Microsoft Entra Admin Center](https://entra.microsoft.com/) anmelden. Microsoft verlangt dafür ein eigenes Verzeichnis. Hast du noch keines, entsteht es mit einem [Azure-Konto](https://azure.microsoft.com/free/). Dabei fragt Microsoft in der Regel nach einer Zahlungskarte. Die App-Registrierung selbst braucht keinen bezahlten Dienst.
2. Unter *App-Registrierungen → Neue Registrierung* einen Namen eintragen und bei den Kontotypen **Nur persönliche Konten** wählen. Eine Umleitungs-URI brauchst du nicht.
3. In der neuen Registrierung unter *Authentifizierung* die Einstellung **Öffentliche Clientflows zulassen** einschalten und speichern.
4. Die **Anwendungs-ID (Client)** von der Übersichtsseite als `onedrive_client_id` in die App-Konfiguration eintragen, `storage` auf `onedrive` stellen und die App neu starten. Ein Secret gibt es nicht.
5. Im Panel unter **Werkzeuge → OneDrive** auf „Anmeldung starten“, die Seite von Microsoft öffnen, den angezeigten Code eingeben und bestätigen. Das Panel so lange offen lassen.

Gib den Code nur ein, wenn du die Anmeldung gerade selbst im Panel gestartet hast.

**Firmen- oder Schulkonto:** Bei den Kontotypen das eigene Verzeichnis wählen und dessen Verzeichnis-ID (Mandant) als `onedrive_tenant` eintragen. Viele Firmen sperren die Anmeldung per Code oder verlangen eine Freigabe durch die IT.

Die App bittet um den Zugriff `Files.ReadWrite` (alle eigenen Dateien), weil sie auch Dateien sehen muss, die du selbst hochlädst. Sie arbeitet nur in den beiden eingestellten Ordnern. Das Anmelde-Token liegt in den App-Daten und ist damit auch in deinen Home-Assistant-Sicherungen enthalten. Läuft die App 90 Tage lang nicht, musst du dich neu anmelden.

Gut zu wissen:

- Word-, Excel- und PowerPoint-Dateien wandelt OneDrive selbst in PDF um. Pages, Numbers und Keynote gehen nicht.
- Tags speichert die App intern, in OneDrive siehst du sie nicht.
- Gelöschtes liegt im Papierkorb von OneDrive. Er leert sich nach einiger Zeit selbst.
- Freigegebene Ordner anderer Personen und OneNote-Notizbücher lässt die App aus.
- Firmenkonten verändern manche Office-Dateien beim Hochladen. Dann stimmt die Prüfsumme nicht, und das Original bleibt zur Sicherheit im Eingang.
- Liegen schon viele Dateien in der Ablage, trägt die App deren Prüfsummen nach und nach ein. Bis dahin erkennt sie Duplikate davon nicht immer sicher.

## iCloud Drive über einen Mac (`storage: mac_bridge`)

iCloud Drive hat keine Schnittstelle für Home Assistant. Deshalb läuft auf einem Mac, der immer an ist, ein kleiner Dienst.

1. Unter [Releases](https://github.com/teteroon/ablagebiber/releases) die Datei `Ablagebiber-Bridge-….dmg` laden, öffnen und **Installieren.command** doppelklicken. Das Paket ist nicht von Apple signiert, deshalb blockiert macOS den ersten Start: *Systemeinstellungen → Datenschutz & Sicherheit → Dennoch öffnen*. Am Ende liegt das Token in der Zwischenablage.

   Alternativ aus dem Quellcode:

   ```bash
   cd ablagebiber/mac
   HA_IP=<Adresse von Home Assistant> ./install.sh bridge
   ./install.sh copy-token
   ```

2. In der App `bridge_url` auf `http://<Adresse des Mac>:8765` setzen und das Token als `bridge_token` einfügen.

Die Ordner stehen in `~/.ablagebiber-bridge/config.json` unter `roots` (Standard: `Ablagebiber/Eingang` und `Ablagebiber/Unterlagen` in iCloud Drive). Mit `ABLAGE=onedrive` liegen sie im Ordner der OneDrive-App. Für Office- und iWork-Dateien braucht der Mac Pages, Numbers und Keynote und muss die Steuerung dieser Programme erlauben.

Die Installation legt eine eigene Python-Umgebung in `~/.ablagebiber-bridge/venv` an. Zeigt macOS eine Nachfrage zum Zugriff auf iCloud Drive, erlaube sie; sonst braucht Python unter *Systemeinstellungen → Datenschutz & Sicherheit* den Festplattenvollzugriff. Ändert sich die Adresse von Home Assistant, trage sie in `config.json` unter `allowed_clients` ein.

**Achtung:** Die Bridge spricht unverschlüsseltes HTTP. Wer im selben Netz mitliest, kann Token und Dokumente sehen. Nutze sie nur in einem Netz, dem du vertraust (kein Gast-WLAN), oder über ein VPN, und gib sie nie ins Internet frei.
