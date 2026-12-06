# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from pathlib import Path

from luanti.services.game_mod_overlays import (
    OVERLAY_META_FILE,
    apply_game_mod_overlays,
    load_overlay_entries,
    overlay_mod_names,
)


def test_load_overlay_entries_from_manifest(tmp_path, settings):
    game_root = tmp_path / "luanti_game" / "mycyclingcity"
    overlays = game_root / "overlays" / "demo"
    overlays.mkdir(parents=True)
    (overlays / OVERLAY_META_FILE).write_text("overlay_schema: 1\nmod_name: demo\n", encoding="utf-8")
    (overlays / "locale").mkdir()
    (overlays / "locale" / "demo.de.po").write_text('msgid "x"\nmsgstr "y"\n', encoding="utf-8")
    (game_root / "manifest.yaml").write_text(
        "mcc_overlays:\n  - name: demo\n    overlay_dir: overlays/demo\n",
        encoding="utf-8",
    )
    settings.BASE_DIR = tmp_path
    entries = load_overlay_entries()
    assert len(entries) == 1
    assert entries[0].mod_name == "demo"
    assert "demo" in overlay_mod_names()


def test_apply_overlay_copies_locale(tmp_path, settings):
    game_root = tmp_path / "luanti_game" / "mycyclingcity"
    overlay = game_root / "overlays" / "demo"
    overlay.mkdir(parents=True)
    (overlay / "locale").mkdir()
    po = overlay / "locale" / "demo.de.po"
    po.write_text('msgid "a"\nmsgstr "b"\n', encoding="utf-8")
    (game_root / "manifest.yaml").write_text(
        "mcc_overlays:\n  - name: demo\n    overlay_dir: overlays/demo\n",
        encoding="utf-8",
    )
    mods = tmp_path / "mods"
    (mods / "demo").mkdir(parents=True)
    (mods / "demo" / "init.lua").write_text("", encoding="utf-8")
    settings.BASE_DIR = tmp_path
    settings.MCC_LUANTI_GAME_MODS_DIR = str(mods)
    applied = apply_game_mod_overlays(mods_dir=mods)
    assert applied == ["demo"]
    assert (mods / "demo" / "locale" / "demo.de.po").read_text(encoding="utf-8").startswith("msgid")
    assert not (mods / "demo" / OVERLAY_META_FILE).exists()