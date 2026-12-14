# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    motion_publish.py
# @note    Publish ESP-compatible motion envelopes to MQTT (device auth).

from __future__ import annotations

import json
import time
from typing import Any

import paho.mqtt.publish as mqtt_publish
from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder

from config.logger_utils import get_logger
from iot.mqtt.topics import motion_topic

logger = get_logger("mqtt_publish")

MOTION_SCHEMA_VERSION = 2


def build_motion_envelope(
    device_name: str,
    game_session_id: str,
    *,
    speed_mps: float,
    seq: int,
    steering_deg: float = 0.0,
    device_ts_ms: int | None = None,
    schema_version: int = MOTION_SCHEMA_VERSION,
    **extra: Any,
) -> dict[str, Any]:
    """Build a schema v1/v2 motion payload as sent by ESP / MQTT sim tools."""
    envelope: dict[str, Any] = {
        "schema_version": int(schema_version),
        "device_id": str(device_name),
        "game_session_id": str(game_session_id),
        "seq": int(seq),
        "device_ts_ms": int(device_ts_ms if device_ts_ms is not None else time.time() * 1000),
        "speed_mps": float(speed_mps),
        "steering_deg": float(steering_deg),
    }
    for key, value in extra.items():
        if value is not None:
            envelope[key] = value
    return envelope


def resolve_motion_broker_host(*, prefer_client: bool = False) -> str:
    """
    Host for device-auth motion publish.
    prefer_client=True: operator CLI on the host (MQTT_CLIENT_HOST, often 127.0.0.1).
    prefer_client=False: in-container publishers (MQTT_BROKER_HOST, often mosquitto).
    """
    if prefer_client:
        return str(getattr(settings, "MQTT_CLIENT_HOST", "") or "127.0.0.1")
    return str(getattr(settings, "MQTT_BROKER_HOST", "") or "127.0.0.1")


def resolve_motion_broker_port(*, prefer_client: bool = False) -> int:
    if prefer_client:
        return int(getattr(settings, "MQTT_CLIENT_PORT", 0) or getattr(settings, "MQTT_BROKER_PORT", 1883) or 1883)
    return int(getattr(settings, "MQTT_BROKER_PORT", 1883) or 1883)


def publish_device_motion(
    device_name: str,
    password: str,
    envelope: dict[str, Any],
    *,
    host: str | None = None,
    port: int | None = None,
    prefer_client: bool = False,
    qos: int = 1,
) -> None:
    """
    Publish one motion envelope as the device (username=device_name, password=API key).
    Raises on broker/transport failure so callers can surface errors.
    """
    topic = motion_topic(device_name)
    hostname = (host or "").strip() or resolve_motion_broker_host(prefer_client=prefer_client)
    broker_port = int(port) if port is not None else resolve_motion_broker_port(prefer_client=prefer_client)
    auth = {"username": str(device_name), "password": str(password)}
    payload = json.dumps(envelope, cls=DjangoJSONEncoder, separators=(",", ":"))
    mqtt_publish.single(
        topic,
        payload=payload,
        qos=qos,
        retain=False,
        hostname=hostname,
        port=broker_port,
        auth=auth,
    )
    logger.debug(
        "[mqtt_motion] published device=%s topic=%s host=%s seq=%s",
        device_name,
        topic,
        hostname,
        envelope.get("seq"),
    )
