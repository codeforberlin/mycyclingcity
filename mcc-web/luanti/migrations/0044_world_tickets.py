# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.core.validators import MinValueValidator
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("luanti", "0043_luantisession_motion_player_drive"),
    ]

    operations = [
        migrations.AddField(
            model_name="luantiintegrationconfig",
            name="world_ticket_enabled",
            field=models.BooleanField(
                default=True,
                help_text=(
                    "Zeigt den Ticket-Zähler auf den Session-Kacheln und vergibt "
                    "MCC-Ticket-Items beim Freischalten (Meta mcc_ticket)."
                ),
                verbose_name="MCC-Welt-Tickets aktiv",
            ),
        ),
        migrations.AddField(
            model_name="luantiintegrationconfig",
            name="world_ticket_velos",
            field=models.PositiveIntegerField(
                default=100,
                help_text=(
                    "Preis eines Tickets. Wenn eine Session-Wallet auflösbar ist, "
                    "wird Anzahl × dieser Betrag vom Wallet abgezogen."
                ),
                validators=[MinValueValidator(1)],
                verbose_name="Velos pro MCC-Ticket",
            ),
        ),
        migrations.AddField(
            model_name="luantiintegrationconfig",
            name="world_ticket_max",
            field=models.PositiveIntegerField(
                default=10,
                help_text="Obergrenze für den Ticket-Zähler auf den Session-Kacheln.",
                validators=[MinValueValidator(1)],
                verbose_name="Max. Tickets pro Freigabe",
            ),
        ),
        migrations.AddField(
            model_name="luantisession",
            name="world_ticket_count",
            field=models.PositiveSmallIntegerField(
                db_default=0,
                default=0,
                help_text=(
                    "Anzahl MCC-Tickets (Meta mcc_ticket), die beim ersten Join "
                    "nach Freigabe ins Inventar gelegt werden."
                ),
                verbose_name="MCC-Welt-Tickets",
            ),
        ),
        migrations.AddField(
            model_name="luantisession",
            name="world_tickets_granted",
            field=models.BooleanField(
                db_default=False,
                default=False,
                help_text="True, sobald die Tickets einmal ins Inventar gemergt wurden.",
                verbose_name="MCC-Tickets vergeben",
            ),
        ),
    ]
