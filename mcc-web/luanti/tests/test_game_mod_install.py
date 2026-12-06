# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

import io
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from luanti.services.contentdb_client import ContentDbPackageRef
from luanti.services.game_mod_install import GameModInstallError, install_package_to_dir


def _modpack_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("modpack.conf", "name = pack\n")
        zf.writestr("mod_a/mod.conf", "name = mod_a\ndepends = default\n")
        zf.writestr("mod_a/init.lua", "")
        zf.writestr("mod_b/mod.conf", "name = mod_b\n")
        zf.writestr("mod_b/init.lua", "")
    return buf.getvalue()


@pytest.mark.django_db
def test_install_package_modpack_extracts_both(tmp_path):
    mods_dir = tmp_path / "mods"
    pkg = ContentDbPackageRef(
        author="author",
        name="pack_meta",
        release=1,
        title="Pack",
    )
    with patch(
        "luanti.services.game_mod_install.download_release",
        return_value=_modpack_zip(),
    ):
        names = install_package_to_dir(pkg, mods_dir)
    assert set(names) == {"mod_a", "mod_b"}
    assert (mods_dir / "mod_a" / "init.lua").is_file()
    assert (mods_dir / "mod_b" / "init.lua").is_file()