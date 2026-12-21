# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import signal
import time

from django.core.management.base import BaseCommand

from config.logger_utils import get_logger
from luanti.models import LuantiArenaMotionSettings
from luanti.services.arena_sim import publish_sim_motion_tick, stop_sim_run

logger = get_logger("luanti")


class Command(BaseCommand):
    help = (
        "Publish synthetic ESP-compatible MQTT motion packets for Luanti arena "
        "simulation (plaintext MQTT 1883 → mqtt_ingest → Redis → motion_bridge)."
    )

    def handle(self, *args, **options):
        stop = False

        def _stop(*_args):
            nonlocal stop
            stop = True

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        # 10 Hz: enough for smooth carts; avoids flooding the HTTP command queue.
        interval = 0.1
        logger.info("[luanti_arena_sim] publisher started interval=%s", interval)

        while not stop:
            motion = LuantiArenaMotionSettings.get_solo()
            if not motion.sim_active or motion.sim_mode != LuantiArenaMotionSettings.SIM_MODE_SIM:
                time.sleep(0.3)
                continue
            try:
                published = publish_sim_motion_tick()
                if published == 0:
                    time.sleep(0.5)
                else:
                    time.sleep(interval)
            except Exception:
                logger.exception("[luanti_arena_sim] publish failed")
                stop_sim_run(error="publish failed")
                time.sleep(1.0)

        logger.info("[luanti_arena_sim] stopped")
        return 0