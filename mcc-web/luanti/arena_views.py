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
    clear_all_assignments,
    lane_cards_for_control,
    save_assignments_from_raw,
    update_sim_rates,
    assert_luanti_arena_sim_roster,
    assignments_for_sim,
)
from luanti.services.arena_race import (
    ArenaRaceError,
    get_status as get_race_status,
    persist_race_options,
    request_clear_all,
    request_init,
    request_start,
    request_stop,
)
from luanti.services.arena_race import state as race_state
from luanti.services.arena_race.tick import race_tick_once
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
SESSION_ARENA_SIM_ONLY_KEY = "luanti_arena_sim_only"


def _parse_bool_flag(raw) -> bool:
    return str(raw or "").strip().lower() in {"1", "on", "true", "yes"}


def _continue_after_finish_from_post(post) -> bool:
    """Hidden 0 + checkbox 1: treat as on if any submitted value is truthy."""
    values = post.getlist("continue_after_finish")
    if not values:
        return False
    return any(_parse_bool_flag(v) for v in values)


def _persist_race_options_from_post(request) -> None:
    """Save race-panel options from POST (Modus speichern / Init / Start)."""
    persist_race_options(
        race_mode=request.POST.get("race_mode"),
        target_laps=request.POST.get("target_laps") or None,
        time_limit_minutes=request.POST.get("time_limit_minutes") or None,
        continue_after_finish=_continue_after_finish_from_post(request.POST),
    )


def _resolve_arena_sim_only(
    request, *, update_from_post: bool = False
) -> bool:
    """Persist \"Nur Simulations-Freigabe\" across redirect / TOP filter changes."""
    if update_from_post:
        # Checkbox omitted from POST when unchecked → False.
        value = _parse_bool_flag(request.POST.get("arena_sim_only"))
        request.session[SESSION_ARENA_SIM_ONLY_KEY] = value
        return value
    if "arena_sim_only" in request.GET:
        value = _parse_bool_flag(request.GET.get("arena_sim_only"))
        request.session[SESSION_ARENA_SIM_ONLY_KEY] = value
        return value
    return bool(request.session.get(SESSION_ARENA_SIM_ONLY_KEY))


def _arena_redirect_url(*, top_group_id: int | None, arena_sim_only: bool) -> str:
    from urllib.parse import urlencode

    params: dict[str, str] = {}
    if top_group_id is not None:
        params["top_group"] = str(top_group_id)
    else:
        params["top_group"] = ""
    if arena_sim_only:
        params["arena_sim_only"] = "1"
    qs = urlencode(params)
    return reverse("admin:luanti_arena") + (f"?{qs}" if qs else "")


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
    """Resolve selected TOP filter.

    Explicit empty ``top_group`` / ``top_group_id`` means \"Alle\" and clears the
    session sticky value. Missing GET param falls back to the last session choice.
    """
    top_groups = list(_top_groups_queryset(request.user))
    allowed = {g.id for g in top_groups}

    explicit_choice = False
    if from_post:
        if "top_group_id" in request.POST:
            explicit_choice = True
            candidate = _parse_top_group_id(request.POST.get("top_group_id"))
        else:
            candidate = _parse_top_group_id(request.session.get(SESSION_TOP_GROUP_KEY))
    else:
        if "top_group" in request.GET:
            explicit_choice = True
            candidate = _parse_top_group_id(request.GET.get("top_group"))
        else:
            candidate = _parse_top_group_id(request.session.get(SESSION_TOP_GROUP_KEY))

    if explicit_choice and candidate is None:
        # User selected \"Alle\".
        request.session.pop(SESSION_TOP_GROUP_KEY, None)
        return None

    if candidate is not None and candidate in allowed:
        request.session[SESSION_TOP_GROUP_KEY] = candidate
        return candidate

    if not explicit_choice and len(top_groups) == 1:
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
    is_post = request.method == "POST"
    top_group_id = _resolve_top_group_id(request, from_post=is_post)
    arena_sim_only = _resolve_arena_sim_only(request)
    allowed_scope = operator_session_top_ids(request.user)

    if is_post:
        action = request.POST.get("action") or request.POST.get("arena_action")
        try:
            if action == "toggle":
                settings_obj.enabled = not settings_obj.enabled
                settings_obj.save(update_fields=["enabled", "updated_at"])
                messages.success(request, _("Arena-Status aktualisiert."))
            elif action == "save_race_mode":
                _persist_race_options_from_post(request)
                messages.success(request, _("Rennmodus gespeichert."))
            elif action == "clear_carts" or action == "clear_all":
                request_clear_all()
                messages.success(request, _("Reset: Loren gelöscht."))
            elif action == "save_assignments":
                if race_state.load_state().get("status") == race_state.STATUS_RUNNING:
                    raise ArenaRaceError(_("Zuweisungen nur bei gestopptem Rennen."))
                # Same form hosts the sim-only checkbox — keep sticky in sync.
                arena_sim_only = _resolve_arena_sim_only(
                    request, update_from_post=True
                )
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
            elif action == "clear_assignments":
                if race_state.load_state().get("status") == race_state.STATUS_RUNNING:
                    raise ArenaRaceError(_("Zuweisungen nur bei gestopptem Rennen."))
                arena_sim_only = _resolve_arena_sim_only(
                    request, update_from_post=True
                )
                clear_all_assignments(user=request.user)
                messages.success(request, _("Alle Bahn-Zuweisungen geleert."))
            elif action == "auto_assign":
                arena_sim_only = _resolve_arena_sim_only(
                    request, update_from_post=True
                )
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
                _persist_race_options_from_post(request)
                request_init()
                messages.success(request, _("Init: Loren für zugewiesene Spuren gesendet."))
            elif action == "start":
                _persist_race_options_from_post(request)
                _ensure_motion_bridge()
                request_start(sim_distance=False, api_live_pulse=False)
                messages.success(request, _("Rennen gestartet (Live MQTT/ESP)."))
            elif action == "stop":
                request_stop()
                stop_sim_run()
                _stop_arena_sim_publisher()
                messages.success(request, _("Stop."))
            elif action == "spawn_lane":
                lane = get_object_or_404(LuantiArenaLane, pk=request.POST.get("lane_id"))
                device_id = ""
                try:
                    device_id = lane.assignment.device.name
                except Exception:
                    pass
                _spawn_lane_cart(lane, device_id=device_id)
                messages.success(request, _("Spawn gesendet."))
            elif action == "reverse_lane":
                lane = get_object_or_404(LuantiArenaLane, pk=request.POST.get("lane_id"))
                device_id = ""
                try:
                    device_id = lane.assignment.device.name
                except Exception:
                    pass
                LuantiEventConsumer.push_to_all_sync(
                    cart_command(
                        "reverse",
                        lane_id=str(lane.pk),
                        device_id=device_id or str(lane.pk),
                    )
                )
                messages.success(
                    request,
                    _("Richtung Spur „%(name)s“ umgekehrt.") % {"name": lane.name},
                )
            else:
                messages.error(request, _("Unbekannte Aktion."))
        except (ArenaAssignError, ArenaRaceError) as exc:
            messages.error(request, str(exc))
        except Exception:
            logger.exception("[luanti_arena] action failed")
            messages.error(request, _("Aktion fehlgeschlagen."))
        return redirect(
            _arena_redirect_url(
                top_group_id=top_group_id, arena_sim_only=arena_sim_only
            )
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
    race = get_race_status()
    return render(
        request,
        "admin/luanti/luanti_arena.html",
        {
            "title": title,
            "settings": settings_obj,
            "race": race,
            "lane_cards": race.get("lane_cards") or lane_cards_for_control(),
            "top_groups": top_groups,
            "selected_top_group_id": top_group_id,
            "arena_sim_only": arena_sim_only,
            "cyclists": cyclists,
            "devices": devices,
            "sessions_url": reverse("admin:luanti_sessions"),
            "sim_url": reverse("admin:luanti_arena_sim"),
            "can_run_sim": user_can_run_luanti_arena_sim(request.user),
        },
    )


@staff_member_required
@user_passes_test(
    lambda u: user_can_access_luanti_arena(u) or user_can_run_luanti_arena_sim(u)
)
@require_GET
def luanti_arena_status_json(request):
    """Live race status for Admin poll; also advances race tick while running."""
    try:
        if race_state.load_state().get("status") == race_state.STATUS_RUNNING:
            race_tick_once()
    except Exception:
        logger.exception("[luanti_arena] status tick failed")
    return JsonResponse(get_race_status())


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
                # Race Init if needed, then race start + motion publisher flags
                st = race_state.load_state()
                if not st.get("initialized"):
                    request_init()
                request_start(
                    sim_distance=(mode == LuantiArenaMotionSettings.SIM_MODE_SIM),
                    api_live_pulse=(mode == LuantiArenaMotionSettings.SIM_MODE_LIVE),
                )
                start_sim_run(mode)
                if mode == LuantiArenaMotionSettings.SIM_MODE_SIM:
                    _start_arena_sim_publisher()
                    messages.success(
                        request,
                        _("Simulation gestartet (Race + MQTT wie ESP → Motion)."),
                    )
                else:
                    _stop_arena_sim_publisher()
                    messages.success(request, _("API-Live gestartet (Race + MQTT/ESP)."))
            elif action == "stop":
                request_stop()
                stop_sim_run()
                _stop_arena_sim_publisher()
                messages.success(request, _("Stop."))
            elif action == "init":
                assert_luanti_arena_sim_roster()
                request_init()
                messages.success(request, _("Init gesendet."))
            elif action == "clear_all":
                request_stop()
                stop_sim_run()
                _stop_arena_sim_publisher()
                request_clear_all()
                messages.success(request, _("Loren gelöscht."))
            else:
                messages.error(request, _("Unbekannte Aktion."))
        except (ArenaAssignError, ArenaRaceError) as exc:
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