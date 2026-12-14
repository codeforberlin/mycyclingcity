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