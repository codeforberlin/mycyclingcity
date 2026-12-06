# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("luanti", "0035_luanti_registered_item_place_dig"),
    ]

    operations = [
        migrations.CreateModel(
            name="LuantiGameMod",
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
                    "technical_name",
                    models.CharField(db_index=True, max_length=80, unique=True),
                ),
                ("title", models.CharField(blank=True, max_length=200)),
                ("short_description", models.TextField(blank=True)),
                (
                    "source",
                    models.CharField(
                        choices=[
                            ("contentdb", "ContentDB"),
                            ("manifest", "Manifest"),
                            ("mtg_bundle", "Minetest Game"),
                            ("git_bundle", "Git-Bundle"),
                            ("mcc_deploy", "MCC Deploy"),
                            ("unknown", "Unbekannt"),
                        ],
                        default="unknown",
                        max_length=32,
                    ),
                ),
                ("contentdb_author", models.CharField(blank=True, max_length=80)),
                ("contentdb_name", models.CharField(blank=True, max_length=80)),
                (
                    "contentdb_release",
                    models.PositiveIntegerField(blank=True, null=True),
                ),
                ("pin_commit", models.CharField(blank=True, max_length=64)),
                ("install_path", models.CharField(blank=True, max_length=512)),
                ("installed_at", models.DateTimeField(blank=True, null=True)),
                (
                    "enabled_in_world",
                    models.BooleanField(blank=True, null=True),
                ),
                ("update_available", models.BooleanField(default=False)),
                (
                    "latest_release_id",
                    models.PositiveIntegerField(blank=True, null=True),
                ),
                ("last_check_at", models.DateTimeField(blank=True, null=True)),
                ("is_orphaned", models.BooleanField(default=False)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "installed_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="installed_luanti_game_mods",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "verbose_name": "Spiel-Mod",
                "verbose_name_plural": "Spiel-Mods",
                "ordering": ["technical_name"],
                "permissions": [
                    (
                        "manage_luanti_game_mods",
                        "Spiel-Mods verwalten (ContentDB)",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="LuantiGameModInstallLog",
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
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "action",
                    models.CharField(
                        choices=[
                            ("install", "Install"),
                            ("update_check", "Update-Prüfung"),
                            ("sync", "Inventar-Sync"),
                            ("restart", "Server-Neustart"),
                        ],
                        max_length=32,
                    ),
                ),
                ("technical_name", models.CharField(blank=True, max_length=80)),
                ("contentdb_author", models.CharField(blank=True, max_length=80)),
                ("contentdb_name", models.CharField(blank=True, max_length=80)),
                (
                    "contentdb_release",
                    models.PositiveIntegerField(blank=True, null=True),
                ),
                ("success", models.BooleanField(default=True)),
                ("message", models.TextField(blank=True)),
                (
                    "user",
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
                "verbose_name": "Spiel-Mod Install-Log",
                "verbose_name_plural": "Spiel-Mod Install-Logs",
                "ordering": ["-created_at"],
            },
        ),
    ]