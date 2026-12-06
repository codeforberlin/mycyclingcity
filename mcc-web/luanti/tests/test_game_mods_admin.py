# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse


@pytest.fixture
def staff_user(db):
    User = get_user_model()
    return User.objects.create_user(username="staff", password="x", is_staff=True)


@pytest.fixture
def mods_manager(db):
    User = get_user_model()
    user = User.objects.create_user(username="mods_mgr", password="x", is_staff=True)
    perm = Permission.objects.get(
        codename="manage_luanti_game_mods", content_type__app_label="luanti"
    )
    user.user_permissions.add(perm)
    return user


@pytest.mark.django_db
def test_game_mods_forbidden_without_perm(client, staff_user):
    client.force_login(staff_user)
    url = reverse("admin:luanti_game_mods")
    resp = client.get(url)
    assert resp.status_code == 302


@pytest.mark.django_db
def test_game_mods_ok_with_perm(client, mods_manager):
    client.force_login(mods_manager)
    url = reverse("admin:luanti_game_mods")
    resp = client.get(url)
    assert resp.status_code == 200
    assert "Spiel-Mods" in resp.content.decode()