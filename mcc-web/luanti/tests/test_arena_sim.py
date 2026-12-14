# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from unittest.mock import patch

import pytest

from luanti.models import LuantiArenaMotionSettings
from luanti.services.arena_sim import publish_sim_motion_tick, stop_sim_run


@pytest.mark.django_db
def test_publish_sim_motion_tick_noop_when_idle():
    assert publish_sim_motion_tick() == 0


@pytest.fixture
def arena_lane(db):
    from luanti.models import LuantiArenaLane

    return LuantiArenaLane.objects.create(name="LaneSim", sort_order=1, enabled=True)


@pytest.fixture
def group_type(db):
    from api.models import GroupType

    gtype, _ = GroupType.objects.get_or_create(name="ArenaSimType", defaults={"is_active": True})
    return gtype


@pytest.mark.django_db
def test_publish_sim_motion_tick_publishes_mqtt(arena_lane, group_type):
    from api.models import Cyclist, Group
    from iot.models import Device, DeviceConfiguration, DeviceGameRealtimeBinding
    from luanti.services.arena_assign import save_assignments_from_raw

    top = Group.objects.create(name="TOP3", is_visible=True, group_type=group_type)
    cyclist = Cyclist.objects.create(user_id="SimKid", is_visible=True)
    cyclist.groups.add(top)
    device = Device.objects.create(name="sim-box", group=top, is_arena_sim_allowed=True)
    DeviceConfiguration.objects.create(
        device=device,
        device_specific_api_key="sim-api-key-32charsxxxxxxxxxxxxx",
        game_realtime_enabled=True,
    )
    save_assignments_from_raw(
        [{"lane_id": str(arena_lane.pk), "cyclist": "SimKid", "device_name": "sim-box"}]
    )
    row = __import__("luanti.models", fromlist=["LuantiArenaAssignment"]).LuantiArenaAssignment.objects.get(
        lane=arena_lane
    )
    row.sim_rate_mps = 2.5
    row.save()
    DeviceGameRealtimeBinding.objects.filter(device=device, is_active=True).update(
        game_session_id=f"arena-lane-{arena_lane.pk}"
    )

    motion = LuantiArenaMotionSettings.get_solo()
    motion.enabled = True
    motion.sim_active = True
    motion.sim_mode = LuantiArenaMotionSettings.SIM_MODE_SIM
    motion.save()

    with patch("luanti.services.arena_sim.publish_device_motion") as mock_pub:
        count = publish_sim_motion_tick()
    assert count == 1
    assert mock_pub.called
    args, kwargs = mock_pub.call_args
    assert args[0] == "sim-box"
    assert args[1] == "sim-api-key-32charsxxxxxxxxxxxxx"
    envelope = args[2]
    assert envelope["schema_version"] == 2
    assert envelope["device_id"] == "sim-box"
    assert envelope["speed_mps"] == 2.5
    assert envelope["game_session_id"] == f"arena-lane-{arena_lane.pk}"
    assert kwargs.get("prefer_client") is False
    stop_sim_run()
