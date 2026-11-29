# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    run_backup_mcc.py
# @author  Roland Rutz
# @note    This code was developed with the assistance of AI (LLMs).

"""
Export MccBackupConfig to conf file and run scripts/backup_mcc.sh.

Usage:
    python manage.py run_backup_mcc
    python manage.py run_backup_mcc --dry-write-conf
"""

import os
import subprocess
import sys
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from mgmt.services.backup_config import (
    get_backup_script_path,
    write_backup_conf,
)


def _tail(text: str, max_chars: int = 4000) -> str:
    text = (text or "").strip()
    if len(text) <= max_chars:
        return text
    return "…\n" + text[-max_chars:]


class Command(BaseCommand):
    help = "Write MCC backup conf from Admin settings and run backup_mcc.sh"

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-write-conf",
            action="store_true",
            help="Only write the conf file; do not run the shell script",
        )
        parser.add_argument(
            "--local-only",
            action="store_true",
            help="Only create local DB archives (default in Docker web container)",
        )
        parser.add_argument(
            "--remote-only",
            action="store_true",
            help="Only SSH/rsync (intended for host cron as mccweb, not in container)",
        )

    def handle(self, *args, **options):
        conf_path = write_backup_conf()
        self.stdout.write(f"Wrote backup conf: {conf_path}")

        if options["dry_write_conf"]:
            return

        script = get_backup_script_path()
        if not script.is_file():
            raise CommandError(f"Backup script not found: {script}")
        if not os.access(script, os.X_OK):
            raise CommandError(f"Backup script is not executable: {script}")

        in_container = Path("/.dockerenv").is_file()
        local_only = options["local_only"] or (
            not options["remote_only"]
            and getattr(settings, "MCC_BACKUP_CONTAINER_LOCAL_ONLY", True)
            and in_container
        )
        remote_only = options["remote_only"]
        if local_only and remote_only:
            raise CommandError("Use either --local-only or --remote-only, not both")

        cmd = [str(script)]
        if local_only:
            cmd.append("--local-only")
        elif remote_only:
            cmd.append("--remote-only")
        cmd.append(str(conf_path))
        self.stdout.write(f"Running: {' '.join(cmd)}")
        env = os.environ.copy()
        env["MCC_PYTHON"] = sys.executable
        env["MCC_WEB_DIR"] = str(settings.BASE_DIR)
        env.setdefault("MCC_DATA_DIR", str(settings.DATA_DIR))
        if local_only:
            env["MCC_BACKUP_LOCAL_ONLY"] = "1"
        completed = subprocess.run(
            cmd,
            check=False,
            env=env,
            capture_output=True,
            text=True,
        )
        if completed.stdout:
            self.stdout.write(completed.stdout.rstrip())
        if completed.stderr:
            self.stderr.write(completed.stderr.rstrip())
        if completed.returncode != 0:
            raise CommandError(
                f"backup_mcc.sh failed with exit code {completed.returncode}\n"
                + _tail(completed.stderr or completed.stdout)
            )
