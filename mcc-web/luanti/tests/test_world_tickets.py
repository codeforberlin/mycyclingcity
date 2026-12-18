# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import pytest

from api.models import Group, GroupType
from luanti.models import LuantiAccount, LuantiIntegrationConfig, LuantiPlayerInventory
from luanti.services.session_control import SessionError, join_payload, start_session
from luanti.services.world_tickets import (
    TICKET_ITEM_NAME,
    get_world_ticket_settings,
    merge_tickets_into_inventory,
    normalize_ticket_count,
    ticket_cost_velos,
)


@pytest.fixture
def ticket_account(db):
    gtype, _ = GroupType.objects.get_or_create(name="TicketTopType")
    top = Group.objects.create(
        name="TOP-Tickets",
        parent=None,
        is_visible=True,
        group_type=gtype,
        velos_spendable=500,
    )
    account = LuantiAccount.objects.create(
        login_name="TicketPlayer",
        id_tag="TicketPlayer",
        assigned_to_group=top,
        active_wallet=top,
        is_active=True,
    )
    return top, account


@pytest.mark.django_db
class TestWorldTicketHelpers:
    def test_defaults(self):
        settings = get_world_ticket_settings()
        assert settings.enabled is True
        assert settings.velos_per_ticket == 100
        assert settings.max_count == 10

    def test_normalize_clamps_and_respects_disabled(self):
        config = LuantiIntegrationConfig.get_config()
        config.world_ticket_max = 5
        config.save(update_fields=["world_ticket_max"])
        assert normalize_ticket_count(3, config=config) == 3
        assert normalize_ticket_count(99, config=config) == 5
        assert normalize_ticket_count(-1, config=config) == 0
        assert normalize_ticket_count("x", config=config) == 0

        config.world_ticket_enabled = False
        config.save(update_fields=["world_ticket_enabled"])
        assert normalize_ticket_count(4, config=config) == 0

    def test_ticket_cost(self):
        config = LuantiIntegrationConfig.get_config()
        config.world_ticket_velos = 100
        config.save(update_fields=["world_ticket_velos"])
        assert ticket_cost_velos(2, config=config) == 200

    def test_merge_into_empty_inventory(self):
        rows = merge_tickets_into_inventory([], 3)
        assert len(rows) == 1
        assert rows[0]["name"] == TICKET_ITEM_NAME
        assert rows[0]["count"] == 3
        assert rows[0]["meta"]["mcc_ticket"] == "1"
        assert rows[0]["slot"] == 1

    def test_merge_tops_up_existing_ticket_stack(self):
        existing = [
            {
                "slot": 2,
                "name": TICKET_ITEM_NAME,
                "count": 2,
                "meta": {"mcc_ticket": "1"},
            }
        ]
        rows = merge_tickets_into_inventory(existing, 3)
        assert len(rows) == 1
        assert rows[0]["count"] == 5
        assert rows[0]["slot"] == 2


@pytest.mark.django_db
class TestWorldTicketsOnSessionStart:
    def test_start_without_wallet_gives_tickets_no_debit(self, db):
        account = LuantiAccount.objects.create(
            login_name="Flyer1",
            id_tag="Flyer1",
            is_active=True,
        )
        session = start_session(account=account, mode="play", duration=15, ticket_count=3)
        assert session.world_ticket_count == 3
        assert session.world_tickets_granted is False

    def test_wallet_debit_and_join_grants_once(self, ticket_account):
        top, account = ticket_account
        session = start_session(
            account=account,
            mode="play",
            duration=15,
            ticket_count=2,
            wallet_group=top,
        )
        top.refresh_from_db()
        assert session.world_ticket_count == 2
        assert top.velos_spendable == 300  # 500 - 2*100

        first = join_payload(account.login_name)
        assert first["ok"] is True
        tickets = [
            row
            for row in first["inventory"]
            if isinstance(row, dict) and row.get("name") == TICKET_ITEM_NAME
        ]
        assert len(tickets) == 1
        assert tickets[0]["count"] == 2
        assert tickets[0]["meta"]["mcc_ticket"] == "1"

        session.refresh_from_db()
        assert session.world_tickets_granted is True
        inv = LuantiPlayerInventory.objects.get(account=account, mode="play")
        assert any(
            r.get("name") == TICKET_ITEM_NAME and r.get("count") == 2
            for r in inv.payload
        )

        second = join_payload(account.login_name)
        tickets2 = [
            row
            for row in second["inventory"]
            if isinstance(row, dict) and row.get("name") == TICKET_ITEM_NAME
        ]
        assert len(tickets2) == 1
        assert tickets2[0]["count"] == 2  # no double grant

    def test_insufficient_velos_rejects_start(self, ticket_account):
        top, account = ticket_account
        top.velos_spendable = 50
        top.save(update_fields=["velos_spendable"])
        with pytest.raises(SessionError) as exc:
            start_session(
                account=account,
                mode="play",
                duration=15,
                ticket_count=2,
                wallet_group=top,
            )
        assert exc.value.code == "insufficient_velos"
        top.refresh_from_db()
        assert top.velos_spendable == 50

    def test_ticket_count_clamped_to_max(self, ticket_account):
        top, account = ticket_account
        config = LuantiIntegrationConfig.get_config()
        config.world_ticket_max = 4
        config.save(update_fields=["world_ticket_max"])
        session = start_session(
            account=account,
            mode="play",
            duration=10,
            ticket_count=99,
            wallet_group=top,
        )
        assert session.world_ticket_count == 4
        top.refresh_from_db()
        assert top.velos_spendable == 100  # 500 - 4*100
