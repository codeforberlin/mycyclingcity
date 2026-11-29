# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.db import migrations

DEFAULT_ARGS = {
    "backup_luanti": "scripts/backup_luanti_world.conf",
    "backup_minecraft": "scripts/backup_minecraft_world.conf",
}


def fill_missing_shell_conf_args(apps, schema_editor):
    ScheduledJob = apps.get_model("mgmt", "ScheduledJob")
    for slug, arguments in DEFAULT_ARGS.items():
        ScheduledJob.objects.filter(
            slug=slug, job_type="shell", arguments=""
        ).update(arguments=arguments)


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("mgmt", "0023_scheduled_job_paths_version_agnostic"),
    ]

    operations = [
        migrations.RunPython(fill_missing_shell_conf_args, noop_reverse),
    ]