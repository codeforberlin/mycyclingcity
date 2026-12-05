#!/bin/bash
# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Deprecated wrapper: inventory mods come from manifest.yaml (no vendor tree in repo).

set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
echo "sync_luanti_game_inventory_mods.sh: use install_luanti_game_mods.sh --apply --group inventory" >&2
exec "$SCRIPT_DIR/install_luanti_game_mods.sh" --apply --group inventory "$@"