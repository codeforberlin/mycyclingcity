# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    hud.py
# @note    Build and push RACE_HUD snapshots to mcc_bridge (rider + watch board).

from __future__ import annotations

from typing import Any

from luanti.consumers import LuantiEventConsumer
from luanti.services.arena_race.race_modes import (
    MODE_VELOS,
    normalize_race_mode,
    show_velos_live,
    show_velos_on_finish,
    uses_laps,
    uses_time_limit,
)


def _mode_letter(race_mode: str) -> str:
    return "V" if normalize_race_mode(race_mode) == MODE_VELOS else "R"


def _format_remaining_mmss(remaining_s: int) -> str:
    remaining = max(0, int(remaining_s))
    minutes, seconds = divmod(remaining, 60)
    return f"{minutes}:{seconds:02d}"


def live_hud_header(
    race_mode: str,
    *,
    frozen: bool,
    remaining_s: int | None = None,
) -> str:
    letter = _mode_letter(race_mode)
    if frozen:
        return f"- {letter} ERGEBNIS -"
    if normalize_race_mode(race_mode) == MODE_VELOS:
        if remaining_s is not None:
            return f"- {letter} {_format_remaining_mmss(remaining_s)} -"
        return f"- {letter} VELOS -"
    return f"- {letter} LIVE -"


def build_race_hud_payload(state: dict[str, Any]) -> dict[str, Any]:
    """Serialize live + board lines for Lua HUD."""
    race_mode = normalize_race_mode(state.get("race_mode"))
    frozen = bool(state.get("result")) and state.get("status") != "running"
    if state.get("status") == "idle" and state.get("result"):
        frozen = True
    remaining_s = None
    ends_at = None
    if uses_time_limit(race_mode) and state.get("started_at") and state.get("status") == "running":
        import time

        started = float(state["started_at"])
        limit = int(state.get("time_limit_seconds") or 0)
        ends_at = started + limit if limit > 0 else None
        elapsed = time.time() - started
        remaining_s = max(0, limit - int(elapsed))

    header = live_hud_header(race_mode, frozen=frozen, remaining_s=remaining_s)
    live = state.get("live") or {}
    assignments = state.get("assignments") or []
    lines: list[dict[str, Any]] = []
    for entry in assignments:
        lane_id = str(entry.get("lane_id") or "")
        live_row = live.get(lane_id) or live.get(int(lane_id) if lane_id.isdigit() else lane_id) or {}
        # live keys are string lane ids
        if not live_row:
            for key, val in live.items():
                if str(key) == lane_id:
                    live_row = val
                    break
        row = {
            "lane_id": lane_id,
            "lane_name": entry.get("lane_name") or "",
            "cyclist": entry.get("cyclist") or "",
            "luanti_login": entry.get("luanti_login") or "",
            "place": live_row.get("place"),
            "lap": live_row.get("lap"),
            "target_laps": state.get("target_laps"),
            "km": live_row.get("km", 0),
            "speed_kmh": live_row.get("speed_kmh", 0),
            "finished": bool(live_row.get("finished")),
            "finish_time_s": live_row.get("finish_time_s"),
        }
        if show_velos_live(race_mode) or (frozen and show_velos_on_finish(race_mode)):
            row["velos"] = live_row.get("velos", 0)
        lines.append(row)

    # Stable board order by place then lane name
    def sort_key(line: dict[str, Any]):
        place = line.get("place")
        return (place is None, place or 999, str(line.get("lane_name") or ""))

    lines.sort(key=sort_key)

    return {
        "type": "RACE_HUD",
        "enabled": True,
        "header": header,
        "race_mode": race_mode,
        "status": state.get("status"),
        "frozen": frozen,
        "uses_laps": uses_laps(race_mode),
        "uses_time_limit": uses_time_limit(race_mode),
        "remaining_s": remaining_s,
        "ends_at": ends_at,
        "rider_hud_enabled": True,
        "spectator_board_enabled": True,
        "lines": lines,
    }


def push_race_hud(state: dict[str, Any], *, clear: bool = False) -> None:
    if clear:
        LuantiEventConsumer.push_to_all_sync(
            {"type": "RACE_HUD", "enabled": False, "clear": True, "lines": []}
        )
        return
    LuantiEventConsumer.push_to_all_sync(build_race_hud_payload(state))
