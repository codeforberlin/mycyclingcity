# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("iot", "0026_ftms_bound_ble_peer"),
    ]

    operations = [
        migrations.AddField(
            model_name="deviceconfiguration",
            name="ftms_default_target_power_w",
            field=models.PositiveIntegerField(
                default=150,
                help_text=(
                    "Sollleistung in Watt nach Einschalten / Config-Fetch (Watt-Modus). "
                    "Am Gerät mit Deckel-Tasten weiter verstellbar (0–2000 W)."
                ),
                verbose_name="FTMS Start-Leistung (W)",
            ),
        ),
    ]
