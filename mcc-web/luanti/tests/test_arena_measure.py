# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import pytest

from luanti.services.arena_measure import (
    apply_measure_result,
    apply_path_snapshot,
    empty_measure,
    get_measure_status,
)
from luanti.services.arena_race import state as race_state


@pytest.mark.django_db
def test_apply_measure_result_builds_summary(settings, tmp_path):
    settings.MCC_LUANTI_ARENA_STATE_PATH = str(tmp_path / "arena_measure.json")
    race_state.update_state(
        measure={
            "active": True,
            "started_at": 1.0,
            "finished_at": None,
            "lanes": {
                "1": {
                    "lane_id": "1",
                    "lane_name": "Spur 1",
                    "cyclist": "A",
                    "device_name": "box-1",
                    "blocks": None,
                    "path_m": None,
                    "done": False,
                },
                "2": {
                    "lane_id": "2",
                    "lane_name": "Spur 2",
                    "cyclist": "B",
                    "device_name": "box-2",
                    "blocks": None,
                    "path_m": None,
                    "done": False,
                },
            },
            "summary": None,
        }
    )
    apply_measure_result("1", device_id="box-1", blocks=120, path_m=118.5)
    st = get_measure_status()
    assert st["lanes"]["1"]["done"] is True
    assert st["lanes"]["1"]["blocks"] == 120
    assert st["active"] is True
    assert st["summary"]["complete"] is False

    apply_measure_result("2", device_id="box-2", blocks=120, path_m=119.0)
    st = get_measure_status()
    assert st["active"] is False
    assert st["summary"]["complete"] is True
    assert st["summary"]["blocks_equal"] is True
    assert st["summary"]["median_blocks"] == 120
    assert st["summary"]["max_delta_blocks"] == 0


@pytest.mark.django_db
def test_apply_measure_result_detects_unequal(settings, tmp_path):
    settings.MCC_LUANTI_ARENA_STATE_PATH = str(tmp_path / "arena_measure_unequal.json")
    race_state.update_state(
        measure={
            "active": True,
            "lanes": {
                "1": {"lane_id": "1", "lane_name": "A", "done": False},
                "2": {"lane_id": "2", "lane_name": "B", "done": False},
            },
            "summary": None,
        }
    )
    apply_measure_result("1", blocks=100, path_m=100.0)
    apply_measure_result("2", blocks=105, path_m=104.0)
    st = get_measure_status()
    assert st["summary"]["blocks_equal"] is False
    assert st["summary"]["max_delta_blocks"] == 2.5 or st["summary"]["max_delta_blocks"] == 5
    # median of 100 and 105 is 102.5 → deltas 2.5 and 2.5
    assert float(st["summary"]["max_delta_blocks"]) == 2.5


@pytest.mark.django_db
def test_empty_measure_default(settings, tmp_path):
    settings.MCC_LUANTI_ARENA_STATE_PATH = str(tmp_path / "arena_empty.json")
    race_state.save_state(race_state.default_state())
    st = get_measure_status()
    assert st["active"] is False
    assert st["lanes"] == {}
    assert empty_measure()["summary"] is None


@pytest.mark.django_db
def test_apply_path_snapshot_updates_live_distance(settings, tmp_path):
    settings.MCC_LUANTI_ARENA_STATE_PATH = str(tmp_path / "arena_paths.json")
    race_state.update_state(
        status=race_state.STATUS_RUNNING,
        live={"1": {"cyclist": "A", "lap": 2}, "2": {"cyclist": "B", "lap": 2}},
    )
    apply_path_snapshot(
        [
            {"lane_id": "1", "path_m": 42.5, "blocks": 41},
            {"lane_id": "2", "path_m": 43.0, "blocks": 42},
        ]
    )
    live = race_state.load_state()["live"]
    assert live["1"]["distance_m"] == 42.5
    assert live["1"]["rail_blocks"] == 41
    assert live["2"]["distance_m"] == 43.0
