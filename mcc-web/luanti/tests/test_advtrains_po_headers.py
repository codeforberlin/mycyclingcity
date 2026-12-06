# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

import shutil
import subprocess
from pathlib import Path

import pytest

OVERLAYS = Path(__file__).resolve().parents[2] / "luanti_game" / "mycyclingcity" / "overlays"


@pytest.mark.skipif(not shutil.which("msgfmt"), reason="msgfmt not installed")
@pytest.mark.parametrize(
    "po_path",
    sorted(OVERLAYS.glob("**/locale/*.de.po")),
)
def test_overlay_de_po_compiles_with_msgfmt(po_path: Path):
    result = subprocess.run(
        ["msgfmt", "-o", "/dev/null", str(po_path)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (po_path, result.stderr)