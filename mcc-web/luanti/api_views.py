# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    api_views.py
# @note    HTTP API for Luanti server bridge and station agents.

from __future__ import annotations

import json

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from config.logger_utils import get_logger
from luanti.services.bridge_connection import touch_bridge_connection
from luanti.services.http_security import verify_request_auth
from luanti.services.session_control import (
    SessionError,
    auth_check_payload,
    coerce_inventory_list,
    end_session,
    find_account_by_token,
    get_active_session,
    get_or_create_inventory,
    join_payload,
    set_session_mode,
    start_session,
)
from luanti.services.shop import (
    ShopError,
    build_catalog_payload,
    build_sell_hints,
    parse_planning_flag,
    shop_buy,
    shop_sell,
    shop_sell_batch,
    shop_craft_pool_consume,
)
from luanti.services.shop_registry import replace_registry_items
from luanti.services.wallet import WalletError, withdraw_velos, wallet_payload
from luanti.services.city import build_regions_payload
from luanti.services.vehicle_ticket_costs import build_vehicle_ticket_costs_payload
from luanti.services.arena import build_arena_state
from luanti.services.stations import authenticate_station, station_desired_payload, touch_station
from luanti.models import LuantiSession

logger = get_logger("luanti")


def _parse_json(request) -> dict:
    try:
        data = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _auth_or_error(data: dict) -> tuple[dict | None, JsonResponse | None]:
    server_id = str(data.get("server_id") or "").strip()
    signature = str(data.get("signature") or "").strip()
    ts = data.get("timestamp")
    timestamp = int(ts) if ts is not None else None
    payload = {k: v for k, v in data.items() if k != "signature"}
    ok, err = verify_request_auth(
        server_id=server_id,
        signature=signature,
        payload=payload,
        timestamp=timestamp,
    )
    if not ok:
        return None, JsonResponse({"ok": False, "error": err}, status=403)
    if server_id:
        touch_bridge_connection(server_id)
    return data, None


@csrf_exempt
@require_POST
def luanti_heartbeat(request):
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    from luanti.services.command_queue import drain_commands
    from luanti.services.session_control import (
        expire_due_sessions,
        reconcile_sessions_with_online_players,
        warn_expiring_sessions,
    )

    warn_expiring_sessions()
    expire_due_sessions()
    # New bridge sends player_count (Lua empty arrays become JSON {}).
    # Legacy heartbeats omit player_count → skip reconcile.
    players = None
    if "player_count" in data:
        raw_players = data.get("players")
        if isinstance(raw_players, list):
            players = raw_players
        elif isinstance(raw_players, dict):
            players = [str(v) for v in raw_players.values()]
        else:
            players = []
        try:
            count = int(data.get("player_count"))
        except (TypeError, ValueError):
            count = len(players)
        if count == 0:
            players = []
    ended_offline = reconcile_sessions_with_online_players(players)
    server_id = str(data.get("server_id") or "")
    commands = drain_commands(server_id)
    return JsonResponse(
        {
            "ok": True,
            "status": "alive",
            "commands": commands,
            "ended_offline": len(ended_offline),
        }
    )


@csrf_exempt
@require_POST
def luanti_auth_check(request):
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    login = str(data.get("player") or data.get("login_name") or "").strip()
    if not login:
        return JsonResponse({"ok": False, "error": "missing_player"}, status=400)
    return JsonResponse(auth_check_payload(login))


@csrf_exempt
@require_POST
def luanti_password_ack(request):
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    from luanti.services.passwords import ack_password_provisioned

    account_id = data.get("account_id")
    try:
        account_id = int(account_id) if account_id is not None else None
    except (TypeError, ValueError):
        account_id = None
    login = str(data.get("player") or data.get("login_name") or "").strip()
    ok = data.get("ok", True)
    if ok in (False, 0, "0", "false", "False"):
        ok = False
    else:
        ok = True
    account = ack_password_provisioned(account_id=account_id, login_name=login, ok=ok)
    if account is None and ok:
        return JsonResponse({"ok": False, "error": "account_not_found"}, status=404)
    return JsonResponse(
        {
            "ok": True,
            "account": account.login_name if account else login,
            "password_provisioned": bool(account and account.password_provisioned),
        }
    )


@csrf_exempt
@require_POST
def luanti_session_join(request):
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    login = str(data.get("player") or data.get("login_name") or "").strip()
    if not login:
        return JsonResponse({"ok": False, "error": "missing_player"}, status=400)
    server_id = str(data.get("server_id") or "")
    return JsonResponse(join_payload(login, server_id=server_id))


@csrf_exempt
@require_POST
def luanti_session_leave(request):
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    login = str(data.get("player") or data.get("login_name") or "").strip()
    inventory = coerce_inventory_list(
        data.get("inventory"),
        inventory_count=data.get("inventory_count"),
    )
    from luanti.services.presence import clear_waiting

    if login:
        clear_waiting(login)
    session = get_active_session(login) if login else None
    if not session:
        return JsonResponse({"ok": True, "ended": False})
    end_session(session, inventory_payload=inventory)
    return JsonResponse({"ok": True, "ended": True})


@csrf_exempt
@require_POST
def luanti_session_set_mode(request):
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    login = str(data.get("player") or "").strip()
    mode = str(data.get("mode") or "").strip()
    inventory = coerce_inventory_list(
        data.get("inventory"),
        inventory_count=data.get("inventory_count"),
    )
    session = get_active_session(login)
    if not session:
        return JsonResponse({"ok": False, "error": "no_session"}, status=404)
    try:
        set_session_mode(session, mode, save_inventory=inventory)
    except SessionError as exc:
        return JsonResponse({"ok": False, "error": exc.code}, status=400)
    return JsonResponse(join_payload(login, server_id=str(data.get("server_id") or "")))


@csrf_exempt
@require_POST
def luanti_inventory_sync(request):
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    login = str(data.get("player") or "").strip()
    mode = str(data.get("mode") or "").strip()
    inventory = coerce_inventory_list(
        data.get("inventory"),
        inventory_count=data.get("inventory_count"),
    )
    if not login or inventory is None:
        return JsonResponse({"ok": False, "error": "invalid_payload"}, status=400)
    session = get_active_session(login)
    if not session:
        return JsonResponse({"ok": False, "error": "no_session"}, status=404)
    use_mode = mode or session.mode
    inv = get_or_create_inventory(session.account, use_mode)
    inv.payload = inventory
    inv.revision = inv.revision + 1
    inv.last_server_id = str(data.get("server_id") or "")
    inv.save(update_fields=["payload", "revision", "last_server_id", "updated_at"])
    return JsonResponse({"ok": True, "revision": inv.revision})


@csrf_exempt
@require_POST
def luanti_shop_registry(request):
    """Receive Mineclonia item registry dump from mcc_bridge."""
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    items = data.get("items")
    if not isinstance(items, list):
        return JsonResponse({"ok": False, "error": "invalid_items"}, status=400)
    clear = bool(data.get("clear"))
    saved = replace_registry_items(items, clear=clear)
    return JsonResponse({"ok": True, "saved": saved, "cleared": clear})


@csrf_exempt
@require_POST
def luanti_shop_plan_ghost(request):
    """Receive plan hologram clone audit from mcc_bridge (VERIFY_PLAN_GHOST_SHOP)."""
    from luanti.services.shop_registry import update_plan_ghost_status

    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    items = data.get("items")
    if not isinstance(items, list):
        return JsonResponse({"ok": False, "error": "invalid_items"}, status=400)
    saved = update_plan_ghost_status(items)
    return JsonResponse({"ok": True, "saved": saved})


@csrf_exempt
@require_http_methods(["GET", "POST"])
def luanti_shop_catalog(request):
    from luanti.services.shop_labels import normalize_language_code

    lang = normalize_language_code(
        request.GET.get("lang") if request.method == "GET" else None
    )
    if request.method == "POST":
        data = _parse_json(request)
        data, err = _auth_or_error(data)
        if err:
            return err
        lang = normalize_language_code(str(data.get("lang") or lang or ""))
        payload = build_catalog_payload(lang=lang)
        login = str(data.get("player") or "").strip()
        if login:
            from luanti.models import LuantiAccount

            try:
                account = LuantiAccount.objects.filter(login_name__iexact=login).first()
                session = get_active_session(login)
                wp = wallet_payload(account, session=session)
                payload["velos_spendable"] = wp.get("velos_spendable", 0)
                payload["refund_pool_velos"] = wp.get("refund_pool_velos", 0)
                payload["top_group_id"] = wp.get("top_group_id")
                payload["wallet_group_name"] = wp.get("wallet_group_name") or ""
                payload["wallet_group_id"] = wp.get("wallet_group_id")
                if session:
                    payload["session_ok"] = True
                    payload["session_paused"] = bool(session.is_paused)
                    payload["session_mode"] = session.mode
                else:
                    payload["session_ok"] = False
                    payload["session_paused"] = False
                logger.info(
                    "[luanti] shop catalog player=%s session_ok=%s mode=%s velos=%s",
                    login,
                    payload.get("session_ok"),
                    payload.get("session_mode"),
                    payload.get("velos_spendable"),
                )
            except Exception:
                logger.exception("[luanti] shop catalog failed player=%s", login)
                return JsonResponse({"ok": False, "error": "catalog_player_error"}, status=500)
        return JsonResponse(payload)
    lang = normalize_language_code(request.GET.get("lang") or lang)
    return JsonResponse(build_catalog_payload(lang=lang))


@csrf_exempt
@require_POST
def luanti_shop_buy(request):
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    if not data.get("client_tx_id"):
        return JsonResponse({"ok": False, "error": "missing_client_tx_id"}, status=400)
    planning = parse_planning_flag(data.get("planning"))
    login_name = str(data.get("player") or "")
    try:
        item_id = int(data.get("item_id"))
        quantity = int(data.get("quantity") or 1)
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "invalid_payload"}, status=400)
    logger.info(
        "[luanti] shop buy request player=%s item_id=%s qty=%s planning=%s",
        login_name,
        item_id,
        quantity,
        planning,
    )
    from luanti.services.shop_labels import normalize_language_code

    lang = normalize_language_code(str(data.get("lang") or ""))
    try:
        result = shop_buy(
            login_name=login_name,
            item_id=item_id,
            quantity=quantity,
            client_tx_id=str(data.get("client_tx_id") or ""),
            planning=planning,
            lang=lang,
        )
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "invalid_payload"}, status=400)
    except ShopError as exc:
        return JsonResponse({"ok": False, "error": exc.code}, status=400)
    return JsonResponse(result)


@csrf_exempt
@require_POST
def luanti_wallet_withdraw(request):
    """Deduct spendable Velos from the player's resolved active wallet."""
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    try:
        result = withdraw_velos(
            login_name=str(data.get("player") or data.get("username") or ""),
            amount=int(data.get("amount")),
        )
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "invalid_payload"}, status=400)
    except WalletError as exc:
        return JsonResponse({"ok": False, "error": exc.code}, status=400)
    return JsonResponse(result)


@csrf_exempt
@require_POST
def luanti_wallet_balance(request):
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    login = str(data.get("player") or data.get("username") or "").strip()
    if not login:
        return JsonResponse({"ok": False, "error": "missing_player"}, status=400)
    from luanti.models import LuantiAccount

    account = LuantiAccount.objects.filter(login_name__iexact=login).first()
    session = get_active_session(login)
    payload = wallet_payload(account, session=session)
    return JsonResponse({"ok": True, **payload})


@csrf_exempt
@require_POST
def luanti_shop_sell(request):
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    tx_id = str(data.get("client_tx_id") or "")
    if not tx_id:
        return JsonResponse({"ok": False, "error": "missing_client_tx_id"}, status=400)
    raw_id = data.get("item_id")
    item_id = None
    if raw_id is not None and str(raw_id).strip() != "":
        try:
            item_id = int(raw_id)
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "invalid_payload"}, status=400)
    try:
        result = shop_sell(
            login_name=str(data.get("player") or ""),
            item_name=str(data.get("item_name") or ""),
            item_id=item_id,
            quantity=int(data.get("quantity") or 1),
            client_tx_id=tx_id,
            stack_meta=data.get("meta") if isinstance(data.get("meta"), dict) else None,
            wear=int(data.get("wear") or 0),
        )
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "invalid_payload"}, status=400)
    except ShopError as exc:
        return JsonResponse({"ok": False, "error": exc.code}, status=400)
    return JsonResponse(result)


@csrf_exempt
@require_POST
def luanti_shop_sell_batch(request):
    """Sell multiple inventory stacks (GUI SellGUI); partial credit consumption."""
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    tx_id = str(data.get("client_tx_id") or "")
    if not tx_id:
        return JsonResponse({"ok": False, "error": "missing_client_tx_id"}, status=400)
    items = data.get("items")
    if not isinstance(items, list):
        return JsonResponse({"ok": False, "error": "invalid_items"}, status=400)
    try:
        result = shop_sell_batch(
            login_name=str(data.get("player") or ""),
            items=items,
            client_tx_id=tx_id,
        )
    except ShopError as exc:
        return JsonResponse({"ok": False, "error": exc.code}, status=400)
    return JsonResponse(result)


@csrf_exempt
@require_POST
def luanti_shop_sell_hints(request):
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    login = str(data.get("player") or "").strip()
    if not login:
        return JsonResponse({"ok": False, "error": "missing_player"}, status=400)
    raw_names = data.get("item_names") or []
    stacks = data.get("stacks") or data.get("items") or []
    if raw_names and not isinstance(raw_names, list):
        return JsonResponse({"ok": False, "error": "invalid_item_names"}, status=400)
    if stacks and not isinstance(stacks, list):
        return JsonResponse({"ok": False, "error": "invalid_item_names"}, status=400)
    return JsonResponse(
        build_sell_hints(login_name=login, item_names=raw_names or None, stacks=stacks or None)
    )


@csrf_exempt
@require_POST
def luanti_shop_craft_pool_consume(request):
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    tx_id = str(data.get("client_tx_id") or "")
    if not tx_id:
        return JsonResponse({"ok": False, "error": "missing_client_tx_id"}, status=400)
    try:
        total = int(data.get("total_velos"))
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "invalid_payload"}, status=400)
    try:
        result = shop_craft_pool_consume(
            login_name=str(data.get("player") or ""),
            client_tx_id=tx_id,
            total_velos=total,
        )
    except ShopError as exc:
        return JsonResponse({"ok": False, "error": exc.code}, status=400)
    return JsonResponse(result)


@csrf_exempt
@require_POST
def luanti_regions(request):
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    return JsonResponse(build_regions_payload())


@csrf_exempt
@require_POST
def luanti_vehicle_ticket_costs(request):
    """Bridge fetches per-entity MCC-Ticket mount costs."""
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    return JsonResponse(build_vehicle_ticket_costs_payload())


@csrf_exempt
@require_POST
def luanti_player_pos(request):
    """Bridge reports a player block position for Admin capture_pos."""
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    request_id = str(data.get("request_id") or "").strip()
    if not request_id:
        return JsonResponse({"ok": False, "error": "missing_request_id"}, status=400)
    try:
        x = int(data.get("x"))
        y = int(data.get("y"))
        z = int(data.get("z"))
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "invalid_coords"}, status=400)
    from luanti.services.player_pos import store_player_pos

    store_player_pos(request_id, x, y, z)
    return JsonResponse({"ok": True})


@csrf_exempt
@require_POST
def luanti_arena_state(request):
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    return JsonResponse(build_arena_state())


@csrf_exempt
@require_POST
def luanti_motion_latency(request):
    """mcc_bridge ACK for on-demand MOTION_LATENCY_PROBE (Admin diagnose)."""
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    probe_id = str(data.get("probe_id") or "").strip()
    if not probe_id:
        return JsonResponse({"ok": False, "error": "missing_probe_id"}, status=400)
    from iot.mqtt.latency_store import record_pipeline_ack

    enqueue_ts_ms = data.get("enqueue_ts_ms")
    try:
        enqueue_ts_ms = int(enqueue_ts_ms) if enqueue_ts_ms is not None else None
    except (TypeError, ValueError):
        enqueue_ts_ms = None
    record_pipeline_ack(
        probe_id,
        {
            "probe_id": probe_id,
            "device_id": str(data.get("device_id") or ""),
            "enqueue_ts_ms": enqueue_ts_ms,
            "bridge_ts_ms": data.get("bridge_ts_ms"),
            "server_ts_ms": data.get("server_ts_ms"),
        },
    )
    return JsonResponse({"ok": True})


@csrf_exempt
@require_POST
def luanti_arena_lap(request):
    """Bridge reports a finish-line crossing for lap counting."""
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    lane_id = str(data.get("lane_id") or "").strip()
    device_id = str(data.get("device_id") or "").strip()
    if not lane_id and not device_id:
        return JsonResponse({"ok": False, "error": "missing_lane"}, status=400)
    from luanti.services.arena_race.tick import apply_lap_event

    state = apply_lap_event(lane_id or "", device_id=device_id)
    return JsonResponse({"ok": True, "status": state.get("status")})


@csrf_exempt
@require_POST
def luanti_arena_measure(request):
    """Bridge reports unique rail-block count + path length for one lane."""
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    lane_id = str(data.get("lane_id") or "").strip()
    device_id = str(data.get("device_id") or "").strip()
    if not lane_id and not device_id:
        return JsonResponse({"ok": False, "error": "missing_lane"}, status=400)
    try:
        blocks = int(data.get("blocks") or 0)
    except (TypeError, ValueError):
        blocks = 0
    try:
        path_m = float(data.get("path_m") or 0)
    except (TypeError, ValueError):
        path_m = 0.0
    from luanti.services.arena_measure import apply_measure_result

    state = apply_measure_result(
        lane_id or "",
        device_id=device_id,
        blocks=max(0, blocks),
        path_m=max(0.0, path_m),
    )
    measure = state.get("measure") if isinstance(state.get("measure"), dict) else {}
    return JsonResponse({"ok": True, "measure": measure})


@csrf_exempt
@require_POST
def luanti_arena_paths(request):
    """Bridge reports live cumulative cart path lengths (1 block ≈ 1 m)."""
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    lanes = data.get("lanes")
    if not isinstance(lanes, list):
        return JsonResponse({"ok": False, "error": "missing_lanes"}, status=400)
    from luanti.services.arena_measure import apply_path_snapshot

    state = apply_path_snapshot(lanes)
    live = state.get("live") if isinstance(state.get("live"), dict) else {}
    return JsonResponse({"ok": True, "lanes": len(live)})


@csrf_exempt
@require_POST
def luanti_counter_scan(request):
    """RFID scan → start Luanti session (API key like Minecraft counter)."""
    from api.views import validate_api_key

    api_key_header = request.headers.get("X-Api-Key")
    is_valid, _api_device = validate_api_key(api_key_header)
    if not is_valid:
        return JsonResponse({"ok": False, "error": "invalid_api_key"}, status=403)
    data = _parse_json(request)
    token = ""
    for key in ("token", "id_tag", "rfid"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            token = value.strip()
            break
    if not token:
        return JsonResponse({"ok": False, "error": "missing_token"}, status=400)
    account = find_account_by_token(token)
    if not account:
        return JsonResponse({"ok": False, "error": "unknown_account"}, status=404)
    mode = str(data.get("mode") or account.default_mode).strip()
    try:
        session = start_session(
            account=account,
            mode=mode,
            source=LuantiSession.SOURCE_RFID,
        )
        from luanti.consumers import LuantiEventConsumer

        LuantiEventConsumer.push_to_all_sync(
            {
                "type": "SESSION_STARTED",
                "player": account.login_name,
                "mode": session.mode,
                "session_id": str(session.session_id),
            }
        )
    except SessionError as exc:
        if exc.code == "already_active":
            session = get_active_session(account.login_name)
            return JsonResponse(
                {
                    "ok": True,
                    "already_active": True,
                    "session_id": str(session.session_id) if session else None,
                    "login_name": account.login_name,
                    "mode": session.mode if session else mode,
                }
            )
        return JsonResponse({"ok": False, "error": exc.code}, status=400)
    return JsonResponse(
        {
            "ok": True,
            "session_id": str(session.session_id),
            "login_name": account.login_name,
            "mode": session.mode,
        }
    )


@csrf_exempt
@require_http_methods(["GET", "POST"])
def luanti_station_config(request):
    api_key = request.headers.get("X-Station-Key") or request.GET.get("api_key") or ""
    if request.method == "POST":
        data = _parse_json(request)
        api_key = api_key or str(data.get("api_key") or "")
    station = authenticate_station(api_key)
    if not station:
        return JsonResponse({"ok": False, "error": "invalid_station_key"}, status=403)
    if request.method == "POST":
        data = _parse_json(request)
        touch_station(
            station,
            reported=data.get("reported") if isinstance(data.get("reported"), dict) else None,
            error=str(data.get("error") or ""),
        )
    else:
        touch_station(station)
    return JsonResponse(station_desired_payload(station))


@csrf_exempt
@require_POST
def luanti_plan_placed(request):
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    from luanti.services.plan import PlanError, register_placed_block

    try:
        result = register_placed_block(
            login_name=str(data.get("player") or ""),
            world=str(data.get("world") or "world"),
            x=int(data.get("x")),
            y=int(data.get("y")),
            z=int(data.get("z")),
            target_name=str(data.get("target_name") or ""),
            buy_price_velos=int(data.get("buy_price_velos") or 1),
            shop_item_id=int(data["shop_item_id"]) if data.get("shop_item_id") else None,
            param2=int(data.get("param2") or 0),
            region_id=str(data.get("region_id") or "").strip() or None,
        )
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "invalid_payload"}, status=400)
    except PlanError as exc:
        return JsonResponse({"ok": False, "error": exc.code}, status=400)
    return JsonResponse(result)


@csrf_exempt
@require_POST
def luanti_plan_removed(request):
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    from luanti.services.plan import PlanError, unregister_removed_block

    try:
        result = unregister_removed_block(
            world=str(data.get("world") or "world"),
            x=int(data.get("x")),
            y=int(data.get("y")),
            z=int(data.get("z")),
        )
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "invalid_payload"}, status=400)
    except PlanError as exc:
        return JsonResponse({"ok": False, "error": exc.code}, status=400)
    return JsonResponse(result)


@csrf_exempt
@require_POST
def luanti_plan_summary(request):
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    from luanti.services.plan import PlanError, summary_for_player

    try:
        result = summary_for_player(
            login_name=str(data.get("player") or ""),
            region_id=str(data.get("region_id") or "").strip() or None,
            world=str(data.get("world") or "world"),
            x=int(data["x"]) if data.get("x") is not None else None,
            y=int(data["y"]) if data.get("y") is not None else None,
            z=int(data["z"]) if data.get("z") is not None else None,
        )
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "invalid_payload"}, status=400)
    except PlanError as exc:
        return JsonResponse({"ok": False, "error": exc.code}, status=400)
    return JsonResponse(result)


@csrf_exempt
@require_POST
def luanti_plan_convert(request):
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    if not data.get("client_tx_id"):
        return JsonResponse({"ok": False, "error": "missing_client_tx_id"}, status=400)
    from luanti.services.plan import PlanError, materialize_blocks

    try:
        result = materialize_blocks(
            login_name=str(data.get("player") or ""),
            region_id=str(data.get("region_id") or ""),
            client_tx_id=str(data.get("client_tx_id") or ""),
            max_count=int(data.get("max_count") or 1),
            mode=str(data.get("mode") or "manual"),
            world=str(data.get("world") or "world"),
            x=int(data["x"]) if data.get("x") is not None else None,
            y=int(data["y"]) if data.get("y") is not None else None,
            z=int(data["z"]) if data.get("z") is not None else None,
        )
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "invalid_payload"}, status=400)
    except PlanError as exc:
        return JsonResponse({"ok": False, "error": exc.code}, status=400)
    return JsonResponse(result)


@csrf_exempt
@require_POST
def luanti_plan_clear(request):
    data = _parse_json(request)
    data, err = _auth_or_error(data)
    if err:
        return err
    from luanti.services.plan import PlanError, remove_planned_blocks
    from django.conf import settings as django_settings

    default_batch = int(getattr(django_settings, "LUANTI_PLAN_CLEAR_DEFAULT_BATCH", 32) or 32)
    max_cap = int(getattr(django_settings, "LUANTI_PLAN_CLEAR_MAX_BATCH", 512) or 512)
    raw_max = data.get("max_count")
    max_count = default_batch
    if raw_max is not None:
        max_count = int(raw_max)
        if max_count <= 0:
            max_count = max_cap

    try:
        result = remove_planned_blocks(
            login_name=str(data.get("player") or ""),
            region_id=str(data.get("region_id") or ""),
            max_count=max_count,
            mode=str(data.get("mode") or "manual"),
            world=str(data.get("world") or "world"),
            x=int(data["x"]) if data.get("x") is not None else None,
            y=int(data["y"]) if data.get("y") is not None else None,
            z=int(data["z"]) if data.get("z") is not None else None,
        )
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "invalid_payload"}, status=400)
    except PlanError as exc:
        return JsonResponse({"ok": False, "error": exc.code}, status=400)
    return JsonResponse(result)
