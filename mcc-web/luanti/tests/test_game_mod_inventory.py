# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from pathlib import Path

import pytest

from luanti.models import LuantiGameMod
from luanti.services.game_mod_inventory import scan_installed_mods, sync_db_from_scan


def test_scan_installed_mods(tmp_path):
    mod = tmp_path / "wool"
    mod.mkdir()
    (mod / "mod.conf").write_text("name = wool\ntitle = Wool\n", encoding="utf-8")
    (mod / "init.lua").write_text("-- wool", encoding="utf-8")
    rows = scan_installed_mods(tmp_path)
    assert len(rows) == 1
    assert rows[0].technical_name == "wool"


def test_scan_uses_folder_when_mod_conf_name_wrong(tmp_path):
    mod = tmp_path / "advtrains_interlocking"
    mod.mkdir()
    (mod / "mod.conf").write_text(
        "name = advtrains\ntitle = Interlocking\ndepends=advtrains\n",
        encoding="utf-8",
    )
    (mod / "init.lua").write_text("", encoding="utf-8")
    rows = scan_installed_mods(tmp_path)
    assert len(rows) == 1
    assert rows[0].technical_name == "advtrains_interlocking"
    assert "name = advtrains_interlocking" in (mod / "mod.conf").read_text(encoding="utf-8")


@pytest.mark.django_db
def test_sync_db_from_scan(tmp_path, settings):
    settings.MCC_LUANTI_GAME_MODS_DIR = str(tmp_path)
    mod = tmp_path / "default"
    mod.mkdir()
    (mod / "init.lua").write_text("", encoding="utf-8")
    sync_db_from_scan(mods_dir=tmp_path)
    assert LuantiGameMod.objects.filter(technical_name="default").exists()