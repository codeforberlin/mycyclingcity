# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    sqlite_postgres_migration.py
# @author  Roland Rutz
# @note    This code was developed with the assistance of AI (LLMs).

"""
One-time SQLite → PostgreSQL data import for MCC.

Handles legacy fixture issues (renamed models, removed content types, sessions)
so operators can run a single management command on production without manual fixes.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.db import connection
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_delete, pre_save

# Models removed from Django state but still referenced in SQLite dumps / admin log.
# api → eventboard table renames (migration 0012); SQLite dumps still use api.* in permissions.
PERMISSION_MODEL_REMAP: dict[tuple[str, str], tuple[str, str]] = {
    ("api", "event"): ("eventboard", "event"),
    ("api", "eventhistory"): ("eventboard", "eventhistory"),
    ("api", "groupeventstatus"): ("eventboard", "groupeventstatus"),
    ("api", "leafgroupeventcontribution"): ("eventboard", "leafgroupeventcontribution"),
}

HISTORICAL_CONTENT_TYPES: tuple[tuple[str, str], ...] = (
    ("api", "event"),
    ("api", "eventhistory"),
    ("api", "groupeventstatus"),
    ("api", "leafgroupeventcontribution"),
    ("mgmt", "applicationlog"),
    ("game", "session"),
)

DUMP_EXCLUDES = ("contenttypes", "auth.permission", "sessions")

VERIFY_SKIP_TABLES = frozenset(
    {
        "django_migrations",
        "django_content_type",
        "auth_permission",
        # SQLite may list duplicate api+eventboard rows per logical perm after remap; semantics checked separately.
        "auth_group_permissions",
    }
)


class MigrationVerificationError(Exception):
  """Raised when post-import checks do not match the SQLite source."""


def default_sqlite_path() -> Path:
    return Path(settings.DATA_DIR) / "db" / "db.sqlite3"


def default_fixture_dir() -> Path:
    return Path(settings.DATA_DIR) / "backups" / "migration"


def backup_sqlite(sqlite_path: Path, backup_dir: Path | None = None) -> Path:
    backup_dir = backup_dir or default_fixture_dir()
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = backup_dir / f"sqlite_pre_postgres_{stamp}.sqlite3"
    shutil.copy2(sqlite_path, target)
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{sqlite_path}{suffix}")
        if sidecar.is_file():
            shutil.copy2(sidecar, backup_dir / f"{target.name}{suffix}")
    return target


def dump_sqlite_to_objects(sqlite_path: Path) -> list[dict[str, Any]]:
    """
    Run dumpdata in a child process with DB_ENGINE=sqlite so the export always
    reads the source file regardless of the parent's default (PostgreSQL).
    """
    manage_py = Path(settings.BASE_DIR) / "manage.py"
    env = os.environ.copy()
    env["DB_ENGINE"] = "sqlite"
    env["MCC_DATA_DIR"] = str(sqlite_path.parent.parent)

    command = [
        sys.executable,
        str(manage_py),
        "dumpdata",
        "--natural-foreign",
        "--natural-primary",
        "--indent",
        "2",
    ]
    for label in DUMP_EXCLUDES:
        command.extend(["--exclude", label])

    completed = subprocess.run(
        command,
        env=env,
        capture_output=True,
        text=True,
        cwd=str(settings.BASE_DIR),
        check=False,
    )
    if completed.returncode != 0:
        message = (completed.stderr or completed.stdout or "dumpdata failed").strip()
        raise MigrationVerificationError(message)

    payload = completed.stdout.strip()
    if not payload:
        return []
    return json.loads(payload)


def rewrite_permission_natural_keys(value: Any) -> tuple[Any, bool]:
    if not isinstance(value, list):
        return value, False
    rewritten: list[Any] = []
    seen: set[Any] = set()
    changed = False
    for item in value:
        if (
            isinstance(item, list)
            and len(item) == 3
            and all(isinstance(part, str) for part in item)
        ):
            codename, app_label, model = item
            replacement = PERMISSION_MODEL_REMAP.get((app_label, model))
            if replacement is not None:
                item = [codename, replacement[0], replacement[1]]
                changed = True
        key = tuple(item) if isinstance(item, list) else item
        if key in seen:
            changed = True
            continue
        seen.add(key)
        rewritten.append(item)
    if changed or rewritten != value:
        return rewritten, True
    return value, False


def append_sqlite_sessions(objects: list[dict[str, Any]], sqlite_path: Path) -> int:
    con = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    rows = con.execute(
        "SELECT session_key, session_data, expire_date FROM django_session"
    ).fetchall()
    for session_key, session_data, expire_date in rows:
        iso_expire = str(expire_date).replace(" ", "T")
        if not iso_expire.endswith("Z") and "+" not in iso_expire:
            iso_expire = f"{iso_expire}Z"
        objects.append(
            {
                "model": "sessions.session",
                "pk": session_key,
                "fields": {
                    "session_data": session_data,
                    "expire_date": iso_expire,
                },
            }
        )
    return len(rows)


def sanitize_fixture_permissions(objects: list[dict[str, Any]]) -> int:
    """Rewrite api→eventboard permission natural keys on auth groups/users (idempotent)."""
    rewritten = 0
    for obj in objects:
        fields = obj.get("fields", {})
        for name in ("permissions", "user_permissions"):
            if name not in fields:
                continue
            updated, changed = rewrite_permission_natural_keys(fields[name])
            if changed:
                fields[name] = updated
                rewritten += 1
    return rewritten


def clean_fixture_objects(
    objects: list[dict[str, Any]], sqlite_path: Path
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    stats = defaultdict(int)
    stats["permission_lists_rewritten"] = sanitize_fixture_permissions(objects)
    stats["sessions_appended"] = append_sqlite_sessions(objects, sqlite_path)
    stats["fixture_objects"] = len(objects)
    return objects, dict(stats)


def write_fixture(objects: list[dict[str, Any]], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(objects, handle, ensure_ascii=False)
    return path


def read_fixture(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def build_clean_fixture(
    sqlite_path: Path, fixture_path: Path, *, from_disk: Path | None = None
) -> tuple[Path, dict[str, int]]:
    if from_disk is not None:
        objects = read_fixture(from_disk)
    else:
        objects = dump_sqlite_to_objects(sqlite_path)
    objects, stats = clean_fixture_objects(objects, sqlite_path)
    write_fixture(objects, fixture_path)
    return fixture_path, stats


def assert_postgresql_target() -> None:
    if connection.vendor != "postgresql":
        raise MigrationVerificationError(
            "Active DATABASES['default'] must be PostgreSQL "
            "(set DB_ENGINE=postgresql in the environment)."
        )


def reset_public_schema() -> None:
    db_user = settings.DATABASES["default"]["USER"]
    with connection.cursor() as cursor:
        cursor.execute("DROP SCHEMA IF EXISTS public CASCADE")
        cursor.execute(f'CREATE SCHEMA public AUTHORIZATION "{db_user}"')
        cursor.execute("GRANT ALL ON SCHEMA public TO PUBLIC")
    connection.close()
    call_command("migrate", "--noinput", verbosity=1)


def ensure_historical_content_types() -> list[tuple[str, str, int, bool]]:
    created_rows = []
    for app_label, model in HISTORICAL_CONTENT_TYPES:
        content_type, created = ContentType.objects.get_or_create(
            app_label=app_label,
            model=model,
        )
        created_rows.append((app_label, model, content_type.pk, created))
    return created_rows


@contextmanager
def mute_model_signals():
    tracked = (pre_save, post_save, pre_delete, post_delete, m2m_changed)
    backup: list[tuple[Any, list[Any], Any]] = []
    for signal in tracked:
        backup.append(
            (signal, list(signal.receivers), signal.sender_receivers_cache)
        )
        signal.receivers = []
        signal.sender_receivers_cache = signal.sender_receivers_cache.__class__()
    try:
        yield
    finally:
        for signal, receivers, cache in backup:
            signal.receivers = receivers
            signal.sender_receivers_cache = cache


def _postgres_foreign_key_constraints() -> list[tuple[str, str]]:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT rel.relname, con.conname
            FROM pg_constraint con
            JOIN pg_class rel ON rel.oid = con.conrelid
            JOIN pg_namespace nsp ON nsp.oid = rel.relnamespace
            WHERE con.contype = 'f' AND nsp.nspname = 'public'
            ORDER BY rel.relname, con.conname
            """
        )
        return list(cursor.fetchall())


def _set_foreign_keys_deferred(constraints: Sequence[tuple[str, str]], deferred: bool) -> None:
    clause = "DEFERRABLE INITIALLY DEFERRED" if deferred else "NOT DEFERRABLE"
    with connection.cursor() as cursor:
        for table, name in constraints:
            cursor.execute(
                f'ALTER TABLE "{table}" ALTER CONSTRAINT "{name}" {clause}'
            )


@contextmanager
def deferred_postgres_foreign_keys():
    constraints = _postgres_foreign_key_constraints()
    if not constraints:
        yield
        return
    _set_foreign_keys_deferred(constraints, True)
    try:
        yield
    finally:
        _set_foreign_keys_deferred(constraints, False)


def load_fixture_into_postgres(fixture_path: Path) -> None:
    objects = read_fixture(fixture_path)
    sanitize_fixture_permissions(objects)
    tmp_path = fixture_path.with_name(f"{fixture_path.stem}.sanitized{fixture_path.suffix}")
    write_fixture(objects, tmp_path)
    try:
        with deferred_postgres_foreign_keys():
            with mute_model_signals():
                call_command("loaddata", str(tmp_path), verbosity=1)
    finally:
        tmp_path.unlink(missing_ok=True)


def sqlite_table_counts(sqlite_path: Path) -> dict[str, int]:
    con = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    tables = [
        row[0]
        for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    ]
    return {
        table: con.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
        for table in tables
    }


def verify_against_sqlite(sqlite_path: Path) -> dict[str, Any]:
    source_counts = sqlite_table_counts(sqlite_path)
    mismatches: list[tuple[str, int, int]] = []
    checked = 0
    tables: set[str] = set()
    for model in apps.get_models():
        tables.add(model._meta.db_table)
        for field in model._meta.many_to_many:
            if not field.auto_created or field.remote_field.through._meta.auto_created:
                tables.add(field.m2m_db_table())
    for table in sorted(tables):
        if table in VERIFY_SKIP_TABLES or table not in source_counts:
            continue
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT count(*) FROM "{table}"')
            actual = cursor.fetchone()[0]
        checked += 1
        expected = source_counts[table]
        if actual != expected:
            mismatches.append((table, expected, actual))

    semantic = verify_semantic(sqlite_path)
    report = {
        "tables_checked": checked,
        "row_mismatches": mismatches,
        "semantic": semantic,
    }
    if mismatches or not semantic.get("ok", False):
        raise MigrationVerificationError(json.dumps(report, ensure_ascii=False))
    return report


def verify_semantic(sqlite_path: Path) -> dict[str, Any]:
    con = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    User = get_user_model()

    src_users = {row[0] for row in con.execute("SELECT username FROM auth_user")}
    dst_users = set(User.objects.values_list("username", flat=True))

    src_groups = {row[0] for row in con.execute("SELECT name FROM auth_group")}
    dst_groups = set(Group.objects.values_list("name", flat=True))

    src_perms: set[tuple[str, str, str, str]] = set()
    for name, app, model, code in con.execute(
        """
        SELECT g.name, ct.app_label, ct.model, p.codename
        FROM auth_group_permissions gp
        JOIN auth_group g ON g.id = gp.group_id
        JOIN auth_permission p ON p.id = gp.permission_id
        JOIN django_content_type ct ON ct.id = p.content_type_id
        """
    ):
        replacement = PERMISSION_MODEL_REMAP.get((app, model))
        if replacement is not None:
            app, model = replacement
        src_perms.add((name, app, model, code))

    dst_perms: set[tuple[str, str, str, str]] = set()
    for group in Group.objects.prefetch_related("permissions__content_type"):
        for perm in group.permissions.all():
            ct = perm.content_type
            dst_perms.add((group.name, ct.app_label, ct.model, perm.codename))

    admin_ok = True
    superusers = con.execute(
        "SELECT username, password FROM auth_user WHERE is_superuser=1 ORDER BY username"
    ).fetchall()
    for username, src_hash in superusers:
        try:
            dst_user = User.objects.get(username=username)
        except User.DoesNotExist:
            admin_ok = False
            break
        if not (
            dst_user.is_superuser
            and dst_user.is_staff
            and dst_user.is_active
            and dst_user.password == src_hash
        ):
            admin_ok = False
            break

    return {
        "ok": (
            src_users == dst_users
            and src_groups == dst_groups
            and src_perms == dst_perms
            and admin_ok
        ),
        "users_match": src_users == dst_users,
        "groups_match": src_groups == dst_groups,
        "group_permissions_match": src_perms == dst_perms,
        "admin_superuser_password_match": admin_ok,
        "user_count": User.objects.count(),
    }


def run_full_import(
    sqlite_path: Path,
    fixture_path: Path,
    *,
    load_only: bool = False,
    prepare_only: bool = False,
    source_fixture: Path | None = None,
    skip_verify: bool = False,
) -> dict[str, Any]:
    if not sqlite_path.is_file():
        raise MigrationVerificationError(f"SQLite database not found: {sqlite_path}")

    result: dict[str, Any] = {"sqlite_path": str(sqlite_path), "fixture_path": str(fixture_path)}

    if load_only:
        assert_postgresql_target()
        if not fixture_path.is_file():
            raise MigrationVerificationError(f"Fixture not found: {fixture_path}")
        result["prepare_stats"] = {"fixture_objects": len(read_fixture(fixture_path))}
    else:
        _, stats = build_clean_fixture(
            sqlite_path, fixture_path, from_disk=source_fixture
        )
        result["prepare_stats"] = stats

    if prepare_only:
        result["phase"] = "prepare_only"
        return result

    assert_postgresql_target()
    reset_public_schema()
    result["historical_content_types"] = ensure_historical_content_types()
    load_fixture_into_postgres(fixture_path)
    if skip_verify:
        result["verify"] = {"skipped": True}
    else:
        result["verify"] = verify_against_sqlite(sqlite_path)
    result["phase"] = "import_complete"
    return result