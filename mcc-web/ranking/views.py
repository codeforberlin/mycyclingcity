# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    views.py
# @author  Roland Rutz
# @note    This code was developed with the assistance of AI (LLMs).

#
"""
Project: MyCyclingCity
Generation: AI-based

Views for ranking app - handles ranking tables and statistical lists.
"""

from urllib.parse import unquote
from typing import Any, Dict, List, Optional

from django.conf import settings
from django.db.models import IntegerField, DecimalField
from django.db.models.functions import TruncDate, TruncHour
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse

from api.models import Group, HourlyMetric
from api.helpers import (
    RankingMetricWindow,
    build_group_hierarchy,
    build_group_hierarchy_from_snapshot,
    build_events_data,
    format_ranking_snapshot_label,
    format_ranking_window_label,
    get_external_display_settings_context,
    get_ranking_chart_datetime_bounds,
    get_ranking_period_options,
    get_ranking_snapshot_for_view,
    parse_ranking_metric_window,
    snapshot_matches_group_filter,
)
from mgmt.analytics import _get_descendant_group_ids
from mgmt.analytics_charts import build_timeseries_by_group


def _parse_ranking_group_filter(
    request: HttpRequest,
) -> Dict[str, Any]:
    """Shared group filter parsing for ranking_page and chart API."""
    target_group_id = request.GET.get('group_id')
    target_group_name = request.GET.get('group_name')
    group_filter = {'is_visible': True}
    target_groups: List[Group] = []
    selected_group_ids: List[str] = []
    show_all_groups = True
    is_none_requested = False

    if target_group_id and target_group_id.strip() and target_group_id != 'None':
        target_group_id = unquote(target_group_id)
        if target_group_id.strip().lower() == 'none':
            show_all_groups = False
            is_none_requested = True
            target_groups = []
            selected_group_ids = []
        else:
            group_id_list = [
                gid.strip() for gid in target_group_id.split(',')
                if gid.strip() and gid.strip().lower() != 'none'
            ]
            for gid in group_id_list:
                try:
                    group = Group.objects.get(id=int(gid), **group_filter)
                    target_groups.append(group)
                    selected_group_ids.append(str(group.id))
                except (ValueError, Group.DoesNotExist):
                    try:
                        group = Group.objects.get(name=gid, **group_filter)
                        target_groups.append(group)
                        selected_group_ids.append(str(group.id))
                    except Group.DoesNotExist:
                        pass
            show_all_groups = False
    elif target_group_name and target_group_name.strip():
        target_group_name = unquote(target_group_name)
        try:
            group = Group.objects.get(name=target_group_name, **group_filter)
            target_groups.append(group)
            selected_group_ids.append(str(group.id))
            show_all_groups = False
        except Group.DoesNotExist:
            pass

    return {
        'target_groups': target_groups,
        'selected_group_ids': selected_group_ids,
        'show_all_groups': show_all_groups,
        'is_none_requested': is_none_requested,
    }


def _scoped_group_ids_for_filter(target_groups: List[Group], show_all_groups: bool) -> List[int]:
    """Group IDs whose HourlyMetric rows may appear in chart aggregation."""
    if not target_groups:
        if show_all_groups:
            return list(Group.objects.filter(is_visible=True).values_list('id', flat=True))
        return []
    allowed: set[int] = set()
    for tg in target_groups:
        allowed.add(tg.id)
        allowed.update(_get_descendant_group_ids(tg))
    return list(allowed)


def _build_ranking_hierarchy(
    *,
    target_groups: List[Group],
    show_all_groups: bool,
    is_none_requested: bool,
    ranking_snapshot,
    target_group: Optional[Group],
    kiosk: bool,
    show_cyclists: bool,
    metric_window: RankingMetricWindow,
) -> List[Dict[str, Any]]:
    hierarchy: List[Dict[str, Any]] = []

    if is_none_requested:
        return []
    if not show_all_groups and not target_groups:
        return []

    bounded_window: Optional[RankingMetricWindow] = None
    if not ranking_snapshot and metric_window.uses_bounded_window():
        bounded_window = metric_window

    if len(target_groups) > 0:
        target_group = None if len(target_groups) != 1 else target_groups[0]
        if ranking_snapshot and not snapshot_matches_group_filter(ranking_snapshot, target_groups):
            hierarchy = []
        elif ranking_snapshot:
            hierarchy = build_group_hierarchy_from_snapshot(
                ranking_snapshot,
                target_group=target_group,
                kiosk=kiosk,
                show_cyclists=show_cyclists,
            )
        else:
            hierarchy = build_group_hierarchy(
                target_group=target_group,
                kiosk=kiosk,
                show_cyclists=show_cyclists,
                metric_window=bounded_window,
            )
        if len(target_groups) > 1:
            all_group_ids: set[int] = set()
            for tg in target_groups:
                all_group_ids.add(tg.id)
                all_group_ids.update(_get_descendant_group_ids(tg))
            filtered_hierarchy = []
            for group_data in hierarchy:
                if group_data.get('id') in all_group_ids:
                    if 'subgroups' in group_data:
                        group_data['subgroups'] = [
                            sg for sg in group_data['subgroups']
                            if sg.get('id') in all_group_ids
                        ]
                    filtered_hierarchy.append(group_data)
            hierarchy = filtered_hierarchy
    elif show_all_groups:
        target_group = None
        if ranking_snapshot:
            hierarchy = build_group_hierarchy_from_snapshot(
                ranking_snapshot,
                target_group=None,
                kiosk=kiosk,
                show_cyclists=show_cyclists,
            )
        else:
            hierarchy = build_group_hierarchy(
                target_group=None,
                kiosk=kiosk,
                show_cyclists=show_cyclists,
                metric_window=bounded_window,
            )
    return hierarchy


def ranking_page(request: HttpRequest, kiosk: bool = False) -> HttpResponse:
    """
    Main view for ranking tables and statistical lists.
    """
    show_cyclists = request.GET.get('show_cyclists', 'false' if kiosk else 'true').lower() == 'true'
    metric_window = parse_ranking_metric_window(request)

    snapshot_id_raw = request.GET.get('snapshot_id')
    selected_snapshot_id: Optional[int] = None
    ranking_snapshot = None
    if snapshot_id_raw and str(snapshot_id_raw).strip().isdigit():
        selected_snapshot_id = int(snapshot_id_raw)
        ranking_snapshot = get_ranking_snapshot_for_view(selected_snapshot_id)
        if ranking_snapshot is None:
            selected_snapshot_id = None

    try:
        default_int = 60 if kiosk else 20
        refresh_interval = int(request.GET.get('interval', default_int))
    except (ValueError, TypeError):
        refresh_interval = 20

    group_ctx = _parse_ranking_group_filter(request)
    target_groups = group_ctx['target_groups']
    selected_group_ids = group_ctx['selected_group_ids']
    show_all_groups = group_ctx['show_all_groups']
    is_none_requested = group_ctx['is_none_requested']

    target_group = None
    hierarchy = _build_ranking_hierarchy(
        target_groups=target_groups,
        show_all_groups=show_all_groups,
        is_none_requested=is_none_requested,
        ranking_snapshot=ranking_snapshot,
        target_group=target_group,
        kiosk=kiosk,
        show_cyclists=show_cyclists,
        metric_window=metric_window,
    )

    if is_none_requested or ranking_snapshot:
        events_data = []
    else:
        events_data = build_events_data(kiosk=kiosk)

    all_groups = Group.objects.filter(is_visible=True, parent__isnull=True).order_by('name')

    context_group_id = None
    if is_none_requested:
        context_group_id = 'none'
    elif selected_group_ids:
        context_group_id = ','.join(selected_group_ids)

    top_group_ids_for_periods: Optional[List[int]] = None
    if target_groups:
        top_group_ids_for_periods = []
        for group in target_groups:
            top = group
            visited: set[int] = set()
            while top.parent and top.id not in visited:
                visited.add(top.id)
                top = top.parent
            top_group_ids_for_periods.append(top.id)
    ranking_periods = get_ranking_period_options(top_group_ids_for_periods)

    ranking_archive = None
    if ranking_snapshot:
        ranking_archive = {
            'id': ranking_snapshot.id,
            'label': format_ranking_snapshot_label(ranking_snapshot),
            'top_group_name': ranking_snapshot.group.name,
            'period_start': ranking_snapshot.period_start_date,
            'period_end': ranking_snapshot.period_end_date,
            'period_type': ranking_snapshot.period_type,
        }

    ranking_period_preset = metric_window.preset if not ranking_snapshot else ''
    ranking_live_refresh = ranking_snapshot is None
    ranking_km_in_period = (
        not ranking_snapshot
        and metric_window.uses_period_km()
    )

    custom_start = ''
    custom_end = ''
    if metric_window.preset == 'custom' and metric_window.start_dt and metric_window.end_dt:
        custom_start = metric_window.start_dt.strftime('%Y-%m-%d')
        custom_end = metric_window.end_dt.strftime('%Y-%m-%d')

    context = {
        'hierarchy': hierarchy,
        'is_kiosk': kiosk,
        'group_id': context_group_id,
        'group_name': target_groups[0].name if target_groups else None,
        'target_group': target_group,
        'target_groups': target_groups,
        'selected_group_ids': selected_group_ids,
        'all_groups': all_groups,
        'refresh_interval': refresh_interval,
        'show_cyclists': show_cyclists,
        'events_data': events_data,
        'ranking_periods': ranking_periods,
        'selected_snapshot_id': selected_snapshot_id,
        'ranking_is_archive': ranking_snapshot is not None,
        'ranking_archive': ranking_archive,
        'ranking_base_url': reverse('ranking:ranking_page'),
        'ranking_chart_url': reverse('ranking:ranking_chart_data'),
        'ranking_period_preset': ranking_period_preset,
        'ranking_window_label': format_ranking_window_label(metric_window),
        'ranking_live_refresh': ranking_live_refresh,
        'ranking_km_in_period': ranking_km_in_period,
        'ranking_custom_start': custom_start,
        'ranking_custom_end': custom_end,
    }
    context.update(get_external_display_settings_context())

    if request.headers.get('HX-Request') and request.GET.get('refresh_table'):
        return render(request, 'ranking/table_data.html', context)

    return render(request, 'ranking/ranking_page.html', context)


def ranking_chart_data(request: HttpRequest) -> JsonResponse:
    """Public JSON for ranking group time-series charts."""
    metric_window = parse_ranking_metric_window(request)
    if metric_window.mode == 'archive_snapshot' or request.GET.get('snapshot_id'):
        return JsonResponse({'error': 'archive_not_supported'}, status=400)

    group_ctx = _parse_ranking_group_filter(request)
    if group_ctx['is_none_requested']:
        return JsonResponse({
            'labels': [],
            'total': [],
            'groups': [],
            'default_visible_group_ids': [],
        })

    scoped_ids = _scoped_group_ids_for_filter(
        group_ctx['target_groups'],
        group_ctx['show_all_groups'],
    )
    if not scoped_ids:
        return JsonResponse({
            'labels': [],
            'total': [],
            'groups': [],
            'default_visible_group_ids': [],
        })

    chart_start, chart_end = get_ranking_chart_datetime_bounds(metric_window, scoped_ids)
    metric = (request.GET.get('metric') or 'velos').strip().lower()
    if metric not in ('velos', 'km'):
        metric = 'velos'
    group_type = (request.GET.get('group_type') or 'top_groups').strip().lower()
    if group_type not in ('top_groups', 'subgroups'):
        group_type = 'top_groups'

    metric_field = 'distance_km' if metric == 'km' else 'velos'
    sum_output_field = DecimalField() if metric == 'km' else IntegerField()

    metrics_qs = HourlyMetric.objects.filter(
        timestamp__gte=chart_start,
        timestamp__lte=chart_end,
        group_at_time_id__in=scoped_ids,
        group_at_time__isnull=False,
    )

    hourly_max = int(getattr(settings, 'RANKING_CHART_HOURLY_MAX_HOURS', 48))
    span_hours = (chart_end - chart_start).total_seconds() / 3600.0
    use_hourly = span_hours <= hourly_max

    if use_hourly:
        payload = build_timeseries_by_group(
            metrics_qs,
            period_annotation={'hour': TruncHour('timestamp')},
            period_key='hour',
            period_label_fmt=lambda dt: dt.strftime('%Y-%m-%d %H:00'),
            group_type=group_type,
            metric_field=metric_field,
            sum_output_field=sum_output_field,
        )
        payload['resolution'] = 'hourly'
    else:
        payload = build_timeseries_by_group(
            metrics_qs,
            period_annotation={'day': TruncDate('timestamp')},
            period_key='day',
            period_label_fmt=lambda dt: dt.strftime('%Y-%m-%d'),
            group_type=group_type,
            metric_field=metric_field,
            sum_output_field=sum_output_field,
        )
        payload['resolution'] = 'daily'

    payload['metric'] = metric
    payload['group_type'] = group_type
    payload['period_start'] = chart_start.strftime('%Y-%m-%d')
    payload['period_end'] = chart_end.strftime('%Y-%m-%d')
    return JsonResponse(payload)