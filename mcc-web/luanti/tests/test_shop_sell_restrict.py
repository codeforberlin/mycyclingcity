# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import time

import pytest
from django.conf import settings
from django.test import override_settings

from api.models import Group, GroupType
from luanti.services.http_security import sign_payload
from luanti.models import (
    LuantiAccount,
    LuantiRegisteredItem,
    LuantiShopCategory,
    LuantiShopItem,
)
from luanti.services.session_control import start_session
from luanti.services.shop import (
    luanti_shop_sell_own_wallet_restricted,
    purchase_credit_holder_chain,
    shop_sell,
    shop_sell_batch,
    sell_hint_for_inventory_name,
    purchase_grant_meta,
)


def _signed(body: dict, server_id: str = "luanti-1") -> dict:
    payload = dict(body)
    payload["server_id"] = server_id
    payload["timestamp"] = int(time.time())
    payload["signature"] = sign_payload({k: v for k, v in payload.items() if k != "signature"})
    return payload


@pytest.mark.django_db
def test_purchase_credit_chain_legacy_stub(db):
    gtype, _ = GroupType.objects.get_or_create(name="RestrictType")
    top = Group.objects.create(
        name="SchoolTOP",
        group_type=gtype,
        luanti_shop_sell_own_wallet_credit_only=False,
    )
    leaf = Group.objects.create(
        name="Class1a",
        group_type=gtype,
        parent=top,
        luanti_username="RestrictPlayer",
    )
    assert luanti_shop_sell_own_wallet_restricted(leaf) is False
    assert [g.pk for g in purchase_credit_holder_chain(leaf)] == [leaf.pk]


@pytest.mark.django_db
def test_sell_hint_requires_purchase_meta(db):
    gtype, _ = GroupType.objects.get_or_create(name="HintPool")
    leaf = Group.objects.create(
        name="Leaf-Hint",
        group_type=gtype,
        luanti_username="HintRestrictPlayer",
        refund_pool_velos=20,
    )
    LuantiAccount.objects.create(
        login_name="HintRestrictPlayer",
        id_tag="rfid-hint-restrict",
        assigned_to_group=leaf,
        allowed_modes=["build"],
    )
    start_session(
        account=LuantiAccount.objects.get(login_name="HintRestrictPlayer"),
        mode="build",
        duration=30,
    )
    cat = LuantiShopCategory.objects.create(slug="hr", name="HR")
    item = LuantiShopItem.objects.create(
        category=cat,
        item_name="mcl_core:dirt",
        buy_price_velos=3,
        stack_size=64,
    )
    hint = sell_hint_for_inventory_name(
        login_name="HintRestrictPlayer",
        inventory_name="mcl_core:dirt",
    )
    assert hint["sellable"] is False
    assert hint["reason"] == "needs_meta"

    meta = purchase_grant_meta(wallet=leaf, buy_price_velos=3)
    hint2 = sell_hint_for_inventory_name(
        login_name="HintRestrictPlayer",
        inventory_name="mcl_core:dirt",
        stack_meta=meta,
        stack_count=2,
    )
    assert hint2["sellable"] is True


@pytest.mark.django_db
def test_sell_hint_tool_worn_blocks_wearable_tools(db):
    gtype, _ = GroupType.objects.get_or_create(name="WearType")
    leaf = Group.objects.create(
        name="Leaf-Wear",
        group_type=gtype,
        luanti_username="WearPlayer",
        refund_pool_velos=50,
    )
    LuantiAccount.objects.create(
        login_name="WearPlayer",
        id_tag="rfid-wear",
        assigned_to_group=leaf,
        allowed_modes=["build"],
    )
    start_session(
        account=LuantiAccount.objects.get(login_name="WearPlayer"),
        mode="build",
        duration=30,
    )
    LuantiRegisteredItem.objects.create(
        item_name="mcl_tools:pick_iron",
        kind="tool",
        registry_type="tool",
    )
    cat = LuantiShopCategory.objects.create(slug="tools", name="Tools")
    LuantiShopItem.objects.create(
        category=cat,
        item_name="mcl_tools:pick_iron",
        buy_price_velos=10,
        stack_size=1,
    )
    meta = purchase_grant_meta(wallet=leaf, buy_price_velos=10, item=None)
    ok = sell_hint_for_inventory_name(
        login_name="WearPlayer",
        inventory_name="mcl_tools:pick_iron",
        stack_meta=meta,
        wear=0,
    )
    assert ok["sellable"] is True
    worn = sell_hint_for_inventory_name(
        login_name="WearPlayer",
        inventory_name="mcl_tools:pick_iron",
        stack_meta=meta,
        wear=1,
    )
    assert worn["sellable"] is False
    assert worn["reason"] == "tool_worn"


@pytest.mark.django_db
def test_shop_sell_top_wallet_uses_leaf_purchase_pool(db):
    gtype, _ = GroupType.objects.get_or_create(name="SellTopPool")
    top = Group.objects.create(
        name="SchoolSellTOP",
        group_type=gtype,
        velos_spendable=0,
        refund_pool_velos=0,
    )
    leaf = Group.objects.create(
        name="ClassSellLeaf",
        group_type=gtype,
        parent=top,
        velos_spendable=5,
        refund_pool_velos=10,
    )
    LuantiAccount.objects.create(
        login_name="SellTopPlayer",
        id_tag="rfid-sell-top",
        assigned_to_group=top,
        active_wallet=top,
        wallet_mode=LuantiAccount.WALLET_FIXED,
        allowed_modes=["build"],
    )
    start_session(
        account=LuantiAccount.objects.get(login_name="SellTopPlayer"),
        mode="build",
        duration=30,
    )
    cat = LuantiShopCategory.objects.create(slug="stp", name="STP")
    LuantiShopItem.objects.create(
        category=cat,
        item_name="mcl_core:dirt",
        buy_price_velos=5,
        stack_size=64,
    )
    meta = purchase_grant_meta(wallet=leaf, buy_price_velos=5)
    from luanti.services.shop import sell_hint_for_inventory_name, shop_sell

    hint = sell_hint_for_inventory_name(
        login_name="SellTopPlayer",
        inventory_name="mcl_core:dirt",
        stack_meta=meta,
    )
    assert hint["sellable"] is True
    result = shop_sell(
        login_name="SellTopPlayer",
        item_name="mcl_core:dirt",
        quantity=1,
        client_tx_id="sell-top-leaf-pool",
        stack_meta=meta,
    )
    assert result["ok"] is True
    leaf.refresh_from_db()
    top.refresh_from_db()
    assert leaf.refund_pool_velos == 5
    assert leaf.velos_spendable == 10


@pytest.mark.django_db
def test_shop_sell_wrong_top_rejected(db):
    gtype, _ = GroupType.objects.get_or_create(name="SellOpen")
    top = Group.objects.create(name="TOP-Open", group_type=gtype)
    leaf = Group.objects.create(
        name="Leaf-Open",
        group_type=gtype,
        parent=top,
        luanti_username="SellOpenPlayer",
        velos_spendable=0,
        refund_pool_velos=50,
    )
    LuantiAccount.objects.create(
        login_name="SellOpenPlayer",
        id_tag="rfid-sell-open",
        assigned_to_group=leaf,
        allowed_modes=["build"],
    )
    start_session(
        account=LuantiAccount.objects.get(login_name="SellOpenPlayer"),
        mode="build",
        duration=30,
    )
    cat = LuantiShopCategory.objects.create(slug="so", name="SO")
    LuantiShopItem.objects.create(
        category=cat,
        item_name="mcl_core:dirt",
        buy_price_velos=5,
        stack_size=64,
    )
    bad_meta = purchase_grant_meta(wallet=leaf, buy_price_velos=5)
    bad_meta["mcc_top_group_id"] = "99999"
    from luanti.services.shop import ShopError

    with pytest.raises(ShopError) as exc:
        shop_sell(
            login_name="SellOpenPlayer",
            item_name="mcl_core:dirt",
            quantity=1,
            client_tx_id="sell-wrong-top",
            require_active_build_session=True,
            stack_meta=bad_meta,
        )
    assert exc.value.code == "wrong_top"