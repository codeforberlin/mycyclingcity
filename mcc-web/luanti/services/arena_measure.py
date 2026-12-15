# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    arena_measure.py
# @note    Measure unique rail blocks + path length per arena lane (sim lap).

from __future__ import annotations

import statistics
import time
from typing import Any

from django.utils.translation import gettext as _

from config.logger_utils import get_logger
from luanti.consumers import LuantiEventConsumer
from luanti.models import LuantiArenaMotionSettings
from luanti.services.arena_race import state as race_state
from luanti.services.arena_race.control import (
    ArenaRaceError,
    request_init,
    sync_assignments_into_state,
)

logger = get_logger("luanti")


def empty_measure() -> dict[str, Any]:
    return {
        "active": False,
        "started_at": None,
        "finished_at": None,
        "lanes": {},
        "summary": None,
    }


def get_measure_status() -> dict[str, Any]:
    st = race_state.load_state()
    measure = st.get("measure")
    if not isinstance(measure, dict):
        return empty_measure()
    base = empty_measure()
    base.update(measure)
    if not isinstance(base.get("lanes"), dict):
        base["lanes"] = {}
    return base


def _summarize(lanes: dict[str, Any]) -> dict[str, Any] | None:
    done_rows = [
        row
        for row in lanes.values()
        if isinstance(row, dict) and row.get("done") and row.get("blocks") is not None
    ]
    if not done_rows:
        return None
    blocks = [int(row["blocks"]) for row in done_rows]
    paths = [float(row.get("path_m") or 0) for row in done_rows]
    median_blocks = statistics.median(blocks)
    median_path = statistics.median(paths) if paths else 0.0
    max_delta_blocks = max(abs(b - median_blocks) for b in blocks)
    max_delta_path = max(abs(p - median_path) for p in paths) if paths else 0.0
    return {
        "lanes_done": len(done_rows),
        "lanes_total": len(lanes),
        "median_blocks": median_blocks,
        "median_path_m": round(median_path, 2),
        "max_delta_blocks": max_delta_blocks,
        "max_delta_path_m": round(max_delta_path, 2),
        "blocks_equal": max_delta_blocks == 0,
        "complete": len(done_rows) >= len(lanes) and len(lanes) > 0,
    }


def push_measure_config(*, enabled: bool) -> None:
    LuantiEventConsumer.push_to_all_sync(
        {
            "type": "MEASURE_CONFIG",
            "enabled": bool(enabled),
            "clear": not bool(enabled),
        }
    )


def start_measure_run() -> dict[str, Any]:
    """Init carts, enable Lua measure, start 1-lap sim race."""
    from luanti.services.arena_race.control import request_start, request_stop
    from luanti.services.arena_sim import start_sim_run

    settings_obj = LuantiArenaMotionSettings.get_solo()
    if not settings_obj.enabled:
        raise ArenaRaceError(_("Arena ist deaktiviert (Arena-Einstellungen)."))

    st = race_state.load_state()
    if st.get("status") == race_state.STATUS_RUNNING:
        request_stop()

    assignments = sync_assignments_into_state()
    if not assignments:
        raise ArenaRaceError(_("Zuerst Radler und Gerät zuweisen, dann messen."))

    lanes: dict[str, Any] = {}
    for entry in assignments:
        lane_id = str(entry["lane_id"])
        lanes[lane_id] = {
            "lane_id": lane_id,
            "lane_name": entry.get("lane_name") or "",
            "cyclist": entry.get("cyclist") or "",
            "device_name": entry.get("device_name") or "",
            "blocks": None,
            "path_m": None,
            "done": False,
        }

    request_init()
    push_measure_config(enabled=True)
    request_start(sim_distance=True, api_live_pulse=False)
    # One lap closes the measure loop (overrides DB race settings for this run).
    race_state.update_state(
        target_laps=1,
        race_mode="laps",
        measure={
            "active": True,
            "started_at": time.time(),
            "finished_at": None,
            "lanes": lanes,
            "summary": None,
        },
    )
    start_sim_run(LuantiArenaMotionSettings.SIM_MODE_SIM)
    return get_measure_status()


def stop_measure_run() -> dict[str, Any]:
    push_measure_config(enabled=False)
    return race_state.update_state(
        measure={
            **get_measure_status(),
            "active": False,
            "finished_at": time.time(),
        }
    )


def apply_path_snapshot(lanes: list[dict[str, Any]]) -> dict[str, Any]:
    """Periodic Lua report: cumulative rail path (m) + unique blocks per lane."""

    def _mutate(state: dict[str, Any]) -> None:
        live = state.setdefault("live", {})
        for raw in lanes:
            if not isinstance(raw, dict):
                continue
            lid = str(raw.get("lane_id") or "").strip()
            if not lid:
                continue
            row = live.get(lid) or {"cyclist": "", "lap": 1, "finished": False}
            try:
                path_m = max(0.0, float(raw.get("path_m") or 0))
            except (TypeError, ValueError):
                path_m = 0.0
            try:
                blocks = max(0, int(raw.get("blocks") or 0))
            except (TypeError, ValueError):
                blocks = 0
            row["distance_m"] = round(path_m, 2)
            row["rail_blocks"] = blocks
            live[lid] = row
        state["live"] = live

    return race_state.mutate_state(_mutate)


def apply_measure_result(
    lane_id: str,
    *,
    device_id: str = "",
    blocks: int = 0,
    path_m: float = 0.0,
) -> dict[str, Any]:
    """HTTP callback from Lua when a measured lap finishes."""

    def _mutate(state: dict[str, Any]) -> None:
        measure = state.get("measure")
        if not isinstance(measure, dict):
            measure = empty_measure()
            state["measure"] = measure
        lanes = measure.get("lanes")
        if not isinstance(lanes, dict):
            lanes = {}
            measure["lanes"] = lanes
        lid = str(lane_id or "").strip()
        if not lid:
            # Resolve via device name if needed.
            for entry in state.get("assignments") or []:
                if str(entry.get("device_name") or "") == str(device_id):
                    lid = str(entry.get("lane_id") or "")
                    break
        if not lid:
            logger.warning("[arena_measure] missing lane_id device=%s", device_id)
            return
        row = lanes.get(lid) or {
            "lane_id": lid,
            "lane_name": "",
            "cyclist": "",
            "device_name": device_id or "",
        }
        row["blocks"] = int(blocks)
        row["path_m"] = round(float(path_m), 3)
        row["done"] = True
        if device_id:
            row["device_name"] = device_id
        lanes[lid] = row
        measure["summary"] = _summarize(lanes)
        if measure.get("summary", {}).get("complete"):
            measure["active"] = False
            measure["finished_at"] = time.time()
            logger.info(
                "[arena_measure] complete equal=%s median_blocks=%s",
                measure["summary"].get("blocks_equal"),
                measure["summary"].get("median_blocks"),
            )

    return race_state.mutate_state(_mutate)
