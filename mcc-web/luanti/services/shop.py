# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from django.db import transaction
from api.models import Group
from config.logger_utils import get_logger
from luanti.models import (
    LuantiAccount,
    LuantiRegisteredItem,
    LuantiShopItem,
    LuantiShopTransaction,
)
from luanti.services.refund_pool import (
    RefundPoolError,
    assert_leaf_shop_wallet,
    credit_purchase,
    refund_sale,
    resolve_top_group_id,
)
from luanti.services.shop_sell_resolve import resolve_shop_item_for_inventory_name

logger = get_logger("luanti")


class ShopError(Exception):
    def __init__(self, code: str, message: str = ""):
        self.code = code
        super().__init__(message or code)


def _wallet_group_name(group: Group | None) -> str:
    return (group.name if group else "") or ""


def _active_shop_session(login_name: str):
    from luanti.models import LuantiSession
    from luanti.services.session_control import get_active_session

    session = get_active_session(login_name)
    if session is None:
        raise ShopError("no_session")
    if session.status == LuantiSession.STATUS_PAUSED:
        raise ShopError("session_paused")
    return session


def _assert_shop_real_session(session) -> None:
    if session.mode != LuantiAccount.MODE_BUILD:
        raise ShopError("shop_requires_build")


def _assert_shop_plan_session(session) -> None:
    if session.mode != LuantiAccount.MODE_PLAN:
        raise ShopError("shop_plan_requires_plan")


def luanti_shop_sell_own_wallet_restricted(wallet: Group | None) -> bool:
    """Legacy flag; item meta + leaf refund pool replace parent credit rows."""
    if wallet is None:
        return False
    current: Group | None = wallet
    seen: set[int] = set()
    while current is not None and current.pk not in seen:
        if current.luanti_shop_sell_own_wallet_credit_only:
            return True
        seen.add(current.pk)
        if not current.parent_id:
            break
        current = Group.objects.filter(pk=current.parent_id).first()
    return False


def purchase_credit_holder_chain(wallet: Group) -> list[Group]:
    """Legacy helper for tests; only the leaf wallet is used for sell-back now."""
    return [wallet] if wallet is not None else []


def _wallet_hint_fields(wallet: Group | None) -> dict:
    if wallet is None:
        return {
            "wallet_group_name": "",
            "refund_pool_velos": 0,
            "top_group_id": None,
        }
    return {
        "wallet_group_name": (wallet.name or "") or "",
        "refund_pool_velos": int(wallet.refund_pool_velos or 0),
        "top_group_id": resolve_top_group_id(wallet),
    }


_PURCHASE_META_KEYS = (
    "mcc_purchased",
    "mcc_wallet_id",
    "mcc_top_group_id",
    "mcc_buy_price_velos",
)


def _normalize_stack_meta(raw: dict | None) -> dict:
    if not isinstance(raw, dict):
        return {}
    inner = raw.get("meta")
    if isinstance(inner, dict):
        return inner
    out: dict = {}
    for key in _PURCHASE_META_KEYS:
        if key in raw:
            out[key] = raw[key]
    return out


def bulk_set_shop_buy_price_velos(*, queryset, buy_price_velos: int) -> int:
    """Set buy_price_velos on selected shop items (admin bulk action)."""
    price = max(1, int(buy_price_velos or 1))
    if not queryset.exists():
        return 0
    return queryset.update(buy_price_velos=price)


def purchase_grant_meta(
    *,
    wallet: Group,
    buy_price_velos: int,
    item: LuantiShopItem | None = None,
    lang: str = "de",
) -> dict:
    from luanti.services.shop_labels import normalize_language_code, resolve_item_display_name

    top_id = resolve_top_group_id(wallet)
    meta = {
        "mcc_purchased": "1",
        "mcc_wallet_id": str(wallet.pk),
        "mcc_top_group_id": str(top_id or wallet.pk),
        "mcc_buy_price_velos": str(int(buy_price_velos)),
    }
    if item is not None:
        lang = normalize_language_code(lang)
        display_name = resolve_item_display_name(item, lang)
        if display_name:
            meta["mcc_shop_display_name"] = display_name[:128]
    return meta


def _item_registry_is_tool(item_name: str) -> bool:
    row = LuantiRegisteredItem.objects.filter(item_name=item_name).only("registry_type").first()
    if row is None:
        return False
    rtype = (row.registry_type or "").strip().lower()
    return rtype in {"tool", "wearable"}


def _refund_pool_wallet_for_meta(session_wallet: Group, meta: dict) -> tuple[Group, str | None]:
    """Pfand-Pool der Kauf-Wallet (mcc_wallet_id); Session-Wallet muss gleiche TOP haben."""
    wallet_meta = str(meta.get("mcc_wallet_id") or "").strip()
    if not wallet_meta:
        return session_wallet, None
    try:
        purchase_id = int(wallet_meta)
    except (TypeError, ValueError):
        return session_wallet, "wrong_wallet"
    if purchase_id == session_wallet.pk:
        return session_wallet, None
    purchase = Group.objects.filter(pk=purchase_id).first()
    if purchase is None:
        return session_wallet, "wrong_wallet"
    session_top = resolve_top_group_id(session_wallet)
    purchase_top = resolve_top_group_id(purchase)
    if session_top != purchase_top:
        return session_wallet, "wrong_top"
    return purchase, None


def _sell_refund_velos(
    *,
    wallet: Group,
    stack_meta: dict,
    item: LuantiShopItem,
    quantity: int,
    wear: int = 0,
) -> tuple[int, str | None, Group | None]:
    meta = _normalize_stack_meta(stack_meta)
    if str(meta.get("mcc_purchased") or "") != "1":
        return 0, "not_purchased", None
    pool_wallet, pool_err = _refund_pool_wallet_for_meta(wallet, meta)
    if pool_err:
        return 0, pool_err, None
    wallet_top = str(resolve_top_group_id(wallet) or wallet.pk)
    stack_top = str(meta.get("mcc_top_group_id") or "").strip()
    if stack_top and stack_top != wallet_top:
        return 0, "wrong_top", None
    if wear > 0 and _item_registry_is_tool(item.item_name):
        return 0, "tool_worn", None
    try:
        unit = int(meta.get("mcc_buy_price_velos") or item.buy_price_velos)
    except (TypeError, ValueError):
        unit = int(item.buy_price_velos or 0)
    unit = max(0, unit)
    qty = max(0, int(quantity))
    refund = unit * qty
    if refund <= 0:
        return 0, "invalid_refund", None
    if int(pool_wallet.refund_pool_velos or 0) < refund:
        return 0, "insufficient_refund_pool", None
    return refund, None, pool_wallet


def _is_mcc_ticket_item(inventory_name: str, stack_meta: dict | None = None) -> bool:
    from luanti.services.world_tickets import TICKET_ITEM_NAME

    if str(inventory_name or "").strip() == TICKET_ITEM_NAME:
        return True
    meta = _normalize_stack_meta(stack_meta)
    return str(meta.get("mcc_ticket") or "") == "1"


def sell_hint_for_inventory_name(
    *,
    login_name: str,
    inventory_name: str,
    stack_meta: dict | None = None,
    wear: int = 0,
    stack_count: int = 1,
) -> dict:
    wallet = resolve_group_for_player(login_name)
    base = _wallet_hint_fields(wallet)
    if _is_mcc_ticket_item(inventory_name, stack_meta):
        return {
            "sellable": False,
            "reason": "mcc_ticket",
            **base,
        }
    item = resolve_shop_item_for_inventory_name(inventory_name, group=wallet)
    if item is None:
        return {
            "sellable": False,
            "reason": "not_in_shop",
            **base,
        }
    buy_price = int(item.buy_price_velos or 0)
    if wallet is None:
        return {
            "sellable": False,
            "reason": "no_wallet",
            "shop_item_name": item.item_name,
            "buy_price_velos": buy_price,
            **base,
        }
    meta = _normalize_stack_meta(stack_meta)
    if not meta:
        pool = int(wallet.refund_pool_velos or 0)
        return {
            "sellable": False,
            "reason": "needs_meta",
            "shop_item_name": item.item_name,
            "buy_price_velos": buy_price,
            "refund_pool_velos": pool,
            "credit_available": 0,
            **base,
        }
    refund, reason, pool_wallet = _sell_refund_velos(
        wallet=wallet,
        stack_meta=meta,
        item=item,
        quantity=stack_count,
        wear=wear,
    )
    if reason:
        extra = {}
        if pool_wallet is None:
            pw, _ = _refund_pool_wallet_for_meta(wallet, meta)
            pool_wallet = pw
        if pool_wallet is not None:
            extra["refund_pool_velos"] = int(pool_wallet.refund_pool_velos or 0)
            if pool_wallet.pk != wallet.pk:
                extra["credit_group_name"] = pool_wallet.name
        return {
            "sellable": False,
            "reason": reason,
            "shop_item_name": item.item_name,
            "buy_price_velos": buy_price,
            **extra,
            **base,
        }
    unit = int(meta.get("mcc_buy_price_velos") or buy_price)
    max_qty = refund // unit if unit > 0 else 0
    hint = {
        "sellable": True,
        "reason": "ok",
        "shop_item_name": item.item_name,
        "buy_price_velos": unit,
        "credit_available": max_qty,
        "max_refund_velos": refund,
        **base,
    }
    if pool_wallet is not None and pool_wallet.pk != wallet.pk:
        hint["credit_group_name"] = pool_wallet.name
        hint["refund_pool_velos"] = int(pool_wallet.refund_pool_velos or 0)
    return hint


def build_sell_hints(
    *,
    login_name: str,
    item_names: list | None = None,
    stacks: list | None = None,
) -> dict:
    hints: dict[str, dict] = {}
    wallet = resolve_group_for_player(login_name)
    if stacks:
        for raw in stacks:
            if not isinstance(raw, dict):
                continue
            name = str(raw.get("item_name") or "").strip()
            if not name:
                continue
            try:
                count = max(1, int(raw.get("quantity") or raw.get("count") or 1))
            except (TypeError, ValueError):
                count = 1
            try:
                wear = max(0, int(raw.get("wear") or 0))
            except (TypeError, ValueError):
                wear = 0
            meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else raw
            hint = sell_hint_for_inventory_name(
                login_name=login_name,
                inventory_name=name,
                stack_meta=meta,
                wear=wear,
                stack_count=count,
            )
            hints[name] = hint
    seen: set[str] = set()
    for raw in item_names or []:
        name = str(raw or "").strip()
        if not name or name in seen or name in hints:
            continue
        seen.add(name)
        hints[name] = sell_hint_for_inventory_name(login_name=login_name, inventory_name=name)
    return {
        "ok": True,
        "wallet_group_name": (wallet.name if wallet else "") or "",
        "refund_pool_velos": int(wallet.refund_pool_velos or 0) if wallet else 0,
        "top_group_id": resolve_top_group_id(wallet) if wallet else None,
        "hints": hints,
    }


def _shop_response_balances(group: Group | None) -> dict:
    if group is None:
        return {
            "velos_spendable": 0,
            "refund_pool_velos": 0,
            "wallet_group_name": "",
        }
    group.refresh_from_db(fields=["velos_spendable", "refund_pool_velos"])
    return {
        "velos_spendable": int(group.velos_spendable),
        "refund_pool_velos": int(group.refund_pool_velos or 0),
        "wallet_group_name": _wallet_group_name(group),
        "wallet_group_id": group.pk,
        "top_group_id": resolve_top_group_id(group),
    }


def build_catalog_payload(*, lang: str | None = None) -> dict:
    from luanti.models import LuantiShopCategory
    from luanti.models import LuantiRegisteredItem
    from luanti.services.shop_labels import (
        build_item_search_blob,
        category_labels_map_for_categories,
        labels_map_for_items,
        normalize_language_code,
        normalize_shop_search_text,
        resolve_category_display_name,
        normalize_shop_search_text,
        resolve_item_display_name,
        resolve_search_labels,
    )

    lang_norm = normalize_language_code(lang)
    cat_qs = list(
        LuantiShopCategory.objects.filter(enabled=True).order_by("sort_order", "slug")
    )
    cat_label_maps = category_labels_map_for_categories([c.pk for c in cat_qs])
    all_item_names: list[str] = []
    for cat in cat_qs:
        for item_name in cat.items.filter(enabled=True).values_list("item_name", flat=True):
            all_item_names.append(item_name)
    registry_desc = {
        row.item_name: (row.description or "").strip()
        for row in LuantiRegisteredItem.objects.filter(item_name__in=all_item_names).only(
            "item_name", "description"
        )
    }
    categories = []
    for cat in cat_qs:
        item_qs = list(cat.items.filter(enabled=True).order_by("sort_order", "item_name"))
        label_maps = labels_map_for_items([it.pk for it in item_qs])
        cat_labels = cat_label_maps.get(cat.pk, {})
        cat_display = resolve_category_display_name(cat, lang_norm, labels=cat_labels)
        items = []
        for item in item_qs:
            item_labels = label_maps.get(item.pk, {})
            display_name = resolve_item_display_name(
                item, lang_norm, labels=item_labels
            )
            items.append(
                {
                    "id": item.pk,
                    "item_name": item.item_name,
                    "display_name": display_name,
                    "labels": resolve_search_labels(item, labels=item_labels),
                    "search": build_item_search_blob(
                        item,
                        labels=item_labels,
                        resolved_display_name=display_name,
                        category=cat,
                        category_labels=cat_labels,
                        registry_description=registry_desc.get(item.item_name, ""),
                    ),
                    "buy_price_velos": item.buy_price_velos,
                    "sell_price_velos": item.buy_price_velos,
                    "stack_size": item.stack_size,
                    "max_buy_quantity": effective_max_buy_quantity(item),
                }
            )
        categories.append(
            {
                "slug": cat.slug,
                "name": cat_display,
                "labels": cat_labels,
                "items": items,
            }
        )
    categories.sort(
        key=lambda c: (
            normalize_shop_search_text(c.get("name") or ""),
            (c.get("slug") or "").lower(),
        )
    )
    return {"ok": True, "categories": categories, "catalog_lang": lang_norm}


SHOP_QUANTITY_HARD_MAX = 64

_TOOL_NAME_MARKERS = (
    "_pick",
    "_axe",
    "_shovel",
    "_sword",
    "_hoe",
    "_shears",
    "_bow",
    "_shield",
    "_bucket",
    "_rod",
    "_flint_and_steel",
    "_trident",
    "_crossbow",
)


def max_buy_quantity(stack_size: int) -> int:
    """Cap from explicit stack_size field (max 64)."""
    return max(1, min(SHOP_QUANTITY_HARD_MAX, int(stack_size or 1)))


def effective_max_buy_quantity(item: LuantiShopItem) -> int:
    """Shop buy cap: stack_size when set >1; else 64 when the registry kind is node."""
    ss = int(item.stack_size or 1)
    if ss > 1:
        return max_buy_quantity(ss)
    name = (item.item_name or "").strip().lower()
    if not name:
        return 1
    if any(marker in name for marker in _TOOL_NAME_MARKERS):
        return 1
    reg = (
        LuantiRegisteredItem.objects.filter(item_name=item.item_name)
        .only("kind")
        .first()
    )
    if reg is not None and (reg.kind or "").strip() == "node":
        return SHOP_QUANTITY_HARD_MAX
    return max_buy_quantity(ss)


def physical_grant_count(quantity: int) -> int:
    """GUI/API ``quantity`` is the number of items to receive, not stack bundles."""
    return max(1, int(quantity))


def validate_shop_quantity(quantity: int, item: LuantiShopItem) -> int:
    quantity = physical_grant_count(quantity)
    if quantity > effective_max_buy_quantity(item):
        raise ShopError("quantity_exceeds_stack")
    return quantity


def resolve_group_for_player(login_name: str) -> Group | None:
    from luanti.services.session_control import get_active_session
    from luanti.services.wallet import resolve_wallet_group

    session = get_active_session(login_name)
    return resolve_wallet_group(None, session=session, login_name=login_name)


def parse_planning_flag(value) -> bool:
    """Treat JSON bool, 1, and common truthy strings as planning=true."""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    return text in {"1", "true", "yes", "on"}


def _plan_item_meta(item: LuantiShopItem, *, lang: str = "de") -> dict:
    from luanti.services.shop_labels import normalize_language_code, resolve_item_display_name

    lang = normalize_language_code(lang)
    display_name = resolve_item_display_name(item, lang)
    return {
        "mcc_plan": "1",
        "mcc_shop_item_id": str(item.pk),
        "mcc_purchase_velos": "0",
        "mcc_buy_price_velos": str(item.buy_price_velos),
        "mcc_target_name": item.item_name,
        "mcc_shop_display_name": display_name[:128],
    }


def _log_shop_buy(
    *,
    login_name: str,
    item_id: int,
    item_name: str,
    quantity: int,
    planning: bool,
    side: str,
    velos_delta: int,
    idempotent: bool = False,
) -> None:
    logger.info(
        "[luanti] shop_buy player=%s item_id=%s item=%s qty=%s planning=%s side=%s velos_delta=%s idempotent=%s",
        login_name,
        item_id,
        item_name,
        quantity,
        planning,
        side,
        velos_delta,
        idempotent,
    )


@transaction.atomic
def shop_buy(
    *,
    login_name: str,
    item_id: int,
    quantity: int,
    client_tx_id: str,
    planning: bool = False,
    lang: str = "de",
) -> dict:
    if not client_tx_id:
        raise ShopError("missing_client_tx_id")
    if LuantiShopTransaction.objects.filter(client_tx_id=client_tx_id).exists():
        tx = LuantiShopTransaction.objects.get(client_tx_id=client_tx_id)
        group = tx.group
        grant_entry = {
            "item_name": tx.item_name,
            "count": physical_grant_count(tx.quantity),
        }
        if tx.side == LuantiShopTransaction.SIDE_PLAN_BUY:
            item_ref = LuantiShopItem.objects.filter(item_name=tx.item_name).first()
            if item_ref:
                grant_entry["meta"] = _plan_item_meta(item_ref, lang=lang)
        elif tx.side == LuantiShopTransaction.SIDE_BUY and group is not None:
            item_ref = LuantiShopItem.objects.filter(item_name=tx.item_name).first()
            if item_ref:
                grant_entry["meta"] = purchase_grant_meta(
                    wallet=group,
                    buy_price_velos=int(item_ref.buy_price_velos),
                    item=item_ref,
                    lang=lang,
                )
        _log_shop_buy(
            login_name=login_name,
            item_id=item_id,
            item_name=tx.item_name,
            quantity=tx.quantity,
            planning=planning,
            side=tx.side,
            velos_delta=int(tx.velos_delta),
            idempotent=True,
        )
        return {
            "ok": True,
            "idempotent": True,
            **_shop_response_balances(group),
            "grant": [grant_entry],
        }
    item = LuantiShopItem.objects.select_related("category").filter(pk=item_id, enabled=True).first()
    if not item or not item.category.enabled:
        raise ShopError("item_not_found")
    quantity = validate_shop_quantity(quantity, item)
    session = _active_shop_session(login_name)
    if planning:
        _assert_shop_plan_session(session)
        group = resolve_group_for_player(login_name)
        LuantiShopTransaction.objects.create(
            client_tx_id=client_tx_id,
            side=LuantiShopTransaction.SIDE_PLAN_BUY,
            login_name=login_name,
            group=group,
            item_name=item.item_name,
            quantity=quantity,
            velos_delta=0,
        )
        _log_shop_buy(
            login_name=login_name,
            item_id=item_id,
            item_name=item.item_name,
            quantity=quantity,
            planning=True,
            side=LuantiShopTransaction.SIDE_PLAN_BUY,
            velos_delta=0,
        )
        return {
            "ok": True,
            "planning": True,
            **_shop_response_balances(group),
            "grant": [
                {
                    "item_name": item.item_name,
                    "count": physical_grant_count(quantity),
                    "meta": _plan_item_meta(item, lang=lang),
                }
            ],
        }

    _assert_shop_real_session(session)
    group = resolve_group_for_player(login_name)
    try:
        assert_leaf_shop_wallet(group)
    except RefundPoolError as exc:
        raise ShopError(exc.code) from exc
    cost = int(item.buy_price_velos) * quantity
    try:
        group = credit_purchase(group, cost, debit_spendable=True)
    except RefundPoolError as exc:
        raise ShopError(exc.code) from exc
    LuantiShopTransaction.objects.create(
        client_tx_id=client_tx_id,
        side=LuantiShopTransaction.SIDE_BUY,
        login_name=login_name,
        group=group,
        item_name=item.item_name,
        quantity=quantity,
        velos_delta=-cost,
    )
    _log_shop_buy(
        login_name=login_name,
        item_id=item_id,
        item_name=item.item_name,
        quantity=quantity,
        planning=False,
        side=LuantiShopTransaction.SIDE_BUY,
        velos_delta=-cost,
    )
    grant_meta = purchase_grant_meta(
        wallet=group,
        buy_price_velos=int(item.buy_price_velos),
        item=item,
        lang=lang,
    )
    return {
        "ok": True,
        **_shop_response_balances(group),
        "grant": [
            {
                "item_name": item.item_name,
                "count": physical_grant_count(quantity),
                "meta": grant_meta,
            }
        ],
    }


@transaction.atomic
def shop_sell(
    *,
    login_name: str,
    item_name: str = "",
    item_id: int | None = None,
    quantity: int,
    client_tx_id: str,
    require_active_build_session: bool = True,
    stack_meta: dict | None = None,
    wear: int = 0,
) -> dict:
    if LuantiShopTransaction.objects.filter(client_tx_id=client_tx_id).exists():
        tx = LuantiShopTransaction.objects.get(client_tx_id=client_tx_id)
        group = tx.group
        return {
            "ok": True,
            "idempotent": True,
            **_shop_response_balances(group),
            "refunded": int(tx.velos_delta),
            "take": [{"item_name": tx.item_name, "count": tx.quantity}],
        }
    if require_active_build_session:
        session = _active_shop_session(login_name)
        _assert_shop_real_session(session)
    if _is_mcc_ticket_item(item_name, stack_meta):
        raise ShopError("mcc_ticket")
    item = None
    if item_id is not None:
        item = (
            LuantiShopItem.objects.select_related("category")
            .filter(pk=int(item_id), enabled=True)
            .first()
        )
        if item and not item.category.enabled:
            item = None
    group = resolve_group_for_player(login_name)
    try:
        assert_leaf_shop_wallet(group)
    except RefundPoolError as exc:
        raise ShopError(exc.code) from exc
    group = Group.objects.select_for_update().get(pk=group.pk)
    if item is None and item_name:
        item = resolve_shop_item_for_inventory_name(item_name, group=group)
    if not item:
        raise ShopError("item_not_found")
    if _is_mcc_ticket_item(item.item_name, stack_meta):
        raise ShopError("mcc_ticket")
    quantity = validate_shop_quantity(quantity, item)
    refund, reason, pool_wallet = _sell_refund_velos(
        wallet=group,
        stack_meta=_normalize_stack_meta(stack_meta),
        item=item,
        quantity=quantity,
        wear=int(wear or 0),
    )
    if reason:
        code = "insufficient_credit" if reason == "insufficient_refund_pool" else reason
        raise ShopError(code)
    pool_wallet = pool_wallet or group
    try:
        refund_sale(pool_wallet, refund)
    except RefundPoolError as exc:
        raise ShopError(exc.code) from exc
    group.refresh_from_db(fields=["velos_spendable", "refund_pool_velos"])
    take_count = physical_grant_count(quantity)
    LuantiShopTransaction.objects.create(
        client_tx_id=client_tx_id,
        side=LuantiShopTransaction.SIDE_SELL,
        login_name=login_name,
        group=group,
        item_name=item.item_name,
        quantity=quantity,
        velos_delta=refund,
    )
    return {
        "ok": True,
        **_shop_response_balances(group),
        "refunded": refund,
        "take": [{"item_name": item.item_name, "count": take_count}],
    }


@transaction.atomic
def shop_sell_batch(
    *,
    login_name: str,
    items: list,
    client_tx_id: str,
    require_active_build_session: bool = True,
) -> dict:
    """Sell multiple stacks against the leaf wallet refund pool.

    ``items`` entries:
    ``{"item_name": str, "quantity": int, "meta"?: dict, "wear"?: int}``.
    """
    if not client_tx_id:
        raise ShopError("missing_client_tx_id")
    prefix = client_tx_id + "#"
    prior = list(
        LuantiShopTransaction.objects.filter(client_tx_id__startswith=prefix).order_by("id")
    )
    if prior:
        group = prior[0].group
        consumed = [
            {
                "item_name": tx.item_name,
                "quantity": tx.quantity,
                "refunded": int(tx.velos_delta),
            }
            for tx in prior
            if tx.side == LuantiShopTransaction.SIDE_SELL
        ]
        return {
            "ok": True,
            "idempotent": True,
            **_shop_response_balances(group),
            "refunded_total": sum(c["refunded"] for c in consumed),
            "consumed": consumed,
            "rejected": [],
        }

    if require_active_build_session:
        session = _active_shop_session(login_name)
        _assert_shop_real_session(session)
    group = resolve_group_for_player(login_name)
    try:
        assert_leaf_shop_wallet(group)
    except RefundPoolError as exc:
        raise ShopError(exc.code) from exc
    group = Group.objects.select_for_update().get(pk=group.pk)

    if not isinstance(items, list) or not items:
        raise ShopError("invalid_items")

    consumed: list[dict] = []
    rejected: list[dict] = []
    refunded_total = 0
    line = 0

    for raw in items:
        if not isinstance(raw, dict):
            continue
        item_name = str(raw.get("item_name") or "").strip()
        try:
            physical_qty = max(0, int(raw.get("quantity") or 0))
        except (TypeError, ValueError):
            physical_qty = 0
        if not item_name or physical_qty <= 0:
            continue
        try:
            wear = max(0, int(raw.get("wear") or 0))
        except (TypeError, ValueError):
            wear = 0
        stack_meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else raw
        if _is_mcc_ticket_item(item_name, stack_meta):
            rejected.append(
                {"item_name": item_name, "quantity": physical_qty, "reason": "mcc_ticket"}
            )
            continue

        item = resolve_shop_item_for_inventory_name(item_name, group=group)
        if not item:
            rejected.append(
                {"item_name": item_name, "quantity": physical_qty, "reason": "item_not_found"}
            )
            continue
        refund, reason, pool_wallet = _sell_refund_velos(
            wallet=group,
            stack_meta=_normalize_stack_meta(stack_meta),
            item=item,
            quantity=physical_qty,
            wear=wear,
        )
        if reason:
            reject_reason = (
                "insufficient_credit"
                if reason == "insufficient_refund_pool"
                else reason
            )
            rejected.append(
                {"item_name": item_name, "quantity": physical_qty, "reason": reject_reason}
            )
            continue
        pool_wallet = pool_wallet or group
        try:
            refund_sale(pool_wallet, refund)
            group.refresh_from_db(fields=["velos_spendable", "refund_pool_velos"])
        except RefundPoolError as exc:
            rejected.append(
                {
                    "item_name": item_name,
                    "quantity": physical_qty,
                    "reason": (
                        "insufficient_credit"
                        if exc.code == "insufficient_refund_pool"
                        else exc.code
                    ),
                }
            )
            continue
        LuantiShopTransaction.objects.create(
            client_tx_id=f"{prefix}{line}",
            side=LuantiShopTransaction.SIDE_SELL,
            login_name=login_name,
            group=group,
            item_name=item.item_name,
            quantity=physical_qty,
            velos_delta=refund,
        )
        line += 1
        refunded_total += refund
        consumed.append(
            {
                "item_name": item.item_name,
                "quantity": physical_qty,
                "physical_count": physical_qty,
                "refunded": refund,
            }
        )

    if line == 0 and not consumed:
        return {
            "ok": True,
            **_shop_response_balances(group),
            "refunded_total": 0,
            "consumed": [],
            "rejected": rejected,
        }

    return {
        "ok": True,
        **_shop_response_balances(group),
        "refunded_total": refunded_total,
        "consumed": consumed,
        "rejected": rejected,
    }


@transaction.atomic
def shop_craft_pool_consume(
    *,
    login_name: str,
    client_tx_id: str,
    total_velos: int,
) -> dict:
    if not client_tx_id:
        raise ShopError("missing_client_tx_id")
    from luanti.services.refund_pool import consume_craft_pool

    if LuantiShopTransaction.objects.filter(client_tx_id=client_tx_id).exists():
        tx = LuantiShopTransaction.objects.get(client_tx_id=client_tx_id)
        group = tx.group
        return {
            "ok": True,
            "idempotent": True,
            **_shop_response_balances(group),
            "consumed_velos": abs(int(tx.velos_delta)),
        }
    group = resolve_group_for_player(login_name)
    try:
        assert_leaf_shop_wallet(group)
    except RefundPoolError as exc:
        raise ShopError(exc.code) from exc
    amount = int(total_velos)
    if amount <= 0:
        raise ShopError("invalid_amount")
    try:
        group = consume_craft_pool(group, amount)
    except RefundPoolError as exc:
        raise ShopError(exc.code) from exc
    LuantiShopTransaction.objects.create(
        client_tx_id=client_tx_id,
        side=LuantiShopTransaction.SIDE_SELL,
        login_name=login_name,
        group=group,
        item_name="__craft__",
        quantity=0,
        velos_delta=-amount,
    )
    return {
        "ok": True,
        **_shop_response_balances(group),
        "consumed_velos": amount,
    }
