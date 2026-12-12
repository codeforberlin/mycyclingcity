# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

from django.db import OperationalError
from django.utils.translation import gettext as _

from api.models import Cyclist
from api.services.device_api_auth import validate_device_api_key_value
from api.views import _process_update_with_retry, validate_api_key
from config.logger_utils import get_logger
from iot.models import Device

logger = get_logger("api")


def process_distance_update_payload(
    *,
    api_key: str | None,
    data: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    """
    Same business logic as POST /api/update-data (HTTP or MQTT distance uplink).

    Returns (http_status, json_body).
    """
    is_valid, _device_from_initial = validate_api_key(api_key)
    if not is_valid:
        return 403, {"error": str(_("Ungültiger API-Key"))}

    id_tag = data.get("id_tag")
    device_id = data.get("device_id")
    if not id_tag:
        return 400, {"error": str(_("id_tag fehlt"))}
    if not device_id:
        return 400, {"error": str(_("device_id fehlt"))}

    try:
        distance_delta = Decimal(str(data.get("distance", 0)))
    except Exception:
        return 400, {"error": str(_("Ungültige distance"))}

    is_valid, device_from_key, _config = validate_device_api_key_value(api_key, device_id)
    if not is_valid:
        return 403, {"error": str(_("Ungültiger API-Key"))}

    try:
        cyclist_obj = Cyclist.objects.get(id_tag__iexact=id_tag)
    except Cyclist.DoesNotExist:
        return 404, {"error": str(_("Radler nicht gefunden")), "id_tag": id_tag}

    try:
        device_obj = Device.objects.get(name__iexact=device_id)
    except Device.DoesNotExist:
        return 404, {"error": str(_("Gerät nicht gefunden")), "device_id": device_id}

    if device_from_key and device_from_key.name != device_id:
        return 403, {"error": str(_("API-Key gehört zu einem anderen Gerät"))}

    from api.services.device_display import (
        build_device_display_api_payload,
        get_active_session_for_device,
        handle_boot_reason,
    )

    if not cyclist_obj.is_km_collection_enabled:
        handle_boot_reason(device_obj, data.get("boot_reason"))
        payload = {
            "success": False,
            "message": str(_("Kilometer-Erfassung für diesen Radler ist deaktiviert")),
            "skipped": True,
        }
        payload.update(
            build_device_display_api_payload(
                device_obj,
                get_active_session_for_device(device_obj),
            )
        )
        return 200, payload

    if not device_obj.is_km_collection_enabled:
        handle_boot_reason(device_obj, data.get("boot_reason"))
        payload = {
            "success": False,
            "message": str(_("Kilometer-Erfassung für dieses Gerät ist deaktiviert")),
            "skipped": True,
        }
        payload.update(
            build_device_display_api_payload(
                device_obj,
                get_active_session_for_device(device_obj),
            )
        )
        return 200, payload

    handle_boot_reason(device_obj, data.get("boot_reason"))

    try:
        body = _process_update_with_retry(
            cyclist_obj, device_obj, distance_delta, id_tag, device_id
        )
        return 200, body
    except OperationalError as exc:
        error_str = str(exc).lower()
        if "locked" in error_str:
            return 503, {
                "error": str(_("Datenbank temporär nicht verfügbar")),
                "message": str(_("Bitte versuchen Sie es später erneut")),
                "retry_after": 5,
            }
        raise


def parse_json_payload(raw: bytes | str) -> dict[str, Any]:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return json.loads(raw)