# Docker und Compose installieren

Diese Anleitung installiert Docker Engine und das Compose-Plugin auf Debian. PostgreSQL und Redis werden hier nicht als Pakete installiert. Sie laufen später als Container.

Gilt für das Entwicklungssystem (Debian 13, Codename über `/etc/os-release`). Produktion nutzt dieselben Pakete.

## Voraussetzungen

- Debian mit `sudo` für den eigenen Benutzer
- Zugriff auf `https://download.docker.com` während der Installation

Die Pakete `docker.io` aus Debian und das veraltete Python-Programm `docker-compose` nicht zusätzlich installieren. Compose v2 kommt als Plugin `docker-compose-plugin` und wird als `docker compose` aufgerufen.

## 1. Alte Docker-Pakete entfernen

```bash
sudo apt-get update
sudo apt-get remove -y docker.io docker-compose docker-doc podman-docker containerd runc 2>/dev/null || true
```

## 2. Docker-Repository eintragen

```bash
sudo apt-get install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc

echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

sudo apt-get update
```

## 3. Engine und Compose installieren

```bash
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

## 4. Benutzer zur Gruppe docker hinzufügen

```bash
sudo usermod -aG docker "$USER"
```

Die Gruppenmitgliedschaft gilt erst in einer neuen Anmeldung. Danach neu anmelden oder `newgrp docker` ausführen.

## 5. Prüfen

```bash
docker version
docker compose version
docker run --rm hello-world
```

`docker compose version` zeigt die Plugin-Version. Der Befehl heißt `docker compose` mit Leerzeichen, nicht `docker-compose`.

## Entwicklungsstack starten

Im Verzeichnis `mcc-web/` liegt `docker-compose.yml`. PostgreSQL und Redis starten damit. Zugangsdaten stehen in `mcc-web/.env` (`DB_ENGINE=postgresql`). Die Datei wird nicht versioniert.

```bash
cd mcc-web
docker compose up -d postgres redis
```

Django auf dem Host spricht `127.0.0.1:5432`. Im Container ist der Host `postgres`.

Web und ASGI starten mit dem Stack-Script (Analogie zu `mcc-web.sh`):

```bash
chmod +x scripts/mcc-docker.sh
./scripts/mcc-docker.sh start
./scripts/mcc-docker.sh status
./scripts/mcc-docker.sh restart
./scripts/mcc-docker.sh stop          # nur web + asgi
./scripts/mcc-docker.sh stop all      # inkl. postgres + redis
```

Alternativ direkt mit Compose:

```bash
docker compose up -d web asgi
```

Nur **Docker** betreiben MCC-Web auf DEV: Host-Gunicorn mit `/data/appl/mcc/mcc-web/scripts/mcc-web.sh` **nicht** parallel starten (Port 8001). Nach einem Host-Deploy dort `mcc-web.sh stop`, dann `./scripts/mcc-docker.sh start`. `mcc-docker.sh` lädt `docker-compose.prod.yml` nur mit `MCC_DOCKER_PROD_OVERRIDE=1` (sonst fehlen NAS-Bind-Mount und Postgres-Port 5432).

Auf DEV nur **Docker** für MCC-Web: Host-Gunicorn mit `mcc-web.sh` nicht parallel starten (Port 8001). Nach Host-Deploy dort `mcc-web.sh stop`, dann `./scripts/mcc-docker.sh start`. `docker-compose.prod.yml` lädt `mcc-docker.sh` nur mit `MCC_DOCKER_PROD_OVERRIDE=1`.

Die Admin-Oberfläche **Server Control** erkennt Gunicorn im Container automatisch (`MCC_SERVER_CONTROL_BACKEND=auto`) und nutzt `docker compose restart web asgi` statt `mcc-web.sh` (der im Container Gunicorn PID 1 beendet hätte). Dafür sind am Service `web` Docker-Socket und Host-CLI gemountet. Nach Änderung an `docker-compose.yml` einmal neu erstellen: `docker compose up -d --force-recreate web`.

**Luanti-Host-Sidecar:** `luanti-host` (privileged, `sleep infinity`) muss mitlaufen — z. B. `docker compose up -d luanti-host` oder `./scripts/mcc-docker.sh start`. Start/Stop aus dem Admin nutzen `docker compose exec luanti-host` (kein kurzlebiges `docker run`, sonst stirbt `luantiserver`).

**Luanti** läuft nicht im Python-Container: `web` bind-mountet `/data/games/mcc/luanti` und `/data/var/mcc`. Im Admin startet `scripts/luanti_server.sh` auf dem **Host** (`MCC_LUANTI_CONTROL_BACKEND=auto` → `compose_host`, Docker-Chroot). Ohne Socket/CLI oder wenn das Spielverzeichnis auf dem Host fehlt: manuell `/data/appl/mcc/mcc-web/scripts/luanti_server.sh start`. Optional `MCC_LUANTI_HOST_MCC_WEB=/pfad/zur/mcc-web` setzen, falls `/app` nicht per Bind-Mount erkennbar ist.

## Datenverzeichnis

Container-Daten von PostgreSQL gehören auf eine lokale Platte, nicht auf ein NFS- oder NAS-Share. Das Repository unter `/home/roland/nas/...` ist dafür ungeeignet. Das Verzeichnis wird angelegt, wenn der Compose-Stack hinzukommt, zum Beispiel `/var/lib/mcc/postgres`.
