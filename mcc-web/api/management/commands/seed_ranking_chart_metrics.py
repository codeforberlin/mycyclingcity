# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    seed_ranking_chart_metrics.py
# @author  Roland Rutz
# @note    This code was developed with the assistance of AI (LLMs).

#
"""
Seed HourlyMetric rows for local/DEV ranking charts (time series demo data).

Uses visible leaf groups with at least one visible cyclist. Does not change
Cyclist.distance_total or group ledgers — metrics only.

Usage:
    python manage.py seed_ranking_chart_metrics
    python manage.py seed_ranking_chart_metrics --days 3 --max-groups 6
    python manage.py seed_ranking_chart_metrics --group-ids 2,3,5 --dry-run
"""

from __future__ import annotations

import random
from datetime import timedelta
from decimal import Decimal
from typing import List, Sequence, Tuple

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count
from django.utils import timezone

from api.models import Cyclist, Group, HourlyMetric
from iot.models import Device


def _leaf_groups_with_members(
    *,
    max_groups: int,
    group_ids: Sequence[int] | None,
) -> List[Tuple[Group, Cyclist]]:
    """Pick visible leaf groups that have at least one visible member."""
    qs = (
        Group.objects.filter(is_visible=True)
        .annotate(_child_count=Count('children'))
        .filter(_child_count=0)
        .order_by('parent__name', 'name')
    )
    if group_ids:
        qs = qs.filter(id__in=group_ids)

    picked: List[Tuple[Group, Cyclist]] = []
    for group in qs:
        cyclist = group.members.filter(is_visible=True).order_by('user_id').first()
        if not cyclist:
            continue
        picked.append((group, cyclist))
        if len(picked) >= max_groups:
            break
    return picked


class Command(BaseCommand):
    help = (
        'Create or update HourlyMetric demo data for ranking charts '
        '(DEV / DEBUG by default).'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--days',
            type=int,
            default=7,
            help='Number of calendar days back from today (default: 7)',
        )
        parser.add_argument(
            '--hour-start',
            type=int,
            default=7,
            help='First hour of day to seed (0–23, default: 7)',
        )
        parser.add_argument(
            '--hour-end',
            type=int,
            default=19,
            help='Last hour of day to seed inclusive (0–23, default: 19)',
        )
        parser.add_argument(
            '--max-groups',
            type=int,
            default=9,
            help='Maximum leaf groups to include (default: 9)',
        )
        parser.add_argument(
            '--group-ids',
            type=str,
            default='',
            help='Optional comma-separated leaf group IDs to restrict seeding',
        )
        parser.add_argument(
            '--skip-pattern',
            type=int,
            default=4,
            help='Skip slots when (day*3+hour+group_index) %% N == 0 (default: 4)',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Show plan without writing to the database',
        )
        parser.add_argument(
            '--force',
            action='store_true',
            help='Allow running when DEBUG is False (not for production)',
        )

    def handle(self, *args, **options):
        if not settings.DEBUG and not options['force']:
            raise CommandError(
                'Refusing to seed chart metrics unless DEBUG=True or --force is set.'
            )

        days = max(1, min(int(options['days']), 366))
        hour_start = int(options['hour_start'])
        hour_end = int(options['hour_end'])
        if not (0 <= hour_start <= 23 and 0 <= hour_end <= 23 and hour_start <= hour_end):
            raise CommandError('hour-start and hour-end must be valid with hour-start <= hour-end')

        max_groups = max(1, int(options['max_groups']))
        group_ids_raw = (options.get('group_ids') or '').strip()
        group_ids: List[int] | None = None
        if group_ids_raw:
            try:
                group_ids = [int(x.strip()) for x in group_ids_raw.split(',') if x.strip()]
            except ValueError as exc:
                raise CommandError(f'Invalid --group-ids: {exc}') from exc

        devices = list(Device.objects.order_by('id')[:10])
        if not devices:
            raise CommandError('No Device records found — cannot seed HourlyMetric rows.')

        leaf_groups = _leaf_groups_with_members(max_groups=max_groups, group_ids=group_ids)
        if not leaf_groups:
            raise CommandError(
                'No visible leaf groups with visible cyclists found. '
                'Adjust --group-ids or create test cyclists first.'
            )

        now = timezone.now()
        skip_mod = max(2, int(options['skip_pattern']))
        planned = 0
        created = 0
        updated = 0

        self.stdout.write(
            f"Seeding up to {days} day(s), hours {hour_start}–{hour_end}, "
            f"{len(leaf_groups)} group(s), {len(devices)} device(s)…"
        )
        for group, cyclist in leaf_groups:
            parent = group.parent.name if group.parent else '—'
            self.stdout.write(f"  • {parent} / {group.name} ({cyclist.user_id})")

        for days_ago in range(days):
            for hour in range(hour_start, hour_end + 1):
                ts = (now - timedelta(days=days_ago)).replace(
                    hour=hour, minute=0, second=0, microsecond=0,
                )
                if ts > now:
                    continue
                for idx, (group, cyclist) in enumerate(leaf_groups):
                    if (days_ago * 3 + hour + idx) % skip_mod == 0:
                        continue
                    planned += 1
                    if options['dry_run']:
                        continue
                    device = devices[idx % len(devices)]
                    dist = Decimal(
                        str(round(0.8 + random.random() * 2.2 + (idx * 0.1), 5)),
                    )
                    _metric, was_created = HourlyMetric.objects.update_or_create(
                        cyclist=cyclist,
                        device=device,
                        timestamp=ts,
                        defaults={
                            'distance_km': dist,
                            'group_at_time': group,
                        },
                    )
                    if was_created:
                        created += 1
                    else:
                        updated += 1

        if options['dry_run']:
            self.stdout.write(self.style.WARNING(f"Dry run: would touch ~{planned} metric slot(s)."))
            return

        window_start = now - timedelta(days=days + 1)
        recent_count = HourlyMetric.objects.filter(timestamp__gte=window_start).count()
        self.stdout.write(self.style.SUCCESS(
            f"Done. created={created}, updated={updated}, "
            f"HourlyMetric in window≈{recent_count}."
        ))