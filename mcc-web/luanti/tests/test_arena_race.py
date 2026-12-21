# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission

from luanti.models import LuantiArenaLane, LuantiArenaMotionSettings
from luanti.services.arena_race import state as race_state
from luanti.services.arena_race.control import (
    ArenaRaceError,
    get_status,
    persist_race_options,
    request_clear_all,
    request_init,
    request_start,
    request_stop,
)
from luanti.services.arena_race.hud import build_race_hud_payload
from luanti.services.arena_race.race_modes import MODE_VELOS, uses_time_limit
from luanti.services.arena_race.tick import apply_lap_event, race_tick_once

User = get_user_model()


@pytest.fixture
def arena_lane(db):
    return LuantiArenaLane.objects.create(
        name="RaceLane1",
        sort_order=1,
        enabled=True,
        start_x=-42,
        start_y=0,
        start_z=2,
        finish_x_min=-45,
        finish_x_max=-40,
        finish_z_trigger=10,
    )


@pytest.fixture
def arena_staff(db):
    user = User.objects.create_user(username="arena_race_op", password="x", is_staff=True)
    perm = Permission.objects.get(
        codename="access_luanti_arena", content_type__app_label="luanti"
    )
    user.user_permissions.add(perm)
    return user


@pytest.fixture(autouse=True)
def _reset_race_state(tmp_path, settings):
    settings.MCC_LUANTI_ARENA_STATE_PATH = str(tmp_path / "luanti_arena_race_state.json")
    race_state.save_state(race_state.default_state())
    yield
    race_state.save_state(race_state.default_state())


@pytest.mark.django_db
def test_get_status_prefers_db_assignments_over_stale_race_json(arena_lane):
    """After clear, UI must not resurrect riders from race_state.assignments."""
    from luanti.models import LuantiArenaAssignment

    LuantiArenaAssignment.objects.create(
        lane=arena_lane,
        cyclist_user_id="",
        device=None,
    )
    race_state.update_state(
        assignments=[
            {
                "lane_id": str(arena_lane.pk),
                "cyclist": "StaleRider",
                "device_name": "stale-box",
            }
        ]
    )
    status = get_status()
    cards = {c["lane_id"]: c for c in status["lane_cards"]}
    card = cards[str(arena_lane.pk)]
    assert card["cyclist"] == ""
    assert card["device_name"] == ""


@pytest.mark.django_db
def test_clear_all_assignments_syncs_race_state(arena_lane):
    from iot.models import Device
    from luanti.models import LuantiArenaAssignment
    from luanti.services.arena_assign import clear_all_assignments

    device = Device.objects.create(name="clear-box")
    LuantiArenaAssignment.objects.create(
        lane=arena_lane,
        cyclist_user_id="KidClear",
        device=device,
    )
    race_state.update_state(
        assignments=[
            {
                "lane_id": str(arena_lane.pk),
                "cyclist": "KidClear",
                "device_name": "clear-box",
            }
        ]
    )
    clear_all_assignments()
    st = race_state.load_state()
    assert st.get("assignments") == []
    status = get_status()
    card = next(c for c in status["lane_cards"] if c["lane_id"] == str(arena_lane.pk))
    assert card["cyclist"] == ""


@pytest.mark.django_db
def test_persist_and_status_velos_mode():
    persist_race_options(
        race_mode=MODE_VELOS,
        target_laps=3,
        time_limit_minutes=2,
        continue_after_finish=True,
    )
    settings_obj = LuantiArenaMotionSettings.get_solo()
    assert settings_obj.race_mode == MODE_VELOS
    assert settings_obj.time_limit_seconds == 120
    assert settings_obj.continue_after_finish is True
    st = get_status()
    assert st["race_mode"] == MODE_VELOS
    assert uses_time_limit(st["race_mode"])
    assert st["time_limit_minutes"] == 2.0
    assert st["continue_after_finish"] is True


@pytest.mark.django_db
def test_continue_after_finish_post_hidden_and_checkbox(arena_lane, arena_staff):
    """Hidden 0 + checkbox 1 must persist as True across reload (idle status)."""
    from django.test import Client
    from django.urls import reverse

    from luanti.models import LuantiArenaMotionSettings

    motion = LuantiArenaMotionSettings.get_solo()
    motion.enabled = True
    motion.continue_after_finish = False
    motion.save()

    client = Client()
    client.force_login(arena_staff)
    url = reverse("admin:luanti_arena")
    resp = client.post(
        url,
        {
            "action": "save_race_mode",
            "race_mode": "dual",
            "target_laps": "5",
            "time_limit_minutes": "5",
            "continue_after_finish": ["0", "1"],
        },
    )
    assert resp.status_code == 302
    motion.refresh_from_db()
    assert motion.continue_after_finish is True
    resp2 = client.get(url)
    assert resp2.status_code == 200
    assert resp2.context["race"]["continue_after_finish"] is True


@pytest.mark.django_db
def test_init_requires_assignments(arena_lane):
    LuantiArenaMotionSettings.get_solo().enabled = True
    LuantiArenaMotionSettings.get_solo().save()
    motion = LuantiArenaMotionSettings.get_solo()
    motion.enabled = True
    motion.save()
    with pytest.raises(ArenaRaceError):
        request_init()


@pytest.mark.django_db
def test_init_clears_carts_before_spawn(arena_lane, monkeypatch):
    from iot.models import Device
    from luanti.models import LuantiArenaAssignment

    motion = LuantiArenaMotionSettings.get_solo()
    motion.enabled = True
    motion.save(update_fields=["enabled", "updated_at"])
    device = Device.objects.create(name="init-clear-box")
    LuantiArenaAssignment.objects.create(
        lane=arena_lane,
        cyclist_user_id="InitKid",
        device=device,
    )
    pushed: list[dict] = []

    def _push(payload):
        pushed.append(payload)
        return True

    monkeypatch.setattr(
        "luanti.services.arena_race.control.LuantiEventConsumer.push_to_all_sync",
        _push,
    )
    st = request_init()
    assert st.get("initialized") is True
    spawns = [p for p in pushed if p.get("type") == "CART_COMMAND" and p.get("op") == "spawn"]
    assert spawns
    assert spawns[0].get("clear_first") is True
    assert isinstance(spawns[0].get("clear"), dict)


@pytest.mark.django_db
def test_init_restores_deactivated_motion_binding(arena_lane, monkeypatch):
    from iot.models import Device, DeviceGameRealtimeBinding
    from luanti.models import LuantiArenaAssignment

    motion = LuantiArenaMotionSettings.get_solo()
    motion.enabled = True
    motion.save(update_fields=["enabled", "updated_at"])
    device = Device.objects.create(name="init-bind-box")
    LuantiArenaAssignment.objects.create(
        lane=arena_lane,
        cyclist_user_id="BindKid",
        device=device,
    )
    DeviceGameRealtimeBinding.objects.create(
        device=device,
        arena_lane=arena_lane,
        game_session_id=f"arena-lane-{arena_lane.pk}",
        is_active=False,
        target_kind=DeviceGameRealtimeBinding.TARGET_ARENA_LANE,
    )
    monkeypatch.setattr(
        "luanti.services.arena_race.control.LuantiEventConsumer.push_to_all_sync",
        lambda payload: True,
    )
    request_init()
    binding = DeviceGameRealtimeBinding.objects.filter(device=device, is_active=True).first()
    assert binding is not None
    assert binding.arena_lane_id == arena_lane.pk
    assert binding.target_kind == DeviceGameRealtimeBinding.TARGET_ARENA_LANE
    assert binding.game_session_id == f"arena-lane-{arena_lane.pk}"
    assert binding.luanti_session_id is None


@pytest.mark.django_db
def test_hud_payload_header_and_lines():
    race_state.update_state(
        status=race_state.STATUS_RUNNING,
        race_mode=MODE_VELOS,
        started_at=__import__("time").time(),
        time_limit_seconds=300,
        assignments=[
            {
                "lane_id": "1",
                "lane_name": "Spur 1",
                "cyclist": "KidA",
                "luanti_login": "kida",
                "device_name": "box1",
            }
        ],
        live={"1": {"cyclist": "KidA", "velos": 12, "km": 0.12, "speed_kmh": 15.0, "place": 1}},
    )
    st = race_state.load_state()
    payload = build_race_hud_payload(st)
    assert payload["type"] == "RACE_HUD"
    assert payload["header"].startswith("- V ")
    assert payload["ends_at"] == float(st["started_at"]) + 300
    assert payload["remaining_s"] is not None
    assert len(payload["lines"]) == 1
    assert payload["lines"][0]["cyclist"] == "KidA"
    assert payload["lines"][0]["velos"] == 12


@pytest.mark.django_db
def test_lap_event_increments_and_finishes():
    race_state.update_state(
        status=race_state.STATUS_RUNNING,
        race_mode="laps",
        target_laps=2,
        started_at=__import__("time").time() - 30,
        assignments=[{"lane_id": "7", "cyclist": "KidB", "device_name": "d7"}],
        live={"7": {"cyclist": "KidB", "lap": 1, "finished": False, "velos": 0, "km": 0}},
    )
    apply_lap_event("7")
    st = race_state.load_state()
    assert st["live"]["7"]["lap"] == 2
    assert st["live"]["7"]["finished"] is False
    apply_lap_event("7")
    st = race_state.load_state()
    assert st["live"]["7"]["finished"] is True
    assert st.get("result")


@pytest.mark.django_db
def test_lap_event_ignored_during_start_grace():
    race_state.update_state(
        status=race_state.STATUS_RUNNING,
        race_mode="laps",
        target_laps=1,
        started_at=__import__("time").time(),
        assignments=[{"lane_id": "7", "cyclist": "KidB", "device_name": "d7"}],
        live={"7": {"cyclist": "KidB", "lap": 1, "finished": False, "velos": 0, "km": 0}},
    )
    apply_lap_event("7")
    st = race_state.load_state()
    assert st["live"]["7"]["finished"] is False
    assert st["status"] == race_state.STATUS_RUNNING


@pytest.mark.django_db
def test_race_tick_updates_heartbeat():
    race_state.update_state(status=race_state.STATUS_IDLE)
    st = race_tick_once()
    assert st.get("worker_heartbeat")


@pytest.mark.django_db
def test_sim_timer_expiry_ranks_by_distance_and_stops():
    import time as time_mod

    race_state.update_state(
        status=race_state.STATUS_RUNNING,
        race_mode="laps",
        sim_run_mode="timer",
        timer_limit_seconds=30,
        started_at=time_mod.time() - 35,
        continue_after_finish=False,
        assignments=[
            {"lane_id": "1", "cyclist": "A", "device_name": "d1"},
            {"lane_id": "2", "cyclist": "B", "device_name": "d2"},
        ],
        live={
            "1": {
                "cyclist": "A",
                "lap": 1,
                "finished": False,
                "distance_m": 120.5,
                "rail_blocks": 100,
                "km": 0.1,
                "velos": 0,
            },
            "2": {
                "cyclist": "B",
                "lap": 1,
                "finished": False,
                "distance_m": 200.0,
                "rail_blocks": 180,
                "km": 0.2,
                "velos": 0,
            },
        },
    )
    with (
        patch("luanti.services.arena_race.tick.session_metrics_for_assignment") as metrics,
        patch("luanti.services.arena_race.tick._stop_all_carts") as stop_carts,
        patch("luanti.services.arena_race.tick.push_race_hud"),
    ):
        metrics.return_value = {"km": 0.0, "velos": 0, "speed_kmh": 0.0}
        st = race_tick_once()
    assert st["status"] == race_state.STATUS_IDLE
    assert st["live"]["2"]["place"] == 1
    assert st["live"]["1"]["place"] == 2
    assert st["live"]["1"]["finished"] is True
    assert st["live"]["2"]["finished"] is True
    assert st["live"]["2"]["distance_m"] == 200.0
    stop_carts.assert_called_once()


@pytest.mark.django_db
def test_stop_sets_idle():
    race_state.update_state(
        status=race_state.STATUS_RUNNING,
        assignments=[],
        initialized=True,
    )
    request_stop()
    assert race_state.load_state()["status"] == race_state.STATUS_IDLE


@pytest.mark.django_db
def test_clear_requires_stop():
    race_state.update_state(status=race_state.STATUS_RUNNING)
    with pytest.raises(ArenaRaceError):
        request_clear_all()
