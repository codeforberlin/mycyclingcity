# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.core.management.base import BaseCommand

from luanti.services.game_mod_updates import check_contentdb_updates


class Command(BaseCommand):
    help = "Vergleicht installierte ContentDB-Spiel-Mods mit dem aktuellen Release."

    def handle(self, *args, **options):
        count = check_contentdb_updates()
        self.stdout.write(self.style.SUCCESS(f"{count} Mod(s) mit verfügbarem Update"))