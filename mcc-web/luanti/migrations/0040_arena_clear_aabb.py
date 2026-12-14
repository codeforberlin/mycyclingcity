# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("luanti", "0039_luanti_arena_assignment"),
    ]

    operations = [
        migrations.AddField(
            model_name="luantiarenamotionsettings",
            name="clear_min_x",
            field=models.IntegerField(
                blank=True,
                help_text="Cuboid zum Abräumen aller Loren (RESET). Alle sechs Werte setzen.",
                null=True,
                verbose_name="Arena Min X",
            ),
        ),
        migrations.AddField(
            model_name="luantiarenamotionsettings",
            name="clear_min_y",
            field=models.IntegerField(
                blank=True,
                default=-2,
                null=True,
                verbose_name="Arena Min Y",
            ),
        ),
        migrations.AddField(
            model_name="luantiarenamotionsettings",
            name="clear_min_z",
            field=models.IntegerField(
                blank=True,
                null=True,
                verbose_name="Arena Min Z",
            ),
        ),
        migrations.AddField(
            model_name="luantiarenamotionsettings",
            name="clear_max_x",
            field=models.IntegerField(
                blank=True,
                null=True,
                verbose_name="Arena Max X",
            ),
        ),
        migrations.AddField(
            model_name="luantiarenamotionsettings",
            name="clear_max_y",
            field=models.IntegerField(
                blank=True,
                default=20,
                null=True,
                verbose_name="Arena Max Y",
            ),
        ),
        migrations.AddField(
            model_name="luantiarenamotionsettings",
            name="clear_max_z",
            field=models.IntegerField(
                blank=True,
                null=True,
                verbose_name="Arena Max Z",
            ),
        ),
    ]
