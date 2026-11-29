# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    restore_database.py
# @author  Roland Rutz
# @note    This code was developed with the assistance of AI (LLMs).

#
"""
Restore MCC-Web database backups (SQLite file or PostgreSQL pg_dump).

Pair with utils/backup_database.py. Always stop application workers before restore
in production (Gunicorn/Daphne/Docker web+asgi or mcc-web.sh / mcc-docker.sh).

Usage:
    python utils/restore_database.py --backup /data/var/mcc/backups/database/db_backup_*.dump --dry-run
    python utils/restore_database.py --backup ... --yes
"""

from __future__ import annotations

import argparse
import gzip
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Literal, Optional

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from utils.backup_database import (
    create_database_backup,
    database_is_ready,
    default_backup_dir,
    get_database_path,
    get_db_vendor,
)

BackupKind = Literal["sqlite", "sqlite_gz", "postgresql_dump", "postgresql_sql_gz"]

_SQLITE_KINDS = frozenset({"sqlite", "sqlite_gz"})
_PG_KINDS = frozenset({"postgresql_dump", "postgresql_sql_gz"})


def _postgres_host_tools_available() -> bool:
    return bool(shutil.which("pg_dump") and shutil.which("pg_restore"))


def _compose_project_dir(project_dir: Path) -> Optional[Path]:
    project_dir = project_dir.resolve()
    if (project_dir / "docker-compose.yml").is_file():
        return project_dir
    return None


def _docker_compose_run_restore(
    project_dir: Path,
    backup_path: Path,
    *,
    dry_run: bool,
    safety_backup: bool,
    confirmed: bool,
) -> None:
    compose_dir = _compose_project_dir(project_dir)
    if compose_dir is None:
        raise RuntimeError("docker-compose.yml not found")

    cmd = [
        "docker",
        "compose",
        "-f",
        str(compose_dir / "docker-compose.yml"),
        "run",
        "--rm",
        "--no-deps",
        "web",
        "python",
        "utils/restore_database.py",
        "--backup",
        str(backup_path.resolve()),
    ]
    if dry_run:
        cmd.append("--dry-run")
    if confirmed:
        cmd.append("--yes")
    if not safety_backup:
        cmd.append("--skip-safety-backup")

    env = os.environ.copy()
    env["MCC_RESTORE_NO_DOCKER_FALLBACK"] = "1"

    print("\nHost pg_dump/pg_restore not found — delegating to Docker Compose:")
    print("  " + " ".join(cmd))
    result = subprocess.run(cmd, cwd=compose_dir, env=env)
    if result.returncode != 0:
        raise RuntimeError(f"Docker restore exited with code {result.returncode}")


def classify_backup_file(backup_path: Path) -> BackupKind:
    name = backup_path.name.lower()
    if name.endswith(".sqlite3.gz"):
        return "sqlite_gz"
    if name.endswith(".sqlite3"):
        return "sqlite"
    if name.endswith(".dump"):
        return "postgresql_dump"
    if name.endswith(".sql.gz"):
        return "postgresql_sql_gz"
    raise ValueError(f"Unrecognized backup file type: {backup_path.name}")


def _sqlite_sidecar_paths(backup_path: Path) -> tuple[Path, Path]:
    """WAL/SHM paths next to a SQLite backup (same naming as backup_database)."""
    if backup_path.name.endswith(".sqlite3.gz"):
        base_name = backup_path.name[: -len(".gz")]
    else:
        base_name = backup_path.name
    parent = backup_path.parent
    return parent / f"{base_name}-wal", parent / f"{base_name}-shm"


def restore_sqlite_from_backup(backup_path: Path, db_path: Path) -> None:
    """
    Replace the live SQLite database file from a backup copy.
    WAL/SHM beside the backup are applied when present; otherwise live sidecars are removed.
    """
    if not backup_path.is_file():
        raise FileNotFoundError(f"Backup not found: {backup_path}")

    db_path = db_path.resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)

    temp_path: Optional[Path] = None
    try:
        if classify_backup_file(backup_path) == "sqlite_gz":
            temp_path = Path(
                tempfile.mkstemp(prefix="mcc_restore_", suffix=".sqlite3")[1]
            )
            with gzip.open(backup_path, "rb") as f_in, open(temp_path, "wb") as f_out:
                shutil.copyfileobj(f_in, f_out)
            source = temp_path
        else:
            source = backup_path

        shutil.copy2(source, db_path)
    finally:
        if temp_path and temp_path.exists():
            temp_path.unlink(missing_ok=True)

    wal_live = Path(str(db_path) + "-wal")
    shm_live = Path(str(db_path) + "-shm")
    wal_src, shm_src = _sqlite_sidecar_paths(backup_path)

    wal_live.unlink(missing_ok=True)
    shm_live.unlink(missing_ok=True)
    if wal_src.is_file():
        shutil.copy2(wal_src, wal_live)
    if shm_src.is_file():
        shutil.copy2(shm_src, shm_live)


def _postgres_env_and_args(project_dir: Path) -> tuple[dict[str, str], dict[str, str]]:
    from utils.backup_database import _configure_django

    _configure_django(project_dir)
    from django.conf import settings

    db = settings.DATABASES["default"]
    env = os.environ.copy()
    password = db.get("PASSWORD") or ""
    if password:
        env["PGPASSWORD"] = str(password)

    conn = {
        "host": db.get("HOST") or "localhost",
        "port": str(db.get("PORT") or "5432"),
        "user": db.get("USER") or "",
        "dbname": db.get("NAME") or "",
    }
    return env, conn


def restore_postgresql_from_backup(backup_path: Path, project_dir: Path) -> None:
    """Restore PostgreSQL from custom-format .dump or plain .sql.gz."""
    if not backup_path.is_file():
        raise FileNotFoundError(f"Backup not found: {backup_path}")

    kind = classify_backup_file(backup_path)
    env, conn = _postgres_env_and_args(project_dir)

    if kind == "postgresql_dump":
        pg_restore = shutil.which("pg_restore")
        if not pg_restore:
            raise RuntimeError("pg_restore not found in PATH")

        cmd = [
            pg_restore,
            "-h",
            conn["host"],
            "-p",
            conn["port"],
            "-U",
            conn["user"],
            "--no-owner",
            "--no-acl",
            "--clean",
            "--if-exists",
            "-d",
            conn["dbname"],
            str(backup_path),
        ]
        result = subprocess.run(cmd, env=env, capture_output=True, text=True)
        # pg_restore may exit 1 with harmless warnings when dropping objects
        if result.returncode not in (0, 1):
            raise RuntimeError(result.stderr or result.stdout or "pg_restore failed")
        return

    if kind == "postgresql_sql_gz":
        psql = shutil.which("psql")
        if not psql:
            raise RuntimeError("psql not found in PATH")

        cmd = [
            psql,
            "-h",
            conn["host"],
            "-p",
            conn["port"],
            "-U",
            conn["user"],
            "-d",
            conn["dbname"],
            "-v",
            "ON_ERROR_STOP=1",
        ]
        with gzip.open(backup_path, "rb") as f_in:
            result = subprocess.run(cmd, env=env, input=f_in.read(), capture_output=True)
        if result.returncode != 0:
            err = (result.stderr or b"").decode("utf-8", errors="replace")
            raise RuntimeError(err or "psql restore failed")
        return

    raise ValueError(f"Not a PostgreSQL backup: {backup_path.name}")


def describe_restore_plan(project_dir: Path, backup_path: Path) -> str:
    vendor = get_db_vendor(project_dir)
    kind = classify_backup_file(backup_path)
    lines = [
        f"Engine: {vendor}",
        f"Backup: {backup_path}",
        f"Format: {kind}",
    ]
    if kind in _SQLITE_KINDS:
        db_path = get_database_path(project_dir)
        if db_path:
            lines.append(f"Target SQLite file: {db_path}")
    elif kind in _PG_KINDS:
        _, conn = _postgres_env_and_args(project_dir)
        lines.append(f"Target PostgreSQL database: {conn['dbname']} on {conn['host']}:{conn['port']}")
    return "\n".join(lines)


def restore_database(
    project_dir: Path,
    backup_path: Path,
    *,
    dry_run: bool = False,
    safety_backup: bool = True,
    confirmed: bool = False,
) -> None:
    project_dir = project_dir.resolve()
    backup_path = backup_path.resolve()

    if not backup_path.is_file():
        raise FileNotFoundError(f"Backup not found: {backup_path}")

    vendor = get_db_vendor(project_dir)
    kind = classify_backup_file(backup_path)

    if kind in _SQLITE_KINDS and vendor != "sqlite":
        raise RuntimeError("SQLite backup cannot be restored while DB_ENGINE=postgresql")
    if kind in _PG_KINDS and vendor != "postgresql":
        raise RuntimeError("PostgreSQL backup cannot be restored while DB_ENGINE=sqlite")

    if not database_is_ready(project_dir) and vendor == "postgresql":
        raise RuntimeError("PostgreSQL database is not reachable")

    print(describe_restore_plan(project_dir, backup_path))

    if dry_run:
        print("\nDry run — no changes made.")
        return

    if not confirmed:
        raise RuntimeError("Refusing to restore without --yes (destructive operation)")

    if (
        kind in _PG_KINDS
        and vendor == "postgresql"
        and not os.environ.get("MCC_RESTORE_NO_DOCKER_FALLBACK")
        and not _postgres_host_tools_available()
    ):
        compose_dir = _compose_project_dir(project_dir)
        if compose_dir is not None:
            _docker_compose_run_restore(
                project_dir,
                backup_path,
                dry_run=False,
                safety_backup=safety_backup,
                confirmed=confirmed,
            )
            return
        raise RuntimeError(
            "pg_dump/pg_restore not on PATH and no docker-compose.yml — "
            "install postgresql-client-17 or use ./scripts/mcc-docker.sh restore-db"
        )

    backup_dir = default_backup_dir(project_dir)
    if safety_backup:
        print("\nCreating safety backup of current database before restore...")
        safety = create_database_backup(project_dir, backup_dir)
        if safety:
            print(f"Safety backup: {safety}")
        else:
            print("Warning: safety backup failed; aborting.")
            raise RuntimeError(
                "Safety backup failed (pg_dump missing on host?). "
                "Use ./scripts/mcc-docker.sh restore-db or install postgresql-client-17."
            )

    if kind in _SQLITE_KINDS:
        db_path = get_database_path(project_dir)
        if db_path is None:
            raise RuntimeError("Could not resolve SQLite database path")
        restore_sqlite_from_backup(backup_path, db_path)
        print(f"\n✓ SQLite database restored from {backup_path.name}")
        return

    restore_postgresql_from_backup(backup_path, project_dir)
    print(f"\n✓ PostgreSQL database restored from {backup_path.name}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Restore MCC-Web database from backup")
    parser.add_argument("--project-dir", type=str, default=".", help="Project root directory")
    parser.add_argument("--backup", type=str, required=True, help="Path to backup file")
    parser.add_argument("--dry-run", action="store_true", help="Show plan only")
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Confirm destructive restore (required unless --dry-run)",
    )
    parser.add_argument(
        "--skip-safety-backup",
        action="store_true",
        help="Do not create a backup of the current DB before restore",
    )

    args = parser.parse_args()
    project_dir = (
        Path(args.project_dir).resolve()
        if args.project_dir != "."
        else Path(__file__).parent.parent.resolve()
    )
    backup_path = Path(args.backup)

    try:
        restore_database(
            project_dir,
            backup_path,
            dry_run=args.dry_run,
            safety_backup=not args.skip_safety_backup,
            confirmed=args.yes,
        )
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())