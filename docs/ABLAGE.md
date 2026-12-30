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

## OneDrive (`storage: onedrive`)

Du legst eine eigene App-Registrierung bei Microsoft an, damit kein Dritter Zugriff auf deine Daten bekommt. Diese Variante ist bisher nur gegen einen nachgebauten Dienst getestet, noch nicht mit einem echten Konto.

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

Die Ordner stehen in `~/.ablagebiber-bridge/config.json` unter `roots` (Standard: `Ablagebiber/Eingang` und `Ablagebiber/Unterlagen` in iCloud Drive). Für Office- und iWork-Dateien braucht der Mac Pages, Numbers und Keynote und muss die Steuerung dieser Programme erlauben.

Die Installation legt eine eigene Python-Umgebung in `~/.ablagebiber-bridge/venv` an. Zeigt macOS eine Nachfrage zum Zugriff auf iCloud Drive, erlaube sie; sonst braucht Python unter *Systemeinstellungen → Datenschutz & Sicherheit* den Festplattenvollzugriff. Ändert sich die Adresse von Home Assistant, trage sie in `config.json` unter `allowed_clients` ein.

**Achtung:** Die Bridge spricht unverschlüsseltes HTTP. Wer im selben Netz mitliest, kann Token und Dokumente sehen. Nutze sie nur in einem Netz, dem du vertraust (kein Gast-WLAN), oder über ein VPN, und gib sie nie ins Internet frei.
