# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Load optional DEV MQTT CA PEM for config/fetch (ESP custom trust)."""

from __future__ import annotations

from pathlib import Path

from django.conf import settings


def load_mqtt_client_ca_pem() -> str:
    """Return PEM text for ESP mqtt_ca_pem, or empty for system trust (LE)."""
    raw = getattr(settings, "MQTT_CLIENT_CA_FILE", "")
    if not raw:
        return ""
    path = Path(raw)
    if not path.is_file():
        return ""
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if "BEGIN CERTIFICATE" not in text:
        return ""
    return text + "\n"
