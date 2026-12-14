# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("luanti", "0037_luanti_game_mod_dependencies"),
    ]

    operations = [
        migrations.AddField(
            model_name="luantiintegrationconfig",
            name="websocket_listener_enabled",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "Wenn aktiv, akzeptiert Daphne Verbindungen auf ws/luanti/events "
                    "(zusätzlich zu MCC_LUANTI_WS_ENABLED). Über Luanti Control schaltbar."
                ),
                verbose_name="WebSocket-Listener aktiv",
            ),
        ),
    ]