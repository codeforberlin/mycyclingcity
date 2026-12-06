# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import re
from pathlib import Path

_PO_MSGID = re.compile(r'^msgid\s+"(.*)"\s*$')
_PO_MSGSTR_LINE = re.compile(r'^msgstr\s+"(.*)"\s*$')
_PO_CONT = re.compile(r'^"(.*)"\s*$')


def _unescape_po(s: str) -> str:
    return s.replace("\\n", "\n").replace('\\"', '"').replace("\\\\", "\\")


def parse_po_file(path: Path) -> dict[str, str]:
    """Parse gettext .po file: msgid -> msgstr (skips obsolete #~ entries)."""
    result: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return result

    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("#~"):
            i += 1
            continue
        if not line.startswith("msgid "):
            i += 1
            continue
        m = _PO_MSGID.match(line)
        if not m:
            i += 1
            continue
        msgid_parts = [_unescape_po(m.group(1))]
        i += 1
        while i < len(lines) and _PO_CONT.match(lines[i]):
            msgid_parts.append(_unescape_po(_PO_CONT.match(lines[i]).group(1)))
            i += 1
        msgid = "".join(msgid_parts)
        if not msgid:
            continue
        if i >= len(lines) or not lines[i].startswith("msgstr"):
            continue
        m2 = _PO_MSGSTR_LINE.match(lines[i])
        msgstr_parts: list[str] = []
        if m2:
            msgstr_parts.append(_unescape_po(m2.group(1)))
        i += 1
        while i < len(lines) and _PO_CONT.match(lines[i]):
            msgstr_parts.append(_unescape_po(_PO_CONT.match(lines[i]).group(1)))
            i += 1
        msgstr = "".join(msgstr_parts).strip()
        if msgstr:
            result[msgid] = msgstr
    return result


def build_english_to_german_from_po_files(locale_root: Path) -> dict[str, str]:
    en_to_de: dict[str, str] = {}
    if not locale_root.is_dir():
        return en_to_de
    for path in sorted(locale_root.rglob("*.de.po")):
        for en_src, de_trans in parse_po_file(path).items():
            if en_src and de_trans:
                en_to_de[en_src] = de_trans
    return en_to_de