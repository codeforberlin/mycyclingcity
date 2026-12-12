# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from django.conf import settings

from config.logger_utils import get_logger
from iot.models import Device, DeviceConfiguration, DeviceManagementSettings

logger = get_logger("api")


def validate_device_api_key_value(
    api_key: str | None,
    device_id: str | None = None,
) -> tuple[bool, Device | None, DeviceConfiguration | None]:
    """
    IoT API key check without an HttpRequest (MQTT ingest, internal workers).
    Mirrors validate_device_api_key() in api.views.
    """
    if not api_key:
        logger.warning(
            "[validate_device_api_key_value] No API key (device_id=%s)", device_id
        )
        return False, None, None

    try:
        config = DeviceConfiguration.objects.select_related("device").get(
            device_specific_api_key=api_key
        )
        device = config.device
        if device_id and device.name != device_id:
            logger.warning(
                "[validate_device_api_key_value] Device ID mismatch: key=%s request=%s",
                device.name,
                device_id,
            )
            return False, None, None
        if config.previous_api_key:
            config.previous_api_key = None
            config.previous_api_key_expires_at = None
            config.save(
                update_fields=["previous_api_key", "previous_api_key_expires_at"]
            )
        return True, device, config
    except DeviceConfiguration.DoesNotExist:
        pass

    try:
        mgmt_settings = DeviceManagementSettings.get_settings()
        if (
            mgmt_settings.iot_device_shared_api_key
            and api_key == mgmt_settings.iot_device_shared_api_key
        ):
            if not device_id:
                return True, None, None
            try:
                device = Device.objects.get(name=device_id)
            except Device.DoesNotExist:
                return False, None, None
            config, _ = DeviceConfiguration.objects.get_or_create(device=device)
            return True, device, config
    except Exception as exc:
        logger.warning("[validate_device_api_key_value] shared key check: %s", exc)

    try:
        config = DeviceConfiguration.objects.select_related("device").get(
            previous_api_key=api_key
        )
        device = config.device
        if device_id and device.name != device_id:
            return False, None, None
        return True, device, config
    except DeviceConfiguration.DoesNotExist:
        pass

    if api_key == settings.MCC_APP_API_KEY and device_id:
        try:
            device = Device.objects.get(name=device_id)
            try:
                config = device.configuration
            except DeviceConfiguration.DoesNotExist:
                config = None
            return True, device, config
        except Device.DoesNotExist:
            return False, None, None

    logger.warning(
        "[validate_device_api_key_value] Invalid key for device_id=%s", device_id
    )
    return False, None, None