# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("luanti", "0036_luanti_game_mods"),
    ]

    operations = [
        migrations.AddField(
            model_name="luantigamemod",
            name="depends",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="luantigamemod",
            name="optional_depends",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="luantigamemod",
            name="missing_dependencies",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="luantigamemod",
            name="inactive_dependencies",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="luantigamemod",
            name="dependencies_satisfied",
            field=models.BooleanField(db_index=True, default=True),
        ),
        migrations.AddField(
            model_name="luantigamemod",
            name="dependency_checked_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]