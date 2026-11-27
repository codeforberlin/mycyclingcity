#!/usr/bin/env bash
# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    mcc-docker.sh
# @author  Roland Rutz
# @note    This code was developed with the assistance of AI (LLMs).

# Manage the mcc-web Docker Compose stack (DEV / container deployment).
# Analogous to mcc-web.sh on the host, but for postgres, redis, web, and asgi.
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
STACK_SERVICES="${MCC_DOCKER_STACK_SERVICES:-postgres redis web asgi luanti-host}"
APP_SERVICES="${MCC_DOCKER_APP_SERVICES:-web asgi}"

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

# Docker Compose interpolates ${POSTGRES_PASSWORD} from the shell or COMPOSE_DIR/.env.
# Production keeps secrets in /data/appl/mcc/.env (not copied into versioned mcc-web/).
load_compose_env() {
  local env_file="" candidate

  try_env_file() {
    local path="$1"
    [[ -n "$path" && -f "$path" ]] || return 1
    set -a
    # shellcheck disable=SC1090
    source "$path"
    set +a
    [[ -n "${POSTGRES_PASSWORD:-}" ]] || return 1
    env_file="$path"
    return 0
  }

  if [[ -n "${MCC_DOTENV_PATH:-}" ]]; then
    try_env_file "$MCC_DOTENV_PATH" || true
  fi
  if [[ -z "$env_file" ]]; then
    try_env_file "$COMPOSE_DIR/.env" || true
  fi
  if [[ -z "$env_file" ]]; then
    try_env_file "${MCC_APP_ENV_FILE:-/data/appl/mcc/.env}" || true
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
  export MCC_DOTENV_PATH="$env_file"
  export POSTGRES_PASSWORD POSTGRES_DB POSTGRES_USER REDIS_URL DB_ENGINE 2>/dev/null || true
  log_line "INFO" "Using env file $env_file for compose"
}

compose_args() {
    COMPOSE_ARGS=(-f "$COMPOSE_DIR/docker-compose.yml")
    # Production override removes NAS bind-mount and host ports — DEV must not load it by default.
    if [[ "${MCC_DOCKER_PROD_OVERRIDE:-0}" == "1" ]] && [[ -f "$COMPOSE_DIR/docker-compose.prod.yml" ]]; then
        COMPOSE_ARGS+=(-f "$COMPOSE_DIR/docker-compose.prod.yml")
    fi
}

require_compose() {
    load_compose_env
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

compose() {
    compose_args
    (cd "$COMPOSE_DIR" && "$DOCKER_BIN" compose "${COMPOSE_ARGS[@]}" "$@")
}

start() {
    require_compose
    echo -e "${BLUE}Starting Docker stack: $STACK_SERVICES${NC}"
    log_line "INFO" "start stack: $STACK_SERVICES"
    # shellcheck disable=SC2086
    compose up -d $STACK_SERVICES
    echo -e "${GREEN}✓ Stack started${NC}"
    status
}

stop() {
    require_compose
    local target="${1:-app}"
    if [[ "$target" == "all" ]]; then
        echo -e "${BLUE}Stopping all stack services: $STACK_SERVICES${NC}"
        log_line "INFO" "stop all: $STACK_SERVICES"
        # shellcheck disable=SC2086
        compose stop $STACK_SERVICES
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
    # shellcheck disable=SC2086
    compose restart $APP_SERVICES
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
    log_line "WARN" "status: web not running"
    return 1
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
    echo "Usage: $0 {start|stop|restart|reload|status|logs}"
    echo ""
    echo "Commands:"
    echo "  start            Start postgres, redis, web, asgi (MCC_DOCKER_STACK_SERVICES)"
    echo "  stop             Stop web and asgi only (keeps postgres/redis)"
    echo "  stop all         Stop entire stack including postgres and redis"
    echo "  restart          Restart web and asgi"
    echo "  reload           SIGHUP to Gunicorn in web container"
    echo "  status           docker compose ps"
    echo "  logs [SERVICE]   Last lines (default: web)"
    echo "  logs -f [SERVICE]  Follow logs"
    echo ""
    echo "Environment:"
    echo "  MCC_DOCKER_BIN              docker binary (default: docker)"
    echo "  MCC_DOCKER_COMPOSE_DIR      directory with docker-compose.yml"
    echo "  MCC_DOCKER_STACK_SERVICES   services for 'start' (default: postgres redis web asgi)"
    echo "  MCC_DOCKER_APP_SERVICES     services for stop/restart (default: web asgi)"
    echo "  MCC_DOCKER_PROD_OVERRIDE=1  also load docker-compose.prod.yml (no DEV bind-mount)"
    echo "  MCC_DOTENV_PATH             .env for containers (default: mcc-web/.env or /data/appl/mcc/.env)"
    echo ""
    echo "Examples:"
    echo "  $0 start"
    echo "  $0 restart"
    echo "  $0 logs -f asgi"
}

case "${1:-}" in
    start)
        start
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
    *)
        usage
        exit 1
        ;;
esac