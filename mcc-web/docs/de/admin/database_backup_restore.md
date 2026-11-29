# Datenbank: Backup und Wiederherstellung

Dieses Dokument beschreibt, wie Datenbank-Backups für MCC-Web erstellt und **wieder eingespielt** werden. Die Logik gilt für **SQLite** (Legacy/Host) und **PostgreSQL** (Docker/Compose).

## Speicherorte

| Inhalt | Pfad |
|--------|------|
| Backups | `DATA_DIR/backups/database/` — Produktion: `/data/var/mcc/backups/database/` |
| SQLite-Datei | `DATA_DIR/db/db.sqlite3` |
| Admin-Download | Django-Admin → Betrieb → Backup-Katalog |

## Backup-Formate

| Dateiname | Engine | Erzeugung |
|-----------|--------|-----------|
| `db_backup_YYYYMMDD_HHMMSS.sqlite3` (+ optional `-wal` / `-shm`) | SQLite | Dateikopie |
| `db_backup_*.sqlite3.gz` | SQLite | Backup mit `--compress` |
| `db_backup_*.dump` | PostgreSQL | `pg_dump -Fc` (Standard) |
| `db_backup_*.sql.gz` | PostgreSQL | `pg_dump` + gzip (`--compress`) |

**Erstellen:**

```bash
cd /data/appl/mcc/mcc-web
/data/appl/mcc/venv/bin/python utils/backup_database.py --keep-days 30
```

Im Docker-Web-Container (PostgreSQL, `MCC_DATA_DIR` gesetzt):

```bash
./scripts/mcc-docker.sh manage shell -c "from utils.backup_database import create_database_backup; …"
# oder direkt:
docker exec mcc-web-web-1 python utils/backup_database.py --keep-days 30
```

## Geplantes Backup (Cron) über die Oberfläche

MCC unterscheidet **lokales DB-Archiv** (sofort in `backups/database/`) und **vollständiges MCC-Backup** (Datenbank + Medien + optional SSH/rsync), gesteuert über **Geplante Jobs** im Admin.

### Voraussetzung: ein OS-Cron-Tick für den Scheduler

Alle Zeitpläne aus der Oberfläche laufen über **einen** Minuten-Tick auf dem Server (nicht pro Job ein eigener Crontab-Eintrag):

```bash
chmod +x scripts/install_scheduler_cron.sh
/data/appl/mcc/mcc-web/scripts/install_scheduler_cron.sh
```

Typischer Eintrag (DEV und cbm-srv1, Docker):

```cron
* * * * * cd /data/appl/mcc/mcc-web && ./scripts/mcc-docker.sh manage run_scheduler >> /data/var/mcc/logs/mcc_scheduler.log 2>&1
```

Der Cron-User braucht **Docker** (DEV: eigener User; cbm-srv1: `mccweb`). Host-venv nur bei `MCC_SCHEDULER_USE_HOST_VENV=1`.

### Job im Admin konfigurieren

| Schritt | Aktion |
|--------|--------|
| 1 | **Admin → Verwaltung (mgmt) → Geplante Jobs** |
| 2 | Job **`backup_mcc`** („MCC Datenbank-/Media-Backup“) öffnen oder anlegen |
| 3 | **Aktiv** setzen, **Zeitplan-Typ** = *Cron*, Ausdruck z. B. `0 22 * * *` (täglich 22:00) |
| 4 | **Job-Typ** = *Management-Befehl*, **Befehl** = `run_backup_mcc` (ohne `manage.py`-Prefix) |
| 5 | Speichern |

Standard nach Migration: **`run_backup_mcc`** (Scheduler im **Web-Container**). Der Befehl schreibt die SSH-Konfiguration aus dem Admin nach `/data/var/mcc/backup_mcc.conf` und startet `scripts/backup_mcc.sh --local-only` — nur **lokales** `pg_dump`/SQLite unter `/data/var/mcc/backups/database/`. **Kein SSH/rsync im Container** (SSH-Keys bleiben auf dem Host).

**Remote-Sync (SSH/rsync)** separat als **mccweb** auf dem Host:

```bash
# einmalig (z. B. cbm-srv1), nach dem Scheduler-Lauf (Default 22:00 → Remote z. B. 22:30)
30 22 * * * /data/appl/mcc/mcc-web/scripts/backup_mcc.sh --remote-only /data/var/mcc/backup_mcc.conf >> /data/var/mcc/logs/backup_remote_cron.log 2>&1
```

Oder: `BACKUP_CRON_REMOTE_ONLY=1 ./scripts/install_backup_cron.sh 22 /data/var/mcc/backup_mcc.conf` in der Crontab von **mccweb** (nicht im Container).

**SSH-Ziel (Media + Archiv-Versand):** **Admin → MCC Backup-Konfiguration** (`MccBackupConfig`: Host, User, Key, Remote-Verzeichnis, Aufbewahrung). Beim Speichern wird die Conf-Datei aktualisiert.

**Manuell testen:** Auf der Job-Detailseite **„Jetzt ausführen“** (Superuser oder Berechtigung `mgmt.run_scheduledjob`). Alternativ:

```bash
./scripts/mcc-docker.sh manage run_scheduler --job backup_mcc --force
```

Erfolg/Fehler: Feld **Letzter Status** am Job, Inline **Letzte Läufe**, Log `mcc_scheduler.log`.

### Nur Datenbank-Backup sofort (Web-GUI)

Für ein **lokales** Archiv ohne SSH/rsync:

1. **Admin → Betrieb → Backup-Verwaltung** (oder Kachel Backup)
2. Reiter **Datenbank**
3. **Backup erstellen** (POST an `mgmt_backup_create`)

| Engine | Ergebnis |
|--------|----------|
| PostgreSQL | `db_backup_YYYYMMDD_HHMMSS.dump` unter `DATA_DIR/backups/database/` (`pg_dump -Fc`; `pg_dump` muss im Umgebungspfad liegen — im Web-Docker-Image enthalten) |
| SQLite | Kopie von `db.sqlite3` (+ optional WAL/SHM) |

Das ist derselbe Codepfad wie `utils/backup_database.py`, nicht der volle `backup_mcc`-Job (ohne Media/rsync).

**PostgreSQL prüfen (Container):**

```bash
./scripts/mcc-docker.sh manage shell -c "
from django.test import Client
from django.contrib.auth import get_user_model
from django.urls import reverse
u = get_user_model().objects.filter(is_superuser=True).first()
c = Client(); c.force_login(u)
r = c.post(reverse('admin:mgmt_backup_create'))
print(r.status_code, r.json())
"
```

Erwartung: HTTP 200, `success: true`, `backup_path` endet auf `.dump`, Dateigröße ≫ 0.

## Architektur Docker (Kurz)

| Komponente | Ort | Aufgabe |
|------------|-----|---------|
| Job `backup_mcc` / `run_backup_mcc` | Web-Container | `pg_dump` → `/data/var/mcc/backups/database/` (`--local-only`) |
| Admin **Backup erstellen** | Web-Container | dasselbe, ohne Scheduler |
| `backup_mcc.sh --remote-only` | Host **mccweb** (Cron) | rsync DB-Archive (≤2 Tage) + Media per SSH |
| `MccBackupConfig` (Admin) | DB → `/data/var/mcc/backup_mcc.conf` | Ziel für Host-Remote-Sync; im Container nur für Conf-Export |

Einstellung: `MCC_BACKUP_CONTAINER_LOCAL_ONLY` (Default `True`) in `config/settings.py`.

## Fehlersuche (cbm-srv1 / Docker)

| Symptom | Typische Ursache | Maßnahme |
|--------|------------------|----------|
| Scheduler: `backup_mcc` → **Exit code 1**, Meldung „Konfigurationsdatei nicht gefunden: `/data/appl/mcc/backup_mcc.conf`“ | Geplanter Job noch **Shell** mit Host-Pfad; im Container ist nur `/data/var/mcc` gemountet | Migration `0025` ausführen (`migrate`), Job prüfen: **Typ** = Management-Befehl, **Befehl** = `run_backup_mcc`, **Argumente** leer. Conf liegt unter `/data/var/mcc/backup_mcc.conf` (aus Admin **MCC Backup-Konfiguration**). |
| **RequestsDependencyWarning** / **RuntimeWarning** DB bei `manage` | Altes Image ohne `requirements.txt`-Pins bzw. `logger_utils`-Fix | Image neu bauen, `web`/`asgi` `--force-recreate`, `pip install -r requirements.txt` im Host-venv falls Host-`manage.py`. |
| `SECRET_KEY is insecure` bei `manage` | Volle `/data/appl/mcc/.env` nicht gemountet oder `SECRET_KEY` fehlt | Compose: Mount `/data/appl/mcc/.env:ro`, `MCC_APP_DIR=/data/appl/mcc`; `SECRET_KEY` in `.env` setzen. |
| GUI **Backup erstellen** schlägt fehl | `pg_dump`/Schreibrechte auf `/data/var/mcc/backups/database/` | Job-Log / Antwort-JSON lesen (ab 1.8.x: `pg_dump`-Fehlertext). Container-User (z. B. `mccweb`) muss nach `DATA_DIR` schreiben dürfen. |
| Alte Logs: SSH/rsync **WARN** im Container | Früher: volles `backup_mcc.sh` im Container | Ab 1.8.x: Scheduler nutzt `--local-only`; Host-Cron `--remote-only` als mccweb. |

**Schnelltest auf dem Server:**

```bash
cd /data/appl/mcc/mcc-web
./scripts/mcc-docker.sh manage migrate --noinput
./scripts/mcc-docker.sh manage run_backup_mcc
ls -la /data/var/mcc/backups/database/db_backup_*.dump | tail -3
```

## Vor jeder Wiederherstellung

1. **Anwendung stoppen**, damit keine Schreibzugriffe mehr erfolgen:
   - Docker: `./scripts/mcc-docker.sh stop` (nur `web`/`asgi` reicht oft; Postgres läuft weiter)
   - Host Gunicorn: `./scripts/mcc-web.sh stop`
2. Backup-Datei prüfen (Größe > 0, passendes Suffix, Zeitstempel).
3. Optional: aktuelles Backup manuell kopieren (zusätzlich zur automatischen Sicherungskopie des Skripts).

Das Wiederherstellungs-Skript legt standardmäßig **vor** dem Einspielen ein Sicherheits-Backup der aktuellen Datenbank an (`create_database_backup`).

## Wiederherstellung (empfohlen: `restore_database.py`)

### Dry-Run (nur Plan anzeigen)

```bash
/data/appl/mcc/venv/bin/python utils/restore_database.py \
  --project-dir /data/appl/mcc/mcc-web \
  --backup /data/var/mcc/backups/database/db_backup_YYYYMMDD_HHMMSS.dump \
  --dry-run
```

### SQLite

Engine muss **SQLite** sein (`DB_ENGINE` nicht `postgresql`). Backup-Typ: `.sqlite3` oder `.sqlite3.gz`.

```bash
./scripts/mcc-docker.sh stop   # falls Container aktiv
/data/appl/mcc/venv/bin/python utils/restore_database.py \
  --project-dir /data/appl/mcc/mcc-web \
  --backup /data/var/mcc/backups/database/db_backup_YYYYMMDD_HHMMSS.sqlite3 \
  --yes
./scripts/mcc-web.sh start     # bzw. mcc-docker.sh start
```

WAL/SHM: Liegen `-wal`/`-shm` neben der Backup-Datei, werden sie mit eingespielt; sonst werden Seitendateien der Live-DB entfernt.

### PostgreSQL

Engine **PostgreSQL**, Client-Version passend zum Server (im Web-Image: `postgresql-client-17`). Backup-Typ: `.dump` (empfohlen) oder `.sql.gz`.

**Host-venv ohne `pg_dump`/`pg_restore`:** Das Skript leitet automatisch auf `docker compose run --rm --no-deps web …` um (wie `mcc-docker.sh restore-db`). Web/asgi sollten gestoppt sein; Postgres muss laufen.

```bash
./scripts/mcc-docker.sh stop
/data/appl/mcc/venv/bin/python utils/restore_database.py \
  --project-dir /data/appl/mcc/mcc-web \
  --backup /data/var/mcc/backups/database/db_backup_YYYYMMDD_HHMMSS.dump \
  --yes
```

Alternativ nur Docker-Helfer: `./scripts/mcc-docker.sh restore-db --backup … --yes`

Oder **Einmal-Container** (empfohlen bei `POSTGRES_HOST=postgres`; **nicht** `docker exec` — der Web-Container muss für Restore gestoppt sein):

```bash
./scripts/mcc-docker.sh stop
./scripts/mcc-docker.sh restore-db \
  --backup /data/var/mcc/backups/database/db_backup_YYYYMMDD_HHMMSS.dump \
  --dry-run
./scripts/mcc-docker.sh restore-db \
  --backup /data/var/mcc/backups/database/db_backup_YYYYMMDD_HHMMSS.dump \
  --yes
./scripts/mcc-docker.sh start   # web + asgi wieder hoch
```

Entspricht intern: `docker compose run --rm --no-deps web python utils/restore_database.py …` (Postgres/Redis laufen weiter).

`docker exec mcc-web-web-1 …` funktioniert nur, solange **web läuft** — für Restore oft unerwünscht, weil Gunicorn noch DB-Verbindungen hält.

`pg_restore` wird mit `--clean --if-exists` auf die konfigurierte Datenbank angewendet (bestehende Objekte werden ersetzt). Exit-Code **1** mit nur Warnungen ist bei `pg_restore` üblich; das Skript behandelt 0 und 1 als Erfolg.

**Plain SQL (`.sql.gz`):**

```bash
# Nur wenn Backup mit --compress erzeugt wurde; alternativ über restore_database.py
export PGPASSWORD='…'
gunzip -c /data/var/mcc/backups/database/db_backup_….sql.gz | \
  psql -h 127.0.0.1 -U mcc -d mcc -v ON_ERROR_STOP=1
```

### Optionen

| Flag | Bedeutung |
|------|-----------|
| `--dry-run` | Keine Änderungen |
| `--yes` | Destruktive Wiederherstellung bestätigen (Pflicht ohne Dry-Run) |
| `--skip-safety-backup` | Kein Sicherheits-Backup vor dem Einspielen |

## Manuelle Wiederherstellung (Notfall)

### SQLite

```bash
cp /data/var/mcc/backups/database/db_backup_….sqlite3 /data/var/mcc/db/db.sqlite3
# optional:
cp …/db_backup_….sqlite3-wal /data/var/mcc/db/db.sqlite3-wal
rm -f /data/var/mcc/db/db.sqlite3-shm   # wenn kein shm-Backup
```

### PostgreSQL

```bash
export PGPASSWORD='…'
pg_restore --clean --if-exists --no-owner --no-acl \
  -h 127.0.0.1 -p 5432 -U mcc -d mcc \
  /data/var/mcc/backups/database/db_backup_….dump
```

## Nach der Wiederherstellung

1. Web/ASGI starten (`mcc-docker.sh start` oder `mcc-web.sh start`).
2. Admin öffnen, Stichprobe (Radler, letzte Session, Luanti-Konten).
3. Bei Luanti-Welt-Restore zusätzlich: [Luanti Admin](luanti.md) → Passwörter auf den Server synchronisieren bzw. `provision_all_luanti_passwords`.
4. Health-Check: `/health/` oder Admin-Monitoring.

## Automatisierte Tests

```bash
cd mcc-web
DB_ENGINE=sqlite /data/appl/mcc/venv/bin/pytest utils/tests/test_restore_database.py -q
```

Mit laufendem PostgreSQL (`DB_ENGINE=postgresql` in der Umgebung):

```bash
DB_ENGINE=postgresql /data/appl/mcc/venv/bin/pytest utils/tests/test_restore_database.py -q
```

## Siehe auch

- `utils/backup_database.py`, `utils/restore_database.py`
- `scripts/backup_mcc.sh` (DB + Media per SSH)
- Admin-Backup-Katalog (Download/Löschen von Archiven)