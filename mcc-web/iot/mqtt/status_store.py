# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import hashlib
import json
import time
from typing import Any

import redis
from django.conf import settings

INGEST_HEARTBEAT_KEY = "mcc:mqtt:ingest:heartbeat"
BROKER_SYS_CACHE_KEY = "mcc:mqtt:broker:sys"
DEVICE_DISTANCE_KEY = "mcc:mqtt:device:{device}:distance"
DEVICE_DISTANCE_ERROR_KEY = "mcc:mqtt:device:{device}:distance:error"
DEVICE_MOTION_KEY = "mcc:mqtt:device:{device}:motion"


def _redis_client() -> redis.Redis:
    url = settings.REDIS_URL or "redis://127.0.0.1:6379/0"
    return redis.from_url(url, decode_responses=True)


def _device_ttl_sec() -> int:
    return int(getattr(settings, "MQTT_DIAGNOSTICS_DEVICE_TTL_SEC", 7 * 24 * 3600))


def _ingest_heartbeat_ttl_sec() -> int:
    return int(getattr(settings, "MQTT_INGEST_HEARTBEAT_TTL_SEC", 60))


def _broker_sys_cache_ttl_sec() -> int:
    return int(getattr(settings, "MQTT_SYS_CACHE_TTL_SEC", 15))


def touch_ingest_heartbeat(*, subscribed_prefix: str | None = None) -> None:
    from iot.mqtt.topics import topic_prefix

    payload = {
        "ts": time.time(),
        "subscribed_prefix": subscribed_prefix or topic_prefix(),
    }
    try:
        client = _redis_client()
        client.setex(
            INGEST_HEARTBEAT_KEY,
            _ingest_heartbeat_ttl_sec(),
            json.dumps(payload),
        )
    except redis.RedisError:
        pass


def get_ingest_heartbeat() -> dict[str, Any] | None:
    try:
        raw = _redis_client().get(INGEST_HEARTBEAT_KEY)
    except redis.RedisError:
        return None
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def record_distance_ok(
    device_name: str,
    *,
    seq: int | None,
    id_tag: str | None = None,
    boot_id: str | None = None,
) -> None:
    payload: dict[str, Any] = {
        "last_ok_at": time.time(),
        "last_status": 200,
    }
    if seq is not None:
        payload["last_seq"] = seq
    if boot_id:
        payload["boot_id"] = str(boot_id)
    if id_tag:
        payload["id_tag_hint"] = hashlib.sha256(id_tag.encode("utf-8")).hexdigest()[:16]
    try:
        client = _redis_client()
        client.setex(
            DEVICE_DISTANCE_KEY.format(device=device_name),
            _device_ttl_sec(),
            json.dumps(payload),
        )
        client.delete(DEVICE_DISTANCE_ERROR_KEY.format(device=device_name))
    except redis.RedisError:
        pass


def record_distance_error(
    device_name: str,
    *,
    reason: str,
    http_status: int | None = None,
    detail: str | None = None,
) -> None:
    payload: dict[str, Any] = {
        "last_error_at": time.time(),
        "reason": reason,
    }
    if http_status is not None:
        payload["http_status"] = http_status
    if detail:
        payload["detail"] = detail[:500]
    try:
        client = _redis_client()
        client.setex(
            DEVICE_DISTANCE_ERROR_KEY.format(device=device_name),
            _device_ttl_sec(),
            json.dumps(payload),
        )
    except redis.RedisError:
        pass


def record_motion_ingest(device_name: str, *, session_id: str) -> None:
    payload = {
        "last_ingest_at": time.time(),
        "game_session_id": session_id,
    }
    try:
        client = _redis_client()
        client.setex(
            DEVICE_MOTION_KEY.format(device=device_name),
            _device_ttl_sec(),
            json.dumps(payload),
        )
    except redis.RedisError:
        pass


def get_device_distance_status(device_name: str) -> dict[str, Any] | None:
    return _get_json(DEVICE_DISTANCE_KEY.format(device=device_name))


def get_device_distance_error(device_name: str) -> dict[str, Any] | None:
    return _get_json(DEVICE_DISTANCE_ERROR_KEY.format(device=device_name))


def get_device_motion_status(device_name: str) -> dict[str, Any] | None:
    return _get_json(DEVICE_MOTION_KEY.format(device=device_name))


def cache_broker_sys(snapshot: dict[str, Any]) -> None:
    payload = {**snapshot, "cached_at": time.time()}
    try:
        client = _redis_client()
        client.setex(
            BROKER_SYS_CACHE_KEY,
            _broker_sys_cache_ttl_sec(),
            json.dumps(payload),
        )
    except redis.RedisError:
        pass


def get_cached_broker_sys() -> dict[str, Any] | None:
    return _get_json(BROKER_SYS_CACHE_KEY)


def _get_json(key: str) -> dict[str, Any] | None:
    try:
        raw = _redis_client().get(key)
    except redis.RedisError:
        return None
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None