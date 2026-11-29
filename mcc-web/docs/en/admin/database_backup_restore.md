# Database backup and restore

How to create and **restore** MCC-Web database backups for **SQLite** and **PostgreSQL**.

## Locations

| Item | Path |
|------|------|
| Backups | `DATA_DIR/backups/database/` — production: `/data/var/mcc/backups/database/` |
| SQLite file | `DATA_DIR/db/db.sqlite3` |
| Admin download | Django Admin → operations → backup catalog |

## Backup formats

| Filename | Engine | Created by |
|----------|--------|------------|
| `db_backup_*.sqlite3` (+ optional `-wal` / `-shm`) | SQLite | file copy |
| `db_backup_*.sqlite3.gz` | SQLite | `backup_database.py --compress` |
| `db_backup_*.dump` | PostgreSQL | `pg_dump -Fc` (default) |
| `db_backup_*.sql.gz` | PostgreSQL | `pg_dump` + gzip |

Create a backup:

```bash
cd /data/appl/mcc/mcc-web
/data/appl/mcc/venv/bin/python utils/backup_database.py --keep-days 30
```

Inside the web container (PostgreSQL):

```bash
./scripts/mcc-docker.sh manage …   # see scheduler section below
docker exec mcc-web-web-1 python utils/backup_database.py --keep-days 30
```

## Scheduled backup (cron) via Admin UI

MCC distinguishes **local DB archives** (under `backups/database/`) from the **full MCC backup** (database + media + optional SSH/rsync), driven by **Scheduled jobs** in Django Admin.

### Prerequisite: one OS cron tick for the scheduler

All schedules defined in the UI are evaluated by **one** minute-level OS cron entry (not one crontab line per job):

```bash
chmod +x scripts/install_scheduler_cron.sh
/data/appl/mcc/mcc-web/scripts/install_scheduler_cron.sh
```

Typical line (DEV and cbm-srv1, Docker):

```cron
* * * * * cd /data/appl/mcc/mcc-web && ./scripts/mcc-docker.sh manage run_scheduler >> /data/var/mcc/logs/mcc_scheduler.log 2>&1
```

The cron user needs **Docker** membership. Use `MCC_SCHEDULER_USE_HOST_VENV=1` only when the host venv runs `run_scheduler` instead of `mcc-docker.sh`.

### Configure the job in Admin

| Step | Action |
|------|--------|
| 1 | **Admin → mgmt → Scheduled jobs** (“Geplante Jobs”) |
| 2 | Open or create slug **`backup_mcc`** (“MCC Datenbank-/Media-Backup”) |
| 3 | **Enabled**, schedule type **Cron**, expression e.g. `0 22 * * *` (daily 22:00) |
| 4 | Job type **Management command**, command **`run_backup_mcc`** (no `manage.py` prefix) |
| 5 | Save |

**Scheduler (web container):** `run_backup_mcc` writes Admin settings to `/data/var/mcc/backup_mcc.conf` and runs `scripts/backup_mcc.sh --local-only` — **local** `pg_dump`/SQLite only; **no SSH/rsync** in the container.

**Remote sync (host user mccweb):** separate cron with SSH keys on the host:

```bash
30 22 * * * /data/appl/mcc/mcc-web/scripts/backup_mcc.sh --remote-only /data/var/mcc/backup_mcc.conf >> /data/var/mcc/logs/backup_remote_cron.log 2>&1
```

Or `BACKUP_CRON_REMOTE_ONLY=1 ./scripts/install_backup_cron.sh 22 /data/var/mcc/backup_mcc.conf`.

**SSH target (media + off-site copy):** **Admin → MCC Backup configuration** (`MccBackupConfig`: host, user, key, remote path, retention). Saving updates the conf file.

**Manual test:** **Run now** on the job detail page (superuser or permission `mgmt.run_scheduledjob`), or:

```bash
./scripts/mcc-docker.sh manage run_scheduler --job backup_mcc --force
```

Check **Last status**, inline **Recent runs**, and `mcc_scheduler.log`.

### Ad-hoc database backup (Web GUI)

For a **local** archive without SSH/rsync:

1. **Admin → Operations → Backup management**
2. Tab **Database**
3. **Create backup**

| Engine | Output |
|--------|--------|
| PostgreSQL | `db_backup_YYYYMMDD_HHMMSS.dump` in `DATA_DIR/backups/database/` (`pg_dump -Fc`; client must be on `PATH` — included in the web Docker image) |
| SQLite | Copy of `db.sqlite3` (+ WAL/SHM when present) |

Same code path as `utils/backup_database.py`, not the full `backup_mcc` job.

**Verify PostgreSQL (container):**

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

Expect HTTP 200, `success: true`, `backup_path` ending in `.dump`, non-zero size.

## Docker architecture (summary)

| Component | Where | Role |
|-----------|--------|------|
| Job `backup_mcc` / `run_backup_mcc` | Web container | `pg_dump` → `/data/var/mcc/backups/database/` (`--local-only`) |
| Admin **Create backup** | Web container | Same path, ad hoc |
| `backup_mcc.sh --remote-only` | Host user **mccweb** (cron) | rsync recent DB archives + media over SSH |
| `MccBackupConfig` | DB → `/data/var/mcc/backup_mcc.conf` | Remote target for host sync |

Setting: `MCC_BACKUP_CONTAINER_LOCAL_ONLY` (default `True`) in `config/settings.py`.

## Troubleshooting (cbm-srv1 / Docker)

| Symptom | Likely cause | Fix |
|--------|----------------|-----|
| Scheduler `backup_mcc` → **exit 1**, “config not found: `/data/appl/mcc/backup_mcc.conf`” | Job still **shell** with a host-only path; the web container only mounts `/data/var/mcc` | Run migration **0025** (`migrate`). Job: type **management command**, command **`run_backup_mcc`**, empty args. Conf: `/data/var/mcc/backup_mcc.conf` from Admin **MCC Backup configuration**. |
| **RequestsDependencyWarning** / DB **RuntimeWarning** on `manage` | Old image (chardet/logger_utils not deployed) | Rebuild image, `web`/`asgi` `--force-recreate`. |
| `SECRET_KEY is insecure` | Full `/data/appl/mcc/.env` not mounted or missing `SECRET_KEY` | Mount `.env` in Compose, set `MCC_APP_DIR=/data/appl/mcc`. |
| GUI **Create backup** fails | `pg_dump` or write permission on `backups/database/` | Read job stderr / JSON error (includes `pg_dump` message). Container UID must write under `DATA_DIR`. |
| `run_backup_mcc` OK but SSH **WARN** | Remote backup host unreachable from container | Local `.dump` should still exist under `backups/database/`. |

**Quick check on the server:**

```bash
cd /data/appl/mcc/mcc-web
./scripts/mcc-docker.sh manage migrate --noinput
./scripts/mcc-docker.sh manage run_backup_mcc
ls -la /data/var/mcc/backups/database/db_backup_*.dump | tail -3
```

## Before restore

1. **Stop app workers** (no writes): `mcc-docker.sh stop` (web/asgi) or `mcc-web.sh stop`.
2. Verify backup file (size, suffix, timestamp).
3. `restore_database.py` creates a **safety backup** of the current DB first (unless `--skip-safety-backup`).

## Restore (recommended: `restore_database.py`)

Dry-run:

```bash
python utils/restore_database.py \
  --project-dir /data/appl/mcc/mcc-web \
  --backup /data/var/mcc/backups/database/db_backup_….dump \
  --dry-run
```

Apply (requires `--yes`):

```bash
python utils/restore_database.py \
  --backup /path/to/db_backup_….dump \
  --yes
```

Engine and backup type must match (SQLite ↔ `.sqlite3`, PostgreSQL ↔ `.dump` or `.sql.gz`).

For Docker PostgreSQL (`POSTGRES_HOST=postgres`), use a **one-off** web container (`compose run`), not `docker exec` on a stopped web:

```bash
./scripts/mcc-docker.sh stop
./scripts/mcc-docker.sh restore-db --backup /data/var/mcc/backups/database/….dump --yes
./scripts/mcc-docker.sh start
```

`docker exec` only works while **web is running**, which is usually wrong for restore (Gunicorn holds DB connections).

## Manual restore (emergency)

**SQLite:** copy backup over `DATA_DIR/db/db.sqlite3`, optional WAL/SHM sidecars.

**PostgreSQL:**

```bash
pg_restore --clean --if-exists --no-owner --no-acl -h … -U … -d mcc backup.dump
```

## After restore

Restart web/asgi, smoke-test Admin, sync Luanti passwords if needed (`provision_all_luanti_passwords`).

## Tests

```bash
DB_ENGINE=sqlite pytest utils/tests/test_restore_database.py -q
DB_ENGINE=postgresql pytest utils/tests/test_restore_database.py -q  # when Postgres is up
```

See also `utils/backup_database.py` and `utils/restore_database.py`.