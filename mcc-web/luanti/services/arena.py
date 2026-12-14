# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import math

from luanti.models import LuantiArenaLane, LuantiArenaMotionSettings


def build_arena_state() -> dict:
    settings = LuantiArenaMotionSettings.get_solo()
    lanes = []
    for lane in LuantiArenaLane.objects.filter(enabled=True).order_by("sort_order", "name"):
        lanes.append(
            {
                "id": lane.pk,
                "name": lane.name,
                "start": [lane.start_x, lane.start_y, lane.start_z],
                "direction": [lane.direction_x, lane.direction_y, lane.direction_z],
                "account": lane.assigned_account.login_name if lane.assigned_account_id else None,
            }
        )
    return {
        "ok": True,
        "enabled": settings.enabled,
        "default_speed": settings.default_speed,
        "lanes": lanes,
    }


def cart_command(op: str, **kwargs) -> dict:
    """Build a WebSocket cart command for the Lua bridge."""
    return {"type": "CART_COMMAND", "op": op, **kwargs}


def _lane_sweep_positions(
    lane: LuantiArenaLane,
    *,
    track_length: float,
    step: float,
) -> list[list[float]]:
    """Spawn + samples along ±direction so clear reaches carts far down the rails."""
    sx = float(lane.start_x)
    sy = float(lane.start_y)
    sz = float(lane.start_z)
    dx = float(lane.direction_x)
    dy = float(lane.direction_y)
    dz = float(lane.direction_z)
    length = math.sqrt(dx * dx + dy * dy + dz * dz)
    if length < 1e-6:
        dx, dy, dz = 1.0, 0.0, 0.0
        length = 1.0
    dx, dy, dz = dx / length, dy / length, dz / length

    positions: list[list[float]] = [[sx, sy, sz]]
    # Slight vertical samples help if carts sit on rail y vs spawn y.
    positions.append([sx, sy + 1.0, sz])
    positions.append([sx, sy - 1.0, sz])

    t = float(step)
    while t <= track_length + 1e-6:
        positions.append([sx + dx * t, sy + dy * t, sz + dz * t])
        positions.append([sx - dx * t, sy - dy * t, sz - dz * t])
        t += step
    return positions


def clear_all_carts_command(
    *,
    radius: float = 48.0,
    track_length: float = 160.0,
    step: float = 12.0,
    entity_name: str = "carts:cart",
) -> dict:
    """CART_COMMAND clear: prefer arena AABB from settings, else lane sweep."""
    settings = LuantiArenaMotionSettings.get_solo()
    aabb = settings.clear_aabb()
    base = {
        "entity_name": entity_name or "carts:cart",
        "entity_names": ["carts:cart"],
        "radius": float(radius),
    }
    if aabb is not None:
        min_x, min_y, min_z, max_x, max_y, max_z = aabb
        return cart_command(
            "clear",
            aabb={
                "min": [min_x, min_y, min_z],
                "max": [max_x, max_y, max_z],
            },
            include_players=False,
            **base,
        )

    positions: list[list[float]] = []
    seen: set[tuple[float, float, float]] = set()
    # Include disabled lanes so leftover carts from old configs are removed.
    for lane in LuantiArenaLane.objects.all().order_by("sort_order", "name"):
        for pos in _lane_sweep_positions(lane, track_length=track_length, step=step):
            key = (round(pos[0], 1), round(pos[1], 1), round(pos[2], 1))
            if key in seen:
                continue
            seen.add(key)
            positions.append(pos)
    return cart_command(
        "clear",
        positions=positions,
        track_length=float(track_length),
        include_players=True,
        **base,
    )


def motion_tick_command(**kwargs) -> dict:
    """High-frequency motion tick for arena / vehicles (MQTT motion bridge)."""
    return {"type": "MOTION_TICK", **kwargs}
