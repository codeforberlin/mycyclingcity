# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Shell scheduled jobs must not pin mcc-web-1.x.y paths (breaks on version bump).

import re

from django.db import migrations

_VERSIONED_MCC_WEB = re.compile(
    r"^/data/appl/mcc/mcc-web-\d+\.\d+\.\d+(?P<rest>/.*)?$"
)


def _normalize_shell_job(job) -> bool:
    changed = False
    wd = (job.working_directory or "").strip()
    if wd and _VERSIONED_MCC_WEB.match(wd):
        job.working_directory = ""
        changed = True

    args = (job.arguments or "").strip()
    m = _VERSIONED_MCC_WEB.match(args)
    if m:
        rest = (m.group("rest") or "").lstrip("/")
        if rest.startswith("scripts/"):
            job.arguments = rest
            changed = True
    return changed


def fix_versioned_scheduled_job_paths(apps, schema_editor):
    ScheduledJob = apps.get_model("mgmt", "ScheduledJob")
    default_conf_args = {
        "backup_luanti": "scripts/backup_luanti_world.conf",
        "backup_minecraft": "scripts/backup_minecraft_world.conf",
    }
    shell_jobs = ScheduledJob.objects.filter(job_type="shell")
    for job in shell_jobs:
        changed = _normalize_shell_job(job)
        expected = default_conf_args.get(job.slug)
        if expected and not (job.arguments or "").strip():
            job.arguments = expected
            changed = True
        if changed:
            job.save(update_fields=["working_directory", "arguments"])


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("mgmt", "0022_seed_backup_luanti_job"),
    ]

    operations = [
        migrations.RunPython(fix_versioned_scheduled_job_paths, noop_reverse),
    ]