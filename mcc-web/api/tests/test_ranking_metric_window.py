# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from api.helpers import (
    RankingMetricWindow,
    build_hierarchy_from_parent_groups,
    _calculate_group_km_in_window,
    _calculate_group_velos_in_window,
)
from api.models import HourlyMetric
from api.tests.conftest import CyclistFactory, DeviceFactory, GroupFactory


@pytest.mark.unit
@pytest.mark.django_db
class TestRankingMetricWindow:
    def test_bounded_window_aggregates_velos_and_km(self):
        parent = GroupFactory(name='WinTop', parent=None)
        leaf = GroupFactory(name='WinLeaf', parent=parent)
        device = DeviceFactory()
        cyclist = CyclistFactory()
        cyclist.groups.add(leaf)
        now = timezone.now()
        metric = HourlyMetric.objects.create(
            device=device,
            cyclist=cyclist,
            timestamp=now - timedelta(hours=2),
            distance_km=Decimal('2.50000'),
            group_at_time=leaf,
            velos=25,
        )

        start = now - timedelta(days=1)
        velos_map = _calculate_group_velos_in_window([parent, leaf], start, now, use_cache=False)
        km_map = _calculate_group_km_in_window([parent, leaf], start, now, use_cache=False)

        expected_velos = int(metric.velos)
        assert velos_map[leaf.id] == expected_velos
        assert velos_map[parent.id] == expected_velos
        assert km_map[leaf.id] == pytest.approx(2.5)
        assert km_map[parent.id] == pytest.approx(2.5)

    def test_hierarchy_uses_period_km_for_day_preset(self):
        parent = GroupFactory(name='DayTop', parent=None)
        leaf = GroupFactory(name='DayLeaf', parent=parent)
        leaf.distance_total = Decimal('99.00000')
        leaf.save(update_fields=['distance_total'])
        device = DeviceFactory()
        cyclist = CyclistFactory()
        cyclist.groups.add(leaf)
        now = timezone.now()
        metric = HourlyMetric.objects.create(
            device=device,
            cyclist=cyclist,
            timestamp=now - timedelta(hours=1),
            distance_km=Decimal('1.00000'),
            group_at_time=leaf,
            velos=10,
        )

        window = RankingMetricWindow(mode='live_preset', preset='day')
        hierarchy = build_hierarchy_from_parent_groups(
            [parent],
            show_cyclists=False,
            metric_window=window,
        )

        assert len(hierarchy) == 1
        assert hierarchy[0]['subgroups'][0]['velos'] == int(metric.velos)
        assert hierarchy[0]['subgroups'][0]['km'] == pytest.approx(1.0)