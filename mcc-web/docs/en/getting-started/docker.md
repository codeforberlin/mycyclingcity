# Install Docker and Compose

This guide installs Docker Engine and the Compose plugin on Debian. PostgreSQL and Redis are not installed as OS packages. They run later as containers.

Applies to the development machine (Debian 13, codename from `/etc/os-release`). Production uses the same packages.

## Requirements

- Debian with `sudo` for the current user
- Access to `https://download.docker.com` during installation

Do not also install Debian's `docker.io` packages or the obsolete Python program `docker-compose`. Compose v2 ships as `docker-compose-plugin` and is invoked as `docker compose`.

## 1. Remove old Docker packages

```bash
sudo apt-get update
sudo apt-get remove -y docker.io docker-compose docker-doc podman-docker containerd runc 2>/dev/null || true
```

## 2. Add the Docker repository

```bash
sudo apt-get install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc

echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

sudo apt-get update
```

## 3. Install the engine and Compose

```bash
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

## 4. Add the user to the docker group

```bash
sudo usermod -aG docker "$USER"
```

Group membership applies on the next login. Log in again, or run `newgrp docker`.

## 5. Verify

```bash
docker version
docker compose version
docker run --rm hello-world
```

`docker compose version` prints the plugin version. The command is `docker compose` with a space, not `docker-compose`.

## Compose first-time setup (DEV and production)

Use this order on a **new** host or the first stack start. `import_sqlite_to_postgres` does **not** start Postgres — run the stack (at least `postgres` and `redis`) before `--confirm`. See [DEPLOYMENT.md](DEPLOYMENT.md#one-time-sqlite--postgresql-cutover).

1. Install Docker (sections 1–5 above).
2. Deploy code to `/data/appl/mcc/mcc-web`.
3. Create **`.env`** — **`POSTGRES_PASSWORD` is required** before `mcc-docker.sh start`.
4. `pip install -r requirements.txt` in `/data/appl/mcc/venv` (or `deploy_production.py` from 1.8.0).
5. `docker compose build`
6. `./scripts/mcc-docker.sh start`
7. Optional: SQLite→PostgreSQL import, then set `DB_ENGINE=postgresql`.

**`.env` location:** production `/data/appl/mcc/.env`; DEV `/data/appl/mcc/.env` (mounted into containers). Compose interpolates only `/data/appl/mcc/compose.env` (`POSTGRES_*`, UID). Do not pass the full app `.env` to `docker compose --env-file`.

**Generate `POSTGRES_PASSWORD`** (before the first stack start / before volume `mcc_pg_data` is created):

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
# or: openssl rand -base64 32
```

Paste into `/data/appl/mcc/.env` as `POSTGRES_PASSWORD=…` (no quotes). Do not change casually after Postgres has initialized the volume.

**Required for Compose:** `POSTGRES_PASSWORD` (same value for the Postgres container and Django). **After cutover:** `DB_ENGINE=postgresql`, `REDIS_URL` on the host. **Inside `web`/`asgi`:** Compose sets `POSTGRES_HOST=postgres`, `REDIS_URL=redis://redis:6379/0`.

**Production override:** `MCC_DOCKER_PROD_OVERRIDE=1` loads `docker-compose.prod.yml` (no dev bind-mount, no Postgres/Redis host ports). On **cbm-srv1** this is required when **host PostgreSQL already listens on `127.0.0.1:5432`** for other apps: MCC runs a **separate** Postgres in Docker (`mcc_pg_data` volume), not on the host port. Run the stack as **`mccweb`**. Use `./scripts/mcc-docker.sh manage …` (wraps `compose run` with `compose.env` + prod override) — not bare `docker compose` without `--env-file /data/appl/mcc/compose.env`. Do not point host `POSTGRES_HOST=127.0.0.1` at the host server (wrong instance). `mcc-docker.sh` enables the prod override automatically on hostname `cbm-srv1`.

Plain `docker compose build` does **not** read `/data/appl/mcc/.env` — use:

```bash
cd /data/appl/mcc/mcc-web
/data/appl/mcc/venv/bin/pip install -r requirements.txt
./scripts/mcc-docker.sh build
# or: docker compose --env-file /data/appl/mcc/compose.env build
./scripts/mcc-docker.sh start
```

## Start the development stack

`mcc-web/docker-compose.yml` starts PostgreSQL and Redis. App secrets live in `/data/appl/mcc/.env` (mounted into the containers). Compose interpolates only `/data/appl/mcc/compose.env`. The slim `mcc-web/.env` is a Compose-safe copy of `POSTGRES_*` for host tools; it is not committed.

```bash
cd mcc-web
docker compose --env-file /data/appl/mcc/compose.env up -d postgres redis
```

Django on the host uses `127.0.0.1:5432`. Inside Compose the host name is `postgres`.

Start the stack with the helper script (same role as `mcc-web.sh` on the host):

```bash
chmod +x scripts/mcc-docker.sh
./scripts/mcc-docker.sh start
./scripts/mcc-docker.sh status
./scripts/mcc-docker.sh restart
./scripts/mcc-docker.sh stop          # web + asgi only
./scripts/mcc-docker.sh stop all      # including postgres + redis
```

Or use Compose directly:

```bash
docker compose up -d web asgi
```

On DEV run **Docker only**: do not start host Gunicorn via `/data/appl/mcc/mcc-web/scripts/mcc-web.sh` in parallel (same port 8001). Use `./scripts/mcc-docker.sh start`. `mcc-docker.sh` loads `docker-compose.prod.yml` only when `MCC_DOCKER_PROD_OVERRIDE=1`.

Admin **Server Control** auto-detects Gunicorn in a container (`MCC_SERVER_CONTROL_BACKEND=auto`) and runs `docker compose restart web asgi` instead of `mcc-web.sh` (which would kill PID 1 inside the container). The `web` service mounts the Docker socket and host CLI for that. After changing `docker-compose.yml`, recreate once: `docker compose up -d --force-recreate web`.

One `docker-compose.yml`; production adds `docker-compose.prod.yml` (`MCC_DOCKER_PROD_OVERRIDE=1`). On **cbm-srv1**, `mcc-docker.sh` sets `MCC_CONTAINER_UID`/`GID` to system user **`mccweb`** by default (even when Compose was started with `sudo`). Logs and PID files under `/data/var/mcc/` then match the on-disk owner. Override only if needed: `MCC_CONTAINER_UID` in the environment or `MCC_CONTAINER_RUN_AS=otheruser`.

**One-time fix** after a root-started stack (restart loop, log files `root:root`):

```bash
sudo chown -R mccweb:mccweb /data/var/mcc/logs /data/var/mcc/tmp
cd /data/appl/mcc/mcc-web && ./scripts/mcc-docker.sh restart
```

**Luanti** does not run inside the Python image: `web` bind-mounts `/data/games/mcc/luanti` and `/data/var/mcc`. Luanti Control in Admin runs `scripts/luanti_server.sh` on the **host** (`MCC_LUANTI_CONTROL_BACKEND=auto` → `compose_host` via Docker chroot). If the socket/CLI is missing or the game dir is absent on the host, start manually: `/data/appl/mcc/mcc-web/scripts/luanti_server.sh start`. Set `MCC_LUANTI_HOST_MCC_WEB` if `/app` is not a recognizable bind mount.

## Scheduled jobs and MCC backup

Install the single OS cron tick: `./scripts/install_scheduler_cron.sh` (runs `mcc-docker.sh manage run_scheduler` every minute).

Job **`backup_mcc`** (`run_backup_mcc`) runs **inside the web container** and creates **local** DB archives only (`backup_mcc.sh --local-only`). **No SSH/rsync in the container.** On production, add a **host cron as mccweb**:

```bash
30 22 * * * /data/appl/mcc/mcc-web/scripts/backup_mcc.sh --remote-only /data/var/mcc/backup_mcc.conf >> /data/var/mcc/logs/backup_remote_cron.log 2>&1
```

See [database_backup_restore.md](../admin/database_backup_restore.md).

## Data directory

PostgreSQL container data belongs on a local disk, not on an NFS or NAS share. The repository under `/home/roland/nas/...` is not a suitable location. Create the directory when the Compose stack is added, for example `/var/lib/mcc/postgres`.
