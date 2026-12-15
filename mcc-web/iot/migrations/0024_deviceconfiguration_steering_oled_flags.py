# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("iot", "0023_sync_mqtt_broker_acl_permission"),
    ]

    operations = [
        migrations.AddField(
            model_name="deviceconfiguration",
            name="steering_invert",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "Vorzeichen von steering_deg serverseitig tauschen "
                    "(Anbauposition der Box links/rechts)."
                ),
                verbose_name="Lenkung invertieren (L/R)",
            ),
        ),
        migrations.AddField(
            model_name="deviceconfiguration",
            name="oled_steering_chevrons_enabled",
            field=models.BooleanField(
                default=True,
                help_text=(
                    "Auf dem Gerät spitze Klammern für Lenkwinkel anzeigen. "
                    "Abschalten entlastet den gemeinsamen I2C-Bus (OLED + IMU)."
                ),
                verbose_name="OLED Lenk-Pfeile",
            ),
        ),
    ]
