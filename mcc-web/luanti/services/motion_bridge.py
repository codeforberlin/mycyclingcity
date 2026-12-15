# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import json
import time
from typing import Any

from django.conf import settings

from config.logger_utils import get_logger
from iot.models import Device, DeviceGameRealtimeBinding
from luanti.models import LuantiSession
from luanti.services.arena import motion_tick_command

logger = get_logger("luanti")


def _max_hz() -> float:
    return max(1.0, float(getattr(settings, "LUANTI_MOTION_MAX_HZ", 15) or 15))


def _stale_ms() -> int:
    return int(getattr(settings, "LUANTI_MOTION_STALE_MS", 800) or 800)


def resolve_binding(device_name: str, session_id: str) -> DeviceGameRealtimeBinding | None:
    try:
        device = Device.objects.get(name__iexact=device_name)
    except Device.DoesNotExist:
        return None
    binding = (
        DeviceGameRealtimeBinding.objects.filter(
            device=device,
            is_active=True,
            game_session_id=session_id,
        )
        .select_related("arena_lane", "luanti_session")
        .order_by("-created_at")
        .first()
    )
    if not binding or not binding.is_currently_active():
        return None
    return binding


def session_allows_motion(session_id: str) -> bool:
    """Allow motion for open Luanti sessions; synthetic ids (arena-lane-*) always pass."""
    from django.core.exceptions import ValidationError

    sid = (session_id or "").strip()
    if not sid:
        return False
    # Arena bindings without a live LuantiSession use "arena-lane-{pk}".
    if sid.startswith("arena-lane-"):
        return True
    try:
        session = LuantiSession.objects.get(pk=sid)
    except (LuantiSession.DoesNotExist, ValueError, ValidationError, TypeError):
        return True
    return session.status in LuantiSession.OPEN_STATUSES


def build_motion_tick(envelope: dict[str, Any], binding: DeviceGameRealtimeBinding) -> dict:
    speed = float(envelope.get("speed_mps") or 0.0)
    speed = max(0.0, min(speed, float(binding.max_speed_mps or 6.0)))
    steering = float(envelope.get("steering_deg") or 0.0) * float(binding.steering_gain or 1.0)
    lane_id = binding.arena_lane_id
    if lane_id is None and envelope.get("lane_id") is not None:
        lane_id = envelope.get("lane_id")
    direction = envelope.get("direction")
    start = envelope.get("start")
    if binding.arena_lane_id and binding.arena_lane:
        lane = binding.arena_lane
        if direction is None:
            direction = [lane.direction_x, lane.direction_y, lane.direction_z]
        if start is None:
            start = [lane.start_x, lane.start_y, lane.start_z]
    extra: dict[str, Any] = {}
    if direction is not None:
        extra["direction"] = direction
    if start is not None:
        extra["start"] = start
    dt = envelope.get("dt")
    if dt is not None:
        extra["dt"] = float(dt)
    return motion_tick_command(
        device_id=str(envelope.get("device_id") or ""),
        speed_mps=speed,
        steering_deg=steering,
        lane_id=lane_id,
        target_kind=binding.target_kind,
        entity_name=binding.entity_name or "carts:cart",
        game_session_id=str(envelope.get("game_session_id") or ""),
        motion_profile=str(envelope.get("motion_profile") or ""),
        seq=envelope.get("seq"),
        **extra,
    )


class MotionCoalescer:
    def __init__(self) -> None:
        self._last_sent: dict[str, float] = {}
        self._min_interval = 1.0 / _max_hz()

    def should_send(self, device_id: str) -> bool:
        now = time.monotonic()
        last = self._last_sent.get(device_id, 0.0)
        if now - last < self._min_interval:
            return False
        self._last_sent[device_id] = now
        return True


def envelope_fresh(envelope: dict[str, Any]) -> bool:
    server_ts = envelope.get("server_ts_ms")
    if server_ts is None:
        return True
    age_ms = int(time.time() * 1000) - int(server_ts)
    return age_ms <= _stale_ms()


def handle_motion_message(
    raw: str,
    *,
    coalescer: MotionCoalescer,
    push,
) -> bool:
    try:
        envelope = json.loads(raw)
    except json.JSONDecodeError:
        return False
    if not envelope_fresh(envelope):
        return False
    device_name = str(envelope.get("device_id") or "")
    session_id = str(envelope.get("game_session_id") or "")
    if not device_name or not session_id:
        return False
    if not session_allows_motion(session_id):
        return False
    if not coalescer.should_send(device_name):
        return False
    binding = resolve_binding(device_name, session_id)
    if binding is None:
        return False
    # Arena carts must not move until the operator presses Start (race running).
    if (
        binding.target_kind == DeviceGameRealtimeBinding.TARGET_ARENA_LANE
        or binding.arena_lane_id
    ):
        from luanti.services.arena_race import state as race_state

        if race_state.load_state().get("status") != race_state.STATUS_RUNNING:
            return False
    tick = build_motion_tick(envelope, binding)
    push(tick)
    return True