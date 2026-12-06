# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from unittest.mock import patch

from luanti.services.contentdb_client import resolve_package_by_mod_name


def test_resolve_package_by_mod_name_prefers_exact_name():
    payload = [
        {
            "author": "aa",
            "name": "stairs",
            "release": 3,
            "title": "Stairs",
            "short_description": "",
        },
        {
            "author": "bb",
            "name": "stairs_plus",
            "release": 1,
            "title": "Plus",
            "short_description": "",
        },
    ]
    detail = {"title": "Stairs", "short_description": "", "game_support": []}
    with (
        patch("luanti.services.contentdb_client._request", return_value=payload),
        patch("luanti.services.contentdb_client.package_detail", return_value=detail),
        patch("luanti.services.contentdb_client.latest_release_id", return_value=3),
    ):
        ref = resolve_package_by_mod_name("stairs")
    assert ref is not None
    assert ref.author == "aa"
    assert ref.name == "stairs"