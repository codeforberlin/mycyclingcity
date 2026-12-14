# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import asyncio
import json
import signal
import time

from django.conf import settings
from django.core.management.base import BaseCommand

from config.logger_utils import get_logger
from luanti.services.http_security import sign_payload
from luanti.services.ws_cmd_queue import append_command
from luanti.services.ws_policy import is_luanti_ws_listener_enabled_async
from luanti.services.ws_url import build_luanti_websocket_url

logger = get_logger("luanti")


class Command(BaseCommand):
    help = "WebSocket client: receive Luanti commands from Daphne and write to the local queue file."

    def add_arguments(self, parser):
        parser.add_argument(
            "--server-id",
            default="",
            help="Luanti server_id (default: first MCC_LUANTI_ALLOWED_SERVER_IDS or luanti-1)",
        )

    def handle(self, *args, **options):
        server_id = (options.get("server_id") or "").strip()
        allowed = list(settings.MCC_LUANTI_ALLOWED_SERVER_IDS or [])
        if not server_id:
            server_id = allowed[0] if allowed else "luanti-1"
        url = build_luanti_websocket_url()
        logger.info("[luanti_ws_bridge] connecting server_id=%s url=%s", server_id, url)
        stop = asyncio.Event()

        def _stop(*_args):
            stop.set()

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        try:
            asyncio.run(self._run(url, server_id, stop))
        except KeyboardInterrupt:
            pass
        return 0

    async def _run(self, url: str, server_id: str, stop: asyncio.Event) -> None:
        import websockets

        backoff = 2.0
        while not stop.is_set():
            if not await is_luanti_ws_listener_enabled_async():
                await asyncio.sleep(2.0)
                continue
            try:
                async with websockets.connect(url, ping_interval=30, ping_timeout=20) as ws:
                    logger.info("[luanti_ws_bridge] connected")
                    backoff = 2.0
                    await self._send_heartbeat(ws, server_id)
                    next_hb = time.monotonic() + 25.0
                    while not stop.is_set():
                        timeout = max(0.5, next_hb - time.monotonic())
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
                        except asyncio.TimeoutError:
                            if time.monotonic() >= next_hb:
                                await self._send_heartbeat(ws, server_id)
                                next_hb = time.monotonic() + 25.0
                            continue
                        try:
                            msg = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(msg, dict) or not msg.get("type"):
                            continue
                        if msg.get("type") == "HEARTBEAT" and msg.get("status") == "ok":
                            continue
                        if msg.get("type") == "ACK_COMMAND":
                            continue
                        append_command(server_id, msg)
            except Exception as exc:
                logger.warning("[luanti_ws_bridge] disconnect/retry: %s", exc)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 1.5, 30.0)

    async def _send_heartbeat(self, ws, server_id: str) -> None:
        payload = {
            "type": "HEARTBEAT",
            "server_id": server_id,
            "ts": int(time.time()),
        }
        payload["signature"] = sign_payload(payload)
        await ws.send(json.dumps(payload, separators=(",", ":")))