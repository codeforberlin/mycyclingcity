# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bind MCC IoT boxes to Luanti sessions (session freigabe, not arena lanes)."""

from __future__ import annotations

from typing import Any

from django.db import transaction

from iot.models import Device, DeviceGameRealtimeBinding
from luanti.models import LuantiAccount, LuantiSession
from luanti.services.session_control import SessionError


def motion_devices_for_account_top(
    account: LuantiAccount,
    *,
    allowed_top_group_ids: set[int] | list[int] | None = None,
    require_realtime: bool = True,
) -> list[dict[str, Any]]:
    """
    MCC boxes selectable on session freigabe for this account.

    Scope: Device.group must match the account Heimat-TOP when set; otherwise
    the operator's allowed TOP ids (same idea as Arena device lists).
    """
    qs = Device.objects.filter(is_visible=True).select_related("configuration", "group")
    top_id = account.assigned_to_group_id
    if top_id:
        qs = qs.filter(group_id=int(top_id))
    elif allowed_top_group_ids is not None:
        allowed = {int(x) for x in allowed_top_group_ids}
        if not allowed:
            return []
        qs = qs.filter(group_id__in=allowed)
    if require_realtime:
        qs = qs.filter(configuration__game_realtime_enabled=True)

    rows: list[dict[str, Any]] = []
    for device in qs.order_by("display_name", "name"):
        display = (device.display_name or device.name or "").strip() or device.name
        rows.append(
            {
                "id": device.pk,
                "name": device.name,
                "label": display,
                "group_name": device.group.name if device.group_id else "",
            }
        )
    return rows


def device_allowed_for_account(
    device: Device,
    account: LuantiAccount,
    *,
    allowed_top_group_ids: set[int] | list[int] | None = None,
) -> bool:
    """True if device is in the same TOP scope used for the freigabe dropdown."""
    if not device.is_visible:
        return False
    top_id = account.assigned_to_group_id
    if top_id:
        return device.group_id == int(top_id)
    if allowed_top_group_ids is not None:
        allowed = {int(x) for x in allowed_top_group_ids}
        return bool(device.group_id and int(device.group_id) in allowed)
    return True


@transaction.atomic
def bind_device_to_luanti_session(
    session: LuantiSession,
    device: Device | None,
    *,
    target_kind: str = DeviceGameRealtimeBinding.TARGET_VEHICLE,
) -> DeviceGameRealtimeBinding | None:
    """
    Attach an MCC box to an open Luanti session for motion (speed/steering).

    Pass device=None to only clear previous session bindings (no new box).
    """
    DeviceGameRealtimeBinding.objects.filter(
        luanti_session=session,
        is_active=True,
    ).update(is_active=False)

    if device is None:
        return None

    DeviceGameRealtimeBinding.objects.filter(
        device=device,
        is_active=True,
    ).update(is_active=False)

    binding, _created = DeviceGameRealtimeBinding.objects.update_or_create(
        device=device,
        luanti_session=session,
        defaults={
            "game_session_id": str(session.pk),
            "target_kind": target_kind,
            "arena_lane": None,
            "entity_name": "",
            "is_active": True,
            "active_until": None,
        },
    )
    return binding


def deactivate_bindings_for_session(session: LuantiSession) -> int:
    """Deactivate motion bindings when a session ends."""
    return DeviceGameRealtimeBinding.objects.filter(
        luanti_session=session,
        is_active=True,
    ).update(is_active=False)


def get_bound_device_for_session(session: LuantiSession | None) -> Device | None:
    """Return the active MCC box bound to this Luanti session, if any."""
    if session is None:
        return None
    binding = (
        DeviceGameRealtimeBinding.objects.filter(
            luanti_session=session,
            is_active=True,
        )
        .select_related("device")
        .order_by("-created_at")
        .first()
    )
    if binding is None or not binding.is_currently_active():
        return None
    return binding.device


def bound_device_payload_for_session(session: LuantiSession | None) -> dict[str, Any]:
    """
    Fields for join_payload / SESSION_STARTED / admin cards.

    Always returns both keys; empty string / None when unbound.
    """
    device = get_bound_device_for_session(session)
    if device is None:
        return {"mcc_box_name": "", "mcc_box_id": None}
    name = (device.display_name or device.name or "").strip() or device.name
    return {"mcc_box_name": name, "mcc_box_id": device.pk}


def bound_device_names_by_session_ids(
    session_ids: list | set,
) -> dict[str, str]:
    """Map str(session.pk) -> display label for active bindings (admin card batch)."""
    return {
        key: meta["name"]
        for key, meta in bound_device_meta_by_session_ids(session_ids).items()
    }


def bound_device_meta_by_session_ids(
    session_ids: list | set,
) -> dict[str, dict[str, Any]]:
    """Map str(session.pk) -> {name, id} for active bindings (admin card batch)."""
    ids = [sid for sid in session_ids if sid is not None]
    if not ids:
        return {}
    rows = (
        DeviceGameRealtimeBinding.objects.filter(
            luanti_session_id__in=ids,
            is_active=True,
        )
        .select_related("device")
        .order_by("luanti_session_id", "-created_at")
    )
    out: dict[str, dict[str, Any]] = {}
    for binding in rows:
        key = str(binding.luanti_session_id)
        if key in out:
            continue
        if not binding.is_currently_active():
            continue
        device = binding.device
        label = (device.display_name or device.name or "").strip() or device.name
        out[key] = {"name": label, "id": device.pk}
    return out


def resolve_device_for_freigabe(
    device_id_raw: str,
    account: LuantiAccount,
    *,
    allowed_top_group_ids: set[int] | list[int] | None = None,
) -> Device | None:
    """Parse POST device id; empty → None; invalid/out of scope → SessionError."""
    raw = (device_id_raw or "").strip()
    if not raw:
        return None
    try:
        device_pk = int(raw)
    except ValueError as exc:
        raise SessionError("invalid_device") from exc
    device = Device.objects.filter(pk=device_pk).select_related("configuration").first()
    if device is None:
        raise SessionError("device_not_found")
    if not device_allowed_for_account(
        device, account, allowed_top_group_ids=allowed_top_group_ids
    ):
        raise SessionError("device_out_of_scope")
    return device
