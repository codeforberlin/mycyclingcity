# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from django.conf import settings


def topic_prefix() -> str:
    return getattr(settings, "MQTT_TOPIC_PREFIX", "mcc/device").rstrip("/")


def distance_topic(device_name: str) -> str:
    return f"{topic_prefix()}/{device_name}/distance"


def distance_ack_topic(device_name: str) -> str:
    return f"{topic_prefix()}/{device_name}/distance/ack"


def velos_topic(device_name: str) -> str:
    return f"{topic_prefix()}/{device_name}/velos"


def motion_topic(device_name: str) -> str:
    return f"{topic_prefix()}/{device_name}/motion"


def ingest_subscriptions() -> list[str]:
    p = topic_prefix()
    return [f"{p}/+/distance", f"{p}/+/motion"]


def device_from_distance_topic(topic: str) -> str | None:
    prefix = topic_prefix() + "/"
    if not topic.startswith(prefix) or not topic.endswith("/distance"):
        return None
    inner = topic[len(prefix) :]
    return inner.split("/")[0] or None