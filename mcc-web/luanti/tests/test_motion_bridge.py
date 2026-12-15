# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import json
import time

import pytest

from iot.models import Device, DeviceConfiguration, DeviceGameRealtimeBinding
from luanti.models import LuantiAccount, LuantiSession
from luanti.models import LuantiArenaLane
from luanti.services.motion_bridge import (
    MotionCoalescer,
    build_motion_tick,
    handle_motion_message,
    session_allows_motion,
)
from luanti.services.ws_policy import invalidate_ws_listener_cache, set_ws_listener_enabled


@pytest.mark.django_db
def test_ws_listener_toggle():
    invalidate_ws_listener_cache()
    set_ws_listener_enabled(True)
    from luanti.services.ws_policy import is_luanti_ws_listener_enabled

    assert is_luanti_ws_listener_enabled() is True
    set_ws_listener_enabled(False)
    invalidate_ws_listener_cache()
    assert is_luanti_ws_listener_enabled() is False


@pytest.mark.django_db
def test_motion_tick_from_binding():
    account = LuantiAccount.objects.create(login_name="velo1")
    session = LuantiSession.objects.create(
        account=account,
        login_name="velo1",
        status=LuantiSession.STATUS_ACTIVE,
    )
    device = Device.objects.create(name="box-1")
    DeviceConfiguration.objects.create(device=device, game_realtime_enabled=True)
    binding = DeviceGameRealtimeBinding.objects.create(
        device=device,
        luanti_session=session,
        is_active=True,
        max_speed_mps=4.0,
        steering_gain=0.5,
    )
    envelope = {
        "device_id": "box-1",
        "game_session_id": str(session.pk),
        "speed_mps": 10.0,
        "steering_deg": 20.0,
        "server_ts_ms": int(time.time() * 1000),
    }
    tick = build_motion_tick(envelope, binding)
    assert tick["type"] == "MOTION_TICK"
    assert tick["speed_mps"] == 4.0
    assert tick["steering_deg"] == 10.0
    assert tick["game_session_id"] == str(session.pk)


@pytest.mark.django_db
def test_enqueue_coalesces_motion_ticks():
    from luanti.models import LuantiPendingCommand
    from luanti.services.command_queue import enqueue_command

    LuantiPendingCommand.objects.all().delete()
    enqueue_command({"type": "MOTION_TICK", "device_id": "box-a", "speed_mps": 1.0, "seq": 1})
    enqueue_command({"type": "MOTION_TICK", "device_id": "box-a", "speed_mps": 2.0, "seq": 2})
    enqueue_command({"type": "MOTION_TICK", "device_id": "box-b", "speed_mps": 1.0, "seq": 1})
    pending = list(LuantiPendingCommand.objects.filter(delivered_at__isnull=True).order_by("id"))
    assert len(pending) == 2
    by_dev = {p.payload["device_id"]: p.payload["speed_mps"] for p in pending}
    assert by_dev["box-a"] == 2.0
    assert by_dev["box-b"] == 1.0


@pytest.mark.django_db
def test_handle_motion_message_pushes(monkeypatch):
    account = LuantiAccount.objects.create(login_name="velo2")
    session = LuantiSession.objects.create(
        account=account,
        login_name="velo2",
        status=LuantiSession.STATUS_ACTIVE,
    )
    device = Device.objects.create(name="box-2")
    DeviceConfiguration.objects.create(device=device, game_realtime_enabled=True)
    DeviceGameRealtimeBinding.objects.create(
        device=device,
        luanti_session=session,
        game_session_id=str(session.pk),
        is_active=True,
        target_kind=DeviceGameRealtimeBinding.TARGET_VEHICLE,
    )
    pushed: list[dict] = []

    def _push(msg):
        pushed.append(msg)

    coalescer = MotionCoalescer()
    envelope = {
        "device_id": "box-2",
        "game_session_id": str(session.pk),
        "speed_mps": 2.0,
        "steering_deg": 0.0,
        "server_ts_ms": int(time.time() * 1000),
    }
    ok = handle_motion_message(json.dumps(envelope), coalescer=coalescer, push=_push)
    assert ok is True
    assert len(pushed) == 1
    assert pushed[0]["type"] == "MOTION_TICK"


@pytest.mark.django_db
def test_handle_motion_message_synthetic_arena_session(settings, tmp_path):
    """Sim without open LuantiSession uses game_session_id arena-lane-{id}."""
    from luanti.services.arena_race import state as race_state

    settings.MCC_LUANTI_ARENA_STATE_PATH = str(tmp_path / "arena_state.json")
    race_state.update_state(status=race_state.STATUS_RUNNING)
    assert session_allows_motion("arena-lane-1") is True
    lane = LuantiArenaLane.objects.create(name="LaneMotion", sort_order=1, enabled=True)
    device = Device.objects.create(name="box-arena")
    DeviceConfiguration.objects.create(device=device, game_realtime_enabled=True)
    DeviceGameRealtimeBinding.objects.create(
        device=device,
        arena_lane=lane,
        game_session_id=f"arena-lane-{lane.pk}",
        is_active=True,
        target_kind=DeviceGameRealtimeBinding.TARGET_ARENA_LANE,
    )
    pushed: list[dict] = []
    envelope = {
        "device_id": "box-arena",
        "game_session_id": f"arena-lane-{lane.pk}",
        "speed_mps": 2.0,
        "steering_deg": 0.0,
        "server_ts_ms": int(time.time() * 1000),
    }
    ok = handle_motion_message(
        json.dumps(envelope),
        coalescer=MotionCoalescer(),
        push=pushed.append,
    )
    assert ok is True
    assert pushed[0]["type"] == "MOTION_TICK"
    assert pushed[0]["device_id"] == "box-arena"


@pytest.mark.django_db
def test_handle_motion_message_arena_idle_drops(settings, tmp_path):
    """Arena MOTION_TICK must not apply before race Start (status idle)."""
    from luanti.services.arena_race import state as race_state

    settings.MCC_LUANTI_ARENA_STATE_PATH = str(tmp_path / "arena_state_idle.json")
    race_state.update_state(status=race_state.STATUS_IDLE)
    lane = LuantiArenaLane.objects.create(name="LaneIdle", sort_order=2, enabled=True)
    device = Device.objects.create(name="box-idle")
    DeviceConfiguration.objects.create(device=device, game_realtime_enabled=True)
    DeviceGameRealtimeBinding.objects.create(
        device=device,
        arena_lane=lane,
        game_session_id=f"arena-lane-{lane.pk}",
        is_active=True,
        target_kind=DeviceGameRealtimeBinding.TARGET_ARENA_LANE,
    )
    pushed: list[dict] = []
    envelope = {
        "device_id": "box-idle",
        "game_session_id": f"arena-lane-{lane.pk}",
        "speed_mps": 3.0,
        "steering_deg": 0.0,
        "server_ts_ms": int(time.time() * 1000),
    }
    ok = handle_motion_message(
        json.dumps(envelope),
        coalescer=MotionCoalescer(),
        push=pushed.append,
    )
    assert ok is False
    assert pushed == []


@pytest.mark.django_db
def test_handle_motion_message_non_arena_ignores_race_idle(settings, tmp_path):
    """Session/vehicle bindings are not gated by arena race status."""
    from luanti.services.arena_race import state as race_state

    settings.MCC_LUANTI_ARENA_STATE_PATH = str(tmp_path / "arena_state_non.json")
    race_state.update_state(status=race_state.STATUS_IDLE)
    account = LuantiAccount.objects.create(login_name="velo3")
    session = LuantiSession.objects.create(
        account=account,
        login_name="velo3",
        status=LuantiSession.STATUS_ACTIVE,
    )
    device = Device.objects.create(name="box-session")
    DeviceConfiguration.objects.create(device=device, game_realtime_enabled=True)
    DeviceGameRealtimeBinding.objects.create(
        device=device,
        luanti_session=session,
        game_session_id=str(session.pk),
        is_active=True,
        target_kind=DeviceGameRealtimeBinding.TARGET_VEHICLE,
        arena_lane=None,
    )
    pushed: list[dict] = []
    envelope = {
        "device_id": "box-session",
        "game_session_id": str(session.pk),
        "speed_mps": 1.5,
        "steering_deg": 0.0,
        "server_ts_ms": int(time.time() * 1000),
    }
    ok = handle_motion_message(
        json.dumps(envelope),
        coalescer=MotionCoalescer(),
        push=pushed.append,
    )
    assert ok is True
    assert len(pushed) == 1