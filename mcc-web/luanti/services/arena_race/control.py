# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    control.py
# @note    Operator-facing Init / Start / Stop / Reset for Luanti arena races.

from __future__ import annotations

import time
from typing import Any

from django.utils.translation import gettext as _

from luanti.consumers import LuantiEventConsumer
from luanti.models import LuantiArenaAssignment, LuantiArenaMotionSettings
from luanti.services.arena import cart_command, clear_all_carts_command
from luanti.services.arena_assign import ensure_assignment_bindings
from luanti.services.arena_race import state as race_state
from luanti.services.arena_race.hud import push_race_hud
from luanti.services.arena_race.race_modes import (
    MODE_LABELS,
    VALID_RACE_MODES,
    default_race_mode,
    default_target_laps,
    default_time_limit_seconds,
    normalize_race_mode,
    time_limit_minutes_for_ui,
    uses_laps,
    uses_time_limit,
)


class ArenaRaceError(Exception):
    """Invalid race control request."""


def _assignments_from_db() -> list[dict[str, Any]]:
    rows = (
        LuantiArenaAssignment.objects.select_related("lane", "device", "luanti_account")
        .filter(cyclist_user_id__gt="")
        .order_by("lane__sort_order", "lane__name")
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        if not row.device_id:
            continue
        lane = row.lane
        out.append(
            {
                "lane_id": str(lane.pk),
                "lane_name": lane.name,
                "cyclist": row.cyclist_user_id,
                "device_name": row.device.name if row.device_id else "",
                "luanti_login": (
                    row.luanti_account.login_name if row.luanti_account_id else ""
                ),
                "sim_rate_mps": float(row.sim_rate_mps or 0),
                "finish_x_min": lane.finish_x_min,
                "finish_x_max": lane.finish_x_max,
                "finish_z_trigger": lane.finish_z_trigger,
                "finish_z_min": lane.finish_z_min,
                "finish_z_max": lane.finish_z_max,
                "start": [lane.start_x, lane.start_y, lane.start_z],
                "direction": [lane.direction_x, lane.direction_y, lane.direction_z],
            }
        )
    return out


def sync_assignments_into_state() -> list[dict[str, Any]]:
    assignments = _assignments_from_db()
    race_state.update_state(assignments=assignments)
    return assignments


def _push_race_config(assignments: list[dict[str, Any]], settings_obj: LuantiArenaMotionSettings) -> None:
    lanes_cfg = []
    for entry in assignments:
        lanes_cfg.append(
            {
                "lane_id": entry["lane_id"],
                "device_id": entry.get("device_name") or entry["lane_id"],
                "finish_x_min": entry.get("finish_x_min"),
                "finish_x_max": entry.get("finish_x_max"),
                "finish_z_trigger": entry.get("finish_z_trigger"),
                "finish_z_min": entry.get("finish_z_min"),
                "finish_z_max": entry.get("finish_z_max"),
                "lap_cooldown_s": float(settings_obj.lap_cooldown_seconds or 3.0),
            }
        )
    LuantiEventConsumer.push_to_all_sync(
        {
            "type": "RACE_CONFIG",
            "lanes": lanes_cfg,
            "target_laps": int(settings_obj.target_laps or default_target_laps()),
            "race_mode": normalize_race_mode(settings_obj.race_mode),
        }
    )


def _spawn_assigned_carts(
    assignments: list[dict[str, Any]],
    settings_obj: LuantiArenaMotionSettings,
    *,
    clear_arena_first: bool = False,
) -> None:
    clear_payload = clear_all_carts_command() if clear_arena_first else None
    for index, entry in enumerate(assignments):
        extra: dict[str, Any] = {}
        if clear_payload is not None and index == 0:
            # Arena wipe + first spawn in one message (processed atomically in Lua).
            extra["clear_first"] = True
            extra["clear"] = {
                key: value
                for key, value in clear_payload.items()
                if key not in {"type", "op"}
            }
        LuantiEventConsumer.push_to_all_sync(
            cart_command(
                "spawn",
                lane_id=entry["lane_id"],
                device_id=entry.get("device_name") or entry["lane_id"],
                start=entry["start"],
                direction=entry["direction"],
                speed=settings_obj.default_speed,
                nametag=entry.get("cyclist") or "",
                label_mode=settings_obj.cart_label_mode or "name_only",
                **extra,
            )
        )


def _stop_all_carts(assignments: list[dict[str, Any]]) -> None:
    for entry in assignments:
        LuantiEventConsumer.push_to_all_sync(
            {
                "type": "MOTION_TICK",
                "device_id": entry.get("device_name") or entry["lane_id"],
                "lane_id": entry["lane_id"],
                "speed_mps": 0,
                "direction": entry.get("direction") or [1, 0, 0],
            }
        )


def _reset_device_sessions(assignments: list[dict[str, Any]], settings_obj: LuantiArenaMotionSettings) -> None:
    from api.services.device_display import (
        push_display_to_named_devices,
        unlock_devices_by_names,
    )
    from api.services.device_session import end_game_round_device_sessions

    mapping = {
        str(e["device_name"]): str(e["cyclist"])
        for e in assignments
        if e.get("device_name") and e.get("cyclist")
    }
    if not mapping:
        return
    if settings_obj.end_device_sessions_on_race_start:
        end_game_round_device_sessions(mapping, reason="luanti_arena_race_start")
    unlock_devices_by_names(mapping.keys(), reason="luanti_arena_race_start")
    push_display_to_named_devices(mapping.keys())


def persist_race_options(
    *,
    race_mode: str | None = None,
    target_laps: int | None = None,
    time_limit_minutes: float | None = None,
    continue_after_finish: bool | None = None,
) -> dict[str, Any]:
    settings_obj = LuantiArenaMotionSettings.get_solo()
    st = race_state.load_state()
    if st.get("status") == race_state.STATUS_RUNNING:
        raise ArenaRaceError(_("Rennen läuft — Modus erst nach Stop ändern."))

    updates: dict[str, Any] = {}
    if race_mode is not None:
        mode = str(race_mode).strip().lower()
        if mode not in VALID_RACE_MODES:
            raise ArenaRaceError(_("Unbekannter Rennmodus: %(m)s") % {"m": race_mode})
        settings_obj.race_mode = mode
        updates["race_mode"] = mode
    if target_laps is not None and str(target_laps).strip() != "":
        laps = max(1, min(99, int(target_laps)))
        settings_obj.target_laps = laps
        updates["target_laps"] = laps
    if time_limit_minutes is not None and str(time_limit_minutes).strip() != "":
        seconds = max(30, int(float(time_limit_minutes) * 60))
        settings_obj.time_limit_seconds = seconds
        updates["time_limit_seconds"] = seconds
    if continue_after_finish is not None:
        settings_obj.continue_after_finish = bool(continue_after_finish)
        updates["continue_after_finish"] = bool(continue_after_finish)
    settings_obj.save()
    if updates:
        return race_state.update_state(**updates, last_error="")
    return race_state.load_state()


def request_init() -> dict[str, Any]:
    st = race_state.load_state()
    if st.get("status") == race_state.STATUS_RUNNING:
        raise ArenaRaceError(_("Rennen läuft — zuerst Stop."))
    settings_obj = LuantiArenaMotionSettings.get_solo()
    if not settings_obj.enabled:
        raise ArenaRaceError(_("Arena ist deaktiviert (Arena-Einstellungen)."))
    assignments = sync_assignments_into_state()
    if not assignments:
        raise ArenaRaceError(_("Zuerst Radler und Gerät zuweisen, dann Init."))
    ensure_assignment_bindings()
    # Clear leftover carts then spawn in one WS command (first spawn carries clear).
    _spawn_assigned_carts(assignments, settings_obj, clear_arena_first=True)
    _push_race_config(assignments, settings_obj)
    return race_state.update_state(
        initialized=True,
        result={},
        live={},
        last_error="",
        finished_at=None,
    )


def request_start(
    *,
    sim_distance: bool = False,
    api_live_pulse: bool = False,
    sim_run_mode: str = "",
    timer_limit_seconds: int | None = None,
) -> dict[str, Any]:
    settings_obj = LuantiArenaMotionSettings.get_solo()
    st = race_state.load_state()
    if st.get("status") == race_state.STATUS_RUNNING:
        raise ArenaRaceError(_("Rennen läuft bereits."))
    if not st.get("initialized"):
        raise ArenaRaceError(_("Zuerst Init drücken (Loren auf die Schienen setzen)."))
    assignments = sync_assignments_into_state()
    if not assignments:
        raise ArenaRaceError(_("Zuerst Radler und Gerät zuweisen, dann Init."))
    ensure_assignment_bindings()

    if sim_distance and api_live_pulse:
        raise ArenaRaceError(_("Simulation und API-Live schließen sich aus."))

    run_mode = str(sim_run_mode or "").strip().lower()
    if run_mode not in ("", "laps", "timer"):
        raise ArenaRaceError(_("Unbekannter Sim-Laufmodus: %(m)s") % {"m": sim_run_mode})
    # Keep timer seconds as UI draft even for lap runs (tick only uses them in timer mode).
    try:
        limit_s = max(1, min(3600, int(timer_limit_seconds or 60)))
    except (TypeError, ValueError):
        limit_s = 60

    _reset_device_sessions(assignments, settings_obj)
    _push_race_config(assignments, settings_obj)

    live: dict[str, Any] = {}
    for entry in assignments:
        live[entry["lane_id"]] = {
            "cyclist": entry["cyclist"],
            "lap": 1,
            "km": 0.0,
            "velos": 0,
            "speed_kmh": 0.0,
            "place": None,
            "finished": False,
            "finish_time_s": None,
            "distance_m": 0.0,
            "rail_blocks": 0,
        }

    return race_state.update_state(
        status=race_state.STATUS_RUNNING,
        race_mode=normalize_race_mode(settings_obj.race_mode),
        target_laps=int(settings_obj.target_laps or default_target_laps()),
        time_limit_seconds=int(settings_obj.time_limit_seconds or default_time_limit_seconds()),
        continue_after_finish=bool(settings_obj.continue_after_finish),
        sim_distance=bool(sim_distance),
        api_live_pulse=bool(api_live_pulse),
        sim_run_mode=run_mode,
        timer_limit_seconds=limit_s,
        assignments=assignments,
        live=live,
        result={},
        started_at=time.time(),
        finished_at=None,
        last_error="",
    )


def request_stop() -> dict[str, Any]:
    st = race_state.load_state()
    assignments = st.get("assignments") or []
    _stop_all_carts(assignments)
    push_race_hud(st, clear=True)
    return race_state.update_state(
        status=race_state.STATUS_IDLE,
        sim_distance=False,
        api_live_pulse=False,
        last_error="",
    )


def request_clear_all() -> dict[str, Any]:
    st = race_state.load_state()
    if st.get("status") == race_state.STATUS_RUNNING:
        raise ArenaRaceError(_("Rennen läuft — zuerst Stop, dann Reset."))
    LuantiEventConsumer.push_to_all_sync(clear_all_carts_command())
    push_race_hud(st, clear=True)
    LuantiEventConsumer.push_to_all_sync({"type": "RACE_CONFIG", "lanes": [], "clear": True})
    return race_state.update_state(
        initialized=False,
        live={},
        result={},
        started_at=None,
        finished_at=None,
        last_error="",
        status=race_state.STATUS_IDLE,
        sim_distance=False,
        api_live_pulse=False,
    )


def get_status() -> dict[str, Any]:
    settings_obj = LuantiArenaMotionSettings.get_solo()
    st = race_state.load_state()
    # Prefer DB options when idle; during a race use the snapshot in race state.
    # continue_after_finish UI always follows DB so the checkbox stays sticky after reload.
    if st.get("status") == race_state.STATUS_IDLE:
        race_mode = normalize_race_mode(settings_obj.race_mode or st.get("race_mode"))
        target_laps = int(settings_obj.target_laps or default_target_laps())
        time_limit_seconds = int(settings_obj.time_limit_seconds or default_time_limit_seconds())
    else:
        race_mode = normalize_race_mode(st.get("race_mode"))
        target_laps = int(st.get("target_laps") or default_target_laps())
        time_limit_seconds = int(st.get("time_limit_seconds") or default_time_limit_seconds())
    continue_after_finish = bool(settings_obj.continue_after_finish)

    # DB assignments are source of truth for the control UI (race JSON can be stale
    # after clear / auto-assign with no pairs). Live metrics still come from race state.
    from luanti.services.arena_assign import lane_cards_for_control

    db_cards = lane_cards_for_control()
    lane_cards = []
    for card in db_cards:
        lane_id = str(card.get("lane_id"))
        live = (st.get("live") or {}).get(lane_id) or {}
        lane_cards.append(
            {
                **card,
                "cyclist": card.get("cyclist") or "",
                "device_name": card.get("device_name") or "",
                "live": live,
            }
        )

    remaining_s = None
    sim_run_mode = str(st.get("sim_run_mode") or "")
    timer_limit = st.get("timer_limit_seconds")
    if (
        sim_run_mode == "timer"
        and st.get("started_at")
        and timer_limit is not None
        and st.get("status") == race_state.STATUS_RUNNING
    ):
        try:
            limit = max(1, int(timer_limit))
        except (TypeError, ValueError):
            limit = 0
        elapsed = time.time() - float(st["started_at"])
        remaining_s = max(0, limit - int(elapsed))
    elif uses_time_limit(race_mode) and st.get("started_at") and st.get("status") == race_state.STATUS_RUNNING:
        elapsed = time.time() - float(st["started_at"])
        remaining_s = max(0, time_limit_seconds - int(elapsed))

    return {
        "status": st.get("status", race_state.STATUS_IDLE),
        "race_mode": race_mode,
        "race_mode_label": MODE_LABELS.get(race_mode, MODE_LABELS[default_race_mode()]),
        "race_modes": [{"id": mid, "label": lab} for mid, lab in MODE_LABELS.items()],
        "target_laps": target_laps,
        "time_limit_seconds": time_limit_seconds,
        "time_limit_minutes": time_limit_minutes_for_ui(time_limit_seconds),
        "uses_laps": uses_laps(race_mode),
        "uses_time_limit": uses_time_limit(race_mode),
        "continue_after_finish": continue_after_finish,
        "sim_distance": bool(st.get("sim_distance", False)),
        "api_live_pulse": bool(st.get("api_live_pulse", False)),
        "sim_run_mode": sim_run_mode,
        "timer_limit_seconds": timer_limit,
        "initialized": bool(st.get("initialized", False)),
        "enabled": bool(settings_obj.enabled),
        "last_error": st.get("last_error") or "",
        "worker_heartbeat": st.get("worker_heartbeat"),
        "lane_cards": lane_cards,
        "result": st.get("result") or {},
        "remaining_s": remaining_s,
        "started_at": st.get("started_at"),
        "clear_aabb_set": settings_obj.clear_aabb() is not None,
        "measure": st.get("measure")
        if isinstance(st.get("measure"), dict)
        else {
            "active": False,
            "lanes": {},
            "summary": None,
        },
    }
