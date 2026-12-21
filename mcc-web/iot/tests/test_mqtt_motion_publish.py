# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from iot.mqtt.motion_publish import (
    build_motion_envelope,
    publish_device_motion,
    resolve_motion_broker_host,
    resolve_motion_broker_port,
)
from iot.mqtt.topics import motion_topic


def test_build_motion_envelope_schema_v2():
    env = build_motion_envelope(
        "box-1",
        "arena-lane-1",
        speed_mps=2.0,
        seq=42,
        device_ts_ms=1000,
        steering_deg=1.5,
    )
    assert env == {
        "schema_version": 2,
        "device_id": "box-1",
        "game_session_id": "arena-lane-1",
        "seq": 42,
        "device_ts_ms": 1000,
        "speed_mps": 2.0,
        "steering_deg": 1.5,
    }


def test_motion_topic():
    assert motion_topic("box-1").endswith("/box-1/motion")


@pytest.mark.django_db
def test_publish_device_motion_calls_paho(settings):
    settings.MQTT_BROKER_HOST = "mosquitto-test"
    settings.MQTT_BROKER_PORT = 1883
    envelope = build_motion_envelope("box-1", "sess-1", speed_mps=1.0, seq=1, device_ts_ms=1)
    with patch("iot.mqtt.motion_publish.mqtt_publish.single") as single:
        publish_device_motion("box-1", "secret", envelope, prefer_client=False)
    assert single.called
    kwargs = single.call_args.kwargs
    assert kwargs["hostname"] == "mosquitto-test"
    assert kwargs["port"] == 1883
    assert kwargs["auth"] == {"username": "box-1", "password": "secret"}
    assert single.call_args.args[0] == motion_topic("box-1")
    raw = single.call_args.kwargs.get("payload")
    if raw is None and len(single.call_args.args) > 1:
        raw = single.call_args.args[1]
    payload = json.loads(raw)
    assert payload["device_id"] == "box-1"
    assert payload["game_session_id"] == "sess-1"


def test_internal_broker_uses_plaintext_port(settings):
    settings.MQTT_BROKER_HOST = "mosquitto"
    settings.MQTT_BROKER_PORT = 1883
    settings.MQTT_CLIENT_HOST = "10.42.0.1"
    settings.MQTT_CLIENT_PORT = 8883
    assert resolve_motion_broker_port(prefer_client=False) == 1883
    assert resolve_motion_broker_port(prefer_client=True) == 8883


def test_internal_broker_host_in_docker(settings, monkeypatch):
    settings.MQTT_BROKER_HOST = "mosquitto"
    monkeypatch.setattr("iot.mqtt.motion_publish._in_docker", lambda: True)
    assert resolve_motion_broker_host(prefer_client=False) == "mosquitto"


def test_internal_broker_host_on_compose_host(settings, monkeypatch):
    settings.MQTT_BROKER_HOST = "mosquitto"
    monkeypatch.setattr("iot.mqtt.motion_publish._in_docker", lambda: False)
    assert resolve_motion_broker_host(prefer_client=False) == "127.0.0.1"
