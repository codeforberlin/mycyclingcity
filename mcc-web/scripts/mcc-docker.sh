#!/usr/bin/env bash
# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    mcc-docker.sh
# @author  Roland Rutz
# @note    This code was developed with the assistance of AI (LLMs).

# Manage the mcc-web Docker Compose stack (DEV / container deployment).
# Analogous to mcc-web.sh on the host: postgres, redis, MQTT, web, asgi, luanti-host sidecar.
#
# Usage: ./mcc-docker.sh {start|stop|restart|reload|status|logs}

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

DOCKER_BIN="${MCC_DOCKER_BIN:-docker}"
COMPOSE_DIR="${MCC_DOCKER_COMPOSE_DIR:-$PROJECT_DIR}"
LOG_DIR="${MCC_DOCKER_LOG_DIR:-$PROJECT_DIR/data/logs}"
LOG_FILE="$LOG_DIR/mcc-docker.log"

# Space-separated service lists (override via env if needed).
# Luanti companions (ws/motion/arena) are NOT part of the default web stack —
# they start/stop with the Luanti server via `luanti-companions` / luanti_server.sh.
STACK_SERVICES="${MCC_DOCKER_STACK_SERVICES:-postgres redis mosquitto web asgi luanti-host mqtt_ingest}"
APP_SERVICES="${MCC_DOCKER_APP_SERVICES:-web asgi mqtt_ingest}"
LUANTI_COMPANION_SERVICES="${MCC_DOCKER_LUANTI_COMPANION_SERVICES:-luanti_ws_bridge luanti_motion_bridge luanti_arena_race}"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

mkdir -p "$LOG_DIR"

log_line() {
    local level="$1"
    local message="$2"
    echo "$(date '+%Y-%m-%d %H:%M:%S') [${level}] ${message}" >> "$LOG_FILE"
}

# Read KEY=VALUE from a dotenv file without shell expansion (SECRET_KEY may contain $).
dotenv_get() {
  local file="$1" key="$2"
  local raw
  [[ -f "$file" ]] || return 1
  raw="$(grep -E "^[[:space:]]*${key}=" "$file" 2>/dev/null | tail -1)" || return 1
  raw="${raw#"${raw%%[![:space:]]*}"}"
  raw="${raw#${key}=}"
  raw="${raw#"${raw%%[![:space:]]*}"}"
  if [[ "$raw" == \"*\" && "$raw" == *\" && ${#raw} -ge 2 ]]; then
    raw="${raw:1:${#raw}-2}"
  elif [[ "$raw" == \'*\' && "$raw" == *\' && ${#raw} -ge 2 ]]; then
    raw="${raw:1:${#raw}-2}"
  fi
  [[ -n "$raw" ]] || return 1
  printf '%s' "$raw"
}

# Docker Compose interpolates ${POSTGRES_PASSWORD} from the shell or COMPOSE_DIR/.env.
# Production keeps secrets in /data/appl/mcc/.env (not copied into versioned mcc-web/).
assert_mcc_docker_not_legacy() {
  if grep -qE 'source[[:space:]]+"\$path"' "$SCRIPT_DIR/mcc-docker.sh" 2>/dev/null; then
    echo -e "${RED}Error: scripts/mcc-docker.sh on this host is outdated (sources .env).${NC}" >&2
    echo "Deploy mcc-web 1.8.x, or run: bash scripts/compose_env_refresh.sh && unset MCC_DOTENV_PATH" >&2
    exit 1
  fi
}

load_compose_env() {
  assert_mcc_docker_not_legacy
  if [[ -x "$SCRIPT_DIR/compose_env_refresh.sh" ]]; then
    bash "$SCRIPT_DIR/compose_env_refresh.sh" "$COMPOSE_DIR" >/dev/null 2>&1 || true
  fi
  local env_file="" candidate

  try_env_file() {
    local path="$1" val
    [[ -n "$path" && -f "$path" ]] || return 1
    val="$(dotenv_get "$path" POSTGRES_PASSWORD)" || return 1
    export POSTGRES_PASSWORD="$val"
    val="$(dotenv_get "$path" POSTGRES_DB 2>/dev/null)" && export POSTGRES_DB="$val" || export POSTGRES_DB="${POSTGRES_DB:-mcc}"
    val="$(dotenv_get "$path" POSTGRES_USER 2>/dev/null)" && export POSTGRES_USER="$val" || export POSTGRES_USER="${POSTGRES_USER:-mcc}"
    val="$(dotenv_get "$path" DB_ENGINE 2>/dev/null)" && export DB_ENGINE="$val" || true
    val="$(dotenv_get "$path" REDIS_URL 2>/dev/null)" && export REDIS_URL="$val" || true
    env_file="$path"
    return 0
  }

  # Prefer full app secrets (dotenv_get only — never source/. SECRET_KEY may contain $).
  # Shell export MCC_DOTENV_PATH=/data/appl/mcc/.env + legacy script used to source it — never read via source.
  if [[ -n "${MCC_DOTENV_PATH:-}" ]] \
      && [[ "${MCC_DOTENV_PATH}" != "${MCC_APP_ENV_FILE:-/data/appl/mcc/.env}" ]]; then
    try_env_file "$MCC_DOTENV_PATH" || true
  fi
  if [[ -z "$env_file" ]]; then
    try_env_file "${MCC_APP_ENV_FILE:-/data/appl/mcc/.env}" || true
  fi
  if [[ -z "$env_file" ]]; then
    try_env_file "$COMPOSE_DIR/.env" || true
  fi
  if [[ -z "$env_file" ]]; then
    local fallbacks=(
      "/home/roland/nas/public/dev/mycyclingcity/mcc-web/.env"
      "/nas/public/dev/mycyclingcity/mcc-web/.env"
    )
    for candidate in "${fallbacks[@]}"; do
      if try_env_file "$candidate"; then
        break
      fi
    done
  fi
  if [[ -z "$env_file" ]]; then
    echo -e "${RED}Error: No .env with POSTGRES_PASSWORD found for Docker Compose.${NC}" >&2
    echo "Use mcc-web/.env, /data/appl/mcc/.env (with POSTGRES_*), or MCC_DOTENV_PATH=..." >&2
    exit 1
  fi
  # Containers: full app .env (mounted at /data/appl/mcc/.env); Compose CLI: slim mcc-web/.env only.
  if [[ -f "${MCC_APP_ENV_FILE:-/data/appl/mcc/.env}" ]] \
      && dotenv_get "${MCC_APP_ENV_FILE:-/data/appl/mcc/.env}" POSTGRES_PASSWORD >/dev/null 2>&1; then
    export MCC_DOTENV_PATH="${MCC_APP_ENV_FILE:-/data/appl/mcc/.env}"
  else
    export MCC_DOTENV_PATH="$env_file"
  fi
  export POSTGRES_PASSWORD POSTGRES_DB POSTGRES_USER REDIS_URL DB_ENGINE 2>/dev/null || true
  log_line "INFO" "App env $env_file; MCC_DOTENV_PATH=${MCC_DOTENV_PATH:-unset}"
  export_container_identity
  refresh_compose_env_file
}

# Compose auto-loads COMPOSE_DIR/.env — must not be the full app file (SECRET_KEY + set -u breaks some wrappers).
env_file_looks_like_full_app() {
  local f="$1"
  [[ -f "$f" ]] || return 1
  grep -qE '^SECRET_KEY=' "$f" 2>/dev/null
}

# Slim env for "docker compose" interpolation only (avoids $ expansion on SECRET_KEY etc. in .env).
refresh_compose_env_file() {
  local dest="${MCC_COMPOSE_ENV_FILE:-/data/appl/mcc/compose.env}"
  [[ -n "${POSTGRES_PASSWORD:-}" ]] || return 0
  local escaped_pw="${POSTGRES_PASSWORD//\$/\$\$}"
  umask 077
  {
    echo "POSTGRES_DB=${POSTGRES_DB:-mcc}"
    echo "POSTGRES_USER=${POSTGRES_USER:-mcc}"
    printf 'POSTGRES_PASSWORD=%s\n' "$escaped_pw"
    echo "MCC_CONTAINER_UID=${MCC_CONTAINER_UID:-$(id -u)}"
    echo "MCC_CONTAINER_GID=${MCC_CONTAINER_GID:-$(id -g)}"
    echo "MCC_DOCKER_GROUP_GID=${MCC_DOCKER_GROUP_GID:-$(getent group docker 2>/dev/null | awk -F: '{print $3}' || id -g)}"
    echo "MCC_LUANTI_HOST_RUN_USER=${MCC_LUANTI_HOST_RUN_USER:-$(id -un)}"
  } >"$dest"
  log_line "INFO" "Wrote compose env snippet $dest (uid=${MCC_CONTAINER_UID:-?})"
  sync_project_compose_dotenv
}

# Gunicorn log files must be writable by web/asgi container user (not root from a stray compose up).
ensure_mcc_data_log_ownership() {
  local uid gid base
  uid="${MCC_CONTAINER_UID:-$(id -u)}"
  gid="${MCC_CONTAINER_GID:-$(id -g)}"
  base="${MCC_DATA_DIR:-/data/var/mcc}"
  mkdir -p "$base/logs" "$base/tmp"
  local path owner
  for path in "$base/logs/gunicorn_access.log" "$base/logs/gunicorn_error.log" "$base/logs/gunicorn_startup.log"; do
    [[ -f "$path" ]] || continue
    owner="$(stat -c '%u' "$path" 2>/dev/null || echo "")"
    if [[ "$owner" == "0" || "$owner" == "root" ]] || [[ "$owner" != "$uid" ]]; then
      if chown "$uid:$gid" "$path" 2>/dev/null; then
        log_line "INFO" "chown $path -> $uid:$gid"
      elif command -v sudo >/dev/null 2>&1 && sudo -n chown "$uid:$gid" "$path" 2>/dev/null; then
        log_line "INFO" "sudo chown $path -> $uid:$gid"
      else
        local bak="${path}.bak-root-$(date +%Y%m%d%H%M%S)"
        if mv "$path" "$bak" 2>/dev/null; then
          log_line "WARN" "moved unreadable root log $path -> $bak"
        else
          echo -e "${YELLOW}Warning: $path owned by uid $owner, not writable as $uid — web may fail to start. Fix: sudo chown $uid:$gid $path${NC}" >&2
          log_line "WARN" "cannot fix ownership for $path (owner=$owner want=$uid)"
        fi
      fi
    fi
  done
}

# Mosquitto passwd/acl must be writable by web (sync_mqtt_broker_acl); docker helpers often leave root ownership.
# Do not recursively chown certs/ (Mosquitto UID 1883); only passwd/acl + parent dir.
ensure_mqtt_credentials_ownership() {
  local uid gid dir owner need_fix=0
  uid="${MCC_CONTAINER_UID:-$(id -u)}"
  gid="${MCC_CONTAINER_GID:-$(id -g)}"
  dir="${MCC_DATA_DIR:-/data/var/mcc}/mosquitto"
  mkdir -p "$dir"
  owner="$(stat -c '%u' "$dir" 2>/dev/null || echo "")"
  [[ "$owner" == "$uid" ]] || need_fix=1
  local f
  for f in "$dir/passwd" "$dir/acl" "$dir/.acl_manifest"; do
    [[ -e "$f" ]] || continue
    owner="$(stat -c '%u' "$f" 2>/dev/null || echo "")"
    [[ "$owner" == "$uid" ]] || need_fix=1
  done
  [[ "$need_fix" == "1" ]] || return 0
  local chown_ok=0
  if chown "$uid:$gid" "$dir" 2>/dev/null; then
    chown_ok=1
  elif command -v sudo >/dev/null 2>&1 && sudo -n chown "$uid:$gid" "$dir" 2>/dev/null; then
    chown_ok=1
  fi
  for f in "$dir/passwd" "$dir/acl" "$dir/.acl_manifest"; do
    [[ -e "$f" ]] || continue
    if chown "$uid:$gid" "$f" 2>/dev/null; then
      :
    elif command -v sudo >/dev/null 2>&1 && sudo -n chown "$uid:$gid" "$f" 2>/dev/null; then
      :
    elif command -v docker >/dev/null 2>&1; then
      docker run --rm -v "$dir:/cred" alpine:3.20 chown "$uid:$gid" "/cred/$(basename "$f")" 2>/dev/null || true
    fi
  done
  if [[ "$chown_ok" == "1" ]]; then
    log_line "INFO" "chown mqtt credentials -> $uid:$gid"
  else
    echo -e "${YELLOW}Warning: $dir not writable as $uid — sync_mqtt_broker_acl may fail. Fix: sudo chown -R $uid:$gid $dir${NC}" >&2
    log_line "WARN" "cannot fix ownership for $dir (want=$uid)"
  fi
}

# MQTTS certs (DEV self-signed / later LE copies). Required before mosquitto starts.
ensure_mqtt_tls_certs() {
  local script gen
  script="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/generate_mqtt_dev_certs.sh"
  if [[ ! -x "$script" ]]; then
    chmod +x "$script" 2>/dev/null || true
  fi
  if [[ ! -f "$script" ]]; then
    echo -e "${YELLOW}Warning: missing $script — Mosquitto MQTTS may fail to start${NC}" >&2
    log_line "WARN" "generate_mqtt_dev_certs.sh missing"
    return 0
  fi
  MCC_DATA_DIR="${MCC_DATA_DIR:-/data/var/mcc}" \
  MCC_CONTAINER_UID="${MCC_CONTAINER_UID:-$(id -u)}" \
  MCC_CONTAINER_GID="${MCC_CONTAINER_GID:-$(id -g)}" \
    "$script" || {
      echo -e "${YELLOW}Warning: MQTT DEV cert generation failed — check openssl / permissions${NC}" >&2
      log_line "WARN" "generate_mqtt_dev_certs failed"
      return 0
    }
  log_line "INFO" "MQTT TLS certs ensured under ${MCC_DATA_DIR:-/data/var/mcc}/mosquitto/certs"
}

# Compose always reads COMPOSE_DIR/.env for interpolation — must not point at full app secrets.
sync_project_compose_dotenv() {
  local snippet="${MCC_COMPOSE_ENV_FILE:-/data/appl/mcc/compose.env}"
  local proj_env="$COMPOSE_DIR/.env"
  [[ -f "$snippet" ]] || return 0
  umask 077
  if [[ -L "$proj_env" ]]; then
    rm -f "$proj_env"
    log_line "INFO" "Removed symlink $proj_env (Compose project .env must stay slim)"
  fi
  if [[ ! -f "$proj_env" ]] || env_file_looks_like_full_app "$proj_env" \
      || ! cmp -s "$snippet" "$proj_env" 2>/dev/null; then
    cp "$snippet" "$proj_env"
    log_line "INFO" "Wrote slim $proj_env for Compose (app secrets: ${MCC_DOTENV_PATH:-/data/appl/mcc/.env})"
  fi
}

# cbm-srv1: no Postgres/Redis host ports (often 5432 taken by a host service).
apply_prod_compose_defaults() {
  if [[ -n "${MCC_DOCKER_PROD_OVERRIDE:-}" ]]; then
    return 0
  fi
  local host_short
  host_short="$(hostname -s 2>/dev/null || hostname 2>/dev/null || true)"
  if [[ "$host_short" == "cbm-srv1" ]] && [[ -f "$COMPOSE_DIR/docker-compose.prod.yml" ]]; then
    export MCC_DOCKER_PROD_OVERRIDE=1
    log_line "INFO" "Auto-enabled MCC_DOCKER_PROD_OVERRIDE=1 (host $host_short)"
  fi
}

# Container UID/GID for web/asgi (bind-mount /data/var/mcc must match file owner on disk).
export_container_identity() {
  if [[ -z "${MCC_CONTAINER_UID:-}" ]]; then
    local host_short prod_user="${MCC_CONTAINER_RUN_AS:-mccweb}"
    host_short="$(hostname -s 2>/dev/null || hostname 2>/dev/null || true)"
    # cbm-srv1: run app containers as mccweb even when compose was started via sudo/root.
    if [[ "$host_short" == "cbm-srv1" ]] && getent passwd "$prod_user" >/dev/null 2>&1; then
      export MCC_CONTAINER_UID="$(id -u "$prod_user")"
      export MCC_CONTAINER_GID="$(id -g "$prod_user")"
      export MCC_LUANTI_HOST_RUN_USER="${MCC_LUANTI_HOST_RUN_USER:-$prod_user}"
      log_line "INFO" "Container UID/GID: $prod_user ($MCC_CONTAINER_UID:$MCC_CONTAINER_GID) on $host_short"
    else
      export MCC_CONTAINER_UID="$(id -u)"
      export MCC_CONTAINER_GID="$(id -g)"
      export MCC_LUANTI_HOST_RUN_USER="${MCC_LUANTI_HOST_RUN_USER:-$(id -un)}"
    fi
  else
    export MCC_CONTAINER_GID="${MCC_CONTAINER_GID:-$(id -g)}"
    export MCC_LUANTI_HOST_RUN_USER="${MCC_LUANTI_HOST_RUN_USER:-$(id -un)}"
  fi
  export MCC_LUANTI_HOST_MCC_WEB="${MCC_LUANTI_HOST_MCC_WEB:-/data/appl/mcc/mcc-web}"
  if [[ -z "${MCC_DOCKER_GROUP_GID:-}" ]]; then
    if getent group docker >/dev/null 2>&1; then
      MCC_DOCKER_GROUP_GID="$(getent group docker | awk -F: '{print $3}')"
    else
      MCC_DOCKER_GROUP_GID="${MCC_CONTAINER_GID}"
    fi
    export MCC_DOCKER_GROUP_GID
  fi
}

compose_args() {
    COMPOSE_ARGS=(-f "$COMPOSE_DIR/docker-compose.yml")
    # Production override removes NAS bind-mount and host ports — DEV must not load it by default.
    if [[ "${MCC_DOCKER_PROD_OVERRIDE:-0}" == "1" ]] && [[ -f "$COMPOSE_DIR/docker-compose.prod.yml" ]]; then
        COMPOSE_ARGS+=(-f "$COMPOSE_DIR/docker-compose.prod.yml")
    fi
    # Isolated DEV-WLAN (10.42.0.1): ESP32/tablet — see scripts/setup_hil_host.sh
    # Auto-enable when AP address is present unless explicitly disabled (MCC_DOCKER_HIL_OVERRIDE=0).
    if [[ -z "${MCC_DOCKER_HIL_OVERRIDE:-}" ]] \
        && command -v ip >/dev/null 2>&1 \
        && ip -4 addr show 2>/dev/null | grep -q 'inet 10\.42\.0\.1/'; then
      export MCC_DOCKER_HIL_OVERRIDE=1
      log_line "INFO" "Auto-enabled MCC_DOCKER_HIL_OVERRIDE=1 (host has 10.42.0.1)"
    fi
    if [[ "${MCC_DOCKER_HIL_OVERRIDE:-0}" == "1" ]] && [[ -f "$COMPOSE_DIR/docker-compose.hil.override.yml" ]]; then
        COMPOSE_ARGS+=(-f "$COMPOSE_DIR/docker-compose.hil.override.yml")
    fi
}

require_compose() {
    load_compose_env
    apply_prod_compose_defaults
    if ! command -v "$DOCKER_BIN" >/dev/null 2>&1; then
        echo -e "${RED}Error: $DOCKER_BIN not found in PATH${NC}" >&2
        log_line "ERROR" "$DOCKER_BIN not found"
        exit 1
    fi
    compose_args
    if ! "$DOCKER_BIN" compose "${COMPOSE_ARGS[@]}" version >/dev/null 2>&1; then
        echo -e "${RED}Error: docker compose plugin not available${NC}" >&2
        log_line "ERROR" "docker compose not available"
        exit 1
    fi
    if [[ ! -f "$COMPOSE_DIR/docker-compose.yml" ]]; then
        echo -e "${RED}Error: docker-compose.yml not found in $COMPOSE_DIR${NC}" >&2
        exit 1
    fi
}

compose_env_file() {
    # Prefer slim compose.env (POSTGRES_* only). Full .env triggers warnings on $ in SECRET_KEY.
    local dest="${MCC_COMPOSE_ENV_FILE:-/data/appl/mcc/compose.env}"
    if [[ -f "$dest" ]]; then
        printf '%s' "$dest"
        return 0
    fi
    if [[ -n "${POSTGRES_PASSWORD:-}" ]]; then
        refresh_compose_env_file
        if [[ -f "$dest" ]]; then
            printf '%s' "$dest"
            return 0
        fi
    fi
  return 1
}

compose() {
    compose_args
    local env_args=()
    local env_file
    if env_file="$(compose_env_file)"; then
        env_args=(--env-file "$env_file")
    fi
    (cd "$COMPOSE_DIR" && "$DOCKER_BIN" compose "${COMPOSE_ARGS[@]}" "${env_args[@]}" "$@")
}

build() {
    require_compose
    echo -e "${BLUE}Building images (web, asgi)${NC}"
    log_line "INFO" "compose build"
    compose build "$@"
    echo -e "${GREEN}✓ Build completed${NC}"
}

warn_if_host_port_blocked() {
    local port="$1" hint="$2"
    if command -v ss >/dev/null 2>&1; then
        if ss -ltn 2>/dev/null | grep -qE ":${port}([^0-9]|$)"; then
            echo -e "${YELLOW}Warning: host port ${port} is already in use. ${hint}${NC}" >&2
        fi
    fi
}

luanti_host_running() {
    local script="$SCRIPT_DIR/luanti_server.sh"
    if [[ ! -f "$script" ]]; then
        return 1
    fi
    bash "$script" status >/dev/null 2>&1
}

enable_luanti_ws_listener_db() {
    local manage="$PROJECT_DIR/manage.py"
    local py=""
    if [[ -x "/data/appl/mcc/venv/bin/python" ]]; then
        py="/data/appl/mcc/venv/bin/python"
    elif [[ -n "${VIRTUAL_ENV:-}" && -x "${VIRTUAL_ENV}/bin/python" ]]; then
        py="${VIRTUAL_ENV}/bin/python"
    elif command -v python3 >/dev/null 2>&1; then
        py="$(command -v python3)"
    fi
    if [[ -z "$py" || ! -f "$manage" ]]; then
        return 0
    fi
    "$py" "$manage" shell -c \
        "from luanti.services.ws_policy import set_ws_listener_enabled; set_ws_listener_enabled(True)" \
        >/dev/null 2>&1 || true
}

stop_legacy_host_ws_bridge() {
    # Prefer Compose WS-Bridge; stop leftover host process to avoid duplicate clients.
    local ws_sh="$SCRIPT_DIR/luanti_ws_bridge.sh"
    if [[ -f "$ws_sh" ]]; then
        bash "$ws_sh" stop >/dev/null 2>&1 || true
    fi
}

luanti_companions() {
    require_compose
    local action="${1:-}"
    case "$action" in
        start)
            echo -e "${BLUE}Starting Luanti companion services: $LUANTI_COMPANION_SERVICES${NC}"
            log_line "INFO" "luanti-companions start: $LUANTI_COMPANION_SERVICES"
            ensure_mcc_data_log_ownership
            ensure_mqtt_credentials_ownership
            enable_luanti_ws_listener_db
            stop_legacy_host_ws_bridge
            # shellcheck disable=SC2086
            compose up -d $LUANTI_COMPANION_SERVICES
            echo -e "${GREEN}✓ Luanti companions started${NC}"
            ;;
        stop)
            echo -e "${BLUE}Stopping Luanti companion services: $LUANTI_COMPANION_SERVICES${NC}"
            log_line "INFO" "luanti-companions stop: $LUANTI_COMPANION_SERVICES"
            stop_legacy_host_ws_bridge
            # shellcheck disable=SC2086
            compose stop $LUANTI_COMPANION_SERVICES || true
            echo -e "${GREEN}✓ Luanti companions stopped${NC}"
            ;;
        restart)
            echo -e "${BLUE}Restarting Luanti companion services: $LUANTI_COMPANION_SERVICES${NC}"
            log_line "INFO" "luanti-companions restart: $LUANTI_COMPANION_SERVICES"
            ensure_mcc_data_log_ownership
            ensure_mqtt_credentials_ownership
            enable_luanti_ws_listener_db
            stop_legacy_host_ws_bridge
            # shellcheck disable=SC2086
            compose up -d $LUANTI_COMPANION_SERVICES
            # shellcheck disable=SC2086
            compose restart $LUANTI_COMPANION_SERVICES
            echo -e "${GREEN}✓ Luanti companions restarted${NC}"
            ;;
        status)
            # shellcheck disable=SC2086
            compose ps $LUANTI_COMPANION_SERVICES
            ;;
        sync)
            # Align companions with current Luanti host process (used after stack start/restart).
            if luanti_host_running; then
                luanti_companions start
            else
                luanti_companions stop
            fi
            ;;
        *)
            echo "Usage: $0 luanti-companions {start|stop|restart|status|sync}" >&2
            return 2
            ;;
    esac
}

start() {
    require_compose
    if [[ "${MCC_DOCKER_PROD_OVERRIDE:-0}" != "1" ]]; then
        warn_if_host_port_blocked 5432 "Use MCC_DOCKER_PROD_OVERRIDE=1 on production (cbm-srv1)."
        warn_if_host_port_blocked 6379 "Use MCC_DOCKER_PROD_OVERRIDE=1 on production (cbm-srv1)."
    fi
    echo -e "${BLUE}Starting Docker stack: $STACK_SERVICES${NC}"
    if [[ "${MCC_DOCKER_PROD_OVERRIDE:-0}" == "1" ]]; then
        echo -e "${BLUE}Using docker-compose.prod.yml (no Postgres/Redis host ports)${NC}"
    fi
    log_line "INFO" "start stack: $STACK_SERVICES"
    ensure_mcc_data_log_ownership
    ensure_mqtt_credentials_ownership
    ensure_mqtt_tls_certs
    # shellcheck disable=SC2086
    compose up -d $STACK_SERVICES
    echo -e "${GREEN}✓ Stack started${NC}"
    # Bring motion/arena workers up only when the Luanti server is already running.
    luanti_companions sync
    # deploy_production.py starts postgres+redis only before migrate; do not fail on missing web
    if [[ " $STACK_SERVICES " == *" web "* ]]; then
        status
    else
        echo -e "${BLUE}Compose project (directory: $COMPOSE_DIR)${NC}"
        compose ps
        echo ""
        echo -e "${GREEN}✓ Started: $STACK_SERVICES (web status check skipped)${NC}"
        log_line "INFO" "start ok (web not in STACK_SERVICES)"
    fi
}

wait_infra() {
    require_compose
    local max_wait="${MCC_DOCKER_INFRA_WAIT_SEC:-120}"
    local deadline=$((SECONDS + max_wait))
    echo -e "${BLUE}Waiting for PostgreSQL (max ${max_wait}s)...${NC}"
    log_line "INFO" "wait_infra start (max ${max_wait}s)"
    while (( SECONDS < deadline )); do
        if compose ps --status running --services postgres 2>/dev/null | grep -qx postgres; then
            if compose exec -T postgres pg_isready -q 2>/dev/null; then
                echo -e "${GREEN}✓ PostgreSQL is ready${NC}"
                log_line "INFO" "postgres ready"
                return 0
            fi
        fi
        sleep 2
    done
    echo -e "${RED}✗ PostgreSQL not ready within ${max_wait}s${NC}" >&2
    log_line "ERROR" "postgres wait timeout"
    return 1
}

stop() {
    require_compose
    local target="${1:-app}"
    if [[ "$target" == "all" ]]; then
        echo -e "${BLUE}Stopping all stack services: $STACK_SERVICES (+ Luanti companions)${NC}"
        log_line "INFO" "stop all: $STACK_SERVICES $LUANTI_COMPANION_SERVICES"
        # shellcheck disable=SC2086
        compose stop $STACK_SERVICES $LUANTI_COMPANION_SERVICES || true
    else
        echo -e "${BLUE}Stopping application containers: $APP_SERVICES${NC}"
        log_line "INFO" "stop app: $APP_SERVICES"
        # shellcheck disable=SC2086
        compose stop $APP_SERVICES
    fi
    echo -e "${GREEN}✓ Stop completed${NC}"
}

restart() {
    require_compose
    echo -e "${BLUE}Restarting: $APP_SERVICES${NC}"
    log_line "INFO" "restart: $APP_SERVICES"
    ensure_mcc_data_log_ownership
    ensure_mqtt_credentials_ownership
    ensure_mqtt_tls_certs
    # Recreate mosquitto so MQTTS cert/conf mounts apply; then restart app services.
    compose up -d mosquitto
    # shellcheck disable=SC2086
    compose restart $APP_SERVICES
    # Redeploy companion code only when Luanti is active (or containers already up).
    if luanti_host_running; then
        luanti_companions restart
    else
        luanti_companions stop
    fi
    echo -e "${GREEN}✓ Restart completed${NC}"
    status
}

reload() {
    require_compose
    echo -e "${BLUE}Reloading Gunicorn in web container (SIGHUP)...${NC}"
    log_line "INFO" "reload web gunicorn"
    if ! compose ps --status running --services web | grep -qx web; then
        echo -e "${YELLOW}web container is not running; starting app services...${NC}"
        # shellcheck disable=SC2086
        compose up -d $APP_SERVICES
        sleep 2
    fi
    compose exec -T web kill -HUP 1
    echo -e "${GREEN}✓ Reload signal sent${NC}"
}

status() {
    require_compose
    echo -e "${BLUE}Compose project (directory: $COMPOSE_DIR)${NC}"
    compose ps
    echo ""
    if compose ps --status running --services web | grep -qx web; then
        echo -e "${GREEN}✓ web (Gunicorn) is running${NC}"
        log_line "INFO" "status: web running"
        return 0
    fi
    echo -e "${RED}✗ web is not running${NC}"
    if compose ps --services web 2>/dev/null | grep -qx web; then
        echo -e "${YELLOW}Hint: docker compose logs web --tail 80${NC}"
        local gunicorn_err="/data/var/mcc/logs/gunicorn_error.log"
        if [[ -f "$gunicorn_err" ]] && [[ "$(stat -c '%U' "$gunicorn_err" 2>/dev/null || true)" == "root" ]]; then
            echo -e "${YELLOW}Hint: $gunicorn_err is owned by root — fix: sudo chown -R mccweb:mccweb /data/var/mcc/logs /data/var/mcc/tmp && ./scripts/mcc-docker.sh restart${NC}"
        fi
    fi
    log_line "WARN" "status: web not running"
    return 1
}

# Prod images have no bind-mount; /app in the image may be unreadable for the caller UID — use root for one-offs.
compose_run_user_args() {
  if [[ "${MCC_DOCKER_PROD_OVERRIDE:-0}" == "1" ]]; then
    echo --user "${MCC_COMPOSE_RUN_USER:-0:0}"
  fi
}

# One-off container (compose run) with compose.env + prod override — do not call bare "docker compose".
run_once() {
    require_compose
    log_line "INFO" "compose run $*"
    compose run "$@"
}

manage() {
    require_compose
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: pass manage.py arguments${NC}" >&2
        echo "Example: $0 manage migrate --noinput" >&2
        exit 1
    fi
    log_line "INFO" "manage.py $*"
    if compose ps --status running --services web 2>/dev/null | grep -qx web; then
        compose exec -T web python manage.py "$@"
        return $?
    fi
    # shellcheck disable=SC2206
    local run_user=( $(compose_run_user_args) )
    compose run --rm --no-deps "${run_user[@]}" web python manage.py "$@"
}

restore_db() {
    require_compose
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: pass arguments for utils/restore_database.py (e.g. --backup PATH --dry-run)${NC}" >&2
        echo "Example: $0 restore-db --backup /data/var/mcc/backups/database/db_backup_….dump --dry-run" >&2
        exit 1
    fi
    if compose ps --status running --services web 2>/dev/null | grep -qx web; then
        echo -e "${YELLOW}Warning: web is still running — stop app first: $0 stop${NC}"
    fi
    if ! compose ps --status running --services postgres 2>/dev/null | grep -qx postgres; then
        echo -e "${RED}Error: postgres is not running (start stack or postgres only)${NC}" >&2
        exit 1
    fi
    echo -e "${BLUE}PostgreSQL restore via one-off web container (compose run --rm)${NC}"
    log_line "INFO" "restore-db: $*"
    # shellcheck disable=SC2206
    local run_user=( $(compose_run_user_args) )
    # --no-deps: do not start web/asgi; postgres/redis must already be up
    compose run --rm --no-deps "${run_user[@]}" web python utils/restore_database.py "$@"
}

logs() {
    require_compose
    local service="${1:-web}"
    local follow="${2:-}"
    if [[ "$follow" == "-f" || "$follow" == "--follow" ]]; then
        compose logs -f --tail=100 "$service"
    else
        compose logs --tail=50 "$service"
    fi
}

usage() {
    echo "Usage: $0 {build|start|stop|restart|reload|status|logs|run|manage|restore-db|luanti-companions}"
    echo ""
    echo "Commands:"
    echo "  build            docker compose build (loads /data/appl/mcc/.env via --env-file)"
    echo "  start            Start full stack incl. MQTT (MCC_DOCKER_STACK_SERVICES)"
    echo "  stop             Stop web and asgi only (keeps postgres/redis)"
    echo "  stop all         Stop entire stack including postgres, redis, Luanti companions"
    echo "  restart          Restart app services; sync Luanti companions to server state"
    echo "  reload           SIGHUP to Gunicorn in web container"
    echo "  status           docker compose ps"
    echo "  logs [SERVICE]   Last lines (default: web)"
    echo "  logs -f [SERVICE]  Follow logs"
    echo "  run ARGS            docker compose run (with compose.env + prod override on cbm-srv1)"
    echo "  manage ARGS         python manage.py in web (exec if running, else compose run --no-deps)"
    echo "  wait-infra          Wait until postgres accepts connections (deploy / cold start)"
    echo "  restore-db ARGS     DB restore (utils/restore_database.py) via compose run — web must be stopped"
    echo "  luanti-companions   start|stop|restart|status|sync  (ws_bridge + motion + arena_race)"
    echo ""
    echo "Environment:"
    echo "  MCC_DOCKER_BIN              docker binary (default: docker)"
    echo "  MCC_DOCKER_COMPOSE_DIR      directory with docker-compose.yml"
    echo "  MCC_DOCKER_STACK_SERVICES   services for 'start' (default: postgres redis mosquitto web asgi luanti-host mqtt_ingest)"
    echo "  MCC_DOCKER_APP_SERVICES     services for stop/restart (default: web asgi mqtt_ingest)"
    echo "  MCC_DOCKER_LUANTI_COMPANION_SERVICES  Luanti-only workers (default: luanti_ws_bridge luanti_motion_bridge luanti_arena_race)"
    echo "  MCC_DOCKER_PROD_OVERRIDE=1  load docker-compose.prod.yml (cbm-srv1: auto if unset)"
    echo "  MCC_DOTENV_PATH             .env for containers (default: mcc-web/.env or /data/appl/mcc/.env)"
    echo ""
    echo "Examples:"
    echo "  $0 start"
    echo "  $0 manage migrate --noinput"
    echo "  $0 restart"
    echo "  $0 luanti-companions sync"
    echo "  $0 logs -f asgi"
}

case "${1:-}" in
    build)
        shift || true
        build "$@"
        ;;
    start)
        start
        ;;
    wait-infra)
        wait_infra
        ;;
    stop)
        if [[ "${2:-}" == "all" ]]; then
            stop all
        else
            stop app
        fi
        ;;
    restart)
        restart
        ;;
    reload)
        reload
        ;;
    status)
        status
        ;;
    logs)
        shift || true
        if [[ "${1:-}" == "-f" || "${1:-}" == "--follow" ]]; then
            follow_flag="-f"
            shift
            logs "${1:-web}" "$follow_flag"
        else
            logs "${1:-web}"
        fi
        ;;
    run)
        shift
        run_once "$@"
        ;;
    manage)
        shift
        manage "$@"
        ;;
    restore-db)
        shift
        restore_db "$@"
        ;;
    luanti-companions)
        shift || true
        luanti_companions "${1:-}"
        ;;
    *)
        usage
        exit 1
        ;;
esac