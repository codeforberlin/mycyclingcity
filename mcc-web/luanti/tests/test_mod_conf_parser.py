# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

import io
import zipfile
from pathlib import Path

import pytest

from luanti.services.mod_conf_parser import (
    aggregate_modpack_dependencies,
    extract_mod_from_zip,
    inspect_zip,
    parse_mod_conf_text,
)


def test_parse_mod_conf_depends_multiline():
    text = """
name = foo_mod
title = Foo
depends = default,
stairs,
walls
optional_depends = awards, hud
"""
    parsed = parse_mod_conf_text(text, folder_fallback="foo_mod-1.0")
    assert parsed.name == "foo_mod"
    assert parsed.depends == ["default", "stairs", "walls"]
    assert parsed.optional_depends == ["awards", "hud"]


def test_parse_mod_conf_name_fallback_strips_version():
    parsed = parse_mod_conf_text("", folder_fallback="mymod-2.1")
    assert parsed.name == "mymod"


def test_aggregate_modpack_subtracts_internal():
    from luanti.services.mod_conf_parser import ParsedModConf

    a = ParsedModConf(name="pack_a", depends=["default", "pack_b"])
    b = ParsedModConf(name="pack_b", depends=["default"])
    hard, optional = aggregate_modpack_dependencies([a, b])
    assert hard == ["default"]
    assert optional == []


def _zip_bytes(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for path, content in files.items():
            zf.writestr(path, content)
    return buf.getvalue()


def test_inspect_zip_single_mod():
    data = _zip_bytes(
        {
            "mymod/mod.conf": "name = mymod\ndepends = default\n",
            "mymod/init.lua": "return {}",
        }
    )
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        layout = inspect_zip(zf)
    assert layout.is_modpack is False
    assert len(layout.mods) == 1
    assert layout.mods[0].technical_name == "mymod"


def test_inspect_zip_modpack_conf():
    data = _zip_bytes(
        {
            "modpack.conf": "name = pack\n",
            "mod_a/mod.conf": "name = mod_a\ndepends = default\n",
            "mod_a/init.lua": "",
            "mod_b/mod.conf": "name = mod_b\n",
            "mod_b/init.lua": "",
        }
    )
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        layout = inspect_zip(zf)
    assert layout.is_modpack is True
    assert {m.technical_name for m in layout.mods} == {"mod_a", "mod_b"}


def test_extract_mod_from_zip(tmp_path):
    data = _zip_bytes(
        {
            "root/init.lua": "x=1",
            "root/mod.conf": "name = root\n",
            "root/extra.lua": "y=2",
        }
    )
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        layout = inspect_zip(zf)
        target = tmp_path / "root"
        extract_mod_from_zip(zf, layout.mods[0], target)
    assert (target / "init.lua").read_text() == "x=1"
    assert (target / "extra.lua").is_file()