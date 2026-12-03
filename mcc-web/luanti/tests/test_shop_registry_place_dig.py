# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import pytest
from django.core.management import call_command
from io import StringIO

from luanti.models import LuantiRegisteredItem, LuantiShopCategory, LuantiShopItem
from luanti.services.shop_item_check import collect_shop_item_check
from luanti.services.shop_place_dig import dig_tool_label_for_registry, dominant_dig_group
from luanti.services.shop_registry import normalize_raw_groups, replace_registry_items


@pytest.mark.django_db
def test_dig_tool_hint_for_cactus_and_dirt():
    cactus = LuantiRegisteredItem(
        item_name="default:cactus",
        kind="node",
        registry_type="node",
        is_diggable=False,
        diggable=True,
        raw_groups={"choppy": 3},
    )
    assert "Axt" in dig_tool_label_for_registry(cactus)
    assert dominant_dig_group({"choppy": 3, "cracky": 1}) == ("choppy", 3)
    dirt = LuantiRegisteredItem(
        item_name="default:dirt",
        kind="node",
        is_diggable=True,
        raw_groups={"crumbly": 3},
    )
    assert "Hand" in str(dig_tool_label_for_registry(dirt))
    cobble = LuantiRegisteredItem(
        item_name="default:cobble",
        kind="node",
        is_diggable=False,
        diggable=True,
        raw_groups={"cracky": 3, "stone": 2},
    )
    assert "Spitzhacke" in dig_tool_label_for_registry(cobble)


@pytest.mark.django_db
def test_normalize_raw_groups():
    assert normalize_raw_groups({"cracky": 3, "snappy": 1}) == {"cracky": 3, "snappy": 1}
    assert normalize_raw_groups({"x": True}) == {"x": 1}
    assert normalize_raw_groups([]) == {}


@pytest.mark.django_db
def test_replace_registry_stores_place_dig_fields():
    replace_registry_items(
        [
            {
                "name": "default:cactus",
                "description": "Cactus",
                "kind": "node",
                "type": "node",
                "groups": {"cracky": 3},
                "diggable": True,
                "is_placeable": True,
                "is_diggable": False,
            }
        ],
        clear=True,
    )
    reg = LuantiRegisteredItem.objects.get(item_name="default:cactus")
    assert reg.registry_type == "node"
    assert reg.raw_groups == {"cracky": 3}
    assert reg.diggable is True
    assert reg.is_placeable is True
    assert reg.is_diggable is False


@pytest.mark.django_db
def test_collect_shop_item_check():
    cat = LuantiShopCategory.objects.create(slug="blocks", name="Blocks")
    LuantiShopItem.objects.create(
        category=cat,
        item_name="default:cactus",
        buy_price_velos=10,
        enabled=True,
    )
    LuantiShopItem.objects.create(
        category=cat,
        item_name="missing:item",
        buy_price_velos=10,
        enabled=True,
    )
    LuantiRegisteredItem.objects.create(
        item_name="default:cactus",
        kind="node",
        is_placeable=True,
        is_diggable=False,
    )
    result = collect_shop_item_check(enabled_only=True)
    assert "default:cactus" in result.not_diggable
    assert "missing:item" in result.missing_registry
    assert "default:cactus" not in result.not_placeable


@pytest.mark.django_db
def test_shop_ops_check_place_dig_action(client, django_user_model):
    from django.contrib.auth.models import Permission
    from django.urls import reverse

    user = django_user_model.objects.create_user(
        username="shop_chk", password="x", is_staff=True, is_active=True
    )
    perm = Permission.objects.get(
        codename="access_luanti_shop", content_type__app_label="luanti"
    )
    user.user_permissions.add(perm)
    client.force_login(user)

    cat = LuantiShopCategory.objects.create(slug="b", name="B")
    LuantiShopItem.objects.create(
        category=cat,
        item_name="default:cactus",
        buy_price_velos=10,
        enabled=True,
    )
    LuantiRegisteredItem.objects.create(
        item_name="default:cactus",
        kind="node",
        is_placeable=True,
        is_diggable=False,
        raw_groups={"choppy": 3},
    )

    url = reverse("admin:luanti_shop_ops")
    resp = client.post(
        url,
        {"action": "check_shop_place_dig"},
        follow=True,
    )
    assert resp.status_code == 200
    assert b"default:cactus" in resp.content or b"Shop-Pr\u00fcfung" in resp.content


@pytest.mark.django_db
def test_check_shop_items_command_fail():
    cat = LuantiShopCategory.objects.create(slug="t", name="T")
    LuantiShopItem.objects.create(
        category=cat,
        item_name="orphan:node",
        buy_price_velos=5,
        enabled=True,
    )
    out = StringIO()
    with pytest.raises(SystemExit) as exc:
        call_command("check_shop_items", "--fail-on-issues", stdout=out)
    assert exc.value.code == 1
    assert "orphan:node" in out.getvalue()