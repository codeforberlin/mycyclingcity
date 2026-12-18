# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("iot", "0024_deviceconfiguration_steering_oled_flags"),
    ]

    operations = [
        migrations.CreateModel(
            name="FtmsCapabilityProfile",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "name",
                    models.CharField(
                        help_text="Dedizierter Anzeigename für dieses FTMS-Profil.",
                        max_length=120,
                        unique=True,
                        verbose_name="Name",
                    ),
                ),
                (
                    "features",
                    models.JSONField(
                        blank=True,
                        default=dict,
                        help_text=(
                            "Unterstützte Parameter, z. B. speed, cadence, power, "
                            "target_power, target_inclination."
                        ),
                        verbose_name="Features",
                    ),
                ),
                (
                    "source",
                    models.CharField(
                        choices=[
                            ("manual", "Manuell"),
                            ("discovered", "Vom Gerät erkannt"),
                        ],
                        default="manual",
                        max_length=16,
                        verbose_name="Quelle",
                    ),
                ),
                (
                    "notes",
                    models.TextField(blank=True, default="", verbose_name="Notizen"),
                ),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True, verbose_name="Erstellt am"),
                ),
                (
                    "updated_at",
                    models.DateTimeField(auto_now=True, verbose_name="Aktualisiert am"),
                ),
            ],
            options={
                "verbose_name": "FTMS-Fähigkeitsprofil",
                "verbose_name_plural": "FTMS-Fähigkeitsprofile",
                "ordering": ["name"],
            },
        ),
        migrations.AddField(
            model_name="deviceconfiguration",
            name="ftms_enabled",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "Wenn aktiv, nutzt die MCC-Box einen BLE-FTMS-Trainer statt Tacho/PCNT "
                    "(GPIO4 = Deckel-Taste L). Distanz aus Instant Speed."
                ),
                verbose_name="FTMS aktiv",
            ),
        ),
        migrations.AddField(
            model_name="deviceconfiguration",
            name="ftms_ble_name_filter",
            field=models.CharField(
                blank=True,
                default="",
                help_text=(
                    "Optional: nur Trainer mit diesem Namensanteil verbinden "
                    "(HIL-Simulator: MCC-FTMS-SIM)."
                ),
                max_length=64,
                verbose_name="FTMS BLE-Name-Filter",
            ),
        ),
        migrations.AddField(
            model_name="deviceconfiguration",
            name="last_ftms_discovery",
            field=models.JSONField(
                blank=True,
                help_text="Vom Gerät gemeldete FTMS-Features (0x2ACC) nach BLE-Connect.",
                null=True,
                verbose_name="Letzte FTMS-Discovery",
            ),
        ),
        migrations.AddField(
            model_name="deviceconfiguration",
            name="ftms_profile",
            field=models.ForeignKey(
                blank=True,
                help_text="Benanntes Profil der vom Trainer unterstützten FTMS-Parameter.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="device_configurations",
                to="iot.ftmscapabilityprofile",
                verbose_name="FTMS-Fähigkeitsprofil",
            ),
        ),
    ]
