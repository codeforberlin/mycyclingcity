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

## Compose-Ersteinrichtung (DEV und cbm-srv1)

Diese Reihenfolge gilt beim **ersten** Start des Stacks oder nach einem neuen Server. Der SQLite→PostgreSQL-Import (`import_sqlite_to_postgres`) startet Postgres **nicht** selbst — vor `--confirm` muss der Stack (mindestens `postgres` und `redis`) laufen. Details: [DEPLOYMENT.md](DEPLOYMENT.md#einmaliger-wechsel-sqlite--postgresql).

### Schrittfolge (Überblick)

1. Docker Engine + Compose installieren (Abschnitte 1–5 oben).
2. Code unter `/data/appl/mcc/mcc-web` (Symlink auf Versionsverzeichnis).
3. **`.env` anlegen** (siehe unten) — **Pflicht: `POSTGRES_PASSWORD`**, bevor `mcc-docker.sh start` funktioniert.
4. **`pip install -r requirements.txt`** im venv `/data/appl/mcc/venv` (ab Release 1.8.0 auch über `deploy_production.py`).
5. **`docker compose build`** (im Projektverzeichnis `mcc-web`).
6. **`./scripts/mcc-docker.sh start`** (Stack: postgres, redis, web, asgi, luanti-host).
7. Optional Wartungsfenster: Datenimport und dauerhaft `DB_ENGINE=postgresql` in `.env`.

Host-Gunicorn (`mcc-web.sh`) und Docker-`web` **nicht** parallel auf Port 8001.

### Wo liegt die `.env`?

| Umgebung | Datei |
|----------|--------|
| **cbm-srv1 (Prod)** | `/data/appl/mcc/.env` (nicht im Deploy-Archiv) |
| **DEV (chopin)** | `mcc-web/.env` und/oder `/data/appl/mcc/.env` |
| Compose-Interpolation | `/data/appl/mcc/compose.env` (nur `POSTGRES_*` und UID) |

`mcc-docker.sh` übergibt **nur** `compose.env` an Compose (`--env-file`). Die volle App-`.env` wird in die Container gemountet; Django liest sie über `MCC_APP_DIR`. Compose interpoliert `SECRET_KEY` und andere Secrets nicht.

**Wichtig:** Rohes `docker compose build` im Projektverzeichnis liest nur die Projekt-`.env` (schlank) bzw. braucht `--env-file /data/appl/mcc/compose.env`. Die volle App-`.env` gehört nicht an Compose. Auf cbm-srv1:

```bash
./scripts/mcc-docker.sh build
```

`mcc-docker.sh` schreibt beim Laden der App-`.env` eine schlanke Datei **`/data/appl/mcc/compose.env`** (nur `POSTGRES_*`) und nutzt die für Compose. So entfallen Warnungen wie *The "ia" variable is not set*, die bei `docker compose --env-file /data/appl/mcc/.env` auftreten, wenn in `SECRET_KEY` oder Passwörtern ein `$` steht.

Manuell (ohne `mcc-docker.sh`):

```bash
docker compose --env-file /data/appl/mcc/compose.env build
```

(`compose.env` erzeugt `./scripts/mcc-docker.sh status` automatisch; alternativ von Hand nur die drei `POSTGRES_*`-Zeilen in `compose.env` schreiben — **nicht** die volle App-`.env` an Compose übergeben.)

### Welche Variablen wann setzen?

| Variable | Zweck | Wann erforderlich |
|----------|--------|-------------------|
| `SECRET_KEY` | Django | immer |
| `DEBUG` | `False` auf Prod | Produktion |
| **`POSTGRES_PASSWORD`** | Postgres-Container **und** Django-DB | **vor** erstem `mcc-docker.sh start` |
| `POSTGRES_DB`, `POSTGRES_USER` | Defaults `mcc` | optional |
| `POSTGRES_HOST`, `POSTGRES_PORT` | Host-`manage.py`, Import | `127.0.0.1` / `5432`, wenn Postgres per Port am Host erreichbar (DEV-Compose) |
| `DB_ENGINE=postgresql` | Django nutzt Postgres | nach Cutover oder für `import --confirm` |
| `REDIS_URL` | Channels/Cache | `redis://127.0.0.1:6379/0` am Host; im Container setzt Compose `redis://redis:6379/0` |
| `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS` | öffentliche Domain | Produktion |

**Wichtig:** Derselbe `POSTGRES_PASSWORD`-Wert muss in der `.env` stehen, den der Postgres-Container beim ersten Start verwendet (Volume `mcc_pg_data` behält ihn danach).

Die Services **`web`** und **`asgi`** überschreiben in `docker-compose.yml` für die App im Container:

- `POSTGRES_HOST=postgres`
- `DB_ENGINE=postgresql`
- `REDIS_URL=redis://redis:6379/0`
- `MCC_DATA_DIR=/data/var/mcc`
- `MCC_APP_DIR=/data/appl/mcc` (Mount von `/data/appl/mcc/.env` — Luanti-Bridge-Secret, `SECRET_KEY`, …; die schlanke `mcc-web/.env` enthält nur `POSTGRES_*`)

**Luanti HTTP 403:** Django antwortet mit `invalid_signature`, wenn `mcc_bridge.shared_secret` in `minetest.conf` nicht zu `MCC_LUANTI_HTTP_SHARED_SECRET` in `/data/appl/mcc/.env` passt. Nach Änderung an der `.env`: `mcc-docker.sh restart`, Luanti neu starten.

Solange auf cbm-srv1 noch **SQLite** produktiv ist, kann `DB_ENGINE` in der `.env` fehlen — Postgres und Redis laufen trotzdem, sobald `POSTGRES_PASSWORD` gesetzt ist.

### Host-PostgreSQL und MCC (cbm-srv1)

Auf dem Server läuft oft **bereits PostgreSQL am Host** (Port `127.0.0.1:5432`) für **andere** Anwendungen. MCC nutzt dafür **eine eigene** PostgreSQL-Instanz im Compose-Stack (eigenes Volume `mcc_pg_data`, Benutzer/Rolle `mcc`, Datenbank `mcc`) — **kein gemeinsamer Server** mit den Host-Apps.

Darum auf cbm-srv1:

- **`docker-compose.prod.yml`** / `MCC_DOCKER_PROD_OVERRIDE=1`: **kein** Publish von Postgres (und Redis) auf den Host — kein Konflikt mit `127.0.0.1:5432`.
- **Django in `web`/`asgi`:** `POSTGRES_HOST=postgres` (nur Docker-Netz).
- **Host-`venv` / `manage.py`:** nicht gegen `127.0.0.1:5432` erwarten (das ist der **fremde** Host-Postgres). Stattdessen z. B.:

```bash
cd /data/appl/mcc/mcc-web
# Postgres + Redis müssen laufen (web/asgi dürfen gestoppt sein)
./scripts/mcc-docker.sh stop
./scripts/mcc-docker.sh build   # Pflicht: `manage` nutzt Code aus dem Image, nicht nur Host-Rsync
./scripts/mcc-docker.sh manage import_sqlite_to_postgres --prepare-only
# ./scripts/mcc-docker.sh manage import_sqlite_to_postgres --confirm
```

**`Permission denied` auf `/app/manage.py`:** Unter Prod-Override startet `./scripts/mcc-docker.sh manage` bzw. `restore-db` einmalige Container als **root** (`--user 0:0`), weil das Image keinen Code-Bind-Mount hat. Langfristig: `./scripts/mcc-docker.sh build` (Dockerfile `chmod a+rX`). Optional: `MCC_COMPOSE_RUN_USER=1000:1000` setzen.

**Nicht** rohes `docker compose …` ohne Env: Compose braucht `POSTGRES_PASSWORD` aus **`/data/appl/mcc/compose.env`** (legt `mcc-docker.sh` an). Nur im Notfall:

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml \
  --env-file /data/appl/mcc/compose.env \
  run --rm --no-deps web python manage.py import_sqlite_to_postgres --prepare-only
```

Oder: `docker compose exec postgres psql -U mcc -d mcc`, Backups/Restore über `./scripts/mcc-docker.sh restore-db`.

Der Host-PostgreSQL für andere Dienste **bleibt unberührt**; Passwörter und Rollen von MCC sind unabhängig von der System-Installation.

### `POSTGRES_PASSWORD` erzeugen

Zufallswert (einmalig vor dem **ersten** `docker compose up` / Erzeugen des Volumes `mcc_pg_data`):

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Alternative:

```bash
openssl rand -base64 32
```

Den ausgegebenen Wert unverändert in `/data/appl/mcc/.env` eintragen, z. B. `POSTGRES_PASSWORD=…` (keine Anführungszeichen, keine Leerzeichen am Ende). **Nach dem ersten Postgres-Start nicht leichtfertig ändern** — das Volume speichert das initiale Passwort; bei Wechsel `ALTER USER` in Postgres oder neues Volume nötig.

### Beispiel `.env` vor Postgres-Cutover (cbm-srv1)

```env
SECRET_KEY=…
DEBUG=False

POSTGRES_DB=mcc
POSTGRES_USER=mcc
POSTGRES_PASSWORD=<starkes-geheimnis>

# Nur für Host-Tools auf DEV (chopin). Auf cbm-srv1 mit Prod-Override:
# POSTGRES_HOST/PORT am Host nicht nutzbar — siehe Abschnitt „Host-PostgreSQL und MCC“.
# POSTGRES_HOST=127.0.0.1
# POSTGRES_PORT=5432
# REDIS_URL=redis://127.0.0.1:6379/0

# DB_ENGINE=postgresql   # erst nach import_sqlite_to_postgres --confirm
```

### Kommandos (Kurz)

```bash
# Als Service-User (cbm-srv1: mccweb; DEV: eigener User)
cd /data/appl/mcc/mcc-web

/data/appl/mcc/venv/bin/pip install -r requirements.txt

./scripts/mcc-docker.sh build

# cbm-srv1: mcc-docker.sh setzt MCC_DOCKER_PROD_OVERRIDE=1 automatisch (Hostname).
# Nötig, wenn auf dem Host schon etwas auf 127.0.0.1:5432 lauscht (z. B. PostgreSQL).
# Keine Symlink mcc-web/.env → /data/appl/mcc/.env — das Script schreibt eine schlanke mcc-web/.env (nur POSTGRES_*).
./scripts/mcc-docker.sh start
./scripts/mcc-docker.sh status

# Migrationen / manage.py gegen Dieselbe DB wie Gunicorn (PostgreSQL im Stack):
./scripts/mcc-docker.sh manage migrate --noinput

# Geplante Jobs (OS-Cron, einmalig installieren — gleich auf DEV und cbm-srv1):
./scripts/install_scheduler_cron.sh
# * * * * * cd /data/appl/mcc/mcc-web && ./scripts/mcc-docker.sh manage run_scheduler >> /data/var/mcc/logs/mcc_scheduler.log 2>&1
```

**MCC-Backup (PostgreSQL/Docker):** Der Scheduler-Job `backup_mcc` (`run_backup_mcc`) läuft im **Container** und erzeugt nur **lokale** Archive (`backup_mcc.sh --local-only` → `/data/var/mcc/backups/database/`). **SSH/rsync** erfolgt **nicht** im Container (keine Keys im Image). Auf **cbm-srv1** zusätzlich Host-Cron als **mccweb**:

```bash
# z. B. 30 Min nach Scheduler (22:00 lokal → 22:30 Remote-Sync)
30 22 * * * /data/appl/mcc/mcc-web/scripts/backup_mcc.sh --remote-only /data/var/mcc/backup_mcc.conf >> /data/var/mcc/logs/backup_remote_cron.log 2>&1
```

Details: [database_backup_restore.md](../admin/database_backup_restore.md) (Abschnitt „Geplantes Backup“).

Cron-User braucht **Docker** (cbm-srv1: als **mccweb** eintragen; nicht Host-`venv` + `manage.py run_scheduler`, sonst SQLite statt Postgres).

**Compose-`.env` in `mcc-web/`:** `mcc-docker.sh` übergibt `--env-file compose.env` und liest die Projekt-`.env` dabei nicht. Die schlanke Kopie in `mcc-web/.env` bleibt für Host-Tools (`POSTGRES_*`). **Nicht** die volle `/data/appl/mcc/.env` nach `mcc-web/.env` kopieren oder als Compose-`--env-file` verwenden.

**cbm-srv1 Soforthilfe** (wenn `mcc-docker.sh status` mit `ia: unbound variable` abbricht):

```bash
cd /data/appl/mcc/mcc-web
unset MCC_DOTENV_PATH
bash scripts/compose_env_refresh.sh    # schreibt mcc-web/.env + compose.env ohne source
grep -E '^dotenv_get\\(\\)' scripts/mcc-docker.sh && echo "mcc-docker.sh OK"
grep 'source "\\$path"' scripts/mcc-docker.sh && echo "VERALTET — mcc-web 1.8.x nachsyncen"
./scripts/mcc-docker.sh status
```

**Hinweis:** Host-`manage.py migrate` ohne Compose trifft ggf. nur **SQLite** unter `/data/var/mcc` — Admin und Gunicorn lesen aber **Postgres** im Container. Ab **mcc-web 1.8.x** enthält `mcc-docker.sh` den Befehl **`manage`**; ältere `mcc-docker.sh` auf dem Server bitte mit dem aktuellen Tree syncen. Notfall ohne neues Script (web läuft):

```bash
cd /data/appl/mcc/mcc-web
docker compose -f docker-compose.yml -f docker-compose.prod.yml exec -T web python manage.py migrate --noinput
```

Postgres prüfen:

```bash
./scripts/mcc-docker.sh status
# cbm-srv1 (ohne Host-Port): nur im Container
docker compose -f docker-compose.yml -f docker-compose.prod.yml exec postgres pg_isready -U mcc -d mcc
# DEV (chopin), wenn 5432 published:
# pg_isready -h 127.0.0.1 -p 5432 -U mcc
```

### DEV vs. PROD (Compose-Dateien)

| | DEV (chopin) | cbm-srv1 |
|--|--------------|----------|
| Compose | `docker-compose.yml` | `docker-compose.yml` + `docker-compose.prod.yml` |
| Override | Standard ohne Prod-Datei | `MCC_DOCKER_PROD_OVERRIDE=1` oder `-f docker-compose.prod.yml` |
| Postgres am Host | Port `127.0.0.1:5432` | Prod-Override: **kein** Host-Port (nur Docker-Netz); `manage.py` auf dem Host gegen Container-DB: `docker compose exec postgres …` oder temporär Port freigeben |
| `ia`-Warnung / `unbound variable` | `compose.env` + slim `mcc-web/.env` | Compose liest nur `compose.env`; die volle App-`.env` ist nur Mount für Django |
| Stack-User | Aufrufer (`id -u`) | **`mccweb`** (Empfehlung) |

Siehe auch Abschnitt [DEV und PROD: ein `docker-compose.yml`](#dev-und-prod-ein-docker-composeyml) unten.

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

Nur **Docker** betreiben MCC-Web auf DEV: Host-Gunicorn mit `mcc-web.sh` **nicht** parallel (Port 8001). Nach Host-Deploy: `mcc-web.sh stop`, dann `./scripts/mcc-docker.sh start`. `docker-compose.prod.yml` lädt `mcc-docker.sh` nur mit `MCC_DOCKER_PROD_OVERRIDE=1`.

Die Admin-Oberfläche **Server Control** erkennt Gunicorn im Container automatisch (`MCC_SERVER_CONTROL_BACKEND=auto`) und nutzt `docker compose restart web asgi` statt `mcc-web.sh` (der im Container Gunicorn PID 1 beendet hätte). Dafür sind am Service `web` Docker-Socket und Host-CLI gemountet. Nach Änderung an `docker-compose.yml` einmal neu erstellen: `docker compose up -d --force-recreate web`.

**Luanti Host-User:** `MCC_LUANTI_HOST_RUN_USER` default leer; `mcc-docker.sh` setzt `id -un` (cbm-srv1: **`mccweb`**). Kein festes `roland` in `.env` auf Prod.

**Luanti-Host-Sidecar:** `luanti-host` (privileged, `sleep infinity`) muss mitlaufen — z. B. `docker compose up -d luanti-host` oder `./scripts/mcc-docker.sh start`. Start/Stop aus dem Admin nutzen `docker compose exec luanti-host` (kein kurzlebiges `docker run`, sonst stirbt `luantiserver`).

**Luanti** läuft nicht im Python-Container: `web` bind-mountet `/data/games/mcc/luanti` und `/data/var/mcc`. Im Admin startet `scripts/luanti_server.sh` auf dem **Host** (`MCC_LUANTI_CONTROL_BACKEND=auto` → `compose_host`, Docker-Chroot). Ohne Socket/CLI oder wenn das Spielverzeichnis auf dem Host fehlt: manuell `/data/appl/mcc/mcc-web/scripts/luanti_server.sh start`. Optional `MCC_LUANTI_HOST_MCC_WEB=/pfad/zur/mcc-web` setzen, falls `/app` nicht per Bind-Mount erkennbar ist.

## DEV und PROD: ein `docker-compose.yml`

Unterschiede nur über `docker-compose.prod.yml` (`MCC_DOCKER_PROD_OVERRIDE=1`): Prod ohne Code-Bind-Mount (`.:/app`), **mit** Mount `/data/var/mcc` (SQLite, Media, Fixtures, Logs), ohne Postgres/Redis-Ports am Host.

**UID in `web`/`asgi`:** Unter **cbm-srv1** setzt `mcc-docker.sh` `MCC_CONTAINER_UID`/`GID` standardmäßig auf den System-User **`mccweb`** (auch wenn Compose mit `sudo` gestartet wurde). Logs und PID-Dateien landen dann unter `/data/var/mcc/` mit korrektem Besitzer. Override nur bei Bedarf: `MCC_CONTAINER_UID` in der Umgebung oder `MCC_CONTAINER_RUN_AS=andereruser`.

**Einmalige Reparatur** nach Root-Start (Container-Restart-Loop, Logfiles `root:root`):

```bash
sudo chown -R mccweb:mccweb /data/var/mcc/logs /data/var/mcc/tmp
cd /data/appl/mcc/mcc-web && ./scripts/mcc-docker.sh restart
```

## Datenverzeichnis

Container-Daten von PostgreSQL gehören auf eine lokale Platte, nicht auf ein NFS- oder NAS-Share. Das Repository unter `/home/roland/nas/...` ist dafür ungeeignet. Das Verzeichnis wird angelegt, wenn der Compose-Stack hinzukommt, zum Beispiel `/var/lib/mcc/postgres`.
