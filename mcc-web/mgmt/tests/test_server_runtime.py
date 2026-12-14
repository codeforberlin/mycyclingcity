# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

import json

from django.test import override_settings

from mgmt.services import server_runtime


@override_settings(MCC_SERVER_CONTROL_BACKEND="host")
def test_resolve_backend_host():
    assert server_runtime.resolve_backend() == "host"


@override_settings(MCC_SERVER_CONTROL_BACKEND="compose")
def test_resolve_backend_compose():
    assert server_runtime.resolve_backend() == "compose"


@override_settings(
    MCC_DOCKER_COMPOSE_SERVICES=["web", "asgi"],
    MCC_DOCKER_STATUS_SERVICES=["postgres", "web", "asgi"],
)
def test_compose_services_default():
    assert server_runtime.compose_services() == ["web", "asgi"]
    assert server_runtime.compose_status_services() == ["postgres", "web", "asgi"]


def test_parse_compose_ps_json_lines():
    lines = [
        json.dumps({"Service": "web", "State": "running", "Health": "healthy"}),
        json.dumps({"Service": "asgi", "State": "running", "Health": ""}),
    ]
    rows = server_runtime._parse_compose_ps_output("\n".join(lines))
    assert len(rows) == 2
    assert rows[0]["name"] == "web"
    assert rows[0]["ok"] is True
    assert rows[1]["name"] == "asgi"
    assert rows[1]["ok"] is True


def test_parse_compose_ps_json_array():
    payload = [{"Service": "redis", "State": "running", "Health": "healthy"}]
    rows = server_runtime._parse_compose_ps_output(json.dumps(payload))
    assert rows[0]["name"] == "redis"


@override_settings(MCC_SERVER_CONTROL_BACKEND="host")
def test_fetch_compose_service_states_host_backend():
    out = server_runtime.fetch_compose_service_states(["web"])
    assert out["available"] is False
    assert out["backend"] == "host"