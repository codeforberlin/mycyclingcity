# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import pytest

from luanti.models import LuantiAccount
from luanti.services.session_control import join_payload, privs_for_account, start_session


@pytest.mark.django_db
def test_privs_play_plan_build_no_fly_by_default():
    acc = LuantiAccount.objects.create(login_name="FlyOff", id_tag="FlyOff")
    for mode in ("play", "plan", "build"):
        privs = privs_for_account(acc, mode)
        assert "fly" not in privs
        assert "noclip" not in privs
    watch = privs_for_account(acc, "watch")
    assert "fly" in watch
    assert "noclip" in watch


@pytest.mark.django_db
def test_privs_optional_fly_from_account_without_session():
    acc = LuantiAccount.objects.create(
        login_name="FlyAcc", id_tag="FlyAcc", allow_fly=True
    )
    assert "fly" in privs_for_account(acc, "play")
    assert "fly" in privs_for_account(acc, "plan")
    assert "fly" in privs_for_account(acc, "build")
    assert "noclip" not in privs_for_account(acc, "play")


@pytest.mark.django_db
def test_privs_session_allow_fly_overrides_account_false():
    acc = LuantiAccount.objects.create(login_name="FlySess", id_tag="FlySess", allow_fly=False)
    session = start_session(account=acc, mode="build", duration=10, allow_fly=True)
    assert session.allow_fly is True
    privs = privs_for_account(acc, "build", session=session)
    assert "fly" in privs
    assert "noclip" not in privs
    payload = join_payload(acc.login_name)
    assert "fly" in payload["privs"]
    assert "noclip" not in payload["privs"]


@pytest.mark.django_db
def test_start_session_defaults_allow_fly_from_account():
    acc = LuantiAccount.objects.create(
        login_name="FlyDef", id_tag="FlyDef", allow_fly=True
    )
    session = start_session(account=acc, mode="play", duration=5)
    assert session.allow_fly is True
    assert "fly" in join_payload(acc.login_name)["privs"]


@pytest.mark.django_db
def test_start_session_explicit_allow_fly_false():
    acc = LuantiAccount.objects.create(
        login_name="FlyExpl", id_tag="FlyExpl", allow_fly=True
    )
    session = start_session(account=acc, mode="play", duration=5, allow_fly=False)
    assert session.allow_fly is False
    assert "fly" not in join_payload(acc.login_name)["privs"]


@pytest.mark.django_db
def test_server_op_respects_allow_fly_checkbox():
    acc = LuantiAccount.objects.create(
        login_name="FlyOp", id_tag="FlyOp", server_op=True, allow_fly=False
    )
    session = start_session(account=acc, mode="build", duration=5, allow_fly=False)
    privs = privs_for_account(acc, "build", session=session)
    assert "server" in privs
    assert "fly" not in privs
    assert "noclip" not in privs
    session.allow_fly = True
    session.save(update_fields=["allow_fly"])
    privs_on = privs_for_account(acc, "build", session=session)
    assert "fly" in privs_on
    assert "noclip" not in privs_on
    watch = privs_for_account(acc, "watch", session=session)
    assert "fly" in watch
    assert "noclip" in watch
