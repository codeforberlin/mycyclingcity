# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Mosquitto passwd/ACL sync as the web app user (no host root / no docker helper for hashing)."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from django.conf import settings

from iot.mqtt.topics import topic_prefix

logger = logging.getLogger(__name__)

MANIFEST_NAME = ".mcc_acl_manifest.json"
PW_ITERATIONS = 20000
PW_SALT_BYTES = 64
PW_DK_BYTES = 64


@dataclass(frozen=True)
class BrokerUserEntry:
    username: str
    password: str
    kind: str  # "ingest" | "device"


def cred_dir() -> Path:
    return Path(settings.MQTT_CREDENTIALS_DIR)


def manifest_path(directory: Path | None = None) -> Path:
    return (directory or cred_dir()) / MANIFEST_NAME


def hash_mosquitto_password(password: str, *, salt: bytes | None = None) -> str:
    """Mosquitto 2 `$7$` PBKDF2-HMAC-SHA512 (compatible with mosquitto_passwd)."""
    if salt is None:
        salt = secrets.token_bytes(PW_SALT_BYTES)
    if len(salt) != PW_SALT_BYTES:
        raise ValueError(f"salt must be {PW_SALT_BYTES} bytes")
    dk = hashlib.pbkdf2_hmac(
        "sha512",
        password.encode("utf-8"),
        salt,
        PW_ITERATIONS,
        dklen=PW_DK_BYTES,
    )
    return (
        f"$7${PW_ITERATIONS}$"
        f"{base64.b64encode(salt).decode('ascii')}$"
        f"{base64.b64encode(dk).decode('ascii')}"
    )


def fingerprint(entries: list[BrokerUserEntry]) -> str:
    payload = "\n".join(f"{e.username}\t{e.password}" for e in sorted(entries, key=lambda x: x.username))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def expected_entries(*, allow_ephemeral_ingest: bool = True) -> tuple[list[BrokerUserEntry], bool]:
    """Return (entries, ephemeral_ingest_password)."""
    from iot.models import DeviceConfiguration

    ingest_user = settings.MQTT_INGEST_USERNAME
    ingest_pass = settings.MQTT_INGEST_PASSWORD or settings.MQTT_PUBLISH_PASSWORD
    ephemeral = False
    if not ingest_pass:
        if not allow_ephemeral_ingest:
            raise ValueError("MQTT_INGEST_PASSWORD / MQTT_PUBLISH_PASSWORD not set")
        ingest_pass = secrets.token_urlsafe(24)
        ephemeral = True

    entries: list[BrokerUserEntry] = [
        BrokerUserEntry(username=ingest_user, password=ingest_pass, kind="ingest")
    ]
    for config in (
        DeviceConfiguration.objects.select_related("device")
        .exclude(device_specific_api_key__isnull=True)
        .exclude(device_specific_api_key="")
    ):
        name = config.device.name
        pwd = (config.device_specific_api_key or "").strip()
        if not name or not pwd:
            continue
        entries.append(BrokerUserEntry(username=name, password=pwd, kind="device"))
    return entries, ephemeral


def build_acl_text(entries: list[BrokerUserEntry]) -> str:
    prefix = topic_prefix()
    lines: list[str] = []
    for entry in entries:
        if entry.kind == "ingest":
            lines.append(f"user {entry.username}")
            lines.append(f"topic readwrite {prefix}/#")
            lines.append("")
            continue
        name = entry.username
        lines.append(f"user {name}")
        lines.append(f"topic write {prefix}/{name}/distance")
        lines.append(f"topic write {prefix}/{name}/motion")
        lines.append(f"topic write {prefix}/{name}/latency/pong")
        lines.append(f"topic read {prefix}/{name}/distance/ack")
        lines.append(f"topic read {prefix}/{name}/velos")
        lines.append(f"topic read {prefix}/{name}/latency/ping")
        lines.append("")
    return "\n".join(lines)


def build_passwd_text(entries: list[BrokerUserEntry]) -> str:
    lines = [f"{e.username}:{hash_mosquitto_password(e.password)}" for e in entries]
    return "\n".join(lines) + "\n"


def _atomic_write_text(path: Path, text: str, *, mode: int = 0o644) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, mode)
    tmp.replace(path)


def _write_manifest(directory: Path, entries: list[BrokerUserEntry]) -> None:
    data = {
        "fingerprint": fingerprint(entries),
        "user_count": len(entries),
        "usernames": sorted(e.username for e in entries),
        "synced_at": datetime.now(timezone.utc).isoformat(),
    }
    _atomic_write_text(manifest_path(directory), json.dumps(data, indent=2) + "\n", mode=0o644)


def _read_manifest(directory: Path) -> dict[str, Any] | None:
    path = manifest_path(directory)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def parse_acl_usernames(acl_text: str) -> set[str]:
    users: set[str] = set()
    for line in acl_text.splitlines():
        line = line.strip()
        if line.startswith("user "):
            users.add(line[5:].strip())
    return users


def broker_acl_status() -> dict[str, Any]:
    directory = cred_dir()
    passwd_path = directory / "passwd"
    acl_path = directory / "acl"
    reasons: list[str] = []
    entries, _ = expected_entries()
    expected_fp = fingerprint(entries)
    expected_users = {e.username for e in entries}
    manifest = _read_manifest(directory)

    writable = os.access(directory, os.W_OK) if directory.is_dir() else False
    if not directory.is_dir():
        reasons.append("credentials_dir_missing")
    elif not writable:
        reasons.append("credentials_dir_not_writable")

    if not passwd_path.is_file():
        reasons.append("passwd_missing")
    if not acl_path.is_file():
        reasons.append("acl_missing")

    acl_users: set[str] = set()
    if acl_path.is_file():
        try:
            acl_users = parse_acl_usernames(acl_path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            reasons.append("acl_unreadable")

    missing = sorted(expected_users - acl_users)
    extra = sorted(acl_users - expected_users)
    if missing:
        reasons.append("acl_missing_users")
    if extra:
        reasons.append("acl_extra_users")

    if not manifest:
        reasons.append("manifest_missing")
    elif manifest.get("fingerprint") != expected_fp:
        reasons.append("fingerprint_mismatch")

    needs_sync = bool(reasons)
    return {
        "needs_sync": needs_sync,
        "reasons": reasons,
        "expected_count": len(entries),
        "acl_user_count": len(acl_users),
        "missing_users": missing,
        "extra_users": extra,
        "writable": writable,
        "manifest": manifest,
        "passwd_exists": passwd_path.is_file(),
        "acl_exists": acl_path.is_file(),
        "cred_dir": str(directory),
    }


def _reload_mosquitto_sighup() -> dict[str, Any]:
    """Best-effort SIGHUP via docker.sock (no host sudo)."""
    sock = Path("/var/run/docker.sock")
    if not sock.exists():
        return {"ok": False, "skipped": True, "error": "docker_sock_missing"}
    try:
        from mgmt.services.server_runtime import _compose_cmd, resolve_backend

        if resolve_backend() != "compose":
            return {"ok": False, "skipped": True, "error": "backend_not_compose"}
        compose_cwd = Path(getattr(settings, "MCC_DOCKER_COMPOSE_DIR", settings.BASE_DIR))
        env = os.environ.copy()
        if Path("/.dockerenv").exists() and Path("/data/appl/mcc/.env").is_file():
            env.setdefault("MCC_DOTENV_PATH", "/data/appl/mcc/.env")
        ps = subprocess.run(
            _compose_cmd("ps", "-q", "mosquitto"),
            capture_output=True,
            text=True,
            timeout=15,
            cwd=str(compose_cwd),
            env=env,
        )
        cid = (ps.stdout or "").strip().splitlines()
        if ps.returncode != 0 or not cid:
            return {
                "ok": False,
                "error": (ps.stderr or ps.stdout or "mosquitto container not found").strip(),
            }
        container_id = cid[0].strip()
        docker_bin = getattr(settings, "MCC_DOCKER_BIN", "docker")
        kill = subprocess.run(
            [docker_bin, "kill", "--signal=HUP", container_id],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if kill.returncode != 0:
            return {"ok": False, "error": (kill.stderr or kill.stdout or "kill failed").strip()}
        return {"ok": True, "container_id": container_id[:12]}
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        return {"ok": False, "error": str(exc)}


def sync_broker_acl(*, reload_broker: bool = True) -> dict[str, Any]:
    """Write passwd + acl + manifest as the current process user."""
    directory = cred_dir()
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PermissionError(
            f"Cannot create MQTT credentials dir {directory} as uid {os.getuid()}: {exc}"
        ) from exc

    if not os.access(directory, os.W_OK):
        raise PermissionError(
            f"MQTT credentials dir {directory} is not writable for uid {os.getuid()} "
            "(no root fallback; fix ownership for the web app user)."
        )

    entries, ephemeral = expected_entries()
    passwd_path = directory / "passwd"
    acl_path = directory / "acl"
    try:
        _atomic_write_text(passwd_path, build_passwd_text(entries))
        _atomic_write_text(acl_path, build_acl_text(entries))
        _write_manifest(directory, entries)
    except OSError as exc:
        raise PermissionError(
            f"Cannot write Mosquitto credentials under {directory} as uid {os.getuid()}: {exc}"
        ) from exc

    reload_result: dict[str, Any] | None = None
    if reload_broker:
        reload_result = _reload_mosquitto_sighup()
        if not reload_result.get("ok"):
            logger.warning(
                "Mosquitto SIGHUP after ACL sync failed/skipped: %s",
                reload_result.get("error") or reload_result,
            )

    return {
        "ok": True,
        "passwd_path": str(passwd_path),
        "acl_path": str(acl_path),
        "user_count": len(entries),
        "ephemeral_ingest_password": ephemeral,
        "fingerprint": fingerprint(entries),
        "reload": reload_result,
    }


def maybe_sync_broker_acl_after_credential_change(*, reason: str = "") -> dict[str, Any] | None:
    """Best-effort sync after API key changes; never raises to callers."""
    try:
        result = sync_broker_acl(reload_broker=True)
        logger.info(
            "MQTT broker ACL auto-synced (%s): %s users",
            reason or "credential_change",
            result.get("user_count"),
        )
        return result
    except Exception as exc:
        logger.exception(
            "MQTT broker ACL auto-sync failed (%s): %s",
            reason or "credential_change",
            exc,
        )
        return {"ok": False, "error": str(exc)}
