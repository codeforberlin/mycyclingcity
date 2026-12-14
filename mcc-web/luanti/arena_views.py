# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from api.models import Group
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import user_passes_test
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_http_methods

from config.logger_utils import get_logger
from luanti.consumers import LuantiEventConsumer
from luanti.models import LuantiArenaLane, LuantiArenaMotionSettings
from luanti.services.arena import cart_command, clear_all_carts_command
from luanti.services.arena_assign import (
    ArenaAssignError,
    auto_assign_luanti_arena,
    lane_cards_for_control,
    save_assignments_from_raw,
    update_sim_rates,
    assert_luanti_arena_sim_roster,
    assignments_for_sim,
)
from luanti.services.arena_sim import get_sim_status, start_sim_run, stop_sim_run
from luanti.services.bridge_process import (
    bridge_status,
    ensure_bridge_running,
    is_bridge_active,
    run_bridge_script,
)
from luanti.services.permissions import (
    operator_session_top_ids,
    user_can_access_luanti_arena,
    user_can_manage_luanti_sessions,
    user_can_run_luanti_arena_sim,
)
from minecraft.services.arena_motion.cyclists import (
    cyclists_for_top_group,
    devices_for_top_group,
)

logger = get_logger("luanti")

SESSION_TOP_GROUP_KEY = "luanti_arena_top_group_id"


def _parse_top_group_id(raw) -> int | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return int(text)
    except (TypeError, ValueError):
        return None


def _top_groups_queryset(user):
    qs = Group.objects.filter(parent__isnull=True).order_by("name")
    allowed = operator_session_top_ids(user)
    if allowed is not None:
        qs = qs.filter(pk__in=allowed) if allowed else qs.none()
    return qs


def _resolve_top_group_id(request, *, from_post: bool = False) -> int | None:
    top_groups = list(_top_groups_queryset(request.user))
    allowed = {g.id for g in top_groups}
    if from_post:
        candidate = _parse_top_group_id(request.POST.get("top_group_id"))
    else:
        candidate = _parse_top_group_id(request.GET.get("top_group"))
        if candidate is None:
            candidate = _parse_top_group_id(request.session.get(SESSION_TOP_GROUP_KEY))
    if candidate is not None and candidate in allowed:
        request.session[SESSION_TOP_GROUP_KEY] = candidate
        return candidate
    if len(top_groups) == 1:
        request.session[SESSION_TOP_GROUP_KEY] = top_groups[0].id
        return top_groups[0].id
    request.session.pop(SESSION_TOP_GROUP_KEY, None)
    return None


def _spawn_lane_cart(lane: LuantiArenaLane, *, device_id: str = "") -> None:
    settings_obj = LuantiArenaMotionSettings.get_solo()
    LuantiEventConsumer.push_to_all_sync(
        cart_command(
            "spawn",
            lane_id=lane.pk,
            device_id=device_id or str(lane.pk),
            start=[lane.start_x, lane.start_y, lane.start_z],
            direction=[lane.direction_x, lane.direction_y, lane.direction_z],
            speed=settings_obj.default_speed,
        )
    )


def _ensure_motion_bridge() -> None:
    result = ensure_bridge_running("luanti_motion_bridge.sh")
    if not result.get("running"):
        raise ArenaAssignError(
            result.get("error") or _("Motion-Bridge konnte nicht gestartet werden.")
        )


def _start_arena_sim_publisher() -> None:
    result = run_bridge_script("luanti_arena_sim.sh", "start")
    if not result.get("ok") and not result.get("running"):
        raise ArenaAssignError(result.get("error") or _("Arena-Sim-Publisher konnte nicht starten."))


def _stop_arena_sim_publisher() -> None:
    run_bridge_script("luanti_arena_sim.sh", "stop")


@user_passes_test(user_can_access_luanti_arena)
@staff_member_required
@require_http_methods(["GET", "POST"])
def luanti_arena(request):
    title = _("Luanti Arena / Loren")
    settings_obj = LuantiArenaMotionSettings.get_solo()
    top_group_id = _resolve_top_group_id(request)
    allowed_scope = operator_session_top_ids(request.user)

    if request.method == "POST":
        action = request.POST.get("action") or request.POST.get("arena_action")
        try:
            if action == "toggle":
                settings_obj.enabled = not settings_obj.enabled
                settings_obj.save(update_fields=["enabled", "updated_at"])
                messages.success(request, _("Arena-Status aktualisiert."))
            elif action == "clear_carts":
                LuantiEventConsumer.push_to_all_sync(clear_all_carts_command())
                messages.success(request, _("Clear-Carts gesendet."))
            elif action == "save_assignments":
                lanes = request.POST.getlist("lane_id")
                cyclists = request.POST.getlist("cyclist")
                devices = request.POST.getlist("device_name")
                raw = []
                for index, lane_id in enumerate(lanes):
                    cyclist = cyclists[index] if index < len(cyclists) else ""
                    device_name = devices[index] if index < len(devices) else ""
                    raw.append(
                        {
                            "lane_id": lane_id,
                            "cyclist": cyclist,
                            "device_name": device_name,
                        }
                    )
                save_assignments_from_raw(raw, user=request.user)
                messages.success(request, _("Zuweisungen gespeichert."))
            elif action == "auto_assign":
                arena_sim_only = str(request.POST.get("arena_sim_only") or "").lower() in {
                    "1",
                    "on",
                    "true",
                    "yes",
                }
                if (
                    top_group_id is not None
                    and allowed_scope is not None
                    and top_group_id not in allowed_scope
                ):
                    raise ArenaAssignError(_("TOP-Gruppe nicht erlaubt."))
                result = auto_assign_luanti_arena(
                    top_group_id,
                    arena_sim_only=arena_sim_only,
                    allowed_top_group_ids=allowed_scope,
                    user=request.user,
                )
                if result.get("cleared"):
                    messages.warning(request, result.get("warning") or _("Keine aktiven Radler."))
                else:
                    msg = _(
                        "%(assigned)d Radler zugeordnet (%(detected)d Session(s) erkannt)."
                    ) % {"assigned": result["assigned"], "detected": result["detected"]}
                    if result.get("overflow"):
                        msg += " " + _("%(n)d ohne freie Spur.") % {"n": result["overflow"]}
                    messages.success(request, msg)
            elif action == "init":
                for row in assignments_for_sim():
                    _spawn_lane_cart(row.lane, device_id=row.device.name)
                messages.success(request, _("Init: Loren für zugewiesene Spuren gesendet."))
            elif action == "spawn_lane":
                lane = get_object_or_404(LuantiArenaLane, pk=request.POST.get("lane_id"))
                device_id = ""
                try:
                    device_id = lane.assignment.device.name
                except Exception:
                    pass
                _spawn_lane_cart(lane, device_id=device_id)
                messages.success(request, _("Spawn gesendet."))
            else:
                messages.error(request, _("Unbekannte Aktion."))
        except ArenaAssignError as exc:
            messages.error(request, str(exc))
        except Exception:
            logger.exception("[luanti_arena] action failed")
            messages.error(request, _("Aktion fehlgeschlagen."))
        return redirect(
            reverse("admin:luanti_arena")
            + (f"?top_group={top_group_id}" if top_group_id else "")
        )

    top_groups = list(_top_groups_queryset(request.user))
    cyclists = cyclists_for_top_group(
        top_group_id,
        allowed_top_group_ids=allowed_scope,
    )
    devices = devices_for_top_group(
        top_group_id,
        allowed_top_group_ids=allowed_scope,
    )
    return render(
        request,
        "admin/luanti/luanti_arena.html",
        {
            "title": title,
            "settings": settings_obj,
            "lane_cards": lane_cards_for_control(),
            "top_groups": top_groups,
            "selected_top_group_id": top_group_id,
            "cyclists": cyclists,
            "devices": devices,
            "sessions_url": reverse("admin:luanti_sessions"),
            "sim_url": reverse("admin:luanti_arena_sim"),
            "can_run_sim": user_can_run_luanti_arena_sim(request.user),
        },
    )


@staff_member_required
@user_passes_test(user_can_access_luanti_arena)
@require_GET
def luanti_arena_cyclists_json(request):
    allowed_scope = operator_session_top_ids(request.user)
    top_group_id = _resolve_top_group_id(request)
    arena_sim_only = str(request.GET.get("arena_sim_only") or "").lower() in {
        "1",
        "true",
        "yes",
    }
    return JsonResponse(
        {
            "top_group_id": top_group_id,
            "cyclists": cyclists_for_top_group(
                top_group_id,
                search=request.GET.get("search", ""),
                allowed_top_group_ids=allowed_scope,
                arena_sim_only=arena_sim_only,
            ),
        }
    )


@staff_member_required
@user_passes_test(user_can_access_luanti_arena)
@require_GET
def luanti_arena_devices_json(request):
    allowed_scope = operator_session_top_ids(request.user)
    top_group_id = _resolve_top_group_id(request)
    arena_sim_only = str(request.GET.get("arena_sim_only") or "").lower() in {
        "1",
        "true",
        "yes",
    }
    return JsonResponse(
        {
            "top_group_id": top_group_id,
            "devices": devices_for_top_group(
                top_group_id,
                search=request.GET.get("search", ""),
                allowed_top_group_ids=allowed_scope,
                arena_sim_only=arena_sim_only,
            ),
        }
    )


@user_passes_test(user_can_run_luanti_arena_sim)
@staff_member_required
@require_http_methods(["GET", "POST"])
def luanti_arena_sim(request):
    title = _("Luanti Arena-Simulation")
    settings_obj = LuantiArenaMotionSettings.get_solo()

    if request.method == "POST":
        action = request.POST.get("action") or ""
        try:
            if action == "save_rates":
                assert_luanti_arena_sim_roster()
                lanes = request.POST.getlist("lane_id")
                rates = request.POST.getlist("sim_rate_mps")
                raw = [{"lane_id": lanes[i], "sim_rate_mps": rates[i]} for i in range(len(lanes))]
                update_sim_rates(raw)
                messages.success(request, _("Sim-Raten gespeichert."))
            elif action in {"start", "start_api"}:
                assert_luanti_arena_sim_roster()
                mode = (
                    LuantiArenaMotionSettings.SIM_MODE_LIVE
                    if action == "start_api"
                    else LuantiArenaMotionSettings.SIM_MODE_SIM
                )
                _ensure_motion_bridge()
                start_sim_run(mode)
                if mode == LuantiArenaMotionSettings.SIM_MODE_SIM:
                    _start_arena_sim_publisher()
                    messages.success(
                        request,
                        _("Simulation gestartet (MQTT wie ESP → Ingest → Motion)."),
                    )
                else:
                    _stop_arena_sim_publisher()
                    messages.success(request, _("API-Live gestartet (MQTT/ESP → Motion)."))
            elif action == "stop":
                stop_sim_run()
                _stop_arena_sim_publisher()
                messages.success(request, _("Stop."))
            elif action == "init":
                assert_luanti_arena_sim_roster()
                for row in assignments_for_sim():
                    _spawn_lane_cart(row.lane, device_id=row.device.name)
                messages.success(request, _("Init gesendet."))
            elif action == "clear_all":
                stop_sim_run()
                _stop_arena_sim_publisher()
                LuantiEventConsumer.push_to_all_sync(clear_all_carts_command())
                messages.success(request, _("Loren gelöscht."))
            else:
                messages.error(request, _("Unbekannte Aktion."))
        except ArenaAssignError as exc:
            messages.error(request, str(exc))
        except Exception:
            logger.exception("[luanti_arena_sim] action failed")
            messages.error(request, _("Aktion fehlgeschlagen."))
        return redirect("admin:luanti_arena_sim")

    status = get_sim_status()
    publisher = bridge_status("luanti_arena_sim")
    motion_bridge_running = is_bridge_active("luanti_motion_bridge")
    return render(
        request,
        "admin/luanti/luanti_arena_sim.html",
        {
            "title": title,
            "status": status,
            "settings": settings_obj,
            "arena_url": reverse("admin:luanti_arena"),
            "can_manage_sessions": user_can_manage_luanti_sessions(request.user),
            "has_assigned": bool(status.get("lane_cards")),
            "sim_publisher_running": publisher.get("running"),
            "motion_bridge_running": motion_bridge_running,
        },
    )