# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.test import override_settings

from mgmt.services import server_runtime


@override_settings(MCC_SERVER_CONTROL_BACKEND="host")
def test_resolve_backend_host():
    assert server_runtime.resolve_backend() == "host"


@override_settings(MCC_SERVER_CONTROL_BACKEND="compose")
def test_resolve_backend_compose():
    assert server_runtime.resolve_backend() == "compose"


def test_compose_services_default():
    assert server_runtime.compose_services() == ["web", "asgi"]