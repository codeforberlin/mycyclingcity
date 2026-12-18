# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("iot", "0025_ftms_capability_and_device_flags"),
    ]

    operations = [
        migrations.AddField(
            model_name="deviceconfiguration",
            name="ftms_bound_ble_mac",
            field=models.CharField(
                blank=True,
                default="",
                help_text=(
                    "Vom Gerät gemeldete Kopplung (Box-Konfigmenü unter 192.168.4.1). "
                    "Die Box verbindet nur diesen Trainer."
                ),
                max_length=18,
                verbose_name="FTMS gebundene BLE-MAC",
            ),
        ),
        migrations.AddField(
            model_name="deviceconfiguration",
            name="ftms_bound_ble_name",
            field=models.CharField(
                blank=True,
                default="",
                help_text="Anzeigename des gekoppelten FTMS-Trainers (von der Box gemeldet).",
                max_length=64,
                verbose_name="FTMS gebundener BLE-Name",
            ),
        ),
    ]
