# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from django.utils import timezone

from luanti.models import LuantiGameMod, LuantiGameModInstallLog
from luanti.services.contentdb_client import ContentDbError, latest_release_id


def check_contentdb_updates(*, user=None) -> int:
    """Compare installed ContentDB release IDs; returns count with updates available."""
    now = timezone.now()
    changed = 0
    qs = LuantiGameMod.objects.filter(
        source=LuantiGameMod.Source.CONTENTDB,
        is_orphaned=False,
    ).exclude(contentdb_author="").exclude(contentdb_name="")
    for mod in qs:
        try:
            latest = latest_release_id(mod.contentdb_author, mod.contentdb_name)
        except ContentDbError as exc:
            LuantiGameModInstallLog.objects.create(
                user=user,
                action=LuantiGameModInstallLog.Action.UPDATE_CHECK,
                success=False,
                message=str(exc),
                technical_name=mod.technical_name,
                contentdb_author=mod.contentdb_author,
                contentdb_name=mod.contentdb_name,
            )
            continue
        update = bool(latest and mod.contentdb_release and latest > mod.contentdb_release)
        mod.last_check_at = now
        mod.latest_release_id = latest
        mod.update_available = update
        mod.save(
            update_fields=[
                "last_check_at",
                "latest_release_id",
                "update_available",
                "updated_at",
            ]
        )
        if update:
            changed += 1
    LuantiGameModInstallLog.objects.create(
        user=user,
        action=LuantiGameModInstallLog.Action.UPDATE_CHECK,
        success=True,
        message=f"{changed} update(s) available",
    )
    return changed