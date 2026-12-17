# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import json
from typing import Any

import paho.mqtt.publish as mqtt_publish
from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder

from config.logger_utils import get_logger
from iot.mqtt.topics import distance_ack_topic, velos_topic

logger = get_logger("mqtt_publish")

_client: Any | None = None


def _broker_kwargs() -> dict:
    host = settings.MQTT_BROKER_HOST
    port = int(settings.MQTT_BROKER_PORT)
    auth = None
    user = getattr(settings, "MQTT_PUBLISH_USERNAME", "") or ""
    password = getattr(settings, "MQTT_PUBLISH_PASSWORD", "") or ""
    if user:
        auth = {"username": user, "password": password}
    return {"hostname": host, "port": port, "auth": auth}


def publish_json(
    topic: str,
    payload: dict[str, Any],
    *,
    retain: bool = False,
    qos: int = 1,
) -> None:
    try:
        mqtt_publish.single(
            topic,
            payload=json.dumps(payload, cls=DjangoJSONEncoder),
            qos=int(qos),
            retain=retain,
            **_broker_kwargs(),
        )
    except Exception as exc:
        logger.warning("[mqtt_publish] failed topic=%s: %s", topic, exc)


def publish_distance_ack(device_name: str, body: dict[str, Any]) -> None:
    publish_json(distance_ack_topic(device_name), body)


def publish_velos_downlink(device_name: str, body: dict[str, Any]) -> None:
    publish_json(velos_topic(device_name), body, retain=True)


def maybe_publish_velos_for_device(device, payload: dict[str, Any]) -> None:
    """Push display velos when Distanz-Uplink is MQTT (Ack/Velos share that channel)."""
    try:
        config = device.configuration
    except Exception:
        return
    from iot.models import DeviceConfiguration

    if config.distance_uplink_transport != DeviceConfiguration.TransportProtocol.MQTT:
        return
    publish_velos_downlink(device.name, payload)