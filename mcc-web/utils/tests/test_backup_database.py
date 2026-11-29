# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from utils.backup_database import _parse_backup_mtime, rotate_backups


def test_parse_backup_mtime_variants():
    old = datetime(2026, 1, 1, 12, 0, 0)
    for name in (
        "db_backup_20260101_120000.sqlite3",
        "db_backup_20260101_120000.dump",
        "db_backup_20260101_120000.sql.gz",
        "db_backup_20260101_120000.sqlite3.gz",
    ):
        parsed = _parse_backup_mtime(Path(name))
        assert parsed == old


def test_rotate_backups_deletes_old_files(tmp_path: Path):
    backup_dir = tmp_path / "database"
    backup_dir.mkdir()
    old_stamp = (datetime.now() - timedelta(days=30)).strftime("%Y%m%d_%H%M%S")
    recent_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    old_dump = backup_dir / f"db_backup_{old_stamp}.dump"
    recent_sql = backup_dir / f"db_backup_{recent_stamp}.sql.gz"
    old_dump.write_bytes(b"x")
    recent_sql.write_bytes(b"y")

    deleted = rotate_backups(backup_dir, keep_days=7)
    assert deleted == 1
    assert not old_dump.exists()
    assert recent_sql.exists()