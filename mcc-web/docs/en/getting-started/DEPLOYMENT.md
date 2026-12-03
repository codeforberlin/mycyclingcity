# Deployment Guide

This guide explains how to create a deployment archive and deploy the MCC-Web application to production.

## Overview

The deployment process consists of two main steps:

1. **Create Deployment Archive**: Package all necessary files into a tar.gz archive
2. **Deploy to Production**: Initialize or update the production system

## Step 1: Create Deployment Archive

Use `utils/create_deployment_archive.py` to create a deployment package.

### Usage

```bash
# Basic usage (creates archive in project root)
python utils/create_deployment_archive.py

# Specify output directory
python utils/create_deployment_archive.py -o /path/to/output

# Or run directly
./utils/create_deployment_archive.py
```

### What's Included

The archive contains:
- All Python source files
- Templates
- Static file sources (not `staticfiles/` - will be generated on server)
- Database migrations
- Translation files (`.po` files)
- `requirements.txt`
- `manage.py`
- Configuration files
- README and documentation

### What's Excluded

The archive automatically excludes:
- `__pycache__/` directories
- `staticfiles/` (generated on server)
- `media/` (user-generated content)
- Database files (`data/db.sqlite3*`)
- Virtual environments
- IDE files
- Test files and coverage reports
- Git repository

**Note:** Compiled translation files (`.mo`) in the `locale/` directory are **included**, as they are compiled in development and deployed to production.

### Archive Naming

Archives are named: `mcc-web-deployment-{version}-{timestamp}.tar.gz`

The version is determined from:
1. `version.txt` file (if exists)
2. Git tag/describe (fallback)
3. "dev" (if neither available)

### Generating version.txt

You can generate `version.txt` automatically using:

```bash
# Auto-detect from git
python utils/generate_version.py
# Or using make
make version

# Set specific version
python utils/generate_version.py --version 1.2.3

# Use current git tag (if HEAD is on a tag)
python utils/generate_version.py --tag

# Remove version.txt (fallback to git describe)
python utils/generate_version.py --clean
# Or using make
make version-clean
```

## Step 2: Deploy to Production

Use `utils/deploy_production.py` to deploy the application on the production server.

### Prerequisites

1. **Create data directories in `/data/var/mcc`:**
   
   **Production:**
   The following directories must be created in `/data/var/mcc`:
   ```bash
   # Create base directory
   mkdir -p /data/var/mcc
   
   # Create subdirectories
   mkdir -p /data/var/mcc/db          # Database
   mkdir -p /data/var/mcc/logs      # Log files
   mkdir -p /data/var/mcc/tmp        # Temporary files (PID files)
   mkdir -p /data/var/mcc/staticfiles # Static files
   mkdir -p /data/var/mcc/media     # Media files (uploaded content)
   mkdir -p /data/var/mcc/backups   # Database backups
   ```
   
   **Note:** The directories are created with the configured user account that starts the application.

2. Extract the deployment archive on the production server

3. Set up Python virtual environment:
   
   **Production:**
   The virtual environment is located outside the software in `/data/appl/mcc/venv`:
   ```bash
   # If not already present, create:
   python3 -m venv /data/appl/mcc/venv
   source /data/appl/mcc/venv/bin/activate
   ```
   
   **Development:**
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   ```
4. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```

### Usage

```bash
# Full deployment (recommended)
python utils/deploy_production.py

# Skip backup (not recommended for production)
python utils/deploy_production.py --skip-backup

# Clear static files before collecting
python utils/deploy_production.py --clear-static

# Skip static file collection (if already done)
python utils/deploy_production.py --skip-static

# Skip translation compilation
python utils/deploy_production.py --skip-compilemessages
```

### What the Script Does

The deployment script performs the following steps in order:

1. **Python dependencies**: `pip install -r requirements.txt` (host venv)
2. **Django environment check**
3. **Docker infrastructure**: `mcc-docker.sh start` for **postgres** and **redis** (when `docker-compose.yml` is present)
4. **Database backup** (PostgreSQL `pg_dump` or SQLite file, depending on config)
5. **Migrations** including `setup_luanti_preset_groups`
6. **Static files** (`collectstatic`)
7. **Media directories**
8. **Translations** (`compilemessages`, optional)
9. **Luanti mod sync**
10. **Luanti game-directory symlinks**
11. **Docker application**: full stack `start` and **restart** of **web**/**asgi**
12. **Luanti game server**: `luanti_server.sh restart`
13. **Validation**

### Safety Features

- **Automatic Backup**: Database is backed up before any migration
- **Error Handling**: Script stops on critical errors
- **Validation**: Checks are performed after deployment
- **User Confirmation**: Prompts for confirmation if backup fails

### Command Line Options

| Option | Description |
|--------|-------------|
| `--project-dir DIR` | Project root directory (default: current directory) |
| `--skip-backup` | Skip database backup (not recommended) |
| `--skip-static` | Skip static file collection |
| `--skip-compilemessages` | Skip translation compilation |
| `--clear-static` | Clear existing static files before collecting |
| `--fake-initial` | Mark initial migrations as applied without running |
| `--skip-docker` | Skip Docker steps (host only; then run `mcc-web.sh restart` manually) |
| `--docker-build` | Run `mcc-docker.sh build` before start (prod without bind-mount) |
| `--skip-luanti-mods` | Skip mod sync and symlinks |
| `--skip-luanti-server-restart` | Skip `luanti_server.sh restart` |

## Complete Deployment Workflow

### On Development Machine

```bash
# 1. Create deployment archive
python utils/create_deployment_archive.py

# 2. Transfer archive to production server
scp mcc-web-deployment-*.tar.gz user@production-server:/tmp/
```

### On Production Server

```bash
# 1. Navigate to base directory
cd /data/appl/mcc

# 2. Extract archive (creates a directory like mcc-web-1.2.3)
tar xzf /tmp/mcc-web-deployment-*.tar.gz

# 3. Create symbolic link so mcc-web points to the current version
# (Remove old link if it exists)
rm -f mcc-web
ln -s mcc-web-* mcc-web

# 4. Navigate to application directory
cd mcc-web

# 5. Run deployment script (venv Python; required after every release unpack)
# From 1.8.x: pip install, Docker postgres/redis, migrate, static, Luanti mod sync,
# mcc-docker.sh start/restart (web/asgi), luanti_server.sh restart
cd /data/appl/mcc/mcc-web
/data/appl/mcc/venv/bin/python utils/deploy_production.py

# Production without code bind-mount (e.g. cbm-srv1): rebuild images
# /data/appl/mcc/venv/bin/python utils/deploy_production.py --docker-build

# Host Gunicorn only (no Docker):
# /data/appl/mcc/venv/bin/python utils/deploy_production.py --skip-docker
# ./scripts/mcc-web.sh restart
```

### Luanti mods

| Location | Content |
|----------|---------|
| NAS dev (Git) | `mcc-web/luanti_mod/` — Cursor development |
| PROD | **`/data/appl/mcc/mcc-web/luanti_mod/`** — mod files (rsync on deploy) |
| Luanti | **`/data/games/mcc/luanti/games/mycyclingcity/mods/`** — `mcc_*` **copies** on prod (default) or symlinks → `…/mcc-web/luanti_mod/mcc_*` on DEV |

`deploy_production.py` runs `sync_luanti_mod.sh` then `link_luanti_mods.sh` (`MCC_LUANTI_MODS_DEPLOY_MODE=copy` when `/data/games/mcc/luanti` exists). `luanti_server.sh` refreshes game mods on start.

Override source: `MCC_LUANTI_MODS_SYNC_SRC=/path/to/nas/.../luanti_mod`

Manual:

```bash
MCC_WEB_DIR=/data/appl/mcc/mcc-web /data/appl/mcc/mcc-web/scripts/sync_luanti_mod.sh
MCC_WEB_DIR=/data/appl/mcc/mcc-web /data/appl/mcc/mcc-web/scripts/link_luanti_mods.sh
```

## One-time SQLite → PostgreSQL cutover

For the **one-time** database switch (not regular releases), use the dedicated management command. It applies these fixes automatically:

- Group permissions on removed model `api.event` are remapped to `eventboard.event`
- Historical content types for old admin log rows (`api.event`, `mgmt.applicationlog`, `game.session`)
- `django_session` rows are copied from SQLite (not part of `dumpdata`)
- PostgreSQL foreign keys are deferred during `loaddata`; model signals are muted

**venv (once after upgrading to 1.8.x):**

```bash
/data/appl/mcc/venv/bin/pip install -r /data/appl/mcc/mcc-web/requirements.txt
```

(`deploy_production.py` runs this by default from 1.8.0. PostgreSQL needs `psycopg[binary]`, `channels-redis`, etc.)

**Prepare (does not drop PostgreSQL):**

```bash
cd /data/appl/mcc/mcc-web
source /data/appl/mcc/venv/bin/activate
# If psycopg is not installed yet: DB_ENGINE=sqlite python manage.py import_sqlite_to_postgres --prepare-only
export DB_ENGINE=postgresql
python manage.py import_sqlite_to_postgres --prepare-only
```

**Cutover (stop Gunicorn first; Postgres and Redis must be running):**

```bash
/data/appl/mcc/mcc-web/scripts/mcc-web.sh stop
python manage.py import_sqlite_to_postgres --confirm
/data/appl/mcc/mcc-web/scripts/mcc-web.sh restart
```

A copy of the SQLite file is stored under `DATA_DIR/backups/migration/` before import. The cleaned JSON is written as `mcc-import.json`. Regular deployments still use `utils/deploy_production.py` with `manage.py migrate` only — **no** full data reload.

## Important Notes

### Database Backups

- Backups are stored in `backups/` directory in the project root
- Keep multiple backups for rollback capability
- Consider implementing automated backup rotation

### Static Files

- Static files **must** be collected on the production server
- The `staticfiles/` directory is served by Apache, not Django
- Use `--clear-static` if you want to remove old static files

### Media Files

- The `media/` directory contains user-uploaded content
- **Never** overwrite `media/` during deployment
- Ensure proper backup of media files separately

### Environment Variables

**Production:**
The `.env` file is located outside the software in `/data/appl/mcc/.env`

**Development:**
The `.env` file can be in the project directory (`mcc-web/.env`) or individually configured.

Make sure these environment variables are set (via `.env` file or system):

- `SECRET_KEY`: Django secret key
- `DEBUG`: Set to `False` for production
- `ALLOWED_HOSTS`: Comma-separated list of allowed hosts
- `CSRF_TRUSTED_ORIGINS`: HTTPS origins for CSRF protection
- Other application-specific variables (see `config/settings.py`)

**Note:** In development environments, paths can be individual, as the application finds all information relative to the project directory.

### Permissions

Ensure proper file permissions:
- Application files: readable by the configured user (the user that runs the application)
- `media/` directory: writable by the configured user
- Database file: readable/writable by the configured user

**Note:** The user is configured by the administrator and starts the application. The user `mcc` is not mandatory.

## Troubleshooting

### Migration Fails

- Check database backup was created
- Verify database file permissions
- Check Django logs for specific error messages
- Consider restoring from backup if needed

### Static Files Not Updating

- Use `--clear-static` flag to force refresh
- Check `STATIC_ROOT` setting in `config/settings.py`
- Verify Apache configuration points to correct `staticfiles/` directory

### Translation Issues

- Ensure `.po` files are included in archive
- Run `compilemessages` manually if needed: `python manage.py compilemessages`
- Check `LOCALE_PATHS` setting

## Rollback Procedure

If deployment fails or issues are discovered:

1. **Stop the application server**
2. **Restore database from backup**:
   ```bash
   cp backups/db_backup_YYYYMMDD_HHMMSS.sqlite3 data/db.sqlite3
   ```
3. **Restore previous code version** (if needed)
4. **Start application server**

## Additional Resources

- Django Deployment Checklist: https://docs.djangoproject.com/en/stable/howto/deployment/checklist/
- Project README: See `README` file for additional setup information
