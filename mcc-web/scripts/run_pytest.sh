#!/usr/bin/env bash
# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Run pytest against the DEV PostgreSQL test DB (test_mcc).
# Usage: ./scripts/run_pytest.sh [pytest args…]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "$PROJECT_DIR"

VENV_PYTEST="${MCC_VENV:-/data/appl/mcc/venv}/bin/pytest"
if [[ ! -x "$VENV_PYTEST" ]]; then
  VENV_PYTEST="pytest"
fi

compose_interpolation_file() {
  local candidate
  for candidate in \
    "${MCC_COMPOSE_ENV_FILE:-}" \
    "/data/appl/mcc/compose.env" \
    "$PROJECT_DIR/.env"; do
    [[ -n "$candidate" && -f "$candidate" ]] || continue
    if grep -qE '^SECRET_KEY=' "$candidate" 2>/dev/null; then
      continue
    fi
    printf '%s' "$candidate"
    return 0
  done
  return 1
}

load_dotenv_postgres() {
  local env_file=""
  for env_file in \
    "${MCC_DOTENV_PATH:-}" \
    "/data/appl/mcc/.env" \
    "$PROJECT_DIR/.env"; do
    [[ -n "$env_file" && -f "$env_file" ]] || continue
    set -a
    # Only POSTGRES_* / DB_ENGINE — never source the full app .env (SECRET_KEY may contain $).
    # shellcheck source=/dev/null
    source <(grep -E '^(POSTGRES_|DB_ENGINE)' "$env_file" | sed 's/\r$//')
    set +a
    [[ -n "${POSTGRES_PASSWORD:-}" ]] && return 0
  done
}

load_dotenv_postgres

if [[ -z "${POSTGRES_PASSWORD:-}" ]]; then
  echo "run_pytest: POSTGRES_PASSWORD missing (set in /data/appl/mcc/.env or slim mcc-web/.env)." >&2
  exit 1
fi

export DB_ENGINE="${DB_ENGINE:-postgresql}"

if command -v docker >/dev/null 2>&1 && [[ -f "$PROJECT_DIR/docker-compose.yml" ]]; then
  if ! docker compose ps postgres 2>/dev/null | grep -qE 'running|Up'; then
    echo "run_pytest: starting postgres (docker compose)…"
    compose_env="$(compose_interpolation_file)" || {
      echo "run_pytest: no compose.env for docker compose interpolation." >&2
      exit 1
    }
    docker compose --env-file "$compose_env" up -d postgres
    for _ in $(seq 1 30); do
      if docker compose exec -T postgres pg_isready -U "${POSTGRES_USER:-mcc}" -d "${POSTGRES_DB:-mcc}" \
        >/dev/null 2>&1; then
        break
      fi
      sleep 1
    done
  fi
fi

exec "$VENV_PYTEST" "$@"