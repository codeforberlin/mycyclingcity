#!/usr/bin/env python3
# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reset ESP32 via PlatformIO esptool and capture serial boot log (HIL)."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time

import serial

DEFAULT_PORT = "/dev/ttyMCC_BOX"
DEFAULT_ESPTOOL = os.path.expanduser("~/.platformio/packages/tool-esptool/esptool")


def main() -> int:
    parser = argparse.ArgumentParser(description="HIL: esptool reset + serial capture")
    parser.add_argument("--port", default=os.environ.get("MCC_SERIAL", DEFAULT_PORT))
    parser.add_argument("--duration", type=float, default=105.0)
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--esptool", default=DEFAULT_ESPTOOL)
    parser.add_argument("-o", "--output", default="-", help="Log file or - for stdout")
    args = parser.parse_args()

    if not os.path.exists(args.esptool):
        print(f"esptool not found: {args.esptool}", file=sys.stderr)
        return 1

    proc = subprocess.run(
        [args.esptool, "--chip", "esp32", "--port", args.port, "run"],
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        print(proc.stderr or proc.stdout, file=sys.stderr)

    time.sleep(0.2)
    lines: list[str] = []
    with serial.Serial(args.port, args.baud, timeout=0.25) as ser:
        deadline = time.time() + args.duration
        while time.time() < deadline:
            raw = ser.readline()
            if raw:
                lines.append(raw.decode("utf-8", errors="replace").rstrip("\r\n"))

    out = "\n".join(lines) + ("\n" if lines else "")
    if args.output == "-":
        sys.stdout.write(out)
    else:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(out)
        print(f"Wrote {len(lines)} lines to {args.output}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())