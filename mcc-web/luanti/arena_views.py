# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import json
import time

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
from luanti.services.arena_measure import (
    get_measure_status,
    start_measure_run,
    stop_measure_run,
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


def _parse_sim_gui_options(request) -> dict:
    """Runden/Zeit-Auswahl aus dem Sim-Formular (auch ohne Start)."""
    sim_run_mode = str(request.POST.get("sim_run_mode") or "laps").strip().lower()
    if sim_run_mode not in ("laps", "timer"):
        sim_run_mode = "laps"
    try:
        target_laps = max(1, min(99, int(request.POST.get("target_laps") or 1)))
    except (TypeError, ValueError):
        target_laps = 1
    try:
        timer_seconds = max(1, min(3600, int(request.POST.get("timer_seconds") or 60)))
    except (TypeError, ValueError):
        timer_seconds = 60
    return {
        "sim_run_mode": sim_run_mode,
        "target_laps": target_laps,
        "timer_seconds": timer_seconds,
    }


def _persist_sim_gui_options(request) -> dict:
    """Persist Sim-GUI Runden/Zeit so Init/Stop/Reload die Auswahl behält."""
    opts = _parse_sim_gui_options(request)
    st = race_state.load_state()
    running = st.get("status") == race_state.STATUS_RUNNING
    if not running:
        try:
            persist_race_options(target_laps=opts["target_laps"])
        except ArenaRaceError:
            pass
        race_state.update_state(
            sim_run_mode=opts["sim_run_mode"],
            timer_limit_seconds=opts["timer_seconds"],
            target_laps=opts["target_laps"],
        )
    return opts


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
                _persist_sim_gui_options(request)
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
                opts = _parse_sim_gui_options(request)
                sim_run_mode = opts["sim_run_mode"]
                target_laps = opts["target_laps"]
                timer_seconds = opts["timer_seconds"]
                if sim_run_mode == "laps":
                    persist_race_options(race_mode="laps", target_laps=target_laps)
                else:
                    # Remember laps/timer draft even when starting a timed run.
                    try:
                        persist_race_options(target_laps=target_laps)
                    except ArenaRaceError:
                        pass
                # Timer mode: do not force MODE_VELOS; lap events are ignored while
                # sim_run_mode=timer.
                st = race_state.load_state()
                if not st.get("initialized"):
                    request_init()
                request_start(
                    sim_distance=(mode == LuantiArenaMotionSettings.SIM_MODE_SIM),
                    api_live_pulse=(mode == LuantiArenaMotionSettings.SIM_MODE_LIVE),
                    sim_run_mode=sim_run_mode,
                    # Always keep timer_seconds as UI draft; tick uses it only for timer mode.
                    timer_limit_seconds=timer_seconds,
                )
                start_sim_run(mode)
                if mode == LuantiArenaMotionSettings.SIM_MODE_SIM:
                    _start_arena_sim_publisher()
                    if sim_run_mode == "timer":
                        messages.success(
                            request,
                            _(
                                "Simulation gestartet (%(sec)s s Zeitrennen, "
                                "MQTT wie ESP → Motion)."
                            )
                            % {"sec": timer_seconds},
                        )
                    else:
                        messages.success(
                            request,
                            _("Simulation gestartet (%(laps)s Runden, MQTT wie ESP → Motion).")
                            % {"laps": target_laps},
                        )
                else:
                    _stop_arena_sim_publisher()
                    if sim_run_mode == "timer":
                        messages.success(
                            request,
                            _("API-Live gestartet (%(sec)s s Zeitrennen, MQTT/ESP).")
                            % {"sec": timer_seconds},
                        )
                    else:
                        messages.success(
                            request,
                            _("API-Live gestartet (%(laps)s Runden, MQTT/ESP).")
                            % {"laps": target_laps},
                        )
            elif action == "stop":
                opts = _parse_sim_gui_options(request)
                request_stop()
                stop_sim_run()
                _stop_arena_sim_publisher()
                stop_measure_run()
                # After stop: store form Runden/Zeit so Reload die Auswahl behält.
                try:
                    persist_race_options(target_laps=opts["target_laps"])
                except ArenaRaceError:
                    pass
                race_state.update_state(
                    sim_run_mode=opts["sim_run_mode"],
                    timer_limit_seconds=opts["timer_seconds"],
                    target_laps=opts["target_laps"],
                )
                messages.success(request, _("Stop."))
            elif action == "init":
                assert_luanti_arena_sim_roster()
                _persist_sim_gui_options(request)
                request_init()
                messages.success(request, _("Init gesendet."))
            elif action == "clear_all":
                opts = _parse_sim_gui_options(request)
                request_stop()
                stop_sim_run()
                _stop_arena_sim_publisher()
                stop_measure_run()
                request_clear_all()
                try:
                    persist_race_options(target_laps=opts["target_laps"])
                except ArenaRaceError:
                    pass
                race_state.update_state(
                    sim_run_mode=opts["sim_run_mode"],
                    timer_limit_seconds=opts["timer_seconds"],
                    target_laps=opts["target_laps"],
                )
                messages.success(request, _("Loren gelöscht."))
            elif action == "measure_start":
                assert_luanti_arena_sim_roster()
                _ensure_motion_bridge()
                start_measure_run()
                _start_arena_sim_publisher()
                messages.success(
                    request,
                    _(
                        "Messlauf gestartet: eine Runde Simulation — "
                        "Schienenblöcke und Weglänge werden gezählt."
                    ),
                )
            elif action == "measure_stop":
                request_stop()
                stop_sim_run()
                _stop_arena_sim_publisher()
                stop_measure_run()
                messages.success(request, _("Messlauf gestoppt."))
            else:
                messages.error(request, _("Unbekannte Aktion."))
        except (ArenaAssignError, ArenaRaceError) as exc:
            messages.error(request, str(exc))
        except Exception:
            logger.exception("[luanti_arena_sim] action failed")
            messages.error(request, _("Aktion fehlgeschlagen."))
        return redirect("admin:luanti_arena_sim")

    status = get_sim_status()
    race = get_race_status()
    publisher = bridge_status("luanti_arena_sim")
    motion_bridge_running = is_bridge_active("luanti_motion_bridge")
    measure = status.get("measure") or get_measure_status()
    target_laps = int(race.get("target_laps") or settings_obj.target_laps or 5)
    sim_run_mode = str(race.get("sim_run_mode") or "laps")
    if sim_run_mode not in ("laps", "timer"):
        sim_run_mode = "laps"
    try:
        timer_seconds = int(race.get("timer_limit_seconds") or 60)
    except (TypeError, ValueError):
        timer_seconds = 60
    timer_seconds = max(1, min(3600, timer_seconds))
    return render(
        request,
        "admin/luanti/luanti_arena_sim.html",
        {
            "title": title,
            "status": status,
            "settings": settings_obj,
            "arena_url": reverse("admin:luanti_arena"),
            "status_url": reverse("admin:luanti_arena_sim_status_json"),
            "can_manage_sessions": user_can_manage_luanti_sessions(request.user),
            "has_assigned": bool(status.get("lane_cards")),
            "sim_publisher_running": publisher.get("running"),
            "motion_bridge_running": motion_bridge_running,
            "measure": measure,
            "measure_json": json.dumps(measure, ensure_ascii=False),
            "target_laps": target_laps,
            "lap_presets": [1, 3, 5, 10, 20, 50],
            "sim_run_mode": sim_run_mode,
            "timer_seconds": timer_seconds,
            "timer_presets": [30, 60, 120, 300],
        },
    )


@user_passes_test(user_can_run_luanti_arena_sim)
@staff_member_required
@require_GET
def luanti_arena_sim_status_json(request):
    """Poll sim + measure progress for Admin GUI."""
    try:
        if race_state.load_state().get("status") == race_state.STATUS_RUNNING:
            race_tick_once()
    except Exception:
        logger.exception("[luanti_arena_sim] status tick failed")
    status = get_sim_status()
    race = get_race_status()
    started_at = race.get("started_at")
    sim_run_mode = str(race.get("sim_run_mode") or "")
    now = time.time()
    lane_progress = []
    for card in race.get("lane_cards") or []:
        live = card.get("live") or {}
        distance_m = live.get("distance_m")
        if distance_m is None and live.get("km") is not None:
            try:
                distance_m = round(float(live.get("km") or 0) * 1000.0, 1)
            except (TypeError, ValueError):
                distance_m = None
        finish_time_s = live.get("finish_time_s")
        elapsed_s = None
        if finish_time_s is not None:
            try:
                elapsed_s = float(finish_time_s)
            except (TypeError, ValueError):
                elapsed_s = None
        elif started_at and race.get("status") == "running" and not live.get("finished"):
            try:
                elapsed_s = max(0.0, now - float(started_at))
            except (TypeError, ValueError):
                elapsed_s = None
        lane_progress.append(
            {
                "lane_id": card.get("lane_id"),
                "lane_name": card.get("lane_name") or "",
                "cyclist": card.get("cyclist") or "",
                "lap": live.get("lap"),
                "finished": bool(live.get("finished")),
                "finish_time_s": finish_time_s,
                "elapsed_s": elapsed_s,
                "place": live.get("place"),
                "distance_m": distance_m,
                "rail_blocks": live.get("rail_blocks"),
                "km": live.get("km"),
            }
        )
    timer_limit = race.get("timer_limit_seconds")
    remaining_s = race.get("remaining_s")
    timer_expired = False
    if sim_run_mode == "timer" and timer_limit is not None:
        try:
            limit = max(1, int(timer_limit))
        except (TypeError, ValueError):
            limit = 0
        if remaining_s is not None:
            timer_expired = int(remaining_s) <= 0 and race.get("status") != "running"
        elif started_at and limit > 0:
            elapsed = now - float(started_at)
            timer_expired = elapsed >= limit
    return JsonResponse(
        {
            "status": status.get("status"),
            "race_status": race.get("status"),
            "sim_mode": status.get("sim_mode"),
            "sim_active": status.get("sim_active"),
            "last_error": status.get("last_error") or race.get("last_error") or "",
            "target_laps": race.get("target_laps"),
            "sim_run_mode": sim_run_mode,
            "timer_limit_seconds": timer_limit,
            "remaining_s": remaining_s,
            "timer_expired": timer_expired,
            "started_at": started_at,
            "lane_progress": lane_progress,
            "measure": status.get("measure") or get_measure_status(),
            "motion_bridge_running": is_bridge_active("luanti_motion_bridge"),
            "sim_publisher_running": bridge_status("luanti_arena_sim").get("running"),
        }
    )