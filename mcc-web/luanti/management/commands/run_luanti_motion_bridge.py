# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import signal
import sys
import time

import redis
from django.conf import settings
from django.core.management.base import BaseCommand

from config.logger_utils import get_logger
from luanti.consumers import LuantiEventConsumer
from luanti.services.motion_bridge import MotionCoalescer, handle_motion_message

logger = get_logger("luanti")


class Command(BaseCommand):
    help = "Subscribe to Redis motion channels and push MOTION_TICK to Luanti WebSocket/queue."

    def handle(self, *args, **options):
        redis_url = getattr(settings, "REDIS_URL", "") or "redis://127.0.0.1:6379/0"
        client = redis.from_url(redis_url)
        pubsub = client.pubsub(ignore_subscribe_messages=True)
        pubsub.psubscribe("mcc:motion:session:*")
        coalescer = MotionCoalescer()
        stop = False

        def _stop(*_args):
            nonlocal stop
            stop = True

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        logger.info("[luanti_motion_bridge] listening on mcc:motion:session:*")

        while not stop:
            message = pubsub.get_message(timeout=1.0)
            if not message or message.get("type") != "pmessage":
                continue
            data = message.get("data")
            if isinstance(data, bytes):
                raw = data.decode("utf-8", errors="replace")
            else:
                raw = str(data or "")
            try:
                handle_motion_message(
                    raw,
                    coalescer=coalescer,
                    push=LuantiEventConsumer.push_to_all_sync,
                )
            except Exception:
                logger.exception("[luanti_motion_bridge] handle failed")
        pubsub.close()
        logger.info("[luanti_motion_bridge] stopped")
        return 0