# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth.models import Permission, User
from django.urls import reverse

from iot.models import Device, DeviceConfiguration, DeviceManagementSettings
from iot.mqtt.status_store import (
    get_device_distance_status,
    record_distance_ok,
    touch_ingest_heartbeat,
)


@pytest.mark.django_db
def test_status_store_distance_ok(settings):
    record_distance_ok("box01", seq=7, id_tag="rider1")
    data = get_device_distance_status("box01")
    assert data is not None
    assert data["last_seq"] == 7
    assert data["last_status"] == 200
    assert "id_tag_hint" in data


@pytest.mark.django_db
def test_distance_light_tooltip_explains_colors():
    from iot.mqtt.diagnostics import distance_light_tooltip

    green = distance_light_tooltip("green", threshold_sec=120, age_sec=30)
    assert "Grün" in green
    assert "120" in green
    yellow = distance_light_tooltip("yellow", threshold_sec=120, age_sec=180)
    assert "Gelb" in yellow
    red_never = distance_light_tooltip("red", threshold_sec=120, age_sec=None)
    assert "keine erfolgreiche" in red_never
    na = distance_light_tooltip("na", threshold_sec=120, age_sec=None)
    assert "HTTP" in na


@pytest.mark.django_db
def test_last_heartbeat_http_uses_local_timezone(settings):
    from datetime import datetime, timezone as dt_timezone

    from django.utils import timezone as dj_tz

    from iot.models import DeviceHealth
    from iot.mqtt.diagnostics import build_device_row

    settings.TIME_ZONE = "Europe/Berlin"
    dj_tz.activate("Europe/Berlin")
    device = Device.objects.create(name="boxhb")
    config = DeviceConfiguration.objects.create(
        device=device,
        device_specific_api_key="mqtttestkeymqtttestkeymqtttest",
        distance_uplink_transport=DeviceConfiguration.TransportProtocol.MQTT,
    )
    DeviceHealth.objects.create(
        device=device,
        last_heartbeat=datetime(2026, 12, 12, 19, 18, 0, tzinfo=dt_timezone.utc),
    )
    device.refresh_from_db()
    row = build_device_row(config, "")
    assert row["last_heartbeat_http"] == "2026-12-12 20:18:00"
    assert "+00:00" not in row["last_heartbeat_http"]
    assert "HTTP" in row["last_heartbeat_http_title"]
    assert "Europe/Berlin" in row["last_heartbeat_http_title"]
    assert row["device_title"]
    assert "mqtt" in row["distance_uplink_title"]
    assert row["motion_title"]
    assert row["last_ok_title"]
    assert row["distance_error_title"]
    assert row["acl_title"]


@pytest.mark.django_db
def test_distance_ok_clears_stale_transport_http_error(settings):
    from iot.mqtt.status_store import get_device_distance_error, record_distance_error

    record_distance_error("boxstale", reason="transport_http")
    assert get_device_distance_error("boxstale")["reason"] == "transport_http"
    record_distance_ok("boxstale", seq=9)
    assert get_device_distance_error("boxstale") is None


@pytest.mark.django_db
def test_touch_ingest_heartbeat(settings):
    touch_ingest_heartbeat(subscribed_prefix="mcc/device")
    from iot.mqtt.status_store import get_ingest_heartbeat

    hb = get_ingest_heartbeat()
    assert hb is not None
    assert hb.get("subscribed_prefix") == "mcc/device"


@pytest.mark.django_db
def test_mqtt_diagnostics_view_requires_permission(client):
    url = reverse("admin:iot_mqtt_diagnostics")
    user = User.objects.create_user(username="nostaff", password="x")
    client.force_login(user)
    response = client.get(url)
    assert response.status_code in (302, 403)


@pytest.mark.django_db
def test_mqtt_diagnostics_view_ok(client):
    url = reverse("admin:iot_mqtt_diagnostics")
    user = User.objects.create_superuser(username="adminmqtt", password="x", email="a@b.c")
    client.force_login(user)
    with patch("iot.mqtt.diagnostics.probe_broker_tcp", return_value={"ok": True}):
        with patch(
            "iot.mqtt.diagnostics.ingest_heartbeat_status",
            return_value={"ok": True, "age_sec": 1},
        ):
            with patch("iot.mqtt.diagnostics.build_overview_rows", return_value=[]):
                response = client.get(url)
    assert response.status_code == 200
    html = response.content.decode()
    assert "MQTT-Diagnose" in html
    for header in (
        "Gerät",
        "MQTT Distanz",
        "Motion",
        "Distanz",
        "Letzte OK",
        "Fehler",
        "HB HTTP",
        "ACL",
    ):
        assert f">{header}<" in html
    assert html.count("<th title=") >= 8
    assert "Motion-Latenz" in html
    assert "RTT / ≈1-Weg" in html or "RTT" in html


@pytest.mark.django_db
def test_mqtt_ingest_records_status_on_success(settings):
    from api.models import Cyclist
    from iot.mqtt.ingest import MqttIngestHandler
    from iot.mqtt.topics import distance_topic

    settings.MQTT_TOPIC_PREFIX = "mcc/device"
    device = Device.objects.create(name="boxstat")
    DeviceConfiguration.objects.create(
        device=device,
        device_specific_api_key="mqtttestkeymqtttestkeymqtttest",
        distance_uplink_transport=DeviceConfiguration.TransportProtocol.MQTT,
    )
    Cyclist.objects.create(id_tag="r1", user_id="u1")
    handler = MqttIngestHandler()
    topic = distance_topic("boxstat")
    payload = (
        '{"device_id":"boxstat","id_tag":"r1","distance":"0.01",'
        '"api_key":"mqtttestkeymqtttestkeymqtttest","seq":3}'
    ).encode()
    with patch("iot.mqtt.ingest.publish_distance_ack"):
        handler.handle_message(topic, payload)
    status = get_device_distance_status("boxstat")
    assert status is not None
    assert status.get("last_seq") == 3


@pytest.mark.django_db
def test_view_mqtt_diagnostics_permission_codename_exists():
    ct = DeviceManagementSettings._meta.app_label
    perm = Permission.objects.filter(codename="view_mqtt_diagnostics").first()
    assert perm is not None
    assert perm.content_type.app_label == ct