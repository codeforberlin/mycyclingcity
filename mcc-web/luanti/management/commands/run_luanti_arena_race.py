# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    run_luanti_arena_race.py
# @note    Race tick loop: metrics, time limit, HUD push.

from __future__ import annotations

import os
import time

from django.core.management.base import BaseCommand

from config.logger_utils import get_logger
from luanti.services.arena_race import state as race_state
from luanti.services.arena_race.tick import race_tick_once

logger = get_logger("luanti")


class Command(BaseCommand):
    help = "Luanti arena race tick (live metrics, time limit, HUD)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--interval",
            type=float,
            default=1.0,
            help="Seconds between ticks (default 1.0)",
        )

    def handle(self, *args, **options):
        interval = max(0.25, float(options["interval"]))
        race_state.update_state(worker_pid=os.getpid())
        self.stdout.write(self.style.SUCCESS(f"luanti arena race tick interval={interval}s"))
        try:
            while True:
                t0 = time.monotonic()
                try:
                    race_tick_once()
                except Exception:
                    logger.exception("[luanti_arena_race] tick failed")
                # Compensate for tick work so the period stays ~interval (even countdown).
                time.sleep(max(0.05, interval - (time.monotonic() - t0)))
        finally:
            race_state.update_state(worker_pid=None, worker_heartbeat=None)
