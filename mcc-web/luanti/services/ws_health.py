# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import socket
from typing import Any
from urllib.parse import urlparse

from luanti.services.ws_url import build_luanti_websocket_url


def probe_luanti_ws_tcp(*, timeout: float = 2.0) -> dict[str, Any]:
    """TCP reachability for Daphne WS port (ASGI container / host bind)."""
    url = build_luanti_websocket_url()
    parsed = urlparse(url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 8002
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return {"reachable": True, "host": host, "port": port, "url": url}
    except OSError as exc:
        return {
            "reachable": False,
            "host": host,
            "port": port,
            "url": url,
            "error": str(exc),
        }