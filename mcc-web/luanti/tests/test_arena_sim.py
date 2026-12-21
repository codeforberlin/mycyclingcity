# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse

from luanti.models import LuantiArenaMotionSettings
from luanti.services.arena_sim import publish_sim_motion_tick, stop_sim_run

User = get_user_model()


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


@pytest.mark.django_db
def test_sim_start_applies_target_laps_preset(arena_lane, group_type):
    from api.models import Cyclist, Group
    from iot.models import Device, DeviceConfiguration
    from luanti.services.arena_assign import save_assignments_from_raw
    from luanti.services.arena_race import state as race_state

    top = Group.objects.create(name="TOP-Laps", is_visible=True, group_type=group_type)
    cyclist = Cyclist.objects.create(
        user_id="LapKid", is_visible=True, is_arena_sim_allowed=True
    )
    cyclist.groups.add(top)
    device = Device.objects.create(name="lap-box", group=top, is_arena_sim_allowed=True)
    DeviceConfiguration.objects.create(
        device=device,
        device_specific_api_key="lap-api-key-32charsxxxxxxxxxxxxxx",
        game_realtime_enabled=True,
    )
    save_assignments_from_raw(
        [{"lane_id": str(arena_lane.pk), "cyclist": "LapKid", "device_name": "lap-box"}]
    )
    motion = LuantiArenaMotionSettings.get_solo()
    motion.enabled = True
    motion.target_laps = 5
    motion.save()

    staff = User.objects.create_user(username="sim_laps", password="x", is_staff=True)
    staff.user_permissions.add(
        Permission.objects.get(codename="run_luanti_arena_sim", content_type__app_label="luanti")
    )
    client = Client()
    client.force_login(staff)

    with (
        patch("luanti.arena_views._ensure_motion_bridge"),
        patch("luanti.arena_views._start_arena_sim_publisher"),
        patch("luanti.arena_views.request_init"),
        patch("luanti.arena_views.request_start") as mock_start,
        patch("luanti.arena_views.start_sim_run"),
    ):
        race_state.update_state(initialized=True, status=race_state.STATUS_IDLE)
        resp = client.post(
            reverse("admin:luanti_arena_sim"),
            {"action": "start", "target_laps": "20", "sim_run_mode": "laps"},
        )
    assert resp.status_code == 302
    mock_start.assert_called_once()
    kwargs = mock_start.call_args.kwargs
    assert kwargs.get("sim_run_mode") == "laps"
    assert kwargs.get("timer_limit_seconds") == 60
    motion.refresh_from_db()
    assert motion.target_laps == 20
    assert motion.race_mode == "laps"


@pytest.mark.django_db
def test_sim_save_rates_persists_laps_and_timer_draft(arena_lane, group_type):
    from api.models import Cyclist, Group
    from iot.models import Device, DeviceConfiguration
    from luanti.services.arena_assign import save_assignments_from_raw
    from luanti.services.arena_race import state as race_state

    top = Group.objects.create(name="TOP-Draft", is_visible=True, group_type=group_type)
    cyclist = Cyclist.objects.create(
        user_id="DraftKid", is_visible=True, is_arena_sim_allowed=True
    )
    cyclist.groups.add(top)
    device = Device.objects.create(name="draft-box", group=top, is_arena_sim_allowed=True)
    DeviceConfiguration.objects.create(
        device=device,
        device_specific_api_key="draft-api-key-32charsxxxxxxxxxxxx",
        game_realtime_enabled=True,
    )
    save_assignments_from_raw(
        [{"lane_id": str(arena_lane.pk), "cyclist": "DraftKid", "device_name": "draft-box"}]
    )
    motion = LuantiArenaMotionSettings.get_solo()
    motion.enabled = True
    motion.target_laps = 5
    motion.save()

    staff = User.objects.create_user(username="sim_draft", password="x", is_staff=True)
    staff.user_permissions.add(
        Permission.objects.get(codename="run_luanti_arena_sim", content_type__app_label="luanti")
    )
    client = Client()
    client.force_login(staff)

    race_state.update_state(initialized=True, status=race_state.STATUS_IDLE)
    resp = client.post(
        reverse("admin:luanti_arena_sim"),
        {
            "action": "save_rates",
            "lane_id": str(arena_lane.pk),
            "sim_rate_mps": "1.5",
            "sim_run_mode": "timer",
            "target_laps": "20",
            "timer_seconds": "120",
        },
    )
    assert resp.status_code == 302
    motion.refresh_from_db()
    assert motion.target_laps == 20
    st = race_state.load_state()
    assert st.get("sim_run_mode") == "timer"
    assert int(st.get("timer_limit_seconds") or 0) == 120


@pytest.mark.django_db
def test_sim_start_timer_mode_passes_limit(arena_lane, group_type):
    from api.models import Cyclist, Group
    from iot.models import Device, DeviceConfiguration
    from luanti.services.arena_assign import save_assignments_from_raw
    from luanti.services.arena_race import state as race_state

    top = Group.objects.create(name="TOP-Timer", is_visible=True, group_type=group_type)
    cyclist = Cyclist.objects.create(
        user_id="TimerKid", is_visible=True, is_arena_sim_allowed=True
    )
    cyclist.groups.add(top)
    device = Device.objects.create(name="timer-box", group=top, is_arena_sim_allowed=True)
    DeviceConfiguration.objects.create(
        device=device,
        device_specific_api_key="timer-api-key-32charsxxxxxxxxxxxx",
        game_realtime_enabled=True,
    )
    save_assignments_from_raw(
        [{"lane_id": str(arena_lane.pk), "cyclist": "TimerKid", "device_name": "timer-box"}]
    )
    motion = LuantiArenaMotionSettings.get_solo()
    motion.enabled = True
    motion.save()

    staff = User.objects.create_user(username="sim_timer", password="x", is_staff=True)
    staff.user_permissions.add(
        Permission.objects.get(codename="run_luanti_arena_sim", content_type__app_label="luanti")
    )
    client = Client()
    client.force_login(staff)

    with (
        patch("luanti.arena_views._ensure_motion_bridge"),
        patch("luanti.arena_views._start_arena_sim_publisher"),
        patch("luanti.arena_views.request_init"),
        patch("luanti.arena_views.request_start") as mock_start,
        patch("luanti.arena_views.start_sim_run"),
    ):
        race_state.update_state(initialized=True, status=race_state.STATUS_IDLE)
        resp = client.post(
            reverse("admin:luanti_arena_sim"),
            {
                "action": "start",
                "sim_run_mode": "timer",
                "timer_seconds": "90",
                "target_laps": "5",
            },
        )
    assert resp.status_code == 302
    kwargs = mock_start.call_args.kwargs
    assert kwargs.get("sim_run_mode") == "timer"
    assert kwargs.get("timer_limit_seconds") == 90


@pytest.mark.django_db
def test_sim_status_json_exposes_elapsed_and_timer_fields(arena_lane, group_type):
    import time as time_mod

    from api.models import Cyclist, Group
    from iot.models import Device, DeviceConfiguration
    from luanti.services.arena_assign import save_assignments_from_raw
    from luanti.services.arena_race import state as race_state

    top = Group.objects.create(name="TOP-Status", is_visible=True, group_type=group_type)
    cyclist = Cyclist.objects.create(
        user_id="StatusKid", is_visible=True, is_arena_sim_allowed=True
    )
    cyclist.groups.add(top)
    device = Device.objects.create(name="status-box", group=top, is_arena_sim_allowed=True)
    DeviceConfiguration.objects.create(
        device=device,
        device_specific_api_key="status-api-key-32charsxxxxxxxxxxx",
        game_realtime_enabled=True,
    )
    save_assignments_from_raw(
        [{"lane_id": str(arena_lane.pk), "cyclist": "StatusKid", "device_name": "status-box"}]
    )
    started = time_mod.time() - 12.5
    race_state.update_state(
        status=race_state.STATUS_RUNNING,
        sim_run_mode="laps",
        target_laps=5,
        started_at=started,
        assignments=[
            {
                "lane_id": str(arena_lane.pk),
                "cyclist": "StatusKid",
                "device_name": "status-box",
            }
        ],
        live={
            str(arena_lane.pk): {
                "cyclist": "StatusKid",
                "lap": 2,
                "finished": False,
                "finish_time_s": None,
                "distance_m": 40.0,
                "rail_blocks": 38,
                "place": 1,
            }
        },
    )

    staff = User.objects.create_user(username="sim_status", password="x", is_staff=True)
    staff.user_permissions.add(
        Permission.objects.get(codename="run_luanti_arena_sim", content_type__app_label="luanti")
    )
    client = Client()
    client.force_login(staff)
    with patch("luanti.arena_views.race_tick_once"):
        resp = client.get(reverse("admin:luanti_arena_sim_status_json"))
    assert resp.status_code == 200
    data = resp.json()
    assert data["sim_run_mode"] == "laps"
    assert data["target_laps"] == 5
    assert data["started_at"] == started
    row = data["lane_progress"][0]
    assert row["elapsed_s"] is not None
    assert row["elapsed_s"] >= 12.0
    assert row["finish_time_s"] is None
