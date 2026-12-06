# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.core.management.base import BaseCommand

from luanti.services.game_mod_inventory import default_mods_dir
from luanti.services.game_mod_overlays import apply_game_mod_overlays, load_overlay_entries


class Command(BaseCommand):
    help = "Apply MCC locale overlays from luanti_game/mycyclingcity/overlays/ onto game mods."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="List overlays that would be applied without writing files.",
        )
        parser.add_argument(
            "--mod",
            action="append",
            dest="mods",
            metavar="NAME",
            help="Limit to one or more technical mod names.",
        )

    def handle(self, *args, **options):
        dry_run = bool(options["dry_run"])
        only = set(options["mods"]) if options.get("mods") else None
        entries = load_overlay_entries()
        if not entries:
            self.stdout.write("No overlay entries found (manifest mcc_overlays or overlays/).")
            return
        mods_dir = default_mods_dir()
        applied = apply_game_mod_overlays(
            dry_run=dry_run,
            mods_dir=mods_dir,
            only_mods=only,
        )
        prefix = "Would apply" if dry_run else "Applied"
        if applied:
            self.stdout.write(
                self.style.SUCCESS(f"{prefix} overlay for: {', '.join(applied)} → {mods_dir}")
            )
        else:
            self.stdout.write("No overlays applied (missing target mod dirs or filters).")