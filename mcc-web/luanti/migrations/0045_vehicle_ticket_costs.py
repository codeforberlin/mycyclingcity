# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("luanti", "0044_world_tickets"),
    ]

    operations = [
        migrations.CreateModel(
            name="LuantiVehicleTicketCost",
            fields=[
                (
                    "entity_name",
                    models.CharField(
                        help_text="Luanti entitystring, z. B. bike:bike oder vehicles:geep",
                        max_length=128,
                        primary_key=True,
                        serialize=False,
                        verbose_name="Entity-Name",
                    ),
                ),
                (
                    "display_name",
                    models.CharField(
                        blank=True, max_length=128, verbose_name="Anzeigename"
                    ),
                ),
                (
                    "ticket_cost",
                    models.PositiveSmallIntegerField(
                        default=1,
                        help_text="0 = kostenlos (kein Ticket nötig).",
                        verbose_name="Tickets zum Freischalten",
                    ),
                ),
                (
                    "enabled",
                    models.BooleanField(
                        default=True,
                        help_text="Wenn aus: Mount ohne Ticketverbrauch (wie Kosten 0).",
                        verbose_name="Aktiv",
                    ),
                ),
                (
                    "updated_at",
                    models.DateTimeField(auto_now=True, verbose_name="Aktualisiert"),
                ),
            ],
            options={
                "verbose_name": "Fahrzeug-Ticketkosten",
                "verbose_name_plural": "Fahrzeug-Ticketkosten",
                "ordering": ["entity_name"],
                "permissions": [
                    (
                        "manage_luanti_vehicle_tickets",
                        "Fahrzeug-Ticketkosten verwalten",
                    ),
                ],
            },
        ),
    ]
