#!/bin/bash
# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    luanti_server.sh
# @note    Start/stop/status for the Luanti dedicated server (gameid mycyclingcity).
#          Also starts/stops Docker Luanti companions with the server
#          (ws_bridge, motion_bridge, arena_race via mcc-docker.sh luanti-companions).
#          Only luantiserver itself stays a host process. Skip with MCC_LUANTI_SKIP_COMPANIONS=1.
# Usage: ./luanti_server.sh {start|stop|status|restart}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

if [[ "$PROJECT_DIR" == *"/data/appl/mcc"* ]]; then
    TMP_DIR="/data/var/mcc/tmp"
    LOG_DIR="/data/var/mcc/logs"
    DEFAULT_SERVER_DIR="/data/games/mcc/luanti"
else
    TMP_DIR="$PROJECT_DIR/data/tmp"
    LOG_DIR="$PROJECT_DIR/data/logs"
    DEFAULT_SERVER_DIR="${MCC_LUANTI_SERVER_DIR:-/data/games/mcc/luanti}"
fi

SERVER_DIR="${MCC_LUANTI_SERVER_DIR:-$DEFAULT_SERVER_DIR}"
PIDFILE="${MCC_LUANTI_SERVER_PIDFILE:-$TMP_DIR/luanti-server.pid}"
LOG_FILE="${MCC_LUANTI_SERVER_LOG:-$LOG_DIR/luanti-server.log}"
WORLD_NAME="${MCC_LUANTI_WORLD:-mycyclingcity}"
CONFIG_FILE="${MCC_LUANTI_CONFIG:-$SERVER_DIR/minetest.conf}"
BIN_NAME="${MCC_LUANTI_BIN_NAME:-luantiserver}"
STOP_WAIT_SECONDS="${MCC_LUANTI_STOP_WAIT:-30}"

mkdir -p "$TMP_DIR" "$LOG_DIR"

read_pid() {
    if [ -f "$PIDFILE" ]; then
        tr -d ' \n\r\t' < "$PIDFILE"
    fi
}

pid_alive() {
    local pid="$1"
    [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null
}

is_luanti_server_pid() {
    local pid="$1"
    local cmdline base
    if ! pid_alive "$pid"; then
        return 1
    fi
    if [ ! -r "/proc/$pid/cmdline" ]; then
        return 1
    fi
    cmdline=$(tr '\0' ' ' < "/proc/$pid/cmdline")
    case "$cmdline" in
        */bin/luantiserver*|*/bin/minetestserver*) return 0 ;;
    esac
    base=$(basename "$cmdline" 2>/dev/null | awk '{print $1}')
    case "$base" in
        luantiserver|minetestserver) return 0 ;;
    esac
    return 1
}

verify_pid() {
    is_luanti_server_pid "$1"
}

server_running() {
    local pid
    pid=$(read_pid "$PIDFILE")
    verify_pid "$pid"
}

find_bin() {
    if [ -x "$SERVER_DIR/bin/$BIN_NAME" ]; then
        echo "$SERVER_DIR/bin/$BIN_NAME"
        return 0
    fi
    if [ -x "$SERVER_DIR/bin/minetestserver" ]; then
        echo "$SERVER_DIR/bin/minetestserver"
        return 0
    fi
    echo "Luanti server binary not found in $SERVER_DIR/bin" >&2
    return 1
}

# Luanti loads game mods only when load_mod_<name> is set in world.mt.
ensure_world_mod_enabled() {
    local mod_name="$1"
    local world_mt="$SERVER_DIR/worlds/$WORLD_NAME/world.mt"
    local key="load_mod_${mod_name}"
    if [ ! -f "$world_mt" ]; then
        echo "Warning: world.mt missing ($world_mt); cannot enable mod $mod_name" >&2
        return 1
    fi
    if grep -q "^${key} =" "$world_mt" 2>/dev/null; then
        sed -i "s/^${key} =.*/${key} = true/" "$world_mt"
    else
        echo "${key} = true" >> "$world.mt"
    fi
}

ensure_world_mod_disabled() {
    local mod_name="$1"
    local world_mt="$SERVER_DIR/worlds/$WORLD_NAME/world.mt"
    local key="load_mod_${mod_name}"
    if [ ! -f "$world_mt" ]; then
        return 1
    fi
    if grep -q "^${key} =" "$world_mt" 2>/dev/null; then
        sed -i "s/^${key} =.*/${key} = false/" "$world_mt"
    else
        echo "${key} = false" >> "$world_mt"
    fi
}

mcc_bridge_disabled_for_world() {
    local world_path="$SERVER_DIR/worlds/$WORLD_NAME"
    if [ "$WORLD_NAME" = "mycyclingcity_migrate" ]; then
        return 0
    fi
    if [ -f "$world_path/.mcc_disable_bridge" ]; then
        return 0
    fi
    if [ "${MCC_LUANTI_DISABLE_BRIDGE:-}" = "1" ]; then
        return 0
    fi
    return 1
}

ensure_world_mod_disabled() {
    local mod_name="$1"
    local world_mt="$SERVER_DIR/worlds/$WORLD_NAME/world.mt"
    local key="load_mod_${mod_name}"
    if [ ! -f "$world_mt" ]; then
        return 1
    fi
    if grep -q "^${key} =" "$world_mt" 2>/dev/null; then
        sed -i "s/^${key} =.*/${key} = false/" "$world_mt"
    else
        echo "${key} = false" >> "$world_mt"
    fi
}

find_orphan_pids() {
    local pid cmdline cwd work_dir_norm
    work_dir_norm=$(readlink -f "$SERVER_DIR" 2>/dev/null || echo "$SERVER_DIR")
    # Match server binaries only (pgrep -f 'luantiserver' hits env vars and luanti_server.sh).
    for pid in $(pgrep -x luantiserver 2>/dev/null || true) $(pgrep -x minetestserver 2>/dev/null || true); do
        if ! is_luanti_server_pid "$pid"; then
            continue
        fi
        cwd=$(readlink -f "/proc/$pid/cwd" 2>/dev/null || true)
        if [ -n "$cwd" ] && [ "$cwd" = "$work_dir_norm" ]; then
            echo "$pid"
            continue
        fi
        if [ -r "/proc/$pid/cmdline" ]; then
            cmdline=$(tr '\0' ' ' < "/proc/$pid/cmdline")
            case "$cmdline" in
                *"$SERVER_DIR"*) echo "$pid" ;;
            esac
        fi
    done
}

resolve_nas_dev_mcc_web_dir() {
    local candidate
    for candidate in \
        "/nas/public/dev/mycyclingcity/mcc-web" \
        "/home/roland/nas/public/dev/mycyclingcity/mcc-web"; do
        if [ -f "$candidate/scripts/link_luanti_mods.sh" ]; then
            echo "$candidate"
            return 0
        fi
    done
    return 1
}

link_game_mods_from_deploy() {
    local linker="$PROJECT_DIR/scripts/link_luanti_mods.sh"
    local syncer="$PROJECT_DIR/scripts/sync_luanti_mod.sh"
    local nas_web=""
    # Release trees under /data/appl/mcc/* lag behind NAS dev; refresh before copy-to-game.
    case "$PROJECT_DIR" in
        /data/appl/mcc/*)
            if nas_web="$(resolve_nas_dev_mcc_web_dir)"; then
                linker="$nas_web/scripts/link_luanti_mods.sh"
                syncer="$nas_web/scripts/sync_luanti_mod.sh"
            fi
            if [ -f "$syncer" ]; then
                MCC_WEB_DIR="$PROJECT_DIR" bash "$syncer" || {
                    echo "Warning: Luanti mod sync from NAS dev failed (see sync_luanti_mod.sh)" >&2
                }
            fi
            ;;
    esac
    if [ -f "$linker" ]; then
        MCC_WEB_DIR="$PROJECT_DIR" bash "$linker" || {
            echo "Warning: Luanti game mods not updated (see link_luanti_mods.sh)" >&2
        }
    fi
    local overlay_script="$PROJECT_DIR/scripts/apply_luanti_game_mod_overlays.sh"
    case "$PROJECT_DIR" in
        /data/appl/mcc/*)
            if nas_web="$(resolve_nas_dev_mcc_web_dir)"; then
                overlay_script="$nas_web/scripts/apply_luanti_game_mod_overlays.sh"
            fi
            ;;
    esac
    if [ -f "$overlay_script" ]; then
        MCC_WEB_DIR="$PROJECT_DIR" bash "$overlay_script" || {
            echo "Warning: Luanti game mod locale overlays not applied" >&2
        }
    fi
}

_luanti_manage_python() {
    if [ -x "/data/appl/mcc/venv/bin/python" ]; then
        echo "/data/appl/mcc/venv/bin/python"
    elif [ -n "${VIRTUAL_ENV:-}" ] && [ -x "$VIRTUAL_ENV/bin/python" ]; then
        echo "$VIRTUAL_ENV/bin/python"
    elif command -v python3 >/dev/null 2>&1; then
        command -v python3
    fi
}

enable_luanti_ws_listener() {
    local manage="$PROJECT_DIR/manage.py"
    local py
    py="$(_luanti_manage_python)"
    if [ -z "$py" ] || [ ! -f "$manage" ]; then
        echo "Warning: cannot enable WS listener (python/manage.py missing)" >&2
        return 0
    fi
    if ! "$py" "$manage" shell -c \
        "from luanti.services.ws_policy import set_ws_listener_enabled; set_ws_listener_enabled(True)"; then
        echo "Warning: failed to enable Luanti WS listener in DB" >&2
    fi
}

start_luanti_ws_bridge() {
    local ws_sh="$SCRIPT_DIR/luanti_ws_bridge.sh"
    if [ ! -f "$ws_sh" ]; then
        return 0
    fi
    echo "Starting Luanti WS-Bridge (Daphne → command queue)..."
    enable_luanti_ws_listener
    if bash "$ws_sh" status >/dev/null 2>&1; then
        echo "luanti_ws_bridge already running"
        return 0
    fi
    if ! bash "$ws_sh" start; then
        echo "Warning: luanti_ws_bridge failed to start (non-motion WS commands may be unavailable)" >&2
        return 0
    fi
}

stop_luanti_ws_bridge() {
    local ws_sh="$SCRIPT_DIR/luanti_ws_bridge.sh"
    if [ ! -f "$ws_sh" ]; then
        return 0
    fi
    echo "Stopping Luanti WS-Bridge..."
    bash "$ws_sh" stop || true
}

start_luanti_companions() {
    if [ "${MCC_LUANTI_SKIP_COMPANIONS:-0}" = "1" ]; then
        return 0
    fi
    local docker_sh="$SCRIPT_DIR/mcc-docker.sh"
    if [ -f "$docker_sh" ]; then
        echo "Starting Luanti companions (ws_bridge, motion, arena race)..."
        if ! bash "$docker_sh" luanti-companions start; then
            echo "Warning: Luanti companions failed to start (motion/WS may be unavailable)" >&2
        fi
        return 0
    fi
    # Host-only fallback without Compose (legacy script).
    start_luanti_ws_bridge
}

stop_luanti_companions() {
    if [ "${MCC_LUANTI_SKIP_COMPANIONS:-0}" = "1" ]; then
        return 0
    fi
    local docker_sh="$SCRIPT_DIR/mcc-docker.sh"
    if [ -f "$docker_sh" ]; then
        echo "Stopping Luanti companions (ws_bridge, motion, arena race)..."
        bash "$docker_sh" luanti-companions stop || true
        return 0
    fi
    stop_luanti_ws_bridge
}

start_server() {
    local bin world_path
    if [ -z "$SERVER_DIR" ] || [ ! -d "$SERVER_DIR" ]; then
        echo "Luanti directory missing: ${SERVER_DIR:-"(unset)"}"
        return 1
    fi
    if server_running; then
        echo "Luanti already running (PID: $(read_pid "$PIDFILE"))"
        start_luanti_companions
        return 0
    fi
    if [ -n "$(find_orphan_pids)" ]; then
        echo "Luanti appears already running without PID file; refusing start. Use stop first."
        find_orphan_pids | while read -r p; do echo "  orphan PID: $p"; done
        return 1
    fi
    bin=$(find_bin) || return 1
    world_path="$SERVER_DIR/worlds/$WORLD_NAME"
    if [ ! -d "$world_path" ]; then
        echo "World missing: $world_path"
        return 1
    fi
    if [ ! -f "$CONFIG_FILE" ]; then
        echo "Config missing: $CONFIG_FILE"
        return 1
    fi

    link_game_mods_from_deploy

    if [ "$WORLD_NAME" = "mycyclingcity_migrate" ]; then
        # Mineclonia migration: local auth.txt login; mcc_bridge blocks non-provisioned users.
        ensure_world_mod_disabled mcc_bridge
        ensure_world_mod_disabled mcc_plan
        ensure_world_mod_disabled mcc_texture_painter
    else
        ensure_world_mod_enabled mcc_bridge
        ensure_world_mod_enabled mcc_plan
        ensure_world_mod_enabled mcc_texture_painter
    fi

    cd "$SERVER_DIR" || return 1
    # Append (default) so crash lines before restart stay in luanti-server.log for analysis.
    # Set MCC_LUANTI_LOG_TRUNCATE=1 to restore wipe-on-start behaviour.
    if [ "${MCC_LUANTI_LOG_TRUNCATE:-0}" = "1" ]; then
        : > "$LOG_FILE"
    else
        {
            echo ""
            echo "========== Luanti server start $(date '+%Y-%m-%d %H:%M:%S') =========="
            echo "world=$WORLD_NAME config=$CONFIG_FILE"
        } >> "$LOG_FILE"
    fi
    if [ -e "$PIDFILE" ] && [ ! -w "$PIDFILE" ]; then
        rm -f "$PIDFILE" 2>/dev/null || {
            echo "Cannot write PID file (owned by another user): $PIDFILE" >&2
            return 1
        }
    fi
    # Proper daemonize when started from short-lived Docker helper (Admin / compose_host).
    if [ "${MCC_LUANTI_START_DETACH:-}" = "setsid" ]; then
        if command -v start-stop-daemon >/dev/null 2>&1; then
            # procps/debian: -O redirects stdout+stderr (--error is not supported).
            start-stop-daemon -S -b -o -q -m -p "$PIDFILE" -d "$SERVER_DIR" -O "$LOG_FILE" \
                -x "$bin" -- --world "$world_path" --config "$CONFIG_FILE"
        else
            nohup "$bin" --world "$world_path" --config "$CONFIG_FILE" \
                </dev/null >>"$LOG_FILE" 2>&1 &
            echo $! >"$PIDFILE"
        fi
    else
        nohup "$bin" --world "$world_path" --config "$CONFIG_FILE" \
            </dev/null >>"$LOG_FILE" 2>&1 &
        echo $! >"$PIDFILE"
    fi
    sleep 2
    if server_running; then
        echo "Luanti started (PID: $(read_pid "$PIDFILE"))"
        echo "Dir: $SERVER_DIR"
        echo "World: $WORLD_NAME"
        echo "Log: $LOG_FILE"
        start_luanti_companions
        return 0
    fi
    echo "Luanti failed to start; see $LOG_FILE"
    return 1
}

stop_graceful() {
    local pid="$1"
    local i
    echo "Stopping Luanti (PID: $pid)..."
    kill -TERM "$pid" 2>/dev/null || true
    for i in $(seq 1 "$STOP_WAIT_SECONDS"); do
        if ! pid_alive "$pid"; then
            rm -f "$PIDFILE"
            echo "Luanti stopped"
            return 0
        fi
        sleep 1
    done
    echo "Luanti did not stop in time, sending SIGKILL..."
    kill -KILL "$pid" 2>/dev/null || true
    sleep 1
    if ! pid_alive "$pid"; then
        rm -f "$PIDFILE"
        echo "Luanti force stopped"
        return 0
    fi
    echo "Luanti could not be stopped"
    return 1
}

kill_orphans() {
    local pid found=0
    for pid in $(find_orphan_pids); do
        found=1
        echo "Found orphaned Luanti PID: $pid"
        kill -TERM "$pid" 2>/dev/null || true
    done
    if [ "$found" -eq 1 ]; then
        sleep 2
        for pid in $(find_orphan_pids); do
            kill -KILL "$pid" 2>/dev/null && echo "Force killed orphaned Luanti PID: $pid"
        done
    fi
}

prepare_sessions_before_stop() {
    if [ "${MCC_LUANTI_SKIP_PREPARE:-}" = "1" ]; then
        return 0
    fi
    # Kick players via Django so /session/leave/ can persist inventories before SIGTERM.
    local manage="$PROJECT_DIR/manage.py"
    local py=""
    local wait_s="${MCC_LUANTI_PREPARE_WAIT:-25}"
    if [ -x "/data/appl/mcc/venv/bin/python" ]; then
        py="/data/appl/mcc/venv/bin/python"
    elif [ -n "${VIRTUAL_ENV:-}" ] && [ -x "$VIRTUAL_ENV/bin/python" ]; then
        py="$VIRTUAL_ENV/bin/python"
    elif command -v python3 >/dev/null 2>&1; then
        py="$(command -v python3)"
    fi
    if [ -z "$py" ] || [ ! -f "$manage" ]; then
        echo "Warning: cannot prepare sessions (python/manage.py missing)"
        return 0
    fi
    echo "Preparing Luanti sessions (save inventories, end sessions)..."
    if ! "$py" "$manage" luanti_prepare_shutdown --wait "$wait_s"; then
        echo "Warning: luanti_prepare_shutdown failed; continuing with stop"
    fi
}

stop_server() {
    local pid
    local rc=0
    prepare_sessions_before_stop
    pid=$(read_pid "$PIDFILE")
    if [ -z "$pid" ] || ! pid_alive "$pid"; then
        echo "Luanti is not running (no valid PID file)"
        rm -f "$PIDFILE"
        kill_orphans
        stop_luanti_companions
        return 0
    fi
    stop_graceful "$pid"
    rc=$?
    kill_orphans
    stop_luanti_companions
    return $rc
}

status_server() {
    local pid
    pid=$(read_pid "$PIDFILE")
    if verify_pid "$pid"; then
        echo "Luanti running (PID: $pid)"
        echo "Dir: $SERVER_DIR"
        echo "World: $WORLD_NAME"
        echo "Config: $CONFIG_FILE"
        echo "Log: $LOG_FILE"
        return 0
    fi
    echo "Luanti stopped"
    echo "Dir: $SERVER_DIR"
    echo "World: $WORLD_NAME"
    echo "Config: $CONFIG_FILE"
    echo "Log: $LOG_FILE"
    return 1
}

print_server_version() {
    local bin
    bin=$(find_bin) || exit 1
    "$bin" --version
}

case "${1:-}" in
    start) start_server ;;
    stop) stop_server ;;
    restart)
        stop_server || true
        start_server
        ;;
    status) status_server ;;
    version) print_server_version ;;
    *)
        echo "Usage: $0 {start|stop|restart|status|version}"
        exit 2
        ;;
esac
