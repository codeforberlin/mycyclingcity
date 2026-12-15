# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from unittest.mock import patch

import pytest
from django.contrib.auth.models import Permission, User
from django.urls import reverse

from iot.models import Device, DeviceConfiguration, DeviceManagementSettings
from iot.mqtt.acl_sync import (
    broker_acl_status,
    fingerprint,
    hash_mosquitto_password,
    sync_broker_acl,
)


def test_hash_mosquitto_password_format():
    hashed = hash_mosquitto_password("secret")
    assert hashed.startswith("$7$20000$")
    parts = hashed.split("$")
    assert parts[1] == "7"
    assert parts[2] == "20000"
    assert len(parts) == 5


@pytest.mark.django_db
def test_sync_broker_acl_writes_files_and_manifest(settings, tmp_path):
    settings.MQTT_CREDENTIALS_DIR = tmp_path
    settings.MQTT_INGEST_USERNAME = "mcc_ingest"
    settings.MQTT_INGEST_PASSWORD = "ingest-secret"
    settings.MQTT_TOPIC_PREFIX = "mcc/device"

    device = Device.objects.create(name="boxacl")
    DeviceConfiguration.objects.create(
        device=device,
        device_specific_api_key="devicekeydevicekeydevicekeydevic",
    )

    with patch("iot.mqtt.acl_sync._reload_mosquitto_sighup", return_value={"ok": True}):
        result = sync_broker_acl(reload_broker=True)

    assert result["ok"] is True
    assert result["user_count"] == 2
    assert (tmp_path / "passwd").is_file()
    assert (tmp_path / "acl").is_file()
    assert (tmp_path / ".mcc_acl_manifest.json").is_file()
    passwd = (tmp_path / "passwd").read_text(encoding="utf-8")
    assert "mcc_ingest:$7$" in passwd
    assert "boxacl:$7$" in passwd
    acl = (tmp_path / "acl").read_text(encoding="utf-8")
    assert "user boxacl" in acl
    assert "topic write mcc/device/boxacl/distance" in acl

    status = broker_acl_status()
    assert status["needs_sync"] is False


@pytest.mark.django_db
def test_broker_acl_status_detects_drift(settings, tmp_path):
    settings.MQTT_CREDENTIALS_DIR = tmp_path
    settings.MQTT_INGEST_USERNAME = "mcc_ingest"
    settings.MQTT_INGEST_PASSWORD = "ingest-secret"

    with patch("iot.mqtt.acl_sync._reload_mosquitto_sighup", return_value={"ok": True}):
        sync_broker_acl(reload_broker=False)

    Device.objects.create(name="newbox")
    DeviceConfiguration.objects.create(
        device=Device.objects.get(name="newbox"),
        device_specific_api_key="newkeynewkeynewkeynewkeynewkey12",
    )
    status = broker_acl_status()
    assert status["needs_sync"] is True
    assert "fingerprint_mismatch" in status["reasons"] or "acl_missing_users" in status["reasons"]


@pytest.mark.django_db
def test_fingerprint_changes_with_password(settings, tmp_path):
    settings.MQTT_CREDENTIALS_DIR = tmp_path
    settings.MQTT_INGEST_USERNAME = "mcc_ingest"
    settings.MQTT_INGEST_PASSWORD = "ingest-a"
    from iot.mqtt.acl_sync import expected_entries

    entries_a, _ = expected_entries()
    fp_a = fingerprint(entries_a)
    settings.MQTT_INGEST_PASSWORD = "ingest-b"
    entries_b, _ = expected_entries()
    assert fingerprint(entries_b) != fp_a


@pytest.mark.django_db
def test_mqtt_diagnostics_sync_post_requires_permission(client, settings, tmp_path):
    settings.MQTT_CREDENTIALS_DIR = tmp_path
    settings.MQTT_INGEST_PASSWORD = "ingest-secret"
    url = reverse("admin:iot_mqtt_diagnostics")
    user = User.objects.create_user(username="staffmqtt", password="x", is_staff=True)
    view_perm = Permission.objects.get(codename="view_mqtt_diagnostics")
    user.user_permissions.add(view_perm)
    client.force_login(user)

    with patch("iot.mqtt.diagnostics.probe_broker_tcp", return_value={"ok": True}):
        with patch(
            "iot.mqtt.diagnostics.ingest_heartbeat_status",
            return_value={"ok": True, "age_sec": 1},
        ):
            with patch("iot.mqtt.diagnostics.build_overview_rows", return_value=[]):
                response = client.post(url, {"action": "sync_acl"})
    assert response.status_code == 302
    assert not (tmp_path / "passwd").exists()


@pytest.mark.django_db
def test_mqtt_diagnostics_sync_post_ok(client, settings, tmp_path):
    settings.MQTT_CREDENTIALS_DIR = tmp_path
    settings.MQTT_INGEST_PASSWORD = "ingest-secret"
    url = reverse("admin:iot_mqtt_diagnostics")
    user = User.objects.create_superuser(username="adminsync", password="x", email="a@b.c")
    client.force_login(user)

    with patch("iot.mqtt.acl_sync._reload_mosquitto_sighup", return_value={"ok": True}):
        with patch("iot.mqtt.diagnostics.probe_broker_tcp", return_value={"ok": True}):
            with patch(
                "iot.mqtt.diagnostics.ingest_heartbeat_status",
                return_value={"ok": True, "age_sec": 1},
            ):
                with patch("iot.mqtt.diagnostics.build_overview_rows", return_value=[]):
                    response = client.post(url, {"action": "sync_acl"})
    assert response.status_code == 302
    assert (tmp_path / "passwd").is_file()


@pytest.mark.django_db
def test_sync_mqtt_broker_acl_permission_codename_exists():
    perm = Permission.objects.filter(codename="sync_mqtt_broker_acl").first()
    # Permission is created by migration / model Meta; ensure model declares it.
    assert any(
        codename == "sync_mqtt_broker_acl"
        for codename, _name in DeviceManagementSettings._meta.permissions
    )
    if perm is None:
        # Fresh DB without migrate create may still lack row until migrate; Meta is enough.
        return
    assert perm.content_type.app_label == "iot"


@pytest.mark.django_db
def test_generate_api_key_triggers_acl_sync(settings, tmp_path):
    settings.MQTT_CREDENTIALS_DIR = tmp_path
    settings.MQTT_INGEST_PASSWORD = "ingest-secret"
    device = Device.objects.create(name="boxgen")
    config = DeviceConfiguration.objects.create(device=device)

    with patch("iot.mqtt.acl_sync._reload_mosquitto_sighup", return_value={"ok": True}):
        config.generate_api_key()

    assert (tmp_path / "passwd").is_file()
    assert "boxgen:$7$" in (tmp_path / "passwd").read_text(encoding="utf-8")
