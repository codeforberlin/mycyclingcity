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

## Start the development stack

`mcc-web/docker-compose.yml` starts PostgreSQL and Redis. Credentials live in `mcc-web/.env` (`DB_ENGINE=postgresql`). That file is not committed.

```bash
cd mcc-web
docker compose up -d postgres redis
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

**Luanti** does not run inside the Python image: `web` bind-mounts `/data/games/mcc/luanti` and `/data/var/mcc`. Luanti Control in Admin runs `scripts/luanti_server.sh` on the **host** (`MCC_LUANTI_CONTROL_BACKEND=auto` → `compose_host` via Docker chroot). If the socket/CLI is missing or the game dir is absent on the host, start manually: `/data/appl/mcc/mcc-web/scripts/luanti_server.sh start`. Set `MCC_LUANTI_HOST_MCC_WEB` if `/app` is not a recognizable bind mount.

## Data directory

PostgreSQL container data belongs on a local disk, not on an NFS or NAS share. The repository under `/home/roland/nas/...` is not a suitable location. Create the directory when the Compose stack is added, for example `/var/lib/mcc/postgres`.
