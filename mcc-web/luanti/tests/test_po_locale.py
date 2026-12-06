# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from pathlib import Path

from luanti.services.po_locale import parse_po_file


def test_parse_po_skips_obsolete(tmp_path):
    po = tmp_path / "mod.de.po"
    po.write_text(
        'msgid "Active"\nmsgstr "Aktiv"\n\n'
        '#~ msgid "Old"\n#~ msgstr "Alt"\n\n'
        'msgid "Track"\nmsgstr "Gleis"\n',
        encoding="utf-8",
    )
    data = parse_po_file(po)
    assert data["Active"] == "Aktiv"
    assert data["Track"] == "Gleis"
    assert "Old" not in data