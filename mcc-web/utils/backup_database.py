# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    backup_database.py
# @author  Roland Rutz
# @note    This code was developed with the assistance of AI (LLMs).

#
"""
Database backup for MCC-Web (SQLite file copy or PostgreSQL pg_dump).

Backups are written under DATA_DIR/backups/database/ by default.

Usage:
    python utils/backup_database.py
    python utils/backup_database.py --keep-days 7
    python utils/backup_database.py --compress
"""

from __future__ import annotations

import argparse
import gzip
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

_BACKUP_TIMESTAMP_PARTS = 3  # db_backup_YYYYMMDD_HHMMSS


def _log_status(message: str) -> None:
    """Human-readable status (stderr) so --print-path keeps stdout path-only."""
    print(message, file=sys.stderr)


def _configure_django(project_dir: Path) -> None:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    project_dir = project_dir.resolve()
    if str(project_dir) not in sys.path:
        sys.path.insert(0, str(project_dir))
    import django

    django.setup()


def get_db_vendor(project_dir: Path) -> str:
    _configure_django(project_dir)
    from django.db import connection

    return connection.vendor


def database_is_ready(project_dir: Path) -> bool:
    """True when SQLite file exists or PostgreSQL answers SELECT 1."""
    _configure_django(project_dir)
    from django.conf import settings
    from django.db import connection

    vendor = connection.vendor
    if vendor == "sqlite":
        db_path = Path(settings.DATABASES["default"]["NAME"])
        return db_path.is_file()
    if vendor == "postgresql":
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
            return True
        except Exception:
            return False
    return False


def get_database_path(project_dir: Path) -> Optional[Path]:
    """
    SQLite database file path, or None when using a server-backed engine.
    """
    _configure_django(project_dir)
    from django.conf import settings
    from django.db import connection

    if connection.vendor != "sqlite":
        return None
    db_path = Path(settings.DATABASES["default"]["NAME"])
    return db_path if db_path.is_file() else None


def default_backup_dir(project_dir: Path) -> Path:
    mcc_data = os.environ.get("MCC_DATA_DIR")
    if mcc_data:
        return Path(mcc_data) / "backups" / "database"
    if "/data/appl/mcc" in str(project_dir) or os.environ.get("MCC_ENV") == "production":
        return Path("/data/var/mcc/backups/database")
    try:
        _configure_django(project_dir)
        from django.conf import settings

        return Path(settings.DATA_DIR) / "backups" / "database"
    except Exception:
        pass
    return project_dir / "data" / "backups" / "database"


def _backup_timestamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _parse_backup_mtime(path: Path) -> Optional[datetime]:
    """Extract timestamp from db_backup_YYYYMMDD_HHMMSS.* filenames."""
    stem = path.name
    for suffix in (".sqlite3.gz", ".sql.gz", ".sqlite3", ".dump"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    parts = stem.split("_")
    if len(parts) < _BACKUP_TIMESTAMP_PARTS + 1:
        return None
    date_str = parts[2]
    time_str = parts[3] if len(parts) > 3 else "000000"
    try:
        return datetime.strptime(f"{date_str}_{time_str}", "%Y%m%d_%H%M%S")
    except ValueError:
        return None


def create_sqlite_backup(
    db_path: Path,
    backup_dir: Path,
    *,
    compress: bool = False,
) -> Optional[Path]:
    if not db_path.exists():
        _log_status(f"Error: Database file not found: {db_path}")
        return None

    backup_dir.mkdir(parents=True, exist_ok=True)
    timestamp = _backup_timestamp()
    backup_filename = f"db_backup_{timestamp}.sqlite3"
    backup_path = backup_dir / backup_filename

    try:
        shutil.copy2(db_path, backup_path)
        wal_path = Path(str(db_path) + "-wal")
        shm_path = Path(str(db_path) + "-shm")
        if wal_path.exists():
            shutil.copy2(wal_path, backup_dir / f"{backup_filename}-wal")
        if shm_path.exists():
            shutil.copy2(shm_path, backup_dir / f"{backup_filename}-shm")

        if compress:
            compressed_path = backup_path.with_suffix(".sqlite3.gz")
            with open(backup_path, "rb") as f_in, gzip.open(compressed_path, "wb") as f_out:
                shutil.copyfileobj(f_in, f_out)
            backup_path.unlink()
            backup_path = compressed_path

        size_mb = backup_path.stat().st_size / (1024 * 1024)
        _log_status(f"✓ Backup created: {backup_path} ({size_mb:.2f} MB)")
        return backup_path
    except OSError as exc:
        _log_status(f"✗ Error creating backup: {exc}")
        return None


def create_postgresql_backup(
    backup_dir: Path,
    *,
    compress: bool = False,
    project_dir: Optional[Path] = None,
) -> Optional[Path]:
    if project_dir is not None:
        _configure_django(project_dir)
    else:
        import django
        from django.conf import settings as dj_settings

        if not dj_settings.configured:
            raise RuntimeError("Django is not configured")

    from django.conf import settings
    from django.db import connection

    if connection.vendor != "postgresql":
        _log_status("Error: create_postgresql_backup requires PostgreSQL")
        return None

    pg_dump = shutil.which("pg_dump")
    if not pg_dump:
        _log_status("Error: pg_dump not found in PATH")
        return None

    db = settings.DATABASES["default"]
    backup_dir.mkdir(parents=True, exist_ok=True)
    timestamp = _backup_timestamp()

    env = os.environ.copy()
    password = db.get("PASSWORD") or ""
    if password:
        env["PGPASSWORD"] = str(password)

    host = db.get("HOST") or "localhost"
    port = str(db.get("PORT") or "5432")
    user = db.get("USER") or ""
    db_name = db.get("NAME") or ""

    try:
        if compress:
            backup_path = backup_dir / f"db_backup_{timestamp}.sql.gz"
            plain_sql = backup_dir / f"db_backup_{timestamp}.sql"
            cmd = [
                pg_dump,
                "-h",
                host,
                "-p",
                port,
                "-U",
                user,
                "--no-owner",
                "--no-acl",
                "-f",
                str(plain_sql),
                db_name,
            ]
            result = subprocess.run(cmd, env=env, capture_output=True, text=True)
            if result.returncode != 0:
                msg = (result.stderr or result.stdout or "").strip() or "pg_dump failed"
                _log_status(f"✗ pg_dump failed: {msg}")
                raise RuntimeError(msg)
            with open(plain_sql, "rb") as f_in, gzip.open(backup_path, "wb") as f_out:
                shutil.copyfileobj(f_in, f_out)
            plain_sql.unlink(missing_ok=True)
        else:
            backup_path = backup_dir / f"db_backup_{timestamp}.dump"
            cmd = [
                pg_dump,
                "-h",
                host,
                "-p",
                port,
                "-U",
                user,
                "--no-owner",
                "--no-acl",
                "-Fc",
                "-f",
                str(backup_path),
                db_name,
            ]
            result = subprocess.run(cmd, env=env, capture_output=True, text=True)
            if result.returncode != 0:
                msg = (result.stderr or result.stdout or "").strip() or "pg_dump failed"
                _log_status(f"✗ pg_dump failed: {msg}")
                raise RuntimeError(msg)

        size_mb = backup_path.stat().st_size / (1024 * 1024)
        _log_status(f"✓ PostgreSQL backup created: {backup_path} ({size_mb:.2f} MB)")
        return backup_path
    except OSError as exc:
        _log_status(f"✗ Error creating PostgreSQL backup: {exc}")
        return None


def create_backup(
    db_path: Optional[Path],
    backup_dir: Path,
    compress: bool = False,
    *,
    project_dir: Optional[Path] = None,
) -> Optional[Path]:
    """
    Create a database backup (dispatches by engine).

    For PostgreSQL, db_path is ignored; pass project_dir or ensure Django is configured.
    """
    if project_dir is not None:
        vendor = get_db_vendor(project_dir)
    else:
        from django.db import connection

        vendor = connection.vendor

    if vendor == "postgresql":
        return create_postgresql_backup(backup_dir, compress=compress, project_dir=project_dir)
    if db_path is None:
        if project_dir is not None:
            db_path = get_database_path(project_dir)
        if db_path is None:
            _log_status("Error: Could not determine SQLite database path")
            return None
    return create_sqlite_backup(db_path, backup_dir, compress=compress)


def create_database_backup(
    project_dir: Path,
    backup_dir: Path,
    *,
    compress: bool = False,
) -> Optional[Path]:
    """Convenience wrapper used by deploy and Admin."""
    vendor = get_db_vendor(project_dir)
    if vendor == "postgresql":
        if not database_is_ready(project_dir):
            _log_status("Error: PostgreSQL database is not reachable")
            raise RuntimeError("PostgreSQL database is not reachable")
        return create_postgresql_backup(backup_dir, compress=compress, project_dir=project_dir)
    db_path = get_database_path(project_dir)
    if db_path is None:
        _log_status("Error: SQLite database file not found")
        return None
    return create_sqlite_backup(db_path, backup_dir, compress=compress)


def rotate_backups(backup_dir: Path, keep_days: int = 7) -> int:
    """Delete database backups older than keep_days."""
    if not backup_dir.exists():
        return 0

    cutoff_date = datetime.now() - timedelta(days=keep_days)
    deleted_count = 0
    patterns = (
        "db_backup_*.sqlite3",
        "db_backup_*.sqlite3.gz",
        "db_backup_*.dump",
        "db_backup_*.sql.gz",
        "db_backup_*.db",
        "db_backup_*.db.gz",
    )

    seen: set[str] = set()
    for pattern in patterns:
        for backup_file in backup_dir.glob(pattern):
            if backup_file.name in seen:
                continue
            seen.add(backup_file.name)
            file_date = _parse_backup_mtime(backup_file)
            if file_date is None:
                continue
            if file_date < cutoff_date:
                try:
                    backup_file.unlink()
                    if backup_file.suffix == ".sqlite3":
                        for ext in ("-wal", "-shm"):
                            side = backup_dir / f"{backup_file.name}{ext}"
                            if side.exists():
                                side.unlink()
                    deleted_count += 1
                    _log_status(f"  Deleted old backup: {backup_file.name}")
                except OSError as exc:
                    _log_status(f"  Warning: Could not delete {backup_file.name}: {exc}")

    return deleted_count


def main() -> int:
    parser = argparse.ArgumentParser(description="Create database backup for MCC-Web")
    parser.add_argument("--project-dir", type=str, default=".", help="Project root directory")
    parser.add_argument("--backup-dir", type=str, default=None, help="Backup directory")
    parser.add_argument("--compress", action="store_true", help="Compress backup (gzip)")
    parser.add_argument("--keep-days", type=int, default=7, help="Keep backups for N days")
    parser.add_argument("--rotate-only", action="store_true", help="Only rotate, do not create")
    parser.add_argument(
        "--print-path",
        action="store_true",
        help="Print backup file path only (for shell scripts)",
    )

    args = parser.parse_args()
    project_dir = Path(args.project_dir).resolve() if args.project_dir != "." else Path(__file__).parent.parent.resolve()
    backup_dir = Path(args.backup_dir) if args.backup_dir else default_backup_dir(project_dir)

    if not args.print_path:
        print("MCC-Web Database Backup")
        print("=" * 50)
        vendor = get_db_vendor(project_dir)
        print(f"Engine: {vendor}")
        print(f"Backup directory: {backup_dir}")

    backup_path: Optional[Path] = None
    if not args.rotate_only:
        try:
            backup_path = create_database_backup(project_dir, backup_dir, compress=args.compress)
        except RuntimeError as exc:
            _log_status(str(exc))
            return 1
        if not backup_path:
            return 1
        if args.print_path:
            print(backup_path.resolve())
            if args.keep_days > 0:
                rotate_backups(backup_dir, keep_days=args.keep_days)
            return 0

    if args.keep_days > 0 and not args.print_path:
        print(f"\nRotating backups (keeping {args.keep_days} days)...")
        deleted = rotate_backups(backup_dir, keep_days=args.keep_days)
        print(f"Deleted {deleted} old backup(s)")
        print("\n✓ Backup operation completed")
    elif args.rotate_only and not args.print_path:
        deleted = rotate_backups(backup_dir, keep_days=args.keep_days)
        print(f"Deleted {deleted} old backup(s)")

    return 0


if __name__ == "__main__":
    sys.exit(main())