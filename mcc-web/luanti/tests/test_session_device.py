# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse

from api.models import Group, GroupType
from iot.models import Device, DeviceConfiguration, DeviceGameRealtimeBinding
from luanti.models import LuantiAccount
from luanti.services.session_control import join_payload, start_session
from luanti.services.session_device import (
    bind_device_to_luanti_session,
    bound_device_names_by_session_ids,
    bound_device_payload_for_session,
    get_bound_device_for_session,
)


@pytest.fixture
def top_and_account(db):
    gtype, _ = GroupType.objects.get_or_create(name="SessionDeviceTopType")
    top = Group.objects.create(
        name="TOP-Device", parent=None, is_visible=True, group_type=gtype
    )
    account = LuantiAccount.objects.create(
        login_name="BoxPlayer",
        id_tag="BoxPlayer",
        assigned_to_group=top,
        is_active=True,
    )
    return top, account


@pytest.fixture
def mcc_box(top_and_account):
    top, _account = top_and_account
    device = Device.objects.create(
        name="box-vis",
        display_name="Lenker-Box 1",
        group=top,
        is_visible=True,
    )
    DeviceConfiguration.objects.create(device=device, game_realtime_enabled=True)
    return device


@pytest.mark.django_db
def test_bind_and_payload_for_session(top_and_account, mcc_box):
    _top, account = top_and_account
    session = start_session(account=account, mode="play", duration=15)
    assert get_bound_device_for_session(session) is None
    empty = bound_device_payload_for_session(session)
    assert empty["mcc_box_name"] == ""
    assert empty["mcc_box_id"] is None

    bind_device_to_luanti_session(session, mcc_box)
    assert get_bound_device_for_session(session) == mcc_box
    payload = bound_device_payload_for_session(session)
    assert payload["mcc_box_name"] == "Lenker-Box 1"
    assert payload["mcc_box_id"] == mcc_box.pk
    names = bound_device_names_by_session_ids([session.session_id])
    assert names[str(session.session_id)] == "Lenker-Box 1"


@pytest.mark.django_db
def test_join_payload_includes_mcc_box(top_and_account, mcc_box):
    _top, account = top_and_account
    session = start_session(account=account, mode="play", duration=15)
    unbound = join_payload(account.login_name)
    assert unbound["ok"] is True
    assert unbound["mcc_box_name"] == ""
    assert unbound["mcc_box_id"] is None

    bind_device_to_luanti_session(session, mcc_box)
    bound = join_payload(account.login_name)
    assert bound["ok"] is True
    assert bound["mcc_box_name"] == "Lenker-Box 1"
    assert bound["mcc_box_id"] == mcc_box.pk


@pytest.mark.django_db
def test_admin_session_card_shows_bound_device(client, top_and_account, mcc_box):
    top, account = top_and_account
    session = start_session(account=account, mode="play", duration=15)
    bind_device_to_luanti_session(session, mcc_box)

    User = get_user_model()
    op = User.objects.create_user(username="box_op", password="x", is_staff=True)
    perm = Permission.objects.get(codename="manage_luanti_sessions")
    op.user_permissions.add(perm)
    op.managed_groups.add(top)
    client.force_login(op)

    response = client.get(reverse("admin:luanti_sessions"), {"top": top.pk})
    assert response.status_code == 200
    cards = response.context["session_cards"]
    row = next(c for c in cards if c["account"].pk == account.pk)
    assert row["bound_device_name"] == "Lenker-Box 1"
    assert b"Lenker-Box 1" in response.content
    assert DeviceGameRealtimeBinding.objects.filter(
        luanti_session=session, is_active=True, device=mcc_box
    ).exists()
