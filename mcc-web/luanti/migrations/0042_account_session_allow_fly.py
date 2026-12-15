# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("luanti", "0041_arena_race_fields"),
    ]

    operations = [
        migrations.AddField(
            model_name="luantiaccount",
            name="allow_fly",
            field=models.BooleanField(
                db_default=False,
                default=False,
                help_text=(
                    "Vorbelegung der Session-Checkbox „Flug freigeben“. "
                    "Zuschauen (watch) hat Flug immer; Spiel/Plan/Bau nur mit Session-Flag."
                ),
                verbose_name="Flug freigeben (Vorbelegung)",
            ),
        ),
        migrations.AddField(
            model_name="luantisession",
            name="allow_fly",
            field=models.BooleanField(
                db_default=False,
                default=False,
                help_text=(
                    "Wenn gesetzt: Flugprivileg in Spiel/Plan/Bau für diese Session. "
                    "Zuschauen hat Flug immer; Noclip nur Zuschauen/Server-Op."
                ),
                verbose_name="Flug freigeben",
            ),
        ),
    ]
