# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils.translation import gettext_lazy as _

from iot.models import Device, DeviceGameRealtimeBinding
from luanti.models import (
    LuantiAccount,
    LuantiArenaAssignment,
    LuantiArenaLane,
    LuantiArenaMotionSettings,
    LuantiSession,
)
from minecraft.services.arena_motion.child_speed_guide import default_sim_rate_mps
from minecraft.services.arena_motion.cyclists import (
    active_pairs_for_top_group,
    count_active_sessions,
    cyclists_for_top_group,
    devices_for_top_group,
)

User = get_user_model()


class ArenaAssignError(Exception):
    """Operator-visible arena assignment error."""


def match_luanti_account(cyclist_user_id: str) -> LuantiAccount | None:
    key = (cyclist_user_id or "").strip()
    if not key:
        return None
    account = LuantiAccount.objects.filter(login_name__iexact=key, is_active=True).first()
    if account:
        return account
    return LuantiAccount.objects.filter(id_tag__iexact=key, is_active=True).first()


def open_luanti_session(account: LuantiAccount | None) -> LuantiSession | None:
    if account is None:
        return None
    return (
        LuantiSession.objects.filter(
            account=account,
            status__in=LuantiSession.OPEN_STATUSES,
        )
        .order_by("-timestamp_start")
        .first()
    )


def preferred_device_names_by_lane() -> dict[str, set[str]]:
    mapping: dict[str, set[str]] = {}
    rows = LuantiArenaLane.objects.filter(enabled=True).prefetch_related("preferred_stations")
    for row in rows:
        names = {
            (d.name or "").strip()
            for d in row.preferred_stations.all()
            if (d.name or "").strip()
        }
        if names:
            mapping[str(row.pk)] = names
    return mapping


def _ensure_assignment_row(lane: LuantiArenaLane) -> LuantiArenaAssignment:
    row, _ = LuantiArenaAssignment.objects.get_or_create(lane=lane)
    return row


def sync_binding_for_assignment(assignment: LuantiArenaAssignment) -> DeviceGameRealtimeBinding | None:
    if not assignment.device_id:
        DeviceGameRealtimeBinding.objects.filter(
            arena_lane_id=assignment.lane_id,
            is_active=True,
        ).update(is_active=False)
        return None

    # Stable arena session id: ESP boxes keep the last config/fetch value (up to 1h).
    # Binding to a live LuantiSession UUID made live MQTT miss while sim still matched.
    game_session_id = f"arena-lane-{assignment.lane_id}"

    DeviceGameRealtimeBinding.objects.filter(
        device=assignment.device,
        is_active=True,
    ).exclude(arena_lane_id=assignment.lane_id).update(is_active=False)
    # One lane → one device: drop stale ESP/other bindings on this lane
    # (otherwise speed=0 from an old box fights the sim cart via lane_id).
    DeviceGameRealtimeBinding.objects.filter(
        arena_lane_id=assignment.lane_id,
        is_active=True,
    ).exclude(device_id=assignment.device_id).update(is_active=False)

    binding, _created = DeviceGameRealtimeBinding.objects.update_or_create(
        device=assignment.device,
        arena_lane=assignment.lane,
        defaults={
            "game_session_id": game_session_id,
            "luanti_session": None,
            "target_kind": DeviceGameRealtimeBinding.TARGET_ARENA_LANE,
            "is_active": True,
            "active_until": None,
        },
    )
    return binding


def ensure_assignment_bindings() -> int:
    """Re-activate MQTT motion bindings for currently assigned arena lanes.

    Session freigabe / session end can deactivate DeviceGameRealtimeBinding rows.
    Init/Start must restore them or mqtt_ingest drops motion pulses.
    """
    restored = 0
    rows = LuantiArenaAssignment.objects.filter(
        cyclist_user_id__gt="",
        device__isnull=False,
    ).select_related("lane", "device", "luanti_account")
    for row in rows:
        binding = sync_binding_for_assignment(row)
        if binding is not None:
            restored += 1
    return restored


@transaction.atomic
def save_assignments_from_raw(
    raw_assignments: list[dict[str, Any]],
    *,
    user: User | None = None,
) -> int:
    lanes = {str(l.pk): l for l in LuantiArenaLane.objects.filter(enabled=True)}
    used_lanes: set[str] = set()
    used_cyclists: set[str] = set()
    used_devices: set[int] = set()
    saved = 0

    for entry in raw_assignments:
        lane_id = str(entry.get("lane_id") or "").strip()
        cyclist = str(entry.get("cyclist") or "").strip()
        device_name = str(entry.get("device_name") or entry.get("device") or "").strip()
        if not lane_id:
            continue
        lane = lanes.get(lane_id)
        if lane is None:
            raise ArenaAssignError(_("Unbekannte Spur: %(id)s") % {"id": lane_id})
        if not cyclist:
            _ensure_assignment_row(lane)
            row = LuantiArenaAssignment.objects.filter(lane=lane).first()
            if row:
                row.cyclist_user_id = ""
                row.device = None
                row.luanti_account = None
                row.updated_by = user
                row.save()
                sync_binding_for_assignment(row)
            continue
        if lane_id in used_lanes:
            raise ArenaAssignError(_("Spur %(id)s doppelt") % {"id": lane_id})
        if cyclist in used_cyclists:
            raise ArenaAssignError(_("Radler „%(c)s“ doppelt") % {"c": cyclist})
        if not device_name:
            raise ArenaAssignError(
                _("Spur %(lane)s: IoT-Gerät fehlt.") % {"lane": lane.name}
            )
        device = Device.objects.filter(name__iexact=device_name).first()
        if device is None:
            raise ArenaAssignError(_("Unbekanntes Gerät: %(n)s") % {"n": device_name})
        if device.pk in used_devices:
            raise ArenaAssignError(_("Gerät „%(n)s“ doppelt") % {"n": device.name})

        account = match_luanti_account(cyclist)
        row = _ensure_assignment_row(lane)
        row.cyclist_user_id = cyclist
        row.device = device
        row.luanti_account = account
        row.updated_by = user
        if not row.sim_rate_mps:
            wheel_mm = 622
            try:
                wheel_mm = int(device.configuration.wheel_size_mm or 622)
            except Exception:
                pass
            settings_obj = LuantiArenaMotionSettings.get_solo()
            row.sim_rate_mps = default_sim_rate_mps(
                wheel_mm, fallback_mps=float(settings_obj.default_speed)
            )
        row.save()
        sync_binding_for_assignment(row)
        used_lanes.add(lane_id)
        used_cyclists.add(cyclist)
        used_devices.add(device.pk)
        saved += 1
    try:
        from luanti.services.arena_race.control import sync_assignments_into_state

        sync_assignments_into_state()
    except Exception:
        pass
    return saved


def _blank_assignment_row(row: LuantiArenaAssignment, *, user: User | None = None) -> None:
    row.cyclist_user_id = ""
    row.device = None
    row.luanti_account = None
    update_fields = ["cyclist_user_id", "device", "luanti_account", "updated_at"]
    if user is not None:
        row.updated_by = user
        update_fields.append("updated_by")
    row.save(update_fields=update_fields)
    sync_binding_for_assignment(row)


def _sync_race_assignments() -> None:
    try:
        from luanti.services.arena_race.control import sync_assignments_into_state

        sync_assignments_into_state()
    except Exception:
        pass


@transaction.atomic
def clear_all_assignments(*, user: User | None = None) -> None:
    for row in LuantiArenaAssignment.objects.select_related("lane"):
        _blank_assignment_row(row, user=user)
    # Keep race JSON in sync so the control UI does not resurrect cleared riders.
    _sync_race_assignments()


@transaction.atomic
def clear_assignments_for_cyclist(cyclist) -> int:
    """Clear Luanti arena lanes assigned to this cyclist (user_id / id_tag)."""
    keys = {
        str(getattr(cyclist, "user_id", "") or "").strip(),
        str(getattr(cyclist, "id_tag", "") or "").strip(),
    }
    keys.discard("")
    if not keys:
        return 0
    from django.db.models import Q

    query = Q()
    for key in keys:
        query |= Q(cyclist_user_id__iexact=key)
    rows = list(LuantiArenaAssignment.objects.filter(query).select_related("lane"))
    for row in rows:
        _blank_assignment_row(row)
    if rows:
        _sync_race_assignments()
    return len(rows)


@transaction.atomic
def clear_assignments_for_device(device) -> int:
    """Clear Luanti arena lanes bound to this IoT device."""
    if device is None or not getattr(device, "pk", None):
        return 0
    rows = list(
        LuantiArenaAssignment.objects.filter(device_id=device.pk).select_related("lane")
    )
    for row in rows:
        _blank_assignment_row(row)
    if rows:
        _sync_race_assignments()
    return len(rows)


def auto_assign_luanti_arena(
    top_group_id: int | None,
    *,
    arena_sim_only: bool = False,
    allowed_top_group_ids: set[int] | list[int] | None = None,
    user: User | None = None,
) -> dict[str, Any]:
    motion = LuantiArenaMotionSettings.get_solo()
    if motion.sim_active:
        raise ArenaAssignError(
            _("Auto-Zuweisung nur bei gestoppter Simulation/Live-Lauf.")
        )
    from luanti.services.arena_race import state as race_state

    if race_state.load_state().get("status") == race_state.STATUS_RUNNING:
        raise ArenaAssignError(_("Auto-Zuweisung nur bei gestopptem Rennen."))

    lanes = list(LuantiArenaLane.objects.filter(enabled=True).order_by("sort_order", "name"))
    if not lanes:
        raise ArenaAssignError(_("Keine Arena-Spuren konfiguriert."))

    pairs = active_pairs_for_top_group(
        int(top_group_id) if top_group_id else None,
        allowed_top_group_ids=allowed_top_group_ids,
        arena_sim_only=arena_sim_only,
    )

    if not pairs:
        clear_all_assignments()
        global_n = count_active_sessions()
        in_scope = active_pairs_for_top_group(
            int(top_group_id) if top_group_id else None,
            allowed_top_group_ids=allowed_top_group_ids,
            arena_sim_only=False,
        )
        warning = ""
        if arena_sim_only and in_scope:
            warning = _(
                "%(n)d aktive Session(s) im Bereich, aber keine mit Simulations-Freigabe — "
                "Zuweisungen geleert."
            ) % {"n": len(in_scope)}
        elif global_n and top_group_id and not in_scope:
            warning = _(
                "%(n)d aktive Session(s) insgesamt, aber keine in der gewählten TOP-Gruppe — "
                "Zuweisungen geleert."
            ) % {"n": global_n}
        else:
            warning = _("Keine aktiven Radler-Sessions — Zuweisungen geleert.")
        return {
            "assigned": 0,
            "detected": 0,
            "overflow": 0,
            "preferred_hits": 0,
            "cleared": True,
            "warning": warning,
        }

    remaining = list(pairs)
    preferred_by_lane = preferred_device_names_by_lane()
    assigned_raw: list[dict[str, Any]] = []
    preferred_hits = 0

    def _device_matches(pair: dict[str, Any], preferred_names: set[str]) -> bool:
        name = str(pair.get("device_name") or "").strip().lower()
        return name in {n.lower() for n in preferred_names}

    for lane in lanes:
        lane_key = str(lane.pk)
        preferred = preferred_by_lane.get(lane_key) or set()
        if not preferred:
            continue
        match_index = next(
            (i for i, pair in enumerate(remaining) if _device_matches(pair, preferred)),
            None,
        )
        if match_index is None:
            continue
        pair = remaining.pop(match_index)
        assigned_raw.append(
            {
                "lane_id": lane_key,
                "cyclist": pair["user_id"],
                "device_name": pair["device_name"],
            }
        )
        preferred_hits += 1

    for lane in lanes:
        lane_key = str(lane.pk)
        if any(r["lane_id"] == lane_key for r in assigned_raw):
            continue
        if not remaining:
            break
        pair = remaining.pop(0)
        assigned_raw.append(
            {
                "lane_id": lane_key,
                "cyclist": pair["user_id"],
                "device_name": pair["device_name"],
            }
        )

    # Pad empty lanes so leftover roster slots are cleared (replace, not merge).
    assigned_lane_ids = {r["lane_id"] for r in assigned_raw}
    for lane in lanes:
        lane_key = str(lane.pk)
        if lane_key not in assigned_lane_ids:
            assigned_raw.append(
                {"lane_id": lane_key, "cyclist": "", "device_name": ""}
            )

    assigned_count = sum(1 for r in assigned_raw if r.get("cyclist"))
    save_assignments_from_raw(assigned_raw, user=user)
    return {
        "assigned": assigned_count,
        "detected": len(pairs),
        "overflow": len(remaining),
        "preferred_hits": preferred_hits,
        "cleared": False,
        "warning": "",
    }


def update_sim_rates(raw_rates: list[dict[str, Any]]) -> int:
    updated = 0
    for entry in raw_rates:
        lane_id = str(entry.get("lane_id") or "").strip()
        try:
            rate = float(str(entry.get("sim_rate_mps") or "0").replace(",", "."))
        except ValueError as exc:
            raise ArenaAssignError(
                _("Ungültige Rate für Spur %(lane)s") % {"lane": lane_id}
            ) from exc
        row = LuantiArenaAssignment.objects.filter(lane_id=lane_id).first()
        if row is None:
            continue
        row.sim_rate_mps = max(0.0, rate)
        row.save(update_fields=["sim_rate_mps", "updated_at"])
        updated += 1
    return updated


def assert_luanti_arena_sim_roster() -> None:
    from api.models import Cyclist

    rows = LuantiArenaAssignment.objects.filter(
        cyclist_user_id__gt="",
        device__isnull=False,
    ).select_related("device")
    if not rows.exists():
        raise ArenaAssignError(
            _("Keine Radler zugewiesen. Bitte zuerst in der Velo-Arena Radler + Gerät speichern.")
        )
    for row in rows:
        cyclist_key = row.cyclist_user_id.strip()
        cyclist = (
            Cyclist.objects.filter(user_id=cyclist_key).first()
            or Cyclist.objects.filter(id_tag=cyclist_key).first()
        )
        if cyclist is None:
            raise ArenaAssignError(_("Unbekannter Radler: %(c)s") % {"c": cyclist_key})
        if not cyclist.is_arena_sim_allowed:
            raise ArenaAssignError(
                _("Radler „%(c)s“ ist nicht für die Arena-Simulation freigegeben.") % {"c": cyclist.user_id}
            )
        if row.device and not row.device.is_arena_sim_allowed:
            raise ArenaAssignError(
                _("Gerät „%(n)s“ ist nicht für die Arena-Simulation freigegeben.") % {"n": row.device.name}
            )


def lane_cards_for_control() -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    lanes = (
        LuantiArenaLane.objects.filter(enabled=True)
        .select_related("assignment__device", "assignment__luanti_account")
        .prefetch_related("preferred_stations")
        .order_by("sort_order", "name")
    )
    for lane in lanes:
        try:
            assign = lane.assignment
        except LuantiArenaAssignment.DoesNotExist:
            assign = None
        preferred = list(
            lane.preferred_stations.values_list("name", flat=True)[:8]
        )
        cards.append(
            {
                "lane_id": str(lane.pk),
                "lane_name": lane.name,
                "cyclist": (assign.cyclist_user_id if assign else "") or "",
                "device_name": (assign.device.name if assign and assign.device_id else "") or "",
                "luanti_label": (
                    (assign.luanti_account.label if assign and assign.luanti_account_id else "")
                    or ""
                ),
                "sim_rate_mps": float(assign.sim_rate_mps) if assign else 0.0,
                "preferred_stations": preferred,
            }
        )
    return cards


def assignments_for_sim() -> list[LuantiArenaAssignment]:
    return list(
        LuantiArenaAssignment.objects.filter(
            cyclist_user_id__gt="",
            device__isnull=False,
        )
        .select_related("lane", "device", "luanti_account")
        .order_by("lane__sort_order", "lane__name")
    )