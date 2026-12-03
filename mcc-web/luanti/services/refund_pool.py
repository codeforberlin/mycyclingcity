# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from django.db import transaction
from django.db.models import F

from api.models import Group
from api.velos import is_true_leaf_group


class RefundPoolError(Exception):
    def __init__(self, code: str, message: str = ""):
        self.code = code
        super().__init__(message or code)


def resolve_top_group_id(group: Group | None) -> int | None:
    if group is None:
        return None
    current: Group | None = group
    seen: set[int] = set()
    while current is not None and current.pk not in seen:
        if not current.parent_id:
            return current.pk
        seen.add(current.pk)
        current = Group.objects.filter(pk=current.parent_id).first()
    return group.pk


def is_allowed_shop_wallet(group: Group | None) -> bool:
    """Shop refund pool / buy-sell wallet: TOP (no parent) or true leaf under the tree."""
    if group is None:
        return False
    if not group.parent_id:
        return True
    return is_true_leaf_group(group)


def assert_leaf_shop_wallet(group: Group | None) -> Group:
    if group is None:
        raise RefundPoolError("no_group")
    if not is_allowed_shop_wallet(group):
        raise RefundPoolError("wallet_not_allowed")
    return group


def _lock_group(pk: int) -> Group:
    return Group.objects.select_for_update().get(pk=pk)


@transaction.atomic
def credit_purchase(wallet: Group, amount: int, *, debit_spendable: bool = True) -> Group:
    """After shop buy or plan materialize: bind Velos in the refund pool."""
    amount = int(amount)
    if amount <= 0:
        raise RefundPoolError("invalid_amount")
    wallet = assert_leaf_shop_wallet(wallet)
    wallet = _lock_group(wallet.pk)
    update_fields = ["refund_pool_velos"]
    if debit_spendable:
        if int(wallet.velos_spendable or 0) < amount:
            raise RefundPoolError("insufficient_velos")
        wallet.velos_spendable = F("velos_spendable") - amount
        update_fields.append("velos_spendable")
    wallet.refund_pool_velos = F("refund_pool_velos") + amount
    wallet.save(update_fields=update_fields)
    wallet.refresh_from_db(fields=update_fields)
    return wallet


@transaction.atomic
def refund_sale(wallet: Group, amount: int) -> Group:
    amount = int(amount)
    if amount <= 0:
        raise RefundPoolError("invalid_amount")
    wallet = assert_leaf_shop_wallet(wallet)
    wallet = _lock_group(wallet.pk)
    if int(wallet.refund_pool_velos or 0) < amount:
        raise RefundPoolError("insufficient_refund_pool")
    wallet.velos_spendable = F("velos_spendable") + amount
    wallet.refund_pool_velos = F("refund_pool_velos") - amount
    wallet.save(update_fields=["velos_spendable", "refund_pool_velos"])
    wallet.refresh_from_db(fields=["velos_spendable", "refund_pool_velos"])
    return wallet


@transaction.atomic
def consume_craft_pool(wallet: Group, amount: int) -> Group:
    amount = int(amount)
    if amount <= 0:
        raise RefundPoolError("invalid_amount")
    wallet = assert_leaf_shop_wallet(wallet)
    wallet = _lock_group(wallet.pk)
    new_pool = max(0, int(wallet.refund_pool_velos or 0) - amount)
    Group.objects.filter(pk=wallet.pk).update(refund_pool_velos=new_pool)
    wallet.refresh_from_db(fields=["refund_pool_velos", "velos_spendable"])
    return wallet

