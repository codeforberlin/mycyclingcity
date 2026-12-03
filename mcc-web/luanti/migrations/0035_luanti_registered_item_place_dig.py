# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("luanti", "0034_mode_choice_label_planen"),
    ]

    operations = [
        migrations.AddField(
            model_name="luantiregistereditem",
            name="diggable",
            field=models.BooleanField(
                blank=True,
                help_text="Rohwert def.diggable; nur für Nodes.",
                null=True,
                verbose_name="Diggable (Registry)",
            ),
        ),
        migrations.AddField(
            model_name="luantiregistereditem",
            name="is_diggable",
            field=models.BooleanField(
                default=False,
                help_text="Abgeleitet aus Dig-Gruppen und Spielerhand (:).",
                verbose_name="Mit Hand abbaubar",
            ),
        ),
        migrations.AddField(
            model_name="luantiregistereditem",
            name="is_placeable",
            field=models.BooleanField(
                default=False,
                help_text="Node und nicht not_in_creative_inventory (Creative-Placement).",
                verbose_name="Platzierbar",
            ),
        ),
        migrations.AddField(
            model_name="luantiregistereditem",
            name="raw_groups",
            field=models.JSONField(blank=True, default=dict, verbose_name="Dig-Gruppen"),
        ),
        migrations.AddField(
            model_name="luantiregistereditem",
            name="registry_type",
            field=models.CharField(
                blank=True,
                default="",
                help_text="Luanti def.type (node, craft, tool).",
                max_length=16,
                verbose_name="Registry-Typ",
            ),
        ),
    ]