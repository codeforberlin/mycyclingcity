# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import json
import os
from pathlib import Path

from django.conf import settings


def queue_path_for_server(server_id: str) -> Path:
    base = Path(getattr(settings, "MCC_LUANTI_WS_CMD_QUEUE_DIR", "") or "")
    base.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in server_id) or "default"
    return base / f"{safe}.jsonl"


_MAX_QUEUE_BYTES = 2 * 1024 * 1024


def append_command(server_id: str, command: dict) -> None:
    path = queue_path_for_server(server_id)
    if path.is_file() and path.stat().st_size > _MAX_QUEUE_BYTES:
        # Truncate oversized queues; Lua resets its read offset when size shrinks.
        path.write_text("", encoding="utf-8")
    line = json.dumps(command, separators=(",", ":"), ensure_ascii=False) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o664)
    try:
        os.write(fd, line.encode("utf-8"))
    finally:
        os.close(fd)