# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from pathlib import Path

from mgmt.services import compose_cli, server_runtime
from luanti.services import luanti_runtime


def test_prod_override_from_env(monkeypatch):
    compose_cli.reset_compose_cli_cache()
    monkeypatch.setenv("MCC_DOCKER_PROD_OVERRIDE", "1")
    monkeypatch.delenv("MCC_DOCKER_HIL_OVERRIDE", raising=False)
    assert compose_cli.compose_prod_override_enabled() is True
    monkeypatch.setenv("MCC_DOCKER_PROD_OVERRIDE", "0")
    assert compose_cli.compose_prod_override_enabled() is False


def test_override_paths_prod_and_hil(tmp_path, monkeypatch):
    compose_cli.reset_compose_cli_cache()
    (tmp_path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    (tmp_path / "docker-compose.prod.yml").write_text("services: {}\n", encoding="utf-8")
    (tmp_path / "docker-compose.hil.override.yml").write_text("services: {}\n", encoding="utf-8")
    monkeypatch.setenv("MCC_DOCKER_PROD_OVERRIDE", "1")
    monkeypatch.setenv("MCC_DOCKER_HIL_OVERRIDE", "1")
    monkeypatch.setattr(compose_cli, "_inspect_self_config_files", lambda: [])
    paths = compose_cli.compose_override_paths(tmp_path)
    assert [p.name for p in paths] == [
        "docker-compose.prod.yml",
        "docker-compose.hil.override.yml",
    ]


def test_override_paths_from_running_labels(tmp_path, monkeypatch):
    compose_cli.reset_compose_cli_cache()
    (tmp_path / "docker-compose.prod.yml").write_text("services: {}\n", encoding="utf-8")
    monkeypatch.delenv("MCC_DOCKER_PROD_OVERRIDE", raising=False)
    monkeypatch.setattr(
        compose_cli,
        "_inspect_self_config_files",
        lambda: [
            "/data/appl/mcc/mcc-web/docker-compose.yml",
            "/data/appl/mcc/mcc-web/docker-compose.prod.yml",
        ],
    )
    paths = compose_cli.compose_override_paths(tmp_path)
    assert [p.name for p in paths] == ["docker-compose.prod.yml"]


def test_server_runtime_compose_cmd_includes_prod(settings, tmp_path, monkeypatch):
    compose_cli.reset_compose_cli_cache()
    (tmp_path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    (tmp_path / "docker-compose.prod.yml").write_text("services: {}\n", encoding="utf-8")
    settings.MCC_DOCKER_COMPOSE_DIR = tmp_path
    monkeypatch.setenv("MCC_DOCKER_PROD_OVERRIDE", "1")
    monkeypatch.setattr(compose_cli, "_inspect_self_config_files", lambda: [])
    cmd = server_runtime._compose_cmd("ps")
    assert "-f" in cmd
    assert str(tmp_path / "docker-compose.prod.yml") in cmd


def test_luanti_runtime_prefix_includes_prod(settings, tmp_path, monkeypatch):
    compose_cli.reset_compose_cli_cache()
    (tmp_path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    (tmp_path / "docker-compose.prod.yml").write_text("services: {}\n", encoding="utf-8")
    settings.MCC_DOCKER_COMPOSE_DIR = tmp_path
    settings.BASE_DIR = tmp_path
    monkeypatch.setenv("MCC_DOCKER_PROD_OVERRIDE", "1")
    monkeypatch.setattr(compose_cli, "_inspect_self_config_files", lambda: [])
    prefix = luanti_runtime._compose_prefix()
    assert str(tmp_path / "docker-compose.yml") in prefix
    assert str(tmp_path / "docker-compose.prod.yml") in prefix


def test_interpolation_env_skips_full_app_env(tmp_path, monkeypatch):
    compose_cli.reset_compose_cli_cache()
    slim = tmp_path / "compose.env"
    slim.write_text("POSTGRES_PASSWORD=secret\n", encoding="utf-8")
    full = tmp_path / ".env"
    full.write_text("SECRET_KEY=abc$iaXYZ\nPOSTGRES_PASSWORD=secret\n", encoding="utf-8")
    monkeypatch.setenv("MCC_COMPOSE_ENV_FILE", str(slim))
    chosen = compose_cli.compose_interpolation_env_file(tmp_path)
    assert chosen == slim
    monkeypatch.setenv("MCC_COMPOSE_ENV_FILE", str(full))
    chosen = compose_cli.compose_interpolation_env_file(tmp_path)
    assert chosen != full
    assert chosen is None or "SECRET_KEY=" not in chosen.read_text()
    monkeypatch.delenv("MCC_COMPOSE_ENV_FILE", raising=False)
    chosen = compose_cli.compose_interpolation_env_file(tmp_path)
    assert chosen is None or chosen.name != ".env"


def test_docker_compose_yml_has_no_service_env_file():
    text = (Path(server_runtime.__file__).resolve().parents[2] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    assert "env_file:" not in text
    assert "MCC_DOTENV_PATH" not in text
