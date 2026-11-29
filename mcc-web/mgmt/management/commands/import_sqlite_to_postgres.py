# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    import_sqlite_to_postgres.py
# @author  Roland Rutz
# @note    This code was developed with the assistance of AI (LLMs).

"""
Import the production SQLite database into PostgreSQL (one-time cutover).

Automatic fixes:
- Remap legacy auth permissions (api event models → eventboard)
- Recreate historical content types for django_admin_log rows
- Append django_session rows from SQLite (not included in dumpdata)
- Defer PostgreSQL foreign keys and mute model signals during loaddata

Typical production run (Gunicorn stopped first):

    cd /data/appl/mcc/mcc-web
    source /data/appl/mcc/venv/bin/activate
    export DB_ENGINE=postgresql
    python manage.py import_sqlite_to_postgres --confirm

Prepare only (fixture export; no PostgreSQL load). If psycopg is not installed yet,
use DB_ENGINE=sqlite for this step only:

    DB_ENGINE=sqlite python manage.py import_sqlite_to_postgres --prepare-only
"""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from mgmt.services.sqlite_postgres_migration import (
    MigrationVerificationError,
    backup_sqlite,
    default_fixture_dir,
    default_sqlite_path,
    run_full_import,
)


class Command(BaseCommand):
    help = (
        "One-time import of MCC data from SQLite into PostgreSQL with automatic "
        "legacy fixes (permissions, admin log content types, sessions)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--sqlite-path",
            type=Path,
            default=None,
            help="Source SQLite file (default: DATA_DIR/db/db.sqlite3)",
        )
        parser.add_argument(
            "--fixture-path",
            type=Path,
            default=None,
            help="JSON fixture for loaddata (default: DATA_DIR/backups/migration/mcc-import.json)",
        )
        parser.add_argument(
            "--source-fixture",
            type=Path,
            default=None,
            help="Use an existing dumpdata JSON instead of running dumpdata again",
        )
        parser.add_argument(
            "--prepare-only",
            action="store_true",
            help="Only export SQLite, apply fixes, and write the fixture (no PostgreSQL load)",
        )
        parser.add_argument(
            "--load-only",
            action="store_true",
            help="Skip export; load --fixture-path into a freshly migrated PostgreSQL schema",
        )
        parser.add_argument(
            "--skip-sqlite-backup",
            action="store_true",
            help="Do not copy the SQLite file before import (not recommended)",
        )
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Required for import: drops the public PostgreSQL schema and reloads all data",
        )
        parser.add_argument(
            "--skip-verify",
            action="store_true",
            help="Skip row-count and semantic verification after loaddata",
        )

    def handle(self, *args, **options):
        sqlite_path = options["sqlite_path"] or default_sqlite_path()
        fixture_dir = default_fixture_dir()
        fixture_path = options["fixture_path"] or (fixture_dir / "mcc-import.json")

        if options["prepare_only"] and options["load_only"]:
            raise CommandError("--prepare-only and --load-only are mutually exclusive")

        destructive = not options["prepare_only"]
        if destructive and not options["confirm"]:
            raise CommandError(
                "Refusing to import without --confirm. "
                "This drops schema public on PostgreSQL and replaces all data."
            )

        if not sqlite_path.is_file():
            raise CommandError(f"SQLite database not found: {sqlite_path}")

        if destructive and not options["skip_sqlite_backup"]:
            backup_path = backup_sqlite(sqlite_path, fixture_dir)
            self.stdout.write(self.style.SUCCESS(f"SQLite backup: {backup_path}"))

        self.stdout.write(f"SQLite source: {sqlite_path}")
        self.stdout.write(f"Fixture file: {fixture_path}")

        try:
            result = run_full_import(
                sqlite_path,
                fixture_path,
                load_only=options["load_only"],
                prepare_only=options["prepare_only"],
                source_fixture=options["source_fixture"],
                skip_verify=options["skip_verify"],
            )
        except MigrationVerificationError as exc:
            raise CommandError(
                f"{exc}\n"
                "If loaddata already finished, the PostgreSQL data may still be usable — "
                "try ./scripts/mcc-docker.sh start before re-running --confirm "
                "(that would drop public and reload)."
            ) from exc

        stats = result.get("prepare_stats", {})
        self.stdout.write(
            f"Fixture objects: {stats.get('fixture_objects', 'n/a')} "
            f"(permission lists fixed: {stats.get('permission_lists_rewritten', 0)}, "
            f"sessions appended: {stats.get('sessions_appended', 0)})"
        )

        if options["prepare_only"]:
            self.stdout.write(
                self.style.SUCCESS(
                    "Prepare complete. Review the fixture, stop Gunicorn, then run with --confirm."
                )
            )
            return

        if options["skip_verify"]:
            self.stdout.write(self.style.WARNING("Verification skipped (--skip-verify)"))
        else:
            verify = result.get("verify", {})
            self.stdout.write(
                self.style.SUCCESS(
                    f"Verification OK ({verify.get('tables_checked', 0)} tables, "
                    f"admin semantic checks passed)."
                )
            )

        self.stdout.write(
            self.style.SUCCESS(
                "Import complete. Restart Gunicorn/Daphne "
                "(e.g. /data/appl/mcc/mcc-web/scripts/mcc-web.sh restart)."
            )
        )