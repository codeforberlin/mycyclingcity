# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    helpers.py
# @author  Roland Rutz
# @note    This code was developed with the assistance of AI (LLMs).

#
"""
Project: MyCyclingCity
Generation: AI-based

Shared helper functions for building group hierarchies and data structures.
Used by map, ranking, and leaderboard apps.
"""

from dataclasses import dataclass
from typing import List, Dict, Any, Optional, Tuple
from django.db.models import QuerySet, Sum, Max, Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.conf import settings
from functools import reduce
from datetime import datetime, timedelta
import operator
import logging
from api.models import Group, Cyclist, CyclistDeviceCurrentMileage, HourlyMetric, YearEndSnapshot
from eventboard.models import Event, GroupEventStatus
from eventboard.utils import get_all_subgroup_ids
from iot.models import Device

logger = logging.getLogger(__name__)


def get_external_display_settings_context() -> Dict[str, Any]:
    """Return admin-controlled km display flags for external GUIs."""
    from api.models import ExternalDisplaySettings

    settings_obj = ExternalDisplaySettings.get_settings()
    return {
        'show_km_in_leaderboard_footer': settings_obj.show_km_in_leaderboard_footer,
        'show_km_in_ranking_headers': settings_obj.show_km_in_ranking_headers,
        'show_km_in_eventboard': settings_obj.show_km_in_eventboard,
        'km_display_decimals': settings_obj.km_display_decimals,
    }


def sum_display_totals_from_groups_data(groups_data: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Sum Velos and km from leaderboard-style group dicts (filtered view).

    Velos use HourlyMetric-based per-group totals already prepared for the UI.
    Kilometer use Group.distance_total (ranking_km), matching the Ranking display.
    """
    def _footer_km(entry: Dict[str, Any]) -> float:
        if 'ranking_km' in entry:
            return float(entry.get('ranking_km') or 0)
        return float(entry.get('distance_total', 0) or 0)

    return {
        'total_velos': sum(int(g.get('velos_total', 0) or 0) for g in groups_data),
        'total_km': sum(_footer_km(g) for g in groups_data),
    }


def get_leaderboard_footer_period_context(
    groups_data: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Describe the time window used for footer total Velos/km (HourlyMetric sums).

    Totals count metrics after each group's latest YearEndSnapshot, or all time
    when no snapshot exists. Returns template-friendly mode + dates.
    """
    from datetime import date, timedelta

    group_ids = [int(g['id']) for g in groups_data if g.get('id')]
    if not group_ids:
        return {
            'footer_totals_period_mode': 'none',
            'footer_totals_period_since': None,
            'footer_totals_period_dates': [],
        }

    snapshot_dates = _get_latest_snapshot_date_for_groups(group_ids)
    unique_calendar_dates = sorted({
        snapshot_date.date()
        for snapshot_date in snapshot_dates.values()
        if snapshot_date is not None
    })

    if not unique_calendar_dates:
        return {
            'footer_totals_period_mode': 'all_time',
            'footer_totals_period_since': None,
            'footer_totals_period_dates': [],
        }

    if len(unique_calendar_dates) == 1:
        # HourlyMetric uses timestamp__gt snapshot_date → effective start is next day
        effective_start: date = unique_calendar_dates[0] + timedelta(days=1)
        return {
            'footer_totals_period_mode': 'single',
            'footer_totals_period_since': effective_start,
            'footer_totals_period_dates': [],
        }

    effective_starts = [d + timedelta(days=1) for d in unique_calendar_dates]
    return {
        'footer_totals_period_mode': 'multiple',
        'footer_totals_period_since': None,
        'footer_totals_period_dates': effective_starts,
    }


def are_all_parents_visible(group: Group) -> bool:
    """
    Check if all parent groups in the hierarchy are visible.
    
    Args:
        group: The group to check.
    
    Returns:
        True if the group and all its parents are visible, False otherwise.
    """
    visited = set()
    current = group
    
    # First check the group itself
    if not current.is_visible:
        return False
    
    # Then check all parent groups recursively
    while current and current.parent_id:
        if current.id in visited:
            # Circular reference detected, break to avoid infinite loop
            break
        visited.add(current.id)
        
        # Load parent if not already loaded (select_related only loads direct parent)
        if not hasattr(current, 'parent') or current.parent is None:
            try:
                current.parent = Group.objects.get(id=current.parent_id)
            except Group.DoesNotExist:
                break
        
        # Move to parent and check if it's visible
        current = current.parent
        if current:
            if current.id in visited:
                break
            visited.add(current.id)
            if not current.is_visible:
                return False
    
    return True


def _get_latest_snapshot_date_for_groups(group_ids: List[int]) -> Dict[int, Optional[timezone.datetime]]:
    """
    Get the latest snapshot date for each group (considering all subgroups).
    
    Args:
        group_ids: List of group IDs to check
    
    Returns:
        Dictionary mapping group_id to latest snapshot_date (or None if no snapshot exists)
    """
    if not group_ids:
        return {}
    
    # For each group, find its TOP group and get the latest snapshot
    result: Dict[int, Optional[timezone.datetime]] = {}
    
    for group_id in group_ids:
        try:
            group = Group.objects.get(id=group_id)
        except Group.DoesNotExist:
            result[group_id] = None
            continue
        
        # Find TOP group
        top_group = group
        visited = set()
        while top_group.parent and top_group.id not in visited:
            visited.add(top_group.id)
            top_group = top_group.parent
        
        # Get all subgroup IDs for this TOP group
        all_subgroup_ids = get_all_subgroup_ids(top_group)
        all_subgroup_ids.append(top_group.id)
        
        # Find latest snapshot for this TOP group (not undone)
        latest_snapshot = YearEndSnapshot.objects.filter(
            group=top_group,
            is_undone=False
        ).order_by('-snapshot_date').first()
        
        if latest_snapshot:
            # Apply this snapshot date to all subgroups
            for sub_id in all_subgroup_ids:
                if sub_id in group_ids:
                    # Only set if not already set or if this is newer
                    if sub_id not in result or (result[sub_id] is None or latest_snapshot.snapshot_date > result[sub_id]):
                        result[sub_id] = latest_snapshot.snapshot_date
        else:
            # No snapshot, set to None for all subgroups
            for sub_id in all_subgroup_ids:
                if sub_id in group_ids and sub_id not in result:
                    result[sub_id] = None
    
    return result


def filter_metrics_by_snapshot(queryset: QuerySet, group_ids: List[int], field_name: str = 'group_at_time_id') -> QuerySet:
    """
    Filter HourlyMetric queryset to exclude metrics before latest snapshot date.
    
    This function applies snapshot filtering to a queryset by checking each group's
    latest snapshot date and only including metrics after that date.
    
    Args:
        queryset: HourlyMetric queryset to filter
        group_ids: List of group IDs to check for snapshots
        field_name: Field name to use for group filtering (default: 'group_at_time_id')
                   Use 'group_at_time_id' for group metrics, 'cyclist__groups__id' for cyclist metrics
    
    Returns:
        Filtered queryset with snapshot-aware filtering applied
    """
    if not group_ids:
        return queryset
    
    # Get snapshot dates for all groups
    snapshot_dates = _get_latest_snapshot_date_for_groups(group_ids)
    
    # Build Q objects for filtering
    # For each group, if it has a snapshot, only include metrics after that date
    q_objects = []
    
    for group_id in group_ids:
        snapshot_date = snapshot_dates.get(group_id)
        if snapshot_date:
            # Only include metrics after snapshot date for this group
            q_objects.append(
                Q(**{field_name: group_id, 'timestamp__gt': snapshot_date})
            )
        else:
            # No snapshot, include all metrics for this group
            q_objects.append(Q(**{field_name: group_id}))
    
    if q_objects:
        # Combine all Q objects with OR (metrics matching any group condition)
        return queryset.filter(reduce(operator.or_, q_objects))
    
    return queryset


def invalidate_cache_for_top_group(top_group: Group):
    """
    Invalidate all cache entries related to a TOP group and its subgroups.
    
    This function clears cache for:
    - Group totals (leaderboard)
    - Cyclist totals (ranking)
    - Device totals (ranking)
    - All subgroups and their descendants
    
    Args:
        top_group: The TOP group for which to invalidate cache
    """
    from django.core.cache import cache
    from eventboard.utils import get_all_subgroup_ids
    
    # Get all subgroup IDs (including TOP group itself)
    all_subgroup_ids = get_all_subgroup_ids(top_group)
    all_subgroup_ids.append(top_group.id)
    
    # Get all cyclists in these groups
    all_cyclist_ids = list(Cyclist.objects.filter(groups__id__in=all_subgroup_ids).values_list('id', flat=True).distinct())
    
    # Get all devices in these groups
    all_device_ids = list(Device.objects.filter(group__id__in=all_subgroup_ids).values_list('id', flat=True))
    
    # Invalidate group totals cache (leaderboard)
    # Cache keys follow pattern: 'leaderboard_group_totals_{group_ids}_{timestamp}_desc{flag}'
    # We need to clear all possible combinations, so we'll use a pattern-based approach
    # Since we can't easily list all cache keys, we'll clear by pattern matching
    # For simplicity, we'll clear all leaderboard caches (they'll be regenerated on next request)
    cache_patterns = [
        'leaderboard_group_totals_*',
        'ranking_cyclist_totals_*',
        'ranking_device_totals_*',
        'ranking_group_totals_*',
    ]
    
    # Django cache doesn't support pattern deletion directly, so we'll use a workaround:
    # Set a version number that changes, or clear specific known keys
    # For now, we'll clear the most common patterns by trying to delete known key formats
    
    # Clear cache for specific group IDs (most efficient approach)
    group_ids_str = "-".join(map(str, sorted(all_subgroup_ids)))
    now = timezone.now()
    
    # Try to clear common cache key patterns
    for hour_offset in range(24):  # Clear last 24 hours of cache
        timestamp = (now - timedelta(hours=hour_offset)).strftime("%Y%m%d%H")
        for desc_flag in [0, 1]:
            cache_key = f'leaderboard_group_totals_{group_ids_str}_{timestamp}_desc{desc_flag}'
            cache.delete(cache_key)
    
    # Clear cyclist totals cache
    if all_cyclist_ids:
        cyclist_ids_str = "-".join(map(str, sorted(all_cyclist_ids)))
        for hour_offset in range(24):
            timestamp = (now - timedelta(hours=hour_offset)).strftime("%Y%m%d%H")
            cache_key = f'ranking_cyclist_totals_{cyclist_ids_str}_{timestamp}'
            cache.delete(cache_key)
    
    # Clear device totals cache
    if all_device_ids:
        device_ids_str = "-".join(map(str, sorted(all_device_ids)))
        for hour_offset in range(24):
            timestamp = (now - timedelta(hours=hour_offset)).strftime("%Y%m%d%H")
            cache_key = f'ranking_device_totals_{device_ids_str}_{timestamp}'
            cache.delete(cache_key)
    
    # Clear group totals cache (from helpers.py)
    for hour_offset in range(24):
        timestamp = (now - timedelta(hours=hour_offset)).strftime("%Y%m%d%H")
        cache_key = f'ranking_group_totals_{group_ids_str}_{timestamp}'
        cache.delete(cache_key)
    
    logger.info(f"Invalidated cache for TOP group '{top_group.name}' (ID: {top_group.id}) and {len(all_subgroup_ids)} subgroups")


def filter_cyclist_metrics_by_snapshot(queryset: QuerySet, cyclist_ids: List[int]) -> QuerySet:
    """
    Filter HourlyMetric queryset for cyclists, excluding metrics before latest snapshot date.
    
    This function determines snapshot dates based on the groups each cyclist belongs to,
    then filters metrics accordingly.
    
    Args:
        queryset: HourlyMetric queryset to filter (should already be filtered by cyclist)
        cyclist_ids: List of cyclist IDs
    
    Returns:
        Filtered queryset with snapshot-aware filtering applied
    """
    if not cyclist_ids:
        return queryset
    
    # Get groups for each cyclist
    cyclist_groups_map: Dict[int, List[int]] = {}
    for cyclist in Cyclist.objects.filter(id__in=cyclist_ids):
        cyclist_groups_map[cyclist.id] = list(cyclist.groups.values_list('id', flat=True))
    
    # Get snapshot dates for all groups
    all_group_ids = set()
    for group_ids in cyclist_groups_map.values():
        all_group_ids.update(group_ids)
    
    snapshot_dates = _get_latest_snapshot_date_for_groups(list(all_group_ids))
    
    # For each cyclist, find the latest snapshot date from their groups
    cyclist_snapshot_dates: Dict[int, Optional[timezone.datetime]] = {}
    for cyclist_id, group_ids in cyclist_groups_map.items():
        latest_date = None
        for group_id in group_ids:
            group_date = snapshot_dates.get(group_id)
            if group_date and (latest_date is None or group_date > latest_date):
                latest_date = group_date
        cyclist_snapshot_dates[cyclist_id] = latest_date
    
    # Build Q objects for filtering
    q_objects = []
    for cyclist_id in cyclist_ids:
        snapshot_date = cyclist_snapshot_dates.get(cyclist_id)
        if snapshot_date:
            # Only include metrics after snapshot date for this cyclist
            q_objects.append(
                Q(cyclist_id=cyclist_id, timestamp__gt=snapshot_date)
            )
        else:
            # No snapshot, include all metrics for this cyclist
            q_objects.append(Q(cyclist_id=cyclist_id))
    
    if q_objects:
        return queryset.filter(reduce(operator.or_, q_objects))
    
    return queryset


def _calculate_cyclist_totals_from_metrics(cyclists: List[Cyclist], use_cache: bool = True) -> Dict[int, float]:
    """
    Calculate total kilometers for cyclists from HourlyMetric.
    
    This ensures ranking tables use the same data source as the leaderboard.
    Results are cached for 55 seconds (just under cronjob interval of 60s) to improve performance.
    
    Takes into account year-end snapshots: only metrics after the latest snapshot date are counted.
    
    Args:
        cyclists: List of Cyclist objects to calculate totals for
        use_cache: Whether to use cache (default: True)
    
    Returns:
        Dictionary mapping cyclist_id to total kilometers
    """
    cyclist_ids = [c.id for c in cyclists]
    if not cyclist_ids:
        return {}
    
    # Sanitize cyclist IDs for cache key
    cyclist_ids_str = "-".join(map(str, sorted(cyclist_ids)))
    
    # Try to get from cache first
    cache_key = f'ranking_cyclist_totals_{cyclist_ids_str}_{timezone.now().strftime("%Y%m%d%H")}'
    if use_cache:
        from django.core.cache import cache
        cached_result = cache.get(cache_key)
        if cached_result is not None:
            return cached_result
    
    # Get groups for each cyclist to find snapshot dates
    cyclist_groups_map: Dict[int, List[int]] = {}
    for cyclist in cyclists:
        cyclist_groups_map[cyclist.id] = list(cyclist.groups.values_list('id', flat=True))
    
    # Get snapshot dates for all groups
    all_group_ids = set()
    for group_ids in cyclist_groups_map.values():
        all_group_ids.update(group_ids)
    
    snapshot_dates = _get_latest_snapshot_date_for_groups(list(all_group_ids))
    
    # For each cyclist, find the latest snapshot date from their groups
    cyclist_snapshot_dates: Dict[int, Optional[timezone.datetime]] = {}
    for cyclist_id, group_ids in cyclist_groups_map.items():
        latest_date = None
        for group_id in group_ids:
            group_date = snapshot_dates.get(group_id)
            if group_date and (latest_date is None or group_date > latest_date):
                latest_date = group_date
        cyclist_snapshot_dates[cyclist_id] = latest_date
    
    # Calculate TOTAL: Sum of HourlyMetric entries after the latest snapshot date for each cyclist
    result: Dict[int, float] = {}
    
    for cyclist_id in cyclist_ids:
        snapshot_date = cyclist_snapshot_dates.get(cyclist_id)
        
        # Build query filter
        metric_filter = {'cyclist_id': cyclist_id}
        if snapshot_date:
            metric_filter['timestamp__gt'] = snapshot_date
        
        total_metrics = HourlyMetric.objects.filter(**metric_filter).aggregate(
            total=Sum('distance_km')
        )
        
        result[cyclist_id] = float(total_metrics['total'] or 0.0)
    
    # Cache the result for 55 seconds
    if use_cache:
        from django.core.cache import cache
        cache.set(cache_key, result, 55)
    
    return result


def _calculate_device_totals_from_metrics(devices: List[Device], use_cache: bool = True) -> Dict[int, float]:
    """
    Calculate total kilometers for devices from HourlyMetric.
    
    This ensures ranking tables use the same data source as the leaderboard.
    Results are cached for 55 seconds (just under cronjob interval of 60s) to improve performance.
    
    Takes into account year-end snapshots: only metrics after the latest snapshot date are counted.
    
    Args:
        devices: List of Device objects to calculate totals for
        use_cache: Whether to use cache (default: True)
    
    Returns:
        Dictionary mapping device_id to total kilometers
    """
    device_ids = [d.id for d in devices]
    if not device_ids:
        return {}
    
    # Sanitize device IDs for cache key
    device_ids_str = "-".join(map(str, sorted(device_ids)))
    
    # Try to get from cache first
    cache_key = f'ranking_device_totals_{device_ids_str}_{timezone.now().strftime("%Y%m%d%H")}'
    if use_cache:
        from django.core.cache import cache
        cached_result = cache.get(cache_key)
        if cached_result is not None:
            return cached_result
    
    # Get groups for each device to find snapshot dates
    device_groups_map: Dict[int, Optional[int]] = {}
    for device in devices:
        device_groups_map[device.id] = device.group_id if device.group else None
    
    # Get snapshot dates for all groups
    all_group_ids = [gid for gid in device_groups_map.values() if gid is not None]
    snapshot_dates = _get_latest_snapshot_date_for_groups(all_group_ids)
    
    # Calculate TOTAL: Sum of HourlyMetric entries after the latest snapshot date for each device
    result: Dict[int, float] = {}
    
    for device_id in device_ids:
        group_id = device_groups_map.get(device_id)
        snapshot_date = snapshot_dates.get(group_id) if group_id else None
        
        # Build query filter
        metric_filter = {'device_id': device_id}
        if snapshot_date:
            metric_filter['timestamp__gt'] = snapshot_date
        
        total_metrics = HourlyMetric.objects.filter(**metric_filter).aggregate(
            total=Sum('distance_km')
        )
        
        result[device_id] = float(total_metrics['total'] or 0.0)
    
    # Cache the result for 55 seconds
    if use_cache:
        from django.core.cache import cache
        cache.set(cache_key, result, 55)
    
    return result


def _calculate_group_totals_from_metrics(groups: List[Group], use_cache: bool = True) -> Dict[int, float]:
    """
    Calculate total kilometers for groups from HourlyMetric.
    
    This ensures ranking tables use the same data source as the leaderboard.
    Results are cached for 55 seconds (just under cronjob interval of 60s) to improve performance.
    
    Takes into account year-end snapshots: only metrics after the latest snapshot date are counted.
    
    Args:
        groups: List of Group objects to calculate totals for
        use_cache: Whether to use cache (default: True)
    
    Returns:
        Dictionary mapping group_id to total kilometers
    """
    group_ids = [g.id for g in groups]
    if not group_ids:
        return {}
    
    # Sanitize group IDs for cache key
    group_ids_str = "-".join(map(str, sorted(group_ids)))
    
    # Try to get from cache first
    cache_key = f'ranking_group_totals_{group_ids_str}_{timezone.now().strftime("%Y%m%d%H")}'
    if use_cache:
        from django.core.cache import cache
        cached_result = cache.get(cache_key)
        if cached_result is not None:
            return cached_result
    
    # Get snapshot dates for all groups
    snapshot_dates = _get_latest_snapshot_date_for_groups(group_ids)
    
    # Calculate TOTAL: Sum of HourlyMetric entries after the latest snapshot date for each group
    result: Dict[int, float] = {}
    
    for group_id in group_ids:
        snapshot_date = snapshot_dates.get(group_id)
        
        # Build query filter
        metric_filter = {'group_at_time_id': group_id}
        if snapshot_date:
            metric_filter['timestamp__gt'] = snapshot_date
        
        total_metrics = HourlyMetric.objects.filter(**metric_filter).aggregate(
            total=Sum('distance_km')
        )
        
        result[group_id] = float(total_metrics['total'] or 0.0)
    
    # Propagate values to parent groups (hierarchical aggregation)
    # Process from leaf groups upward to ensure correct aggregation
    for group in groups:
        if group.id in result and group.parent and group.parent.id in group_ids:
            parent_id = group.parent.id
            if parent_id not in result:
                result[parent_id] = 0.0
            result[parent_id] += result[group.id]
    
    # Initialize missing groups with 0.0
    for group_id in group_ids:
        if group_id not in result:
            result[group_id] = 0.0
    
    # Cache the result for 55 seconds
    if use_cache:
        from django.core.cache import cache
        cache.set(cache_key, result, 55)
    
    return result


@dataclass
class RankingMetricWindow:
    """Time window for ranking Velos/km (HourlyMetric). Archive uses snapshots separately."""

    mode: str = 'live_preset'  # live_preset | custom_range | archive_snapshot
    preset: str = 'current'  # current | day | week | month | custom

    start_dt: Optional[timezone.datetime] = None
    end_dt: Optional[timezone.datetime] = None

    def uses_bounded_window(self) -> bool:
        return self.preset in ('day', 'week', 'month', 'custom')

    def uses_period_km(self) -> bool:
        return self.uses_bounded_window()

    def resolve_bounds(self, now: Optional[timezone.datetime] = None) -> Tuple[timezone.datetime, timezone.datetime]:
        """Return inclusive start/end for preset or custom window."""
        if now is None:
            now = timezone.now()
        if self.preset == 'custom' and self.start_dt and self.end_dt:
            return self.start_dt, self.end_dt
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if self.preset == 'day':
            return today_start, now
        if self.preset == 'week':
            week_start = (now - timedelta(days=now.weekday())).replace(
                hour=0, minute=0, second=0, microsecond=0,
            )
            return week_start, now
        if self.preset == 'month':
            month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            return month_start, now
        return today_start, now


def parse_ranking_metric_window(request) -> RankingMetricWindow:
    """
    Parse ranking period query params. snapshot_id is handled separately in views.
    """
    if request.GET.get('snapshot_id'):
        return RankingMetricWindow(mode='archive_snapshot', preset='current')

    start_date = (request.GET.get('start_date') or '').strip()
    end_date = (request.GET.get('end_date') or '').strip()
    if start_date and end_date:
        try:
            start_dt = timezone.make_aware(datetime.strptime(start_date, '%Y-%m-%d'))
            end_dt = timezone.make_aware(datetime.strptime(end_date, '%Y-%m-%d').replace(
                hour=23, minute=59, second=59, microsecond=999999,
            ))
        except ValueError:
            return RankingMetricWindow(mode='live_preset', preset='current')
        if start_dt > end_dt:
            return RankingMetricWindow(mode='live_preset', preset='current')
        max_days = int(getattr(settings, 'RANKING_MAX_CUSTOM_RANGE_DAYS', 366))
        if (end_dt - start_dt).days > max_days:
            end_dt = start_dt + timedelta(days=max_days)
            end_dt = end_dt.replace(hour=23, minute=59, second=59, microsecond=999999)
        return RankingMetricWindow(
            mode='custom_range',
            preset='custom',
            start_dt=start_dt,
            end_dt=end_dt,
        )

    period = (request.GET.get('period') or 'current').strip().lower()
    if period not in ('current', 'day', 'week', 'month', 'custom'):
        period = 'current'
    return RankingMetricWindow(mode='live_preset', preset=period)


def format_ranking_window_label(window: RankingMetricWindow) -> str:
    """Human-readable label for the active ranking time window."""
    if window.mode == 'archive_snapshot':
        return str(_('Archiv'))
    if window.preset == 'current':
        return str(_('Laufende Periode'))
    if window.preset == 'day':
        return str(_('Heute'))
    if window.preset == 'week':
        return str(_('Diese Woche'))
    if window.preset == 'month':
        return str(_('Dieser Monat'))
    if window.preset == 'custom' and window.start_dt and window.end_dt:
        return _('%(start)s – %(end)s') % {
            'start': window.start_dt.strftime('%d.%m.%Y'),
            'end': window.end_dt.strftime('%d.%m.%Y'),
        }
    return str(_('Laufende Periode'))


def get_ranking_chart_datetime_bounds(
    window: RankingMetricWindow,
    group_ids: List[int],
    now: Optional[timezone.datetime] = None,
) -> Tuple[timezone.datetime, timezone.datetime]:
    """Datetime bounds for ranking charts (HourlyMetric aggregation)."""
    if now is None:
        now = timezone.now()
    if window.uses_bounded_window():
        return window.resolve_bounds(now)
    snapshot_dates = _get_latest_snapshot_date_for_groups(group_ids) if group_ids else {}
    effective_starts = []
    for snap_dt in snapshot_dates.values():
        if snap_dt:
            effective_starts.append(snap_dt + timedelta(days=1))
    if effective_starts:
        start_dt = min(effective_starts)
    else:
        start_dt = now - timedelta(days=30)
    return start_dt, now


def _cyclist_member_entry(
    cyclist: Cyclist,
    cyclist_velos_totals: Dict[int, int],
    cyclist_km_totals: Optional[Dict[int, float]] = None,
) -> Dict[str, Any]:
    """Build a single cyclist dict for group hierarchy tables."""
    if cyclist_km_totals is not None:
        total_km = float(cyclist_km_totals.get(cyclist.id, 0))
    else:
        total_km = float(cyclist.distance_total or 0)
    # Sum of HourlyMetric.velos (mcc_worker syncs active sessions periodically).
    # Do not add session_velos here — after worker sync the current hour is already included.
    total_velos = int(cyclist_velos_totals.get(cyclist.id, 0))
    session_velos = int(get_cyclist_session_velos(cyclist))
    return {
        'name': cyclist.user_id,
        'km': round(total_km, 3),
        'velos': total_velos,
        'session_velos': session_velos,
    }


def _group_velos_for_ranking(
    _group: Group,
    member_entries: List[Dict[str, Any]],
    child_entries: Optional[List[Dict[str, Any]]] = None,
    group_metric_velos: int = 0,
) -> int:
    """
    Velos total for map/ranking group rows from HourlyMetric sums.

    Leaf groups: sum of member metric totals, or group_at_time metrics when members
    are not loaded (e.g. show_cyclists=False).
    Parent groups: sum of visible child group totals (or direct members if no children).
    """
    members_velos = sum(int(m.get('velos', 0)) for m in member_entries)
    children_velos = sum(int(c.get('velos', 0)) for c in (child_entries or []))
    leaf_velos = max(members_velos, int(group_metric_velos or 0))

    if child_entries is not None:
        if child_entries:
            return children_velos
        return leaf_velos

    return leaf_velos


def _group_km_for_ranking(
    group: Group,
    child_entries: Optional[List[Dict[str, Any]]] = None,
) -> float:
    """Km total for ranking/map group rows from Group.distance_total (lifetime ledger)."""
    if child_entries:
        return sum(float(c.get('km', 0) or 0) for c in child_entries)
    return float(group.distance_total or 0)


def group_km_for_ranking_row(group: Group) -> float:
    """
    Km shown on a ranking or analytics group row.

    TOP/parent groups: sum of direct visible children (same as ranking headers).
    Leaf groups: own Group.distance_total.
    Direct members on a parent are excluded from the parent row total (ranking behaviour).
    """
    children = list(group.children.filter(is_visible=True))
    if children:
        child_entries = [{'km': _group_km_for_ranking(child)} for child in children]
        return _group_km_for_ranking(group, child_entries=child_entries)
    return _group_km_for_ranking(group)


def _members_for_group(
    group: Group,
    member_filter: Dict[str, Any],
    show_cyclists: bool,
    metric_window: Optional[RankingMetricWindow] = None,
) -> List[Dict[str, Any]]:
    """Return sorted cyclist member entries for a group."""
    if not show_cyclists:
        return []
    members_qs = group.members.filter(**member_filter).select_related(
        'cyclistdevicecurrentmileage',
        'cyclistdevicecurrentmileage__device',
        'cyclistdevicecurrentmileage__device__configuration',
    )
    members_list = list(members_qs)
    if metric_window and metric_window.uses_bounded_window():
        start_dt, end_dt = metric_window.resolve_bounds()
        cyclist_velos_totals = _calculate_cyclists_velos_in_window(members_list, start_dt, end_dt)
        cyclist_km_totals = _calculate_cyclists_km_in_window(members_list, start_dt, end_dt)
        members = [
            _cyclist_member_entry(m, cyclist_velos_totals, cyclist_km_totals)
            for m in members_list
        ]
    else:
        cyclist_velos_totals = _calculate_cyclist_velos_from_metrics(members_list, use_cache=True)
        members = [
            _cyclist_member_entry(m, cyclist_velos_totals)
            for m in members_list
        ]
    return sorted(members, key=lambda x: x['velos'], reverse=True)


def build_hierarchy_from_parent_groups(
    parent_groups,
    kiosk: bool = False,
    show_cyclists: bool = True,
    metric_window: Optional[RankingMetricWindow] = None,
) -> List[Dict[str, Any]]:
    """
    Build hierarchy data from a parent-group queryset (map/ranking shared helper).

    Velos totals come from HourlyMetric (synced by mcc_worker for active sessions).
    Kilometer totals use Group.distance_total (lifetime ledger).
    Parent groups: sum of child group km; Velos from HourlyMetric aggregation.
    """
    group_filter = {'is_visible': True}
    member_filter = {'is_visible': True}
    if kiosk:
        member_filter['distance_total__gt'] = 0

    hierarchy = []
    groups_for_metrics: List[Group] = []
    for p_group in parent_groups:
        groups_for_metrics.append(p_group)
        groups_for_metrics.extend(list(p_group.children.filter(**group_filter)))

    window_bounded = metric_window and metric_window.uses_bounded_window()
    if window_bounded:
        win_start, win_end = metric_window.resolve_bounds()
        group_velos_by_id = _calculate_group_velos_in_window(
            groups_for_metrics, win_start, win_end, use_cache=True,
        )
        group_km_by_id = _calculate_group_km_in_window(
            groups_for_metrics, win_start, win_end, use_cache=True,
        )
    else:
        group_velos_by_id = _calculate_group_velos_from_metrics(groups_for_metrics, use_cache=True)
        group_km_by_id = None

    for p_group in parent_groups:
        direct_members = _members_for_group(
            p_group, member_filter, show_cyclists, metric_window=metric_window,
        )

        subgroups_qs = p_group.children.filter(**group_filter).order_by('name')

        subgroups_data = []
        for sub in subgroups_qs:
            sub_member_data = _members_for_group(
                sub, member_filter, show_cyclists, metric_window=metric_window,
            )
            sub_velos = _group_velos_for_ranking(
                sub,
                sub_member_data,
                group_metric_velos=group_velos_by_id.get(sub.id, 0),
            )
            if group_km_by_id is not None:
                sub_km = group_km_by_id.get(sub.id, 0.0)
            else:
                sub_km = _group_km_for_ranking(sub)
            if not kiosk or (sub_velos > 0 or sub_member_data):
                subgroups_data.append({
                    'id': sub.id,
                    'name': sub.name,
                    'km': round(float(sub_km), 3),
                    'velos': sub_velos,
                    'members': sub_member_data,
                })

        subgroups_data = sorted(subgroups_data, key=lambda x: x['velos'], reverse=True)
        p_velos = _group_velos_for_ranking(
            p_group,
            direct_members,
            child_entries=subgroups_data,
            group_metric_velos=group_velos_by_id.get(p_group.id, 0),
        )
        if group_km_by_id is not None:
            p_km = sum(float(c.get('km', 0) or 0) for c in subgroups_data)
        else:
            p_km = _group_km_for_ranking(p_group, child_entries=subgroups_data)
        if not kiosk or (p_velos > 0 or subgroups_data or direct_members):
            hierarchy.append({
                'id': p_group.id,
                'name': p_group.name,
                'km': round(float(p_km), 3),
                'velos': p_velos,
                'direct_members': direct_members,
                'subgroups': subgroups_data,
            })

    return sorted(hierarchy, key=lambda x: x['velos'], reverse=True)


def build_group_hierarchy(
    target_group: Optional[Group] = None,
    kiosk: bool = False,
    show_cyclists: bool = True,
    metric_window: Optional[RankingMetricWindow] = None,
) -> List[Dict[str, Any]]:
    """
    Build a hierarchical data structure of groups with their members and subgroups.
    
    Args:
        target_group: Optional specific group to filter by.
        kiosk: Whether in kiosk mode (hides groups with zero metric Velos).
        show_cyclists: Whether to include cyclist data in the hierarchy.
    
    Returns:
        List of dictionaries containing group hierarchy data.
    """
    group_filter = {'is_visible': True}
    
    if target_group:
        parent_groups = Group.objects.filter(id=target_group.id, **group_filter).order_by('name')
    else:
        parent_groups = Group.objects.filter(parent__isnull=True, **group_filter).order_by('name')

    return build_hierarchy_from_parent_groups(
        parent_groups,
        kiosk=kiosk,
        show_cyclists=show_cyclists,
        metric_window=metric_window,
    )


def _format_snapshot_period_date_range(
    start: Optional[timezone.datetime],
    end: Optional[timezone.datetime],
) -> str:
    if not start or not end:
        return ''
    return f'{start.strftime("%d.%m.%Y")} – {end.strftime("%d.%m.%Y")}'


def _is_full_calendar_year(
    start: Optional[timezone.datetime],
    end: Optional[timezone.datetime],
) -> bool:
    if not start or not end:
        return False
    return (
        start.year == end.year
        and start.month == 1
        and start.day == 1
        and end.month == 12
        and end.day == 31
    )


def format_ranking_snapshot_label(snapshot: YearEndSnapshot) -> str:
    """
    Human-readable label for a year-end snapshot in ranking period selectors.

    Uses neutral wording (Periode + date range) so it fits schools, FEZitty-style
    summer runs, and other TOP groups — not only full school years.
    """
    start = snapshot.period_start_date
    end = snapshot.period_end_date
    date_range = _format_snapshot_period_date_range(start, end)

    if not date_range:
        return str(snapshot)

    if snapshot.period_type == 'calendar_year' and _is_full_calendar_year(start, end) and end:
        return str(_('Kalenderjahr %(year)s (%(range)s)') % {
            'year': end.year,
            'range': date_range,
        })

    return str(_('Periode %(range)s') % {'range': date_range})


def get_ranking_period_options(
    top_group_ids: Optional[List[int]] = None,
) -> List[Dict[str, Any]]:
    """List archived ranking periods (non-undone year-end snapshots)."""
    qs = (
        YearEndSnapshot.objects.filter(is_undone=False)
        .select_related('group')
        .order_by('-snapshot_date', '-id')
    )
    if top_group_ids:
        qs = qs.filter(group_id__in=top_group_ids)
    return [
        {
            'id': snapshot.id,
            'label': format_ranking_snapshot_label(snapshot),
            'top_group_id': snapshot.group_id,
            'top_group_name': snapshot.group.name,
            'period_start': snapshot.period_start_date,
            'period_end': snapshot.period_end_date,
            'period_type': snapshot.period_type,
        }
        for snapshot in qs
    ]


def get_ranking_snapshot_for_view(snapshot_id: Optional[int]) -> Optional[YearEndSnapshot]:
    """Load a year-end snapshot for ranking archive view, or None if invalid."""
    if not snapshot_id:
        return None
    try:
        return YearEndSnapshot.objects.select_related('group').get(
            id=snapshot_id,
            is_undone=False,
        )
    except (YearEndSnapshot.DoesNotExist, ValueError, TypeError):
        return None


def snapshot_matches_group_filter(
    snapshot: YearEndSnapshot,
    target_groups: List[Group],
) -> bool:
    """True when snapshot TOP group matches at least one filtered group's TOP ancestor."""
    if not target_groups:
        return True
    allowed_top_ids = set()
    for group in target_groups:
        top = group
        visited = set()
        while top.parent and top.id not in visited:
            visited.add(top.id)
            top = top.parent
        allowed_top_ids.add(top.id)
    return snapshot.group_id in allowed_top_ids


def _load_snapshot_metric_maps(
    snapshot: YearEndSnapshot,
) -> Tuple[Dict[int, Dict[str, Any]], Dict[int, Dict[str, Any]]]:
    """Build group_id and cyclist_id → km/velos maps from snapshot details."""
    from api.models import YearEndSnapshotDetail

    group_metrics: Dict[int, Dict[str, Any]] = {}
    cyclist_metrics: Dict[int, Dict[str, Any]] = {}
    for detail in YearEndSnapshotDetail.objects.filter(snapshot=snapshot).select_related(
        'cyclist',
    ):
        if detail.group_id:
            group_metrics[detail.group_id] = {
                'km': float(detail.distance_total or 0),
                'velos': int(detail.velos_total or 0),
            }
        elif detail.cyclist_id:
            cyclist_metrics[detail.cyclist_id] = {
                'km': float(detail.distance_total or 0),
                'velos': int(detail.velos_total or 0),
                'name': detail.cyclist.user_id if detail.cyclist else '',
            }
    return group_metrics, cyclist_metrics


def _archive_members_for_group(
    group: Group,
    member_filter: Dict[str, Any],
    show_cyclists: bool,
    cyclist_metrics: Dict[int, Dict[str, Any]],
    include_zero: bool,
) -> List[Dict[str, Any]]:
    if not show_cyclists:
        return []
    members: List[Dict[str, Any]] = []
    for cyclist in group.members.filter(**member_filter):
        stored = cyclist_metrics.get(cyclist.id)
        if stored:
            members.append({
                'name': stored['name'] or cyclist.user_id,
                'km': round(stored['km'], 3),
                'velos': stored['velos'],
                'session_velos': 0,
            })
        elif include_zero:
            members.append({
                'name': cyclist.user_id,
                'km': 0.0,
                'velos': 0,
                'session_velos': 0,
            })
    return sorted(members, key=lambda x: x['velos'], reverse=True)


def build_group_hierarchy_from_snapshot(
    snapshot: YearEndSnapshot,
    target_group: Optional[Group] = None,
    kiosk: bool = False,
    show_cyclists: bool = True,
) -> List[Dict[str, Any]]:
    """
    Build ranking hierarchy from a year-end snapshot (read-only archive).

    Uses YearEndSnapshotDetail totals and the current visible group tree.
    """
    group_metrics, cyclist_metrics = _load_snapshot_metric_maps(snapshot)
    group_filter = {'is_visible': True}
    member_filter = {'is_visible': True}

    if target_group:
        parent_groups = Group.objects.filter(id=target_group.id, **group_filter).order_by('name')
    else:
        parent_groups = Group.objects.filter(id=snapshot.group_id, **group_filter).order_by('name')

    hierarchy: List[Dict[str, Any]] = []
    for p_group in parent_groups:
        subgroups_qs = p_group.children.filter(**group_filter).order_by('name')
        subgroups_data: List[Dict[str, Any]] = []

        for sub in subgroups_qs:
            metrics = group_metrics.get(sub.id, {'km': 0.0, 'velos': 0})
            sub_velos = metrics['velos']
            sub_km = metrics['km']
            members = _archive_members_for_group(
                sub,
                member_filter,
                show_cyclists,
                cyclist_metrics,
                include_zero=not kiosk,
            )
            if not kiosk or sub_velos > 0 or members:
                subgroups_data.append({
                    'id': sub.id,
                    'name': sub.name,
                    'km': round(sub_km, 3),
                    'velos': sub_velos,
                    'members': members,
                })

        subgroups_data.sort(key=lambda x: x['velos'], reverse=True)

        if subgroups_data:
            p_km = sum(s['km'] for s in subgroups_data)
            p_velos = sum(s['velos'] for s in subgroups_data)
        else:
            parent_metrics = group_metrics.get(p_group.id, {'km': 0.0, 'velos': 0})
            p_km = parent_metrics['km']
            p_velos = parent_metrics['velos']

        direct_members = _archive_members_for_group(
            p_group,
            member_filter,
            show_cyclists,
            cyclist_metrics,
            include_zero=not kiosk,
        ) if not subgroups_data else []

        if not kiosk or p_velos > 0 or subgroups_data or direct_members:
            hierarchy.append({
                'id': p_group.id,
                'name': p_group.name,
                'km': round(p_km, 3),
                'velos': p_velos,
                'direct_members': direct_members,
                'subgroups': subgroups_data,
            })

    return sorted(hierarchy, key=lambda x: x['velos'], reverse=True)


def build_events_data(kiosk: bool = False) -> List[Dict[str, Any]]:
    """
    Build event data structure for display.
    
    Args:
        kiosk: Whether in kiosk mode (filters groups with distance > 0).
    
    Returns:
        List of dictionaries containing event data.
    """
    from django.utils import timezone
    # Event is already imported at top of file from eventboard.models
    
    now = timezone.now()
    active_events = Event.objects.filter(is_active=True, is_visible_on_map=True)
    # Filter by should_be_displayed() instead of is_currently_active()
    # This allows showing events after end_time until hide_after_date
    active_events = [e for e in active_events if e.should_be_displayed()]
    events_data = []
    
    for event in active_events:
        # Get all groups participating in this event
        event_groups = []
        for status in event.group_statuses.select_related('group').all():
            # In kiosk mode, only show groups with current_velos > 0
            if kiosk and int(status.current_velos) <= 0:
                continue
            event_groups.append({
                'name': status.group.name,
                'velos': int(status.current_velos),
                'km': float(status.current_event_km or 0),
                'group_id': status.group.id
            })
        # In kiosk mode, only add event if it has groups with Velos > 0
        if event_groups and (not kiosk or len(event_groups) > 0):
            event_groups_sorted = sorted(event_groups, key=lambda x: x['velos'], reverse=True)[:10]
            total_velos = sum(g['velos'] for g in event_groups)
            total_km = sum(g['km'] for g in event_groups)
            is_ended = event.end_time and now > event.end_time
            events_data.append({
                'id': event.id,
                'name': event.name,
                'event_type': event.get_event_type_display(),
                'description': event.description or '',
                'start_time': event.start_time,
                'end_time': event.end_time,
                'total_velos': total_velos,
                'total_km': total_km,
                'is_ended': is_ended,
                'groups': event_groups_sorted
            })
    
    return events_data


def _get_cyclist_velos_balance(cyclist: Cyclist) -> int:
    """Return redeemable Velos balance for a cyclist."""
    return int(cyclist.velos_balance or 0)


def get_cyclist_session_velos(cyclist: Cyclist) -> int:
    """Velos earned in the cyclist's active device session (not yet redeemed)."""
    from api.velos import calculate_session_velos

    try:
        session = cyclist.cyclistdevicecurrentmileage
    except CyclistDeviceCurrentMileage.DoesNotExist:
        return 0
    if not session or not session.cumulative_mileage:
        return 0
    return calculate_session_velos(session.cumulative_mileage, session.device)


def get_cyclist_session_km(cyclist: Cyclist):
    """Return cumulative session distance in km for the cyclist's active device session."""
    from decimal import Decimal

    try:
        session = cyclist.cyclistdevicecurrentmileage
    except CyclistDeviceCurrentMileage.DoesNotExist:
        return Decimal('0.00000')
    return session.cumulative_mileage or Decimal('0.00000')


def live_session_cyclists_qs() -> QuerySet:
    """
    Visible cyclists with an open device session (Admin: Aktive Sessions).

    Leaderboard/map tiles use this so a group lights up for the whole session,
    not only while Cyclist.last_active is younger than 60 seconds.
    """
    return Cyclist.objects.filter(
        is_visible=True,
        cyclistdevicecurrentmileage__isnull=False,
    )


def get_active_session_on_device(device: Optional[Device]):
    """Return the live CyclistDeviceCurrentMileage on *device*, if any."""
    if device is None:
        return None
    return (
        CyclistDeviceCurrentMileage.objects.filter(device=device)
        .select_related('device', 'cyclist')
        .first()
    )


def get_device_session_velos_and_km(device: Optional[Device]) -> Tuple[int, Any]:
    """Velos and km from whoever is currently riding *device* (RFID or slot)."""
    from decimal import Decimal

    from api.velos import calculate_session_velos

    session = get_active_session_on_device(device)
    if not session:
        return 0, Decimal('0.00000')
    km = session.cumulative_mileage or Decimal('0.00000')
    return calculate_session_velos(km, session.device), km


def snapshot_session_velos(cyclist: Cyclist) -> int:
    """Snapshot session Velos before ending a device session (e.g. game round stop)."""
    return get_cyclist_session_velos(cyclist)


def get_group_velos_ledger(groups: List[Group]) -> Dict[int, int]:
    """
    Return permanent group Velos ledger totals (leaderboard ranking source).

    Uses Group.velos_total, not the sum of member velos_balance values.
    """
    return {group.id: int(group.velos_total or 0) for group in groups}


def _calculate_cyclist_velos_from_metrics(
    cyclists: List[Cyclist],
    use_cache: bool = True,
) -> Dict[int, int]:
    """Sum HourlyMetric.velos per cyclist (archival/historical totals)."""
    cyclist_ids = [c.id for c in cyclists]
    if not cyclist_ids:
        return {}

    cyclist_ids_str = "-".join(map(str, sorted(cyclist_ids)))
    cache_key = f'ranking_cyclist_velos_{cyclist_ids_str}_{timezone.now().strftime("%Y%m%d%H")}'
    if use_cache:
        from django.core.cache import cache
        cached_result = cache.get(cache_key)
        if cached_result is not None:
            return cached_result

    cyclist_groups_map: Dict[int, List[int]] = {}
    for cyclist in cyclists:
        cyclist_groups_map[cyclist.id] = list(cyclist.groups.values_list('id', flat=True))

    all_group_ids = set()
    for group_ids in cyclist_groups_map.values():
        all_group_ids.update(group_ids)

    snapshot_dates = _get_latest_snapshot_date_for_groups(list(all_group_ids))
    cyclist_snapshot_dates: Dict[int, Optional[timezone.datetime]] = {}
    for cyclist_id, group_ids in cyclist_groups_map.items():
        latest_date = None
        for group_id in group_ids:
            group_date = snapshot_dates.get(group_id)
            if group_date and (latest_date is None or group_date > latest_date):
                latest_date = group_date
        cyclist_snapshot_dates[cyclist_id] = latest_date

    result: Dict[int, int] = {}
    for cyclist_id in cyclist_ids:
        snapshot_date = cyclist_snapshot_dates.get(cyclist_id)
        metric_filter = {'cyclist_id': cyclist_id}
        if snapshot_date:
            metric_filter['timestamp__gt'] = snapshot_date
        total_metrics = HourlyMetric.objects.filter(**metric_filter).aggregate(
            total=Sum('velos'),
        )
        result[cyclist_id] = int(total_metrics['total'] or 0)

    if use_cache:
        from django.core.cache import cache
        cache.set(cache_key, result, 55)

    return result


def _calculate_group_velos_from_metrics(
    groups: List[Group],
    use_cache: bool = True,
) -> Dict[int, int]:
    """Sum HourlyMetric.velos by group_at_time (historical group attribution)."""
    group_ids = [g.id for g in groups]
    if not group_ids:
        return {}

    group_ids_str = "-".join(map(str, sorted(group_ids)))
    cache_key = f'ranking_group_velos_{group_ids_str}_{timezone.now().strftime("%Y%m%d%H")}'
    if use_cache:
        from django.core.cache import cache
        cached_result = cache.get(cache_key)
        if cached_result is not None:
            return cached_result

    snapshot_dates = _get_latest_snapshot_date_for_groups(group_ids)
    result: Dict[int, int] = {}

    for group_id in group_ids:
        snapshot_date = snapshot_dates.get(group_id)
        metric_filter = {'group_at_time_id': group_id}
        if snapshot_date:
            metric_filter['timestamp__gt'] = snapshot_date
        total_metrics = HourlyMetric.objects.filter(**metric_filter).aggregate(
            total=Sum('velos'),
        )
        result[group_id] = int(total_metrics['total'] or 0)

    for group in groups:
        if group.id in result and group.parent and group.parent.id in group_ids:
            parent_id = group.parent.id
            result[parent_id] = result.get(parent_id, 0) + result[group.id]

    for group_id in group_ids:
        result.setdefault(group_id, 0)

    if use_cache:
        from django.core.cache import cache
        cache.set(cache_key, result, 55)

    return result


def _calculate_group_velos_in_window(
    groups: List[Group],
    start_dt: timezone.datetime,
    end_dt: timezone.datetime,
    use_cache: bool = True,
) -> Dict[int, int]:
    """Sum HourlyMetric.velos per group_at_time in [start_dt, end_dt], with parent rollup."""
    group_ids = [g.id for g in groups]
    if not group_ids:
        return {}

    cache_key = (
        f'ranking_group_velos_win_'
        f'{"-".join(map(str, sorted(group_ids)))}_'
        f'{start_dt.strftime("%Y%m%d%H")}_{end_dt.strftime("%Y%m%d%H")}'
    )
    if use_cache:
        from django.core.cache import cache
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

    rows = (
        HourlyMetric.objects.filter(
            group_at_time_id__in=group_ids,
            timestamp__gte=start_dt,
            timestamp__lte=end_dt,
        )
        .values('group_at_time_id')
        .annotate(total=Sum('velos'))
    )
    result: Dict[int, int] = {gid: 0 for gid in group_ids}
    for row in rows:
        gid = row.get('group_at_time_id')
        if gid:
            result[gid] = int(row.get('total') or 0)

    for group in groups:
        if group.id in result and group.parent and group.parent.id in result:
            result[group.parent.id] = result.get(group.parent.id, 0) + result[group.id]
    for gid in group_ids:
        result.setdefault(gid, 0)

    if use_cache:
        from django.core.cache import cache
        cache.set(cache_key, result, 55)
    return result


def _calculate_group_km_in_window(
    groups: List[Group],
    start_dt: timezone.datetime,
    end_dt: timezone.datetime,
    use_cache: bool = True,
) -> Dict[int, float]:
    """Sum HourlyMetric.distance_km per group_at_time in [start_dt, end_dt], with parent rollup."""
    group_ids = [g.id for g in groups]
    if not group_ids:
        return {}

    cache_key = (
        f'ranking_group_km_win_'
        f'{"-".join(map(str, sorted(group_ids)))}_'
        f'{start_dt.strftime("%Y%m%d%H")}_{end_dt.strftime("%Y%m%d%H")}'
    )
    if use_cache:
        from django.core.cache import cache
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

    rows = (
        HourlyMetric.objects.filter(
            group_at_time_id__in=group_ids,
            timestamp__gte=start_dt,
            timestamp__lte=end_dt,
        )
        .values('group_at_time_id')
        .annotate(total=Sum('distance_km'))
    )
    result: Dict[int, float] = {gid: 0.0 for gid in group_ids}
    for row in rows:
        gid = row.get('group_at_time_id')
        if gid:
            result[gid] = float(row.get('total') or 0)

    for group in groups:
        if group.id in result and group.parent and group.parent.id in result:
            result[group.parent.id] = result.get(group.parent.id, 0.0) + result[group.id]
    for gid in group_ids:
        result.setdefault(gid, 0.0)

    if use_cache:
        from django.core.cache import cache
        cache.set(cache_key, result, 55)
    return result


def _calculate_cyclists_velos_in_window(
    cyclists: List[Cyclist],
    start_dt: timezone.datetime,
    end_dt: timezone.datetime,
) -> Dict[int, int]:
    """HourlyMetric Velos per cyclist in window, including overlapping session."""
    return {
        cyclist.id: get_cyclist_velos_period(cyclist, start_dt, end_dt)
        for cyclist in cyclists
    }


def _calculate_cyclists_km_in_window(
    cyclists: List[Cyclist],
    start_dt: timezone.datetime,
    end_dt: timezone.datetime,
) -> Dict[int, float]:
    """Batch HourlyMetric.distance_km per cyclist in window."""
    cyclist_ids = [c.id for c in cyclists]
    if not cyclist_ids:
        return {}
    rows = (
        HourlyMetric.objects.filter(
            cyclist_id__in=cyclist_ids,
            timestamp__gte=start_dt,
            timestamp__lte=end_dt,
            group_at_time__isnull=False,
        )
        .values('cyclist_id')
        .annotate(total=Sum('distance_km'))
    )
    result = {cid: 0.0 for cid in cyclist_ids}
    for row in rows:
        cid = row.get('cyclist_id')
        if cid:
            result[cid] = float(row.get('total') or 0)
    return result


def _calculate_group_velos_periods(
    groups: List[Group],
    now: Optional[timezone.datetime] = None,
    use_cache: bool = True,
) -> Dict[int, Dict[str, int]]:
    """
    Aggregate HourlyMetric.velos per group for total/daily/weekly/monthly/yearly windows.
    """
    if now is None:
        now = timezone.now()

    group_ids = [g.id for g in groups]
    if not group_ids:
        return {}

    group_ids_str = "-".join(map(str, sorted(group_ids)))
    cache_key = f'leaderboard_group_velos_{group_ids_str}_{now.strftime("%Y%m%d%H")}'
    if use_cache:
        from django.core.cache import cache
        cached_result = cache.get(cache_key)
        if cached_result is not None:
            return cached_result

    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    days_since_monday = now.weekday()
    week_start = (now - timedelta(days=days_since_monday)).replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    year_start = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)

    snapshot_dates = _get_latest_snapshot_date_for_groups(group_ids)
    result: Dict[int, Dict[str, int]] = {
        gid: {'total': 0, 'daily': 0, 'weekly': 0, 'monthly': 0, 'yearly': 0}
        for gid in group_ids
    }

    period_filters = {
        'total': {},
        'daily': {'timestamp__gte': today_start},
        'weekly': {'timestamp__gte': week_start},
        'monthly': {'timestamp__gte': month_start},
        'yearly': {'timestamp__gte': year_start},
    }

    for group_id in group_ids:
        snapshot_date = snapshot_dates.get(group_id)
        for period_name, extra_filter in period_filters.items():
            metric_filter = {'group_at_time_id': group_id, **extra_filter}
            if snapshot_date:
                metric_filter['timestamp__gt'] = snapshot_date
            total_metrics = HourlyMetric.objects.filter(**metric_filter).aggregate(
                total=Sum('velos'),
            )
            result[group_id][period_name] = int(total_metrics['total'] or 0)

    _propagate_group_velos_periods_to_parents(groups, result)

    if use_cache:
        from django.core.cache import cache
        cache.set(cache_key, result, 55)

    return result


def _propagate_group_velos_periods_to_parents(
    groups: List[Group],
    result: Dict[int, Dict[str, int]],
) -> None:
    """Roll up leaf-group HourlyMetric Velos totals to parent groups in *result*."""
    period_keys = ('total', 'daily', 'weekly', 'monthly', 'yearly')

    def propagate_to_parents(group_id: int, visited: Optional[set] = None) -> None:
        if visited is None:
            visited = set()
        if group_id in visited:
            return
        visited.add(group_id)

        for group in groups:
            if group.id != group_id or not group.parent:
                continue
            parent_id = group.parent.id
            if group_id not in result or parent_id not in result:
                continue
            for period_name in period_keys:
                result[parent_id][period_name] += result[group_id][period_name]
            propagate_to_parents(parent_id, visited)

    for group in groups:
        if group.id in result:
            propagate_to_parents(group.id)


def get_cyclist_by_identifier(identifier: str) -> Optional[Cyclist]:
    """Resolve a cyclist by user_id or id_tag (case-insensitive)."""
    from django.db.models import Q

    try:
        return Cyclist.objects.get(
            Q(user_id__iexact=identifier) | Q(id_tag__iexact=identifier)
        )
    except Cyclist.DoesNotExist:
        return None


def _cyclist_effective_snapshot_start(cyclist: Cyclist) -> Optional[timezone.datetime]:
    group_ids = list(cyclist.groups.values_list('id', flat=True))
    if not group_ids:
        return None
    snapshot_dates = _get_latest_snapshot_date_for_groups(group_ids)
    latest_date = None
    for group_id in group_ids:
        group_date = snapshot_dates.get(group_id)
        if group_date and (latest_date is None or group_date > latest_date):
            latest_date = group_date
    return latest_date


def get_cyclist_velos_total(cyclist: Cyclist, use_cache: bool = False) -> int:
    """Lifetime Velos from HourlyMetric (respecting year-end snapshots)."""
    totals = _calculate_cyclist_velos_from_metrics([cyclist], use_cache=use_cache)
    return int(totals.get(cyclist.id, 0))


def get_cyclist_velos_period(
    cyclist: Cyclist,
    start_dt: timezone.datetime,
    end_dt: timezone.datetime,
) -> int:
    """Sum HourlyMetric.velos for a cyclist in a date range plus overlapping session."""
    period_velos = HourlyMetric.objects.filter(
        cyclist=cyclist,
        timestamp__gte=start_dt,
        timestamp__lte=end_dt,
        group_at_time__isnull=False,
    ).aggregate(total=Sum('velos'))['total'] or 0

    try:
        session = cyclist.cyclistdevicecurrentmileage
    except CyclistDeviceCurrentMileage.DoesNotExist:
        return int(period_velos)

    if (
        session
        and session.cumulative_mileage
        and session.last_activity
        and start_dt <= session.last_activity <= end_dt
        and (not session.start_time or session.start_time <= end_dt)
    ):
        period_velos += get_cyclist_session_velos(cyclist)

    return int(period_velos)


def get_cyclist_velos_daily(cyclist: Cyclist, now: Optional[timezone.datetime] = None) -> int:
    """Velos earned today (metrics + active session)."""
    if now is None:
        now = timezone.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    snapshot_date = _cyclist_effective_snapshot_start(cyclist)
    effective_start = max(today_start, snapshot_date) if snapshot_date else today_start

    daily_velos = HourlyMetric.objects.filter(
        cyclist=cyclist,
        timestamp__gte=effective_start,
        group_at_time__isnull=False,
    ).aggregate(total=Sum('velos'))['total'] or 0

    try:
        session = cyclist.cyclistdevicecurrentmileage
    except CyclistDeviceCurrentMileage.DoesNotExist:
        return int(daily_velos)

    if (
        session
        and session.cumulative_mileage
        and session.last_activity
        and session.last_activity >= today_start
    ):
        daily_velos += get_cyclist_session_velos(cyclist)

    return int(daily_velos)


def build_cyclist_velos_api_fields(
    cyclist: Cyclist,
    *,
    include_session: bool = False,
    include_daily: bool = False,
    period_start: Optional[timezone.datetime] = None,
    period_end: Optional[timezone.datetime] = None,
) -> Dict[str, int]:
    """Standard Velos fields for cyclist API responses."""
    fields: Dict[str, int] = {
        'velos_balance': _get_cyclist_velos_balance(cyclist),
        'velos_total': get_cyclist_velos_total(cyclist),
    }
    if include_session:
        fields['session_velos'] = get_cyclist_session_velos(cyclist)
    if include_daily:
        fields['velos_daily'] = get_cyclist_velos_daily(cyclist)
    if period_start and period_end:
        fields['velos_period'] = get_cyclist_velos_period(cyclist, period_start, period_end)
    return fields


def build_group_velos_api_fields(group: Group) -> Dict[str, int]:
    """Ledger Velos fields for group API responses."""
    return {
        'velos_total': int(group.velos_total or 0),
        'velos_spendable': int(group.velos_spendable or 0),
    }


