# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import re
import subprocess
from functools import lru_cache
from pathlib import Path

from django.conf import settings

_VERSION_LINE_RE = re.compile(
    r"(?:Luanti|Minetest)\s+(\d+(?:\.\d+)+)",
    re.IGNORECASE,
)


def parse_luanti_version_output(text: str) -> str:
    """Return major.minor(.patch) string for ContentDB engine_version from --version output."""
    first_line = (text or "").strip().splitlines()[0] if text else ""
    match = _VERSION_LINE_RE.search(first_line)
    if not match:
        return ""
    numeric = match.group(1).split("-")[0]
    parts = numeric.split(".")
    if len(parts) >= 3:
        return f"{parts[0]}.{parts[1]}.{parts[2]}"
    if len(parts) == 2:
        return f"{parts[0]}.{parts[1]}"
    return parts[0]


def _server_bin_candidates() -> list[Path]:
    server_dir = Path(getattr(settings, "MCC_LUANTI_SERVER_DIR", "") or "")
    if not server_dir.is_dir():
        return []
    names: list[str] = []
    configured = str(getattr(settings, "MCC_LUANTI_BIN_NAME", "luantiserver") or "luantiserver")
    names.append(configured)
    for extra in ("luantiserver", "minetestserver"):
        if extra not in names:
            names.append(extra)
    out: list[Path] = []
    for name in names:
        candidate = server_dir / "bin" / name
        if candidate.is_file():
            out.append(candidate)
    return out


@lru_cache(maxsize=1)
def _detected_engine_version() -> str:
    for binary in _server_bin_candidates():
        try:
            proc = subprocess.run(
                [str(binary), "--version"],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        combined = f"{proc.stdout or ''}\n{proc.stderr or ''}"
        parsed = parse_luanti_version_output(combined)
        if parsed and proc.returncode == 0:
            return parsed

    from luanti.services.luanti_runtime import read_luanti_server_version_output

    host_text = read_luanti_server_version_output()
    return parse_luanti_version_output(host_text)


def settings_fallback_engine_version() -> str:
    return str(getattr(settings, "MCC_LUANTI_ENGINE_VERSION", "5.8"))


def get_luanti_engine_version_for_contentdb(*, prefer_detected: bool = True) -> str:
    if prefer_detected:
        detected = _detected_engine_version()
        if detected:
            return detected
    return settings_fallback_engine_version()


def engine_version_source_label() -> str:
    if _detected_engine_version():
        return "server"
    return "settings"