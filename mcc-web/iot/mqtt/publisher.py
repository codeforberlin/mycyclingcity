# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import json
import threading
from typing import Any

import paho.mqtt.client as mqtt
from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder

from config.logger_utils import get_logger
from iot.mqtt.topics import distance_ack_topic, velos_topic

logger = get_logger("mqtt_publish")

_client: mqtt.Client | None = None
_client_lock = threading.Lock()
_connected = False


def _broker_kwargs() -> dict:
    host = settings.MQTT_BROKER_HOST
    port = int(settings.MQTT_BROKER_PORT)
    auth = None
    user = getattr(settings, "MQTT_PUBLISH_USERNAME", "") or ""
    password = getattr(settings, "MQTT_PUBLISH_PASSWORD", "") or ""
    if user:
        auth = {"username": user, "password": password}
    return {"hostname": host, "port": port, "auth": auth}


def _on_connect(client: mqtt.Client, userdata: Any, flags: Any, rc: int, properties: Any = None) -> None:
    global _connected
    _connected = rc == 0
    if rc != 0:
        logger.warning("[mqtt_publish] persistent client connect rc=%s", rc)


def _on_disconnect(client: mqtt.Client, userdata: Any, rc: int, properties: Any = None) -> None:
    global _connected
    _connected = False


def _get_persistent_client() -> mqtt.Client | None:
    """Lazy singleton MQTT client (avoids paho single() TCP handshake per ping)."""
    global _client, _connected
    with _client_lock:
        if _client is not None:
            return _client
        try:
            kw = _broker_kwargs()
            client = mqtt.Client(
                callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
                client_id="mcc-web-publish",
            )
        except (TypeError, AttributeError):
            # paho-mqtt 1.x
            client = mqtt.Client(client_id="mcc-web-publish")
            kw = _broker_kwargs()
        auth = kw.get("auth") or {}
        if auth.get("username"):
            client.username_pw_set(auth["username"], auth.get("password") or "")
        client.on_connect = _on_connect
        client.on_disconnect = _on_disconnect
        try:
            client.connect(kw["hostname"], int(kw["port"]), keepalive=60)
            client.loop_start()
            _client = client
            _connected = True
            logger.info(
                "[mqtt_publish] persistent client connected host=%s port=%s",
                kw["hostname"],
                kw["port"],
            )
            return _client
        except Exception as exc:
            logger.warning("[mqtt_publish] persistent client connect failed: %s", exc)
            try:
                client.loop_stop()
            except Exception:
                pass
            _client = None
            _connected = False
            return None


def publish_json(
    topic: str,
    payload: dict[str, Any],
    *,
    retain: bool = False,
    qos: int = 1,
) -> None:
    body = json.dumps(payload, cls=DjangoJSONEncoder)
    client = _get_persistent_client()
    if client is not None:
        try:
            info = client.publish(topic, payload=body, qos=int(qos), retain=retain)
            if info.rc != mqtt.MQTT_ERR_SUCCESS:
                logger.warning("[mqtt_publish] publish rc=%s topic=%s", info.rc, topic)
            return
        except Exception as exc:
            logger.warning("[mqtt_publish] persistent publish failed topic=%s: %s", topic, exc)
            # Fall through to single() once.
    try:
        import paho.mqtt.publish as mqtt_publish

        mqtt_publish.single(
            topic,
            payload=body,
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
