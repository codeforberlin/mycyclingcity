# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    vehicle_ticket_costs.py
# @note    Catalog + push for per-entity MCC-Ticket mount costs.

from __future__ import annotations

from luanti.models import LuantiVehicleTicketCost

# Rideable entities (vehicles mod); exclude projectiles / FX.
DEFAULT_VEHICLE_ENTITIES: tuple[tuple[str, str, int], ...] = (
    ("bike:bike", "Fahrrad", 1),
    ("carts:cart", "Lore", 1),
    ("vehicles:tank", "Panzer", 3),
    ("vehicles:tank2", "Panzer 2", 3),
    ("vehicles:turret", "Geschütz", 2),
    ("vehicles:assaultsuit", "Kampfanzug", 3),
    ("vehicles:firetruck", "Feuerwehr", 2),
    ("vehicles:tractor", "Traktor", 1),
    ("vehicles:geep", "Geep", 2),
    ("vehicles:ambulance", "Krankenwagen", 2),
    ("vehicles:ute", "Ute", 2),
    ("vehicles:ute2", "Ute 2", 2),
    ("vehicles:astonmaaton", "Aston Maaton", 3),
    ("vehicles:nizzan", "Nizzan", 2),
    ("vehicles:nizzan2", "Nizzan 2", 2),
    ("vehicles:lambogoni", "Lambogoni", 3),
    ("vehicles:lambogoni2", "Lambogoni 2", 3),
    ("vehicles:masda", "Masda", 2),
    ("vehicles:masda2", "Masda 2", 2),
    ("vehicles:policecar", "Polizeiauto", 2),
    ("vehicles:musting", "Musting", 3),
    ("vehicles:musting2", "Musting 2", 3),
    ("vehicles:fourd", "Fourd", 2),
    ("vehicles:fewawi", "Fewawi", 3),
    ("vehicles:fewawi2", "Fewawi 2", 3),
    ("vehicles:pooshe", "Pooshe", 3),
    ("vehicles:pooshe2", "Pooshe 2", 3),
    ("vehicles:lightcycle", "Lightcycle", 2),
    ("vehicles:lightcycle2", "Lightcycle 2", 2),
    ("vehicles:boat", "Boot", 1),
    ("vehicles:jet", "Jet", 3),
    ("vehicles:apache", "Apache", 3),
    ("vehicles:helicopter", "Hubschrauber", 3),
    ("vehicles:plane", "Flugzeug", 3),
    ("vehicles:parachute", "Fallschirm", 1),
    ("vehicles:wing_glider", "Gleitschirm", 1),
)

DEFAULT_TICKET_COST = 1


def seed_vehicle_ticket_costs(*, update_existing: bool = False) -> dict:
    """Insert default rows; optionally refresh display_name on existing."""
    created = 0
    updated = 0
    for entity_name, display_name, cost in DEFAULT_VEHICLE_ENTITIES:
        obj, was_created = LuantiVehicleTicketCost.objects.get_or_create(
            entity_name=entity_name,
            defaults={
                "display_name": display_name,
                "ticket_cost": cost,
                "enabled": True,
            },
        )
        if was_created:
            created += 1
            continue
        if update_existing:
            obj.display_name = display_name
            obj.save(update_fields=["display_name", "updated_at"])
            updated += 1
    return {"created": created, "updated": updated, "total": LuantiVehicleTicketCost.objects.count()}


def build_vehicle_ticket_costs_payload() -> dict:
    """Bridge catalog: entity_name → effective ticket cost."""
    rows = []
    for row in LuantiVehicleTicketCost.objects.all().order_by("entity_name"):
        rows.append(
            {
                "entity_name": row.entity_name,
                "display_name": row.display_name or "",
                "ticket_cost": row.effective_cost(),
                "enabled": bool(row.enabled),
            }
        )
    return {
        "ok": True,
        "default_cost": DEFAULT_TICKET_COST,
        "costs": rows,
    }


def push_vehicle_ticket_costs_to_luanti() -> tuple[bool, str]:
    """Push cost catalog to connected / queued mcc_bridge."""
    from luanti.consumers import LuantiEventConsumer

    payload = build_vehicle_ticket_costs_payload()
    message = {
        "type": "VEHICLE_TICKET_COSTS",
        "default_cost": payload["default_cost"],
        "costs": payload["costs"],
    }
    sent = LuantiEventConsumer.push_to_all_sync(message)
    if sent <= 0:
        return False, "no_bridge"
    return True, f"sent={sent}"
