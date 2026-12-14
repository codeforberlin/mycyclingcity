# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("luanti", "0038_luanti_websocket_listener"),
        ("iot", "0021_regrant_mqtt_diagnostics_operators"),
    ]

    operations = [
        migrations.AddField(
            model_name="devicegamerealtimebinding",
            name="arena_lane",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="device_bindings",
                to="luanti.luantiarenalane",
                verbose_name="Arena-Spur",
            ),
        ),
        migrations.AddField(
            model_name="devicegamerealtimebinding",
            name="entity_name",
            field=models.CharField(
                blank=True,
                default="carts:cart",
                max_length=128,
                verbose_name="Entity-Typ",
            ),
        ),
        migrations.AddField(
            model_name="devicegamerealtimebinding",
            name="luanti_session",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="device_motion_bindings",
                to="luanti.luantisession",
                verbose_name="Luanti-Session",
            ),
        ),
        migrations.AddField(
            model_name="devicegamerealtimebinding",
            name="max_speed_mps",
            field=models.FloatField(default=6.0, verbose_name="Max. Geschwindigkeit (m/s)"),
        ),
        migrations.AddField(
            model_name="devicegamerealtimebinding",
            name="steering_gain",
            field=models.FloatField(default=1.0, verbose_name="Lenk-Verstärkung"),
        ),
        migrations.AddField(
            model_name="devicegamerealtimebinding",
            name="target_kind",
            field=models.CharField(
                choices=[
                    ("arena_lane", "Arena-Spur"),
                    ("vehicle_entity", "Fahrzeug-Entity"),
                    ("player_attached", "Spieler angehängt"),
                ],
                default="arena_lane",
                max_length=32,
                verbose_name="Zieltyp",
            ),
        ),
    ]