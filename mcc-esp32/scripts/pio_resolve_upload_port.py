# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
PlatformIO: before upload, bind UPLOAD_PORT/MONITOR_PORT to a USB serial device.

Avoids auto-detection of onboard /dev/ttyS0 when no CP2102 VID:PID is matched.
"""

from __future__ import annotations

import sys
from pathlib import Path

Import("env")

_scripts = Path(env["PROJECT_DIR"]) / "scripts"
if str(_scripts) not in sys.path:
    sys.path.insert(0, str(_scripts))

from mcc_serial_port import resolve_mcc_serial_port  # noqa: E402


def before_upload(source, target, env):
    port = resolve_mcc_serial_port()
    if not port:
        print(
            "ERROR: Kein USB-Seriellgerät gefunden "
            "(/dev/ttyMCC_BOX oder /dev/ttyUSB* / /dev/ttyACM*).\n"
            "Kabel/USB prüfen; HIL: sudo mcc-web/scripts/setup_hil_host.sh install"
        )
        env.Exit(1)
    print(f"MCC serial port: {port}")
    env.Replace(UPLOAD_PORT=port, MONITOR_PORT=port)


env.AddPreAction("upload", before_upload)