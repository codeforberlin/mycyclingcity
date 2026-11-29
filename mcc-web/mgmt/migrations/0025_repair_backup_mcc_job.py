# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    0025_repair_backup_mcc_job.py
# @note    Ensure backup_mcc uses run_backup_mcc (conf under DATA_DIR, not /data/appl/mcc in container).


from django.db import migrations


def repair_backup_mcc_job(apps, schema_editor):
    ScheduledJob = apps.get_model("mgmt", "ScheduledJob")
    job = ScheduledJob.objects.filter(slug="backup_mcc").first()
    if job is None:
        return
    job.job_type = "management_command"
    job.command = "run_backup_mcc"
    job.arguments = ""
    job.working_directory = ""
    if not (job.cron_expression or "").strip():
        job.schedule_type = "cron"
        job.cron_expression = "0 22 * * *"
    job.save(
        update_fields=[
            "job_type",
            "command",
            "arguments",
            "working_directory",
            "schedule_type",
            "cron_expression",
        ]
    )


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("mgmt", "0024_scheduled_job_shell_conf_defaults"),
    ]

    operations = [
        migrations.RunPython(repair_backup_mcc_job, noop_reverse),
    ]