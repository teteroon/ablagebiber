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

Die Ordner stehen in `~/.ablagebiber-bridge/config.json` unter `roots` (Standard: `Ablagebiber/Eingang` und `Ablagebiber/Unterlagen` in iCloud Drive). Für Office- und iWork-Dateien braucht der Mac Pages, Numbers und Keynote und muss die Steuerung dieser Programme erlauben.

Die Installation legt eine eigene Python-Umgebung in `~/.ablagebiber-bridge/venv` an. Zeigt macOS eine Nachfrage zum Zugriff auf iCloud Drive, erlaube sie; sonst braucht Python unter *Systemeinstellungen → Datenschutz & Sicherheit* den Festplattenvollzugriff. Ändert sich die Adresse von Home Assistant, trage sie in `config.json` unter `allowed_clients` ein.

**Achtung:** Die Bridge spricht unverschlüsseltes HTTP. Wer im selben Netz mitliest, kann Token und Dokumente sehen. Nutze sie nur in einem Netz, dem du vertraust (kein Gast-WLAN), oder über ein VPN, und gib sie nie ins Internet frei.
