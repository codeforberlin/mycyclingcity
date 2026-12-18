# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

import pytest
from django.test import Client

from iot.models import Device, DeviceConfiguration, FtmsCapabilityProfile


@pytest.mark.django_db
def test_ftms_fields_in_to_dict():
    device = Device.objects.create(name="ftms-test-01", display_name="FTMS Test")
    profile = FtmsCapabilityProfile.objects.create(
        name="Sim Indoor Bike",
        features={"cadence": True, "power": True, "target_power": True},
        source=FtmsCapabilityProfile.Source.MANUAL,
    )
    config = DeviceConfiguration.objects.create(
        device=device,
        ftms_enabled=True,
        ftms_profile=profile,
        ftms_ble_name_filter="MCC-FTMS-SIM",
        ftms_bound_ble_mac="aa:bb:cc:dd:ee:ff",
        ftms_bound_ble_name="D100 Left",
        ftms_default_target_power_w=120,
    )
    payload = config.to_dict()
    assert payload["ftms_enabled"] is True
    assert payload["ftms_ble_name_filter"] == "MCC-FTMS-SIM"
    assert payload["ftms_ble_mac"] == "aa:bb:cc:dd:ee:ff"
    assert payload["ftms_bound_ble_name"] == "D100 Left"
    assert payload["ftms_default_target_power_w"] == 120
    assert payload["ftms_profile"]["name"] == "Sim Indoor Bike"
    assert payload["ftms_profile"]["features"]["power"] is True


@pytest.mark.django_db
def test_features_from_discovery():
    features = FtmsCapabilityProfile.features_from_discovery(
        {
            "valid": True,
            "has_cadence": True,
            "has_power": True,
            "target_power": True,
            "target_inclination": False,
            "machine_features": 0x4002,
            "ble_name": "MCC-FTMS-SIM",
        }
    )
    assert features["cadence"] is True
    assert features["power"] is True
    assert features["target_power"] is True
    assert features["target_inclination"] is False
    assert features["ble_name"] == "MCC-FTMS-SIM"


@pytest.mark.django_db
def test_config_report_persists_ftms_bound_peer(settings):
    settings.DEVICE_API_KEY = "test-device-key"
    device = Device.objects.create(name="ftms-box-02", display_name="FTMS Box")
    DeviceConfiguration.objects.create(
        device=device,
        device_specific_api_key="test-device-key",
    )
    client = Client()
    resp = client.post(
        "/api/device/config/report",
        data={
            "device_id": device.name,
            "config": {
                "device_name": device.name,
                "ftms_enabled": True,
                "ftms_bound_ble_mac": "11:22:33:44:55:66",
                "ftms_bound_ble_name": "D100-A",
                "ftms_discovered": {
                    "valid": True,
                    "ble_name": "D100-A",
                    "ble_mac": "11:22:33:44:55:66",
                    "has_power": True,
                },
            },
        },
        content_type="application/json",
        HTTP_X_API_KEY="test-device-key",
    )
    assert resp.status_code == 200, resp.content
    config = DeviceConfiguration.objects.get(device=device)
    assert config.ftms_bound_ble_mac == "11:22:33:44:55:66"
    assert config.ftms_bound_ble_name == "D100-A"
    assert config.ftms_enabled is True
    assert config.last_ftms_discovery is not None
    assert config.last_ftms_discovery.get("ble_mac") == "11:22:33:44:55:66"
