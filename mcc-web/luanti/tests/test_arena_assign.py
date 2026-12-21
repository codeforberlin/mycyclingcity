# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from api.models import Cyclist, CyclistDeviceCurrentMileage, Group, GroupType
from iot.models import Device, DeviceGameRealtimeBinding
from luanti.models import LuantiAccount, LuantiArenaLane, LuantiArenaAssignment
from luanti.services.arena_assign import (
    auto_assign_luanti_arena,
    clear_all_assignments,
    match_luanti_account,
    save_assignments_from_raw,
    sync_binding_for_assignment,
)

User = get_user_model()


@pytest.fixture
def group_type(db):
    gtype, _ = GroupType.objects.get_or_create(name="ArenaTestType", defaults={"is_active": True})
    return gtype


@pytest.fixture
def arena_lane(db):
    return LuantiArenaLane.objects.create(name="Lane1", sort_order=1, enabled=True)


@pytest.fixture
def arena_staff(db):
    user = User.objects.create_user(username="arena_op", password="x", is_staff=True)
    perm = Permission.objects.get(codename="access_luanti_arena", content_type__app_label="luanti")
    user.user_permissions.add(perm)
    return user


@pytest.mark.django_db
def test_match_luanti_account_by_login(arena_lane):
    LuantiAccount.objects.create(login_name="kid1", id_tag="kid1", is_active=True)
    assert match_luanti_account("kid1") is not None


@pytest.mark.django_db
def test_save_assignment_creates_binding(arena_lane, group_type):
    top = Group.objects.create(name="TOP", is_visible=True, group_type=group_type)
    cyclist = Cyclist.objects.create(user_id="kid1", id_tag="kid1", is_visible=True)
    cyclist.groups.add(top)
    device = Device.objects.create(name="box-1", group=top, is_arena_sim_allowed=True)
    save_assignments_from_raw(
        [{"lane_id": str(arena_lane.pk), "cyclist": "kid1", "device_name": "box-1"}]
    )
    row = LuantiArenaAssignment.objects.get(lane=arena_lane)
    assert row.device_id == device.pk
    binding = DeviceGameRealtimeBinding.objects.filter(device=device, is_active=True).first()
    assert binding is not None
    assert binding.arena_lane_id == arena_lane.pk
    assert binding.game_session_id == f"arena-lane-{arena_lane.pk}"
    assert binding.luanti_session_id is None


@pytest.mark.django_db
def test_sync_binding_deactivates_other_devices_on_same_lane(arena_lane, group_type):
    """Stale ESP binding on a lane must not stay active beside the assigned sim box."""
    top = Group.objects.create(name="TOP-bind", is_visible=True, group_type=group_type)
    stale = Device.objects.create(name="old-esp", group=top, is_arena_sim_allowed=True)
    DeviceGameRealtimeBinding.objects.create(
        device=stale,
        arena_lane=arena_lane,
        game_session_id=f"arena-lane-{arena_lane.pk}",
        is_active=True,
        target_kind=DeviceGameRealtimeBinding.TARGET_ARENA_LANE,
    )
    box = Device.objects.create(name="sim-box", group=top, is_arena_sim_allowed=True)
    Cyclist.objects.create(user_id="SimKid", id_tag="simkid", is_visible=True)
    save_assignments_from_raw(
        [{"lane_id": str(arena_lane.pk), "cyclist": "SimKid", "device_name": "sim-box"}]
    )
    assert DeviceGameRealtimeBinding.objects.filter(device=stale, is_active=True).count() == 0
    active = DeviceGameRealtimeBinding.objects.filter(arena_lane=arena_lane, is_active=True)
    assert active.count() == 1
    assert active.first().device_id == box.pk


@pytest.mark.django_db
def test_auto_assign_prefers_active_pair(arena_lane, group_type):
    top = Group.objects.create(name="TOP2", is_visible=True, group_type=group_type)
    cyclist = Cyclist.objects.create(
        user_id="Anna",
        id_tag="anna",
        is_visible=True,
        is_arena_sim_allowed=True,
    )
    cyclist.groups.add(top)
    device = Device.objects.create(
        name="arena-box",
        group=top,
        is_arena_sim_allowed=True,
    )
    CyclistDeviceCurrentMileage.objects.create(
        cyclist=cyclist,
        device=device,
        last_activity=timezone.now(),
        last_power_w=50,
    )
    result = auto_assign_luanti_arena(top.pk)
    assert result["assigned"] == 1
    row = LuantiArenaAssignment.objects.get(lane=arena_lane)
    assert row.cyclist_user_id == "Anna"
    assert row.device.name == "arena-box"


@pytest.mark.django_db
def test_arena_control_page(arena_lane, arena_staff):
    client = Client()
    client.force_login(arena_staff)
    resp = client.get(reverse("admin:luanti_arena"))
    assert resp.status_code == 200
    assert "Lane1" in resp.content.decode()


@pytest.mark.django_db
def test_arena_sim_requires_permission(arena_lane, arena_staff):
    sim_perm = Permission.objects.get(
        codename="run_luanti_arena_sim", content_type__app_label="luanti"
    )
    client = Client()
    client.force_login(arena_staff)
    denied = client.get(reverse("admin:luanti_arena_sim"))
    assert denied.status_code != 200
    arena_staff.user_permissions.add(sim_perm)
    assert client.get(reverse("admin:luanti_arena_sim")).status_code == 200


@pytest.mark.django_db
def test_arena_top_filter_alle_clears_sticky_session(arena_lane, group_type):
    """Selecting \"Alle\" must not restore the previous TOP from the session."""
    from django.test import RequestFactory

    from luanti.arena_views import SESSION_TOP_GROUP_KEY, _resolve_top_group_id

    top_a = Group.objects.create(name="TOP-A", parent=None, is_visible=True, group_type=group_type)
    Group.objects.create(name="TOP-B", parent=None, is_visible=True, group_type=group_type)
    admin = User.objects.create_superuser(
        username="arena_admin_top", password="x", email="a@b.c"
    )
    client = Client()
    client.force_login(admin)
    resp = client.get(reverse("admin:luanti_arena"), {"top_group": str(top_a.pk)})
    assert resp.status_code == 200
    assert client.session.get(SESSION_TOP_GROUP_KEY) == top_a.pk
    resp_all = client.get(reverse("admin:luanti_arena"), {"top_group": ""})
    assert resp_all.status_code == 200
    assert client.session.get(SESSION_TOP_GROUP_KEY) is None
    assert resp_all.context["selected_top_group_id"] is None

    factory = RequestFactory()
    req = factory.get("/admin/luanti/arena/", {"top_group": ""})
    req.user = admin
    session = client.session
    session[SESSION_TOP_GROUP_KEY] = top_a.pk
    session.save()
    req.session = session
    assert _resolve_top_group_id(req) is None
    assert req.session.get(SESSION_TOP_GROUP_KEY) is None


@pytest.mark.django_db
def test_revoke_cyclist_sim_clears_luanti_assignment(arena_lane, group_type):
    top = Group.objects.create(name="TOP-SimRevoke", is_visible=True, group_type=group_type)
    cyclist = Cyclist.objects.create(
        user_id="RevokeKid",
        id_tag="revoke-kid",
        is_visible=True,
        is_arena_sim_allowed=True,
    )
    cyclist.groups.add(top)
    device = Device.objects.create(name="revoke-box", group=top, is_arena_sim_allowed=True)
    save_assignments_from_raw(
        [
            {
                "lane_id": str(arena_lane.pk),
                "cyclist": "RevokeKid",
                "device_name": "revoke-box",
            }
        ]
    )
    row = LuantiArenaAssignment.objects.get(lane=arena_lane)
    assert row.cyclist_user_id == "RevokeKid"
    assert row.device_id == device.pk

    cyclist.is_arena_sim_allowed = False
    cyclist.save()
    row.refresh_from_db()
    assert row.cyclist_user_id == ""
    assert row.device_id is None


@pytest.mark.django_db
def test_clear_assignments_button(arena_lane, arena_staff, group_type):
    top = Group.objects.create(name="TOP-ClearBtn", is_visible=True, group_type=group_type)
    Cyclist.objects.create(user_id="ClearKid", id_tag="clear-kid", is_visible=True)
    Device.objects.create(name="clear-btn-box", group=top, is_arena_sim_allowed=True)
    save_assignments_from_raw(
        [
            {
                "lane_id": str(arena_lane.pk),
                "cyclist": "ClearKid",
                "device_name": "clear-btn-box",
            }
        ]
    )
    assert LuantiArenaAssignment.objects.get(lane=arena_lane).cyclist_user_id == "ClearKid"

    client = Client()
    client.force_login(arena_staff)
    resp = client.post(
        reverse("admin:luanti_arena"),
        {"action": "clear_assignments", "top_group_id": ""},
    )
    assert resp.status_code == 302
    assert LuantiArenaAssignment.objects.get(lane=arena_lane).cyclist_user_id == ""


@pytest.mark.django_db
def test_auto_assign_replaces_stale_lanes(arena_lane, group_type):
    """Aktive erkennen must clear lanes that no longer have an active pair."""
    lane2 = LuantiArenaLane.objects.create(name="Lane2", sort_order=2, enabled=True)
    top = Group.objects.create(name="TOP-Replace", is_visible=True, group_type=group_type)
    anna = Cyclist.objects.create(
        user_id="AnnaOnly", id_tag="anna-only", is_visible=True, is_arena_sim_allowed=True
    )
    anna.groups.add(top)
    stale = Cyclist.objects.create(
        user_id="StaleKid", id_tag="stale", is_visible=True, is_arena_sim_allowed=True
    )
    stale.groups.add(top)
    box = Device.objects.create(name="replace-box", group=top, is_arena_sim_allowed=True)
    Device.objects.create(name="stale-box", group=top, is_arena_sim_allowed=True)
    save_assignments_from_raw(
        [
            {"lane_id": str(arena_lane.pk), "cyclist": "AnnaOnly", "device_name": "replace-box"},
            {"lane_id": str(lane2.pk), "cyclist": "StaleKid", "device_name": "stale-box"},
        ]
    )
    CyclistDeviceCurrentMileage.objects.create(
        cyclist=anna,
        device=box,
        last_activity=timezone.now(),
        last_power_w=40,
    )
    result = auto_assign_luanti_arena(top.pk)
    assert result["assigned"] == 1
    assert LuantiArenaAssignment.objects.get(lane=arena_lane).cyclist_user_id == "AnnaOnly"
    assert LuantiArenaAssignment.objects.get(lane=lane2).cyclist_user_id == ""


@pytest.mark.django_db
def test_reverse_lane_pushes_cart_command(arena_lane, arena_staff, group_type, monkeypatch):
    top = Group.objects.create(name="TOP-Rev", is_visible=True, group_type=group_type)
    Cyclist.objects.create(user_id="RevKid", id_tag="rev-kid", is_visible=True)
    device = Device.objects.create(name="rev-box", group=top, is_arena_sim_allowed=True)
    save_assignments_from_raw(
        [
            {
                "lane_id": str(arena_lane.pk),
                "cyclist": "RevKid",
                "device_name": "rev-box",
            }
        ]
    )
    pushed: list[dict] = []

    def _push(payload):
        pushed.append(payload)
        return True

    monkeypatch.setattr(
        "luanti.arena_views.LuantiEventConsumer.push_to_all_sync",
        _push,
    )
    client = Client()
    client.force_login(arena_staff)
    resp = client.post(
        reverse("admin:luanti_arena"),
        {"action": "reverse_lane", "lane_id": str(arena_lane.pk)},
    )
    assert resp.status_code == 302
    reverses = [
        p for p in pushed if p.get("type") == "CART_COMMAND" and p.get("op") == "reverse"
    ]
    assert reverses
    assert reverses[0]["lane_id"] == str(arena_lane.pk)
    assert reverses[0]["device_id"] == device.name


@pytest.mark.django_db
def test_arena_sim_only_sticky_across_reload(arena_lane, arena_staff):
    """\"Nur Simulations-Freigabe\" must stay checked after GET without the query param."""
    from luanti.arena_views import SESSION_ARENA_SIM_ONLY_KEY

    client = Client()
    client.force_login(arena_staff)
    url = reverse("admin:luanti_arena")
    resp = client.get(url, {"arena_sim_only": "1"})
    assert resp.status_code == 200
    assert resp.context["arena_sim_only"] is True
    assert client.session.get(SESSION_ARENA_SIM_ONLY_KEY) is True
    # Plain reload / menu navigation without query param
    resp2 = client.get(url)
    assert resp2.status_code == 200
    assert resp2.context["arena_sim_only"] is True
    # Explicit off must clear sticky session (not fall back to previous True)
    resp3 = client.get(url, {"arena_sim_only": "0"})
    assert resp3.status_code == 200
    assert resp3.context["arena_sim_only"] is False
    assert client.session.get(SESSION_ARENA_SIM_ONLY_KEY) is False
    resp4 = client.get(url)
    assert resp4.context["arena_sim_only"] is False