# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.db import migrations, models
from django.db.models import F


def aggregate_purchase_credits_to_refund_pool(apps, schema_editor):
    Group = apps.get_model("api", "Group")
    LuantiShopPurchaseCredit = apps.get_model("luanti", "LuantiShopPurchaseCredit")
    LuantiShopItem = apps.get_model("luanti", "LuantiShopItem")

    prices: dict[str, int] = {}
    for row in LuantiShopItem.objects.all().only("item_name", "buy_price_velos"):
        prices[str(row.item_name)] = int(row.buy_price_velos or 0)

    totals: dict[int, int] = {}
    for credit in LuantiShopPurchaseCredit.objects.all().only(
        "group_id", "item_name", "quantity"
    ):
        qty = int(credit.quantity or 0)
        if qty <= 0:
            continue
        unit = prices.get(str(credit.item_name), 0)
        if unit <= 0:
            unit = 1
        totals[int(credit.group_id)] = totals.get(int(credit.group_id), 0) + qty * unit

    for group_id, amount in totals.items():
        if amount <= 0:
            continue
        Group.objects.filter(pk=group_id).update(refund_pool_velos=F("refund_pool_velos") + amount)


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0031_group_luanti_shop_sell_own_wallet_credit_only"),
        ("luanti", "0001_luanti_integration"),
    ]

    operations = [
        migrations.AddField(
            model_name="group",
            name="refund_pool_velos",
            field=models.PositiveIntegerField(
                default=0,
                help_text="Gebundene Velos aus Shop-Käufen/Umwandlungen; Verkauf/Craft senken den Pool.",
                verbose_name="Shop-Pfand-Pool (Velos)",
            ),
        ),
        migrations.RunPython(
            aggregate_purchase_credits_to_refund_pool,
            migrations.RunPython.noop,
        ),
    ]