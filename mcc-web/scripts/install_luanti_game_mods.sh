#!/bin/bash
# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Apply upstream game mods from luanti_game/mycyclingcity/manifest.yaml.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MCC_WEB_DIR="${MCC_WEB_DIR:-$(cd "$SCRIPT_DIR/.." && pwd -P)}"
VENV_PYTHON="${MCC_VENV_PYTHON:-/data/appl/mcc/venv/bin/python}"

if [ -x "$VENV_PYTHON" ]; then
    PY="$VENV_PYTHON"
elif command -v python3 >/dev/null 2>&1; then
    PY=python3
else
    echo "python3 not found" >&2
    exit 1
fi

exec "$PY" "$SCRIPT_DIR/install_luanti_game_mods_from_manifest.py" "$@"