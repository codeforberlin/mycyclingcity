# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    admin_views.py
# @note    Custom Django Admin pages for Luanti (mobile-first).

from __future__ import annotations

import logging
import os
import subprocess
import threading
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import user_passes_test
from django.core.paginator import Paginator
from django.db import connection
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

logger = logging.getLogger(__name__)

from luanti.consumers import LuantiEventConsumer
from luanti.models import (
    LuantiAccount,
    LuantiBridgeConnection,
    LuantiCityPreset,
    LuantiGameMod,
    LuantiGameModInstallLog,
    LuantiIntegrationConfig,
    LuantiSession,
    LuantiShopCategory,
    LuantiStation,
)
from luanti.services.bridge_connection import (
    bridge_is_online,
    get_connected_server_ids,
    mark_all_bridges_disconnected,
)
from luanti.services.city import mark_preset_run, preset_event_payload
from luanti.services.contentdb_client import (
    ContentDbError,
    game_supports_mtg_or_any,
    package_detail as contentdb_package_detail,
    search_mods as contentdb_search_mods,
)
from luanti.services.game_mod_dependencies import dependencies_unsatisfied_globally
from luanti.services.luanti_engine_version import (
    engine_version_source_label,
    get_luanti_engine_version_for_contentdb,
)
from luanti.services.game_mod_install import (
    GameModInstallError,
    install_from_contentdb,
    install_missing_dependencies,
    preview_install,
)
from luanti.services.game_mod_inventory import default_mods_dir, sync_db_from_scan
from luanti.services.game_mod_overlays import overlay_mod_names
from luanti.services.game_mod_updates import check_contentdb_updates
from luanti.services.permissions import (
    account_in_operator_session_scope,
    can_access_luanti_control,
    can_manage_luanti_game_mods,
    operator_session_top_ids,
    user_can_access_luanti_city,
    user_can_access_luanti_shop,
    user_can_change_luanti_player_inventory,
    user_can_sell_luanti_player_inventory,
    user_can_manage_luanti_accounts,
    user_can_manage_luanti_sessions,
    user_can_manage_luanti_stations,
    user_can_set_luanti_account_password,
    user_can_set_luanti_account_password_for,
    user_can_view_luanti_account_password,
    user_can_view_luanti_account_password_for,
)
from luanti.services.admin_inventory_sell import (
    SELL_ERROR_MESSAGES,
    AdminInventorySellError,
    admin_sell_inventory_slots,
    parse_sell_post,
    sell_preview_rows,
)
from luanti.services.inventory_admin import (
    INVENTORY_ERROR_MESSAGES,
    InventoryAdminError,
    editor_rows_from_payload,
    format_inventory_table_html,
    format_shop_credit_admin_label,
    inventory_summaries_for_account,
    live_push_status_message,
    normalize_mode,
    parse_inventory_post,
    save_player_inventory,
)
from luanti.services.session_control import (
    SessionError,
    account_duration_bounds,
    account_time_step_minutes,
    expire_due_sessions,
    extend_session,
    get_or_create_inventory,
    pause_session,
    reduce_session,
    resolve_duration_minutes,
    resume_session,
    set_session_mode,
    spawn_region_choices,
    start_session,
)
from luanti.services.presence import list_waiting, purge_stale_waiting


def _account_duration_meta(account: LuantiAccount) -> dict:
    """Display + form defaults for session duration on session tiles."""
    step = account_time_step_minutes(account)
    if account.session_unlimited:
        return {
            "unlimited": True,
            "default_minutes": 0,
            "min_minutes": None,
            "max_minutes": None,
            "step": step,
        }
    lo, hi = account_duration_bounds(account)
    return {
        "unlimited": False,
        "default_minutes": resolve_duration_minutes(account),
        "min_minutes": lo,
        "max_minutes": hi,
        "step": step,
    }


def _format_remaining_seconds(seconds: int | None) -> str | None:
    if seconds is None:
        return None
    seconds = max(0, int(seconds))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _get_luanti_script_path() -> Path:
    script_path = Path(settings.BASE_DIR) / "scripts" / "luanti_server.sh"
    if script_path.exists():
        return script_path
    return Path(settings.BASE_DIR).resolve() / "scripts" / "luanti_server.sh"


def _run_luanti_script(action: str, *, timeout: int = 60) -> dict:
    from luanti.services.luanti_runtime import run_luanti_script

    return run_luanti_script(action, timeout=timeout)


def _luanti_action_log_path() -> Path:
    logs = Path(getattr(settings, "LOGS_DIR", Path(settings.BASE_DIR) / "data" / "logs"))
    logs.mkdir(parents=True, exist_ok=True)
    return logs / "luanti-server-action.log"


def _spawn_luanti_script_background(action: str, *, timeout: int, username: str) -> None:
    """Run start/stop/restart off the request thread so the Admin fetch does not time out."""
    log_path = _luanti_action_log_path()

    def runner() -> None:
        try:
            with open(log_path, "a", encoding="utf-8") as log_handle:
                log_handle.write(
                    f"\n--- {action} started by {username} at {timezone.now().isoformat()} ---\n"
                )
                log_handle.flush()
            result = _run_luanti_script(action, timeout=timeout)
            with open(log_path, "a", encoding="utf-8") as log_handle:
                log_handle.write(
                    f"ok={result.get('ok')} running={result.get('running')}\n"
                    f"{result.get('output') or ''}\n"
                    f"{result.get('error') or ''}\n"
                )
            if action in ("stop", "restart") and result.get("ok"):
                mark_all_bridges_disconnected()
        except Exception:
            logger.exception("Background Luanti action %s failed", action)
            try:
                with open(log_path, "a", encoding="utf-8") as log_handle:
                    log_handle.write(f"EXCEPTION during {action}\n")
            except OSError:
                pass
        finally:
            connection.close()

    thread = threading.Thread(
        target=runner,
        name=f"luanti-admin-{action}",
        daemon=True,
    )
    thread.start()


def _get_luanti_server_status() -> dict:
    status = _run_luanti_script("status", timeout=10)
    return {
        "running": bool(status.get("running")),
        "output": status.get("output") or "",
        "error": status.get("error") or "",
        "dir": getattr(settings, "MCC_LUANTI_SERVER_DIR", ""),
        "world": getattr(settings, "MCC_LUANTI_WORLD", "mycyclingcity"),
        "log": getattr(settings, "MCC_LUANTI_SERVER_LOG", ""),
    }


@user_passes_test(can_access_luanti_control)
@staff_member_required
def luanti_control(request):
    from django.conf import settings

    from luanti.services.bridge_process import bridge_status
    from luanti.services.ws_policy import is_luanti_ws_listener_enabled
    from luanti.services.ws_url import build_luanti_websocket_url

    config = LuantiIntegrationConfig.get_config()
    server_status = _get_luanti_server_status()
    connected = get_connected_server_ids()
    server_running = bool(server_status.get("running"))
    bridges = list(LuantiBridgeConnection.objects.order_by("server_id"))
    ws_env_enabled = bool(settings.MCC_LUANTI_WS_ENABLED)
    ws_listener_on = is_luanti_ws_listener_enabled()
    from luanti.services.bridge_process import is_bridge_active
    from luanti.services.ws_health import probe_luanti_ws_tcp
    from mgmt.services.server_runtime import fetch_compose_service_states, resolve_backend

    ws_client = bridge_status("luanti_ws_bridge")
    motion_bridge = bridge_status("luanti_motion_bridge")
    ws_client_running = is_bridge_active("luanti_ws_bridge")
    motion_bridge_running = is_bridge_active("luanti_motion_bridge")

    daphne_tcp = probe_luanti_ws_tcp()
    compose_backend = resolve_backend() == "compose"
    asgi_compose: dict | None = None
    motion_compose: dict | None = None
    ws_compose: dict | None = None
    if compose_backend:
        for row in fetch_compose_service_states(
            ["asgi", "luanti_motion_bridge", "luanti_ws_bridge"]
        ).get("services", []):
            if row.get("name") == "asgi":
                asgi_compose = row
            elif row.get("name") == "luanti_motion_bridge":
                motion_compose = row
            elif row.get("name") == "luanti_ws_bridge":
                ws_compose = row

    daphne_ok = bool(daphne_tcp.get("reachable")) or bool(
        asgi_compose and asgi_compose.get("ok")
    )

    context = {
        "title": _("Luanti Control"),
        "config": config,
        "connected_ids": connected,
        "bridges": bridges,
        "bridge_online": server_running and bool(connected),
        "server_running": server_running,
        "server_status": server_status,
        "luanti_log_key": "luanti_server",
        "ws_env_enabled": ws_env_enabled,
        "ws_listener_on": ws_listener_on,
        "ws_url": build_luanti_websocket_url(),
        "ws_client": ws_client,
        "motion_bridge": motion_bridge,
        "ws_client_running": ws_client_running,
        "motion_bridge_running": motion_bridge_running,
        "daphne_tcp": daphne_tcp,
        "daphne_ok": daphne_ok,
        "asgi_compose": asgi_compose,
        "motion_compose": motion_compose,
        "ws_compose": ws_compose,
        "compose_backend": compose_backend,
    }
    return render(request, "admin/luanti/luanti_control.html", context)


@user_passes_test(can_access_luanti_control)
@staff_member_required
@require_POST
def luanti_action(request, action: str):
    from luanti.services.bridge_process import run_bridge_script
    from luanti.services.ws_policy import set_ws_listener_enabled

    allowed = {
        "server-start",
        "server-stop",
        "server-status",
        "server-restart",
        "ws-listener-start",
        "ws-listener-stop",
        "ws-bridge-start",
        "ws-bridge-stop",
        "ws-bridge-status",
        "motion-bridge-start",
        "motion-bridge-stop",
        "motion-bridge-status",
    }
    if action not in allowed:
        return JsonResponse({"success": False, "error": _("Invalid action")}, status=400)

    if action == "ws-listener-start":
        set_ws_listener_enabled(True)
        return JsonResponse({"success": True, "message": _("WebSocket-Listener aktiv")})
    if action == "ws-listener-stop":
        set_ws_listener_enabled(False)
        return JsonResponse({"success": True, "message": _("WebSocket-Listener aus")})

    bridge_actions = {
        "ws-bridge-start": ("luanti_ws_bridge.sh", "start"),
        "ws-bridge-stop": ("luanti_ws_bridge.sh", "stop"),
        "ws-bridge-status": ("luanti_ws_bridge.sh", "status"),
        "motion-bridge-start": ("luanti_motion_bridge.sh", "start"),
        "motion-bridge-stop": ("luanti_motion_bridge.sh", "stop"),
        "motion-bridge-status": ("luanti_motion_bridge.sh", "status"),
    }
    if action in bridge_actions:
        script_name, sub = bridge_actions[action]
        if action == "ws-bridge-start":
            set_ws_listener_enabled(True)
        result = run_bridge_script(script_name, sub, timeout=120 if sub == "start" else 15)
        if result.get("ok"):
            return JsonResponse(
                {
                    "success": True,
                    "running": result.get("running"),
                    "message": result.get("output") or _("OK"),
                }
            )
        return JsonResponse(
            {
                "success": False,
                "running": result.get("running"),
                "error": result.get("error") or _("Failed"),
            },
            status=400,
        )

    script_action = {
        "server-start": "start",
        "server-stop": "stop",
        "server-status": "status",
        "server-restart": "restart",
    }[action]
    timeout = 180 if script_action in ("stop", "restart") else 120 if script_action == "start" else 10
    if script_action == "status":
        from luanti.services.bridge_process import is_bridge_active

        result = _run_luanti_script(script_action, timeout=timeout)
        ws_up = is_bridge_active("luanti_ws_bridge")
        motion_up = is_bridge_active("luanti_motion_bridge")
        return JsonResponse(
            {
                "success": True,
                "running": result.get("running"),
                "ws_bridge_running": ws_up,
                "motion_bridge_running": motion_up,
                "companions_ready": bool(ws_up and motion_up),
                "message": result.get("output") or "",
            }
        )

    # Long-running: answer immediately and finish in a background thread so the
    # browser fetch does not hit NetworkError while prepare/companions/stop run.
    if script_action == "stop":
        mark_all_bridges_disconnected()
        expected_running = False
        expect_companions = False
        message = _("Server-Stop gestartet (Sessions werden gesichert)…")
    elif script_action == "start":
        expected_running = True
        expect_companions = True
        message = _("Server-Start gestartet…")
    else:
        mark_all_bridges_disconnected()
        expected_running = True
        expect_companions = True
        message = _("Server-Neustart gestartet (Sessions werden gesichert)…")

    _spawn_luanti_script_background(
        script_action,
        timeout=timeout,
        username=getattr(request.user, "username", "") or "?",
    )
    return JsonResponse(
        {
            "success": True,
            "background": True,
            "expected_running": expected_running,
            "expect_companions": expect_companions,
            "running": expected_running if script_action == "start" else False,
            "message": message,
        },
        status=202,
    )


def _get_luanti_account_for_operator(user, account_id) -> LuantiAccount:
    account = get_object_or_404(LuantiAccount, pk=account_id)
    if not account_in_operator_session_scope(user, account):
        raise Http404
    return account


def _validate_home_top_for_operator(user, home_id_raw: str | None) -> int | None:
    """Return TOP pk or None; raises ValueError with message key for scoped operators."""
    allowed_tops = operator_session_top_ids(user)
    if not home_id_raw:
        if allowed_tops is not None:
            raise ValueError("home_required")
        return None
    home_id = int(home_id_raw)
    if allowed_tops is not None and home_id not in allowed_tops:
        raise ValueError("home_forbidden")
    return home_id


LUANTI_ACCOUNTS_PAGE_SIZE = 25
LUANTI_TOP_UNASSIGNED = 0


def _luanti_top_groups_for_user(user):
    from api.models import Group

    allowed_tops = operator_session_top_ids(user)
    top_qs = Group.objects.filter(parent__isnull=True).order_by("name")
    if allowed_tops is not None:
        top_qs = top_qs.filter(pk__in=allowed_tops) if allowed_tops else top_qs.none()
    return list(top_qs), allowed_tops


def _parse_luanti_accounts_top_filter(params, allowed_tops):
    raw = (params.get("top") or "").strip()
    if not raw:
        return None
    try:
        top_id = int(raw)
    except ValueError:
        return None
    if top_id == LUANTI_TOP_UNASSIGNED:
        if allowed_tops is not None:
            return None
        return LUANTI_TOP_UNASSIGNED
    if allowed_tops is not None and top_id not in allowed_tops:
        return None
    return top_id


def _luanti_accounts_queryset(user, *, selected_top_id, search_q, status_filter):
    accounts = LuantiAccount.objects.select_related(
        "assigned_to_group", "active_wallet"
    ).order_by("assigned_to_group__name", "sort_order", "login_name")
    allowed_tops = operator_session_top_ids(user)
    if allowed_tops is not None:
        accounts = accounts.filter(assigned_to_group_id__in=allowed_tops)
    if selected_top_id == LUANTI_TOP_UNASSIGNED:
        accounts = accounts.filter(assigned_to_group__isnull=True)
    elif selected_top_id is not None:
        accounts = accounts.filter(assigned_to_group_id=selected_top_id)
    if status_filter == "active":
        accounts = accounts.filter(is_active=True)
    elif status_filter == "inactive":
        accounts = accounts.filter(is_active=False)
    q = (search_q or "").strip()
    if q:
        accounts = accounts.filter(
            Q(login_name__icontains=q)
            | Q(id_tag__icontains=q)
            | Q(display_name__icontains=q)
        )
    return accounts


def _luanti_accounts_list_redirect(request):
    params = request.GET.copy()
    if "page" in params and params.get("page") in ("", "1"):
        del params["page"]
    url = reverse("admin:luanti_accounts")
    if params:
        return redirect(f"{url}?{params.urlencode()}")
    return redirect(url)


def _accounts_list_filters_from_mapping(mapping, allowed_tops) -> tuple:
    selected_top_id = _parse_luanti_accounts_top_filter(mapping, allowed_tops)
    search_q = (mapping.get("q") or "").strip()
    status_filter = (mapping.get("status") or "all").strip()
    if status_filter not in ("active", "inactive", "all"):
        status_filter = "all"
    return selected_top_id, search_q, status_filter


def _provision_bridge_messages(request, *, queued: int) -> None:
    if queued <= 0:
        return
    messages.success(
        request,
        _("%(count)s Passwort/Passwörter zur Übertragung an den Luanti-Server vorgemerkt.")
        % {"count": queued},
    )
    if not bridge_is_online():
        messages.warning(
            request,
            _(
                "Bridge derzeit offline — Befehle liegen in der Warteschlange. "
                "Luanti-Server starten und kurz warten, bis „Auf Server gesetzt“ erscheint."
            ),
        )


def _luanti_account_detail_redirect(account_id: int):
    return redirect("admin:luanti_account_detail", account_id=account_id)


def luanti_account_mode_choices():
    return [(value, str(label)) for value, label in LuantiAccount.MODE_CHOICES]


def _handle_luanti_account_post(request, account: LuantiAccount) -> bool:
    """Apply POST mutation for one account. Returns True if handled."""
    from luanti.services.password_audit import log_luanti_password_action
    from luanti.services.passwords import provision_account_password
    from luanti.services.wallet import candidate_wallet_groups

    action = request.POST.get("action")
    valid_modes = {value for value, _ in LuantiAccount.MODE_CHOICES}
    if action == "set_default_mode":
        mode = (request.POST.get("default_mode") or "").strip()
        if mode not in valid_modes:
            messages.error(request, _("Ungültiger Modus."))
            return True
        account.default_mode = mode
        account.save(update_fields=["default_mode", "updated_at"])
        messages.success(request, _("Standard-Modus gespeichert."))
        return True
    if action == "set_flags":
        account.is_active = bool(request.POST.get("is_active"))
        account.server_op = bool(request.POST.get("server_op"))
        account.allow_fly = bool(request.POST.get("allow_fly"))
        account.save(
            update_fields=["is_active", "server_op", "allow_fly", "updated_at"]
        )
        messages.success(request, _("Account-Flags gespeichert."))
        return True
    if action == "toggle":
        account.is_active = not account.is_active
        account.save(update_fields=["is_active", "updated_at"])
        messages.success(request, _("Account aktualisiert."))
        return True
    if action == "reset_password":
        if not user_can_set_luanti_account_password_for(request.user, account):
            messages.error(
                request,
                _("Passwort ändern ist für diesen Account nicht erlaubt."),
            )
            return True
        password = (request.POST.get("login_password") or "").strip()
        stored = provision_account_password(account, password or None)
        log_luanti_password_action(
            action="reset",
            user_id=request.user.pk,
            account=account,
        )
        messages.success(request, _("Passwort wurde neu gesetzt."))
        if user_can_view_luanti_account_password_for(request.user, account):
            messages.info(
                request,
                _("Neues Passwort für %(name)s (bitte kopieren): %(pwd)s")
                % {"name": account.login_name, "pwd": stored},
            )
        return True
    if action == "provision_server_password":
        if not user_can_set_luanti_account_password_for(request.user, account):
            messages.error(
                request,
                _("Passwort synchronisieren ist für diesen Account nicht erlaubt."),
            )
            return True
        if not (account.login_password or "").strip():
            messages.error(
                request,
                _("Kein Passwort in MCC gespeichert — zuerst Passwort setzen."),
            )
            return True
        provision_account_password(account, account.login_password)
        log_luanti_password_action(
            action="provision",
            user_id=request.user.pk,
            account=account,
        )
        messages.success(
            request,
            _("Passwort für %(name)s zur Übertragung an den Luanti-Server vorgemerkt.")
            % {"name": account.login_name},
        )
        if not bridge_is_online():
            messages.warning(
                request,
                _(
                    "Bridge offline — Befehl liegt in der Warteschlange, bis der Server heartbeated."
                ),
            )
        return True
    if action == "set_wallet":
        home_id = request.POST.get("assigned_to_group") or ""
        wallet_id = request.POST.get("active_wallet") or ""
        wallet_mode = request.POST.get("wallet_mode") or LuantiAccount.WALLET_FIXED
        try:
            home_pk = _validate_home_top_for_operator(
                request.user, home_id if home_id else None
            )
        except ValueError:
            messages.error(
                request,
                _("Diese Heimat-Gruppe dürfen Sie nicht zuweisen."),
            )
            return True
        account.assigned_to_group_id = home_pk
        account.active_wallet_id = int(wallet_id) if wallet_id else None
        if wallet_mode in dict(LuantiAccount.WALLET_MODE_CHOICES):
            account.wallet_mode = wallet_mode
        if account.assigned_to_group_id and account.active_wallet_id:
            allowed = {g.pk for g in candidate_wallet_groups(account.assigned_to_group)}
            if account.active_wallet_id not in allowed:
                account.active_wallet_id = None
                messages.warning(
                    request,
                    _("Wallet gehört nicht zur Heimat-Gruppe — Auswahl zurückgesetzt."),
                )
        account.save(
            update_fields=[
                "assigned_to_group",
                "active_wallet",
                "wallet_mode",
                "updated_at",
            ]
        )
        messages.success(request, _("Wallet-Zuweisung gespeichert."))
        return True
    if action == "set_session_limits":

        def _opt_int(key):
            raw = (request.POST.get(key) or "").strip()
            if raw == "":
                return None
            return max(0, int(raw))

        try:
            account.session_duration_minutes = _opt_int("session_duration_minutes")
            account.session_duration_min_minutes = _opt_int("session_duration_min_minutes")
            account.session_duration_max_minutes = _opt_int("session_duration_max_minutes")
            step_raw = _opt_int("session_add_minutes")
            account.session_add_minutes = (
                max(1, step_raw) if step_raw is not None else None
            )
        except (TypeError, ValueError):
            messages.error(request, _("Ungültige Minutenwerte."))
            return True
        account.session_unlimited = bool(request.POST.get("session_unlimited"))
        if (
            account.session_duration_min_minutes is not None
            and account.session_duration_max_minutes is not None
            and account.session_duration_min_minutes
            > account.session_duration_max_minutes
        ):
            messages.error(request, _("Minimum darf nicht größer als Maximum sein."))
            return True
        account.save(
            update_fields=[
                "session_duration_minutes",
                "session_duration_min_minutes",
                "session_duration_max_minutes",
                "session_add_minutes",
                "session_unlimited",
                "updated_at",
            ]
        )
        messages.success(request, _("Session-Dauer gespeichert."))
        return True
    return False


@user_passes_test(user_can_manage_luanti_accounts)
@staff_member_required
def luanti_accounts(request):
    from luanti.services.password_audit import log_luanti_password_action
    from luanti.services.passwords import provision_account_password
    from luanti.services.wallet import leaves_by_home_payload, wallet_payload

    can_set_password = user_can_set_luanti_account_password(request.user)
    top_groups, allowed_tops = _luanti_top_groups_for_user(request.user)
    show_unassigned_top = allowed_tops is None

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "create":
            login_name = (request.POST.get("login_name") or "").strip()
            id_tag = (request.POST.get("id_tag") or login_name).strip()
            password = ""
            if can_set_password:
                password = (request.POST.get("login_password") or "").strip()
            home_raw = request.POST.get("assigned_to_group") or None
            wallet_id = request.POST.get("active_wallet") or None
            wallet_mode = request.POST.get("wallet_mode") or LuantiAccount.WALLET_FIXED
            if login_name:
                try:
                    home_pk = _validate_home_top_for_operator(request.user, home_raw)
                except ValueError as exc:
                    if str(exc) == "home_required":
                        messages.error(
                            request,
                            _("Heimat-Gruppe (TOP) ist für Ihre Rolle erforderlich."),
                        )
                    else:
                        messages.error(
                            request,
                            _("Diese Heimat-Gruppe dürfen Sie nicht zuweisen."),
                        )
                    return _luanti_accounts_list_redirect(request)
                valid_modes = {value for value, _ in LuantiAccount.MODE_CHOICES}
                default_mode = (request.POST.get("default_mode") or "play").strip()
                if default_mode not in valid_modes:
                    default_mode = LuantiAccount.MODE_PLAY
                defaults = {
                    "id_tag": id_tag or login_name,
                    "allowed_modes": ["play", "plan", "build", "watch"],
                    "default_mode": default_mode,
                    "is_active": request.POST.get("is_active") == "1",
                    "server_op": request.POST.get("server_op") == "1",
                    "allow_fly": request.POST.get("allow_fly") == "1",
                    "wallet_mode": wallet_mode
                    if wallet_mode in dict(LuantiAccount.WALLET_MODE_CHOICES)
                    else LuantiAccount.WALLET_FIXED,
                }
                if home_pk is not None:
                    defaults["assigned_to_group_id"] = home_pk
                if wallet_id:
                    defaults["active_wallet_id"] = int(wallet_id)
                account, created = LuantiAccount.objects.get_or_create(
                    login_name=login_name,
                    defaults=defaults,
                )
                if not account_in_operator_session_scope(request.user, account):
                    messages.error(
                        request,
                        _("Kein Zugriff auf diesen Account."),
                    )
                    return _luanti_accounts_list_redirect(request)
                if created or not account.login_password or password:
                    if password and not user_can_set_luanti_account_password_for(
                        request.user, account
                    ):
                        password = ""
                    stored = provision_account_password(account, password or None)
                    log_luanti_password_action(
                        action="create" if created else "provision",
                        user_id=request.user.pk,
                        account=account,
                    )
                    if created:
                        messages.success(request, _("Account angelegt."))
                    messages.success(request, _("Passwort wurde gesetzt."))
                    if user_can_view_luanti_account_password_for(request.user, account):
                        messages.info(
                            request,
                            _(
                                "Login-Passwort für %(name)s (bitte kopieren und im "
                                "Luanti Client hinterlegen): %(pwd)s"
                            )
                            % {"name": account.login_name, "pwd": stored},
                        )
                else:
                    messages.info(request, _("Account existiert bereits."))
                return _luanti_account_detail_redirect(account.pk)
            return _luanti_accounts_list_redirect(request)
        if action == "provision_server_passwords":
            if not can_set_password:
                messages.error(
                    request,
                    _("Keine Berechtigung zum Synchronisieren von Login-Passwörtern."),
                )
                return _luanti_accounts_list_redirect(request)
            from luanti.services.password_audit import log_luanti_password_bulk_provision
            from luanti.services.passwords import bulk_provision_account_passwords

            selected_top_id, search_q, status_filter = _accounts_list_filters_from_mapping(
                request.POST, allowed_tops
            )
            include_inactive = request.POST.get("include_inactive") == "1"
            only_unprovisioned = request.POST.get("only_unprovisioned") == "1"
            accounts = _luanti_accounts_queryset(
                request.user,
                selected_top_id=selected_top_id,
                search_q=search_q,
                status_filter=status_filter,
            )
            if not include_inactive and status_filter == "all":
                accounts = accounts.filter(is_active=True)
            result = bulk_provision_account_passwords(
                accounts.order_by("login_name"),
                only_unprovisioned=only_unprovisioned,
                can_provision=lambda a: user_can_set_luanti_account_password_for(
                    request.user, a
                ),
            )
            log_luanti_password_bulk_provision(
                user_id=request.user.pk,
                queued=result.queued,
                skipped_permission=result.skipped_permission,
                skipped_no_password=result.skipped_no_password,
                skipped_already_provisioned=result.skipped_already_provisioned,
            )
            if result.queued == 0:
                messages.info(
                    request,
                    _("Keine Accounts zur Synchronisation ausgewählt (Filter oder bereits gesetzt)."),
                )
            else:
                _provision_bridge_messages(request, queued=result.queued)
            if result.skipped_permission:
                messages.warning(
                    request,
                    _("%(n)s Account(s) übersprungen (keine Berechtigung).")
                    % {"n": result.skipped_permission},
                )
            from django.http import QueryDict

            redirect_params = QueryDict(mutable=True)
            for key in ("top", "status", "q", "page"):
                val = (request.POST.get(key) or "").strip()
                if val:
                    redirect_params[key] = val
            url = reverse("admin:luanti_accounts")
            if redirect_params:
                return redirect(f"{url}?{redirect_params.urlencode()}")
            return redirect(url)
        account_id = request.POST.get("account_id")
        if account_id and action in (
            "set_flags",
            "toggle",
            "reset_password",
            "provision_server_password",
            "set_wallet",
            "set_session_limits",
        ):
            account = _get_luanti_account_for_operator(request.user, account_id)
            _handle_luanti_account_post(request, account)
            return _luanti_account_detail_redirect(account.pk)
        messages.error(
            request,
            _("Account-Änderungen bitte auf der Detailseite vornehmen."),
        )
        return _luanti_accounts_list_redirect(request)

    selected_top_id, search_q, status_filter = _accounts_list_filters_from_mapping(
        request.GET, allowed_tops
    )

    accounts = _luanti_accounts_queryset(
        request.user,
        selected_top_id=selected_top_id,
        search_q=search_q,
        status_filter=status_filter,
    )
    paginator = Paginator(accounts, LUANTI_ACCOUNTS_PAGE_SIZE)
    page_number = request.GET.get("page") or "1"
    page_obj = paginator.get_page(page_number)

    account_rows = []
    for a in page_obj.object_list:
        wp = wallet_payload(a)
        account_rows.append(
            {
                "account": a,
                "wallet": wp,
            }
        )

    query_params = request.GET.copy()
    if "page" in query_params:
        del query_params["page"]

    provision_pending_count = (
        accounts.exclude(login_password="")
        .filter(password_provisioned=False, is_active=True)
        .count()
    )

    return render(
        request,
        "admin/luanti/luanti_accounts.html",
        {
            "title": _("Accounts"),
            "account_rows": account_rows,
            "page_obj": page_obj,
            "top_groups": top_groups,
            "selected_top_id": selected_top_id,
            "show_unassigned_top": show_unassigned_top,
            "search_q": search_q,
            "status_filter": status_filter,
            "list_query": query_params.urlencode(),
            "leaves_by_home": leaves_by_home_payload(top_groups),
            "wallet_mode_choices": LuantiAccount.WALLET_MODE_CHOICES,
            "mode_choices": luanti_account_mode_choices(),
            "can_set_password": can_set_password,
            "require_home_top": allowed_tops is not None,
            "create_default_top_id": selected_top_id
            if selected_top_id and selected_top_id != LUANTI_TOP_UNASSIGNED
            else None,
            "bridge_online": bridge_is_online(),
            "provision_pending_count": provision_pending_count,
        },
    )


@user_passes_test(user_can_manage_luanti_accounts)
@staff_member_required
def luanti_account_detail(request, account_id: int):
    from luanti.services.wallet import (
        candidate_wallet_groups,
        leaves_by_home_payload,
        wallet_payload,
    )

    account = _get_luanti_account_for_operator(request.user, account_id)
    if request.method == "POST":
        if _handle_luanti_account_post(request, account):
            return _luanti_account_detail_redirect(account.pk)
        messages.error(request, _("Unbekannte Aktion."))
        return _luanti_account_detail_redirect(account.pk)

    top_groups, _allowed_tops = _luanti_top_groups_for_user(request.user)
    wp = wallet_payload(account)
    can_edit_inventory = user_can_change_luanti_player_inventory(request.user)
    return render(
        request,
        "admin/luanti/luanti_account_detail.html",
        {
            "title": account.label,
            "account": account,
            "wallet": wp,
            "wallet_choices": candidate_wallet_groups(account.assigned_to_group),
            "top_groups": top_groups,
            "leaves_by_home": leaves_by_home_payload(top_groups),
            "wallet_mode_choices": LuantiAccount.WALLET_MODE_CHOICES,
            "mode_choices": luanti_account_mode_choices(),
            "can_view_password": user_can_view_luanti_account_password_for(
                request.user, account
            ),
            "can_set_password": user_can_set_luanti_account_password_for(
                request.user, account
            ),
            "require_home_top": operator_session_top_ids(request.user) is not None,
            "inventory_summaries": inventory_summaries_for_account(account),
            "can_edit_inventory": can_edit_inventory,
            "can_sell_inventory": user_can_sell_luanti_player_inventory(request.user),
        },
    )


@user_passes_test(user_can_change_luanti_player_inventory)
@staff_member_required
def luanti_account_inventory_edit(request, account_id: int, mode: str):
    account = _get_luanti_account_for_operator(request.user, account_id)
    try:
        mode = normalize_mode(mode)
    except InventoryAdminError:
        raise Http404 from None

    inv = get_or_create_inventory(account, mode)
    labels = dict(inv._meta.get_field("mode").choices)
    mode_label = str(labels.get(mode, mode))
    can_sell = user_can_sell_luanti_player_inventory(request.user) and (
        mode == LuantiAccount.MODE_BUILD
    )

    if request.method == "POST":
        if request.POST.get("submit_sell"):
            if not can_sell:
                messages.error(request, _("Keine Berechtigung zum Verkauf."))
            elif request.POST.get("sell_confirm") != "yes":
                messages.error(
                    request,
                    SELL_ERROR_MESSAGES.get("confirm_required"),
                )
            else:
                try:
                    selections = parse_sell_post(request.POST)
                    result = admin_sell_inventory_slots(
                        inv=inv,
                        selections=selections,
                        operator_user=request.user,
                    )
                    inv = result["inv"]
                    consumed = result["consumed"]
                    rejected = result["rejected"]
                    if consumed:
                        msg = _(
                            "Verkauft: %(n)s Stack(s), %(velos)s Velos gutgeschrieben"
                            " (Wallet: %(wallet)s)."
                        ) % {
                            "n": len(consumed),
                            "velos": result["refunded_total"],
                            "wallet": result["wallet_group_name"] or "—",
                        }
                        if result["pushed"]:
                            msg = _("%(msg)s %(live)s") % {
                                "msg": msg,
                                "live": _("Live an verbundenen Spieler übertragen."),
                            }
                        messages.success(request, msg)
                    elif not rejected:
                        messages.warning(
                            request,
                            SELL_ERROR_MESSAGES.get("nothing_selected"),
                        )
                    for row in rejected:
                        messages.warning(
                            request,
                            _("Slot %(slot)s (%(item)s): %(reason)s")
                            % {
                                "slot": row.get("slot", "?"),
                                "item": row.get("item_name") or "—",
                                "reason": row.get("label") or row.get("reason"),
                            },
                        )
                    return redirect(
                        "admin:luanti_account_inventory_edit",
                        account_id=account.pk,
                        mode=mode,
                    )
                except AdminInventorySellError as exc:
                    messages.error(
                        request,
                        SELL_ERROR_MESSAGES.get(exc.code, str(exc)),
                    )
        else:
            try:
                rows = parse_inventory_post(request.POST)
                inv, pushed = save_player_inventory(inv, rows)
                messages.success(request, live_push_status_message(pushed, inv))
                return redirect(
                    "admin:luanti_account_inventory_edit",
                    account_id=account.pk,
                    mode=mode,
                )
            except InventoryAdminError as exc:
                messages.error(
                    request,
                    INVENTORY_ERROR_MESSAGES.get(exc.code, str(exc)),
                )

    editor_rows = editor_rows_from_payload(inv.payload)
    sell_meta_by_index: list[dict | None] = []
    if can_sell:
        preview = sell_preview_rows(account, inv.payload)
        by_slot = {int(r["slot"]): r for r in preview if r.get("slot") is not None}
        for er in editor_rows:
            if not (er.get("name") or "").strip():
                sell_meta_by_index.append(None)
                continue
            try:
                slot = int(er.get("slot") or 0)
            except (TypeError, ValueError):
                slot = 0
            pr = by_slot.get(slot) or {}
            hint = pr.get("sell_hint") or {}
            sell_meta_by_index.append(
                {
                    "slot": slot,
                    "is_plan": pr.get("is_plan", False),
                    "sellable": bool(hint.get("sellable")) and not pr.get("is_plan"),
                    "credit_label": format_shop_credit_admin_label(hint),
                    "expected_velos_full": pr.get("expected_velos_full", 0),
                    "buy_price_velos": int(hint.get("buy_price_velos") or 0),
                    "count": int(er.get("count") or 1),
                }
            )
    else:
        sell_meta_by_index = [None] * len(editor_rows)

    return render(
        request,
        "admin/luanti/luanti_account_inventory_edit.html",
        {
            "title": _("Inventar %(mode)s — %(account)s")
            % {"mode": mode_label, "account": account.login_name},
            "account": account,
            "mode": mode,
            "mode_label": mode_label,
            "inv": inv,
            "editor_rows": editor_rows,
            "preview_table": format_inventory_table_html(inv.payload, account=account),
            "can_sell": can_sell,
            "editor_sell_pairs": list(zip(editor_rows, sell_meta_by_index, strict=False)),
        },
    )


@user_passes_test(user_can_view_luanti_account_password)
@staff_member_required
@require_POST
def luanti_account_reveal_password(request, account_id: int):
    from luanti.services.password_audit import log_luanti_password_action

    account = get_object_or_404(LuantiAccount, pk=account_id)
    if not user_can_view_luanti_account_password_for(request.user, account):
        return JsonResponse({"ok": False, "error": "forbidden"}, status=403)
    log_luanti_password_action(
        action="reveal",
        user_id=request.user.pk,
        account=account,
    )
    return JsonResponse(
        {
            "ok": True,
            "password": account.login_password or "",
        }
    )


@user_passes_test(user_can_manage_luanti_sessions)
@staff_member_required
def luanti_sessions(request):
    def _sessions_redirect():
        from django.urls import reverse

        url = reverse("admin:luanti_sessions")
        top = (request.POST.get("top") or request.GET.get("top") or "").strip()
        if top:
            return redirect(f"{url}?top={top}")
        return redirect(url)

    if request.method == "POST":
        action = request.POST.get("action")
        account_id = request.POST.get("account_id")
        session_id = request.POST.get("session_id")
        try:
            if action == "start" and account_id:
                account = get_object_or_404(LuantiAccount, pk=account_id)
                if not account_in_operator_session_scope(request.user, account):
                    raise SessionError("group_out_of_scope")
                if not account.is_active:
                    raise SessionError("account_inactive")
                # Only start sessions for players currently waiting in-game
                # (same policy as Minecraft lobby freigabe).
                waiting_now = {
                    w.account_id for w in list_waiting()
                }
                if account.pk not in waiting_now:
                    raise SessionError("not_waiting")
                mode = request.POST.get("mode") or account.default_mode
                wallet_raw = request.POST.get("wallet_group") or ""
                wallet_group = None
                if wallet_raw:
                    from api.models import Group

                    wallet_group = Group.objects.filter(pk=int(wallet_raw)).first()
                duration_override = None
                if request.POST.get("session_unlimited"):
                    duration_override = 0
                else:
                    raw_dur = (request.POST.get("duration_minutes") or "").strip()
                    if raw_dur != "":
                        try:
                            duration_override = max(0, int(raw_dur))
                        except ValueError:
                            raise SessionError("invalid_duration")
                from luanti.services.world_tickets import normalize_ticket_count

                ticket_count = normalize_ticket_count(
                    request.POST.get("ticket_count")
                )
                session = start_session(
                    account=account,
                    mode=mode,
                    source=LuantiSession.SOURCE_ADMIN,
                    duration=duration_override,
                    started_by=request.user,
                    wallet_group=wallet_group,
                    teleport_to_spawn=bool(request.POST.get("teleport_to_spawn")),
                    allow_fly=bool(request.POST.get("allow_fly")),
                    motion_player_drive=bool(request.POST.get("motion_player_drive")),
                    spawn_region_id=(request.POST.get("spawn_region_id") or "").strip()
                    or None,
                    ticket_count=ticket_count,
                )
                from luanti.services.session_device import (
                    bind_device_to_luanti_session,
                    motion_devices_for_account_top,
                    resolve_device_for_freigabe,
                )

                device = resolve_device_for_freigabe(
                    request.POST.get("mcc_device_id") or "",
                    account,
                    allowed_top_group_ids=operator_session_top_ids(request.user),
                )
                # Fahrrad ohne Box-Auswahl: einzige TOP-Box automatisch zuweisen.
                if device is None and bool(session.motion_player_drive):
                    candidates = motion_devices_for_account_top(
                        account,
                        allowed_top_group_ids=operator_session_top_ids(request.user),
                    )
                    if len(candidates) == 1:
                        device = resolve_device_for_freigabe(
                            str(candidates[0]["id"]),
                            account,
                            allowed_top_group_ids=operator_session_top_ids(
                                request.user
                            ),
                        )
                bind_device_to_luanti_session(session, device)
                from luanti.services.session_device import bound_device_payload_for_session

                box = bound_device_payload_for_session(session)
                # Notify bridge so waiting client can apply session without re-login.
                LuantiEventConsumer.push_to_all_sync(
                    {
                        "type": "SESSION_STARTED",
                        "player": account.login_name,
                        "mode": mode,
                        "session_id": str(session.session_id),
                        "mcc_box_name": box["mcc_box_name"],
                        "mcc_box_id": box["mcc_box_id"],
                        "motion_player_drive": bool(session.motion_player_drive),
                    }
                )
                if device:
                    messages.success(
                        request,
                        _("Session gestartet — Box %(box)s zugewiesen.")
                        % {"box": device.display_name or device.name},
                    )
                else:
                    messages.success(request, _("Session gestartet."))
                if session.world_ticket_count:
                    messages.success(
                        request,
                        _("%(n)s MCC-Ticket(s) werden beim Join vergeben.")
                        % {"n": session.world_ticket_count},
                    )
            elif action == "set_default_mode" and account_id:
                account = get_object_or_404(LuantiAccount, pk=account_id)
                if not account_in_operator_session_scope(request.user, account):
                    raise SessionError("group_out_of_scope")
                mode = (request.POST.get("mode") or "").strip()
                allowed = account.resolved_allowed_modes()
                if mode not in allowed:
                    raise SessionError("mode_not_allowed")
                account.default_mode = mode
                account.save(update_fields=["default_mode", "updated_at"])
            elif action == "kick" and session_id:
                # Do not end_session here — bridge kicks, on_leaveplayer posts
                # inventory to /session/leave/ which ends the session with payload.
                # If the player is offline, the bridge ends without inventory.
                session = get_object_or_404(LuantiSession, pk=session_id)
                if not account_in_operator_session_scope(request.user, session.account):
                    raise SessionError("group_out_of_scope")
                LuantiEventConsumer.push_to_all_sync(
                    {
                        "type": "KICK_PLAYER",
                        "player": session.login_name,
                        "reason": "session_ended",
                    }
                )
                messages.success(
                    request,
                    _("Kick gesendet — Inventar wird beim Verlassen gesichert."),
                )
            elif action == "extend" and session_id:
                session = get_object_or_404(LuantiSession, pk=session_id)
                if not account_in_operator_session_scope(request.user, session.account):
                    raise SessionError("group_out_of_scope")
                raw_add = (request.POST.get("adjust_minutes") or "").strip()
                try:
                    add = int(raw_add) if raw_add else None
                except ValueError:
                    raise SessionError("invalid_duration")
                extend_session(session, minutes=add)
                messages.success(request, _("Zeit verlängert."))
            elif action == "reduce" and session_id:
                session = get_object_or_404(LuantiSession, pk=session_id)
                if not account_in_operator_session_scope(request.user, session.account):
                    raise SessionError("group_out_of_scope")
                raw_sub = (request.POST.get("adjust_minutes") or "").strip()
                try:
                    sub = int(raw_sub) if raw_sub else None
                except ValueError:
                    raise SessionError("invalid_duration")
                reduce_session(session, minutes=sub)
                messages.success(request, _("Zeit gekürzt."))
            elif action == "pause" and session_id:
                session = get_object_or_404(LuantiSession, pk=session_id)
                if not account_in_operator_session_scope(request.user, session.account):
                    raise SessionError("group_out_of_scope")
                pause_session(session)
                # Freeze in-game: shout-only + Lua physics_override (no walk/fly).
                LuantiEventConsumer.push_to_all_sync(
                    {
                        "type": "SET_MODE",
                        "player": session.login_name,
                        "mode": "paused",
                        "paused": True,
                    }
                )
                messages.success(request, _("Session pausiert."))
            elif action == "resume" and session_id:
                session = get_object_or_404(LuantiSession, pk=session_id)
                if not account_in_operator_session_scope(request.user, session.account):
                    raise SessionError("group_out_of_scope")
                resume_session(session)
                LuantiEventConsumer.push_to_all_sync(
                    {
                        "type": "SET_MODE",
                        "player": session.login_name,
                        "mode": session.mode,
                        "paused": False,
                    }
                )
                messages.success(request, _("Session fortgesetzt."))
            elif action == "set_mode" and session_id:
                session = get_object_or_404(LuantiSession, pk=session_id)
                if not account_in_operator_session_scope(request.user, session.account):
                    raise SessionError("group_out_of_scope")
                mode = request.POST.get("mode") or ""
                # Do not switch mode in DB here — bridge posts /session/set-mode/
                # with the live inventory first (saves old mode, then switches).
                allowed = session.account.resolved_allowed_modes()
                if mode not in allowed:
                    raise SessionError("mode_not_allowed")
                if session.status == LuantiSession.STATUS_PAUSED:
                    raise SessionError("session_paused")
                from luanti.services.bridge_connection import bridge_is_online

                if bridge_is_online():
                    LuantiEventConsumer.push_to_all_sync(
                        {
                            "type": "SET_MODE",
                            "player": session.login_name,
                            "mode": mode,
                            "paused": False,
                        }
                    )
                    messages.success(
                        request,
                        _("Moduswechsel gesendet — Inventar wird gesichert."),
                    )
                else:
                    set_session_mode(session, mode)
                    messages.warning(
                        request,
                        _("Bridge offline — Modus ohne Live-Inventar gewechselt."),
                    )
            elif action == "set_motion_player_drive" and session_id:
                session = get_object_or_404(LuantiSession, pk=session_id)
                if not account_in_operator_session_scope(request.user, session.account):
                    raise SessionError("group_out_of_scope")
                if session.status not in LuantiSession.OPEN_STATUSES:
                    raise SessionError("not_active")
                session.motion_player_drive = bool(request.POST.get("motion_player_drive"))
                session.save(update_fields=["motion_player_drive"])
                LuantiEventConsumer.push_to_all_sync(
                    {
                        "type": "SET_MOTION_PLAYER_DRIVE",
                        "player": session.login_name,
                        "motion_player_drive": bool(session.motion_player_drive),
                        "session_id": str(session.session_id),
                    }
                )
                messages.success(
                    request,
                    _("Fahrrad-Steuerung %(state)s.")
                    % {
                        "state": _("an") if session.motion_player_drive else _("aus"),
                    },
                )
            elif action == "set_mcc_device" and session_id:
                session = get_object_or_404(LuantiSession, pk=session_id)
                if not account_in_operator_session_scope(request.user, session.account):
                    raise SessionError("group_out_of_scope")
                if session.status not in LuantiSession.OPEN_STATUSES:
                    raise SessionError("not_active")
                from luanti.services.session_device import (
                    bind_device_to_luanti_session,
                    bound_device_payload_for_session,
                    resolve_device_for_freigabe,
                )

                device = resolve_device_for_freigabe(
                    request.POST.get("mcc_device_id") or "",
                    session.account,
                    allowed_top_group_ids=operator_session_top_ids(request.user),
                )
                bind_device_to_luanti_session(session, device)
                box = bound_device_payload_for_session(session)
                LuantiEventConsumer.push_to_all_sync(
                    {
                        "type": "SESSION_STARTED",
                        "player": session.login_name,
                        "mode": session.mode,
                        "session_id": str(session.session_id),
                        "mcc_box_name": box["mcc_box_name"],
                        "mcc_box_id": box["mcc_box_id"],
                        "motion_player_drive": bool(session.motion_player_drive),
                    }
                )
                if device:
                    messages.success(
                        request,
                        _("MCC-Box %(box)s zugewiesen.")
                        % {"box": device.display_name or device.name},
                    )
                else:
                    messages.success(request, _("MCC-Box-Zuweisung entfernt."))
            elif action == "set_allow_fly" and session_id:
                session = get_object_or_404(LuantiSession, pk=session_id)
                if not account_in_operator_session_scope(request.user, session.account):
                    raise SessionError("group_out_of_scope")
                if session.status not in LuantiSession.OPEN_STATUSES:
                    raise SessionError("not_active")
                session.allow_fly = bool(request.POST.get("allow_fly"))
                session.save(update_fields=["allow_fly"])
                from luanti.services.bridge_connection import bridge_is_online

                if session.status == LuantiSession.STATUS_PAUSED:
                    messages.success(
                        request,
                        _("Flug-Flag gespeichert (wirkt nach Fortsetzen)."),
                    )
                elif bridge_is_online():
                    # Re-apply privs via existing SET_MODE path (same mode).
                    LuantiEventConsumer.push_to_all_sync(
                        {
                            "type": "SET_MODE",
                            "player": session.login_name,
                            "mode": session.mode,
                            "paused": False,
                        }
                    )
                    messages.success(
                        request,
                        _("Flugmodus aktualisiert — Privilegien werden neu gesetzt."),
                    )
                else:
                    messages.warning(
                        request,
                        _("Flug-Flag gespeichert; Bridge offline — Privs beim nächsten Join."),
                    )
        except SessionError as exc:
            detail = str(exc).strip()
            if detail and detail != exc.code:
                messages.error(
                    request,
                    _("Fehler: %(code)s — %(detail)s")
                    % {"code": exc.code, "detail": detail},
                )
            else:
                messages.error(request, _("Fehler: %(code)s") % {"code": exc.code})
        return _sessions_redirect()

    purge_stale_waiting()
    waiting = list_waiting()
    waiting_by_account = {w.account_id: w for w in waiting}
    from api.models import Group
    from luanti.services.wallet import candidate_wallet_groups, wallet_payload

    allowed_tops = operator_session_top_ids(request.user)
    top_qs = Group.objects.filter(parent__isnull=True).order_by("name")
    if allowed_tops is not None:
        top_qs = top_qs.filter(pk__in=allowed_tops) if allowed_tops else top_qs.none()
    top_groups = list(top_qs)

    selected_top_raw = (request.GET.get("top") or "").strip()
    selected_top_id = None
    if selected_top_raw:
        try:
            selected_top_id = int(selected_top_raw)
        except ValueError:
            selected_top_id = None
        if selected_top_id is not None and allowed_tops is not None:
            if selected_top_id not in allowed_tops:
                selected_top_id = None

    accounts = (
        LuantiAccount.objects.filter(is_active=True)
        .select_related("assigned_to_group", "active_wallet")
        .order_by("sort_order", "login_name")
    )
    if allowed_tops is not None:
        accounts = accounts.filter(assigned_to_group_id__in=allowed_tops)
    if selected_top_id is not None:
        accounts = accounts.filter(assigned_to_group_id=selected_top_id)

    active = (
        LuantiSession.objects.filter(status__in=LuantiSession.OPEN_STATUSES)
        .select_related("account", "wallet_group")
        .order_by("-timestamp_start")
    )
    active_by_login = {s.login_name.lower(): s for s in active}
    cfg = LuantiIntegrationConfig.get_config()
    now = timezone.now()
    from luanti.services.session_device import (
        bound_device_meta_by_session_ids,
        motion_devices_for_account_top,
    )

    bound_box_by_session = bound_device_meta_by_session_ids(
        [s.session_id for s in active]
    )
    session_cards = []
    for account in accounts:
        session = active_by_login.get(account.login_name.lower())
        waiting_entry = waiting_by_account.get(account.pk)
        remaining_sec = None
        remaining_label = None
        bound_device_name = ""
        bound_device_id = None
        if session:
            if session.status == LuantiSession.STATUS_PAUSED and session.remaining_seconds is not None:
                remaining_sec = max(0, int(session.remaining_seconds))
            elif session.ends_at:
                remaining_sec = max(0, int((session.ends_at - now).total_seconds()))
            remaining_label = _format_remaining_seconds(remaining_sec)
            box_meta = bound_box_by_session.get(str(session.session_id)) or {}
            bound_device_name = box_meta.get("name") or ""
            bound_device_id = box_meta.get("id")
        session_cards.append(
            {
                "account": account,
                "session": session,
                "waiting": waiting_entry,
                "is_waiting": bool(waiting_entry) and session is None,
                "is_active": bool(session),
                "is_paused": bool(session and session.status == LuantiSession.STATUS_PAUSED),
                "wallet_choices": candidate_wallet_groups(account.assigned_to_group),
                "mcc_devices": motion_devices_for_account_top(
                    account,
                    allowed_top_group_ids=allowed_tops,
                ),
                "bound_device_name": bound_device_name,
                "bound_device_id": bound_device_id,
                "resolved": wallet_payload(account, session=session),
                "duration": _account_duration_meta(account),
                "remaining_seconds": remaining_sec,
                "remaining_label": remaining_label,
                "adjust_step": account_time_step_minutes(account),
            }
        )

    refresh_url = ""
    if selected_top_id is not None:
        refresh_url = f"?top={selected_top_id}"

    return render(
        request,
        "admin/luanti/luanti_sessions.html",
        {
            "title": _("Sessions"),
            "session_cards": session_cards,
            "top_groups": top_groups,
            "selected_top_id": selected_top_id,
            "spawn_regions": spawn_region_choices(),
            "hint": cfg.session_active_hint,
            "adjust_step_default": cfg.session_add_minutes,
            "refresh_url": refresh_url,
            "world_ticket_enabled": bool(getattr(cfg, "world_ticket_enabled", True)),
            "world_ticket_velos": int(getattr(cfg, "world_ticket_velos", 100) or 100),
            "world_ticket_max": int(getattr(cfg, "world_ticket_max", 10) or 10),
        },
    )


def _luanti_shop_ops_redirect(request, **extra_get):
    from urllib.parse import urlencode

    params = {}
    for key in ("q", "mod", "only_missing", "shop_q"):
        val = request.POST.get(key) or request.GET.get(key)
        if val is not None and str(val) != "":
            params[key] = val
    params.update({k: v for k, v in extra_get.items() if v is not None and v != ""})
    base = reverse("admin:luanti_shop_ops")
    if params:
        return redirect(f"{base}?{urlencode(params)}")
    return redirect("admin:luanti_shop_ops")


def _luanti_shop_parse_price(request) -> int:
    try:
        return max(1, int(request.POST.get("buy_price_velos") or "1"))
    except ValueError:
        return 1


def _luanti_shop_parse_category_target(request):
    from luanti.services.shop_import_mc import normalize_shop_category_slug

    mode = (request.POST.get("category_mode") or "existing").strip()
    if mode == "new":
        slug = normalize_shop_category_slug(request.POST.get("new_category_slug") or "")
        name = (request.POST.get("new_category_name") or "").strip()
        if not slug:
            return None, _("Slug fehlt oder ungültig.")
        if not name:
            return None, _("Anzeigename für neue Kategorie fehlt.")
        if LuantiShopCategory.objects.filter(slug=slug).exists():
            return None, _("Kategorie-Slug existiert bereits — bitte „Bestehende Kategorie“ wählen.")
        try:
            sort_order = int(request.POST.get("new_category_sort_order") or "500")
        except ValueError:
            sort_order = 500
        return {"slug": slug, "name": name, "sort_order": max(0, sort_order)}, None

    slug = (request.POST.get("category_slug") or "").strip()
    if not slug:
        slug = (request.session.get("luanti_shop_last_category_slug") or "misc").strip()
    if not slug:
        slug = "misc"
    return {"slug": slug, "name": "", "sort_order": 999}, None


def _luanti_shop_report_bulk(request, bulk, category_slug: str, price: int) -> None:
    messages.success(
        request,
        _(
            "Bulk-Übernahme nach „%(cat)s“: %(created)s neu, "
            "%(updated)s aktualisiert, %(skipped)s übersprungen "
            "(Preis %(price)s Velos)."
        )
        % {
            "cat": category_slug,
            "created": bulk.created,
            "updated": bulk.updated,
            "skipped": bulk.skipped,
            "price": max(1, price),
        },
    )
    if bulk.invalid:
        preview = ", ".join(bulk.invalid[:15])
        more = len(bulk.invalid) - 15
        suffix = _(" … (+%(n)s)") % {"n": more} if more > 0 else ""
        messages.warning(
            request,
            _("Nicht in Registry / ungültig: %(list)s%(more)s")
            % {"list": preview, "more": suffix},
        )


@user_passes_test(user_can_access_luanti_shop)
@staff_member_required
def luanti_shop_ops(request):
    from luanti.models import LuantiRegisteredItem, LuantiShopItem
    from luanti.services.shop_import_mc import (
        add_registry_item_to_shop,
        add_registry_items_bulk_to_shop,
        count_missing_registry_items,
        import_minecraft_shop_catalog,
        missing_registry_counts_by_mod,
        registry_item_names_query,
    )
    from luanti.services.shop_labels import locale_root_configured
    from luanti.services.shop_registry import (
        registry_count,
        request_plan_ghost_verify_shop,
        request_registry_dump,
    )

    bulk_cap = max(1, int(getattr(settings, "LUANTI_SHOP_BULK_MOD_MAX", 500)))

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        if action == "import_minecraft":
            result = import_minecraft_shop_catalog(only_enabled=True)
            messages.success(
                request,
                _(
                    "Minecraft-Import: %(cc)s/%(cu)s Kategorien neu/aktualisiert, "
                    "%(ic)s/%(iu)s Artikel neu/aktualisiert, %(sk)s übersprungen."
                )
                % {
                    "cc": result.categories_created,
                    "cu": result.categories_updated,
                    "ic": result.items_created,
                    "iu": result.items_updated,
                    "sk": result.items_skipped,
                },
            )
            if result.unmapped:
                preview = ", ".join(result.unmapped[:25])
                more = len(result.unmapped) - 25
                suffix = _(" … (+%(n)s)") % {"n": more} if more > 0 else ""
                messages.warning(
                    request,
                    _("Ohne Mapping (Auszug): %(list)s%(more)s")
                    % {"list": preview, "more": suffix},
                )
            return _luanti_shop_ops_redirect(request)
        if action == "refresh_registry":
            if request_registry_dump():
                messages.success(
                    request,
                    _(
                        "Registry-Dump an Bridge gesendet — in wenigen Sekunden "
                        "aktualisiert (Heartbeat)."
                    ),
                )
            else:
                messages.warning(request, _("Bridge nicht erreichbar / kein Dump eingeordnet."))
            return _luanti_shop_ops_redirect(request)
        if action == "check_shop_place_dig":
            from luanti.services.shop_item_check import (
                collect_shop_item_check,
                post_shop_item_check_messages,
            )

            enabled_only = (request.POST.get("check_all_shop") or "") != "1"
            result = collect_shop_item_check(enabled_only=enabled_only)
            post_shop_item_check_messages(
                request,
                result,
                enabled_only=enabled_only,
            )
            return _luanti_shop_ops_redirect(request)
        if action == "verify_plan_ghost_shop":
            sent, n_items = request_plan_ghost_verify_shop()
            if sent:
                messages.success(
                    request,
                    _(
                        "Plan-Hologramm-Prüfung für %(n)s Shop-Artikel an Bridge "
                        "gesendet (echter Klon-Test auf dem Server)."
                    )
                    % {"n": n_items},
                )
            elif n_items == 0:
                messages.warning(request, _("Keine aktiven Shop-Artikel zum Prüfen."))
            else:
                messages.warning(
                    request,
                    _("Bridge nicht erreichbar / Plan-Prüfung nicht eingeordnet."),
                )
            return _luanti_shop_ops_redirect(request)
        if action == "sync_labels_de":
            from luanti.services.shop_labels import sync_labels_from_registry

            overwrite = (request.POST.get("overwrite") or "") == "1"
            result = sync_labels_from_registry(
                language_code="de",
                overwrite=overwrite,
                only_empty=not overwrite,
            )
            messages.success(
                request,
                _(
                    "DE-Labels aus Registry: %(created)s neu, %(updated)s aktualisiert, "
                    "%(skipped)s übersprungen (%(miss)s ohne Registry-Treffer)."
                )
                % {
                    "created": result.created,
                    "updated": result.updated,
                    "skipped": result.skipped,
                    "miss": result.missing_registry,
                },
            )
            return _luanti_shop_ops_redirect(request)
        if action == "import_labels_de_locales":
            from luanti.services.shop_labels import import_german_labels_from_locales

            overwrite = (request.POST.get("overwrite") or "") == "1"
            result = import_german_labels_from_locales(
                overwrite=overwrite,
                only_empty=not overwrite,
            )
            if "locale_root_missing" in result.errors:
                messages.error(
                    request,
                    _(
                        "DE-Locale-Import: MCC_LUANTI_LOCALE_ROOT fehlt oder ungültig "
                        "(Mineclonia-Mod-Pfad mit locale/*.de.tr)."
                    ),
                )
            elif "no_de_tr_files" in result.errors:
                messages.warning(
                    request, _("DE-Locale-Import: keine *.de.tr unter Locale-Root gefunden.")
                )
            else:
                messages.success(
                    request,
                    _(
                        "DE-Labels aus Mineclonia-Locales: %(created)s neu, %(updated)s aktualisiert, "
                        "%(skipped)s übersprungen (ohne EN-Quelle: %(nos)s, "
                        "ohne DE-Mapping: %(nom)s)."
                    )
                    % {
                        "created": result.created,
                        "updated": result.updated,
                        "skipped": result.skipped,
                        "nos": result.no_en_source,
                        "nom": result.no_de_match,
                    },
                )
            return _luanti_shop_ops_redirect(request)
        if action == "repair_labels_de":
            from luanti.services.shop_labels import repair_de_shop_labels

            repair_result = repair_de_shop_labels(apply_locales=True)
            from luanti.services.shop_labels import sync_all_advtrains_shop_labels_de

            advtrains_by_cat = sync_all_advtrains_shop_labels_de(overwrite=True)
            advtrains_labels = sum(
                (r.created + r.updated for r in advtrains_by_cat.values()),
                0,
            )
            advtrains_nom = sum((r.no_match for r in advtrains_by_cat.values()), 0)
            advtrains_skip = sum((r.skipped for r in advtrains_by_cat.values()), 0)
            if "locale_root_missing" in repair_result.errors:
                messages.warning(
                    request,
                    _(
                        "DE-Reparatur: Markup bereinigt; Locales fehlen "
                        "(MCC_LUANTI_LOCALE_ROOT) — nur Plain-Text aus Beschreibung."
                    ),
                )
            elif "no_de_tr_files" in repair_result.errors:
                messages.warning(
                    request,
                    _("DE-Reparatur: keine *.de.tr — nur Markup bereinigt."),
                )
            messages.success(
                request,
                _(
                    "DE-Labels repariert: %(updated)s aktualisiert, "
                    "%(same)s unverändert, %(empty)s ohne Titel. "
                    "AdvTrains-Shop-Tabs: %(at_labels)s Labels gesetzt "
                    "(%(at_skip)s übersprungen, %(at_nom)s ohne Treffer)."
                )
                % {
                    "updated": repair_result.updated,
                    "same": repair_result.unchanged,
                    "empty": repair_result.no_plain_title,
                    "at_labels": advtrains_labels,
                    "at_skip": advtrains_skip,
                    "at_nom": advtrains_nom,
                },
            )
            return _luanti_shop_ops_redirect(request)
        if action == "import_labels_en":
            from luanti.services.shop_labels import import_english_labels_from_locales

            overwrite = (request.POST.get("overwrite") or "") == "1"
            result = import_english_labels_from_locales(
                overwrite=overwrite,
                only_empty=not overwrite,
            )
            if "locale_root_missing" in result.errors:
                messages.error(
                    request,
                    _(
                        "EN-Import: MCC_LUANTI_LOCALE_ROOT fehlt oder ungültig "
                        "(Mineclonia-Mod-Pfad mit locale/*.de.tr)."
                    ),
                )
            elif "no_de_tr_files" in result.errors:
                messages.warning(request, _("EN-Import: keine *.de.tr unter Locale-Root gefunden."))
            else:
                messages.success(
                    request,
                    _(
                        "EN-Labels: %(created)s neu, %(updated)s aktualisiert, "
                        "%(skipped)s übersprungen (ohne DE-Text: %(node)s, "
                        "ohne EN-Mapping: %(nom)s)."
                    )
                    % {
                        "created": result.created,
                        "updated": result.updated,
                        "skipped": result.skipped,
                        "node": result.no_de_text,
                        "nom": result.no_en_match,
                    },
                )
            return _luanti_shop_ops_redirect(request)
        if action == "sync_category_labels":
            from luanti.services.shop_labels import sync_category_labels_defaults

            overwrite = (request.POST.get("overwrite") or "") == "1"
            result = sync_category_labels_defaults(
                overwrite=overwrite,
                only_empty=not overwrite,
            )
            messages.success(
                request,
                _(
                    "Kategorie-Titel (DE/EN): %(created)s neu, %(updated)s aktualisiert, "
                    "%(skipped)s übersprungen."
                )
                % {
                    "created": result.created,
                    "updated": result.updated,
                    "skipped": result.skipped,
                },
            )
            return _luanti_shop_ops_redirect(request)
        if action == "add_from_registry":
            item_name = (request.POST.get("item_name") or "").strip()
            display_name = (request.POST.get("display_name") or "").strip()
            price = _luanti_shop_parse_price(request)
            target, err = _luanti_shop_parse_category_target(request)
            if err:
                messages.error(request, err)
                return _luanti_shop_ops_redirect(request)
            try:
                add_registry_item_to_shop(
                    item_name=item_name,
                    category_slug=target["slug"],
                    buy_price_velos=price,
                    display_name=display_name,
                    category_name=target.get("name") or "",
                    category_sort_order=target.get("sort_order", 999),
                )
                request.session["luanti_shop_last_category_slug"] = target["slug"]
                messages.success(
                    request,
                    _("Artikel %(item)s zur Kategorie %(cat)s hinzugefügt.")
                    % {"item": item_name, "cat": target["slug"]},
                )
            except ValueError:
                messages.error(request, _("Ungültiger Itemstring."))
            return _luanti_shop_ops_redirect(request)

        registry_bulk_actions = {
            "bulk_add_from_registry",
            "bulk_add_mod_missing",
            "bulk_add_filter_missing",
        }
        if action in registry_bulk_actions:
            price = _luanti_shop_parse_price(request)
            target, err = _luanti_shop_parse_category_target(request)
            if err:
                messages.error(request, err)
                return _luanti_shop_ops_redirect(request)

            shop_names = set(LuantiShopItem.objects.values_list("item_name", flat=True))
            mod_filter = (request.POST.get("mod") or "").strip()
            q = (request.POST.get("q") or "").strip()
            only_missing = (request.POST.get("only_missing") or "1") != "0"

            if action == "bulk_add_from_registry":
                names = [n.strip() for n in request.POST.getlist("item_names") if n.strip()]
                if not names:
                    messages.warning(request, _("Keine Items ausgewählt."))
                    return _luanti_shop_ops_redirect(request)
            elif action == "bulk_add_mod_missing":
                if not mod_filter:
                    messages.warning(request, _("Bitte zuerst einen Mod-Filter wählen."))
                    return _luanti_shop_ops_redirect(request)
                if not only_missing:
                    messages.warning(
                        request,
                        _("Mod-Bulk nur sinnvoll mit „Nur fehlende“ — Filter aktivieren."),
                    )
                    return _luanti_shop_ops_redirect(request)
                mod_total = len(
                    registry_item_names_query(
                        mod=mod_filter,
                        q=q,
                        only_missing=True,
                        shop_names=shop_names,
                        limit=None,
                    )
                )
                if mod_total > bulk_cap:
                    messages.error(
                        request,
                        _(
                            "Mod „%(mod)s“ hat %(n)s fehlende Items (Limit %(cap)s). "
                            "Suche verengen oder Limit in LUANTI_SHOP_BULK_MOD_MAX erhöhen."
                        )
                        % {"mod": mod_filter, "n": mod_total, "cap": bulk_cap},
                    )
                    return _luanti_shop_ops_redirect(request)
                names = registry_item_names_query(
                    mod=mod_filter,
                    q=q,
                    only_missing=True,
                    shop_names=shop_names,
                    limit=bulk_cap,
                )
                if not names:
                    messages.warning(request, _("Keine fehlenden Items für diesen Mod."))
                    return _luanti_shop_ops_redirect(request)
            else:  # bulk_add_filter_missing
                if not only_missing:
                    messages.warning(
                        request,
                        _("Filter-Bulk erfordert „Nur fehlende“ im Filter."),
                    )
                    return _luanti_shop_ops_redirect(request)
                filter_total = len(
                    registry_item_names_query(
                        mod=mod_filter,
                        q=q,
                        only_missing=True,
                        shop_names=shop_names,
                        limit=None,
                    )
                )
                if filter_total == 0:
                    messages.warning(request, _("Keine fehlenden Treffer für den aktuellen Filter."))
                    return _luanti_shop_ops_redirect(request)
                if filter_total > bulk_cap:
                    messages.error(
                        request,
                        _(
                            "Aktueller Filter: %(n)s fehlende Items (Limit %(cap)s). "
                            "Mod wählen oder Suche verengen."
                        )
                        % {"n": filter_total, "cap": bulk_cap},
                    )
                    return _luanti_shop_ops_redirect(request)
                names = registry_item_names_query(
                    mod=mod_filter,
                    q=q,
                    only_missing=True,
                    shop_names=shop_names,
                    limit=bulk_cap,
                )

            bulk = add_registry_items_bulk_to_shop(
                item_names=names,
                category_slug=target["slug"],
                buy_price_velos=price,
                category_name=target.get("name") or "",
                category_sort_order=target.get("sort_order", 999),
            )
            request.session["luanti_shop_last_category_slug"] = target["slug"]
            _luanti_shop_report_bulk(request, bulk, target["slug"], price)
            return _luanti_shop_ops_redirect(request)

    from luanti.services.shop_labels import (
        build_shop_categories_for_admin,
        shop_de_label_stats,
        shop_item_search_hits,
        shop_items_missing_de_label,
    )

    shop_q = (request.GET.get("shop_q") or "").strip()
    categories_qs = LuantiShopCategory.objects.prefetch_related(
        "labels", "items__labels"
    ).order_by("sort_order")
    shop_categories_admin = build_shop_categories_for_admin(categories_qs, shop_q=shop_q)
    label_stats = shop_de_label_stats()
    from luanti.services.shop_icon import icon_hint_for_item_name, registry_item_map_full
    from luanti.services.shop_plan_ghost import plan_ghost_hint_for_item_name

    reg_icon_map = registry_item_map_full()

    def _shop_row_hints(item_name: str) -> dict:
        name = str(item_name)
        return {
            **icon_hint_for_item_name(name, reg_icon_map),
            **plan_ghost_hint_for_item_name(name, reg_icon_map),
        }

    shop_missing_de_labels = shop_items_missing_de_label()
    for row in shop_missing_de_labels:
        row.update(_shop_row_hints(str(row["item_name"])))
    shop_search_hits = shop_item_search_hits(shop_q) if shop_q else []
    for row in shop_search_hits:
        row.update(_shop_row_hints(str(row["item_name"])))
    for block in shop_categories_admin:
        for row in block["items"]:
            row.update(_shop_row_hints(str(row["item"].item_name)))

    q = (request.GET.get("q") or "").strip()
    mod_filter = (request.GET.get("mod") or "").strip()
    only_missing = (request.GET.get("only_missing") or "1") != "0"
    try:
        list_limit = max(20, min(400, int(request.GET.get("limit") or "200")))
    except ValueError:
        list_limit = 200

    shop_names = set(LuantiShopItem.objects.values_list("item_name", flat=True))
    missing_total = count_missing_registry_items(shop_names=shop_names)
    missing_by_mod = missing_registry_counts_by_mod(shop_names=shop_names)

    qs = LuantiRegisteredItem.objects.all()
    if mod_filter:
        qs = qs.filter(item_name__startswith=f"{mod_filter}:")
    if q:
        qs = qs.filter(Q(item_name__icontains=q) | Q(description__icontains=q))
    if only_missing:
        qs = qs.exclude(item_name__in=shop_names)

    matching_total = qs.count()
    registry_objs = list(qs.order_by("item_name")[:list_limit])
    registry_hits = []
    for reg in registry_objs:
        hint = icon_hint_for_item_name(reg.item_name, {reg.item_name: reg})
        plan_hint = plan_ghost_hint_for_item_name(reg.item_name, {reg.item_name: reg})
        registry_hits.append(
            {
                "item_name": reg.item_name,
                "description": reg.description or "",
                "in_shop": reg.item_name in shop_names,
                **hint,
                **plan_hint,
            }
        )

    mod_names: list[str] = []
    seen_mods: set[str] = set()
    for name in LuantiRegisteredItem.objects.order_by("item_name").values_list(
        "item_name", flat=True
    ):
        if ":" not in name:
            continue
        mod = name.split(":", 1)[0]
        if mod not in seen_mods:
            seen_mods.add(mod)
            mod_names.append(mod)
    registry_mods_with_missing = [
        {"name": mod, "missing": missing_by_mod.get(mod, 0)} for mod in mod_names
    ]

    mod_missing_for_filter = (
        missing_by_mod.get(mod_filter, 0) if mod_filter else 0
    )
    filter_bulk_allowed = (
        only_missing
        and matching_total > 0
        and matching_total <= bulk_cap
    )
    mod_bulk_allowed = (
        bool(mod_filter)
        and only_missing
        and mod_missing_for_filter > 0
        and mod_missing_for_filter <= bulk_cap
    )

    category_choices = list(
        LuantiShopCategory.objects.order_by("sort_order", "slug").values_list(
            "slug", "name"
        )
    )
    category_slugs = [slug for slug, _name in category_choices]
    last_category_slug = request.session.get("luanti_shop_last_category_slug") or ""

    return render(
        request,
        "admin/luanti/luanti_shop_ops.html",
        {
            "title": _("Luanti Shop"),
            "categories": categories_qs,
            "shop_categories_admin": shop_categories_admin,
            "shop_query": shop_q,
            "shop_search_hits": shop_search_hits,
            "label_stats": label_stats,
            "de_labels_nonempty": label_stats.de_labels_nonempty,
            "de_labels_missing": label_stats.de_labels_missing,
            "shop_missing_de_labels": shop_missing_de_labels,
            "item_count": LuantiShopItem.objects.count(),
            "registry_count": registry_count(),
            "missing_registry_total": missing_total,
            "registry_query": q,
            "registry_mod": mod_filter,
            "registry_only_missing": only_missing,
            "registry_limit": list_limit,
            "registry_matching_total": matching_total,
            "registry_hits": registry_hits,
            "registry_mods": mod_names,
            "registry_mods_with_missing": registry_mods_with_missing,
            "missing_by_mod": missing_by_mod,
            "category_slugs": category_slugs,
            "category_choices": category_choices,
            "last_category_slug": last_category_slug,
            "shop_bulk_cap": bulk_cap,
            "mod_missing_count": mod_missing_for_filter,
            "mod_bulk_allowed": mod_bulk_allowed,
            "filter_bulk_allowed": filter_bulk_allowed,
            "shop_item_names": shop_names,
            "locale_root_configured": locale_root_configured(),
        },
    )


@user_passes_test(user_can_access_luanti_city)
@staff_member_required
def luanti_city(request):
    if request.method == "POST":
        slug = request.POST.get("slug")
        preset = get_object_or_404(LuantiCityPreset, slug=slug, enabled=True)
        payload = preset_event_payload(preset)
        sent = LuantiEventConsumer.push_to_all_sync(payload)
        mark_preset_run(
            preset,
            user=request.user,
            success=sent > 0,
            output=_("An %(n)s Bridge(s) gesendet") % {"n": sent}
            if sent
            else _("Keine Bridge verbunden"),
        )
        if sent:
            messages.success(request, _("Preset an Bridge gesendet/eingereiht."))
        else:
            messages.warning(request, _("Befehl konnte nicht zugestellt werden."))
        return redirect("admin:luanti_city")
    presets = LuantiCityPreset.objects.filter(enabled=True).order_by("sort_order", "name")
    return render(
        request,
        "admin/luanti/luanti_city.html",
        {"title": _("Luanti Stadtsteuerung"), "presets": presets},
    )


@user_passes_test(user_can_manage_luanti_stations)
@staff_member_required
def luanti_stations(request):
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "create":
            name = (request.POST.get("name") or "").strip()
            if name:
                LuantiStation.objects.get_or_create(name=name)
                messages.success(request, _("Station angelegt."))
        elif action == "reload":
            station = get_object_or_404(LuantiStation, pk=request.POST.get("station_id"))
            LuantiEventConsumer.push_to_all_sync(
                {"type": "STATION_RELOAD", "station": station.name}
            )
            messages.success(request, _("Reload angefordert."))
        return redirect("admin:luanti_stations")
    stations = LuantiStation.objects.select_related("default_account").order_by(
        "sort_order", "name"
    )
    return render(
        request,
        "admin/luanti/luanti_stations.html",
        {"title": _("Spiel-PCs (Operator)"), "stations": stations},
    )


def _contentdb_public_urls(search_q: str = "") -> dict[str, str]:
    base = str(getattr(settings, "MCC_CONTENTDB_BASE_URL", "https://content.luanti.org")).rstrip(
        "/"
    )
    from urllib.parse import urlencode

    browse = f"{base}/packages/?type=mod"
    q = (search_q or "").strip()
    return {
        "contentdb_home_url": base,
        "contentdb_browse_url": browse,
        "contentdb_external_search_url": (
            f"{base}/packages/?{urlencode({'type': 'mod', 'q': q})}" if q else browse
        ),
    }


@user_passes_test(can_manage_luanti_game_mods)
@staff_member_required
def luanti_game_mods(request):
    tab = (request.GET.get("tab") or "installed").strip()
    if tab not in ("installed", "contentdb"):
        tab = "installed"

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        if action == "sync":
            sync_db_from_scan(user=request.user)
            LuantiGameModInstallLog.objects.create(
                user=request.user,
                action=LuantiGameModInstallLog.Action.SYNC,
                success=True,
                message="Manual inventory sync",
            )
            messages.success(request, _("Inventar aktualisiert."))
            return redirect(f"{reverse('admin:luanti_game_mods')}?tab=installed")
        if action == "check_updates":
            count = check_contentdb_updates(user=request.user)
            messages.success(
                request,
                _("Update-Prüfung abgeschlossen: %(count)s Mod(s) mit neuerem Release.")
                % {"count": count},
            )
            return redirect(f"{reverse('admin:luanti_game_mods')}?tab=installed")
        if action == "install":
            author = (request.POST.get("author") or "").strip()
            name = (request.POST.get("name") or "").strip()
            release_raw = (request.POST.get("release") or "").strip()
            release_id = int(release_raw) if release_raw.isdigit() else None
            if not author or not name:
                messages.error(request, _("Autor und Mod-Name fehlen."))
            else:
                try:
                    installed = install_from_contentdb(
                        author,
                        name,
                        release_id=release_id,
                        user=request.user,
                    )
                    if not dependencies_unsatisfied_globally():
                        request.session["luanti_game_mods_prompt_restart"] = True
                    elif installed:
                        messages.warning(
                            request,
                            _(
                                "Installation abgeschlossen, aber mod.conf-Abhängigkeiten "
                                "sind noch nicht erfüllt — Details unter „Installiert“."
                            ),
                        )
                    if installed:
                        messages.success(
                            request,
                            _("Installiert: %(mods)s")
                            % {"mods": ", ".join(installed)},
                        )
                        unsat = LuantiGameMod.objects.filter(
                            technical_name__in=installed,
                            dependencies_satisfied=False,
                        )
                        for row in unsat:
                            parts = []
                            if row.missing_dependencies:
                                parts.append(
                                    _("fehlend: %(d)s")
                                    % {"d": ", ".join(row.missing_dependencies)}
                                )
                            if row.inactive_dependencies:
                                parts.append(
                                    _("inaktiv in world.mt: %(d)s")
                                    % {"d": ", ".join(row.inactive_dependencies)}
                                )
                            if parts:
                                messages.warning(
                                    request,
                                    f"{row.technical_name}: {'; '.join(parts)}",
                                )
                    else:
                        messages.info(
                            request,
                            _("Alle Pakete waren bereits vorhanden — nichts neu installiert."),
                        )
                except (GameModInstallError, ContentDbError) as exc:
                    messages.error(request, str(exc))
            return redirect(
                f"{reverse('admin:luanti_game_mods')}?tab=contentdb"
                f"&author={author}&name={name}"
            )

    mods = LuantiGameMod.objects.all()
    search_q = (request.GET.get("q") or "").strip()
    search_results = []
    detail = None
    detail_game_ok = True
    detail_game_hint = ""
    detail_author = (request.GET.get("author") or "").strip()
    detail_name = (request.GET.get("name") or "").strip()
    if tab == "contentdb":
        if search_q:
            search_results = contentdb_search_mods(search_q)
        if detail_author and detail_name:
            try:
                detail = contentdb_package_detail(detail_author, detail_name)
                detail_game_ok, detail_game_hint = game_supports_mtg_or_any(detail)
            except ContentDbError as exc:
                messages.warning(request, str(exc))

    recent_logs = LuantiGameModInstallLog.objects.all()[:15]
    prompt_restart = bool(request.session.pop("luanti_game_mods_prompt_restart", False))
    deps_unsatisfied = dependencies_unsatisfied_globally()

    context = {
        "title": _("Spiel-Mods"),
        "tab": tab,
        "mods": mods,
        "deps_unsatisfied": deps_unsatisfied,
        "contentdb_engine_version": get_luanti_engine_version_for_contentdb(),
        "contentdb_engine_version_source": engine_version_source_label(),
        "mods_dir": str(default_mods_dir()),
        "search_q": search_q,
        "search_results": search_results,
        "detail": detail,
        "detail_author": detail_author,
        "detail_name": detail_name,
        "detail_game_ok": detail_game_ok,
        "detail_game_hint": detail_game_hint,
        "recent_logs": recent_logs,
        "prompt_restart": prompt_restart,
        "overlay_mod_names": overlay_mod_names(),
        **_contentdb_public_urls(search_q),
    }
    return render(request, "admin/luanti/game_mods.html", context)


@user_passes_test(can_manage_luanti_game_mods)
@staff_member_required
@require_POST
def luanti_game_mods_install_preview(request):
    author = (request.POST.get("author") or "").strip()
    name = (request.POST.get("name") or "").strip()
    release_raw = (request.POST.get("release") or "").strip()
    release_id = int(release_raw) if release_raw.isdigit() else None
    if not author or not name:
        return JsonResponse({"success": False, "error": _("Autor und Name fehlen.")}, status=400)
    try:
        plan = preview_install(author, name, release_id=release_id)
    except GameModInstallError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    return JsonResponse({"success": True, "plan": plan})


@user_passes_test(can_manage_luanti_game_mods)
@staff_member_required
def luanti_game_mod_detail(request, mod_id: int):
    mod = LuantiGameMod.objects.filter(pk=mod_id).first()
    if not mod:
        raise Http404()

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        if action == "install_missing_deps":
            try:
                installed = install_missing_dependencies(mod, user=request.user)
                if installed:
                    messages.success(
                        request,
                        _("Nachinstalliert: %(mods)s") % {"mods": ", ".join(installed)},
                    )
                else:
                    messages.info(request, _("Keine neuen Pakete installiert."))
            except GameModInstallError as exc:
                messages.error(request, str(exc))
            mod.refresh_from_db()
            return redirect(reverse("admin:luanti_game_mod_detail", args=[mod_id]))
        if action == "recompute_deps":
            from luanti.services.game_mod_dependencies import recompute_mod_record

            recompute_mod_record(mod)
            messages.success(request, _("Abhängigkeiten neu geprüft."))
            return redirect(reverse("admin:luanti_game_mod_detail", args=[mod_id]))

    can_install_missing = bool(mod.missing_dependencies)
    context = {
        "title": _("Spiel-Mod: %(name)s") % {"name": mod.technical_name},
        "mod": mod,
        "can_install_missing": can_install_missing,
        "has_mcc_overlay": mod.technical_name in overlay_mod_names(),
        "list_url": reverse("admin:luanti_game_mods") + "?tab=installed",
    }
    return render(request, "admin/luanti/game_mod_detail.html", context)
