# MCC-Web Management Scripts

## mcc-docker.sh

Management script for the **Docker Compose** stack (`postgres`, `redis`, `mosquitto`, `mqtt_ingest`, `web`, `asgi`, `luanti-host`). Use on DEV or any host where Gunicorn runs in containers instead of `mcc-web.sh` on the host.

```bash
chmod +x scripts/mcc-docker.sh
./scripts/mcc-docker.sh start
./scripts/mcc-docker.sh status
./scripts/mcc-docker.sh restart
./scripts/mcc-docker.sh reload
./scripts/mcc-docker.sh logs -f web
```

Commands: `start` | `stop` | `stop all` | `restart` | `reload` | `status` | `logs`

Environment: `MCC_DOCKER_COMPOSE_DIR`, `MCC_DOCKER_STACK_SERVICES`, `MCC_DOCKER_APP_SERVICES`, `MCC_DOCKER_LUANTI_COMPANION_SERVICES` (motion/arena race; synced via `luanti-companions`)

Log file: `data/logs/mcc-docker.log` (under the project checkout)

## mcc-web.sh

Management-Script für den MCC-Web Gunicorn Server.

### Installation

```bash
chmod +x scripts/mcc-web.sh
```

### Verwendung

```bash
/path/to/mcc-web/scripts/mcc-web.sh {start|stop|restart|reload|status}
```

Hinweis: In der aktuellen Produktion läuft die Anwendung als Benutzer `mcc`
unter `/data/games/mcc/mcc-web`. Passen Sie Pfade und Benutzer an Ihre Umgebung an.

### Befehle

- **start** - Startet den Server
- **stop** - Stoppt den Server (graceful)
- **restart** - Startet den Server neu
- **reload** - Lädt Konfiguration neu (HUP-Signal)
- **status** - Zeigt Server-Status an

### Konfiguration

Das Script erkennt automatisch:
- Projekt-Verzeichnis (aus Script-Pfad)
- Virtual Environment (Standard: `$PROJECT_DIR/venv`)
- Gunicorn-Config (Standard: `$PROJECT_DIR/config/gunicorn_config.py`)

Environment-Variablen:
- `VENV_DIR` - Virtual Environment Pfad

### Dateien

- **PID-File**: `data/tmp/mcc-web.pid` (Entwicklung) / `/data/var/mcc/tmp/mcc-web.pid` (Produktion)
- **Startup-Log**: `data/logs/gunicorn_startup.log` (Entwicklung) / `/data/var/mcc/logs/gunicorn_startup.log` (Produktion)

### Beispiel

```bash
# Server starten
/data/games/mcc/mcc-web/scripts/mcc-web.sh start

# Status prüfen
/data/games/mcc/mcc-web/scripts/mcc-web.sh status

# Server neu starten
/data/games/mcc/mcc-web/scripts/mcc-web.sh restart
```

## Scheduled Jobs (Django Admin)

Periodische Aufgaben laufen über **einen** OS-Cron-Tick und Datenbank-Jobs
(`ScheduledJob` im Admin unter „Geplante Jobs“):

```bash
chmod +x scripts/install_scheduler_cron.sh
/data/appl/mcc/mcc-web/scripts/install_scheduler_cron.sh
```

```cron
* * * * * cd /data/appl/mcc/mcc-web && ./scripts/mcc-docker.sh manage run_scheduler >> /data/var/mcc/logs/mcc_scheduler.log 2>&1
```

Cron-User (DEV/PROD): derselbe Account wie für `mcc-docker.sh start` (cbm-srv1: **mccweb**), Mitglied der **docker**-Gruppe.

Neue Shell-Skripte oder Management-Commands als Job im Admin anlegen (Typ, Pfad,
Argumente, Intervall/Cron, Aktiv). Die einzelnen `install_*_cron.sh` für Backups
sind optional/Legacy – bevorzugt den Scheduler verwenden.

Host-venv nur bei Bedarf: `MCC_SCHEDULER_USE_HOST_VENV=1 install_scheduler_cron.sh`

**MCC DB/Media-Backup (Zwei-Stufen):**
- **Container / Scheduler** (`backup_mcc` → `run_backup_mcc`): nur lokales DB-Archiv (`--local-only`).
- **Host / mccweb**: SSH/rsync mit `backup_mcc.sh --remote-only /data/var/mcc/backup_mcc.conf` (Cron via `install_backup_cron.sh`).
- SSH-Ziel im Admin unter „MCC Backup-Konfiguration“ (Conf unter `/data/var/mcc/backup_mcc.conf`).

## backup_minecraft_world.sh

Stündliches Backup der Minecraft-Welten im laufenden Betrieb (RCON `save-off` → `save-all flush` → `tar.gz` → `save-on`).

### Installation / Scheduling

```bash
cp scripts/backup_minecraft_world.conf.example scripts/backup_minecraft_world.conf
# optional: RCON_PASSWORD setzen, sonst aus MCC-.env oder server.properties
chmod +x scripts/backup_minecraft_world.sh

# Empfohlen: Django Scheduler (Job slug backup_minecraft, Default cron 5 * * * *)
/data/appl/mcc/mcc-web/scripts/install_scheduler_cron.sh

# Legacy (direkter OS-Cron, nur falls Scheduler nicht genutzt wird):
# /data/appl/mcc/mcc-web/scripts/install_minecraft_backup_cron.sh

# Manuell testen
/data/appl/mcc/mcc-web/scripts/backup_minecraft_world.sh --dry-run
/data/appl/mcc/mcc-web/scripts/backup_minecraft_world.sh
```

- **Welt**: `/data/games/mcc/mc-srv/{MyCyclingCity,world_nether,world_the_end}` (Pfad ggf. an `level-name` anpassen)
- **Archive**: `/data/var/mcc/backups/minecraft/mc_world_YYYYMMDD_HHMMSS.tar.gz`
- **Retention**: letzte 48 Stunden-Backups (konfigurierbar)
- **Logs**: `/data/var/mcc/logs/minecraft_backup_YYYYMMDD.log`

## backup_luanti_world.sh

Stündliches Backup der Luanti-Welt. Standard: `QUIESCE_MODE=live` mit `sqlite3 ".backup"` für `map.sqlite` / `players.sqlite` / … (ohne Kick). Optional `stop` (Sessions speichern, Server kurz stoppen).

### Installation / Scheduling

```bash
cp scripts/backup_luanti_world.conf.example scripts/backup_luanti_world.conf
chmod +x scripts/backup_luanti_world.sh
mkdir -p /data/var/mcc/backups/luanti

# Django Scheduler: Job slug backup_luanti (Default cron 15 * * * *)
# Manuell:
./scripts/backup_luanti_world.sh --dry-run
./scripts/backup_luanti_world.sh
# oder: python manage.py run_scheduler --job backup_luanti --force
```

- **Welt**: `/data/games/mcc/luanti/worlds/mycyclingcity` (+ optional `minetest.conf` unter `_server/`)
- **Archive**: `/data/var/mcc/backups/luanti/luanti_world_YYYYMMDD_HHMMSS.tar.gz`
- **Retention**: letzte 48 Stunden-Backups
- **Logs**: `/data/var/mcc/logs/luanti_backup_YYYYMMDD.log`
- **Hinweis**: Für konsistente Live-Backups `sqlite3` installieren (`apt install sqlite3`). Ohne Paket: Rohkopie der SQLite-Dateien mit Log-Warnung.

## backup_mcc.sh

Backup-Script für MyCyclingCity Datenbank und wichtige Daten (ohne Logfiles) via rsync über SSH.

### Installation

```bash
chmod +x scripts/backup_mcc.sh
```

### Konfiguration

1. Kopieren Sie die Beispiel-Konfiguration:
```bash
cp scripts/backup_mcc.conf.example scripts/backup_mcc.conf
```

2. Bearbeiten Sie `scripts/backup_mcc.conf` und passen Sie die Werte an:
   - `SSH_HOST` - Hostname oder IP des Backup-Servers
   - `SSH_USER` - Benutzername für SSH-Verbindung
   - `SSH_PORT` - SSH-Port (Standard: 22)
   - `SSH_KEY` - Optional: Pfad zu SSH-Private-Key
   - `REMOTE_BACKUP_DIR` - Zielverzeichnis auf dem Remote-Server

### Verwendung

```bash
# Manuelles Backup ausführen (Produktion) - Standard-Konfiguration
/data/appl/mcc/mcc-web/scripts/backup_mcc.sh

# Eigene Konfigurationsdatei angeben (absoluter Pfad)
/data/appl/mcc/mcc-web/scripts/backup_mcc.sh /path/to/custom_backup.conf

# Eigene Konfigurationsdatei angeben (relativ zum Script-Verzeichnis)
cd /data/appl/mcc/mcc-web
./scripts/backup_mcc.sh custom_backup.conf

# Hilfe anzeigen
./scripts/backup_mcc.sh --help
```

**Hinweis**: Das Script erkennt automatisch die Produktionsumgebung und verwendet:
- **Anwendung**: `/data/appl/mcc/mcc-web`
- **Daten**: `/data/var/mcc`
- **Standard-Konfiguration**: `/data/appl/mcc/mcc-web/scripts/backup_mcc.conf`

### Was wird gesichert?

- **Datenbank**: via `utils/backup_database.py` (SQLite-Datei oder PostgreSQL `pg_dump` nach `/data/var/mcc/backups/database/`)
- **Wiederherstellung**: siehe `docs/de/admin/database_backup_restore.md`, Skript `utils/restore_database.py`
- **Media-Dateien**: `/data/var/mcc/media/` (ohne Logfiles)
  - Excludes: `*.log`, `*.log.*`, `logs/`, `*.tmp`, `*.temp`

### Was wird NICHT gesichert?

- **Log-Verzeichnis**: `/data/var/mcc/logs/` wird **NICHT** gesichert
  - Logs werden durch eine systemweite Log-Rotation (logrotate) verwaltet
  - Siehe Abschnitt "Log-Rotation" weiter unten

### Modi

| Flag | Wo | Zweck |
|------|-----|--------|
| `--local-only` | Web-Container (auto oder Scheduler) | `pg_dump` → `/data/var/mcc/backups/database/` |
| `--remote-only` | Host-Cron als **mccweb** | rsync DB-Archive (≤2 Tage) + Media per SSH |
| (keins) | Host mit vollständigem Lauf | DB + Remote (Legacy) |

### Automatische Ausführung

1. **Scheduler** (Docker): `install_scheduler_cron.sh` → Job `backup_mcc` (`run_backup_mcc`, lokal).
2. **Remote** (Host mccweb): `install_backup_cron.sh` oder Cron mit `--remote-only`.

```bash
/data/appl/mcc/mcc-web/scripts/install_scheduler_cron.sh
# als mccweb auf cbm-srv1:
/data/appl/mcc/mcc-web/scripts/install_backup_cron.sh 22 /data/var/mcc/backup_mcc.conf
```

Legacy-Direkt-Cron (volles Script auf dem Host, ohne Docker):

```bash
# Crontab bearbeiten
crontab -e

# Täglich um 22:00 Uhr (Produktion)
0 22 * * * /data/appl/mcc/mcc-web/scripts/backup_mcc.sh >> /data/var/mcc/logs/backup_cron.log 2>&1
```

Oder Legacy-Installer:
```bash
# Cron-Job installieren (täglich um 22:00 Uhr) - Produktion
/data/appl/mcc/mcc-web/scripts/install_backup_cron.sh

# Mit eigener Uhrzeit (z.B. 2:00 Uhr morgens)
/data/appl/mcc/mcc-web/scripts/install_backup_cron.sh 2

# Mit eigener Konfigurationsdatei
/data/appl/mcc/mcc-web/scripts/install_backup_cron.sh 22 /data/appl/mcc/backup_mcc.conf
```

### Logging

- **Log-Dateien**: `/data/var/mcc/logs/backup_YYYYMMDD.log`
- **Log-Retention**: 90 Tage (automatische Bereinigung)
- **Backup-Retention**: 30 Tage (lokale Backups)

### Beispiel-Ausgabe

```
[INFO] === MyCyclingCity Backup gestartet ===
[INFO] Konfiguration geladen: backup-user@backup.example.com:22 -> /backup/mcc
[INFO] Starte Datenbank-Backup...
[INFO] Datenbank-Backup erstellt: /data/var/mcc/backups/db_backup_20260125_020000.sqlite3
[INFO] Synchronisiere Datenbank-Backup...
[INFO] Datenbank-Backup erfolgreich synchronisiert
[INFO] Synchronisiere Media-Verzeichnis (ohne Logfiles)...
[INFO] Media-Verzeichnis erfolgreich synchronisiert
[INFO] Räume alte Backups auf (älter als 30 Tage)...
[INFO] === Backup abgeschlossen (Dauer: 45s) ===
```

### Voraussetzungen

- `rsync` muss installiert sein
- SSH-Zugriff auf den Backup-Server (mit oder ohne Passwort)
- Schreibrechte auf `/data/var/mcc/backups/` und `/data/var/mcc/logs/`
- Leserechte auf `/data/var/mcc/db/` und `/data/var/mcc/media/`

## Log-Rotation (logrotate)

Die Log-Dateien werden durch eine systemweite Log-Rotation verwaltet und werden daher **nicht** im Backup gesichert.

### Installation

```bash
# Logrotate-Konfiguration installieren (als root)
sudo /data/appl/mcc/mcc-web/scripts/install_logrotate.sh
```

### Konfiguration

Die Log-Rotation ist in `/etc/logrotate.d/mcc` konfiguriert:

- **App-Logs** (`api.log`, `mgmt.log`, `iot.log`, etc.):
  - Rotation: täglich
  - Aufbewahrung: 30 Tage
  - Kompression: ja (mit Verzögerung)

- **Backup-Logs** (`backup_*.log`):
  - Rotation: wöchentlich
  - Aufbewahrung: 12 Wochen
  - Kompression: ja

- **Gunicorn-Logs** (`gunicorn_*.log`):
  - Rotation: täglich
  - Aufbewahrung: 14 Tage
  - Kompression: ja

### Manuelle Rotation testen

```bash
# Trockenlauf (zeigt was passieren würde)
sudo logrotate -d /etc/logrotate.d/mcc

# Rotation sofort ausführen
sudo logrotate -f /etc/logrotate.d/mcc
```

### Hinweis

Die Log-Rotation sendet automatisch ein HUP-Signal an Gunicorn, damit die Log-Handler die rotierten Dateien korrekt neu öffnen. Dies geschieht nur, wenn Gunicorn läuft.
