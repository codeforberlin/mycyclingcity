# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import pytest

from luanti.models import LuantiVehicleTicketCost
from luanti.services.vehicle_ticket_costs import (
    DEFAULT_TICKET_COST,
    build_vehicle_ticket_costs_payload,
    seed_vehicle_ticket_costs,
)


@pytest.mark.django_db
def test_seed_creates_defaults():
    result = seed_vehicle_ticket_costs()
    assert result["created"] > 0
    assert LuantiVehicleTicketCost.objects.filter(entity_name="bike:bike").exists()
    bike = LuantiVehicleTicketCost.objects.get(entity_name="bike:bike")
    assert bike.ticket_cost == 1
    assert bike.effective_cost() == 1


@pytest.mark.django_db
def test_effective_cost_respects_enabled():
    row = LuantiVehicleTicketCost.objects.create(
        entity_name="vehicles:testdummy",
        ticket_cost=3,
        enabled=False,
    )
    assert row.effective_cost() == 0
    row.enabled = True
    row.save(update_fields=["enabled"])
    assert row.effective_cost() == 3


@pytest.mark.django_db
def test_payload_shape():
    seed_vehicle_ticket_costs()
    LuantiVehicleTicketCost.objects.filter(entity_name="vehicles:policecar").update(
        ticket_cost=3, enabled=True
    )
    payload = build_vehicle_ticket_costs_payload()
    assert payload["ok"] is True
    assert payload["default_cost"] == DEFAULT_TICKET_COST
    by_name = {r["entity_name"]: r for r in payload["costs"]}
    assert by_name["vehicles:policecar"]["ticket_cost"] == 3
    assert "bike:bike" in by_name
