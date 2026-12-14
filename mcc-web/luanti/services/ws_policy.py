# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from asgiref.sync import sync_to_async
from django.core.cache import cache

from luanti.models import LuantiIntegrationConfig

_CACHE_KEY = "luanti:ws_listener_enabled"
_CACHE_TTL = 5


def invalidate_ws_listener_cache() -> None:
    cache.delete(_CACHE_KEY)


def is_luanti_ws_listener_enabled() -> bool:
    """Runtime flag from Luanti Control (not gated by MCC_LUANTI_WS_ENABLED in .env)."""
    cached = cache.get(_CACHE_KEY)
    if cached is not None:
        return bool(cached)
    enabled = bool(LuantiIntegrationConfig.get_config().websocket_listener_enabled)
    cache.set(_CACHE_KEY, enabled, _CACHE_TTL)
    return enabled


async def is_luanti_ws_listener_enabled_async() -> bool:
    """Same as is_luanti_ws_listener_enabled; safe inside asyncio (WS bridge loop)."""
    return await sync_to_async(is_luanti_ws_listener_enabled, thread_sensitive=True)()


def set_ws_listener_enabled(enabled: bool) -> None:
    cfg = LuantiIntegrationConfig.get_config()
    cfg.websocket_listener_enabled = bool(enabled)
    cfg.save(update_fields=["websocket_listener_enabled", "updated_at"])
    invalidate_ws_listener_cache()