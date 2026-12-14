#!/bin/bash
# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Redis motion fan-out → Luanti MOTION_TICK (manage.py run_luanti_motion_bridge).
# Usage: ./luanti_motion_bridge.sh {start|stop|restart|status}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd -P)"

if [ -n "${MCC_DATA_DIR:-}" ]; then
    TMP_DIR="$MCC_DATA_DIR/tmp"
    LOG_DIR="$MCC_DATA_DIR/logs"
elif [[ "$PROJECT_DIR" == *"/data/appl/mcc"* ]]; then
    TMP_DIR="/data/var/mcc/tmp"
    LOG_DIR="/data/var/mcc/logs"
else
    TMP_DIR="$PROJECT_DIR/data/tmp"
    LOG_DIR="$PROJECT_DIR/data/logs"
fi

if [[ "$PROJECT_DIR" == *"/data/appl/mcc"* ]]; then
    VENV_DIR="/data/appl/mcc/venv"
    ENV_FILE="/data/appl/mcc/.env"
else
    VENV_DIR="${VENV_DIR:-$PROJECT_DIR/venv}"
    ENV_FILE="$PROJECT_DIR/.env"
fi

PYTHON_BIN="$VENV_DIR/bin/python"
PIDFILE="$TMP_DIR/luanti_motion_bridge.pid"
LOG_FILE="$LOG_DIR/luanti-motion-bridge.log"

mkdir -p "$TMP_DIR" "$LOG_DIR"

get_pid() {
    if [ -f "$PIDFILE" ]; then
        cat "$PIDFILE"
    fi
}

is_running() {
    PID=$(get_pid)
    if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
        return 0
    fi
    return 1
}

start() {
    if [ ! -x "$PYTHON_BIN" ]; then
        PYTHON_BIN="$(command -v python3 || command -v python || true)"
    fi
    if [ -z "$PYTHON_BIN" ] || [ ! -x "$PYTHON_BIN" ]; then
        echo "Python not found (tried venv and PATH)"
        exit 1
    fi
    if is_running; then
        echo "luanti_motion_bridge already running (PID: $(get_pid))"
        exit 1
    fi
    cd "$PROJECT_DIR" || exit 1
    export DJANGO_SETTINGS_MODULE=config.settings
    if [ -f "$ENV_FILE" ]; then
        set -a
        # shellcheck disable=SC1090
        source <(grep -E '^(REDIS_|DB_|POSTGRES_|LUANTI_MOTION_)' "$ENV_FILE" | sed 's/\r$//')
        set +a
    fi
    nohup "$PYTHON_BIN" manage.py run_luanti_motion_bridge >>"$LOG_FILE" 2>&1 &
    echo $! >"$PIDFILE"
    sleep 1
    if is_running; then
        echo "luanti_motion_bridge started (PID: $(get_pid))"
    else
        echo "luanti_motion_bridge failed — see $LOG_FILE"
        rm -f "$PIDFILE"
        exit 1
    fi
}

stop() {
    if ! is_running; then
        echo "luanti_motion_bridge is not running"
        rm -f "$PIDFILE"
        exit 0
    fi
    PID=$(get_pid)
    kill -TERM "$PID" 2>/dev/null || true
    for _ in {1..10}; do
        if ! kill -0 "$PID" 2>/dev/null; then
            rm -f "$PIDFILE"
            echo "luanti_motion_bridge stopped"
            exit 0
        fi
        sleep 1
    done
    kill -KILL "$PID" 2>/dev/null || true
    rm -f "$PIDFILE"
    echo "luanti_motion_bridge force stopped"
}

status() {
    if is_running; then
        echo "luanti_motion_bridge running (PID: $(get_pid))"
        exit 0
    fi
    echo "luanti_motion_bridge is not running"
    exit 1
}

case "$1" in
    start) start ;;
    stop) stop ;;
    restart) stop || true; start ;;
    status) status ;;
    *) echo "Usage: $0 {start|stop|restart|status}"; exit 1 ;;
esac