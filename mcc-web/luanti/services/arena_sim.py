# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import time
from typing import Any

from django.utils.translation import gettext_lazy as _

from config.logger_utils import get_logger
from iot.models import DeviceConfiguration, DeviceGameRealtimeBinding
from iot.mqtt.motion_publish import build_motion_envelope, publish_device_motion
from luanti.models import LuantiArenaMotionSettings
from luanti.services.arena_assign import (
    ArenaAssignError,
    assignments_for_sim,
    open_luanti_session,
)

logger = get_logger("luanti")


def get_sim_status() -> dict[str, Any]:
    motion = LuantiArenaMotionSettings.get_solo()
    cards = []
    for row in assignments_for_sim():
        cards.append(
            {
                "lane_id": str(row.lane_id),
                "lane_name": row.lane.name,
                "cyclist": row.cyclist_user_id,
                "device_name": row.device.name if row.device_id else "",
                "luanti_label": row.luanti_account.label if row.luanti_account_id else "",
                "sim_rate_mps": float(row.sim_rate_mps),
                "sim_rate_kmh": float(row.sim_rate_mps) * 3.6,
            }
        )
    status_label = "idle"
    if motion.sim_active and motion.sim_mode == LuantiArenaMotionSettings.SIM_MODE_SIM:
        status_label = "running"
    elif motion.sim_active and motion.sim_mode == LuantiArenaMotionSettings.SIM_MODE_LIVE:
        status_label = "running"
    from luanti.services.arena_measure import get_measure_status

    return {
        "status": status_label,
        "sim_mode": motion.sim_mode,
        "sim_active": motion.sim_active,
        "enabled": motion.enabled,
        "lane_cards": cards,
        "last_error": motion.sim_last_error or "",
        "measure": get_measure_status(),
    }


def stop_sim_run(*, error: str = "") -> None:
    motion = LuantiArenaMotionSettings.get_solo()
    motion.sim_active = False
    motion.sim_mode = ""
    motion.sim_last_error = error or ""
    motion.save(update_fields=["sim_active", "sim_mode", "sim_last_error", "updated_at"])


def start_sim_run(mode: str) -> None:
    motion = LuantiArenaMotionSettings.get_solo()
    if not motion.enabled:
        raise ArenaAssignError(_("Arena ist inaktiv — zuerst in der Velo-Arena aktivieren."))
    if mode not in (
        LuantiArenaMotionSettings.SIM_MODE_SIM,
        LuantiArenaMotionSettings.SIM_MODE_LIVE,
    ):
        raise ArenaAssignError(_("Unbekannter Sim-Modus."))
    motion.sim_active = True
    motion.sim_mode = mode
    motion.sim_last_error = ""
    motion.save(update_fields=["sim_active", "sim_mode", "sim_last_error", "updated_at"])


def _resolve_game_session_id(row) -> str:
    binding = (
        DeviceGameRealtimeBinding.objects.filter(device_id=row.device_id, is_active=True)
        .order_by("-created_at")
        .first()
    )
    if binding and (binding.game_session_id or "").strip():
        return str(binding.game_session_id).strip()
    session = open_luanti_session(row.luanti_account)
    if session:
        return str(session.pk)
    return f"arena-lane-{row.lane_id}"


def _device_mqtt_password(device) -> str:
    try:
        config = device.configuration
    except DeviceConfiguration.DoesNotExist:
        return ""
    return (config.device_specific_api_key or "").strip()


def publish_sim_motion_tick() -> int:
    """Publish one MQTT motion round (ESP-compatible) for sim mode. Returns count."""
    motion = LuantiArenaMotionSettings.get_solo()
    if not motion.sim_active or motion.sim_mode != LuantiArenaMotionSettings.SIM_MODE_SIM:
        return 0
    if not motion.enabled:
        return 0

    now_ms = int(time.time() * 1000)
    seq = int(time.time() * 100) % 1_000_000
    count = 0
    errors: list[str] = []

    for row in assignments_for_sim():
        if not row.device_id:
            continue
        device = row.device
        device_name = device.name
        password = _device_mqtt_password(device)
        if not password:
            errors.append(f"{device_name}: kein API-Key")
            continue
        try:
            config = device.configuration
            if not config.game_realtime_enabled:
                errors.append(f"{device_name}: game_realtime_enabled=False")
                continue
        except DeviceConfiguration.DoesNotExist:
            errors.append(f"{device_name}: keine DeviceConfiguration")
            continue

        game_session_id = _resolve_game_session_id(row)
        envelope = build_motion_envelope(
            device_name,
            game_session_id,
            speed_mps=float(row.sim_rate_mps),
            seq=seq,
            device_ts_ms=now_ms,
            steering_deg=0.0,
        )
        try:
            # Host/operator publisher (luanti_arena_sim.sh): use MQTT_CLIENT_HOST
            # (127.0.0.1 / HIL), not the in-compose hostname "mosquitto".
            publish_device_motion(device_name, password, envelope, prefer_client=True)
            count += 1
        except Exception as exc:
            logger.warning("[arena_sim] MQTT publish failed device=%s: %s", device_name, exc)
            errors.append(f"{device_name}: {exc}")

    motion.sim_last_error = "; ".join(errors)[:500] if errors else ""
    motion.save(update_fields=["sim_last_error", "updated_at"])
    return count
