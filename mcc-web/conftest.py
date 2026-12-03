# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Project-wide pytest hooks (DEV expects PostgreSQL — see mcc-web/.env).

from __future__ import annotations

import os

import pytest
from django.conf import settings


@pytest.fixture(scope="session", autouse=True)
def _dev_tests_require_postgresql(django_db_setup, django_db_blocker):
    """
    After migrate, ensure the default test DB is PostgreSQL unless opted out.

  Individual tests may still override DATABASES (e.g. sqlite restore helpers).
    """
    if os.environ.get("MCC_PYTEST_ALLOW_SQLITE") == "1":
        return
    if getattr(settings, "DB_ENGINE", "") != "postgresql":
        pytest.exit(
            "DEV tests require DB_ENGINE=postgresql (see mcc-web/.env). "
            "Set MCC_PYTEST_ALLOW_SQLITE=1 only for isolated sqlite-only tests.",
            returncode=2,
        )
    with django_db_blocker.unblock():
        from django.db import connection

        if connection.vendor != "postgresql":
            pytest.exit(
                "Test database must be PostgreSQL. Start the DEV stack: "
                "docker compose up -d postgres (from mcc-web/).",
                returncode=2,
            )