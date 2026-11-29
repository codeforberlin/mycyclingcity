#!/bin/bash
#
# Installiert den MCC Scheduler-Cron (einziger OS-Tick für alle ScheduledJob-Einträge).
# Optional: entfernt alte Einzel-Cron-Einträge für mcc_worker / backup_*.sh
#
# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

LOG_FILE="${LOG_FILE:-/data/var/mcc/logs/mcc_scheduler.log}"
REMOVE_LEGACY="${REMOVE_LEGACY:-1}"

# Default: same on DEV (chopin) and PROD (cbm-srv1) — scheduler uses Postgres inside the web container.
DOCKER_CMD="${MCC_SCHEDULER_DOCKER_CMD:-./scripts/mcc-docker.sh manage run_scheduler}"
VENV_PYTHON="${VENV_PYTHON:-/data/appl/mcc/venv/bin/python}"

if [[ "${MCC_SCHEDULER_USE_HOST_VENV:-0}" == "1" ]]; then
    if [[ ! -x "${VENV_PYTHON}" ]] && [[ -x "${PROJECT_DIR}/venv/bin/python" ]]; then
        VENV_PYTHON="${PROJECT_DIR}/venv/bin/python"
    fi
    if [[ ! -x "${VENV_PYTHON}" ]]; then
        echo "Fehler: Python nicht gefunden (${VENV_PYTHON})"
        exit 1
    fi
    RUN_CMD="${VENV_PYTHON} manage.py run_scheduler"
else
    if [[ ! -x "${PROJECT_DIR}/scripts/mcc-docker.sh" ]]; then
        echo "Fehler: ${PROJECT_DIR}/scripts/mcc-docker.sh fehlt"
        exit 1
    fi
    RUN_CMD="${DOCKER_CMD}"
fi

mkdir -p "$(dirname "${LOG_FILE}")"

CRON_ENTRY="* * * * * cd ${PROJECT_DIR} && ${RUN_CMD} >> ${LOG_FILE} 2>&1"

CURRENT="$(crontab -l 2>/dev/null || true)"

if [[ "${REMOVE_LEGACY}" == "1" ]]; then
    CURRENT="$(printf '%s\n' "${CURRENT}" \
        | grep -vF 'manage.py mcc_worker' \
        | grep -vF 'backup_mcc.sh' \
        | grep -vF 'backup_minecraft_world.sh' \
        | grep -vF 'manage.py run_scheduler' \
        | grep -vF 'mcc-docker.sh manage run_scheduler' \
        || true)"
else
    CURRENT="$(printf '%s\n' "${CURRENT}" \
        | grep -vF 'manage.py run_scheduler' \
        | grep -vF 'mcc-docker.sh manage run_scheduler' \
        || true)"
fi

{
    printf '%s\n' "${CURRENT}"
    echo "${CRON_ENTRY}"
} | sed '/^$/d' | awk '!seen[$0]++' | crontab -

echo "Scheduler-Cron installiert:"
echo "  ${CRON_ENTRY}"
echo ""
echo "Jobs: Django Admin → Geplante Jobs. Cron-User braucht Docker (z. B. mccweb auf cbm-srv1)."
echo "Legacy-Einträge entfernt: REMOVE_LEGACY=${REMOVE_LEGACY}"
echo ""
echo "Aktuelle crontab (Auszug):"
crontab -l | grep -E 'run_scheduler|mcc-docker|mcc_worker|backup_' || crontab -l