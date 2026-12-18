# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from decimal import Decimal
from unittest.mock import patch

import pytest
from django.contrib.auth.models import User
from django.urls import reverse

from api.models import Cyclist
from api.services.device_distance_update import process_distance_update_payload
from iot.models import Device, DeviceConfiguration
from iot.mqtt.ingest import MqttIngestHandler
from iot.mqtt.topics import distance_topic


@pytest.mark.django_db
def test_config_to_dict_includes_mqtt_when_enabled(settings):
    settings.MQTT_CLIENT_HOST = "10.42.0.1"
    settings.MQTT_CLIENT_PORT = 8883
    settings.MQTT_CLIENT_TLS = True
    settings.MQTT_CLIENT_CA_FILE = "/nonexistent/ca.pem"
    device = Device.objects.create(name="box01")
    config = DeviceConfiguration.objects.create(
        device=device,
        device_specific_api_key="secret-key-32charsxxxxxxxxxxxxxxx",
        distance_uplink_transport=DeviceConfiguration.TransportProtocol.MQTT,
    )
    data = config.to_dict()
    assert data["distance_uplink_transport"] == "mqtt"
    assert data["velos_downlink_transport"] == "mqtt"
    assert data["mqtt_broker_host"] == "10.42.0.1"
    assert data["mqtt_broker_port"] == 8883
    assert data["mqtt_use_tls"] is True
    assert data["mqtt_topic_distance"] == "mcc/device/box01/distance"


@pytest.mark.django_db
def test_save_syncs_velos_downlink_to_distance_uplink():
    device = Device.objects.create(name="boxsync")
    config = DeviceConfiguration.objects.create(
        device=device,
        device_specific_api_key="secret-key-32charsxxxxxxxxxxxxxxx",
        distance_uplink_transport=DeviceConfiguration.TransportProtocol.MQTT,
        velos_downlink_transport=DeviceConfiguration.TransportProtocol.HTTP,
    )
    config.refresh_from_db()
    assert config.velos_downlink_transport == DeviceConfiguration.TransportProtocol.MQTT

    config.distance_uplink_transport = DeviceConfiguration.TransportProtocol.HTTP
    config.save()
    config.refresh_from_db()
    assert config.velos_downlink_transport == DeviceConfiguration.TransportProtocol.HTTP


@pytest.mark.django_db
def test_admin_form_mqtt_checkbox_maps_both_transports():
    from mgmt.admin import DeviceConfigurationForm

    device = Device.objects.create(name="boxcb")
    config = DeviceConfiguration.objects.create(
        device=device,
        device_specific_api_key="secret-key-32charsxxxxxxxxxxxxxxx",
    )
    form = DeviceConfigurationForm(instance=config)
    assert form.fields["mqtt_distance_enabled"].initial is False
    assert "distance_uplink_transport" not in form.fields
    assert "velos_downlink_transport" not in form.fields

    config.distance_uplink_transport = DeviceConfiguration.TransportProtocol.MQTT
    config.save()
    form = DeviceConfigurationForm(instance=config)
    assert form.fields["mqtt_distance_enabled"].initial is True


@pytest.mark.django_db
def test_device_configuration_admin_shows_single_mqtt_checkbox(client):
    user = User.objects.create_superuser(
        username="adminmqttcb", password="x", email="cb@example.com"
    )
    client.force_login(user)
    device = Device.objects.create(name="boxadmin")
    config = DeviceConfiguration.objects.create(
        device=device,
        device_specific_api_key="secret-key-32charsxxxxxxxxxxxxxxx",
        distance_uplink_transport=DeviceConfiguration.TransportProtocol.MQTT,
    )
    url = reverse("admin:iot_deviceconfiguration_change", args=[config.pk])
    response = client.get(url)
    assert response.status_code == 200
    html = response.content.decode()
    assert "MQTT Distanz-Uplink" in html
    assert 'name="mqtt_distance_enabled"' in html
    assert 'name="distance_uplink_transport"' not in html
    assert 'name="velos_downlink_transport"' not in html


@pytest.mark.django_db
def test_mqtt_ingest_distance_calls_update_core(settings):
    settings.MQTT_TOPIC_PREFIX = "mcc/device"
    device = Device.objects.create(name="boxmqtt")
    DeviceConfiguration.objects.create(
        device=device,
        device_specific_api_key="mqtttestkeymqtttestkeymqtttest",
        distance_uplink_transport=DeviceConfiguration.TransportProtocol.MQTT,
        send_interval_seconds=10,
    )
    cyclist = Cyclist.objects.create(
        id_tag="radler1", user_id="u1", is_km_collection_enabled=True
    )
    device.is_km_collection_enabled = True
    device.save()

    handler = MqttIngestHandler()
    for key in handler._redis.scan_iter("mcc:mqtt:distance:dedup:boxmqtt:*"):
        handler._redis.delete(key)
    topic = distance_topic("boxmqtt")
    payload = (
        f'{{"device_id":"boxmqtt","id_tag":"{cyclist.id_tag}","distance":"0.01",'
        f'"api_key":"mqtttestkeymqtttestkeymqtttest","seq":1}}'
    ).encode()

    with patch("iot.mqtt.ingest.publish_distance_ack") as ack_mock:
        handler.handle_message(topic, payload)
        ack_mock.assert_called_once()
        body = ack_mock.call_args[0][1]
        assert body.get("success") is True


@pytest.mark.django_db
def test_mqtt_ingest_allows_seq_after_device_reboot(settings):
    settings.MQTT_TOPIC_PREFIX = "mcc/device"
    settings.MQTT_DISTANCE_DEDUP_TTL_SEC = 3600
    device = Device.objects.create(name="boxreboot")
    DeviceConfiguration.objects.create(
        device=device,
        device_specific_api_key="rebootkeyrebootkeyrebootkey12",
        distance_uplink_transport=DeviceConfiguration.TransportProtocol.MQTT,
        send_interval_seconds=10,
    )
    cyclist = Cyclist.objects.create(id_tag="radler-reboot", user_id="u-reboot")
    handler = MqttIngestHandler()
    for key in handler._redis.scan_iter("mcc:mqtt:distance:dedup:boxreboot:*"):
        handler._redis.delete(key)
    topic = distance_topic("boxreboot")

    def payload(seq, boot_id, distance="0.01"):
        return (
            f'{{"device_id":"boxreboot","id_tag":"{cyclist.id_tag}",'
            f'"distance":"{distance}","seq":{seq},"boot_id":{boot_id}}}'
        ).encode()

    with patch("iot.mqtt.ingest.publish_distance_ack") as ack_mock:
        handler.handle_message(topic, payload(5, 111))
        handler.handle_message(topic, payload(5, 111))
        assert ack_mock.call_count == 1
        handler.handle_message(topic, payload(1, 222))
        assert ack_mock.call_count == 2


@pytest.mark.django_db
def test_process_distance_payload_http_path(device_with_cyclist):
    device, cyclist, api_key = device_with_cyclist
    status, body = process_distance_update_payload(
        api_key=api_key,
        data={
            "device_id": device.name,
            "id_tag": cyclist.id_tag,
            "distance": "0.01",
        },
    )
    assert status == 200
    assert body["success"] is True


@pytest.fixture
def device_with_cyclist(db):
    from django.conf import settings

    device = Device.objects.create(name="devhttp")
    api_key = "httpdevkeyhttpdevkeyhttpdevkey12"
    DeviceConfiguration.objects.create(
        device=device,
        device_specific_api_key=api_key,
        send_interval_seconds=10,
    )
    cyclist = Cyclist.objects.create(
        id_tag="http_rider",
        user_id="http_u",
        is_km_collection_enabled=True,
    )
    device.is_km_collection_enabled = True
    device.save()
    settings.MCC_APP_API_KEY = api_key
    return device, cyclist, api_key