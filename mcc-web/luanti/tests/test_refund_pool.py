# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

import pytest

from api.models import Group, GroupType
from luanti.services.refund_pool import (
    RefundPoolError,
    assert_leaf_shop_wallet,
    consume_craft_pool,
    credit_purchase,
    refund_sale,
)


@pytest.mark.django_db
def test_refund_pool_booking_cycle(db):
    gtype, _ = GroupType.objects.get_or_create(name="PoolType")
    top = Group.objects.create(name="PoolTOP", group_type=gtype, velos_spendable=0)
    leaf = Group.objects.create(
        name="PoolLeaf",
        group_type=gtype,
        parent=top,
        velos_spendable=100,
        refund_pool_velos=0,
    )
    assert_leaf_shop_wallet(leaf)
    credit_purchase(leaf, 30)
    leaf.refresh_from_db()
    assert leaf.velos_spendable == 70
    assert leaf.refund_pool_velos == 30
    refund_sale(leaf, 12)
    leaf.refresh_from_db()
    assert leaf.velos_spendable == 82
    assert leaf.refund_pool_velos == 18
    consume_craft_pool(leaf, 5)
    leaf.refresh_from_db()
    assert leaf.refund_pool_velos == 13


@pytest.mark.django_db
def test_refund_pool_requires_leaf(db):
    gtype, _ = GroupType.objects.get_or_create(name="PoolTopOnly")
    top = Group.objects.create(name="OnlyTOP", group_type=gtype, velos_spendable=50)
    child = Group.objects.create(name="Child", group_type=gtype, parent=top)
    with pytest.raises(RefundPoolError) as exc:
        assert_leaf_shop_wallet(top)
    assert exc.value.code == "wallet_not_leaf"
    child.velos_spendable = 10
    child.save(update_fields=["velos_spendable"])
    credit_purchase(child, 1)
    child.refresh_from_db()
    assert child.refund_pool_velos == 1