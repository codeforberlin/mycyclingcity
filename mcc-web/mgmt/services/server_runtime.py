# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    server_runtime.py
# @author  Roland Rutz
# @note    This code was developed with the assistance of AI (LLMs).

"""
Server control backends for Admin GUI.

- host: scripts/mcc-web.sh (production, Gunicorn on the host)
- compose: docker compose restart/stop/start (DEV stack with Gunicorn in container)
"""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
from pathlib import Path
from typing import Any

import psutil
from django.conf import settings

logger = logging.getLogger(__name__)

BACKGROUND_ACTIONS = frozenset({"stop", "restart"})


def resolve_backend() -> str:
    configured = getattr(settings, "MCC_SERVER_CONTROL_BACKEND", "auto")
    if configured == "auto":
        return "compose" if Path("/.dockerenv").exists() else "host"
    return configured


def _host_script_path() -> Path:
    return Path(settings.BASE_DIR) / "scripts" / "mcc-web.sh"


def _compose_project_dir() -> Path:
    """Host checkout path for Compose bind mounts when Django runs in /app."""
    compose_dir = Path(getattr(settings, "MCC_DOCKER_COMPOSE_DIR", settings.BASE_DIR))
    if Path("/.dockerenv").exists():
        # Prefer explicit host path; avoid daemon resolving relative mounts to host /app.
        for candidate in (
            Path(getattr(settings, "MCC_LUANTI_HOST_MCC_WEB", "") or ""),
            Path("/data/appl/mcc/mcc-web"),
        ):
            if candidate.is_dir() and (candidate / "docker-compose.yml").is_file():
                return candidate
            # Host path may be invisible inside the container; still return it for --project-directory.
            if str(candidate) == "/data/appl/mcc/mcc-web":
                return candidate
    return compose_dir


def _compose_cmd(*args: str) -> list[str]:
    compose_dir = Path(getattr(settings, "MCC_DOCKER_COMPOSE_DIR", settings.BASE_DIR))
    project_dir = _compose_project_dir()
    docker_bin = getattr(settings, "MCC_DOCKER_BIN", "docker")
    compose_file = compose_dir / "docker-compose.yml"
    if not compose_file.is_file():
        compose_file = project_dir / "docker-compose.yml"
    cmd = [
        docker_bin,
        "compose",
        "--project-directory",
        str(project_dir),
        "-f",
        str(compose_file),
    ]
    prod_override = compose_dir / "docker-compose.prod.yml"
    use_prod = os.environ.get("MCC_DOCKER_PROD_OVERRIDE", "0") == "1"
    if use_prod and prod_override.is_file():
        cmd.extend(["-f", str(prod_override)])
    cmd.extend(args)
    return cmd


def compose_services() -> list[str]:
    services = getattr(settings, "MCC_DOCKER_COMPOSE_SERVICES", None)
    if services:
        return list(services)
    return ["web", "asgi"]


def compose_status_services() -> list[str]:
    """Services shown in Admin Server Control stack overview."""
    services = getattr(settings, "MCC_DOCKER_STATUS_SERVICES", None)
    if services:
        return list(services)
    return [
        "postgres",
        "redis",
        "web",
        "asgi",
        "mosquitto",
        "mqtt_ingest",
        "luanti-host",
    ]


def _compose_service_ok(state: str, health: str) -> bool:
    state_l = (state or "").lower()
    if "running" not in state_l:
        return False
    health_l = (health or "").lower()
    if health_l in {"unhealthy", "starting"}:
        return False
    return True


def _parse_compose_ps_output(stdout: str) -> list[dict[str, Any]]:
    text = (stdout or "").strip()
    if not text:
        return []
    objects: list[dict] = []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                objects = [o for o in parsed if isinstance(o, dict)]
        except json.JSONDecodeError:
            pass
    if not objects:
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                objects.append(obj)
    rows: list[dict[str, Any]] = []
    for obj in objects:
        name = str(obj.get("Service") or obj.get("service") or "")
        state = str(obj.get("State") or obj.get("state") or "")
        health = str(obj.get("Health") or obj.get("health") or "")
        if not name:
            continue
        rows.append(
            {
                "name": name,
                "state": state,
                "health": health,
                "running": "running" in state.lower(),
                "ok": _compose_service_ok(state, health),
            }
        )
    return rows


def fetch_compose_service_states(
    service_names: list[str] | None = None,
) -> dict[str, Any]:
    """
    Query docker compose ps --format json for the given services.
    Used by Server Control and Luanti Control (Daphne / motion profile).
    """
    backend = resolve_backend()
    if backend != "compose":
        return {"available": False, "backend": backend, "services": [], "error": ""}

    names = list(service_names or compose_status_services())
    if not names:
        return {"available": True, "backend": backend, "services": [], "error": ""}

    sock = Path("/var/run/docker.sock")
    if not sock.exists():
        return {
            "available": False,
            "backend": backend,
            "services": [],
            "error": "docker_sock_missing",
            "warning": "Docker socket not mounted (/var/run/docker.sock).",
        }

    # cwd must exist in this process (/app); host path only via --project-directory.
    compose_cwd = Path(getattr(settings, "MCC_DOCKER_COMPOSE_DIR", settings.BASE_DIR))
    env = os.environ.copy()
    env.setdefault("MCC_CONTAINER_UID", str(os.getuid()))
    env.setdefault("MCC_CONTAINER_GID", str(os.getgid()))
    if Path("/.dockerenv").exists() and Path("/data/appl/mcc/.env").is_file():
        env.setdefault("MCC_DOTENV_PATH", "/data/appl/mcc/.env")
    try:
        result = subprocess.run(
            _compose_cmd("ps", "--format", "json", *names),
            capture_output=True,
            text=True,
            timeout=15,
            cwd=str(compose_cwd),
            env=env,
        )
    except FileNotFoundError:
        return {
            "available": False,
            "backend": backend,
            "services": [],
            "error": "docker_cli_missing",
        }
    except subprocess.TimeoutExpired:
        return {
            "available": False,
            "backend": backend,
            "services": [],
            "error": "docker_compose_timeout",
        }

    rows = _parse_compose_ps_output(result.stdout)
    by_name = {r["name"]: r for r in rows}
    ordered: list[dict[str, Any]] = []
    for name in names:
        if name in by_name:
            ordered.append(by_name[name])
        else:
            ordered.append(
                {
                    "name": name,
                    "state": "not created",
                    "health": "",
                    "running": False,
                    "ok": False,
                }
            )
    payload: dict[str, Any] = {
        "available": True,
        "backend": backend,
        "services": ordered,
        "returncode": result.returncode,
    }
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()
        payload["error"] = err or f"docker compose ps exit {result.returncode}"
    return payload


def get_compose_stack_overview() -> dict[str, Any]:
    """Full stack status for Admin Server Control."""
    return fetch_compose_service_states(compose_status_services())


def get_status() -> dict[str, Any]:
    backend = resolve_backend()
    if backend == "compose":
        return _compose_status()
    return _host_status()


def _host_status() -> dict[str, Any]:
    script_path = _host_script_path()
    if not script_path.exists():
        return {"running": False, "error": "Script not found", "backend": "host"}

    try:
        result = subprocess.run(
            [str(script_path), "status"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        output = result.stdout + result.stderr
        pid = None
        if "/data/appl/mcc" in str(settings.BASE_DIR) or os.environ.get("MCC_ENV") == "production":
            pidfile = Path("/data/var/mcc/tmp/mcc-web.pid")
        else:
            pidfile = Path(settings.BASE_DIR) / "data" / "tmp" / "mcc-web.pid"
        if pidfile.is_file():
            try:
                pid = pidfile.read_text(encoding="utf-8").strip()
            except OSError:
                pass
        return {
            "running": result.returncode == 0,
            "pid": pid,
            "output": output,
            "backend": "host",
            "script_path": str(script_path),
        }
    except Exception as exc:
        return {"running": False, "error": str(exc), "backend": "host"}


def _gunicorn_pid_in_container() -> int | None:
    try:
        proc = psutil.Process(1)
        cmdline = " ".join(proc.cmdline()).lower()
        if "gunicorn" in cmdline:
            return 1
    except (psutil.Error, ProcessLookupError):
        pass
    return None


def _compose_status() -> dict[str, Any]:
    gunicorn_pid = _gunicorn_pid_in_container()
    output_lines = []
    running = gunicorn_pid is not None

    sock = Path("/var/run/docker.sock")
    if not sock.exists():
        output_lines.append("Docker socket not mounted (/var/run/docker.sock).")
        return {
            "running": running,
            "pid": str(gunicorn_pid) if gunicorn_pid else None,
            "output": "\n".join(output_lines),
            "backend": "compose",
            "warning": "docker_sock_missing",
        }

    try:
        result = subprocess.run(
            _compose_cmd("ps", *compose_services()),
            capture_output=True,
            text=True,
            timeout=15,
            cwd=str(getattr(settings, "MCC_DOCKER_COMPOSE_DIR", settings.BASE_DIR)),
        )
        output_lines.append(result.stdout.strip())
        if result.stderr.strip():
            output_lines.append(result.stderr.strip())
        if result.returncode != 0:
            output_lines.append(f"docker compose ps exit code: {result.returncode}")
    except FileNotFoundError:
        output_lines.append(
            "Docker CLI not available in container. Mount host /usr/bin/docker "
            "or set MCC_DOCKER_BIN."
        )
    except subprocess.TimeoutExpired:
        output_lines.append("docker compose ps timed out.")

    return {
        "running": running,
        "pid": str(gunicorn_pid) if gunicorn_pid else None,
        "output": "\n".join(output_lines),
        "backend": "compose",
    }


def _run_compose_sync(action: str) -> dict[str, Any]:
    services = compose_services()
    compose_dir = Path(getattr(settings, "MCC_DOCKER_COMPOSE_DIR", settings.BASE_DIR))

    if action == "reload":
        pid = _gunicorn_pid_in_container()
        if pid is None:
            return {
                "success": False,
                "output": "Gunicorn master (PID 1) not found in this container.",
            }
        os.kill(pid, signal.SIGHUP)
        return {
            "success": True,
            "output": f"Sent SIGHUP to Gunicorn master (PID {pid}).",
            "status": _compose_status(),
        }

    if action == "status":
        status = _compose_status()
        return {
            "success": status.get("running", False),
            "output": status.get("output", ""),
            "status": status,
        }

    if action not in {"start", "stop", "restart"}:
        return {"success": False, "output": f"Unknown action: {action}"}

    cmd = _compose_cmd(action, *services)
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=120 if action == "restart" else 60,
        cwd=str(compose_dir),
    )
    output = (result.stdout + result.stderr).strip()
    ok = result.returncode == 0
    payload = {
        "success": ok,
        "output": output or f"docker compose {action} finished (code {result.returncode})",
        "returncode": result.returncode,
    }
    if ok and action == "start":
        payload["status"] = _compose_status()
    return payload


def _run_host_sync(action: str) -> dict[str, Any]:
    script_path = _host_script_path()
    if not script_path.is_file():
        return {"success": False, "output": f"Script not found: {script_path}"}

    if not os.access(script_path, os.X_OK):
        return {"success": False, "output": "Script is not executable"}

    timeout = 120 if action == "restart" else 30
    result = subprocess.run(
        [str(script_path), action],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    output = result.stdout + result.stderr
    payload: dict[str, Any] = {
        "success": result.returncode == 0,
        "output": output,
        "returncode": result.returncode,
    }
    if payload["success"]:
        payload["status"] = _host_status()
    return payload


def spawn_background_host_action(action: str, log_path: Path) -> None:
    script_path = _host_script_path()
    with open(log_path, "a", encoding="utf-8") as log_handle:
        log_handle.write(f"\n--- {action} started (host backend) ---\n")
        log_handle.flush()
        subprocess.Popen(
            [str(script_path), action],
            stdout=log_handle,
            stderr=log_handle,
            start_new_session=True,
            close_fds=True,
        )


def spawn_background_compose_action(action: str, log_path: Path) -> None:
    cmd = _compose_cmd(action, *compose_services())
    compose_dir = Path(getattr(settings, "MCC_DOCKER_COMPOSE_DIR", settings.BASE_DIR))
    with open(log_path, "a", encoding="utf-8") as log_handle:
        log_handle.write(f"\n--- {action} started (compose backend) ---\n")
        log_handle.write(f"Command: {' '.join(cmd)}\n")
        log_handle.flush()
        subprocess.Popen(
            cmd,
            stdout=log_handle,
            stderr=log_handle,
            start_new_session=True,
            close_fds=True,
            cwd=str(compose_dir),
        )


def run_action(action: str, *, username: str) -> dict[str, Any]:
    """
    Execute a server control action. Returns a dict for JsonResponse (no HTTP layer).
    """
    if action not in {"start", "stop", "restart", "reload", "status"}:
        return {"success": False, "output": "Invalid action", "http_status": 400}

    backend = resolve_backend()
    logger.info(
        "Server action backend=%s action=%s user=%s",
        backend,
        action,
        username,
    )

    if backend == "compose" and action in BACKGROUND_ACTIONS:
        log_path = settings.LOGS_DIR / "server_action.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as log_handle:
            log_handle.write(f"\n--- {action} requested by {username} (compose) ---\n")
        spawn_background_compose_action(action, log_path)
        return {
            "success": True,
            "message": f'Action "{action}" started in background (Docker Compose)',
            "output": f"Services: {', '.join(compose_services())}. Log: {log_path}",
            "http_status": 202,
            "backend": backend,
        }

    if backend == "host" and action in BACKGROUND_ACTIONS:
        log_path = settings.LOGS_DIR / "server_action.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as log_handle:
            log_handle.write(f"\n--- {action} started by {username} ---\n")
        spawn_background_host_action(action, log_path)
        return {
            "success": True,
            "message": f'Action "{action}" started in background',
            "output": f"Details in {log_path}",
            "http_status": 202,
            "backend": backend,
        }

    if backend == "compose":
        payload = _run_compose_sync(action)
    else:
        payload = _run_host_sync(action)

    payload["backend"] = backend
    if payload.get("success"):
        payload.setdefault("message", f'Action "{action}" completed successfully')
        payload["http_status"] = 200
    else:
        payload.setdefault("error", f'Action "{action}" failed')
        payload["http_status"] = 500
    return payload