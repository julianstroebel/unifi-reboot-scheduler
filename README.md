# UniFi Reboot Scheduler

Kleiner Docker-Container mit Webinterface, um UniFi-Geräte (Gateways, Switches, Access Points, …) **zeitgesteuert neu zu starten** und **ausstehende Firmware-Updates nach Zeitplan einzuspielen** – auch als **Ketten mit fester Reihenfolge** über eine oder mehrere UniFi-Konsolen hinweg.

![Übersicht](docs/screenshots/dashboard.png)

- Beliebig viele **UniFi-Konsolen per API-Key** (UDM / UDM Pro / UDM SE, UCG, UX, Cloud Key Gen2+, selbst gehostete UniFi Network Application)
- **Neustart-Ketten**: Schritt 1 → Schritt 2 → …; Geräte innerhalb eines Schritts starten gleichzeitig neu
- **Update-Ketten**: ausstehende Firmware-Updates nach Zeitplan installieren, ebenfalls Schritt für Schritt; Geräte ohne Update werden übersprungen
- Pro Schritt: *warten bis wieder online* bzw. *bis das Update abgeschlossen ist* (mit Timeout), *Pause danach*, *bei Fehler abbrechen oder fortfahren*
- Zeitpläne: täglich, wöchentlich (Wochentage), monatlich, einmalig, Cron-Ausdruck oder nur manuell
- Geräteübersicht mit Live-Status, Firmware-Stand, verfügbaren Updates sowie Einzel-Neustart und Einzel-Update per Klick
- Verlauf mit vollständigem Protokoll jedes Laufs, laufende Ketten abbrechbar
- Optionale Webhook-Benachrichtigung (Discord, Slack, Mattermost, Home Assistant, n8n, …)
- API-Keys werden verschlüsselt gespeichert, Login mit Brute-Force-Schutz, Container läuft ohne Root-Rechte

Zugangsdaten und Port stehen in der `docker-compose.yml`, alles andere wird im Webinterface eingestellt.

## Screenshots

**Neustart-Kette bearbeiten** – Schritte nacheinander, Geräte eines Schritts gleichzeitig; pro Schritt Timeout, Pause und Fehlerverhalten:

![Zeitplan-Editor mit Neustart-Kette](docs/screenshots/editor.png)

**Zeitpläne** – Neustart- und Update-Ketten, nächster und letzter Lauf, aktivieren/deaktivieren, sofort ausführen:

![Zeitpläne](docs/screenshots/jobs.png)

**Geräte** – alle Geräte aller Konsolen mit Live-Status, verfügbaren Firmware-Updates, Einzel-Neustart und -Update:

![Geräteübersicht](docs/screenshots/devices.png)

**Protokoll eines Laufs** – jeder Schritt mit Zeitstempel, live während die Kette läuft:

![Lauf-Protokoll](docs/screenshots/run-log.png)

<sub>Screenshots mit Demo-Daten.</sub>

## Schnellstart

Es reicht die [`docker-compose.yml`](docker-compose.yml) – das fertige Image
(`ghcr.io/julianstroebel/unifi-reboot-scheduler:latest`, amd64/arm64) wird automatisch geladen.

```bash
mkdir unifi-reboot-scheduler && cd unifi-reboot-scheduler
curl -O https://raw.githubusercontent.com/julianstroebel/unifi-reboot-scheduler/main/docker-compose.yml
# docker-compose.yml anpassen: ADMIN_PASSWORD, SECRET_KEY, Port
docker compose up -d
```

Danach `http://<host>:8080` öffnen und mit den Zugangsdaten aus der Compose-Datei anmelden.

Update auf die neueste Version:

```bash
docker compose pull && docker compose up -d
```

### Selbst bauen

```bash
git clone https://github.com/julianstroebel/unifi-reboot-scheduler.git
cd unifi-reboot-scheduler
# in docker-compose.yml "image:" auskommentieren und "build: ." aktivieren
docker compose up -d --build
```

Jeder Push auf `main` baut per GitHub Actions ein neues Image (`latest`); Git-Tags `v1.2.3` erzeugen zusätzlich Versions-Tags.

## Konfiguration (docker-compose.yml)

| Variable | Pflicht | Beschreibung |
|---|---|---|
| `ADMIN_USERNAME` | – | Benutzername für das Webinterface (Standard `admin`) |
| `ADMIN_PASSWORD` | **ja** | Passwort für das Webinterface. Ohne Passwort startet der Container nicht. |
| `SECRET_KEY` | empfohlen | Schlüssel für Sessions und die Verschlüsselung der API-Keys. Leer = wird erzeugt und in `./data/.secret_key` abgelegt. **Nach Änderung müssen die API-Keys neu eingetragen werden.** |
| `WEB_PORT` | – | Port, auf dem das Webinterface im Container lauscht (Standard `8080`). Rechte Seite von `ports` muss gleich sein. |
| `TZ` | – | Standard-Zeitzone (im Webinterface überschreibbar) |
| `COOKIE_SECURE` | – | `true`, wenn das UI nur per HTTPS (Reverse Proxy) erreichbar ist |
| `SESSION_HOURS` | – | Gültigkeit einer Anmeldung in Stunden (Standard 12) |
| `FORWARDED_ALLOW_IPS` | – | IPs/Netze eines Reverse Proxys, damit die echte Client-IP erkannt wird |
| `PUID` / `PGID` | – | Benutzer/Gruppe, mit denen die App läuft (Standard 10001) |

Ändert man den Port, beide Stellen anpassen:

```yaml
    environment:
      WEB_PORT: 9090
    ports:
      - "9090:9090"
```

Daten (SQLite-Datenbank, ggf. generierter Schlüssel) liegen im Volume `./data`.

## UniFi API-Key erstellen

1. In der UniFi-Konsole **UniFi Network → Einstellungen → Control Plane → Integrationen** öffnen
2. **API-Key erstellen**, Namen vergeben, Key kopieren (wird nur einmal angezeigt)
3. Im Webinterface unter **Konsolen → Konsole hinzufügen** URL (z. B. `https://192.168.1.1`) und Key eintragen
4. Bei selbstsigniertem Zertifikat „SSL-Zertifikat prüfen“ ausgeschaltet lassen

Der Key hat die Rechte des Benutzers, der ihn erstellt hat – zum Neustarten braucht es einen Administrator.
Benötigt wird eine aktuelle UniFi Network Version (9.x oder neuer) mit der offiziellen *Network Integration API*.
Der Container muss die Konsole im Netzwerk erreichen können.

## So funktioniert eine Kette

```
Schritt 1: Gateway                       ── warten bis online (max. 600 s) ── Pause 60 s
Schritt 2: Core-Switch                   ── warten bis online ── Pause 60 s
Schritt 3: AP Wohnzimmer + AP Büro + …   ── gleichzeitig, warten bis online
```

Für jedes Gerät gilt:

1. Neustart über `POST …/sites/{site}/devices/{device}/actions` mit `{"action": "RESTART"}` auslösen
   (Fallback: Legacy-Endpunkt `cmd/devmgr`, falls die Aktion nicht unterstützt wird)
2. Warten, bis das Gerät offline geht oder sich die Uptime zurücksetzt (Fenster einstellbar)
3. Warten, bis es wieder `ONLINE` ist – sonst gilt der Schritt nach dem Timeout als fehlgeschlagen

Startet man das Gateway bzw. die Konsole selbst neu, ist die API kurz nicht erreichbar – das wird als „offline“
gewertet und es wird gewartet, bis die Konsole und das Gerät wieder da sind.

### Update-Ketten

Ein Zeitplan mit der Aktion **Firmware-Update** installiert die Firmware, die der UniFi-Controller für das Gerät anbietet
(dieselbe wie „Update“ in der UniFi-Oberfläche). Für jedes Gerät gilt:

1. Prüfen, ob ein Update aussteht (Feld `firmwareUpdatable` der Integration-API, sonst Legacy-Feld `upgradable`).
   Ist die Firmware aktuell, wird das Gerät übersprungen – der Schritt gilt trotzdem als erfolgreich.
2. Update starten über `{"action": "UPGRADE"}` (Fallback: Legacy `cmd/devmgr` mit `{"cmd": "upgrade"}`)
3. Warten, bis das Gerät mit neuer Firmware wieder `ONLINE` ist (Standard-Timeout 30 min, einstellbar)

Typische Reihenfolge: erst Access Points, dann Switches, zum Schluss Gateway – so bleibt das Netz zur Konsole möglichst lange erreichbar.
Im Geräte-Picker übernimmt **„Alle mit Update auswählen“** alle Geräte mit ausstehendem Update in einen Schritt.

> Hinweis: Welche Wege eine Konsole für Firmware-Updates per API-Key zulässt, hängt von der UniFi-Network-Version ab.
> Ist keiner verfügbar, steht das im Protokoll des Laufs (z. B. „Aktion UPGRADE nicht unterstützt“).

### Fehler und Überschneidungen

Schlägt ein Schritt fehl, bricht die Kette ab (oder läuft weiter, wenn „fortfahren“ gewählt ist).
Ein Zeitplan läuft nie doppelt; ist eine Kette zum nächsten Termin noch aktiv, wird der Termin übersprungen.

## Hinter einem Reverse Proxy

Für HTTPS den Container z. B. hinter Traefik, Caddy oder Nginx Proxy Manager betreiben und
`COOKIE_SECURE: "true"` sowie `FORWARDED_ALLOW_IPS` setzen. Den Port dann nur intern freigeben.

## Entwicklung

```bash
pip install -r requirements.txt

# Mock einer UniFi-Konsole (6 Geräte, API-Key "test")
uvicorn tools.mock_unifi:app --port 9443 &

# App starten
DATA_DIR=./data ADMIN_PASSWORD=dev WEB_PORT=8080 python -m app
# -> Konsole mit URL http://127.0.0.1:9443 und Key "test" anlegen

# End-to-End-Test (startet Mock und App selbst)
python tests/smoke_test.py
```

Aufbau: FastAPI + APScheduler + SQLite im Backend (`app/`), Vanilla-JS-Oberfläche ohne Build-Schritt (`app/static/`).

## Lizenz

MIT
