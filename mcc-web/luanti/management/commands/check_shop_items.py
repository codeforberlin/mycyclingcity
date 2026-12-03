# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.core.management.base import BaseCommand

from luanti.services.shop_item_check import collect_shop_item_check


class Command(BaseCommand):
    help = (
        "List enabled shop items that are not placeable/diggable per registry "
        "or missing from LuantiRegisteredItem."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--all",
            action="store_true",
            help="Include disabled shop items (default: only enabled).",
        )
        parser.add_argument(
            "--fail-on-issues",
            action="store_true",
            help="Exit with code 1 when any issue is found.",
        )

    def handle(self, *args, **options):
        enabled_only = not options["all"]
        result = collect_shop_item_check(enabled_only=enabled_only)
        scope = "enabled" if enabled_only else "all"
        self.stdout.write(f"Shop items ({scope}): checking registry place/dig…")

        if result.missing_registry:
            self.stdout.write(self.style.WARNING("\nMissing from registry:"))
            for name in result.missing_registry:
                self.stdout.write(f"  - {name}")

        if result.not_placeable:
            self.stdout.write(self.style.WARNING("\nActive but not placeable:"))
            for name in result.not_placeable:
                self.stdout.write(f"  - {name}")

        if result.not_diggable:
            self.stdout.write(self.style.WARNING("\nActive but not diggable by hand:"))
            for name in result.not_diggable:
                self.stdout.write(f"  - {name}")

        if not result.has_issues:
            self.stdout.write(self.style.SUCCESS("\nNo issues found."))
            return

        self.stdout.write(
            self.style.NOTICE(
                f"\nSummary: missing={len(result.missing_registry)}, "
                f"not_placeable={len(result.not_placeable)}, "
                f"not_diggable={len(result.not_diggable)}"
            )
        )
        if options["fail_on_issues"]:
            raise SystemExit(1)