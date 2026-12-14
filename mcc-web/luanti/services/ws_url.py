# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from django.conf import settings


def build_luanti_websocket_url(*, host: str | None = None, port: int | None = None) -> str:
    """WebSocket URL for mcc_bridge / run_luanti_ws_bridge clients."""
    from pathlib import Path

    public = (getattr(settings, "MCC_LUANTI_WS_PUBLIC_HOST", "") or "").strip()
    connect = (getattr(settings, "MCC_LUANTI_WS_CONNECT_HOST", "") or "").strip()
    if host:
        ws_host = host
    elif public:
        ws_host = public
    elif connect:
        ws_host = connect
    elif Path("/.dockerenv").exists():
        # Web/motion containers reach Daphne via Compose service name.
        ws_host = "asgi"
    else:
        ws_host = "127.0.0.1"
    ws_port = port or int(getattr(settings, "MCC_LUANTI_WS_PORT", 8002) or 8002)
    return f"ws://{ws_host}:{ws_port}/ws/luanti/events"