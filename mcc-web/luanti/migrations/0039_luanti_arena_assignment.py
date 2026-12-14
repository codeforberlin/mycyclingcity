# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def grant_run_luanti_arena_sim(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    ContentType = apps.get_model("contenttypes", "ContentType")
    ct = ContentType.objects.get(app_label="luanti", model="luantiintegrationconfig")
    perm, _ = Permission.objects.get_or_create(
        content_type=ct,
        codename="run_luanti_arena_sim",
        defaults={"name": "Velo-Arena Simulation starten"},
    )
    group, _ = Group.objects.get_or_create(name="luanti_arena_sim")
    group.permissions.add(perm)


def revoke_run_luanti_arena_sim(apps, schema_editor):
    Permission = apps.get_model("auth", "Permission")
    ContentType = apps.get_model("contenttypes", "ContentType")
    ct = ContentType.objects.filter(app_label="luanti", model="luantiintegrationconfig").first()
    if ct:
        Permission.objects.filter(content_type=ct, codename="run_luanti_arena_sim").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("iot", "0022_device_game_realtime_luanti_target"),
        ("luanti", "0038_luanti_websocket_listener"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="luantiintegrationconfig",
            options={
                "permissions": [
                    ("access_luanti_control", "Control öffnen"),
                    ("access_luanti_city", "Stadtsteuerung öffnen"),
                    ("access_luanti_shop", "Shop öffnen"),
                    ("access_luanti_arena", "Arena/Loren öffnen"),
                    ("run_luanti_arena_sim", "Velo-Arena Simulation starten"),
                    ("manage_luanti_accounts", "Accounts verwalten"),
                    ("manage_luanti_sessions", "Sessions verwalten"),
                    ("manage_luanti_stations", "Stationen verwalten"),
                    ("view_luanti_login_password", "Luanti Login-Passwort anzeigen"),
                    ("set_luanti_login_password", "Luanti Login-Passwort setzen"),
                ],
                "verbose_name": "Luanti-Konfiguration",
                "verbose_name_plural": "Luanti-Konfiguration",
            },
        ),
        migrations.AddField(
            model_name="luantiarenamotionsettings",
            name="sim_active",
            field=models.BooleanField(default=False, verbose_name="Sim/Live-Lauf aktiv"),
        ),
        migrations.AddField(
            model_name="luantiarenamotionsettings",
            name="sim_last_error",
            field=models.CharField(blank=True, default="", max_length=500),
        ),
        migrations.AddField(
            model_name="luantiarenamotionsettings",
            name="sim_mode",
            field=models.CharField(
                blank=True,
                choices=[
                    ("", "Aus"),
                    ("sim", "Simulation (interne Pulse)"),
                    ("live", "API-Live (MQTT/ESP)"),
                ],
                default="",
                max_length=16,
                verbose_name="Sim-Modus",
            ),
        ),
        migrations.AddField(
            model_name="luantiarenalane",
            name="preferred_stations",
            field=models.ManyToManyField(
                blank=True,
                help_text="IoT-Geräte, die bei „Aktive erkennen“ bevorzugt dieser Spur zugeordnet werden. Leer = beliebige freie Session.",
                related_name="luanti_preferred_arena_lanes",
                to="iot.device",
                verbose_name="Bevorzugte Stationen",
            ),
        ),
        migrations.CreateModel(
            name="LuantiArenaAssignment",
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
                    "cyclist_user_id",
                    models.CharField(
                        blank=True,
                        default="",
                        max_length=128,
                        verbose_name="Radler (user_id)",
                    ),
                ),
                (
                    "sim_rate_mps",
                    models.FloatField(default=2.0, verbose_name="Sim-Rate (m/s)"),
                ),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "device",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="luanti_arena_assignments",
                        to="iot.device",
                        verbose_name="IoT-Gerät",
                    ),
                ),
                (
                    "lane",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="assignment",
                        to="luanti.luantiarenalane",
                        verbose_name="Spur",
                    ),
                ),
                (
                    "luanti_account",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="arena_assignments",
                        to="luanti.luantiaccount",
                        verbose_name="Luanti-Account",
                    ),
                ),
                (
                    "updated_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "verbose_name": "Arena-Zuweisung",
                "verbose_name_plural": "Arena-Zuweisungen",
            },
        ),
        migrations.RunPython(grant_run_luanti_arena_sim, revoke_run_luanti_arena_sim),
    ]