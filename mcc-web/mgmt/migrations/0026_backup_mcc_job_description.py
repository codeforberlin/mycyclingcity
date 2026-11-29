# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.db import migrations

DESC = (
    "Lokales DB-Backup im Web-Container (run_backup_mcc → backup_mcc.sh --local-only). "
    "SSH/rsync: Host-Cron mccweb mit backup_mcc.sh --remote-only."
)


def update_description(apps, schema_editor):
    ScheduledJob = apps.get_model("mgmt", "ScheduledJob")
    ScheduledJob.objects.filter(slug="backup_mcc").update(description=DESC)


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("mgmt", "0025_repair_backup_mcc_job"),
    ]

    operations = [
        migrations.RunPython(update_description, noop_reverse),
    ]