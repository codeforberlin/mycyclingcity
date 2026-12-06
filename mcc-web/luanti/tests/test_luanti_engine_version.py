# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from unittest.mock import patch

from luanti.services.luanti_engine_version import (
    get_luanti_engine_version_for_contentdb,
    parse_luanti_version_output,
)


def test_parse_luanti_version_output_dev_build():
    text = "Luanti 5.18.0-dev-ecda102 (Linux)\nUsing Lua 5.1.5\n"
    assert parse_luanti_version_output(text) == "5.18.0"


def test_parse_minetest_legacy():
    assert parse_luanti_version_output("Minetest 5.8.0 (Linux)") == "5.8.0"


def test_contentdb_version_prefers_detected():
    with patch(
        "luanti.services.luanti_engine_version._detected_engine_version",
        return_value="5.18.0",
    ):
        assert get_luanti_engine_version_for_contentdb() == "5.18.0"


def test_contentdb_version_fallback():
    with (
        patch(
            "luanti.services.luanti_engine_version._detected_engine_version",
            return_value="",
        ),
        patch(
            "luanti.services.luanti_engine_version.settings_fallback_engine_version",
            return_value="5.8",
        ),
    ):
        assert get_luanti_engine_version_for_contentdb() == "5.8"


def test_detected_via_host_when_local_binary_missing_libs():
    from luanti.services.luanti_engine_version import _detected_engine_version

    _detected_engine_version.cache_clear()
    with patch(
        "luanti.services.luanti_engine_version.subprocess.run",
        return_value=type(
            "R",
            (),
            {"returncode": 127, "stdout": "", "stderr": "libspatialindex"},
        )(),
    ), patch(
        "luanti.services.luanti_runtime.read_luanti_server_version_output",
        return_value="Luanti 5.18.0-dev (Linux)\n",
    ):
        _detected_engine_version.cache_clear()
        assert _detected_engine_version() == "5.18.0"