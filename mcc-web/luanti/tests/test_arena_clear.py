# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

import pytest

from luanti.models import LuantiArenaLane, LuantiArenaMotionSettings
from luanti.services.arena import clear_all_carts_command


@pytest.mark.django_db
def test_clear_uses_aabb_when_configured():
    motion = LuantiArenaMotionSettings.get_solo()
    motion.clear_min_x = -50
    motion.clear_min_y = -2
    motion.clear_min_z = -10
    motion.clear_max_x = 10
    motion.clear_max_y = 20
    motion.clear_max_z = 40
    motion.save()

    cmd = clear_all_carts_command()
    assert cmd["type"] == "CART_COMMAND"
    assert cmd["op"] == "clear"
    assert cmd["aabb"]["min"] == [-50, -2, -10]
    assert cmd["aabb"]["max"] == [10, 20, 40]
    assert cmd["include_players"] is False
    assert "positions" not in cmd


@pytest.mark.django_db
def test_clear_falls_back_to_lane_sweep_without_aabb():
    motion = LuantiArenaMotionSettings.get_solo()
    motion.clear_min_x = None
    motion.clear_min_z = None
    motion.clear_max_x = None
    motion.clear_max_z = None
    motion.save()
    LuantiArenaLane.objects.create(
        name="ClearLane",
        start_x=-42,
        start_y=0,
        start_z=2,
        direction_x=1,
        direction_y=0,
        direction_z=0,
        enabled=True,
    )

    cmd = clear_all_carts_command(track_length=24, step=12, radius=16)
    assert cmd["op"] == "clear"
    assert "aabb" not in cmd
    assert cmd["include_players"] is True
    assert len(cmd["positions"]) >= 1
    assert cmd["positions"][0] == [-42.0, 0.0, 2.0]


@pytest.mark.django_db
def test_clear_aabb_normalizes_swapped_bounds():
    motion = LuantiArenaMotionSettings.get_solo()
    motion.clear_min_x = 10
    motion.clear_max_x = -50
    motion.clear_min_z = 40
    motion.clear_max_z = -10
    motion.clear_min_y = 5
    motion.clear_max_y = 1
    motion.save()

    aabb = motion.clear_aabb()
    assert aabb == (-50, 1, -10, 10, 5, 40)
