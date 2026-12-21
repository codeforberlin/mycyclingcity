# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import json
import time
import redis
from django.conf import settings

from api.services.device_distance_update import (
    parse_json_payload,
    process_distance_update_payload,
)
from config.logger_utils import get_logger
from iot.models import Device, DeviceConfiguration, DeviceGameRealtimeBinding
from iot.mqtt.publisher import publish_distance_ack, publish_json
from iot.mqtt.latency_store import record_pong_result
from iot.mqtt.status_store import (
    get_device_distance_status,
    record_distance_error,
    record_distance_ok,
    record_motion_ingest,
)
from iot.mqtt.topics import (
    device_from_distance_topic,
    device_from_latency_pong_topic,
    topic_prefix,
)

logger = get_logger("mqtt_ingest")

MOTION_SCHEMA_VERSION = 2
MOTION_SCHEMA_VERSIONS = frozenset({1, 2})


class MqttIngestHandler:
    def __init__(self) -> None:
        redis_url = settings.REDIS_URL or "redis://127.0.0.1:6379/0"
        self._redis = redis.from_url(redis_url, decode_responses=True)
        self._last_motion_coalesce: dict[str, float] = {}

    def handle_message(self, topic: str, payload: bytes) -> None:
        if topic.endswith("/distance"):
            self._handle_distance(topic, payload)
        elif topic.endswith("/motion"):
            self._handle_motion(topic, payload)
        elif topic.endswith("/latency/pong"):
            self._handle_latency_pong(topic, payload)
        else:
            logger.debug("[mqtt_ingest] ignored topic %s", topic)

    def _handle_distance(self, topic: str, payload: bytes) -> None:
        device_name = device_from_distance_topic(topic)
        if not device_name:
            logger.warning("[mqtt_ingest] bad distance topic %s", topic)
            return
        try:
            data = parse_json_payload(payload)
        except json.JSONDecodeError:
            logger.warning("[mqtt_ingest] invalid JSON on %s", topic)
            record_distance_error(device_name, reason="invalid_json")
            return

        if data.get("device_id") and str(data["device_id"]).lower() != device_name.lower():
            logger.warning(
                "[mqtt_ingest] device_id mismatch topic=%s payload=%s",
                device_name,
                data.get("device_id"),
            )
            record_distance_error(device_name, reason="device_id_mismatch")
            return

        data.setdefault("device_id", device_name)
        api_key = data.pop("api_key", None)
        if not api_key:
            try:
                config = DeviceConfiguration.objects.get(device__name__iexact=device_name)
                api_key = config.device_specific_api_key
            except DeviceConfiguration.DoesNotExist:
                api_key = None

        boot_id = data.pop("boot_id", None)
        seq = data.pop("seq", None)
        if seq is not None:
            ttl = int(getattr(settings, "MQTT_DISTANCE_DEDUP_TTL_SEC", 90))
            dedup_key = (
                f"mcc:mqtt:distance:dedup:{device_name}:{boot_id}:{seq}"
                if boot_id not in (None, "")
                else f"mcc:mqtt:distance:dedup:{device_name}:{seq}"
            )
            if not self._redis.set(dedup_key, "1", nx=True, ex=ttl):
                last = get_device_distance_status(device_name) or {}
                last_seq = last.get("last_seq")
                last_boot = last.get("boot_id")
                same_boot = (
                    boot_id not in (None, "")
                    and last_boot is not None
                    and str(last_boot) == str(boot_id)
                )
                restarted = (
                    last_seq is not None
                    and int(seq) < int(last_seq)
                    and not same_boot
                )
                if not restarted:
                    logger.info(
                        "[mqtt_ingest] duplicate seq=%s boot_id=%s device=%s",
                        seq,
                        boot_id,
                        device_name,
                    )
                    record_distance_error(
                        device_name, reason="duplicate_seq", detail=str(seq)
                    )
                    return
                logger.info(
                    "[mqtt_ingest] seq reuse after reboot device=%s seq=%s boot_id=%s",
                    device_name,
                    seq,
                    boot_id,
                )

        try:
            config = DeviceConfiguration.objects.select_related("device").get(
                device__name__iexact=device_name
            )
        except DeviceConfiguration.DoesNotExist:
            logger.warning("[mqtt_ingest] no config for %s", device_name)
            record_distance_error(device_name, reason="no_config")
            return

        if config.distance_uplink_transport != DeviceConfiguration.TransportProtocol.MQTT:
            logger.warning(
                "[mqtt_ingest] distance MQTT rejected (transport=http) device=%s",
                device_name,
            )
            record_distance_error(device_name, reason="transport_http")
            return

        id_tag = data.get("id_tag")
        status, body = process_distance_update_payload(api_key=api_key, data=data)
        if status == 200:
            publish_distance_ack(device_name, body)
            publish_json(f"{topic_prefix()}/{device_name}/velos", body)
            record_distance_ok(
                device_name,
                seq=int(seq) if seq is not None else None,
                id_tag=str(id_tag) if id_tag else None,
                boot_id=str(boot_id) if boot_id not in (None, "") else None,
            )
        else:
            logger.warning(
                "[mqtt_ingest] distance failed device=%s status=%s body=%s",
                device_name,
                status,
                body,
            )
            record_distance_error(
                device_name,
                reason="process_failed",
                http_status=status,
                detail=json.dumps(body)[:200] if body else None,
            )

    def _handle_motion(self, topic: str, payload: bytes) -> None:
        prefix = topic_prefix() + "/"
        if not topic.startswith(prefix) or not topic.endswith("/motion"):
            return
        device_name = topic[len(prefix) :].rsplit("/", 1)[0]
        try:
            data = parse_json_payload(payload)
        except json.JSONDecodeError:
            return

        schema_ver = int(data.get("schema_version", 0))
        if schema_ver not in MOTION_SCHEMA_VERSIONS:
            logger.debug("[mqtt_ingest] motion schema mismatch from %s", device_name)
            return

        session_id = str(data.get("game_session_id") or "")
        if not session_id:
            return

        try:
            device = Device.objects.get(name__iexact=device_name)
        except Device.DoesNotExist:
            return

        binding = (
            DeviceGameRealtimeBinding.objects.filter(
                device=device, is_active=True, game_session_id=session_id
            )
            .order_by("-created_at")
            .first()
        )
        if not binding or not binding.is_currently_active():
            # ESP may still publish a previous session id until the next config/fetch.
            binding = (
                DeviceGameRealtimeBinding.objects.filter(device=device, is_active=True)
                .order_by("-created_at")
                .first()
            )
            if binding and binding.is_currently_active():
                logger.debug(
                    "[mqtt_ingest] motion session remap %s payload=%s binding=%s",
                    device_name,
                    session_id,
                    binding.game_session_id,
                )
                session_id = str(binding.game_session_id)
            else:
                logger.debug("[mqtt_ingest] motion dropped (no binding) %s", device_name)
                return

        try:
            config = device.configuration
        except DeviceConfiguration.DoesNotExist:
            return
        if not config.game_realtime_enabled:
            return

        coalesce_ms = int(getattr(settings, "MQTT_MOTION_COALESCE_MS", 50))
        now = time.time()
        last = self._last_motion_coalesce.get(device_name, 0.0)
        if (now - last) * 1000.0 < coalesce_ms:
            return
        self._last_motion_coalesce[device_name] = now

        stale_ms = int(getattr(settings, "MQTT_MOTION_STALE_MS", 800))
        envelope = {
            **data,
            "device_id": device_name,
            "game_session_id": session_id,
            "server_ts_ms": int(now * 1000),
        }
        key = f"mcc:motion:last:{device_name}"
        self._redis.setex(key, max(1, stale_ms // 500), json.dumps(envelope))
        channel = f"mcc:motion:session:{session_id}"
        self._redis.publish(channel, json.dumps(envelope))
        record_motion_ingest(device_name, session_id=session_id)
        logger.debug("[mqtt_ingest] motion device=%s session=%s", device_name, session_id)

    def _handle_latency_pong(self, topic: str, payload: bytes) -> None:
        device_name = device_from_latency_pong_topic(topic)
        if not device_name:
            return
        try:
            data = parse_json_payload(payload)
        except json.JSONDecodeError:
            return
        probe_id = str(data.get("probe_id") or "").strip()
        if not probe_id:
            return
        from iot.mqtt.latency_store import take_ping_t0

        # Prefer server t0 stamped after publish (accurate RTT); fall back to echoed t0_ms.
        t0_ms = take_ping_t0(probe_id)
        if t0_ms is None:
            try:
                t0_ms = int(data.get("t0_ms"))
            except (TypeError, ValueError):
                return
            if t0_ms <= 0:
                return
        now_ms = int(time.time() * 1000)
        rtt_ms = max(0.0, float(now_ms - t0_ms))
        record_pong_result(
            probe_id,
            rtt_ms=rtt_ms,
            device_name=device_name,
            t0_ms=t0_ms,
        )
        logger.debug(
            "[mqtt_ingest] latency pong device=%s probe=%s rtt_ms=%.1f",
            device_name,
            probe_id,
            rtt_ms,
        )