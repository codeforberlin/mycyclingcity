#!/bin/bash
# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Apply versioned locale overlays from luanti_game/mycyclingcity/overlays/
# onto MCC_LUANTI_GAME_MODS_DIR (default: games/mycyclingcity/mods).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MCC_WEB_DIR="$(cd "$SCRIPT_DIR/.." && pwd -P)"

if [ -x "/data/appl/mcc/venv/bin/python" ] && [ -f "/data/appl/mcc/venv/bin/python" ]; then
    PYTHON="/data/appl/mcc/venv/bin/python"
else
    PYTHON="${PYTHON:-python3}"
fi

cd "$MCC_WEB_DIR"
exec "$PYTHON" manage.py apply_luanti_game_mod_overlays "$@"