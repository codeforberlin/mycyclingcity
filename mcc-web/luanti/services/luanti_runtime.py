# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    luanti_runtime.py
# @note    Start/stop Luanti from Admin when Gunicorn runs in Docker (host chroot).

"""
Luanti server control backends for Admin GUI.

- host: scripts/luanti_server.sh in the same environment as Django (production Gunicorn on host)
- compose_host: from inside the web container, run luanti_server.sh on the host via a one-shot
  Docker helper (--network/--pid host, host bind mounts). Chroot cannot deliver SIGTERM to Luanti.
"""

from __future__ import annotations

import getpass
import os
import shlex
import subprocess
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management import call_command


def resolve_backend() -> str:
    configured = getattr(settings, "MCC_LUANTI_CONTROL_BACKEND", "auto")
    if configured == "auto":
        return "compose_host" if Path("/.dockerenv").exists() else "host"
    return configured


def _script_path() -> Path:
    return Path(settings.BASE_DIR) / "scripts" / "luanti_server.sh"


def _path_from_findmnt(bind_target: Path) -> Path | None:
    """Host directory for a bind-mounted path (e.g. /app in the web container)."""
    try:
        result = subprocess.run(
            ["findmnt", "-T", str(bind_target), "-o", "SOURCE", "-n"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    source = (result.stdout or "").strip()
    if not source:
        return None
    # btrfs/ext4 bind: /dev/nvme0n1p1[/appl/mcc/mcc-web-1.7.1] — host path may be unreadable from /app.
    if "[/" in source and source.endswith("]"):
        rel = source[source.index("[/") + 1 : -1]
        for prefix in ("/data", ""):
            return Path(f"{prefix}{rel}") if prefix else Path(rel)
    if source.startswith("/") and not source.startswith("/dev/"):
        return Path(source)
    return None


def _host_mcc_web_dir() -> Path | None:
    """Host path to mcc-web for chroot luanti_server.sh (not in-container /app)."""
    override = (getattr(settings, "MCC_LUANTI_HOST_MCC_WEB", "") or "").strip()
    if override:
        return Path(override)

    base = Path(settings.BASE_DIR)
    from_findmnt = _path_from_findmnt(base)
    if from_findmnt is not None:
        return from_findmnt

    # Prod web image: CODE_DIR is /app; host checkout is outside the container.
    if Path("/.dockerenv").exists():
        return Path("/data/appl/mcc/mcc-web")

    app_dir = Path(getattr(settings, "APP_DIR", "") or "")
    # Only /data/appl/mcc + symlink mcc-web — not APP_DIR=/app + "mcc-web".
    if app_dir.parts and str(app_dir).startswith("/data/appl/mcc"):
        host_web = app_dir / "mcc-web"
        if (host_web / "scripts" / "luanti_server.sh").is_file():
            return host_web

    if (base / "scripts" / "luanti_server.sh").is_file():
        return base
    return None


def _luanti_env_subprocess() -> dict[str, str]:
    """Environment when Django runs the script locally (host Gunicorn)."""
    env = os.environ.copy()
    env["MCC_LUANTI_SERVER_DIR"] = str(getattr(settings, "MCC_LUANTI_SERVER_DIR", "") or "")
    env["MCC_LUANTI_SERVER_PIDFILE"] = str(
        getattr(settings, "MCC_LUANTI_SERVER_PIDFILE", "") or ""
    )
    env["MCC_LUANTI_SERVER_LOG"] = str(getattr(settings, "MCC_LUANTI_SERVER_LOG", "") or "")
    env["MCC_LUANTI_WORLD"] = str(
        getattr(settings, "MCC_LUANTI_WORLD", "mycyclingcity") or "mycyclingcity"
    )
    env["MCC_LUANTI_CONFIG"] = str(getattr(settings, "MCC_LUANTI_CONFIG", "") or "")
    env["MCC_LUANTI_BIN_NAME"] = str(
        getattr(settings, "MCC_LUANTI_BIN_NAME", "luantiserver") or "luantiserver"
    )
    env["MCC_LUANTI_STOP_WAIT"] = str(getattr(settings, "MCC_LUANTI_STOP_WAIT", 30))
    return env


def _prepare_shutdown_in_django() -> str:
    """Run session save while Gunicorn/Django is up (compose helper cannot run host venv)."""
    wait_s = int(os.environ.get("MCC_LUANTI_PREPARE_WAIT", "25") or 25)
    try:
        call_command("luanti_prepare_shutdown", wait=wait_s)
        return "prepare: ok (via Django in web container)\n"
    except Exception as exc:  # noqa: BLE001
        return f"Warning: luanti_prepare_shutdown in web container failed: {exc}\n"


def _luanti_env_for_host_script() -> dict[str, str]:
    """Environment for luanti_server.sh on the host (no container /app paths)."""
    env = _luanti_env_subprocess()
    for path_key in ("MCC_LUANTI_SERVER_PIDFILE", "MCC_LUANTI_SERVER_LOG"):
        path_val = str(env.get(path_key, "") or "")
        if not path_val.startswith("/data/"):
            env.pop(path_key, None)
    return env


def _luanti_env_inline() -> str:
    parts = []
    for key, value in _luanti_env_for_host_script().items():
        if key.startswith("MCC_LUANTI_"):
            parts.append(f"{key}={shlex.quote(value)}")
    return " ".join(parts)


def _compose_dir() -> Path:
    """Compose file directory as seen by this process (often /app in the web container)."""
    return Path(getattr(settings, "MCC_DOCKER_COMPOSE_DIR", settings.BASE_DIR))


def _compose_project_dir() -> Path:
    """
    Host path for Compose project directory (relative bind mounts like .:/app).

    Inside the web container BASE_DIR is /app; if that is used as the project dir,
    the Docker daemon bind-mounts host /app (empty) and companions crash with
    missing manage.py.
    """
    if Path("/.dockerenv").exists():
        host_web = _host_mcc_web_dir()
        if host_web is not None:
            return host_web
    return _compose_dir()


def _compose_file_path() -> Path:
    """Compose YAML path readable by the Docker CLI in this environment."""
    local = _compose_dir() / "docker-compose.yml"
    if local.is_file():
        return local
    return _compose_project_dir() / "docker-compose.yml"


def _compose_prefix() -> list[str]:
    docker_bin = getattr(settings, "MCC_DOCKER_BIN", "docker")
    prefix = [
        docker_bin,
        "compose",
        "--project-directory",
        str(_compose_project_dir()),
        "-f",
        str(_compose_file_path()),
    ]
    # Match running DEV stack when HIL override is enabled (env) and file is visible.
    if os.environ.get("MCC_DOCKER_HIL_OVERRIDE", "0") == "1":
        hil_client = _compose_dir() / "docker-compose.hil.override.yml"
        if hil_client.is_file():
            prefix.extend(["-f", str(hil_client)])
    return prefix


def _compose_subprocess_env() -> dict[str, str]:
    """Env for `docker compose` interpolation when invoked from the web container."""
    env = os.environ.copy()
    # Required by docker-compose.yml user: "${MCC_CONTAINER_UID:?...}"
    # Force non-empty values (empty string still fails Compose :? interpolation).
    if not str(env.get("MCC_CONTAINER_UID") or "").strip():
        env["MCC_CONTAINER_UID"] = str(os.getuid())
    if not str(env.get("MCC_CONTAINER_GID") or "").strip():
        env["MCC_CONTAINER_GID"] = str(os.getgid())
    # Service env_file must be a host path the daemon can open.
    if Path("/.dockerenv").exists():
        host_dotenv = Path("/data/appl/mcc/.env")
        if host_dotenv.is_file():
            env.setdefault("MCC_DOTENV_PATH", str(host_dotenv))
    return env


def _compose_env_file_args() -> list[str]:
    """--env-file for Compose variable interpolation (POSTGRES_*, optional UID)."""
    # Prefer compose.env (has MCC_CONTAINER_UID); fall back to app .env + subprocess env UID.
    candidates = [
        Path(os.environ.get("MCC_COMPOSE_ENV_FILE", "") or ""),
        Path("/data/appl/mcc/compose.env"),
        Path("/data/appl/mcc/.env"),
        _compose_dir() / ".env",
    ]
    for path in candidates:
        if path.is_file():
            return ["--env-file", str(path)]
    return []


def _luanti_sidecar_running() -> bool:
    try:
        result = subprocess.run(
            _compose_prefix() + _compose_env_file_args() + ["ps", "-q", "luanti-host"],
            capture_output=True,
            text=True,
            timeout=15,
            # cwd must exist in this process; project dir is a host path via --project-directory.
            cwd=str(_compose_dir()),
            env=_compose_subprocess_env(),
        )
        return result.returncode == 0 and bool((result.stdout or "").strip())
    except (OSError, subprocess.SubprocessError):
        return False


def _compose_host_env_file() -> Path | None:
    for raw in (
        os.environ.get("MCC_DOTENV_PATH", ""),
        "/data/appl/mcc/.env",
        str(getattr(settings, "ENV_FILE", "") or ""),
    ):
        if raw:
            path = Path(raw)
            if path.is_file():
                return path
    return None


def luanti_host_run_user() -> str:
    """POSIX user on the host for runuser inside chroot (cbm-srv1: mccweb, not a fixed dev name)."""
    explicit = str(getattr(settings, "MCC_LUANTI_HOST_RUN_USER", "") or "").strip()
    if explicit:
        return explicit
    from_env = os.environ.get("MCC_LUANTI_HOST_RUN_USER", "").strip()
    if from_env:
        return from_env
    try:
        return getpass.getuser()
    except (KeyError, OSError):
        # Container runs as numeric UID (no /etc/passwd entry).
        return os.environ.get("USER", "mccweb")


def _compose_host_inner(action: str, host_web: Path, host_script: Path) -> str:
    exports = _luanti_env_inline()
    skip_prepare = " MCC_LUANTI_SKIP_PREPARE=1" if action in ("stop", "restart") else ""
    # Companions are managed from the web container (see _sync_luanti_companions).
    # Nested docker compose via chroot hangs and causes Admin fetch NetworkError.
    skip_companions = " MCC_LUANTI_SKIP_COMPANIONS=1"
    detach = " MCC_LUANTI_START_DETACH=setsid" if action in ("start", "restart") else ""
    return (
        f"cd {shlex.quote(str(host_web))} && {exports}{skip_prepare}{skip_companions}{detach} "
        f"bash {shlex.quote(str(host_script))} {shlex.quote(action)}"
    )


def _luanti_companion_services() -> list[str]:
    raw = (
        os.environ.get("MCC_DOCKER_LUANTI_COMPANION_SERVICES")
        or getattr(settings, "MCC_DOCKER_LUANTI_COMPANION_SERVICES", "")
        or "luanti_ws_bridge luanti_motion_bridge luanti_arena_race"
    )
    return [s for s in str(raw).split() if s]


def _sync_luanti_companions(action: str, *, timeout: int = 90) -> str:
    """
    Start/stop Luanti companion containers from the web container via docker compose.

    Avoids nested docker (web → luanti-host chroot → mcc-docker.sh), which can hang
    the Admin request until the browser shows NetworkError.
    """
    if action not in {"start", "stop"}:
        return ""
    services = _luanti_companion_services()
    if not services:
        return ""
    notes: list[str] = []
    if action == "start":
        try:
            from luanti.services.ws_policy import set_ws_listener_enabled

            set_ws_listener_enabled(True)
        except Exception as exc:  # noqa: BLE001
            notes.append(f"Warning: enable WS listener failed: {exc}")
        cmd = _compose_prefix() + _compose_env_file_args() + ["up", "-d", *services]
    else:
        cmd = _compose_prefix() + _compose_env_file_args() + ["stop", *services]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            # cwd must exist here (/app); host checkout is only for --project-directory.
            cwd=str(_compose_dir()),
            env=_compose_subprocess_env(),
            check=False,
        )
    except subprocess.TimeoutExpired:
        notes.append(f"Warning: luanti companions {action} timed out")
        return "\n".join(notes) + "\n"
    except OSError as exc:
        notes.append(f"Warning: luanti companions {action} failed: {exc}")
        return "\n".join(notes) + "\n"
    out = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if proc.returncode != 0:
        notes.append(f"Warning: luanti companions {action} exit {proc.returncode}: {out}")
    elif out:
        notes.append(f"companions {action}:\n{out}")
    else:
        notes.append(f"companions {action}: ok")
    return "\n".join(notes) + "\n"


def _compose_exec_luanti_cmd(action: str) -> list[str] | None:
    host_web = _host_mcc_web_dir()
    if host_web is None:
        return None
    host_script = host_web / "scripts" / "luanti_server.sh"
    run_user = luanti_host_run_user()
    inner = _compose_host_inner(action, host_web, host_script)
    return [
        *_compose_prefix(),
        *_compose_env_file_args(),
        "exec",
        "-T",
        "luanti-host",
        "chroot",
        "/host",
        "runuser",
        "-u",
        run_user,
        "--",
        "bash",
        "-lc",
        inner,
    ]


def _compose_host_docker_cmd(action: str) -> list[str] | None:
    host_web = _host_mcc_web_dir()
    if host_web is None:
        return None
    host_script = host_web / "scripts" / "luanti_server.sh"
    in_container = Path("/.dockerenv").exists()
    if in_container:
        if not _script_path().is_file():
            return None
    elif not host_script.is_file():
        return None
    docker_bin = getattr(settings, "MCC_DOCKER_BIN", "docker")
    image = getattr(settings, "MCC_LUANTI_CHROOT_IMAGE", "debian:bookworm-slim")
    run_user = luanti_host_run_user()
    inner = _compose_host_inner(action, host_web, host_script)
    privileged = bool(getattr(settings, "MCC_LUANTI_DOCKER_PRIVILEGED", True))
    cmd: list[str] = [docker_bin, "run", "--rm"]
    if privileged:
        cmd.append("--privileged")
    cmd.extend(
        [
            "--network",
            "host",
            "--pid",
            "host",
            "-v",
            "/:/host",
            image,
            "chroot",
            "/host",
            "runuser",
            "-u",
            run_user,
            "--",
            "bash",
            "-lc",
            inner,
        ]
    )
    return cmd


def _parse_action_result(action: str, returncode: int, output: str) -> dict[str, Any]:
    running = action == "status" and returncode == 0
    if action in ("start", "restart"):
        running = returncode == 0
    if action == "stop":
        running = False
    ok = returncode == 0
    return {
        "ok": ok,
        "running": running,
        "output": output.strip(),
        "error": "" if ok else output.strip(),
        "backend": resolve_backend(),
    }


def _run_host_script(action: str, *, timeout: int) -> dict[str, Any]:
    script_path = _script_path()
    if not script_path.is_file():
        return {
            "ok": False,
            "running": False,
            "error": "Script not found",
            "output": "",
            "backend": "host",
        }
    if not os.access(script_path, os.X_OK):
        return {
            "ok": False,
            "running": False,
            "error": "Script not executable",
            "output": "",
            "backend": "host",
        }
    try:
        result = subprocess.run(
            [str(script_path), action],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_luanti_env_subprocess(),
        )
        output = (result.stdout or "") + (result.stderr or "")
        payload = _parse_action_result(action, result.returncode, output)
        payload["backend"] = "host"
        return payload
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "running": False,
            "error": "Timeout",
            "output": "Timeout",
            "backend": "host",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "running": False,
            "error": str(exc),
            "output": str(exc),
            "backend": "host",
        }


def _run_compose_host_script(
    action: str, *, timeout: int, _skip_prepare: bool = False
) -> dict[str, Any]:
    prep_note = ""
    if not _skip_prepare and action in ("stop", "restart"):
        prep_note = _prepare_shutdown_in_django()
    if _luanti_sidecar_running():
        cmd = _compose_exec_luanti_cmd(action)
    elif action in ("start", "restart"):
        return {
            "ok": False,
            "running": False,
            "error": (
                "Luanti sidecar not running. Start it once: docker compose up -d luanti-host"
            ),
            "output": "",
            "backend": "compose_host",
        }
    else:
        cmd = _compose_host_docker_cmd(action)
    if cmd is None:
        return {
            "ok": False,
            "running": False,
            "error": (
                "Luanti host script path not resolved. Mount /var/run/docker.sock, "
                "set MCC_LUANTI_HOST_MCC_WEB, or start Luanti on the host manually."
            ),
            "output": "",
            "backend": "compose_host",
        }
    if not Path("/var/run/docker.sock").exists():
        return {
            "ok": False,
            "running": False,
            "error": "Docker socket not mounted (/var/run/docker.sock).",
            "output": "",
            "backend": "compose_host",
        }
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(_compose_dir()),
            env=_compose_subprocess_env(),
        )
        output = prep_note + (result.stdout or "") + (result.stderr or "")
        payload = _parse_action_result(action, result.returncode, output)
        payload["backend"] = "compose_host"
        return payload
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "running": False,
            "error": "Timeout",
            "output": "Timeout",
            "backend": "compose_host",
        }
    except FileNotFoundError:
        return {
            "ok": False,
            "running": False,
            "error": "Docker CLI not available in container.",
            "output": "",
            "backend": "compose_host",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "running": False,
            "error": str(exc),
            "output": str(exc),
            "backend": "compose_host",
        }


def read_luanti_server_version_output(*, timeout: int = 20) -> str:
    """Run `luanti_server.sh version` on the host (chroot via luanti-host when in the web container)."""
    if Path("/.dockerenv").exists():
        # In-container /app is bind-mounted; host_web is a host path for chroot only.
        if not _script_path().is_file() or not _luanti_sidecar_running():
            return ""
        host_web = _host_mcc_web_dir()
        if host_web is None:
            return ""
        host_script = host_web / "scripts" / "luanti_server.sh"
        run_user = luanti_host_run_user()
        inner = (
            f"cd {shlex.quote(str(host_web))} && {_luanti_env_inline()} "
            f"bash {shlex.quote(str(host_script))} version"
        )
        cmd = [
            *_compose_prefix(),
            *_compose_env_file_args(),
            "exec",
            "-T",
            "luanti-host",
            "chroot",
            "/host",
            "runuser",
            "-u",
            run_user,
            "--",
            "bash",
            "-lc",
            inner,
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=str(_compose_dir()),
                env=_compose_subprocess_env(),
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        return f"{proc.stdout or ''}\n{proc.stderr or ''}"

    script = _script_path()
    if not script.is_file():
        return ""
    try:
        proc = subprocess.run(
            ["bash", str(script), "version"],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_luanti_env_subprocess(),
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return f"{proc.stdout or ''}\n{proc.stderr or ''}"


def run_luanti_script(action: str, *, timeout: int = 60) -> dict[str, Any]:
    backend = resolve_backend()
    if backend == "compose_host":
        if action == "restart":
            prep = _prepare_shutdown_in_django() if Path("/.dockerenv").exists() else ""
            companions_off = _sync_luanti_companions("stop")
            stop = _run_compose_host_script("stop", timeout=timeout, _skip_prepare=True)
            stop["output"] = prep + companions_off + (stop.get("output") or "")
            if not stop.get("ok"):
                stop["backend"] = "compose_host"
                return stop
            start = _run_compose_host_script("start", timeout=timeout, _skip_prepare=True)
            companions_on = _sync_luanti_companions("start")
            start["output"] = (
                (stop.get("output") or "")
                + (start.get("output") or "")
                + companions_on
            )
            start["backend"] = "compose_host"
            return start
        if action == "stop":
            prep = ""
            if Path("/.dockerenv").exists():
                prep = _prepare_shutdown_in_django()
            companions_off = _sync_luanti_companions("stop")
            stop = _run_compose_host_script("stop", timeout=timeout, _skip_prepare=True)
            stop["output"] = prep + companions_off + (stop.get("output") or "")
            stop["backend"] = "compose_host"
            return stop
        if action == "start":
            start = _run_compose_host_script("start", timeout=timeout)
            companions_on = _sync_luanti_companions("start")
            start["output"] = (start.get("output") or "") + companions_on
            start["backend"] = "compose_host"
            return start
        return _run_compose_host_script(action, timeout=timeout)
    return _run_host_script(action, timeout=timeout)