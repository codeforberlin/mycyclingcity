# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import pytest
from decimal import Decimal
from django.db import transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from api.models import HourlyMetric
from api.services.velos_earn import apply_velos_earn
from api.services.velos_redemption import redeem_cyclist_velos
from api.tests.conftest import CyclistFactory, DeviceFactory, GroupFactory
from api.velos import calculate_velos_for_device
from minecraft.models import MinecraftOutboxEvent


@pytest.mark.unit
@pytest.mark.django_db
class TestApplyVelosEarn:
    def test_credits_balance_and_group_ledger(self):
        leaf_group = GroupFactory(name='Leaf')
        cyclist = CyclistFactory()
        cyclist.groups.add(leaf_group)
        device = DeviceFactory(group=leaf_group)
        config = device.configuration
        config.wheel_size = 2300.0
        config.paedagogischer_bonus = 0.0
        config.save()

        delta = apply_velos_earn(cyclist, device, Decimal('2.0'))
        assert delta == 200

        cyclist.save()
        cyclist.refresh_from_db()
        leaf_group.refresh_from_db()
        assert cyclist.velos_balance == 200
        assert leaf_group.velos_total == 200
        assert leaf_group.velos_spendable == 200

    def test_incremental_updates_match_session_total(self):
        """Sum of per-update Velos (map avatar) equals single-floor session Velos (toast).

        Many small distance deltas must not accumulate rounding loss: crediting
        the cumulative difference makes the summed deltas telescope to the same
        value the session/toast shows (floor of the whole cumulative distance).
        """
        from api.velos import calculate_session_velos, calculate_velos_for_device

        leaf_group = GroupFactory(name='Leaf-Round')
        cyclist = CyclistFactory()
        cyclist.groups.add(leaf_group)
        device = DeviceFactory(group=leaf_group)
        config = device.configuration
        config.wheel_size = 2075.0  # fractional FKM factor so rounding matters
        config.paedagogischer_bonus = 0.0
        config.save()

        deltas = [Decimal('0.023')] * 20
        cumulative = Decimal('0')
        summed_avatar_velos = 0
        for delta in deltas:
            cumulative += delta
            summed_avatar_velos += apply_velos_earn(
                cyclist, device, delta, cumulative_mileage_after=cumulative
            )

        toast_velos = calculate_session_velos(cumulative, device)

        # Avatar (sum of deltas) is identical to toast (single cumulative floor).
        assert summed_avatar_velos == toast_velos

        # Group ledger (DB-backed) accumulates the same telescoped total.
        leaf_group.refresh_from_db()
        assert leaf_group.velos_total == toast_velos

        # Legacy per-delta rounding would have lost Velos (the original bug).
        legacy_summed = sum(calculate_velos_for_device(d, device) for d in deltas)
        assert legacy_summed < toast_velos

    def test_skips_operator_box(self):
        leaf_group = GroupFactory(name='Leaf')
        cyclist = CyclistFactory()
        cyclist.groups.add(leaf_group)
        device = DeviceFactory(group=leaf_group, is_operator_box=True)

        assert apply_velos_earn(cyclist, device, Decimal('1.0')) == 0
        cyclist.refresh_from_db()
        leaf_group.refresh_from_db()
        assert cyclist.velos_balance == 0
        assert leaf_group.velos_total == 0

    def test_queues_minecraft_for_registered_group(self):
        leaf_group = GroupFactory(name='Leaf', mc_username='team_alpha')
        from minecraft.models import MinecraftTeamRegistration

        MinecraftTeamRegistration.objects.create(
            group=leaf_group,
            mc_username='team_alpha',
            is_active=True,
            was_ever_registered=True,
        )
        cyclist = CyclistFactory()
        cyclist.groups.add(leaf_group)
        device = DeviceFactory(group=leaf_group)
        config = device.configuration
        config.wheel_size = 2300.0
        config.paedagogischer_bonus = 0.0
        config.save()

        apply_velos_earn(cyclist, device, Decimal('1.0'))

        event = MinecraftOutboxEvent.objects.filter(
            event_type=MinecraftOutboxEvent.EVENT_UPDATE_TEAM_VELOS,
        ).first()
        assert event is not None
        assert event.payload['player'] == 'team_alpha'
        assert event.payload['spendable_delta'] == 100

    def test_does_not_queue_minecraft_without_registration(self):
        leaf_group = GroupFactory(name='Leaf', mc_username='team_alpha')
        cyclist = CyclistFactory()
        cyclist.groups.add(leaf_group)
        device = DeviceFactory(group=leaf_group)
        config = device.configuration
        config.wheel_size = 2300.0
        config.paedagogischer_bonus = 0.0
        config.save()

        apply_velos_earn(cyclist, device, Decimal('1.0'))

        assert not MinecraftOutboxEvent.objects.filter(
            event_type=MinecraftOutboxEvent.EVENT_UPDATE_TEAM_VELOS,
        ).exists()

    def test_plan_live_convert_error_does_not_block_earn(
        self, settings, monkeypatch, django_capture_on_commit_callbacks
    ):
        settings.LUANTI_PLAN_AUTO_CONVERT_ENABLED = True

        def _boom(_velos_added: int) -> int:
            raise RuntimeError("plan tick failed")

        monkeypatch.setattr(
            "luanti.services.plan.tick_plan_live_convert_on_earn",
            _boom,
        )

        leaf_group = GroupFactory(name='Leaf-plan-safe')
        cyclist = CyclistFactory()
        cyclist.groups.add(leaf_group)
        device = DeviceFactory(group=leaf_group)
        config = device.configuration
        config.wheel_size = 2300.0
        config.paedagogischer_bonus = 0.0
        config.save()

        with django_capture_on_commit_callbacks(execute=True):
            with transaction.atomic():
                delta = apply_velos_earn(cyclist, device, Decimal('1.0'))
                cyclist.save(update_fields=['velos_balance'])
        assert delta == 100

        cyclist.refresh_from_db()
        leaf_group.refresh_from_db()
        assert cyclist.velos_balance == 100
        assert leaf_group.velos_spendable == 100


@pytest.mark.unit
@pytest.mark.django_db
class TestUpdateDataVelosIntegration:
    def _setup(self):
        leaf_group = GroupFactory(name='Class 1a')
        cyclist = CyclistFactory(id_tag='velos-integration-tag')
        cyclist.groups.add(leaf_group)
        device = DeviceFactory(name='velos-int-dev', group=leaf_group)
        config = device.configuration
        config.wheel_size = 2300.0
        config.paedagogischer_bonus = 0.0
        config.save()
        return cyclist, device, leaf_group

    def test_update_data_increases_velos_balance_and_ledger(self, api_key):
        cyclist, device, child_group = self._setup()

        client = Client()
        response = client.post(
            reverse('update_data'),
            data=json.dumps({
                'id_tag': cyclist.id_tag,
                'device_id': device.name,
                'distance': '1.00000',
            }),
            content_type='application/json',
            HTTP_X_API_KEY=api_key,
        )

        assert response.status_code == 200
        expected_velos = calculate_velos_for_device(Decimal('1.0'), device)

        cyclist.refresh_from_db()
        child_group.refresh_from_db()
        assert cyclist.velos_balance == expected_velos
        assert child_group.velos_total == expected_velos
        assert child_group.velos_spendable == expected_velos

    def test_update_data_accumulates_intervals_and_last_reported(self, api_key):
        cyclist, device, _leaf_group = self._setup()
        client = Client()
        for distance in ('0.05000', '0.05000'):
            response = client.post(
                reverse('update_data'),
                data=json.dumps({
                    'id_tag': cyclist.id_tag,
                    'device_id': device.name,
                    'distance': distance,
                }),
                content_type='application/json',
                HTTP_X_API_KEY=api_key,
            )
            assert response.status_code == 200
        device.refresh_from_db()
        cyclist.refresh_from_db()
        assert device.distance_total == Decimal('0.10000')
        assert cyclist.distance_total == Decimal('0.10000')
        assert device.last_reported_interval == Decimal('0.05000')
        assert device.last_reported_at is not None

    def test_redemption_does_not_change_hourly_metric_velos(self, api_key):
        cyclist, device, child_group = self._setup()

        client = Client()
        client.post(
            reverse('update_data'),
            data=json.dumps({
                'id_tag': cyclist.id_tag,
                'device_id': device.name,
                'distance': '1.00000',
            }),
            content_type='application/json',
            HTTP_X_API_KEY=api_key,
        )

        metric = HourlyMetric.objects.create(
            cyclist=cyclist,
            device=device,
            timestamp=timezone.now(),
            distance_km=Decimal('0.50000'),
            group_at_time=child_group,
        )
        metric_velos_before = metric.velos

        redeem_cyclist_velos(cyclist)

        cyclist.refresh_from_db()
        assert cyclist.velos_balance == 0

        metric.refresh_from_db()
        assert metric.velos == metric_velos_before

        child_group.refresh_from_db()
        assert child_group.velos_total > 0
