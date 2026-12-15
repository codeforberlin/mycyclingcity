# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    tick.py
# @note    Race loop: live metrics, time limit, ranking, HUD push.

from __future__ import annotations

import time
from typing import Any

from config.logger_utils import get_logger
from luanti.services.arena_race import state as race_state
from luanti.services.arena_race.control import _stop_all_carts
from luanti.services.arena_race.hud import push_race_hud
from luanti.services.arena_race.metrics import session_metrics_for_assignment
from luanti.services.arena_race.race_modes import (
    announce_dual_winners,
    normalize_race_mode,
    ranks_by_velos,
    uses_laps,
    uses_time_limit,
)

logger = get_logger("luanti")


def _assignment_map(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(a.get("lane_id")): a for a in (state.get("assignments") or [])}


def _recompute_places(state: dict[str, Any]) -> None:
    live = state.get("live") or {}
    mode = normalize_race_mode(state.get("race_mode"))
    rows = []
    for lane_id, entry in live.items():
        rows.append((str(lane_id), entry))
    if str(state.get("sim_run_mode") or "") == "timer":
        # Timed sim: rank by rail path distance (1 block ≈ 1 m).
        rows.sort(
            key=lambda item: (
                -float(item[1].get("distance_m") or 0),
                -int(item[1].get("rail_blocks") or 0),
            )
        )
    elif ranks_by_velos(mode):
        rows.sort(
            key=lambda item: (
                -int(item[1].get("velos") or 0),
                -float(item[1].get("km") or 0),
            )
        )
    else:
        # Laps: finished first by finish time, then by lap desc / km
        def laps_key(item):
            e = item[1]
            finished = bool(e.get("finished"))
            finish_t = e.get("finish_time_s")
            return (
                0 if finished else 1,
                float(finish_t) if finished and finish_t is not None else 1e18,
                -int(e.get("lap") or 0),
                -float(e.get("km") or 0),
            )

        rows.sort(key=laps_key)
    for index, (lane_id, entry) in enumerate(rows, start=1):
        entry["place"] = index
        live[lane_id] = entry
    state["live"] = live


def _build_result(state: dict[str, Any]) -> dict[str, Any]:
    live = state.get("live") or {}
    mode = normalize_race_mode(state.get("race_mode"))
    lanes = []
    for lane_id, entry in live.items():
        lanes.append(
            {
                "lane_id": lane_id,
                "cyclist": entry.get("cyclist") or "",
                "place": entry.get("place"),
                "velos": entry.get("velos", 0),
                "km": entry.get("km", 0),
                "lap": entry.get("lap"),
                "finish_time_s": entry.get("finish_time_s"),
                "finished": bool(entry.get("finished")),
            }
        )
    lanes.sort(key=lambda r: (r.get("place") is None, r.get("place") or 999))
    time_winner = None
    velo_winner = None
    if lanes:
        if ranks_by_velos(mode):
            velo_winner = max(lanes, key=lambda r: (int(r.get("velos") or 0), float(r.get("km") or 0)))
            time_winner = velo_winner
        else:
            finished = [r for r in lanes if r.get("finished")]
            if finished:
                time_winner = min(
                    finished,
                    key=lambda r: float(r.get("finish_time_s") if r.get("finish_time_s") is not None else 1e18),
                )
            else:
                time_winner = lanes[0]
            velo_winner = max(lanes, key=lambda r: (int(r.get("velos") or 0), float(r.get("km") or 0)))
    result = {
        "mode": mode,
        "lanes": lanes,
        "time_winner": time_winner,
        "velo_winner": velo_winner if announce_dual_winners(mode) or ranks_by_velos(mode) else None,
    }
    return result


def _complete_race(state: dict[str, Any], *, reason: str) -> None:
    _recompute_places(state)
    state["result"] = _build_result(state)
    state["finished_at"] = time.time()
    continue_after = bool(state.get("continue_after_finish"))
    if continue_after:
        # Keep status running until operator Stop; carts keep moving.
        logger.info("[luanti_arena_race] race complete (%s) soft-finish", reason)
    else:
        _stop_all_carts(state.get("assignments") or [])
        state["status"] = race_state.STATUS_IDLE
        state["sim_distance"] = False
        state["api_live_pulse"] = False
        logger.info("[luanti_arena_race] race complete (%s) hard-stop", reason)


# Ignore finish crossings shortly after Start (spawn often sits in/near finish).
LAP_START_GRACE_SECONDS = 8.0


def apply_lap_event(lane_id: str, *, device_id: str = "") -> dict[str, Any]:
    """HTTP/bridge callback when a cart crosses the finish band."""

    def mutator(state: dict[str, Any]) -> None:
        if state.get("status") != race_state.STATUS_RUNNING:
            return
        # Timed sim ranks by distance; ignore finish crossings for lap counting.
        if str(state.get("sim_run_mode") or "") == "timer":
            return
        mode = normalize_race_mode(state.get("race_mode"))
        if not uses_laps(mode):
            return
        started_at = state.get("started_at")
        if started_at is not None:
            if (time.time() - float(started_at)) < LAP_START_GRACE_SECONDS:
                return
        lid = str(lane_id)
        live = state.setdefault("live", {})
        entry = live.get(lid)
        if entry is None:
            # Try match by device
            for aid, aentry in _assignment_map(state).items():
                if device_id and aentry.get("device_name") == device_id:
                    lid = aid
                    entry = live.get(lid)
                    break
        if entry is None:
            entry = {"cyclist": "", "lap": 1, "finished": False}
            live[lid] = entry
        if entry.get("finished"):
            return
        target = int(state.get("target_laps") or 1)
        current = int(entry.get("lap") or 1)
        # Same as Minecraft: crossing while already on the last lap finishes;
        # otherwise advance lap counter.
        if current >= target:
            entry["finished"] = True
            if state.get("started_at"):
                entry["finish_time_s"] = time.time() - float(state["started_at"])
            live[lid] = entry
            state["live"] = live
            assigns = state.get("assignments") or []
            if assigns and all(
                bool((live.get(str(a.get("lane_id"))) or {}).get("finished")) for a in assigns
            ):
                _complete_race(state, reason="all_laps")
            else:
                _recompute_places(state)
            return
        entry["lap"] = current + 1
        live[lid] = entry
        state["live"] = live
        _recompute_places(state)

    return race_state.mutate_state(mutator)


def race_tick_once() -> dict[str, Any]:
    def mutator(state: dict[str, Any]) -> None:
        state["worker_heartbeat"] = time.time()
        if state.get("status") != race_state.STATUS_RUNNING:
            return

        assignments = state.get("assignments") or []
        live = state.setdefault("live", {})
        for entry in assignments:
            lane_id = str(entry.get("lane_id"))
            metrics = session_metrics_for_assignment(entry)
            row = live.get(lane_id) or {
                "cyclist": entry.get("cyclist") or "",
                "lap": 1,
                "finished": False,
            }
            row["cyclist"] = entry.get("cyclist") or row.get("cyclist") or ""
            row["km"] = metrics["km"]
            row["velos"] = metrics["velos"]
            row["speed_kmh"] = metrics["speed_kmh"]
            live[lane_id] = row
        state["live"] = live
        _recompute_places(state)

        mode = normalize_race_mode(state.get("race_mode"))
        started_at = state.get("started_at")
        # Sim timed run: stop after timer_limit_seconds, keep distance_m ranking.
        timer_limit = state.get("timer_limit_seconds")
        if (
            str(state.get("sim_run_mode") or "") == "timer"
            and started_at
            and timer_limit is not None
        ):
            try:
                limit = max(1, int(timer_limit))
            except (TypeError, ValueError):
                limit = 0
            elapsed = time.time() - float(started_at)
            if limit > 0 and elapsed >= limit:
                for lane_id, row in live.items():
                    row["finished"] = True
                    row["finish_time_s"] = float(limit)
                    live[lane_id] = row
                state["live"] = live
                _complete_race(state, reason="sim_timer")
                return

        if uses_time_limit(mode) and started_at:
            elapsed = time.time() - float(started_at)
            limit = int(state.get("time_limit_seconds") or 0)
            if limit > 0 and elapsed >= limit:
                for lane_id, row in live.items():
                    row["finished"] = True
                    row["finish_time_s"] = limit
                    live[lane_id] = row
                state["live"] = live
                _complete_race(state, reason="time_limit")

    state = race_state.mutate_state(mutator)
    if state.get("status") == race_state.STATUS_RUNNING or state.get("result"):
        try:
            from luanti.models import LuantiArenaMotionSettings

            settings_obj = LuantiArenaMotionSettings.get_solo()
            if settings_obj.rider_hud_enabled or settings_obj.spectator_board_enabled:
                push_race_hud(state)
        except Exception:
            logger.exception("[luanti_arena_race] HUD push failed")
    return state
