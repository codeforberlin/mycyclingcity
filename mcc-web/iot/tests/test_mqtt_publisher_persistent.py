# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest


@pytest.mark.django_db
def test_publish_json_uses_persistent_client(settings):
    settings.MQTT_BROKER_HOST = "mosquitto-test"
    settings.MQTT_BROKER_PORT = 1883
    settings.MQTT_PUBLISH_USERNAME = ""
    settings.MQTT_PUBLISH_PASSWORD = ""

    import iot.mqtt.publisher as publisher

    publisher._client = None
    publisher._connected = False

    mock_client = MagicMock()
    mock_client.publish.return_value = MagicMock(rc=0)

    with patch.object(publisher, "_get_persistent_client", return_value=mock_client):
        publisher.publish_json("mcc/test", {"a": 1}, qos=0)

    mock_client.publish.assert_called_once()
    args, kwargs = mock_client.publish.call_args
    assert args[0] == "mcc/test"
    payload = kwargs.get("payload")
    if payload is None and len(args) > 1:
        payload = args[1]
    assert payload is not None
    assert "a" in payload
