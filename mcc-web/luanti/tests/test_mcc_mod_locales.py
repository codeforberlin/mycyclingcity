# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from pathlib import Path

import pytest

LUANTI_MOD = Path(__file__).resolve().parents[2] / "luanti_mod"

# Deployed with luanti_server / link_luanti_mods (not schematic_compat: no UI).
MCC_I18N_MODS = ("mcc_bridge", "mcc_plan", "mcc_texture_painter", "mcc_migrator")


@pytest.mark.parametrize("mod_name", MCC_I18N_MODS)
def test_mcc_mod_has_en_and_de_locale(mod_name: str):
    loc = LUANTI_MOD / mod_name / "locale"
    assert loc.is_dir(), mod_name
    en = list(loc.glob(f"{mod_name}.en.tr"))
    de = list(loc.glob(f"{mod_name}.de.tr"))
    assert en, f"missing {mod_name}.en.tr"
    assert de, f"missing {mod_name}.de.tr"
    template = loc / "template.txt"
    assert template.is_file(), f"missing template.txt for {mod_name}"