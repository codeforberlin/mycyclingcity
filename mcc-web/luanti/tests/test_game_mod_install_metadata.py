# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from pathlib import Path

from luanti.services.contentdb_client import ContentDbPackageRef
from luanti.services.game_mod_install import _write_mod_conf_metadata


def test_write_mod_conf_metadata_does_not_overwrite_technical_name(tmp_path):
    mod = tmp_path / "serialize_lib"
    mod.mkdir()
    (mod / "mod.conf").write_text(
        "name = serialize_lib\ntitle = Serialize\nauthor = orwell\n",
        encoding="utf-8",
    )
    pkg = ContentDbPackageRef(author="orwell", name="advtrains", release=39704)
    _write_mod_conf_metadata(mod, pkg)
    text = (mod / "mod.conf").read_text(encoding="utf-8")
    assert "name = serialize_lib" in text
    assert "name = advtrains" not in text
    assert "release = 39704" in text
    assert "author = orwell" in text