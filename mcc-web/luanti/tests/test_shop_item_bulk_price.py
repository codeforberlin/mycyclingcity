# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

import pytest
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from luanti.models import LuantiShopCategory, LuantiShopItem

User = get_user_model()


@pytest.mark.django_db
def test_shop_item_admin_bulk_set_price():
    su = User.objects.create_superuser(
        username="shop-price-admin",
        email="shop-price@example.com",
        password="testpass123",
    )
    client = Client()
    client.force_login(su)

    cat = LuantiShopCategory.objects.create(slug="bulk-price", name="Bulk", enabled=True)
    a = LuantiShopItem.objects.create(
        category=cat,
        item_name="mcl_core:dirt",
        buy_price_velos=3,
        enabled=True,
    )
    b = LuantiShopItem.objects.create(
        category=cat,
        item_name="mcl_core:stone",
        buy_price_velos=7,
        enabled=True,
    )

    url = reverse("admin:luanti_luantishopitem_changelist")
    step1 = client.post(
        url,
        {
            "action": "action_set_buy_price_velos",
            ACTION_CHECKBOX_NAME: [str(a.pk), str(b.pk)],
        },
        follow=True,
    )
    assert step1.status_code == 200
    assert b"Kaufpreis f\xc3\xbcr Shop-Artikel setzen" in step1.content

    step2 = client.post(
        url,
        {
            "action": "action_set_buy_price_velos",
            "post": "yes",
            "buy_price_velos": "12",
            ACTION_CHECKBOX_NAME: [str(a.pk), str(b.pk)],
        },
        follow=True,
    )
    assert step2.status_code == 200

    a.refresh_from_db()
    b.refresh_from_db()
    assert a.buy_price_velos == 12
    assert b.buy_price_velos == 12