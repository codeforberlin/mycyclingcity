# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

"""On-demand ESP RTT and host/Luanti pipeline latency probes."""

from __future__ import annotations

import time
import uuid
from typing import Any

from config.logger_utils import get_logger
from iot.mqtt.latency_store import (
    store_ping_t0,
    summarize_ms,
    store_pipeline_summary,
    store_rtt_summary,
    wait_pipeline_ack,
    wait_pong_result,
)
from iot.mqtt.publisher import publish_json
from iot.mqtt.topics import latency_ping_topic

logger = get_logger("mqtt_latency")

DEFAULT_RTT_PINGS = 20
DEFAULT_RTT_INTERVAL_S = 0.1
DEFAULT_RTT_TIMEOUT_S = 0.5
DEFAULT_PIPELINE_PROBES = 10
DEFAULT_PIPELINE_TIMEOUT_S = 2.0


def measure_device_rtt(
    device_name: str,
    *,
    n: int = DEFAULT_RTT_PINGS,
    interval_s: float = DEFAULT_RTT_INTERVAL_S,
    timeout_s: float = DEFAULT_RTT_TIMEOUT_S,
) -> dict[str, Any]:
    """Publish latency/ping series; collect pongs via mqtt_ingest → Redis."""
    samples: list[float] = []
    missed = 0
    # Warm persistent publisher once so RTT samples exclude TCP connect.
    publish_json(
        latency_ping_topic(device_name),
        {"probe_id": "warmup", "t0_ms": 0},
        qos=0,
    )
    time.sleep(0.05)
    for _ in range(max(1, int(n))):
        probe_id = uuid.uuid4().hex[:16]
        # Publish first; stamp t0 only after publish returns (plan: exclude publisher skew).
        publish_json(
            latency_ping_topic(device_name),
            {"probe_id": probe_id, "t0_ms": 0},
            qos=0,
        )
        t0_ms = int(time.time() * 1000)
        store_ping_t0(probe_id, t0_ms)
        result = wait_pong_result(probe_id, timeout_s=timeout_s)
        if result and result.get("rtt_ms") is not None:
            samples.append(float(result["rtt_ms"]))
        else:
            missed += 1
        if interval_s > 0:
            time.sleep(interval_s)
    summary = store_rtt_summary(device_name, samples)
    summary["missed"] = missed
    summary["device_name"] = device_name
    logger.info(
        "[mqtt_latency] RTT device=%s count=%s missed=%s p95=%s",
        device_name,
        summary.get("count"),
        missed,
        summary.get("p95_ms"),
    )
    return summary


def measure_device_pipeline(
    device_name: str,
    *,
    n: int = DEFAULT_PIPELINE_PROBES,
    timeout_s: float = DEFAULT_PIPELINE_TIMEOUT_S,
) -> dict[str, Any]:
    """Push MOTION_LATENCY_PROBE to Luanti; wait HTTP ACK (host apply upper bound)."""
    from luanti.consumers import LuantiEventConsumer

    host_samples: list[float] = []
    luanti_samples: list[float] = []
    missed = 0
    for _ in range(max(1, int(n))):
        probe_id = uuid.uuid4().hex[:16]
        t_bridge = int(time.time() * 1000)
        enqueue_ts_ms = int(time.time() * 1000)
        cmd = {
            "type": "MOTION_LATENCY_PROBE",
            "probe_id": probe_id,
            "device_id": device_name,
            "server_ts_ms": t_bridge,
            "bridge_ts_ms": t_bridge,
            "enqueue_ts_ms": enqueue_ts_ms,
        }
        LuantiEventConsumer.push_to_all_sync(cmd)
        t_after_push = int(time.time() * 1000)
        host_samples.append(float(t_after_push - t_bridge))

        ack = wait_pipeline_ack(probe_id, timeout_s=timeout_s)
        if not ack:
            missed += 1
            continue
        now_ms = int(time.time() * 1000)
        enq = int(ack.get("enqueue_ts_ms") or enqueue_ts_ms)
        luanti_samples.append(float(now_ms - enq))

    host_sum = summarize_ms(host_samples)
    luanti_sum = summarize_ms(luanti_samples)
    payload = {
        "device_name": device_name,
        "host_enqueue_count": host_sum["count"],
        "host_total_p50_ms": host_sum["p50_ms"],
        "host_total_p95_ms": host_sum["p95_ms"],
        "host_total_max_ms": host_sum["max_ms"],
        "enqueue_p95_ms": host_sum["p95_ms"],
        "luanti_rtt_count": luanti_sum["count"],
        "luanti_rtt_p50_ms": luanti_sum["p50_ms"],
        "luanti_rtt_p95_ms": luanti_sum["p95_ms"],
        "luanti_rtt_max_ms": luanti_sum["max_ms"],
        "missed": missed,
    }
    stored = store_pipeline_summary(device_name, payload)
    logger.info(
        "[mqtt_latency] pipeline device=%s host_p95=%s luanti_p95=%s missed=%s",
        device_name,
        stored.get("host_total_p95_ms"),
        stored.get("luanti_rtt_p95_ms"),
        missed,
    )
    return stored
