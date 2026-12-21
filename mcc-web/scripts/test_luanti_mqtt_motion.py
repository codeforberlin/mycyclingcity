#!/usr/bin/env python3
# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    test_luanti_mqtt_motion.py
# @note    Publish continuous MQTT motion packets (ESP simulation) for Luanti arena.
#
# Usage:
#   cp scripts/luanti_mqtt_motion.toml.example scripts/luanti_mqtt_motion.toml
#   /data/appl/mcc/venv/bin/python scripts/test_luanti_mqtt_motion.py --from-arena-assignments
#   /data/appl/mcc/venv/bin/python scripts/test_luanti_mqtt_motion.py --device mccentw01_6C90 --speed 2.5 --hz 10
#   /data/appl/mcc/venv/bin/python scripts/test_luanti_mqtt_motion.py --dry-run --from-arena-assignments
#
# Prerequisites:
#   - mosquitto, mqtt_ingest, luanti_motion_bridge running
#   - Arena assignment + Init (cart spawned); API-Live or matching DeviceGameRealtimeBinding
#   - DeviceConfiguration.game_realtime_enabled + API key; sync_mqtt_broker_acl if needed
#   - mcc_bridge.ws_cmd_queue_path set for smooth MOTION_TICK delivery

from __future__ import annotations

import argparse
import os
import sys
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_DIR = SCRIPT_DIR.parent
DEFAULT_CONFIG_FILE = SCRIPT_DIR / "luanti_mqtt_motion.toml"
EXAMPLE_CONFIG_FILE = SCRIPT_DIR / "luanti_mqtt_motion.toml.example"


def _load_dotenv() -> None:
    candidates = [
        PROJECT_DIR / ".env",
        Path("/data/appl/mcc/.env"),
        SCRIPT_DIR / ".env",
        Path.cwd() / ".env",
    ]
    try:
        from decouple import Config, RepositoryEnv  # type: ignore

        for path in candidates:
            if path.is_file():
                config = Config(RepositoryEnv(str(path)))
                for key in (
                    "MQTT_CLIENT_HOST",
                    "MQTT_CLIENT_PORT",
                    "MQTT_BROKER_HOST",
                    "MQTT_BROKER_PORT",
                    "MQTT_TOPIC_PREFIX",
                    "DJANGO_SETTINGS_MODULE",
                ):
                    try:
                        value = config(key)
                    except Exception:
                        continue
                    if value is not None and key not in os.environ:
                        os.environ[key] = str(value)
                return
    except Exception:
        pass

    for path in candidates:
        if not path.is_file():
            continue
        try:
            for raw in path.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip().strip("'").strip('"')
                if key and key not in os.environ:
                    os.environ[key] = value
        except OSError:
            continue
        break


def _setup_django() -> None:
    if str(PROJECT_DIR) not in sys.path:
        sys.path.insert(0, str(PROJECT_DIR))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django

    django.setup()


@dataclass
class MotionTarget:
    device_name: str
    password: str
    game_session_id: str
    speed_mps: float


def _load_toml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    with path.open("rb") as handle:
        return tomllib.load(handle)


def _resolve_device_target(
    device_name: str,
    *,
    speed_mps: float | None,
    game_session_id: str | None,
    password: str | None,
) -> MotionTarget:
    from iot.models import Device, DeviceConfiguration, DeviceGameRealtimeBinding

    try:
        device = Device.objects.get(name__iexact=device_name.strip())
    except Device.DoesNotExist as exc:
        raise SystemExit(f"Gerät nicht gefunden: {device_name}") from exc

    try:
        config = device.configuration
    except DeviceConfiguration.DoesNotExist as exc:
        raise SystemExit(f"Keine DeviceConfiguration für {device.name}") from exc

    if not config.game_realtime_enabled:
        raise SystemExit(
            f"{device.name}: game_realtime_enabled=False — in Device Configuration aktivieren."
        )

    api_key = (password or config.device_specific_api_key or "").strip()
    if not api_key:
        raise SystemExit(f"{device.name}: kein device_specific_api_key.")

    session_id = (game_session_id or "").strip()
    if not session_id:
        binding = (
            DeviceGameRealtimeBinding.objects.filter(device=device, is_active=True)
            .order_by("-created_at")
            .first()
        )
        if not binding or not (binding.game_session_id or "").strip():
            raise SystemExit(
                f"{device.name}: keine aktive DeviceGameRealtimeBinding "
                "(Arena-Zuweisung speichern oder game_session_id setzen)."
            )
        if not binding.is_currently_active():
            raise SystemExit(f"{device.name}: Binding ist nicht mehr aktiv.")
        session_id = str(binding.game_session_id).strip()

    rate = float(speed_mps) if speed_mps is not None else 2.0
    return MotionTarget(
        device_name=device.name,
        password=api_key,
        game_session_id=session_id,
        speed_mps=rate,
    )


def _targets_from_arena(*, speed_override: float | None) -> list[MotionTarget]:
    from luanti.services.arena_assign import assignments_for_sim

    rows = list(assignments_for_sim())
    if not rows:
        raise SystemExit("Keine Arena-Zuweisungen — zuerst Velo-Arena speichern.")
    targets: list[MotionTarget] = []
    for row in rows:
        if not row.device_id:
            continue
        speed = float(speed_override) if speed_override is not None else float(row.sim_rate_mps)
        targets.append(
            _resolve_device_target(
                row.device.name,
                speed_mps=speed,
                game_session_id=None,
                password=None,
            )
        )
    if not targets:
        raise SystemExit("Zuweisungen ohne Gerät — Geräte in der Velo-Arena setzen.")
    return targets


def _targets_from_toml(
    cfg: dict[str, Any],
    *,
    speed_override: float | None,
) -> list[MotionTarget]:
    lanes = cfg.get("lanes") or []
    if not lanes:
        raise SystemExit("TOML ohne [[lanes]] — oder --from-arena-assignments / --device nutzen.")
    global_speed = cfg.get("speed_mps")
    targets: list[MotionTarget] = []
    for entry in lanes:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("device") or "").strip()
        if not name:
            continue
        speed = speed_override
        if speed is None and entry.get("speed_mps") is not None:
            speed = float(entry["speed_mps"])
        elif speed is None and global_speed is not None:
            speed = float(global_speed)
        targets.append(
            _resolve_device_target(
                name,
                speed_mps=speed,
                game_session_id=(str(entry["game_session_id"]).strip() if entry.get("game_session_id") else None),
                password=(str(entry["password"]).strip() if entry.get("password") else None),
            )
        )
    if not targets:
        raise SystemExit("Keine gültigen [[lanes]] in der TOML.")
    return targets


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Publish continuous MQTT motion packets (ESP simulation) for Luanti arena. "
            "Chain: MQTT → mqtt_ingest → Redis → motion_bridge → mcc_bridge cart."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Prerequisites:\n"
            "  mosquitto, mqtt_ingest, luanti_motion_bridge;\n"
            "  Arena Init + binding; device API key + game_realtime_enabled;\n"
            "  optionally: python manage.py sync_mqtt_broker_acl\n"
        ),
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help=f"TOML config (default: {DEFAULT_CONFIG_FILE.name} if present)",
    )
    parser.add_argument(
        "--from-arena-assignments",
        action="store_true",
        help="Publish for all devices from Luanti Velo-Arena assignments",
    )
    parser.add_argument("--device", default="", help="Single device name")
    parser.add_argument("--speed", type=float, default=None, help="Speed m/s (overrides TOML/sim_rate)")
    parser.add_argument("--hz", type=float, default=None, help="Publish rate (default 10)")
    parser.add_argument("--duration", type=float, default=None, help="Stop after N seconds (0=forever)")
    parser.add_argument(
        "--host",
        default=None,
        help="MQTT host (default: internal plaintext broker, localhost:1883 on the host)",
    )
    parser.add_argument("--port", type=int, default=None, help="MQTT port (default 1883)")
    parser.add_argument(
        "--game-session-id",
        default=None,
        help="Override game_session_id (with --device)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Log envelopes, do not publish")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    _load_dotenv()
    args = _parse_args(argv)
    _setup_django()

    from django.conf import settings
    from iot.mqtt.motion_publish import (
        build_motion_envelope,
        publish_device_motion,
        resolve_motion_broker_host,
        resolve_motion_broker_port,
    )
    from iot.mqtt.topics import motion_topic

    cfg_path = args.config
    if cfg_path is None and DEFAULT_CONFIG_FILE.is_file():
        cfg_path = DEFAULT_CONFIG_FILE
    cfg = _load_toml(cfg_path) if cfg_path else {}

    if args.from_arena_assignments:
        targets = _targets_from_arena(speed_override=args.speed)
    elif (args.device or "").strip():
        targets = [
            _resolve_device_target(
                args.device,
                speed_mps=args.speed if args.speed is not None else cfg.get("speed_mps"),
                game_session_id=args.game_session_id,
                password=None,
            )
        ]
    else:
        targets = _targets_from_toml(cfg, speed_override=args.speed)

    hz = float(args.hz if args.hz is not None else cfg.get("hz") or 10.0)
    hz = max(0.5, min(hz, 50.0))
    interval = 1.0 / hz
    duration = args.duration
    if duration is None and cfg.get("duration_s") is not None:
        duration = float(cfg["duration_s"])
    duration = float(duration or 0.0)

    host = (args.host or cfg.get("mqtt_host") or resolve_motion_broker_host(prefer_client=False)).strip()
    port = int(
        args.port
        if args.port is not None
        else cfg.get("mqtt_port") or resolve_motion_broker_port(prefer_client=False)
    )

    print(f"MQTT {host}:{port}  hz={hz}  dry_run={args.dry_run}")
    print(f"Topic prefix: {getattr(settings, 'MQTT_TOPIC_PREFIX', 'mcc/device')}")
    for t in targets:
        print(
            f"  → {t.device_name} session={t.game_session_id} "
            f"speed={t.speed_mps:.2f} m/s topic={motion_topic(t.device_name)}"
        )

    started = time.monotonic()
    seq = 0
    try:
        while True:
            if duration > 0 and (time.monotonic() - started) >= duration:
                break
            seq = (seq + 1) % 1_000_000
            now_ms = int(time.time() * 1000)
            for target in targets:
                envelope = build_motion_envelope(
                    target.device_name,
                    target.game_session_id,
                    speed_mps=target.speed_mps,
                    seq=seq,
                    device_ts_ms=now_ms,
                )
                if args.dry_run:
                    print(f"[dry-run] {envelope}")
                    continue
                publish_device_motion(
                    target.device_name,
                    target.password,
                    envelope,
                    host=host,
                    port=port,
                    prefer_client=False,
                )
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0
    print("Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
