# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    compose_cli.py
# @note    Shared docker compose argv for Admin actions inside the web container.

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from django.conf import settings

_CONFIG_FILES_LABEL = "com.docker.compose.project.config_files"
_cached_running_config_files: list[str] | None = None


def _truthy(raw: str) -> bool | None:
    value = (raw or "").strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    return None


def _hostname() -> str:
    try:
        return os.uname().nodename.split(".")[0]
    except Exception:  # noqa: BLE001
        return ""


def _inspect_self_config_files() -> list[str]:
    """Compose -f list of this container, if the Docker socket is available."""
    global _cached_running_config_files
    if _cached_running_config_files is not None:
        return list(_cached_running_config_files)
    if not Path("/.dockerenv").exists() or not Path("/var/run/docker.sock").exists():
        _cached_running_config_files = []
        return []
    docker_bin = getattr(settings, "MCC_DOCKER_BIN", "docker")
    candidates: list[str] = []
    try:
        host = Path("/etc/hostname").read_text(encoding="utf-8").strip()
        if host:
            candidates.append(host)
    except OSError:
        pass
    nodename = _hostname()
    if nodename and nodename not in candidates:
        candidates.append(nodename)
    files: list[str] = []
    for ident in candidates:
        try:
            proc = subprocess.run(
                [
                    docker_bin,
                    "inspect",
                    "-f",
                    "{{index .Config.Labels \"" + _CONFIG_FILES_LABEL + "\"}}",
                    ident,
                ],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        raw = (proc.stdout or "").strip()
        if proc.returncode != 0 or not raw or raw == "<no value>":
            continue
        files = [part.strip() for part in raw.split(",") if part.strip()]
        if files:
            break
    _cached_running_config_files = files
    return list(files)


def reset_compose_cli_cache() -> None:
    """Test helper: drop cached docker inspect results."""
    global _cached_running_config_files
    _cached_running_config_files = None


def compose_prod_override_enabled() -> bool:
    """True when Admin compose commands must load docker-compose.prod.yml."""
    flagged = _truthy(os.environ.get("MCC_DOCKER_PROD_OVERRIDE", ""))
    if flagged is not None:
        return flagged
    if _hostname() == "cbm-srv1":
        return True
    return any(Path(path).name == "docker-compose.prod.yml" for path in _inspect_self_config_files())


def compose_hil_override_enabled() -> bool:
    """True when Admin compose commands must load docker-compose.hil.override.yml."""
    flagged = _truthy(os.environ.get("MCC_DOCKER_HIL_OVERRIDE", ""))
    if flagged is not None:
        return flagged
    return any(
        Path(path).name == "docker-compose.hil.override.yml"
        for path in _inspect_self_config_files()
    )


def _env_file_has_secret_key(path: Path) -> bool:
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip().startswith("SECRET_KEY="):
                return True
    except OSError:
        return False
    return False


def compose_interpolation_env_file(compose_dir: Path | None = None) -> Path | None:
    """Slim Compose interpolation file only — never the full app .env."""
    del compose_dir  # Project .env is Django/host config, not Compose interpolation.
    explicit = (os.environ.get("MCC_COMPOSE_ENV_FILE") or "").strip()
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    candidates.append(Path("/data/appl/mcc/compose.env"))
    for path in candidates:
        if not path.is_file():
            continue
        if _env_file_has_secret_key(path):
            continue
        return path
    return None


def compose_interpolation_env_args(compose_dir: Path | None = None) -> list[str]:
    path = compose_interpolation_env_file(compose_dir)
    if path is None:
        return []
    return ["--env-file", str(path)]


def compose_override_paths(compose_dir: Path, project_dir: Path | None = None) -> list[Path]:
    """Existing override YAML files visible to the Docker CLI in this process."""
    names: list[str] = []
    labeled = _inspect_self_config_files()
    if labeled:
        for path in labeled:
            name = Path(path).name
            if name and name != "docker-compose.yml" and name not in names:
                names.append(name)
    else:
        if compose_prod_override_enabled():
            names.append("docker-compose.prod.yml")
        if compose_hil_override_enabled():
            names.append("docker-compose.hil.override.yml")
    found: list[Path] = []
    search_roots = [compose_dir]
    if project_dir is not None and project_dir != compose_dir:
        search_roots.append(project_dir)
    for name in names:
        chosen: Path | None = None
        for root in search_roots:
            candidate = root / name
            if candidate.is_file():
                chosen = candidate
                break
        if chosen is not None:
            found.append(chosen)
    return found
