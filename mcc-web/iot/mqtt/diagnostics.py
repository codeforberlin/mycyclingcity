# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import socket
import time
from datetime import datetime, timezone as dt_timezone
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from iot.models import DeviceConfiguration
from iot.mqtt.latency_store import (
    estimate_one_way_ms,
    get_pipeline_summary,
    get_rtt_summary,
    steer_traffic_light,
)
from iot.mqtt.status_store import (
    get_cached_broker_sys,
    get_device_distance_error,
    get_device_distance_status,
    get_device_motion_status,
    get_ingest_heartbeat,
    cache_broker_sys,
)
from iot.mqtt.topics import topic_prefix


def format_local_dt(dt) -> str | None:
    """Format a datetime in Django TIME_ZONE (Europe/Berlin), never raw UTC ISO."""
    if dt is None:
        return None
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.utc)
    return timezone.localtime(dt).strftime("%Y-%m-%d %H:%M:%S")


def heartbeat_http_tooltip() -> str:
    return str(
        _(
            "Letzter HTTP-Kontakt der Box: Heartbeat (POST /api/device/heartbeat), "
            "Konfigurationsabruf (config/fetch) oder Config-Report. "
            "Unabhängig vom MQTT-Distanz-Uplink. "
            "Anzeige in lokaler Zeit (%(tz)s)."
        )
        % {"tz": timezone.get_current_timezone_name()}
    )


def format_local_epoch(epoch) -> str | None:
    if not epoch:
        return None
    return format_local_dt(datetime.fromtimestamp(float(epoch), tz=dt_timezone.utc))


def last_ok_tooltip(distance: dict[str, Any] | None) -> str:
    if not distance or not distance.get("last_ok_at"):
        return str(
            _(
                "Noch keine erfolgreiche MQTT-Distanz. "
                "Die Spalte zeigt die Seq der letzten OK-Nachricht."
            )
        )
    return str(
        _(
            "Letzte erfolgreiche MQTT-Distanz: Seq %(seq)s um %(ts)s (lokale Zeit)."
        )
        % {
            "seq": distance.get("last_seq", "—"),
            "ts": format_local_epoch(distance["last_ok_at"]) or "—",
        }
    )


def distance_error_tooltip(distance_err: dict[str, Any] | None) -> str:
    if not distance_err:
        return str(
            _(
                "Kein aktueller Ingest-Fehler. "
                "Nach einer späteren OK-Distanz wird der letzte Fehler ausgeblendet."
            )
        )
    reason = distance_err.get("reason", "—")
    extra = ""
    if reason == "transport_http":
        extra = str(
            _(
                " MQTT empfangen, obwohl Distanz-Uplink in der Konfiguration HTTP war."
            )
        )
    return str(_("Letzter Ingest-Fehler: %(reason)s.") % {"reason": reason}) + extra


def acl_tooltip(acl_entry: bool | None) -> str:
    if acl_entry:
        return str(
            _(
                "Mosquitto-ACL enthält einen Eintrag „user Gerätename“. "
                "Ohne Eintrag akzeptiert der Broker das Gerät nicht."
            )
        )
    if acl_entry is None:
        return str(_("ACL-Datei nicht lesbar; Eintrag konnte nicht geprüft werden."))
    return str(
        _(
            "Kein ACL-Eintrag „user Gerätename“ in der Mosquitto-ACL-Datei. "
            "ACL in der MQTT-Diagnose synchronisieren (oder Admin-Aktion)."
        )
    )


def distance_uplink_tooltip(uplink: str) -> str:
    return str(
        _(
            "Distanz-Uplink der Gerätekonfiguration: %(uplink)s. "
            "Bei mqtt kommen Ack und Velos ebenfalls per MQTT."
        )
        % {"uplink": uplink or "—"}
    )


def motion_tooltip(enabled: bool) -> str:
    if enabled:
        return str(
            _(
                "Spiel-Echtzeit (Motion) ist an: zusätzliche Motion-Telemetrie per MQTT "
                "(nur bei aktiver Game-Bindung)."
            )
        )
    return str(_("Spiel-Echtzeit (Motion) ist aus — keine MQTT-Motion-Telemetrie."))


def _probe_tcp(host: str, port: int, timeout_sec: float = 2.0) -> dict[str, Any]:
    started = time.time()
    try:
        with socket.create_connection((host, port), timeout=timeout_sec):
            return {
                "ok": True,
                "host": host,
                "port": port,
                "latency_ms": int((time.time() - started) * 1000),
            }
    except OSError as exc:
        return {
            "ok": False,
            "host": host,
            "port": port,
            "error": str(exc),
        }


def probe_broker_tcp(timeout_sec: float = 2.0) -> dict[str, Any]:
    """Plain MQTT listener used by mqtt_ingest (Docker network)."""
    return _probe_tcp(
        settings.MQTT_BROKER_HOST,
        int(settings.MQTT_BROKER_PORT),
        timeout_sec=timeout_sec,
    )


def probe_broker_mqtts_tcp(timeout_sec: float = 2.0) -> dict[str, Any]:
    """Device MQTTS listener (TLS handshake not required for reachability)."""
    host = settings.MQTT_BROKER_HOST
    # Inside Compose, MQTTS listens on the same container as plain MQTT.
    port = 8883
    result = _probe_tcp(host, port, timeout_sec=timeout_sec)
    result["tls"] = True
    result["client_tls"] = bool(getattr(settings, "MQTT_CLIENT_TLS", False))
    result["client_host"] = getattr(settings, "MQTT_CLIENT_HOST", "")
    result["client_port"] = int(getattr(settings, "MQTT_CLIENT_PORT", port))
    ca_file = getattr(settings, "MQTT_CLIENT_CA_FILE", None)
    result["ca_file_present"] = bool(ca_file and Path(ca_file).is_file())
    return result


def acl_files_status() -> dict[str, Any]:
    cred_dir = Path(settings.MQTT_CREDENTIALS_DIR)
    acl_path = cred_dir / "acl"
    passwd_path = cred_dir / "passwd"
    acl_text = ""
    if acl_path.is_file():
        try:
            acl_text = acl_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            acl_text = ""
    return {
        "acl_path": str(acl_path),
        "passwd_path": str(passwd_path),
        "acl_exists": acl_path.is_file(),
        "passwd_exists": passwd_path.is_file(),
        "acl_mtime": acl_path.stat().st_mtime if acl_path.is_file() else None,
        "passwd_mtime": passwd_path.stat().st_mtime if passwd_path.is_file() else None,
        "acl_text": acl_text,
    }


def device_has_acl_entry(device_name: str, acl_text: str) -> bool:
    needle = f"user {device_name}"
    return needle in acl_text


def fetch_broker_sys_snapshot(*, force_refresh: bool = False) -> dict[str, Any] | None:
    if not force_refresh:
        cached = get_cached_broker_sys()
        if cached:
            return cached

    password = settings.MQTT_INGEST_PASSWORD or settings.MQTT_PUBLISH_PASSWORD
    user = settings.MQTT_INGEST_USERNAME
    if not user or not password:
        return None

    try:
        import paho.mqtt.client as mqtt
    except ImportError:
        return None

    collected: dict[str, str] = {}

    def on_connect(client, _userdata, _flags, reason_code, _properties=None):
        if reason_code == 0:
            client.subscribe("$SYS/broker/#", qos=0)

    def on_message(_client, _userdata, msg):
        try:
            collected[msg.topic] = msg.payload.decode("utf-8", errors="replace")
        except Exception:
            pass

    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id="mcc-mqtt-diag",
    )
    client.username_pw_set(user, password)
    client.on_connect = on_connect
    client.on_message = on_message
    host = settings.MQTT_BROKER_HOST
    port = int(settings.MQTT_BROKER_PORT)
    try:
        client.connect(host, port, keepalive=10)
        client.loop_start()
        time.sleep(2.5)
    except Exception:
        client.loop_stop()
        try:
            client.disconnect()
        except Exception:
            pass
        return get_cached_broker_sys()
    finally:
        client.loop_stop()
        try:
            client.disconnect()
        except Exception:
            pass

    if not collected:
        return get_cached_broker_sys()

    snapshot = {"topics": collected, "fetched_at": time.time()}
    cache_broker_sys(snapshot)
    return snapshot


def ingest_heartbeat_status() -> dict[str, Any]:
    hb = get_ingest_heartbeat()
    ttl = int(getattr(settings, "MQTT_INGEST_HEARTBEAT_TTL_SEC", 60))
    if not hb:
        return {"ok": False, "message": str(_("Kein Ingest-Heartbeat in Redis"))}
    age = time.time() - float(hb.get("ts", 0))
    ok = age <= ttl
    return {
        "ok": ok,
        "age_sec": round(age, 1),
        "subscribed_prefix": hb.get("subscribed_prefix"),
        "ttl_sec": ttl,
    }


def _distance_light_threshold_sec(config: DeviceConfiguration) -> int:
    return max(int(config.send_interval_seconds) * 2, 120)


def _traffic_light_distance(
    config: DeviceConfiguration,
    distance: dict[str, Any] | None,
) -> str:
    if config.distance_uplink_transport != DeviceConfiguration.TransportProtocol.MQTT:
        return "na"
    if not distance or not distance.get("last_ok_at"):
        return "red"
    age = time.time() - float(distance["last_ok_at"])
    threshold = _distance_light_threshold_sec(config)
    if age <= threshold:
        return "green"
    if age <= threshold * 2:
        return "yellow"
    return "red"


def distance_light_tooltip(
    light: str,
    *,
    threshold_sec: int,
    age_sec: float | None,
) -> str:
    """German tooltip for the Distanz traffic light (Admin GUI)."""
    if light == "na":
        return str(
            _("Distanz-Uplink ist HTTP. Die Ampel gilt nur bei MQTT.")
        )
    if light == "red" and age_sec is None:
        return str(_("Rot: noch keine erfolgreiche MQTT-Distanz empfangen."))
    age_txt = str(int(age_sec)) if age_sec is not None else "—"
    yellow_until = threshold_sec * 2
    if light == "green":
        return str(
            _(
                "Grün: letzte OK-Distanz vor %(age)s s "
                "(Schwelle %(t)s s = 2× Sendeintervall, mindestens 120 s)."
            )
            % {"age": age_txt, "t": threshold_sec}
        )
    if light == "yellow":
        return str(
            _(
                "Gelb: letzte OK-Distanz vor %(age)s s "
                "(zwischen %(t)s s und %(t2)s s)."
            )
            % {"age": age_txt, "t": threshold_sec, "t2": yellow_until}
        )
    return str(
        _(
            "Rot: letzte OK-Distanz vor %(age)s s "
            "(älter als %(t2)s s = 4× Sendeintervall bzw. 240 s Minimum)."
        )
        % {"age": age_txt, "t2": yellow_until}
    )


def build_device_row(config: DeviceConfiguration, acl_text: str) -> dict[str, Any]:
    device = config.device
    name = device.name
    distance = get_device_distance_status(name)
    distance_err = get_device_distance_error(name)
    if distance_err and distance:
        ok_at = distance.get("last_ok_at")
        err_at = distance_err.get("last_error_at")
        if ok_at and err_at and float(ok_at) >= float(err_at):
            distance_err = None
    motion = get_device_motion_status(name)
    rtt = get_rtt_summary(name)
    pipeline = get_pipeline_summary(name)

    health = getattr(device, "health", None)
    last_hb = None
    if health and health.last_heartbeat:
        last_hb = format_local_dt(health.last_heartbeat)

    light = _traffic_light_distance(config, distance)
    threshold_sec = _distance_light_threshold_sec(config)
    age_sec = None
    if distance and distance.get("last_ok_at"):
        age_sec = time.time() - float(distance["last_ok_at"])
    acl_entry = device_has_acl_entry(name, acl_text) if acl_text else None

    rtt_p95 = (rtt or {}).get("p95_ms") if rtt else None
    rtt_one_way = None
    if rtt:
        rtt_one_way = rtt.get("one_way_p95_ms")
        if rtt_one_way is None:
            rtt_one_way = estimate_one_way_ms(rtt_p95)
    rtt_light = steer_traffic_light(rtt_one_way) if rtt else "na"

    return {
        "device_pk": device.pk,
        "device_name": name,
        "display_name": str(device),
        "distance_uplink": config.distance_uplink_transport,
        "velos_downlink": config.velos_downlink_transport,
        "game_realtime": config.game_realtime_enabled,
        "mqtt_key_ok": bool(config.device_specific_api_key) or not config.mqtt_requires_device_key(),
        "acl_entry": acl_entry,
        "distance_status": distance,
        "distance_error": distance_err,
        "motion_status": motion,
        "rtt": rtt,
        "pipeline": pipeline,
        "rtt_p95": rtt_p95,
        "rtt_p50": (rtt or {}).get("p50_ms") if rtt else None,
        "rtt_one_way_p95": rtt_one_way,
        "rtt_light": rtt_light,
        "host_light": (pipeline or {}).get("host_light") or "na",
        "host_p95": (pipeline or {}).get("host_total_p95_ms"),
        "luanti_light": (pipeline or {}).get("luanti_light") or "na",
        "luanti_p95": (pipeline or {}).get("luanti_rtt_p95_ms"),
        "rtt_title": str(
            _(
                "Gemessen: MQTT-RTT hin und zurück (Ping→ESP→Pong). "
                "Ampel und ≈-Wert = geschätzte eine Richtung (RTT/2) für Lenken: "
                "grün < 80 ms, gelb < 150 ms, rot ≥ 150 ms."
            )
        ),
        "pipeline_title": str(
            _(
                "Host-Pipeline inkl. Luanti-Probe (on-demand). "
                "Enqueue und Luanti-Roundtrip auf demselben Server — sollte sehr klein sein."
            )
        ),
        "distance_light": light,
        "distance_light_title": distance_light_tooltip(
            light, threshold_sec=threshold_sec, age_sec=age_sec
        ),
        "last_heartbeat_http": last_hb,
        "last_heartbeat_http_title": heartbeat_http_tooltip(),
        "last_ok_title": last_ok_tooltip(distance),
        "distance_error_title": distance_error_tooltip(distance_err),
        "acl_title": acl_tooltip(acl_entry),
        "distance_uplink_title": distance_uplink_tooltip(config.distance_uplink_transport),
        "motion_title": motion_tooltip(bool(config.game_realtime_enabled)),
        "device_title": str(_("Gerätename; Link zur Device-Admin-Seite.")),
        "send_interval_seconds": config.send_interval_seconds,
        "config_id": config.pk,
    }


def mqtt_enabled_configs_qs():
    return (
        DeviceConfiguration.objects.select_related("device", "device__health")
        .filter(
            Q(distance_uplink_transport=DeviceConfiguration.TransportProtocol.MQTT)
            | Q(velos_downlink_transport=DeviceConfiguration.TransportProtocol.MQTT)
            | Q(game_realtime_enabled=True)
        )
        .order_by("device__name")
    )


def build_global_diagnostics(*, refresh_sys: bool = False) -> dict[str, Any]:
    from iot.mqtt.acl_sync import broker_acl_status

    acl = acl_files_status()
    acl_text = acl.get("acl_text") or ""
    sys_snapshot = fetch_broker_sys_snapshot(force_refresh=refresh_sys)
    acl_sync = broker_acl_status()
    return {
        "broker_tcp": probe_broker_tcp(),
        "broker_mqtts_tcp": probe_broker_mqtts_tcp(),
        "ingest": ingest_heartbeat_status(),
        "acl_files": {k: v for k, v in acl.items() if k != "acl_text"},
        "acl_sync": acl_sync,
        "broker_sys": sys_snapshot,
        "topic_prefix": topic_prefix(),
        "compose_services": compose_mqtt_services_status(),
        "generated_at": timezone.now().isoformat(),
    }


def compose_mqtt_services_status() -> dict[str, Any]:
    import subprocess

    from mgmt.services.server_runtime import _compose_cmd, resolve_backend

    if resolve_backend() != "compose":
        return {"backend": resolve_backend()}
    sock = Path("/var/run/docker.sock")
    if not sock.exists():
        return {"warning": "docker_sock_missing"}
    try:
        result = subprocess.run(
            _compose_cmd("ps", "mosquitto", "mqtt_ingest"),
            capture_output=True,
            text=True,
            timeout=15,
            cwd=str(getattr(settings, "MCC_DOCKER_COMPOSE_DIR", settings.BASE_DIR)),
        )
        return {
            "ps_output": (result.stdout or "").strip(),
            "stderr": (result.stderr or "").strip(),
            "returncode": result.returncode,
        }
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        return {"error": str(exc)}


def build_overview_rows() -> list[dict[str, Any]]:
    acl_text = acl_files_status().get("acl_text") or ""
    return [build_device_row(cfg, acl_text) for cfg in mqtt_enabled_configs_qs()]


def build_device_diagnostics(config: DeviceConfiguration) -> dict[str, Any]:
    acl_text = acl_files_status().get("acl_text") or ""
    global_diag = build_global_diagnostics(refresh_sys=False)
    return {
        "global": global_diag,
        "device": build_device_row(config, acl_text),
        "overview_url_name": "admin:iot_mqtt_diagnostics",
    }