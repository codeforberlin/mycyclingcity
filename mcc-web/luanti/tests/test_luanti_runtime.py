# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from pathlib import Path
from unittest import mock

import pytest

from luanti.services import luanti_runtime


def test_resolve_backend_host_when_not_in_container():
    def _exists(self):
        return str(self) != "/.dockerenv"

    with mock.patch.object(luanti_runtime.Path, "exists", _exists):
        assert luanti_runtime.resolve_backend() == "host"


def test_resolve_backend_compose_host_in_container():
    def _exists(self):
        return str(self) == "/.dockerenv"

    with mock.patch.object(luanti_runtime.Path, "exists", _exists):
        assert luanti_runtime.resolve_backend() == "compose_host"


def test_chroot_cmd_includes_host_script(settings, tmp_path):
    script = tmp_path / "scripts" / "luanti_server.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/bash\ntrue\n", encoding="utf-8")
    script.chmod(0o755)
    settings.MCC_LUANTI_HOST_MCC_WEB = str(tmp_path)
    cmd = luanti_runtime._compose_host_docker_cmd("status")
    assert cmd is not None
    assert "--pid" in cmd and "host" in cmd
    assert "chroot" in cmd
    assert "runuser" in cmd
    assert f"{tmp_path}/scripts/luanti_server.sh" in " ".join(cmd)


def test_path_from_findmnt_parses_bracket_source():
    with mock.patch.object(
        luanti_runtime.subprocess,
        "run",
        return_value=mock.Mock(
            returncode=0,
            stdout="/dev/nvme1n1p1[/appl/mcc/mcc-web-1.7.1]\n",
        ),
    ):
        got = luanti_runtime._path_from_findmnt(Path("/app"))
    assert got == Path("/data/appl/mcc/mcc-web-1.7.1")