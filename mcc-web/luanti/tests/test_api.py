# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import json
import time

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, override_settings
from django.urls import reverse

from api.models import Group, GroupType
from luanti.models import (
    LuantiAccount,
    LuantiSession,
    LuantiShopCategory,
    LuantiShopItem,
    LuantiStation,
)
from luanti.services.http_security import sign_payload
from luanti.services.session_control import start_session

User = get_user_model()


@pytest.fixture
def api_client():
    return Client()


def _signed(body: dict, server_id: str = "luanti-1") -> dict:
    payload = dict(body)
    payload["server_id"] = server_id
    payload["timestamp"] = int(time.time())
    payload["signature"] = sign_payload({k: v for k, v in payload.items() if k != "signature"})
    return payload


def _purchase_meta(group: Group, buy_price: int) -> dict:
    from luanti.services.shop import purchase_grant_meta

    return purchase_grant_meta(wallet=group, buy_price_velos=buy_price)


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_heartbeat_drains_queued_city_preset(api_client, settings):
    settings.MCC_LUANTI_HTTP_SHARED_SECRET = "test-secret"
    from luanti.consumers import LuantiEventConsumer
    from luanti.models import LuantiPendingCommand

    LuantiEventConsumer.connections.clear()
    assert LuantiEventConsumer.push_to_all_sync(
        {"type": "RUN_CITY_PRESET", "slug": "daytime", "steps": [{"op": "set_time", "value": 6000}]}
    ) == 1
    assert LuantiPendingCommand.objects.filter(delivered_at__isnull=True).count() == 1

    resp = api_client.post(
        "/api/luanti/heartbeat/",
        data=json.dumps(_signed({})),
        content_type="application/json",
    )
    data = resp.json()
    assert data["ok"] is True
    assert len(data["commands"]) == 1
    assert data["commands"][0]["slug"] == "daytime"
    assert LuantiPendingCommand.objects.filter(delivered_at__isnull=True).count() == 0


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_push_to_all_enqueues_even_with_ws_connection(db):
    """mcc_bridge polls commands via HTTP; WS must not skip the DB queue."""
    from luanti.consumers import LuantiEventConsumer
    from luanti.models import LuantiPendingCommand

    class _FakeConsumer:
        def send_json(self, _msg):
            return None

    LuantiEventConsumer.connections.clear()
    LuantiPendingCommand.objects.all().delete()
    LuantiEventConsumer.connections["luanti-1"] = _FakeConsumer()
    try:
        assert LuantiEventConsumer.push_to_all_sync(
            {"type": "CHAT_PLAYER", "player": "Kid1", "message": "Session verlängert."}
        ) == 1
        pending = LuantiPendingCommand.objects.filter(delivered_at__isnull=True)
        assert pending.count() == 1
        assert pending.first().payload.get("type") == "CHAT_PLAYER"
    finally:
        LuantiEventConsumer.connections.clear()


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_push_motion_tick_uses_file_queue_not_db(db, tmp_path, settings):
    """MOTION_TICK must not wait for the 5s HTTP heartbeat."""
    from luanti.consumers import LuantiEventConsumer
    from luanti.models import LuantiPendingCommand
    from luanti.services.ws_cmd_queue import queue_path_for_server

    settings.MCC_LUANTI_WS_CMD_QUEUE_DIR = str(tmp_path)
    LuantiEventConsumer.connections.clear()
    LuantiPendingCommand.objects.all().delete()
    assert LuantiEventConsumer.push_to_all_sync(
        {"type": "MOTION_TICK", "device_id": "box-1", "speed_mps": 2.0, "dt": 0.1}
    ) == 1
    assert LuantiPendingCommand.objects.filter(delivered_at__isnull=True).count() == 0
    path = queue_path_for_server("luanti-1")
    assert path.is_file()
    line = path.read_text(encoding="utf-8").strip().splitlines()[-1]
    assert '"MOTION_TICK"' in line
    assert "box-1" in line


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_heartbeat_reconcile_skips_fresh_session_grace(api_client, settings):
    """Do not end a session immediately after freigabe when heartbeat list lags."""
    settings.MCC_LUANTI_HTTP_SHARED_SECRET = "test-secret"
    settings.LUANTI_SESSION_RECONCILE_GRACE_SECONDS = 60
    account = LuantiAccount.objects.create(
        login_name="FreshFreigabe",
        id_tag="FreshFreigabe",
        is_active=True,
    )
    session = start_session(account=account, duration=20)
    resp = api_client.post(
        "/api/luanti/heartbeat/",
        data=json.dumps(_signed({"players": [], "player_count": 0})),
        content_type="application/json",
    )
    assert resp.status_code == 200
    assert resp.json()["ended_offline"] == 0
    session.refresh_from_db()
    assert session.status == LuantiSession.STATUS_ACTIVE


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_heartbeat_reconciles_offline_paused_session(api_client, settings):
    settings.MCC_LUANTI_HTTP_SHARED_SECRET = "test-secret"
    account = LuantiAccount.objects.create(login_name="Orphan1", id_tag="Orphan1", is_active=True)
    session = start_session(account=account, duration=20)
    from luanti.services.session_control import pause_session

    pause_session(session)
    resp = api_client.post(
        "/api/luanti/heartbeat/",
        data=json.dumps(_signed({"players": [], "player_count": 0})),
        content_type="application/json",
    )
    assert resp.status_code == 200
    assert resp.json()["ended_offline"] == 1
    session.refresh_from_db()
    assert session.status == LuantiSession.STATUS_FINISHED


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_heartbeat_empty_players_object_from_lua(api_client, settings):
    """Lua write_json turns empty arrays into {} — still reconcile via player_count."""
    from luanti.services.session_control import pause_session

    settings.MCC_LUANTI_HTTP_SHARED_SECRET = "test-secret"
    account = LuantiAccount.objects.create(login_name="Orphan2", id_tag="Orphan2", is_active=True)
    session = start_session(account=account, duration=20)
    pause_session(session)
    resp = api_client.post(
        "/api/luanti/heartbeat/",
        data=json.dumps(_signed({"players": {}, "player_count": 0})),
        content_type="application/json",
    )
    assert resp.status_code == 200
    assert resp.json()["ended_offline"] == 1
    session.refresh_from_db()
    assert session.status == LuantiSession.STATUS_FINISHED


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_session_join_inventory_modes(api_client, settings):
    settings.MCC_LUANTI_HTTP_SHARED_SECRET = "test-secret"
    account = LuantiAccount.objects.create(
        login_name="Schule1",
        id_tag="rfid-1",
        allowed_modes=["play", "build"],
        default_mode="play",
    )
    start_session(account=account, mode="play")
    resp = api_client.post(
        "/api/luanti/session/join/",
        data=json.dumps(_signed({"player": "Schule1"})),
        content_type="application/json",
    )
    data = resp.json()
    assert data["ok"] is True
    assert data["wait"] is False
    assert data["mode"] == "play"
    assert "shout" in data["privs"]
    assert "interact" in data["privs"]


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_session_set_mode_saves_inventory_to_old_mode(api_client, settings):
    settings.MCC_LUANTI_HTTP_SHARED_SECRET = "test-secret"
    from luanti.models import LuantiPlayerInventory

    account = LuantiAccount.objects.create(
        login_name="Schule1",
        id_tag="rfid-1",
        allowed_modes=["play", "build", "watch"],
        default_mode="play",
    )
    session = start_session(account=account, mode="play")
    items = [{"name": "mcl_tools:pick_iron", "count": 1, "wear": 0}]
    resp = api_client.post(
        "/api/luanti/session/set-mode/",
        data=json.dumps(
            _signed({"player": "Schule1", "mode": "build", "inventory": items})
        ),
        content_type="application/json",
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["mode"] == "build"
    session.refresh_from_db()
    assert session.mode == "build"
    play_inv = LuantiPlayerInventory.objects.get(account=account, mode="play")
    assert play_inv.payload == items
    build_inv = LuantiPlayerInventory.objects.get(account=account, mode="build")
    assert build_inv.payload == []


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_session_leave_saves_inventory(api_client, settings):
    settings.MCC_LUANTI_HTTP_SHARED_SECRET = "test-secret"
    from luanti.models import LuantiPlayerInventory

    account = LuantiAccount.objects.create(
        login_name="Schule1",
        id_tag="rfid-1",
        allowed_modes=["play", "build"],
        default_mode="play",
    )
    session = start_session(account=account, mode="play")
    items = [{"name": "mcl_tools:pick_iron", "count": 1, "wear": 0}]
    resp = api_client.post(
        "/api/luanti/session/leave/",
        data=json.dumps(_signed({"player": "Schule1", "inventory": items})),
        content_type="application/json",
    )
    assert resp.status_code == 200
    assert resp.json()["ended"] is True
    session.refresh_from_db()
    assert session.status == LuantiSession.STATUS_FINISHED
    inv = LuantiPlayerInventory.objects.get(account=account, mode="play")
    assert inv.payload == items
    assert inv.revision == 1


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_session_leave_saves_empty_inventory_from_lua_object(api_client, settings):
    """Lua write_json encodes empty table as {}; must still clear stored inventory."""
    settings.MCC_LUANTI_HTTP_SHARED_SECRET = "test-secret"
    from luanti.models import LuantiPlayerInventory
    from luanti.services.session_control import get_or_create_inventory

    account = LuantiAccount.objects.create(
        login_name="Schule1",
        id_tag="rfid-1",
        allowed_modes=["play", "build"],
        default_mode="play",
    )
    start_session(account=account, mode="play")
    inv = get_or_create_inventory(account, "play")
    inv.payload = [{"name": "mcl_core:dirt", "count": 2}]
    inv.revision = 2
    inv.save(update_fields=["payload", "revision"])
    resp = api_client.post(
        "/api/luanti/session/leave/",
        data=json.dumps(
            _signed({"player": "Schule1", "inventory": {}, "inventory_count": 0})
        ),
        content_type="application/json",
    )
    assert resp.status_code == 200
    assert resp.json()["ended"] is True
    inv.refresh_from_db()
    assert inv.payload == []
    assert inv.revision == 3


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_inventory_sync_accepts_lua_empty_object(api_client, settings):
    settings.MCC_LUANTI_HTTP_SHARED_SECRET = "test-secret"
    from luanti.models import LuantiPlayerInventory
    from luanti.services.session_control import get_or_create_inventory

    account = LuantiAccount.objects.create(
        login_name="Schule1",
        id_tag="rfid-1",
        allowed_modes=["play"],
        default_mode="play",
    )
    start_session(account=account, mode="play")
    inv = get_or_create_inventory(account, "play")
    inv.payload = [{"name": "mcl_core:stone", "count": 1}]
    inv.save(update_fields=["payload"])
    resp = api_client.post(
        "/api/luanti/inventory/sync/",
        data=json.dumps(
            _signed(
                {
                    "player": "Schule1",
                    "mode": "play",
                    "inventory": {},
                    "inventory_count": 0,
                }
            )
        ),
        content_type="application/json",
    )
    assert resp.status_code == 200
    inv.refresh_from_db()
    assert inv.payload == []


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_inventory_sync_preserves_slot_field(api_client, settings):
    settings.MCC_LUANTI_HTTP_SHARED_SECRET = "test-secret"
    from luanti.services.session_control import get_or_create_inventory

    account = LuantiAccount.objects.create(
        login_name="SlotSync1",
        id_tag="rfid-slot",
        allowed_modes=["play"],
        default_mode="play",
    )
    start_session(account=account, mode="play")
    slots = [
        {"slot": 1, "name": "mcl_core:dirt", "count": 1},
        {"slot": 9, "name": "mcl_core:stone", "count": 4},
    ]
    resp = api_client.post(
        "/api/luanti/inventory/sync/",
        data=json.dumps(
            _signed(
                {
                    "player": "SlotSync1",
                    "mode": "play",
                    "inventory": slots,
                    "inventory_count": len(slots),
                }
            )
        ),
        content_type="application/json",
    )
    assert resp.status_code == 200
    inv = get_or_create_inventory(account, "play")
    inv.refresh_from_db()
    assert inv.payload == slots


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_admin_start_queues_session_started(api_client, settings):
    settings.MCC_LUANTI_HTTP_SHARED_SECRET = "test-secret"
    from luanti.models import LuantiPendingCommand, LuantiWaitingPlayer
    from luanti.services.presence import mark_waiting

    account = LuantiAccount.objects.create(
        login_name="WaitStart1",
        id_tag="rfid-ws1",
        allowed_modes=["play", "build"],
        default_mode="play",
        is_active=True,
    )
    mark_waiting(account.login_name)
    assert LuantiWaitingPlayer.objects.filter(account=account).exists()
    user = User.objects.create_user(
        username="luanti_start_op", password="x", is_staff=True, is_superuser=True
    )
    api_client.force_login(user)
    resp = api_client.post(
        reverse("admin:luanti_sessions"),
        {
            "action": "start",
            "account_id": str(account.pk),
            "mode": "play",
        },
    )
    assert resp.status_code == 302
    pending = (
        LuantiPendingCommand.objects.filter(delivered_at__isnull=True).order_by("-id").first()
    )
    assert pending is not None
    assert pending.payload.get("type") == "SESSION_STARTED"
    assert pending.payload.get("player") == account.login_name
    assert pending.payload.get("session_id")
    assert LuantiSession.objects.filter(
        login_name=account.login_name, status=LuantiSession.STATUS_ACTIVE
    ).exists()


@pytest.mark.django_db
def test_admin_kick_queues_without_ending_session(api_client, settings):
    """Admin kick must keep session active so leave can persist inventory."""
    settings.MCC_LUANTI_HTTP_SHARED_SECRET = "test-secret"
    from luanti.models import LuantiPendingCommand

    account = LuantiAccount.objects.create(
        login_name="Schule1",
        id_tag="rfid-1",
        allowed_modes=["play", "build"],
        default_mode="play",
    )
    session = start_session(account=account, mode="play")
    user = User.objects.create_user(username="op", password="x", is_staff=True, is_superuser=True)
    api_client.force_login(user)
    resp = api_client.post(
        reverse("admin:luanti_sessions"),
        {"action": "kick", "session_id": str(session.pk)},
    )
    assert resp.status_code == 302
    session.refresh_from_db()
    assert session.status == LuantiSession.STATUS_ACTIVE
    pending = LuantiPendingCommand.objects.filter(delivered_at__isnull=True).order_by("-id").first()
    assert pending is not None
    assert pending.payload.get("type") == "KICK_PLAYER"
    assert pending.payload.get("player") == "Schule1"


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_session_join_marks_waiting_without_session(api_client, settings):
    settings.MCC_LUANTI_HTTP_SHARED_SECRET = "test-secret"
    LuantiAccount.objects.create(
        login_name="Schule1",
        id_tag="rfid-1",
        allowed_modes=["play", "build"],
        default_mode="play",
    )
    resp = api_client.post(
        "/api/luanti/session/join/",
        data=json.dumps(_signed({"player": "Schule1"})),
        content_type="application/json",
    )
    data = resp.json()
    assert data["ok"] is True
    assert data["wait"] is True
    from luanti.models import LuantiWaitingPlayer

    assert LuantiWaitingPlayer.objects.filter(login_name="Schule1").exists()

    start_session(account=LuantiAccount.objects.get(login_name="Schule1"), mode="play")
    resp2 = api_client.post(
        "/api/luanti/session/join/",
        data=json.dumps(_signed({"player": "Schule1"})),
        content_type="application/json",
    )
    data2 = resp2.json()
    assert data2["wait"] is False
    assert not LuantiWaitingPlayer.objects.filter(login_name="Schule1").exists()


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_shop_buy_sell(api_client, settings):
    settings.MCC_LUANTI_HTTP_SHARED_SECRET = "test-secret"
    gtype, _ = GroupType.objects.get_or_create(name="TestType")
    group = Group.objects.create(
        name="TeamL1",
        group_type=gtype,
        luanti_username="Schule1",
        velos_spendable=100,
    )
    account = LuantiAccount.objects.create(
        login_name="Schule1",
        id_tag="rfid-1",
        assigned_to_group=group,
        allowed_modes=["play", "plan", "build"],
    )
    from luanti.services.session_control import start_session

    start_session(account=account, mode="build", duration=30)
    cat = LuantiShopCategory.objects.create(slug="tools", name="Tools")
    item = LuantiShopItem.objects.create(
        category=cat,
        item_name="mcl_core:diamond",
        buy_price_velos=10,
        stack_size=64,
    )
    catalog_resp = api_client.post(
        "/api/luanti/shop/catalog/",
        data=json.dumps(_signed({"player": "Schule1", "lang": "de"})),
        content_type="application/json",
    )
    catalog_data = catalog_resp.json()
    assert catalog_data["ok"] is True
    assert catalog_data["wallet_group_name"] == "TeamL1"
    assert catalog_data["velos_spendable"] == 100
    resp = api_client.post(
        "/api/luanti/shop/buy/",
        data=json.dumps(
            _signed(
                {
                    "player": "Schule1",
                    "item_id": item.pk,
                    "quantity": 2,
                    "client_tx_id": "tx-buy-1",
                }
            )
        ),
        content_type="application/json",
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["wallet_group_name"] == "TeamL1"
    group.refresh_from_db()
    assert group.velos_spendable == 80
    assert group.refund_pool_velos == 20
    grant_meta = data["grant"][0]["meta"]
    assert grant_meta.get("mcc_shop_display_name")

    resp = api_client.post(
        "/api/luanti/shop/sell/",
        data=json.dumps(
            _signed(
                {
                    "player": "Schule1",
                    "item_name": "mcl_core:diamond",
                    "quantity": 1,
                    "client_tx_id": "tx-sell-1",
                    "meta": grant_meta,
                }
            )
        ),
        content_type="application/json",
    )
    assert resp.status_code == 200
    group.refresh_from_db()
    assert group.velos_spendable == 90
    assert group.refund_pool_velos == 10


@pytest.mark.django_db(transaction=False)
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_shop_buy_build_mode_no_test_transaction_wrapper(api_client, settings):
    """shop_buy uses select_for_update; must work without pytest's outer transaction."""
    settings.MCC_LUANTI_HTTP_SHARED_SECRET = "test-secret"
    gtype, _ = GroupType.objects.get_or_create(name="ShopBuyTxType")
    group = Group.objects.create(
        name="TeamBuyTx",
        group_type=gtype,
        luanti_username="BuyTxKid",
        velos_spendable=50,
    )
    account = LuantiAccount.objects.create(
        login_name="BuyTxKid",
        id_tag="buytx",
        assigned_to_group=group,
        allowed_modes=["build"],
    )
    from luanti.services.session_control import start_session

    start_session(account=account, mode="build", duration=30)
    cat = LuantiShopCategory.objects.create(slug="buytx", name="BuyTx")
    item = LuantiShopItem.objects.create(
        category=cat,
        item_name="mcl_core:stone",
        buy_price_velos=5,
        stack_size=64,
    )
    resp = api_client.post(
        "/api/luanti/shop/buy/",
        data=json.dumps(
            _signed(
                {
                    "player": "BuyTxKid",
                    "item_id": item.pk,
                    "quantity": 1,
                    "client_tx_id": "tx-buy-notx-wrap",
                }
            )
        ),
        content_type="application/json",
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    group.refresh_from_db()
    assert group.velos_spendable == 45
    assert group.refund_pool_velos == 5


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_shop_sell_batch_partial_credit(api_client, settings):
    settings.MCC_LUANTI_HTTP_SHARED_SECRET = "test-secret"
    from luanti.services.session_control import start_session

    gtype, _ = GroupType.objects.get_or_create(name="TestType")
    group = Group.objects.create(
        name="TeamL2",
        group_type=gtype,
        luanti_username="Schule2",
        velos_spendable=50,
        refund_pool_velos=15,
    )
    account = LuantiAccount.objects.create(
        login_name="Schule2",
        id_tag="rfid-2",
        assigned_to_group=group,
        allowed_modes=["play", "build"],
    )
    start_session(account=account, mode="build", duration=30)
    cat = LuantiShopCategory.objects.create(slug="misc", name="Misc")
    LuantiShopItem.objects.create(
        category=cat,
        item_name="mcl_core:dirt",
        buy_price_velos=5,
        stack_size=1,
    )
    dirt_meta = _purchase_meta(group, 5)
    resp = api_client.post(
        "/api/luanti/shop/sell_batch/",
        data=json.dumps(
            _signed(
                {
                    "player": "Schule2",
                    "client_tx_id": "batch-1",
                    "items": [
                        {"item_name": "mcl_core:dirt", "quantity": 2, "meta": dirt_meta},
                        {"item_name": "mcl_core:stone", "quantity": 1},
                    ],
                }
            )
        ),
        content_type="application/json",
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["refunded_total"] == 10
    assert len(data["consumed"]) == 1
    assert data["consumed"][0]["physical_count"] == 2
    assert not any(r["item_name"] == "mcl_core:dirt" for r in data["rejected"])
    assert any(r["item_name"] == "mcl_core:stone" for r in data["rejected"])
    group.refresh_from_db()
    assert group.velos_spendable == 60
    # Idempotent replay
    resp2 = api_client.post(
        "/api/luanti/shop/sell_batch/",
        data=json.dumps(
            _signed(
                {
                    "player": "Schule2",
                    "client_tx_id": "batch-1",
                    "items": [{"item_name": "mcl_core:dirt", "quantity": 5}],
                }
            )
        ),
        content_type="application/json",
    )
    assert resp2.json()["idempotent"] is True
    group.refresh_from_db()
    assert group.velos_spendable == 60


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_shop_sell_hints_credit_and_foreign(api_client, settings):
    settings.MCC_LUANTI_HTTP_SHARED_SECRET = "test-secret"
    from luanti.services.session_control import start_session

    gtype, _ = GroupType.objects.get_or_create(name="HintType")
    wallet = Group.objects.create(
        name="HintWallet",
        group_type=gtype,
        luanti_username="HintPlayer",
        velos_spendable=0,
        refund_pool_velos=10,
    )
    other = Group.objects.create(
        name="OtherClass",
        group_type=gtype,
        velos_spendable=0,
    )
    account = LuantiAccount.objects.create(
        login_name="HintPlayer",
        id_tag="rfid-hint",
        assigned_to_group=wallet,
        allowed_modes=["build"],
    )
    start_session(account=account, mode="build", duration=30)
    cat = LuantiShopCategory.objects.create(slug="h", name="H")
    item = LuantiShopItem.objects.create(
        category=cat,
        item_name="mcl_core:dirt",
        buy_price_velos=1,
        stack_size=64,
    )
    meta = _purchase_meta(wallet, 1)
    resp = api_client.post(
        "/api/luanti/shop/sell_hints/",
        data=json.dumps(
            _signed(
                {
                    "player": "HintPlayer",
                    "stacks": [
                        {
                            "item_name": "mcl_core:dirt",
                            "quantity": 3,
                            "meta": meta,
                        }
                    ],
                    "item_names": ["mcl_core:unknown"],
                }
            )
        ),
        content_type="application/json",
    )
    data = resp.json()
    assert data["ok"] is True
    assert data["wallet_group_name"] == "HintWallet"
    assert data["hints"]["mcl_core:dirt"]["sellable"] is True
    assert data["hints"]["mcl_core:dirt"]["credit_available"] == 3
    assert data["hints"]["mcl_core:dirt"]["buy_price_velos"] == 1
    assert data["hints"]["mcl_core:unknown"]["sellable"] is False
    assert data["hints"]["mcl_core:unknown"]["reason"] == "not_in_shop"


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_shop_sell_batch_cobble_uses_stone_purchase_credit(api_client, settings):
    """Stone in shop credits mcl_core:stone; dig drop is cobble — sell must match."""
    settings.MCC_LUANTI_HTTP_SHARED_SECRET = "test-secret"
    from luanti.services.session_control import start_session

    gtype, _ = GroupType.objects.get_or_create(name="SellStoneType")
    group = Group.objects.create(
        name="SellStoneGroup",
        group_type=gtype,
        luanti_username="StonSeller",
        velos_spendable=0,
        refund_pool_velos=12,
    )
    account = LuantiAccount.objects.create(
        login_name="StonSeller",
        id_tag="rfid-stone",
        assigned_to_group=group,
        allowed_modes=["play", "build"],
    )
    start_session(account=account, mode="build", duration=30)
    cat = LuantiShopCategory.objects.create(slug="rock", name="Rock")
    stone = LuantiShopItem.objects.create(
        category=cat,
        item_name="mcl_core:stone",
        buy_price_velos=4,
        stack_size=64,
    )
    stone_meta = _purchase_meta(group, 4)
    resp = api_client.post(
        "/api/luanti/shop/sell_batch/",
        data=json.dumps(
            _signed(
                {
                    "player": "StonSeller",
                    "client_tx_id": "batch-cobble-stone",
                    "items": [
                        {
                            "item_name": "mcl_core:cobble",
                            "quantity": 2,
                            "meta": stone_meta,
                        }
                    ],
                }
            )
        ),
        content_type="application/json",
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["refunded_total"] == 8
    assert len(data["consumed"]) == 1
    assert data["consumed"][0]["item_name"] == stone.item_name
    assert data["consumed"][0]["physical_count"] == 2
    group.refresh_from_db()
    assert group.velos_spendable == 8
    group.refresh_from_db()
    assert group.refund_pool_velos == 4


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_shop_sell_batch_deletes_purchase_credit_at_zero(api_client, settings):
    settings.MCC_LUANTI_HTTP_SHARED_SECRET = "test-secret"
    from luanti.services.session_control import start_session

    gtype, _ = GroupType.objects.get_or_create(name="PruneCreditType")
    group = Group.objects.create(
        name="PruneCreditGroup",
        group_type=gtype,
        luanti_username="PruneSeller",
        velos_spendable=0,
        refund_pool_velos=1,
    )
    account = LuantiAccount.objects.create(
        login_name="PruneSeller",
        id_tag="rfid-prune",
        assigned_to_group=group,
        allowed_modes=["play", "build"],
    )
    start_session(account=account, mode="build", duration=30)
    cat = LuantiShopCategory.objects.create(slug="prune", name="Prune")
    stone = LuantiShopItem.objects.create(
        category=cat,
        item_name="mcl_core:dirt",
        buy_price_velos=1,
        stack_size=64,
    )
    dirt_meta = _purchase_meta(group, 1)
    resp = api_client.post(
        "/api/luanti/shop/sell_batch/",
        data=json.dumps(
            _signed(
                {
                    "player": "PruneSeller",
                    "client_tx_id": "batch-prune-credit",
                    "items": [{"item_name": "mcl_core:dirt", "quantity": 1, "meta": dirt_meta}],
                }
            )
        ),
        content_type="application/json",
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    group.refresh_from_db()
    assert group.refund_pool_velos == 0


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_shop_sell_batch_cobble_prefers_stone_credit_when_both_in_shop(api_client, settings):
    """Shop lists stone and cobble; credit only on stone — sell dug cobble."""
    settings.MCC_LUANTI_HTTP_SHARED_SECRET = "test-secret"
    from luanti.services.session_control import start_session

    gtype, _ = GroupType.objects.get_or_create(name="SellBothType")
    group = Group.objects.create(
        name="SellBothGroup",
        group_type=gtype,
        luanti_username="BothSeller",
        velos_spendable=0,
        refund_pool_velos=5,
    )
    account = LuantiAccount.objects.create(
        login_name="BothSeller",
        id_tag="rfid-both",
        assigned_to_group=group,
        allowed_modes=["play", "build"],
    )
    start_session(account=account, mode="build", duration=30)
    cat = LuantiShopCategory.objects.create(slug="rock2", name="Rock2")
    stone = LuantiShopItem.objects.create(
        category=cat,
        item_name="mcl_core:stone",
        buy_price_velos=5,
        stack_size=64,
    )
    LuantiShopItem.objects.create(
        category=cat,
        item_name="mcl_core:cobble",
        buy_price_velos=3,
        stack_size=64,
    )
    stone_meta = _purchase_meta(group, 5)
    resp = api_client.post(
        "/api/luanti/shop/sell_batch/",
        data=json.dumps(
            _signed(
                {
                    "player": "BothSeller",
                    "client_tx_id": "batch-both-stone-credit",
                    "items": [
                        {
                            "item_name": "mcl_core:cobble",
                            "quantity": 1,
                            "meta": stone_meta,
                        }
                    ],
                }
            )
        ),
        content_type="application/json",
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["refunded_total"] == 5
    assert data["consumed"][0]["item_name"] == "mcl_core:cobble"
    group.refresh_from_db()
    assert group.velos_spendable == 5


@pytest.mark.django_db
def test_provision_password_enqueues_set_password():
    from luanti.models import LuantiPendingCommand
    from luanti.services.passwords import provision_account_password

    account = LuantiAccount.objects.create(login_name="Schule1", id_tag="rfid-1")
    pw = provision_account_password(account, "TestPass1")
    account.refresh_from_db()
    assert pw == "TestPass1"
    assert account.login_password == "TestPass1"
    assert account.password_provisioned is False
    pending = LuantiPendingCommand.objects.filter(delivered_at__isnull=True).order_by("-id").first()
    assert pending is not None
    assert pending.payload["type"] == "SET_PASSWORD"
    assert pending.payload["player"] == "Schule1"
    assert pending.payload["password"] == "TestPass1"
    assert pending.payload["account_id"] == account.pk


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_password_ack_marks_provisioned(api_client):
    from luanti.services.passwords import provision_account_password

    account = LuantiAccount.objects.create(login_name="SchuleAck", id_tag="rfid-ack")
    provision_account_password(account, "AckPass1")
    account.refresh_from_db()
    assert account.password_provisioned is False

    resp = api_client.post(
        "/api/luanti/password/ack/",
        data=json.dumps(
            _signed({"player": "SchuleAck", "account_id": account.pk, "ok": True})
        ),
        content_type="application/json",
    )
    assert resp.status_code == 200
    assert resp.json()["password_provisioned"] is True
    account.refresh_from_db()
    assert account.password_provisioned is True


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_auth_check_active_account(api_client):
    LuantiAccount.objects.create(login_name="SchuleAuth", id_tag="rfid-auth", is_active=True)
    resp = api_client.post(
        "/api/luanti/auth/check/",
        data=json.dumps(_signed({"player": "SchuleAuth"})),
        content_type="application/json",
    )
    data = resp.json()
    assert data["ok"] is True
    assert data["allowed"] is True
    assert data["account"] == "SchuleAuth"


@pytest.mark.django_db
@override_settings(
    MCC_LUANTI_HTTP_SHARED_SECRET="test-secret",
    MCC_LUANTI_ALLOWED_SERVER_IDS=["luanti-1"],
)
def test_auth_check_inactive_denied(api_client):
    LuantiAccount.objects.create(login_name="SchuleOff", id_tag="rfid-off", is_active=False)
    resp = api_client.post(
        "/api/luanti/auth/check/",
        data=json.dumps(_signed({"player": "SchuleOff"})),
        content_type="application/json",
    )
    data = resp.json()
    assert data["allowed"] is False


@pytest.mark.django_db
def test_station_payload_uses_account_login_password():
    from luanti.services.stations import station_desired_payload

    account = LuantiAccount.objects.create(
        login_name="Schule1",
        id_tag="rfid-1",
        login_password="Secret99",
    )
    station = LuantiStation.objects.create(
        name="PC1",
        default_account=account,
        desired_config={"password": "ignored-fallback"},
    )
    payload = station_desired_payload(station)
    assert payload["account"]["login_name"] == "Schule1"
    assert payload["account"]["password"] == "Secret99"


@pytest.mark.django_db
def test_station_config_requires_key(api_client):
    station = LuantiStation.objects.create(name="PC1")
    resp = api_client.get("/api/luanti/station/config/")
    assert resp.status_code == 403
    resp = api_client.get(
        "/api/luanti/station/config/",
        HTTP_X_STATION_KEY=station.api_key,
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True


@pytest.mark.django_db
def test_control_requires_perm(api_client):
    user = User.objects.create_user(username="op", password="x", is_staff=True)
    api_client.force_login(user)
    resp = api_client.get(reverse("admin:luanti_control"))
    assert resp.status_code == 302
    perm = Permission.objects.get(codename="access_luanti_control", content_type__app_label="luanti")
    user.user_permissions.add(perm)
    resp = api_client.get(reverse("admin:luanti_control"))
    assert resp.status_code == 200
