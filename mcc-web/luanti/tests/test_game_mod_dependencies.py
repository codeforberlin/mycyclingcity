# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from luanti.services.game_mod_dependencies import is_dependency_active


def test_dependency_active_when_world_mt_silent():
    available = {"advtrains", "serialize_lib"}
    assert is_dependency_active(
        "advtrains",
        world_flags={},
        available=available,
    )


def test_dependency_inactive_when_world_mt_false():
    available = {"advtrains"}
    assert not is_dependency_active(
        "advtrains",
        world_flags={"advtrains": False},
        available=available,
    )