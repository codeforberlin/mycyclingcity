# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    metrics.py
# @note    Read live km / Velos / speed from IoT device sessions.

from __future__ import annotations

from typing import Any

from api.models import Cyclist, CyclistDeviceCurrentMileage
from api.velos import calculate_session_velos
from iot.models import Device


def session_metrics_for_assignment(entry: dict[str, Any]) -> dict[str, Any]:
    """Return km, velos, speed_kmh for one race assignment row."""
    cyclist_key = str(entry.get("cyclist") or "").strip()
    device_name = str(entry.get("device_name") or "").strip()
    out = {"km": 0.0, "velos": 0, "speed_kmh": 0.0}
    if not cyclist_key:
        return out
    cyclist = (
        Cyclist.objects.filter(user_id=cyclist_key).first()
        or Cyclist.objects.filter(id_tag=cyclist_key).first()
    )
    if cyclist is None:
        return out
    session = (
        CyclistDeviceCurrentMileage.objects.select_related("device")
        .filter(cyclist=cyclist)
        .first()
    )
    if session is None:
        return out
    if device_name:
        device = Device.objects.filter(name__iexact=device_name).first()
        if device is not None and session.device_id != device.pk:
            # Assignment device differs — still show session if same cyclist.
            pass
    km = float(session.cumulative_mileage or 0)
    out["km"] = km
    out["speed_kmh"] = float(session.last_speed_kmh or 0)
    try:
        out["velos"] = int(calculate_session_velos(session.cumulative_mileage, session.device))
    except Exception:
        out["velos"] = int(km * 100)
    return out
