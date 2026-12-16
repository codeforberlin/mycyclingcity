# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("luanti", "0042_account_session_allow_fly"),
    ]

    operations = [
        migrations.AddField(
            model_name="luantisession",
            name="motion_player_drive",
            field=models.BooleanField(
                db_default=False,
                default=False,
                help_text=(
                    "Wenn gesetzt: Vorwärts/Lenken der Figur (oder angehängtes Fahrzeug) "
                    "aus MQTT-Motion der zugewiesenen MCC-Box. Tastatur bleibt nutzbar."
                ),
                verbose_name="Fahrrad-Steuerung",
            ),
        ),
    ]
