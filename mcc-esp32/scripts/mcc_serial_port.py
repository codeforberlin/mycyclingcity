# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Pick ESP32 USB serial port (chip-agnostic: CP210x, CH340, FT232, CDC ACM, …)."""

from __future__ import annotations

import glob
import os
from pathlib import Path


def resolve_mcc_serial_port(*, prefer_stable_symlink: str = "/dev/ttyMCC_BOX") -> str | None:
    """
    Return the best upload/monitor port.

    1. Stable udev symlink (HIL hub port) if present
    2. First /dev/ttyUSB* or /dev/ttyACM* (sorted) — never onboard /dev/ttyS*
    """
    stable = Path(prefer_stable_symlink)
    if stable.exists():
        return str(stable)

    candidates: list[str] = []
    for pattern in ("/dev/ttyUSB*", "/dev/ttyACM*"):
        candidates.extend(glob.glob(pattern))
    candidates = sorted(set(candidates))
    for path in candidates:
        if os.path.exists(path):
            return path
    return None