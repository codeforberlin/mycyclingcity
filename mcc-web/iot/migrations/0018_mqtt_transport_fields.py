# Generated manually for Phase 5 MQTT

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("iot", "0017_device_distance_lifetime_km"),
    ]

    operations = [
        migrations.AddField(
            model_name="deviceconfiguration",
            name="distance_uplink_transport",
            field=models.CharField(
                choices=[("http", "HTTP (Standard)"), ("mqtt", "MQTT")],
                default="http",
                help_text="Transport für update_data-äquivalente Distanz-Updates (HTTP bleibt Standard).",
                max_length=8,
                verbose_name="Distanz-Uplink",
            ),
        ),
        migrations.AddField(
            model_name="deviceconfiguration",
            name="velos_downlink_transport",
            field=models.CharField(
                choices=[("http", "HTTP (Standard)"), ("mqtt", "MQTT")],
                default="http",
                help_text="Wie Velos-Anzeige zum Gerät: HTTP-Response oder MQTT-Push.",
                max_length=8,
                verbose_name="Velos-Downlink",
            ),
        ),
        migrations.AddField(
            model_name="deviceconfiguration",
            name="game_realtime_enabled",
            field=models.BooleanField(
                default=False,
                help_text="Zusätzliche Motion-Telemetrie per MQTT (nur bei aktiver Game-Bindung).",
                verbose_name="Spiel-Echtzeit (Motion)",
            ),
        ),
        migrations.AddField(
            model_name="deviceconfiguration",
            name="game_realtime_profile",
            field=models.CharField(
                choices=[
                    ("generic", "Generisch"),
                    ("luanti_cart", "Luanti Loren"),
                    ("luanti_bike", "Luanti Bike"),
                ],
                default="generic",
                max_length=32,
                verbose_name="Spiel-Echtzeit-Profil",
            ),
        ),
        migrations.CreateModel(
            name="DeviceGameRealtimeBinding",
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
                    "game_session_id",
                    models.CharField(max_length=128, verbose_name="Spiel-Session-ID"),
                ),
                ("is_active", models.BooleanField(default=True, verbose_name="Aktiv")),
                (
                    "active_until",
                    models.DateTimeField(
                        blank=True,
                        help_text="Leer = keine automatische Ablaufzeit.",
                        null=True,
                        verbose_name="Aktiv bis",
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "device",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="game_realtime_bindings",
                        to="iot.device",
                        verbose_name="Gerät",
                    ),
                ),
            ],
            options={
                "verbose_name": "Spiel-Echtzeit-Bindung",
                "verbose_name_plural": "Spiel-Echtzeit-Bindungen",
                "indexes": [
                    models.Index(
                        fields=["device", "is_active"],
                        name="iot_deviceg_device__6e0f2d_idx",
                    )
                ],
            },
        ),
    ]