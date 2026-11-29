# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

from utils.backup_database import create_sqlite_backup
from utils.restore_database import (
    classify_backup_file,
    describe_restore_plan,
    restore_database,
    restore_sqlite_from_backup,
)


def test_classify_backup_file():
    assert classify_backup_file(Path("db_backup_20260101_120000.sqlite3")) == "sqlite"
    assert classify_backup_file(Path("db_backup_20260101_120000.sqlite3.gz")) == "sqlite_gz"
    assert classify_backup_file(Path("db_backup_20260101_120000.dump")) == "postgresql_dump"
    assert classify_backup_file(Path("db_backup_20260101_120000.sql.gz")) == "postgresql_sql_gz"


def test_sqlite_backup_restore_roundtrip(tmp_path: Path):
    db_path = tmp_path / "db" / "db.sqlite3"
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE mcc_probe (id INTEGER PRIMARY KEY, note TEXT)")
    conn.execute("INSERT INTO mcc_probe (id, note) VALUES (1, 'before-backup')")
    conn.commit()
    conn.close()

    backup_dir = tmp_path / "backups" / "database"
    backup_path = create_sqlite_backup(db_path, backup_dir)
    assert backup_path is not None

    conn = sqlite3.connect(db_path)
    conn.execute("DELETE FROM mcc_probe")
    conn.execute("INSERT INTO mcc_probe (id, note) VALUES (2, 'wiped')")
    conn.commit()
    conn.close()

    restore_sqlite_from_backup(backup_path, db_path)
    conn = sqlite3.connect(db_path)
    row = conn.execute("SELECT note FROM mcc_probe WHERE id=1").fetchone()
    conn.close()
    assert row is not None
    assert row[0] == "before-backup"


@pytest.mark.django_db
def test_restore_dry_run_sqlite(tmp_path, settings, monkeypatch):
    monkeypatch.setenv("DB_ENGINE", "sqlite")
    settings.BASE_DIR = tmp_path
    settings.DATA_DIR = tmp_path / "data"
    settings.DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": tmp_path / "data" / "db" / "db.sqlite3",
        }
    }
    db_path = settings.DATA_DIR / "db" / "db.sqlite3"
    db_path.parent.mkdir(parents=True)
    sqlite3.connect(db_path).close()

    backup_dir = settings.DATA_DIR / "backups" / "database"
    backup_dir.mkdir(parents=True)
    backup = backup_dir / "db_backup_20260101_120000.sqlite3"
    backup.write_bytes(b"sqlite-placeholder")

    project_dir = Path(__file__).resolve().parents[2]
    monkeypatch.setattr("utils.restore_database.get_db_vendor", lambda _p: "sqlite")
    monkeypatch.setattr("utils.restore_database.database_is_ready", lambda _p: True)
    monkeypatch.setattr("utils.restore_database.get_database_path", lambda _p: db_path)

    plan = describe_restore_plan(project_dir, backup)
    assert "sqlite" in plan.lower()

    restore_database(
        project_dir,
        backup,
        dry_run=True,
        safety_backup=False,
        confirmed=False,
    )


def _postgres_reachable() -> bool:
    try:
        import django
        from django.conf import settings
        from django.db import connection

        if connection.vendor != "postgresql":
            return False
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        return True
    except Exception:
        return False


@pytest.mark.django_db
@pytest.mark.skipif(os.environ.get("DB_ENGINE", "sqlite") != "postgresql", reason="needs PostgreSQL")
def test_postgresql_dump_restore_roundtrip(settings):
    if not shutil_which("pg_dump") or not shutil_which("pg_restore"):
        pytest.skip("pg_dump/pg_restore not in PATH")
    if not _postgres_reachable():
        pytest.skip("PostgreSQL not reachable")

    from django.conf import settings as dj_settings

    db = dj_settings.DATABASES["default"]
    env = os.environ.copy()
    if db.get("PASSWORD"):
        env["PGPASSWORD"] = str(db["PASSWORD"])

    stamp = "restore_test"
    scratch_db = f"{db['NAME']}_{stamp}"
    host = db.get("HOST") or "localhost"
    port = str(db.get("PORT") or "5432")
    user = db.get("USER") or ""
    createdb = shutil_which("createdb")
    dropdb = shutil_which("dropdb")
    if not createdb or not dropdb:
        pytest.skip("createdb/dropdb not in PATH")

    subprocess.run(
        [createdb, "-h", host, "-p", port, "-U", user, scratch_db],
        env=env,
        capture_output=True,
        check=False,
    )

    backup_dir = Path(dj_settings.DATA_DIR) / "backups" / "database"
    backup_dir.mkdir(parents=True, exist_ok=True)
    dump_path = backup_dir / f"db_backup_{stamp}_pytest.dump"
    dump_cmd = [
        shutil_which("pg_dump"),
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
        str(dump_path),
        db["NAME"],
    ]
    assert subprocess.run(dump_cmd, env=env).returncode == 0

    try:
        restore_cmd = [
            shutil_which("pg_restore"),
            "-h",
            host,
            "-p",
            port,
            "-U",
            user,
            "--no-owner",
            "--no-acl",
            "--clean",
            "--if-exists",
            "-d",
            scratch_db,
            str(dump_path),
        ]
        restore_rc = subprocess.run(restore_cmd, env=env, capture_output=True, text=True)
        assert restore_rc.returncode in (0, 1), restore_rc.stderr or restore_rc.stdout

        check = subprocess.run(
            [
                shutil_which("psql"),
                "-h",
                host,
                "-p",
                port,
                "-U",
                user,
                "-d",
                scratch_db,
                "-tAc",
                "SELECT count(*) FROM information_schema.tables WHERE table_schema='public'",
            ],
            env=env,
            capture_output=True,
            text=True,
        )
        assert check.returncode == 0
        assert int(check.stdout.strip()) > 20
    finally:
        subprocess.run(
            [dropdb, "-h", host, "-p", port, "-U", user, "--if-exists", scratch_db],
            env=env,
            capture_output=True,
        )
        dump_path.unlink(missing_ok=True)


def shutil_which(name: str) -> str | None:
    from shutil import which

    return which(name)