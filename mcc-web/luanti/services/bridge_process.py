# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from django.conf import settings
from django.utils.translation import gettext_lazy as _


def _data_dir() -> Path:
    return Path(getattr(settings, "DATA_DIR", settings.BASE_DIR / "data"))


def _tmp_dir() -> Path:
    path = _data_dir() / "tmp"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _log_dir() -> Path:
    path = _data_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _pid_path(process_key: str) -> Path:
    return _tmp_dir() / f"{process_key}.pid"


def _manage_command_for_script(script_name: str) -> str | None:
    return {
        "luanti_ws_bridge.sh": "run_luanti_ws_bridge",
        "luanti_motion_bridge.sh": "run_luanti_motion_bridge",
        "luanti_arena_sim.sh": "run_luanti_arena_sim",
    }.get(script_name)


def _process_key_for_script(script_name: str) -> str:
    return script_name.replace(".sh", "")


def _pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def bridge_status(process_key: str) -> dict[str, Any]:
    pid_path = _pid_path(process_key)
    if not pid_path.is_file():
        return {"running": False, "output": "", "pid": None}
    try:
        pid = int(pid_path.read_text().strip())
    except ValueError:
        return {"running": False, "output": _("Ungültige PID-Datei"), "pid": None}
    if not _pid_running(pid):
        return {"running": False, "output": "", "pid": pid}
    return {"running": True, "output": f"pid={pid}", "pid": pid}


def _start_manage_command(process_key: str, manage_cmd: str) -> dict[str, Any]:
    if bridge_status(process_key).get("running"):
        pid = bridge_status(process_key).get("pid")
        return {
            "ok": False,
            "error": _("Prozess läuft bereits (PID %(pid)s)") % {"pid": pid},
            "running": True,
        }
    manage_py = Path(settings.BASE_DIR) / "manage.py"
    log_names = {
        "luanti_ws_bridge": "luanti-ws-bridge.log",
        "luanti_motion_bridge": "luanti-motion-bridge.log",
        "luanti_arena_sim": "luanti-arena-sim.log",
    }
    log_file = _log_dir() / log_names.get(process_key, f"{process_key}.log")
    env = os.environ.copy()
    env.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    log_handle = open(log_file, "a", encoding="utf-8")  # noqa: SIM115
    try:
        proc = subprocess.Popen(
            [sys.executable, str(manage_py), manage_cmd],
            cwd=str(settings.BASE_DIR),
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            env=env,
            start_new_session=True,
        )
    except OSError as exc:
        log_handle.close()
        return {"ok": False, "error": str(exc), "running": False}
    log_handle.close()
    time.sleep(1.0)
    if proc.poll() is not None:
        tail = ""
        if log_file.is_file():
            lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
            tail = "\n".join(lines[-12:])
        return {
            "ok": False,
            "error": tail or _("Prozess ist sofort beendet (Exit %(code)s)") % {"code": proc.returncode},
            "running": False,
            "output": tail,
        }
    _pid_path(process_key).write_text(str(proc.pid), encoding="utf-8")
    return {
        "ok": True,
        "running": True,
        "output": _("Gestartet (PID %(pid)s). Log: %(log)s")
        % {"pid": proc.pid, "log": log_file},
        "pid": proc.pid,
    }


def _stop_process(process_key: str) -> dict[str, Any]:
    status = bridge_status(process_key)
    if not status.get("running"):
        _pid_path(process_key).unlink(missing_ok=True)
        return {"ok": True, "running": False, "output": _("Prozess war nicht aktiv.")}
    pid = int(status["pid"])
    try:
        os.killpg(pid, signal.SIGTERM)
    except (OSError, ProcessLookupError):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    for _attempt in range(10):
        if not _pid_running(pid):
            _pid_path(process_key).unlink(missing_ok=True)
            return {"ok": True, "running": False, "output": _("Prozess gestoppt.")}
        time.sleep(0.5)
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        os.kill(pid, signal.SIGKILL)
    _pid_path(process_key).unlink(missing_ok=True)
    return {"ok": True, "running": False, "output": _("Prozess beendet (SIGKILL).")}


def _status_process(process_key: str) -> dict[str, Any]:
    status = bridge_status(process_key)
    if status.get("running"):
        return {
            "ok": True,
            "running": True,
            "output": _("Läuft (PID %(pid)s)") % {"pid": status.get("pid")},
            "pid": status.get("pid"),
        }
    return {"ok": True, "running": False, "output": _("Nicht aktiv")}


_COMPOSE_SERVICE_FOR_BRIDGE: dict[str, str] = {
    "luanti_ws_bridge": "luanti_ws_bridge",
    "luanti_motion_bridge": "luanti_motion_bridge",
}


def bridge_running_in_compose(process_key: str) -> bool:
    service = _COMPOSE_SERVICE_FOR_BRIDGE.get(process_key)
    if not service:
        return False
    from mgmt.services.server_runtime import fetch_compose_service_states

    payload = fetch_compose_service_states([service])
    if not payload.get("available"):
        return False
    for row in payload.get("services", []):
        if row.get("running"):
            return True
    return False


def is_bridge_active(process_key: str) -> bool:
    return bool(bridge_status(process_key).get("running")) or bridge_running_in_compose(process_key)


def _compose_bridge_available() -> bool:
    """True when docker compose can manage Luanti companion services."""
    compose_dir = Path(getattr(settings, "MCC_DOCKER_COMPOSE_DIR", settings.BASE_DIR))
    if not (compose_dir / "docker-compose.yml").is_file():
        return False
    docker_bin = getattr(settings, "MCC_DOCKER_BIN", "docker")
    try:
        proc = subprocess.run(
            [docker_bin, "compose", "version"],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def _run_compose_bridge(process_key: str, action: str, *, timeout: int = 90) -> dict[str, Any] | None:
    """Start/stop/status a mapped Compose companion; None if not applicable."""
    service = _COMPOSE_SERVICE_FOR_BRIDGE.get(process_key)
    if not service or action not in {"start", "stop", "status"}:
        return None
    if not _compose_bridge_available():
        return None
    from mgmt.services.server_runtime import _compose_cmd, fetch_compose_service_states

    if action == "status":
        running = bridge_running_in_compose(process_key) or bool(
            bridge_status(process_key).get("running")
        )
        return {
            "ok": True,
            "running": running,
            "output": _("Läuft (Compose)") if running else _("Nicht aktiv"),
            "pid": bridge_status(process_key).get("pid"),
        }

    env = os.environ.copy()
    env.setdefault("MCC_CONTAINER_UID", str(os.getuid()))
    env.setdefault("MCC_CONTAINER_GID", str(os.getgid()))
    if Path("/.dockerenv").exists() and Path("/data/appl/mcc/.env").is_file():
        env.setdefault("MCC_DOTENV_PATH", "/data/appl/mcc/.env")
    env_file_args: list[str] = []
    for candidate in (
        Path("/data/appl/mcc/compose.env"),
        Path("/data/appl/mcc/.env"),
    ):
        if candidate.is_file():
            env_file_args = ["--env-file", str(candidate)]
            break
    if action == "start":
        cmd = _compose_cmd(*env_file_args, "up", "-d", service)
    else:
        cmd = _compose_cmd(*env_file_args, "stop", service)
    try:
        # cwd must exist in this process (/app); host path is only --project-directory.
        cwd = Path(getattr(settings, "MCC_DOCKER_COMPOSE_DIR", settings.BASE_DIR))
        if not cwd.is_dir():
            cwd = Path(".")
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(cwd),
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": _("Timeout"), "running": False}
    except OSError as exc:
        return {"ok": False, "error": str(exc), "running": False}
    out = (proc.stdout or "") + (proc.stderr or "")
    running = bridge_running_in_compose(process_key)
    if action == "stop":
        # Also stop a leftover host manage.py process if present.
        _stop_process(process_key)
        running = bridge_running_in_compose(process_key) or bool(
            bridge_status(process_key).get("running")
        )
    ok = proc.returncode == 0
    if action == "start":
        # compose up can race; re-check service state
        payload = fetch_compose_service_states([service])
        running = any(row.get("running") for row in payload.get("services", []))
        ok = ok and running
    return {
        "ok": ok,
        "running": running,
        "output": out.strip() or (_("Läuft (Compose)") if running else _("Gestoppt")),
        "error": "" if ok else out.strip() or _("Fehlgeschlagen"),
        "pid": bridge_status(process_key).get("pid"),
    }


def ensure_bridge_running(script_name: str) -> dict[str, Any]:
    """Start the bridge (Compose companion preferred, else manage.py subprocess)."""
    process_key = _process_key_for_script(script_name)
    if is_bridge_active(process_key):
        status = bridge_status(process_key)
        return {
            "ok": True,
            "running": True,
            "started": False,
            "pid": status.get("pid"),
            "output": status,
        }
    result = run_bridge_script(script_name, "start")
    result["started"] = bool(result.get("ok") and result.get("running"))
    return result


def run_bridge_script(script_name: str, action: str, *, timeout: int = 30) -> dict[str, Any]:
    manage_cmd = _manage_command_for_script(script_name)
    process_key = _process_key_for_script(script_name)

    compose_result = _run_compose_bridge(process_key, action, timeout=max(timeout, 90))
    if compose_result is not None:
        return compose_result

    if manage_cmd:
        if action == "start":
            return _start_manage_command(process_key, manage_cmd)
        if action == "stop":
            return _stop_process(process_key)
        if action == "status":
            return _status_process(process_key)

    # Fallback: host shell script (luanti-host / classic Gunicorn)
    script = Path(settings.BASE_DIR) / "scripts" / script_name
    if not script.is_file():
        return {"ok": False, "error": _("Script nicht gefunden: %(name)s") % {"name": script_name}}
    try:
        proc = subprocess.run(
            [str(script), action],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=os.environ.copy(),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": _("Timeout")}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    out = (proc.stdout or "") + (proc.stderr or "")
    ok = proc.returncode == 0
    status = bridge_status(process_key)
    return {
        "ok": ok,
        "running": status.get("running"),
        "output": out,
        "error": "" if ok else out.strip() or _("Fehlgeschlagen"),
        "pid": status.get("pid"),
    }