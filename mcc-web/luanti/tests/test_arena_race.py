# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

import pytest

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


@pytest.fixture(autouse=True)
def _reset_race_state(tmp_path, settings):
    settings.MCC_LUANTI_ARENA_STATE_PATH = str(tmp_path / "luanti_arena_race_state.json")
    race_state.save_state(race_state.default_state())
    yield
    race_state.save_state(race_state.default_state())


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
