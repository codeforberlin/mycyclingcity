#!/usr/bin/env bash
# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Write /data/appl/mcc/compose.env and slim mcc-web/.env (POSTGRES_* only).
# Never sources the full app .env (SECRET_KEY may contain $).

set -euo pipefail

COMPOSE_DIR="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
APP_ENV="${MCC_APP_ENV_FILE:-/data/appl/mcc/.env}"
COMPOSE_SNIPPET="${MCC_COMPOSE_ENV_FILE:-/data/appl/mcc/compose.env}"
PROJECT_ENV="$COMPOSE_DIR/.env"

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

POSTGRES_PASSWORD="$(dotenv_get "$APP_ENV" POSTGRES_PASSWORD)" || {
  echo "compose_env_refresh: POSTGRES_PASSWORD missing in $APP_ENV" >&2
  exit 1
}
POSTGRES_DB="$(dotenv_get "$APP_ENV" POSTGRES_DB 2>/dev/null || true)"
POSTGRES_USER="$(dotenv_get "$APP_ENV" POSTGRES_USER 2>/dev/null || true)"
POSTGRES_DB="${POSTGRES_DB:-mcc}"
POSTGRES_USER="${POSTGRES_USER:-mcc}"
escaped_pw="${POSTGRES_PASSWORD//\$/\$\$}"

CONTAINER_UID="${MCC_CONTAINER_UID:-$(id -u)}"
CONTAINER_GID="${MCC_CONTAINER_GID:-$(id -g)}"
DOCKER_GID="${MCC_DOCKER_GROUP_GID:-$(getent group docker 2>/dev/null | awk -F: '{print $3}' || echo "$CONTAINER_GID")}"

umask 077
mkdir -p "$(dirname "$COMPOSE_SNIPPET")"
{
  echo "POSTGRES_DB=${POSTGRES_DB}"
  echo "POSTGRES_USER=${POSTGRES_USER}"
  printf 'POSTGRES_PASSWORD=%s\n' "$escaped_pw"
  echo "MCC_CONTAINER_UID=${CONTAINER_UID}"
  echo "MCC_CONTAINER_GID=${CONTAINER_GID}"
  echo "MCC_DOCKER_GROUP_GID=${DOCKER_GID}"
  echo "MCC_LUANTI_HOST_RUN_USER=${MCC_LUANTI_HOST_RUN_USER:-$(id -un)}"
} >"$COMPOSE_SNIPPET"

if [[ -L "$PROJECT_ENV" ]]; then
  rm -f "$PROJECT_ENV"
fi
cp "$COMPOSE_SNIPPET" "$PROJECT_ENV"
echo "compose_env_refresh: wrote $COMPOSE_SNIPPET and $PROJECT_ENV"