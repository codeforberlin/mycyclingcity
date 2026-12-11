# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

import pytest
from django.core.management import call_command
from django.utils import timezone
from datetime import timedelta

from api.management.commands.seed_ranking_chart_metrics import _leaf_groups_with_members
from api.models import HourlyMetric
from api.tests.conftest import CyclistFactory, DeviceFactory, GroupFactory


@pytest.mark.unit
@pytest.mark.django_db
class TestSeedRankingChartMetrics:
    def test_leaf_groups_with_members_picks_leaf_only(self):
        parent = GroupFactory(name='SeedTop', parent=None)
        leaf = GroupFactory(name='SeedLeaf', parent=parent)
        CyclistFactory().groups.add(leaf)
        DeviceFactory()

        picked = _leaf_groups_with_members(max_groups=5, group_ids=[leaf.id])
        assert len(picked) == 1
        assert picked[0][0].id == leaf.id

    def test_command_dry_run_does_not_increase_metrics(self):
        parent = GroupFactory(name='CmdTop', parent=None)
        leaf = GroupFactory(name='CmdLeaf', parent=parent)
        CyclistFactory().groups.add(leaf)
        DeviceFactory()
        before = HourlyMetric.objects.count()

        call_command(
            'seed_ranking_chart_metrics',
            '--dry-run',
            '--days',
            '1',
            '--max-groups',
            '1',
            '--force',
        )

        assert HourlyMetric.objects.count() == before

    def test_command_creates_recent_metrics(self):
        parent = GroupFactory(name='CmdTop2', parent=None)
        leaf = GroupFactory(name='CmdLeaf2', parent=parent)
        CyclistFactory().groups.add(leaf)
        DeviceFactory()
        before = HourlyMetric.objects.count()

        call_command(
            'seed_ranking_chart_metrics',
            '--days', '1',
            '--max-groups', '1',
            '--hour-start', '0',
            '--hour-end', '23',
            '--skip-pattern', '99',
            '--force',
        )

        assert HourlyMetric.objects.count() > before
        recent = HourlyMetric.objects.filter(
            timestamp__gte=timezone.now() - timedelta(days=2),
            group_at_time=leaf,
        ).exists()
        assert recent