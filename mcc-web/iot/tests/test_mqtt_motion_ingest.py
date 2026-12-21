# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from iot.models import Device, DeviceConfiguration, DeviceGameRealtimeBinding
from iot.mqtt.ingest import MqttIngestHandler
from iot.mqtt.topics import motion_topic
from luanti.models import LuantiArenaLane


@pytest.mark.django_db
def test_motion_ingest_remaps_stale_esp_session(settings):
    settings.MQTT_TOPIC_PREFIX = "mcc/device"
    settings.MQTT_MOTION_COALESCE_MS = 0
    lane = LuantiArenaLane.objects.create(name="LaneIngest", sort_order=1, enabled=True)
    device = Device.objects.create(name="box-live")
    DeviceConfiguration.objects.create(device=device, game_realtime_enabled=True)
    DeviceGameRealtimeBinding.objects.create(
        device=device,
        arena_lane=lane,
        game_session_id=f"arena-lane-{lane.pk}",
        is_active=True,
        target_kind=DeviceGameRealtimeBinding.TARGET_ARENA_LANE,
    )
    handler = MqttIngestHandler()
    handler._redis = MagicMock()
    payload = {
        "schema_version": 2,
        "device_id": "box-live",
        "game_session_id": "stale-session-from-esp",
        "speed_mps": 1.8,
        "steering_deg": 0.0,
        "seq": 1,
        "device_ts_ms": 1,
    }
    with patch("iot.mqtt.ingest.record_motion_ingest") as recorded:
        handler.handle_message(motion_topic("box-live"), json.dumps(payload).encode("utf-8"))
    assert handler._redis.publish.called
    channel, raw = handler._redis.publish.call_args[0]
    assert channel == f"mcc:motion:session:arena-lane-{lane.pk}"
    envelope = json.loads(raw)
    assert envelope["game_session_id"] == f"arena-lane-{lane.pk}"
    recorded.assert_called_once()
    assert recorded.call_args.kwargs["session_id"] == f"arena-lane-{lane.pk}"


@pytest.mark.django_db
def test_motion_ingest_drops_without_active_binding(settings):
    settings.MQTT_TOPIC_PREFIX = "mcc/device"
    device = Device.objects.create(name="box-unbound")
    DeviceConfiguration.objects.create(device=device, game_realtime_enabled=True)
    handler = MqttIngestHandler()
    handler._redis = MagicMock()
    payload = {
        "schema_version": 2,
        "game_session_id": "any-session",
        "speed_mps": 1.0,
    }
    handler.handle_message(motion_topic("box-unbound"), json.dumps(payload).encode("utf-8"))
    handler._redis.publish.assert_not_called()
