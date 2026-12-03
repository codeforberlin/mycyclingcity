#!/bin/bash
# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Deploy MCC Luanti mods into games/mycyclingcity/mods (copy, default on prod)
# or symlink to /data/appl/mcc/mcc-web/luanti_mod (DEV). mcc_migrator stays out.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MCC_WEB_LOGICAL="${MCC_WEB_DIR:-$(cd "$SCRIPT_DIR/.." && pwd)}"
MCC_WEB_PHYSICAL="$(cd "$SCRIPT_DIR/.." && pwd -P)"

resolve_abs() {
    readlink -f "$1" 2>/dev/null || realpath "$1" 2>/dev/null || echo "$1"
}

LUANTI_MODS_DEPLOYED="${MCC_LUANTI_MODS_DIR:-$MCC_WEB_PHYSICAL/luanti_mod}"
LUANTI_MODS_DEPLOYED="$(resolve_abs "$LUANTI_MODS_DEPLOYED")"

# NAS dev is the Luanti mod source of truth while hacking on this workstation.
# Without this, luanti_server.sh (started from /data/appl/mcc/mcc-web-*) copies stale luanti_mod.
pick_nas_dev_luanti_mod_root() {
    local candidate
    if [ -n "${MCC_LUANTI_MODS_SYNC_SRC:-}" ] && [ -d "${MCC_LUANTI_MODS_SYNC_SRC}/mcc_bridge" ]; then
        resolve_abs "$MCC_LUANTI_MODS_SYNC_SRC"
        return 0
    fi
    for candidate in \
        "/nas/public/dev/mycyclingcity/mcc-web/luanti_mod" \
        "/home/roland/nas/public/dev/mycyclingcity/mcc-web/luanti_mod"; do
        if [ -d "$candidate/mcc_bridge" ]; then
            resolve_abs "$candidate"
            return 0
        fi
    done
    return 1
}

should_prefer_nas_dev_luanti_mods() {
    case "${MCC_LUANTI_MODS_FROM_NAS_DEV:-auto}" in
        0|no|false) return 1 ;;
        1|yes|true) return 0 ;;
    esac
    if [ -n "${MCC_LUANTI_MODS_DIR:-}" ]; then
        return 1
    fi
    if [ ! -d "/data/games/mcc/luanti" ]; then
        return 1
    fi
  case "$LUANTI_MODS_DEPLOYED" in
        /data/appl/mcc/*) return 0 ;;
    esac
    return 1
}

NAS_DEV_LUANTI_MOD=""
if should_prefer_nas_dev_luanti_mods; then
    if NAS_DEV_LUANTI_MOD="$(pick_nas_dev_luanti_mod_root)"; then
        if [ "$NAS_DEV_LUANTI_MOD" != "$LUANTI_MODS_DEPLOYED" ]; then
            echo "Luanti mods: NAS dev source $NAS_DEV_LUANTI_MOD (not $LUANTI_MODS_DEPLOYED)"
            LUANTI_MODS_DEPLOYED="$NAS_DEV_LUANTI_MOD"
        fi
    fi
fi
# Symlink target only: stable mcc-web symlink, not mcc-web-1.x.y (pwd -P).
LUANTI_MODS_LINK_BASE="${MCC_LUANTI_MODS_LINK_BASE:-$MCC_WEB_LOGICAL/luanti_mod}"
GAME_MODS_DIR="${MCC_LUANTI_GAME_MODS_DIR:-/data/games/mcc/luanti/games/mycyclingcity/mods}"

MCC_LUANTI_MOD_NAMES="${MCC_LUANTI_MOD_NAMES:-mcc_bridge mcc_plan mcc_texture_painter}"

# copy = rsync into game mods dir (production). symlink = DEV-style links to mcc-web/luanti_mod.
if [ -z "${MCC_LUANTI_MODS_DEPLOY_MODE:-}" ]; then
    if [ -d "/data/games/mcc/luanti" ] || [ "${MCC_ENV:-}" = "production" ]; then
        MCC_LUANTI_MODS_DEPLOY_MODE="copy"
    else
        MCC_LUANTI_MODS_DEPLOY_MODE="symlink"
    fi
fi

if [ ! -d "$LUANTI_MODS_DEPLOYED" ]; then
    echo "Luanti mod deploy dir missing: $LUANTI_MODS_DEPLOYED" >&2
    echo "Run sync_luanti_mod.sh or deploy_production.py first." >&2
    exit 1
fi
if [ ! -d "$GAME_MODS_DIR" ]; then
    echo "Luanti game mods directory missing: $GAME_MODS_DIR" >&2
    exit 1
fi

if ! command -v rsync >/dev/null 2>&1; then
    echo "rsync not found" >&2
    exit 1
fi

deployed=0

if [ "$MCC_LUANTI_MODS_DEPLOY_MODE" = "copy" ]; then
    echo "Luanti mods: copy $LUANTI_MODS_DEPLOYED -> $GAME_MODS_DIR"
    for mod in $MCC_LUANTI_MOD_NAMES; do
        src="$LUANTI_MODS_DEPLOYED/$mod"
        dst="$GAME_MODS_DIR/$mod"
        if [ ! -d "$src" ]; then
            echo "  skip $mod (no directory at $src)" >&2
            continue
        fi
        if [ -L "$dst" ]; then
            rm -f "$dst"
        fi
        mkdir -p "$dst"
        rsync -a --delete "$src/" "$dst/"
        echo "  copied $mod"
        deployed=$((deployed + 1))
    done
else
    echo "Luanti mods: symlinks $GAME_MODS_DIR -> $LUANTI_MODS_LINK_BASE"
    for mod in $MCC_LUANTI_MOD_NAMES; do
        src_deployed="$LUANTI_MODS_DEPLOYED/$mod"
        link_target="$LUANTI_MODS_LINK_BASE/$mod"
        dst="$GAME_MODS_DIR/$mod"
        if [ ! -d "$src_deployed" ]; then
            echo "  skip $mod (no directory at $src_deployed)" >&2
            continue
        fi
        if [ -d "$dst" ] && [ ! -L "$dst" ]; then
            echo "  error: $dst exists and is not a symlink (refusing to overwrite; set MCC_LUANTI_MODS_DEPLOY_MODE=copy)" >&2
            exit 1
        fi
        if [ -L "$dst" ]; then
            current_target="$(readlink "$dst" || true)"
            if [ "$current_target" = "$link_target" ]; then
                echo "  ok $mod -> $link_target"
                deployed=$((deployed + 1))
                continue
            fi
            rm -f "$dst"
        elif [ -e "$dst" ]; then
            rm -f "$dst"
        fi
        ln -sfn "$link_target" "$dst"
        echo "  linked $mod -> $link_target"
        deployed=$((deployed + 1))
    done
fi

if [ "$deployed" -eq 0 ]; then
    echo "No Luanti mods deployed." >&2
    exit 1
fi

echo "Done ($deployed mod(s), mode=$MCC_LUANTI_MODS_DEPLOY_MODE)."