# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    world_tickets.py
# @note    MCC-Tickets for Luanti sessions (item meta mcc_ticket); optional wallet debit.

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass

from django.db import transaction
from django.db.models import F
from django.utils.translation import gettext as _

from api.models import Group
from luanti.models import LuantiAccount, LuantiIntegrationConfig, LuantiSession

TICKET_ITEM_NAME = "mcc_bridge:mcc_ticket"
TICKET_META = {
    "mcc_ticket": "1",
    "description": "MCC-Ticket\nEinlösbar für: Fahrzeuge, Eintritt & Aktionen",
    "short_description": "MCC-Ticket",
}
MAIN_INVENTORY_SLOTS = 36
MAX_STACK_COUNT = 99


@dataclass(frozen=True)
class WorldTicketSettings:
    enabled: bool
    velos_per_ticket: int
    max_count: int


def get_world_ticket_settings(
    config: LuantiIntegrationConfig | None = None,
) -> WorldTicketSettings:
    cfg = config or LuantiIntegrationConfig.get_config()
    return WorldTicketSettings(
        enabled=bool(getattr(cfg, "world_ticket_enabled", True)),
        velos_per_ticket=max(1, int(getattr(cfg, "world_ticket_velos", 100) or 100)),
        max_count=max(1, int(getattr(cfg, "world_ticket_max", 10) or 10)),
    )


def normalize_ticket_count(
    raw,
    *,
    config: LuantiIntegrationConfig | None = None,
) -> int:
    """Clamp ticket count to 0..max; returns 0 when feature disabled."""
    settings = get_world_ticket_settings(config)
    if not settings.enabled:
        return 0
    try:
        count = int(raw)
    except (TypeError, ValueError):
        return 0
    if count < 0:
        return 0
    return min(count, settings.max_count)


def ticket_cost_velos(
    ticket_count: int,
    *,
    config: LuantiIntegrationConfig | None = None,
) -> int:
    settings = get_world_ticket_settings(config)
    return max(0, int(ticket_count or 0)) * settings.velos_per_ticket


def build_ticket_stack_entry(*, count: int, slot: int) -> dict:
    """One inventory JSON row for MCC-Tickets."""
    n = max(1, min(MAX_STACK_COUNT, int(count)))
    return {
        "slot": int(slot),
        "name": TICKET_ITEM_NAME,
        "count": n,
        "wear": 0,
        "meta": dict(TICKET_META),
    }


def merge_tickets_into_inventory(payload: list | None, ticket_count: int) -> list:
    """
    Append MCC-Tickets into free main-inventory slots.

    Existing ticket stacks with matching meta are topped up first.
    """
    n = int(ticket_count or 0)
    if n < 1:
        return list(payload) if isinstance(payload, list) else []

    rows: list[dict] = []
    used_slots: set[int] = set()
    if isinstance(payload, list):
        for raw in payload:
            if not isinstance(raw, dict):
                continue
            row = deepcopy(raw)
            rows.append(row)
            try:
                slot = int(row.get("slot") or 0)
            except (TypeError, ValueError):
                slot = 0
            if slot >= 1:
                used_slots.add(slot)

    remaining = n
    for row in rows:
        if remaining < 1:
            break
        name = str(row.get("name") or "").strip()
        meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
        if name != TICKET_ITEM_NAME or str(meta.get("mcc_ticket") or "") != "1":
            continue
        try:
            cur = int(row.get("count") or 0)
        except (TypeError, ValueError):
            cur = 0
        room = MAX_STACK_COUNT - max(0, cur)
        if room < 1:
            continue
        add = min(room, remaining)
        row["count"] = cur + add
        if not isinstance(row.get("meta"), dict):
            row["meta"] = dict(TICKET_META)
        else:
            row["meta"].update(TICKET_META)
        remaining -= add

    while remaining > 0:
        slot = None
        for candidate in range(1, MAIN_INVENTORY_SLOTS + 1):
            if candidate not in used_slots:
                slot = candidate
                break
        if slot is None:
            break
        add = min(MAX_STACK_COUNT, remaining)
        rows.append(build_ticket_stack_entry(count=add, slot=slot))
        used_slots.add(slot)
        remaining -= add

    return rows


def resolve_ticket_wallet(
    account: LuantiAccount,
    *,
    wallet_group: Group | None = None,
) -> Group | None:
    """Wallet used for ticket debit before the session row exists."""
    if wallet_group is not None:
        return wallet_group
    from luanti.services.wallet import resolve_wallet_group

    return resolve_wallet_group(account, session=None)


def assert_ticket_wallet_balance(
    account: LuantiAccount,
    ticket_count: int,
    *,
    wallet_group: Group | None = None,
    config: LuantiIntegrationConfig | None = None,
) -> None:
    """
    Fail fast when a resolvable wallet cannot afford the tickets.

    No wallet → no debit (flyer/manual parity); skip assertion.
    """
    from luanti.services.session_control import SessionError

    count = int(ticket_count or 0)
    if count < 1:
        return
    wallet = resolve_ticket_wallet(account, wallet_group=wallet_group)
    if wallet is None:
        return
    cost = ticket_cost_velos(count, config=config)
    balance = int(wallet.velos_spendable or 0)
    if balance < cost:
        raise SessionError(
            "insufficient_velos",
            _("Nur %(balance)s Velos verfügbar, %(cost)s für %(n)s Ticket(s) benötigt.")
            % {"balance": balance, "cost": cost, "n": count},
        )


@transaction.atomic
def debit_tickets_from_wallet(
    account: LuantiAccount,
    ticket_count: int,
    *,
    wallet_group: Group | None = None,
    config: LuantiIntegrationConfig | None = None,
) -> int:
    """
    Deduct ticket_count × world_ticket_velos from the resolved wallet.

    Returns velos withdrawn (0 if no wallet / count < 1).
    Raises SessionError on insufficient funds.
    """
    from luanti.services.session_control import SessionError

    count = int(ticket_count or 0)
    if count < 1:
        return 0
    wallet = resolve_ticket_wallet(account, wallet_group=wallet_group)
    if wallet is None:
        return 0
    cost = ticket_cost_velos(count, config=config)
    if cost < 1:
        return 0
    group = Group.objects.select_for_update().get(pk=wallet.pk)
    if int(group.velos_spendable or 0) < cost:
        raise SessionError(
            "insufficient_velos",
            _("Nicht genug Velos für %(n)s Ticket(s) (%(cost)s Velos).")
            % {"n": count, "cost": cost},
        )
    group.velos_spendable = F("velos_spendable") - cost
    group.save(update_fields=["velos_spendable"])
    return cost


def grant_pending_world_tickets(
    session: LuantiSession,
    inventory_payload: list | None,
) -> tuple[list, bool]:
    """
    Merge pending session tickets into inventory once.

    Returns (payload, granted_now). Persists session.world_tickets_granted when granting.
    """
    count = int(session.world_ticket_count or 0)
    if count < 1 or session.world_tickets_granted:
        return (list(inventory_payload) if isinstance(inventory_payload, list) else []), False

    merged = merge_tickets_into_inventory(inventory_payload, count)
    session.world_tickets_granted = True
    session.save(update_fields=["world_tickets_granted"])
    return merged, True
