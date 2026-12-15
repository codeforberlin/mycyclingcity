#!/bin/bash
# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Legacy host fallback for Luanti WebSocket client (Daphne → JSONL queue for mcc_bridge).
# Prefer Compose service `luanti_ws_bridge` (mcc-docker.sh luanti-companions).
# Usage: ./luanti_ws_bridge.sh {start|stop|restart|status}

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
PIDFILE="$TMP_DIR/luanti_ws_bridge.pid"
LOG_FILE="$LOG_DIR/luanti-ws-bridge.log"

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
        return 1
    fi
    if is_running; then
        echo "luanti_ws_bridge already running (PID: $(get_pid))"
        return 0
    fi
    cd "$PROJECT_DIR" || return 1
    export DJANGO_SETTINGS_MODULE=config.settings
    if [ -f "$ENV_FILE" ]; then
        set -a
        # shellcheck disable=SC1090
        source <(grep -E '^(MCC_LUANTI_|REDIS_|DB_|POSTGRES_)' "$ENV_FILE" | sed 's/\r$//')
        set +a
    fi
    nohup "$PYTHON_BIN" manage.py run_luanti_ws_bridge >>"$LOG_FILE" 2>&1 &
    echo $! >"$PIDFILE"
    sleep 1
    if is_running; then
        echo "luanti_ws_bridge started (PID: $(get_pid))"
        return 0
    fi
    echo "luanti_ws_bridge failed — see $LOG_FILE"
    rm -f "$PIDFILE"
    return 1
}

stop() {
    if ! is_running; then
        echo "luanti_ws_bridge is not running"
        rm -f "$PIDFILE"
        return 0
    fi
    PID=$(get_pid)
    kill -TERM "$PID" 2>/dev/null || true
    for _ in {1..10}; do
        if ! kill -0 "$PID" 2>/dev/null; then
            rm -f "$PIDFILE"
            echo "luanti_ws_bridge stopped"
            return 0
        fi
        sleep 1
    done
    kill -KILL "$PID" 2>/dev/null || true
    rm -f "$PIDFILE"
    echo "luanti_ws_bridge force stopped"
    return 0
}

status() {
    if is_running; then
        echo "luanti_ws_bridge running (PID: $(get_pid))"
        return 0
    fi
    echo "luanti_ws_bridge is not running"
    return 1
}

case "$1" in
    start) start; exit $? ;;
    stop) stop; exit $? ;;
    restart) stop || true; start; exit $? ;;
    status) status; exit $? ;;
    *) echo "Usage: $0 {start|stop|restart|status}"; exit 1 ;;
esac