# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from unittest.mock import patch

import pytest
from django.contrib.auth.models import User
from django.urls import reverse

from iot.models import Device, DeviceConfiguration
from iot.mqtt.latency_store import (
    estimate_one_way_ms,
    get_rtt_summary,
    host_traffic_light,
    record_pong_result,
    rtt_traffic_light,
    steer_traffic_light,
    store_ping_t0,
    store_rtt_summary,
    summarize_ms,
    take_ping_t0,
    wait_pong_result,
)
from iot.mqtt.topics import (
    device_from_latency_pong_topic,
    ingest_subscriptions,
    latency_ping_topic,
    latency_pong_topic,
)


def test_latency_topics_and_subscriptions(settings):
    settings.MQTT_TOPIC_PREFIX = "mcc/device"
    assert latency_ping_topic("box1") == "mcc/device/box1/latency/ping"
    assert latency_pong_topic("box1") == "mcc/device/box1/latency/pong"
    assert device_from_latency_pong_topic("mcc/device/box1/latency/pong") == "box1"
    assert any(s.endswith("/latency/pong") for s in ingest_subscriptions())


def test_rtt_traffic_lights():
    # Ampel bewertet geschätzte eine Richtung (RTT/2).
    assert estimate_one_way_ms(131) == 65.5
    assert steer_traffic_light(65.5) == "green"
    assert rtt_traffic_light(None) == "na"
    assert rtt_traffic_light(50) == "green"  # ≈25 ms one-way
    assert rtt_traffic_light(100) == "green"  # ≈50 ms one-way
    assert rtt_traffic_light(180) == "yellow"  # ≈90 ms one-way
    assert rtt_traffic_light(320) == "red"  # ≈160 ms one-way
    assert host_traffic_light(10) == "green"
    assert host_traffic_light(40) == "yellow"
    assert host_traffic_light(60) == "red"


def test_summarize_and_store_rtt(settings):
    summary = summarize_ms([10, 20, 30, 40, 100])
    assert summary["count"] == 5
    assert summary["min_ms"] == 10
    assert summary["max_ms"] == 100
    assert summary["p50_ms"] is not None
    stored = store_rtt_summary("boxlat", [10.0, 20.0, 30.0])
    assert stored["light"] in ("green", "yellow", "red")
    assert stored["one_way_p95_ms"] == estimate_one_way_ms(stored["p95_ms"])
    loaded = get_rtt_summary("boxlat")
    assert loaded is not None
    assert loaded["count"] == 3
    assert loaded.get("one_way_p95_ms") is not None


def test_pong_wait_roundtrip(settings):
    record_pong_result("probeabc", rtt_ms=42.5, device_name="box1", t0_ms=1000)
    got = wait_pong_result("probeabc", timeout_s=0.2)
    assert got is not None
    assert got["rtt_ms"] == 42.5


def test_store_and_take_ping_t0(settings):
    store_ping_t0("probe_t0", 123456)
    assert take_ping_t0("probe_t0", wait_s=0.05) == 123456
    assert take_ping_t0("probe_t0", wait_s=0.01) is None


@pytest.mark.django_db
def test_ingest_latency_pong(settings):
    from iot.mqtt.ingest import MqttIngestHandler

    settings.MQTT_TOPIC_PREFIX = "mcc/device"
    handler = MqttIngestHandler()
    topic = latency_pong_topic("boxpong")
    import time

    t0 = int(time.time() * 1000) - 25
    store_ping_t0("p1", t0)
    payload = b'{"probe_id":"p1","t0_ms":0}'
    handler.handle_message(topic, payload)
    got = wait_pong_result("p1", timeout_s=0.2)
    assert got is not None
    assert got["rtt_ms"] >= 20


@pytest.mark.django_db
def test_ingest_latency_pong_fallback_echoed_t0(settings):
    from iot.mqtt.ingest import MqttIngestHandler

    settings.MQTT_TOPIC_PREFIX = "mcc/device"
    handler = MqttIngestHandler()
    topic = latency_pong_topic("boxpong2")
    import time

    t0 = int(time.time() * 1000) - 30
    payload = f'{{"probe_id":"p2","t0_ms":{t0}}}'.encode()
    handler.handle_message(topic, payload)
    got = wait_pong_result("p2", timeout_s=0.2)
    assert got is not None
    assert got["rtt_ms"] >= 20


@pytest.mark.django_db
def test_acl_includes_latency_topics(settings):
    from iot.mqtt.acl_sync import BrokerUserEntry, build_acl_text

    settings.MQTT_TOPIC_PREFIX = "mcc/device"
    text = build_acl_text(
        [BrokerUserEntry(username="boxacl", password="x", kind="device")]
    )
    assert "latency/ping" in text
    assert "latency/pong" in text


@pytest.mark.django_db
def test_mqtt_config_block_has_latency_topics(settings, tmp_path):
    settings.MQTT_TOPIC_PREFIX = "mcc/device"
    settings.MQTT_CLIENT_HOST = "127.0.0.1"
    settings.MQTT_CLIENT_PORT = 8883
    settings.MQTT_CLIENT_TLS = True
    ca = tmp_path / "ca.pem"
    ca.write_text(
        "-----BEGIN CERTIFICATE-----\nMIIBDEVONLY\n-----END CERTIFICATE-----\n",
        encoding="utf-8",
    )
    settings.MQTT_CLIENT_CA_FILE = ca
    device = Device.objects.create(name="boxcfg")
    config = DeviceConfiguration.objects.create(
        device=device,
        device_specific_api_key="mqtttestkeymqtttestkeymqtttest",
        distance_uplink_transport=DeviceConfiguration.TransportProtocol.MQTT,
    )
    block = config.mqtt_client_config_block()
    assert block["mqtt_topic_latency_ping"].endswith("/latency/ping")
    assert block["mqtt_topic_latency_pong"].endswith("/latency/pong")
    assert block["mqtt_use_tls"] is True
    assert block["mqtt_broker_port"] == 8883
    assert "BEGIN CERTIFICATE" in block["mqtt_ca_pem"]


@pytest.mark.django_db
def test_mqtt_config_block_omits_ca_when_file_missing(settings):
    settings.MQTT_TOPIC_PREFIX = "mcc/device"
    settings.MQTT_CLIENT_HOST = "mycyclingcity.net"
    settings.MQTT_CLIENT_PORT = 8883
    settings.MQTT_CLIENT_TLS = True
    settings.MQTT_CLIENT_CA_FILE = "/nonexistent/ca.pem"
    device = Device.objects.create(name="boxprod")
    config = DeviceConfiguration.objects.create(
        device=device,
        device_specific_api_key="mqtttestkeymqtttestkeymqtttest",
        distance_uplink_transport=DeviceConfiguration.TransportProtocol.MQTT,
    )
    block = config.mqtt_client_config_block()
    assert block["mqtt_use_tls"] is True
    assert "mqtt_ca_pem" not in block


@pytest.mark.django_db
def test_diagnostics_measure_rtt_post(client, settings):
    url = reverse("admin:iot_mqtt_diagnostics")
    user = User.objects.create_superuser(username="adminlat", password="x", email="a@b.c")
    client.force_login(user)
    device = Device.objects.create(name="boxmeas")
    DeviceConfiguration.objects.create(
        device=device,
        device_specific_api_key="mqtttestkeymqtttestkeymqtttest",
        distance_uplink_transport=DeviceConfiguration.TransportProtocol.MQTT,
    )
    with patch("iot.mqtt.latency_measure.measure_device_rtt") as mock_rtt:
        with patch("iot.mqtt.latency_measure.measure_device_pipeline") as mock_pipe:
            mock_rtt.return_value = {"count": 1, "p95_ms": 12, "light": "green"}
            mock_pipe.return_value = {"host_total_p95_ms": 2}
            response = client.post(
                url,
                {"action": "measure_all", "device_name": "boxmeas"},
            )
    assert response.status_code == 302
    mock_rtt.assert_called_once_with("boxmeas")
    mock_pipe.assert_called_once_with("boxmeas")


@pytest.mark.django_db
def test_pipeline_uses_luanti_event_consumer():
    import inspect

    from iot.mqtt import latency_measure

    src = inspect.getsource(latency_measure.measure_device_pipeline)
    assert "LuantiEventConsumer" in src
    assert "LuantiBridgeConsumer" not in src
