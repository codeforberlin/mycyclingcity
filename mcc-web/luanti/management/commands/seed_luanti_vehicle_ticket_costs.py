# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.core.management.base import BaseCommand

from luanti.services.vehicle_ticket_costs import (
    push_vehicle_ticket_costs_to_luanti,
    seed_vehicle_ticket_costs,
)


class Command(BaseCommand):
    help = "Seed default Luanti vehicle ticket costs (bike/vehicles/carts)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--update-names",
            action="store_true",
            help="Refresh display_name on existing rows from the seed list.",
        )
        parser.add_argument(
            "--push",
            action="store_true",
            help="Push catalog to Luanti bridge after seeding.",
        )

    def handle(self, *args, **options):
        result = seed_vehicle_ticket_costs(update_existing=bool(options["update_names"]))
        self.stdout.write(
            self.style.SUCCESS(
                f"Vehicle ticket costs: created={result['created']} "
                f"updated={result['updated']} total={result['total']}"
            )
        )
        if options["push"]:
            ok, detail = push_vehicle_ticket_costs_to_luanti()
            if ok:
                self.stdout.write(self.style.SUCCESS(f"Pushed to bridge ({detail})"))
            else:
                self.stdout.write(self.style.WARNING(f"Push skipped: {detail}"))
