# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

"""On-demand MQTT / motion latency results in Redis (Admin diagnose)."""

from __future__ import annotations

import json
import statistics
import time
from typing import Any

import redis
from django.conf import settings

DEVICE_RTT_KEY = "mcc:mqtt:latency:rtt:{device}"
DEVICE_PIPELINE_KEY = "mcc:mqtt:latency:pipeline:{device}"
PONG_RESULT_KEY = "mcc:mqtt:latency:pong:{probe_id}"
PIPELINE_ACK_KEY = "mcc:mqtt:latency:pipeline_ack:{probe_id}"
PING_T0_KEY = "mcc:mqtt:latency:ping_t0:{probe_id}"

LATENCY_RESULT_TTL_SEC = 3600
PONG_WAIT_TTL_SEC = 15


def _redis_client() -> redis.Redis:
    url = settings.REDIS_URL or "redis://127.0.0.1:6379/0"
    return redis.from_url(url, decode_responses=True)


def _percentile(sorted_vals: list[float], p: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    k = (len(sorted_vals) - 1) * (p / 100.0)
    f = int(k)
    c = min(f + 1, len(sorted_vals) - 1)
    if f == c:
        return float(sorted_vals[f])
    return float(sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f))


def summarize_ms(samples: list[float]) -> dict[str, Any]:
    vals = sorted(float(x) for x in samples if x is not None)
    if not vals:
        return {
            "count": 0,
            "min_ms": None,
            "p50_ms": None,
            "p95_ms": None,
            "max_ms": None,
            "mean_ms": None,
        }
    return {
        "count": len(vals),
        "min_ms": round(vals[0], 1),
        "p50_ms": round(_percentile(vals, 50) or 0.0, 1),
        "p95_ms": round(_percentile(vals, 95) or 0.0, 1),
        "max_ms": round(vals[-1], 1),
        "mean_ms": round(float(statistics.fmean(vals)), 1),
    }


def estimate_one_way_ms(rtt_ms: float | None) -> float | None:
    """Rough one-hop estimate from full ping/pong RTT (RTT/2)."""
    if rtt_ms is None:
        return None
    return round(float(rtt_ms) / 2.0, 1)


def steer_traffic_light(one_way_p95_ms: float | None) -> str:
    """
    Ampel for steering feel at the venue, based on estimated one-way latency.
    Thresholds: green < 80 ms, yellow < 150 ms, red ≥ 150 ms (one direction).
    """
    if one_way_p95_ms is None:
        return "na"
    if one_way_p95_ms < 80:
        return "green"
    if one_way_p95_ms < 150:
        return "yellow"
    return "red"


def rtt_traffic_light(p95_ms: float | None) -> str:
    """
    Traffic light for a measured full RTT sample: evaluates RTT/2 (steering path).
    Raw RTT remains displayed separately in Admin.
    """
    return steer_traffic_light(estimate_one_way_ms(p95_ms))


def host_traffic_light(p95_ms: float | None) -> str:
    """Same-host enqueue lag (JSONL/WS push only)."""
    if p95_ms is None:
        return "na"
    if p95_ms < 30:
        return "green"
    if p95_ms < 50:
        return "yellow"
    return "red"


def luanti_traffic_light(p95_ms: float | None) -> str:
    """Luanti probe roundtrip (file poll + Lua + HTTP ACK) — looser than raw enqueue."""
    if p95_ms is None:
        return "na"
    if p95_ms < 150:
        return "green"
    if p95_ms < 300:
        return "yellow"
    return "red"


def store_ping_t0(probe_id: str, t0_ms: int) -> None:
    """Server-side t0 stamped after publish returns (excludes publisher connect skew)."""
    try:
        _redis_client().setex(
            PING_T0_KEY.format(probe_id=probe_id),
            PONG_WAIT_TTL_SEC,
            str(int(t0_ms)),
        )
    except redis.RedisError:
        pass


def take_ping_t0(probe_id: str, *, wait_s: float = 0.15) -> int | None:
    """
    Consume server-registered t0 for a probe (once).
    Waits briefly if pong arrived before measure stamped t0 (>0) after publish.
    """
    key = PING_T0_KEY.format(probe_id=probe_id)
    deadline = time.time() + max(0.0, wait_s)
    client = _redis_client()
    while True:
        try:
            raw = client.get(key)
            if raw is not None:
                t0 = int(raw)
                if t0 > 0:
                    client.delete(key)
                    return t0
        except (redis.RedisError, TypeError, ValueError):
            return None
        if time.time() >= deadline:
            try:
                client.delete(key)
            except redis.RedisError:
                pass
            return None
        time.sleep(0.005)


def record_pong_result(probe_id: str, *, rtt_ms: float, device_name: str, t0_ms: int) -> None:
    payload = {
        "rtt_ms": float(rtt_ms),
        "device_name": device_name,
        "t0_ms": int(t0_ms),
        "received_at": time.time(),
    }
    try:
        _redis_client().setex(
            PONG_RESULT_KEY.format(probe_id=probe_id),
            PONG_WAIT_TTL_SEC,
            json.dumps(payload),
        )
    except redis.RedisError:
        pass


def wait_pong_result(probe_id: str, *, timeout_s: float = 0.5) -> dict[str, Any] | None:
    key = PONG_RESULT_KEY.format(probe_id=probe_id)
    deadline = time.time() + max(0.05, timeout_s)
    client = _redis_client()
    while time.time() < deadline:
        try:
            raw = client.get(key)
        except redis.RedisError:
            return None
        if raw:
            try:
                client.delete(key)
                return json.loads(raw)
            except json.JSONDecodeError:
                return None
        time.sleep(0.01)
    return None


def store_rtt_summary(device_name: str, samples_ms: list[float]) -> dict[str, Any]:
    summary = summarize_ms(samples_ms)
    one_way_p95 = estimate_one_way_ms(summary.get("p95_ms"))
    one_way_p50 = estimate_one_way_ms(summary.get("p50_ms"))
    payload = {
        **summary,
        "samples_ms": [round(float(x), 1) for x in samples_ms[-50:]],
        "one_way_p95_ms": one_way_p95,
        "one_way_p50_ms": one_way_p50,
        "light": steer_traffic_light(one_way_p95),
        "measured_at": time.time(),
    }
    try:
        _redis_client().setex(
            DEVICE_RTT_KEY.format(device=device_name),
            LATENCY_RESULT_TTL_SEC,
            json.dumps(payload),
        )
    except redis.RedisError:
        pass
    return payload


def get_rtt_summary(device_name: str) -> dict[str, Any] | None:
    return _get_json(DEVICE_RTT_KEY.format(device=device_name))


def store_pipeline_summary(device_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    out = {
        **payload,
        "measured_at": time.time(),
    }
    host_p95 = out.get("enqueue_p95_ms")
    if host_p95 is None:
        host_p95 = out.get("host_total_p95_ms")
    out["host_light"] = host_traffic_light(
        float(host_p95) if host_p95 is not None else None
    )
    luanti_p95 = out.get("luanti_rtt_p95_ms")
    out["luanti_light"] = luanti_traffic_light(
        float(luanti_p95) if luanti_p95 is not None else None
    )
    try:
        _redis_client().setex(
            DEVICE_PIPELINE_KEY.format(device=device_name),
            LATENCY_RESULT_TTL_SEC,
            json.dumps(out),
        )
    except redis.RedisError:
        pass
    return out


def get_pipeline_summary(device_name: str) -> dict[str, Any] | None:
    return _get_json(DEVICE_PIPELINE_KEY.format(device=device_name))


def record_pipeline_ack(probe_id: str, body: dict[str, Any]) -> None:
    payload = {**body, "received_at": time.time()}
    try:
        _redis_client().setex(
            PIPELINE_ACK_KEY.format(probe_id=probe_id),
            PONG_WAIT_TTL_SEC,
            json.dumps(payload),
        )
    except redis.RedisError:
        pass


def wait_pipeline_ack(probe_id: str, *, timeout_s: float = 2.0) -> dict[str, Any] | None:
    key = PIPELINE_ACK_KEY.format(probe_id=probe_id)
    deadline = time.time() + max(0.05, timeout_s)
    client = _redis_client()
    while time.time() < deadline:
        try:
            raw = client.get(key)
        except redis.RedisError:
            return None
        if raw:
            try:
                client.delete(key)
                return json.loads(raw)
            except json.JSONDecodeError:
                return None
        time.sleep(0.02)
    return None


def _get_json(key: str) -> dict[str, Any] | None:
    try:
        raw = _redis_client().get(key)
    except redis.RedisError:
        return None
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None
