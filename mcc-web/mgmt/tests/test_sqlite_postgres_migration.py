# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

import pytest

from mgmt.services.sqlite_postgres_migration import (
    append_sqlite_sessions,
    rewrite_permission_natural_keys,
)


@pytest.mark.parametrize(
    "before, after",
    [
        (
            [["add_event", "api", "event"], ["view_cyclist", "api", "cyclist"]],
            [["add_event", "eventboard", "event"], ["view_cyclist", "api", "cyclist"]],
        ),
        (
            [
                ["add_event", "api", "event"],
                ["add_event", "eventboard", "event"],
            ],
            [["add_event", "eventboard", "event"]],
        ),
        (
            [["change_groupeventstatus", "api", "groupeventstatus"]],
            [["change_groupeventstatus", "eventboard", "groupeventstatus"]],
        ),
    ],
)
def test_rewrite_permission_natural_keys(before, after):
    updated, changed = rewrite_permission_natural_keys(before)
    assert changed
    assert updated == after


def test_append_sqlite_sessions(tmp_path):
    import sqlite3

    db = tmp_path / "mini.sqlite3"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE django_session "
        "(session_key varchar(40) PRIMARY KEY, session_data text, expire_date datetime)"
    )
    con.execute(
        "INSERT INTO django_session VALUES (?, ?, ?)",
        ("abc", "payload", "2026-12-01 10:00:00"),
    )
    con.commit()
    con.close()

    objects = []
    count = append_sqlite_sessions(objects, db)
    assert count == 1
    assert objects[0]["model"] == "sessions.session"
    assert objects[0]["pk"] == "abc"
    assert objects[0]["fields"]["session_data"] == "payload"