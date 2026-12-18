# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    admin.py
# @author  Roland Rutz
# @note    This code was developed with the assistance of AI (LLMs).

#
from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django import forms
from django.utils.safestring import mark_safe
from django.utils.html import format_html, format_html_join
from django.utils import timezone
from django.utils.translation import gettext_lazy as _, gettext
from api.models import (
    Cyclist, Group, GroupType, HourlyMetric, TravelTrack, Milestone, GroupTravelStatus, 
    CyclistDeviceCurrentMileage, TravelHistory,
    GroupMilestoneAchievement, MapPopupSettings, LeafGroupTravelContribution,
    YearEndSnapshot, YearEndSnapshotDetail, CyclistVelosRedemption, ExternalDisplaySettings
)
from eventboard.models import Event, GroupEventStatus, EventHistory, LeafGroupEventContribution
from iot.models import (
    Device, DeviceConfiguration, DeviceConfigurationReport, DeviceConfigurationDiff,
    FirmwareImage, DeviceManagementSettings, DeviceHealth, ConfigTemplate,
    DeviceAuditLog, WebhookConfiguration, DeviceGameRealtimeBinding,
    FtmsCapabilityProfile,
)
from kiosk.models import KioskDevice, KioskPlaylistEntry
from django.urls import reverse
from django.db import models
from django.db.utils import OperationalError
from django.db import transaction
from zoneinfo import ZoneInfo
from decimal import Decimal
import gpxpy
import json
import time
import logging
import math

logger = logging.getLogger(__name__)

from api.velos import format_velos_de, get_fkm_factor, calculate_session_velos, get_cyclist_leaf_group
from api.travel_velos import get_track_goal_velos, refresh_milestone_position_velos, refresh_track_goal_velos

User = get_user_model()

# --- 1. HELPER FUNCTIONS ---

def format_km_de(value):
    """Formats numbers to exactly two decimal places: 1.234,56 km"""
    if value is None: return "0,00 km"
    formatted = f"{float(value):,.2f}"
    return formatted.replace(',', '[TEMP]').replace('.', ',').replace('[TEMP]', '.') + " km"


class AdminNavSelect(forms.Select):
    """Select with inline link to open the chosen related object in admin (JS updates on change)."""

    def __init__(
        self,
        attrs=None,
        choices=(),
        *,
        nav_link_id: str = "",
        nav_label: str = "",
        nav_object_id=None,
        url_pattern: str = "",
        change_url_name: str = "admin:api_group_change",
    ):
        super().__init__(attrs, choices)
        self.nav_link_id = nav_link_id
        self.nav_label = nav_label
        self.nav_object_id = nav_object_id
        self.url_pattern = url_pattern
        self.change_url_name = change_url_name

    def render(self, name, value, attrs=None, renderer=None):
        if attrs is None:
            attrs = {}
        attrs = {**self.attrs, **attrs}
        if self.url_pattern:
            attrs.setdefault("data-mcc-group-url-pattern", self.url_pattern)
        if self.nav_label:
            attrs.setdefault("data-mcc-group-link-label", self.nav_label)
        if self.nav_link_id:
            attrs.setdefault("data-mcc-nav-link-id", self.nav_link_id)

        select_html = super().render(name, value, attrs, renderer)
        selected_id = value if value not in (None, "") else self.nav_object_id
        if selected_id:
            link_href = reverse(self.change_url_name, args=[selected_id])
            link_style = ""
        else:
            link_href = "#"
            link_style = "display:none"
        link_html = format_html(
            '<a href="{}" id="{}" class="cyclist-group-admin-link" style="{}" '
            'target="_blank" rel="noopener noreferrer">{}</a>',
            link_href,
            self.nav_link_id,
            link_style,
            self.nav_label,
        )
        return format_html(
            '<span class="mcc-group-nav-inline">{}</span>',
            format_html("{}{}", mark_safe(select_html), link_html),
        )


def _mcc_attach_admin_nav_link(
    field,
    object_id,
    *,
    label: str,
    link_id: str,
    change_url_name: str,
) -> None:
    """Inline nav link right of a model choice select (+ JS updates on change)."""
    url_pattern = reverse(change_url_name, args=[0]).replace("/0/", "/{id}/")
    old_widget = field.widget
    attrs = dict(getattr(old_widget, "attrs", None) or {})
    widget = AdminNavSelect(
        attrs=attrs,
        nav_link_id=link_id,
        nav_label=str(label),
        nav_object_id=object_id,
        url_pattern=url_pattern,
        change_url_name=change_url_name,
    )
    if hasattr(old_widget, "choices"):
        widget.choices = old_widget.choices
    field.widget = widget


def _mcc_attach_group_admin_nav_link(field, group_id, *, label: str, link_id: str) -> None:
    _mcc_attach_admin_nav_link(
        field,
        group_id,
        label=label,
        link_id=link_id,
        change_url_name="admin:api_group_change",
    )


def _get_top_parent_group(group):
    """Return the root group in the hierarchy for a given group."""
    visited = set()
    current = group
    while current and current.parent_id and current.id not in visited:
        visited.add(current.id)
        current = current.parent
    return current


def _managed_top_groups_for_user(user):
    """
    Unique TOP groups assigned to a user via Group.managers / managed_groups.
    Non-TOP assignments are resolved to their root.
    """
    tops = {}
    for group in user.managed_groups.all():
        top = _get_top_parent_group(group)
        if top is not None:
            tops[top.pk] = top
    return sorted(tops.values(), key=lambda g: (g.name or "").lower())


def get_operator_managed_group_ids(user):
    """
    Gibt alle Gruppen-IDs zurück, die der Operator verwaltet (inkl. aller Untergruppen).
    Inkludiert die TOP-Gruppe selbst und alle rekursiven Untergruppen.
    
    Args:
        user: Django User-Objekt (muss managed_groups haben)
    
    Returns:
        List[int]: Liste aller Gruppen-IDs, die der Operator verwaltet
    """
    if user.is_superuser:
        # Superuser verwaltet alle Gruppen
        return list(Group.objects.filter(is_visible=True).values_list('id', flat=True))
    
    managed_groups = user.managed_groups.all()
    if not managed_groups.exists():
        return []
    
    all_group_ids = set()
    
    def get_all_descendants(group_id, visited=None):
        """Rekursiv alle Untergruppen einer Gruppe sammeln."""
        if visited is None:
            visited = set()
        if group_id in visited:
            return set()
        visited.add(group_id)
        
        descendants = {group_id}  # Include the group itself
        children = Group.objects.filter(
            parent_id=group_id, 
            is_visible=True
        ).values_list('id', flat=True)
        
        for child_id in children:
            descendants.update(get_all_descendants(child_id, visited))
        
        return descendants
    
    for group in managed_groups:
        all_group_ids.update(get_all_descendants(group.id))
    
    return list(all_group_ids)


class OperatorManagedGroupFieldListFilter(admin.RelatedFieldListFilter):
    """
    Related-field sidebar filter limited to groups the operator may manage.

    Superusers keep the default related choices. Operators only see groups
    returned by get_operator_managed_group_ids (TOP group + descendants).
    """

    def field_choices(self, field, request, model_admin):
        ordering = self.field_admin_ordering(field, request, model_admin)
        if request.user.is_superuser:
            return field.get_choices(include_blank=False, ordering=ordering)
        managed_ids = get_operator_managed_group_ids(request.user)
        return field.get_choices(
            include_blank=False,
            limit_choices_to={'pk__in': managed_ids or []},
            ordering=ordering,
        )


class OperatorManagedCyclistFieldListFilter(admin.RelatedFieldListFilter):
    """
    Related-field sidebar filter limited to cyclists in managed groups.

    Superusers keep the default related choices. Operators only see cyclists
    that belong to at least one managed group.
    """

    def field_choices(self, field, request, model_admin):
        ordering = self.field_admin_ordering(field, request, model_admin)
        if request.user.is_superuser:
            return field.get_choices(include_blank=False, ordering=ordering)
        managed_ids = get_operator_managed_group_ids(request.user)
        cyclist_ids = []
        if managed_ids:
            cyclist_ids = list(
                Cyclist.objects.filter(groups__id__in=managed_ids)
                .distinct()
                .values_list('pk', flat=True)
            )
        return field.get_choices(
            include_blank=False,
            limit_choices_to={'pk__in': cyclist_ids},
            ordering=ordering,
        )


def get_operator_managed_travel_track_ids(user):
    """
    TravelTrack PKs visible to the operator (same scope as TravelTrackAdmin.get_queryset).
    """
    if user.is_superuser:
        return list(TravelTrack.objects.values_list('id', flat=True))
    managed_group_ids = get_operator_managed_group_ids(user)
    if not managed_group_ids:
        return []
    from django.db.models import Q
    return list(
        TravelTrack.objects.filter(
            Q(assigned_to_group_id__in=managed_group_ids) |
            Q(group_statuses__group__id__in=managed_group_ids)
        ).distinct().values_list('id', flat=True)
    )


def get_operator_managed_milestone_ids(user):
    """
    Milestone PKs visible to the operator (same scope as MilestoneAdmin.get_queryset).
    """
    if user.is_superuser:
        return list(Milestone.objects.values_list('id', flat=True))
    managed_group_ids = get_operator_managed_group_ids(user)
    if not managed_group_ids:
        return []
    from django.db.models import Q
    return list(
        Milestone.objects.filter(
            Q(assigned_to_group_id__in=managed_group_ids) |
            Q(track__assigned_to_group_id__in=managed_group_ids) |
            Q(track__group_statuses__group__id__in=managed_group_ids)
        ).distinct().values_list('id', flat=True)
    )


class OperatorManagedTravelTrackFieldListFilter(admin.RelatedFieldListFilter):
    """Sidebar track filter limited to routes the operator may manage."""

    def field_choices(self, field, request, model_admin):
        ordering = self.field_admin_ordering(field, request, model_admin)
        if request.user.is_superuser:
            return field.get_choices(include_blank=False, ordering=ordering)
        track_ids = get_operator_managed_travel_track_ids(request.user)
        return field.get_choices(
            include_blank=False,
            limit_choices_to={'pk__in': track_ids or []},
            ordering=ordering,
        )


class OperatorManagedMilestoneFieldListFilter(admin.RelatedFieldListFilter):
    """Sidebar milestone filter limited to milestones the operator may manage."""

    def field_choices(self, field, request, model_admin):
        ordering = self.field_admin_ordering(field, request, model_admin)
        if request.user.is_superuser:
            return field.get_choices(include_blank=False, ordering=ordering)
        milestone_ids = get_operator_managed_milestone_ids(request.user)
        return field.get_choices(
            include_blank=False,
            limit_choices_to={'pk__in': milestone_ids or []},
            ordering=ordering,
        )


def calculate_gps_from_distance(track_geojson_data, target_distance_km):
    """
    Calculate GPS coordinates for a point on a track at a specific distance.
    
    Args:
        track_geojson_data: GeoJSON data as list of [lat, lon] pairs
        target_distance_km: Target distance in kilometers along the track
    
    Returns:
        tuple: (latitude, longitude) or (None, None) if calculation fails
    """
    if not track_geojson_data or not target_distance_km:
        return None, None
    
    try:
        # Parse GeoJSON if it's a string
        if isinstance(track_geojson_data, str):
            track_data = json.loads(track_geojson_data)
        else:
            track_data = track_geojson_data
        
        if not track_data or len(track_data) < 2:
            return None, None
        
        # Haversine formula to calculate distance between two GPS points
        def haversine_distance(lat1, lon1, lat2, lon2):
            """Calculate distance in meters between two GPS points."""
            R = 6371000  # Earth radius in meters
            phi1 = math.radians(lat1)
            phi2 = math.radians(lat2)
            delta_phi = math.radians(lat2 - lat1)
            delta_lambda = math.radians(lon2 - lon1)
            
            a = math.sin(delta_phi / 2) ** 2 + \
                math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
            c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
            
            return R * c
        
        # Calculate total track length
        total_distance_m = 0
        segment_distances = []
        
        for i in range(len(track_data) - 1):
            lat1, lon1 = track_data[i][0], track_data[i][1]
            lat2, lon2 = track_data[i + 1][0], track_data[i + 1][1]
            segment_dist = haversine_distance(lat1, lon1, lat2, lon2)
            segment_distances.append(segment_dist)
            total_distance_m += segment_dist
        
        if total_distance_m == 0:
            return None, None
        
        # Convert target distance to meters
        target_distance_m = float(target_distance_km) * 1000
        
        # Clamp target distance to track length
        if target_distance_m > total_distance_m:
            target_distance_m = total_distance_m
        if target_distance_m < 0:
            target_distance_m = 0
        
        # Find the segment where the target distance falls
        accumulated_distance = 0
        for i, segment_dist in enumerate(segment_distances):
            if accumulated_distance + segment_dist >= target_distance_m:
                # Target point is on this segment
                remaining_distance = target_distance_m - accumulated_distance
                ratio = remaining_distance / segment_dist if segment_dist > 0 else 0
                
                # Interpolate between the two points
                lat1, lon1 = track_data[i][0], track_data[i][1]
                lat2, lon2 = track_data[i + 1][0], track_data[i + 1][1]
                
                lat = lat1 + (lat2 - lat1) * ratio
                lon = lon1 + (lon2 - lon1) * ratio
                
                return lat, lon
            
            accumulated_distance += segment_dist
        
        # If we reach here, return the last point
        last_point = track_data[-1]
        return last_point[0], last_point[1]
    
    except (json.JSONDecodeError, KeyError, IndexError, ValueError, TypeError) as e:
        logger.error(f"Error calculating GPS from distance: {e}")
        return None, None

def calculate_distance_from_gps(track_geojson_data, gps_latitude, gps_longitude):
    """
    Calculate distance along a track from GPS coordinates.
    
    Finds the closest point on the track to the given GPS coordinates
    and calculates the distance along the track to that point.
    
    Args:
        track_geojson_data: GeoJSON data as list of [lat, lon] pairs
        gps_latitude: GPS latitude
        gps_longitude: GPS longitude
    
    Returns:
        float: Distance in kilometers along the track, or None if calculation fails
    """
    if not track_geojson_data or gps_latitude is None or gps_longitude is None:
        return None
    
    try:
        # Parse GeoJSON if it's a string
        if isinstance(track_geojson_data, str):
            track_data = json.loads(track_geojson_data)
        else:
            track_data = track_geojson_data
        
        if not track_data or len(track_data) < 2:
            return None
        
        # Haversine formula to calculate distance between two GPS points
        def haversine_distance(lat1, lon1, lat2, lon2):
            """Calculate distance in meters between two GPS points."""
            R = 6371000  # Earth radius in meters
            phi1 = math.radians(lat1)
            phi2 = math.radians(lat2)
            delta_phi = math.radians(lat2 - lat1)
            delta_lambda = math.radians(lon2 - lon1)
            
            a = math.sin(delta_phi / 2) ** 2 + \
                math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
            c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
            
            return R * c
        
        # Find the closest point on the track to the given GPS coordinates
        target_lat = float(gps_latitude)
        target_lon = float(gps_longitude)
        
        min_distance = float('inf')
        closest_segment_index = -1
        closest_point_on_segment = None
        
        # Find the closest segment by checking distance to each segment
        for i in range(len(track_data) - 1):
            lat1, lon1 = track_data[i][0], track_data[i][1]
            lat2, lon2 = track_data[i + 1][0], track_data[i + 1][1]
            
            # Calculate segment length
            segment_length = haversine_distance(lat1, lon1, lat2, lon2)
            if segment_length == 0:
                continue
            
            # Calculate distances from target to both endpoints
            dist_to_p1 = haversine_distance(target_lat, target_lon, lat1, lon1)
            dist_to_p2 = haversine_distance(target_lat, target_lon, lat2, lon2)
            
            # Find the closest point on the line segment
            # Using the formula for point-to-line-segment distance
            # Calculate the parameter t (0 to 1) for the closest point
            # Convert lat/lon differences to approximate meters for calculation
            lat_diff = lat2 - lat1
            lon_diff = lon2 - lon1
            
            # Approximate conversion to meters (good enough for finding closest point)
            # 1 degree latitude ≈ 111320 meters
            # 1 degree longitude ≈ 111320 * cos(latitude) meters
            avg_lat = (lat1 + lat2) / 2
            dx = lon_diff * 111320 * math.cos(math.radians(avg_lat))
            dy = lat_diff * 111320
            
            segment_length_sq = dx * dx + dy * dy
            
            if segment_length_sq > 0:
                # Vector from p1 to target point
                target_lat_diff = target_lat - lat1
                target_lon_diff = target_lon - lon1
                target_dx = target_lon_diff * 111320 * math.cos(math.radians((lat1 + target_lat) / 2))
                target_dy = target_lat_diff * 111320
                
                # Project target onto segment
                t = (target_dx * dx + target_dy * dy) / segment_length_sq
                t = max(0.0, min(1.0, t))  # Clamp to [0, 1]
            else:
                t = 0.0
            
            # Calculate closest point on segment
            closest_lat = lat1 + (lat2 - lat1) * t
            closest_lon = lon1 + (lon2 - lon1) * t
            
            # Calculate distance from target to closest point on segment
            dist_to_segment = haversine_distance(target_lat, target_lon, closest_lat, closest_lon)
            
            if dist_to_segment < min_distance:
                min_distance = dist_to_segment
                closest_segment_index = i
                closest_point_on_segment = (closest_lat, closest_lon)
        
        if closest_segment_index == -1:
            return None
        
        # Calculate total distance along track to the closest point
        total_distance_m = 0
        
        # Sum distances for all segments before the closest segment
        for i in range(closest_segment_index):
            if i < len(track_data) - 1:
                lat1, lon1 = track_data[i][0], track_data[i][1]
                lat2, lon2 = track_data[i + 1][0], track_data[i + 1][1]
                total_distance_m += haversine_distance(lat1, lon1, lat2, lon2)
        
        # Add distance to the closest point on the current segment
        if closest_segment_index < len(track_data) - 1:
            lat1, lon1 = track_data[closest_segment_index][0], track_data[closest_segment_index][1]
            total_distance_m += haversine_distance(lat1, lon1, closest_point_on_segment[0], closest_point_on_segment[1])
        
        # Convert to kilometers
        distance_km = total_distance_m / 1000.0
        
        # Skip milestones at 0 km (start point)
        if distance_km < 0.001:
            return None
        
        return distance_km
    
    except (json.JSONDecodeError, KeyError, IndexError, ValueError, TypeError) as e:
        logger.error(f"Error calculating distance from GPS: {e}")
        return None

class GroupTravelStatusInline(admin.TabularInline):
    """Displays all groups traveling on this track"""
    model = GroupTravelStatus
    extra = 0
    min_num = 0
    validate_min = False
    verbose_name = _("Teilnehmende Gruppe")
    verbose_name_plural = _(
        "Teilnehmende Gruppen (optional – Leaf-Gruppen können direkt beim Anlegen oder später zugewiesen werden)"
    )
    fields = ('group', 'current_travel_distance_display', 'abort_trip_action')
    readonly_fields = ('current_travel_distance_display', 'abort_trip_action')

    can_view_related = False
    can_change_related = False
    can_add_related = False
    can_delete_related = False

    def get_extra(self, request, obj=None, **kwargs):
        """Always show one empty row for adding groups."""
        return 1

    def has_add_permission(self, request, obj=None):
        """Allow operators to assign groups when they can manage the route."""
        if request.user.is_superuser:
            return True
        if not request.user.has_perm('api.add_grouptravelstatus'):
            return False
        if obj is None:
            return True
        managed_group_ids = get_operator_managed_group_ids(request.user)
        if obj.assigned_to_group_id and obj.assigned_to_group_id in managed_group_ids:
            return True
        if not obj.group_statuses.exists():
            return True
        return obj.group_statuses.filter(group__id__in=managed_group_ids).exists()

    def has_change_permission(self, request, obj=None):
        if request.user.is_superuser:
            return True
        if obj is None:
            return request.user.has_perm('api.change_grouptravelstatus')
        if isinstance(obj, GroupTravelStatus):
            managed_group_ids = get_operator_managed_group_ids(request.user)
            return obj.group_id in managed_group_ids
        return True

    def has_delete_permission(self, request, obj=None):
        if request.user.is_superuser:
            return True
        if obj is None:
            return request.user.has_perm('api.delete_grouptravelstatus')
        if isinstance(obj, GroupTravelStatus):
            managed_group_ids = get_operator_managed_group_ids(request.user)
            return obj.group_id in managed_group_ids
        return True

    def get_formset(self, request, obj=None, **kwargs):
        """Customize formset to prevent accidental removal of groups with kilometers."""
        self._track_obj = obj
        from api.models import GroupTravelStatus

        formset = super().get_formset(request, obj, **kwargs)

        class GroupTravelStatusFormSet(formset):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                for form_index, form in enumerate(self.forms):
                    if 'group' not in form.fields:
                        continue
                    form.fields['group'].required = False
                    group_id = None
                    if form.instance and form.instance.pk and form.instance.group_id:
                        group_id = form.instance.group_id
                    prefix = form.prefix or f"row-{form_index}"
                    safe_id = prefix.replace("-", "_")
                    _mcc_attach_group_admin_nav_link(
                        form.fields["group"],
                        group_id,
                        label=_("Gruppe öffnen →"),
                        link_id=f"mcc-nav-link-gts-{safe_id}",
                    )

            def clean(self):
                """Validate deletions and ignore empty add rows (zero groups allowed)."""
                super().clean()

                for form in self.forms:
                    group_value = None
                    delete_value = False
                    if hasattr(form, 'data') and hasattr(form, 'add_prefix'):
                        group_value = form.data.get(form.add_prefix('group'))
                        delete_value = form.data.get(form.add_prefix('DELETE'))

                    if form.errors and not group_value and not delete_value:
                        form.errors.clear()
                        if hasattr(form, 'data') and hasattr(form, 'add_prefix'):
                            delete_key = form.add_prefix('DELETE')
                            if hasattr(form.data, '_mutable'):
                                form.data._mutable = True
                            form.data[delete_key] = True

                    if form.cleaned_data:
                        group = form.cleaned_data.get('group')
                        delete = form.cleaned_data.get('DELETE', False)
                        if not group and not delete:
                            form.cleaned_data['DELETE'] = True
                            form.errors.clear()

                    if form in self.deleted_forms and form.instance.pk:
                        if (
                            form.instance.current_travel_distance
                            and form.instance.current_travel_distance > 0
                        ):
                            from django.forms import ValidationError
                            raise ValidationError(
                                _("Die Gruppe '{}' hat bereits {} Reisekilometer. "
                                  "Bitte verwenden Sie die 'Reise abbrechen'-Funktion, um die Gruppe von der Reise zu entfernen.").format(
                                    form.instance.group.name,
                                    format_km_de(form.instance.current_travel_distance),
                                )
                            )

            def save(self, commit=True):
                """Delete marked rows first; skip empty add rows without a group."""
                if commit:
                    for form in self.deleted_forms:
                        if form.instance and form.instance.pk:
                            form.instance.delete()

                instances = super().save(commit=False)
                valid_instances = [
                    instance for instance in instances
                    if instance.group_id
                ]

                if commit:
                    for instance in valid_instances:
                        instance.save()
                    self.save_m2m()

                return valid_instances

        return GroupTravelStatusFormSet

    def current_travel_distance_display(self, obj):
        """Display current_travel_distance with German format (comma decimal)."""
        if obj and obj.current_travel_distance is not None:
            return format_km_de(obj.current_travel_distance)
        return format_km_de(0)
    current_travel_distance_display.short_description = _("Aktuelle Reise-Distanz (km)")
    
    def abort_trip_action(self, obj):
        """Display abort trip button if group has travel kilometers or is already assigned to a track."""
        from django.urls import reverse
        
        # Check if this is a saved object with kilometers
        if obj and obj.pk:
            if obj.current_travel_distance and obj.current_travel_distance > 0:
                abort_url = reverse('admin:api_grouptravelstatus_abort_trip', args=[obj.pk])
                return mark_safe(
                    f'<a href="{abort_url}" class="button" '
                    f'onclick="return confirm(\'{_("Möchten Sie die Reise für diese Gruppe wirklich abbrechen? Die aktuellen Reisekilometer ({}) gehen verloren.").format(format_km_de(obj.current_travel_distance))}\');">'
                    f'{_("Reise abbrechen")}</a>'
                )
        
        # For new forms, return a placeholder that JavaScript can populate
        # This will be shown when a group with existing travel status is selected
        return mark_safe('<span class="abort-trip-placeholder" style="display: none;"></span>')
    abort_trip_action.short_description = _("Aktionen")
    
    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        """Filter groups: managed scope + not already assigned to another route."""
        if db_field.name == 'group':
            if not request.user.is_superuser:
                managed_group_ids = get_operator_managed_group_ids(request.user)
                queryset = Group.objects.filter(
                    id__in=managed_group_ids,
                    is_visible=True,
                ).order_by('name')
            else:
                queryset = Group.objects.filter(is_visible=True).order_by('name')

            busy_qs = GroupTravelStatus.objects.all()
            track_obj = getattr(self, '_track_obj', None)
            if track_obj and track_obj.pk:
                busy_qs = busy_qs.exclude(track=track_obj)
            queryset = queryset.exclude(id__in=busy_qs.values_list('group_id', flat=True))

            kwargs['queryset'] = queryset

            field = super().formfield_for_foreignkey(db_field, request, **kwargs)

            def label_from_instance(obj):
                return obj.name

            field.label_from_instance = label_from_instance
            _mcc_attach_group_admin_nav_link(
                field,
                None,
                label=_("Gruppe öffnen →"),
                link_id="mcc-nav-link-gts-empty",
            )
            return field
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    class Media:
        css = {"all": ("admin/css/group_admin.css",)}
        js = (
            "admin/js/cyclist_group_link.js",
            "admin/js/grouptravelstatus_inline.js",
        )

class LeafGroupTravelContributionInline(admin.TabularInline):
    """
    Displays all leaf groups contributing to parent groups on this track.
    Shows a ranking of leaf groups by their travel contribution.
    """
    model = LeafGroupTravelContribution
    extra = 0
    verbose_name = _("Leaf-Gruppe Beitrag")
    verbose_name_plural = _("Leaf-Gruppen Beiträge (Ranking)")
    fields = ('rank_display', 'leaf_group_display', 'parent_group_display', 'current_travel_distance_display', 'percentage_display')
    readonly_fields = ('rank_display', 'leaf_group_display', 'parent_group_display', 'current_travel_distance_display', 'percentage_display')
    
    def leaf_group_display(self, obj):
        """Display only the group name without group type."""
        if obj and obj.leaf_group:
            return obj.leaf_group.name
        return "-"
    leaf_group_display.short_description = _("Leaf-Gruppe")
    leaf_group_display.admin_order_field = 'leaf_group__name'
    can_delete = False  # Prevent deletion of contributions
    can_add = False  # Contributions are created automatically
    
    def get_queryset(self, request):
        """
        Order by contribution distance descending (highest first).
        The inline automatically filters by track (parent object).
        """
        qs = super().get_queryset(request)
        return qs.select_related('leaf_group', 'leaf_group__parent', 'track').order_by('-current_travel_distance', 'leaf_group__name')
    
    def rank_display(self, obj):
        """Display the rank of this leaf group based on contribution."""
        if not obj or not obj.track:
            return "-"
        
        # Get all contributions for this track, ordered by distance descending
        contributions = LeafGroupTravelContribution.objects.filter(
            track=obj.track
        ).order_by('-current_travel_distance', 'leaf_group__name')
        
        # Find the rank (1-based index)
        rank = 1
        for idx, contrib in enumerate(contributions, start=1):
            if contrib.pk == obj.pk:
                rank = idx
                break
        
        # Add medal emoji for top 3
        if rank == 1:
            return mark_safe(f'🥇 {rank}')
        elif rank == 2:
            return mark_safe(f'🥈 {rank}')
        elif rank == 3:
            return mark_safe(f'🥉 {rank}')
        else:
            return str(rank)
    rank_display.short_description = _("Rang")
    
    def parent_group_display(self, obj):
        """Display the parent group of this leaf group."""
        if obj and obj.leaf_group and obj.leaf_group.parent:
            return obj.leaf_group.parent.name
        return "-"
    parent_group_display.short_description = _("Parent-Gruppe")
    parent_group_display.admin_order_field = 'leaf_group__parent__name'
    
    def current_travel_distance_display(self, obj):
        """Display current_travel_distance with German format (comma decimal)."""
        if obj and obj.current_travel_distance is not None:
            # IMPORTANT: Cap at track total_length_km for consistency with avatar display
            distance_km = obj.current_travel_distance
            if obj.track and obj.track.total_length_km and distance_km > obj.track.total_length_km:
                distance_km = obj.track.total_length_km
            return format_km_de(distance_km)
        return format_km_de(0)
    current_travel_distance_display.short_description = _("Beitrag (km)")
    current_travel_distance_display.admin_order_field = 'current_travel_distance'
    
    def percentage_display(self, obj):
        """Display the percentage contribution relative to parent group's total distance."""
        if not obj or not obj.leaf_group or not obj.leaf_group.parent:
            return "-"
        
        try:
            parent_status = obj.leaf_group.parent.travel_status
            if parent_status and parent_status.track_id == obj.track_id:
                parent_distance = parent_status.current_travel_distance or Decimal('0.00000')
                if parent_distance > 0:
                    percentage = (obj.current_travel_distance / parent_distance) * 100
                    return f"{percentage:.1f}%"
                else:
                    return "0,0%"
        except GroupTravelStatus.DoesNotExist:
            pass
        
        return "-"
    percentage_display.short_description = _("Anteil")
    
    def has_add_permission(self, request, obj=None):
        """Contributions are created automatically, no manual addition."""
        return False
    
    def has_delete_permission(self, request, obj=None):
        """Contributions are managed automatically, no manual deletion."""
        return False

class GroupMilestoneAchievementInline(admin.TabularInline):
    """Displays all milestone achievements for this group."""
    model = GroupMilestoneAchievement
    extra = 0
    verbose_name = _("Erreichter Meilenstein")
    verbose_name_plural = _("Erreichte Meilensteine")
    fields = ('milestone', 'track', 'reached_at', 'reached_distance_display', 'reward_text', 'is_redeemed', 'redeemed_at')
    readonly_fields = ('milestone', 'track', 'reached_at', 'reached_distance_display', 'reward_text', 'is_redeemed', 'redeemed_at')
    can_delete = False  # Prevent deletion of historical achievements
    
    def reached_distance_display(self, obj):
        """Display reached_distance with German format (comma decimal)."""
        if obj and obj.reached_distance is not None:
            return format_km_de(obj.reached_distance)
        return format_km_de(0)
    reached_distance_display.short_description = _("Erreichte Distanz (km)")
    
    def get_queryset(self, request):
        """Order achievements by reached_at descending (most recent first)."""
        qs = super().get_queryset(request)
        return qs.select_related('milestone', 'track').order_by('-reached_at')

class MilestoneInline(admin.TabularInline):
    model = Milestone
    extra = 1
    fields = ('name', 'distance_km', 'gps_latitude', 'gps_longitude', 'reward_text', 'description', 'external_link', 'winner_group', 'reached_at')
    readonly_fields = ('reached_at', 'winner_group')
    can_delete = True

    template = 'admin/api/milestone_inline.html'

    def get_extra(self, request, obj=None, **kwargs):
        return 1

    def get_queryset(self, request):
        """Exclude start milestones (distance_km = 0) from the table."""
        qs = super().get_queryset(request)
        return qs.exclude(distance_km=0)
    
    def has_add_permission(self, request, obj=None):
        """Prüfe, ob der Operator Meilensteine hinzufügen kann."""
        if request.user.is_superuser:
            return True
        if obj is None:
            return request.user.has_perm('api.add_milestone')
        # Prüfe, ob der Operator die Route bearbeiten kann
        managed_group_ids = get_operator_managed_group_ids(request.user)
        # Prüfe zuerst assigned_to_group der Route
        if obj.assigned_to_group_id and obj.assigned_to_group_id in managed_group_ids:
            return True
        return obj.group_statuses.filter(group__id__in=managed_group_ids).exists()
    
    def has_change_permission(self, request, obj=None):
        """Prüfe, ob der Operator Meilensteine bearbeiten kann."""
        if request.user.is_superuser:
            return True
        if obj is None:
            return request.user.has_perm('api.change_milestone')
        # Prüfe, ob der Operator die Route bearbeiten kann
        managed_group_ids = get_operator_managed_group_ids(request.user)
        # Prüfe zuerst assigned_to_group der Route
        if obj.assigned_to_group_id and obj.assigned_to_group_id in managed_group_ids:
            return True
        return obj.group_statuses.filter(group__id__in=managed_group_ids).exists()
    
    def has_delete_permission(self, request, obj=None):
        """Prüfe, ob der Operator Meilensteine löschen kann."""
        if request.user.is_superuser:
            return True
        if obj is None:
            return request.user.has_perm('api.delete_milestone')
        # Prüfe, ob der Operator die Route bearbeiten kann
        managed_group_ids = get_operator_managed_group_ids(request.user)
        # Prüfe zuerst assigned_to_group der Route
        if obj.assigned_to_group_id and obj.assigned_to_group_id in managed_group_ids:
            return True
        return obj.group_statuses.filter(group__id__in=managed_group_ids).exists()
    
    def get_formset(self, request, obj=None, **kwargs):
        """Customize formset to make GPS and distance fields readonly and add milestone data."""
        formset = super().get_formset(request, obj, **kwargs)
        
        # Customize formset to make GPS and distance fields readonly
        class MilestoneFormSet(formset):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                # Make distance_km, gps_latitude, and gps_longitude readonly
                # They can only be set by clicking on the map, not by manual editing
                for form in self.forms:
                    if 'distance_km' in form.fields:
                        form.fields['distance_km'].widget.attrs['readonly'] = True
                        form.fields['distance_km'].widget.attrs['class'] = 'readonly-field'
                    if 'gps_latitude' in form.fields:
                        form.fields['gps_latitude'].widget.attrs['readonly'] = True
                        form.fields['gps_latitude'].widget.attrs['class'] = 'readonly-field'
                    if 'gps_longitude' in form.fields:
                        form.fields['gps_longitude'].widget.attrs['readonly'] = True
                        form.fields['gps_longitude'].widget.attrs['class'] = 'readonly-field'
                    # Limit description field to 500 characters
                    if 'description' in form.fields:
                        form.fields['description'].widget.attrs['maxlength'] = '500'
                        form.fields['description'].widget.attrs['rows'] = '3'
                        form.fields['description'].widget.attrs['style'] = 'max-width: 100%;'
        
        # Add milestone data to the formset (including start point for map display)
        if obj and obj.pk:
            milestones_data = []
            for milestone in obj.milestones.all():
                if milestone.gps_latitude and milestone.gps_longitude:
                    milestones_data.append({
                        'name': milestone.name,
                        'lat': float(milestone.gps_latitude),
                        'lon': float(milestone.gps_longitude),
                        'distance': float(milestone.distance_km),
                        'text': milestone.reward_text or ''
                    })
            MilestoneFormSet.milestones_json = json.dumps(milestones_data)
        else:
            MilestoneFormSet.milestones_json = '[]'
        return MilestoneFormSet

# --- 2. RETRY MIXIN FOR ADMIN OPERATIONS ---

class RetryOnDbLockMixin:
    """
    Mixin for Admin classes to automatically retry database operations on 'database is locked' errors.
    """
    MAX_RETRIES = 10
    BASE_DELAY = 0.05
    MAX_DELAY = 5.0

    def _retry_db_operation(self, operation, *args, **kwargs):
        """
        Retry a database operation with exponential backoff on lock errors.
        
        Args:
            operation: Callable that performs the database operation
            *args, **kwargs: Arguments to pass to the operation
        
        Returns:
            Result of the operation
        """
        last_exception = None
        for attempt in range(self.MAX_RETRIES):
            try:
                return operation(*args, **kwargs)
            except OperationalError as e:
                # Check if it's a database lock error
                error_str = str(e).lower()
                error_type = type(e).__name__
                
                # Check for various lock error patterns
                is_lock_error = (
                    'database is locked' in error_str or 
                    'locked' in error_str
                )
                
                if is_lock_error:
                    last_exception = e
                    if attempt < self.MAX_RETRIES - 1:
                        delay = min(self.BASE_DELAY * (2 ** attempt), self.MAX_DELAY)
                        jitter = self.BASE_DELAY * 0.1 * (attempt + 1)
                        total_delay = delay + jitter
                        
                        logger.warning(
                            f"[RetryOnDbLockMixin] Database locked on attempt {attempt + 1}/{self.MAX_RETRIES} "
                            f"for {getattr(operation, '__name__', 'operation')}. Retrying in {total_delay:.3f}s... "
                            f"Error: {str(e)[:100]}"
                        )
                        time.sleep(total_delay)
                    else:
                        logger.error(
                            f"[RetryOnDbLockMixin] Database locked after {self.MAX_RETRIES} attempts "
                            f"for {getattr(operation, '__name__', 'operation')}. Giving up. "
                            f"Error: {str(e)[:200]}"
                        )
                else:
                    # Not a lock error, re-raise immediately
                    logger.debug(f"[RetryOnDbLockMixin] Non-lock OperationalError, re-raising: {type(e).__name__}: {str(e)[:100]}")
                    raise
            except Exception as e:
                # Check if it's a wrapped database lock error
                error_str = str(e).lower()
                error_type = type(e).__name__
                
                # Check if it's a database lock error in the exception chain
                if 'database is locked' in error_str or 'locked' in error_str:
                    last_exception = e
                    if attempt < self.MAX_RETRIES - 1:
                        delay = min(self.BASE_DELAY * (2 ** attempt), self.MAX_DELAY)
                        jitter = self.BASE_DELAY * 0.1 * (attempt + 1)
                        total_delay = delay + jitter
                        
                        logger.warning(
                            f"[RetryOnDbLockMixin] Database locked (wrapped) on attempt {attempt + 1}/{self.MAX_RETRIES} "
                            f"for {getattr(operation, '__name__', 'operation')}. Retrying in {total_delay:.3f}s... "
                            f"Error: {type(e).__name__}: {str(e)[:100]}"
                        )
                        time.sleep(total_delay)
                    else:
                        logger.error(
                            f"[RetryOnDbLockMixin] Database locked (wrapped) after {self.MAX_RETRIES} attempts "
                            f"for {getattr(operation, '__name__', 'operation')}. Giving up. "
                            f"Error: {type(e).__name__}: {str(e)[:200]}"
                        )
                else:
                    # Not a lock error, re-raise immediately
                    logger.debug(f"[RetryOnDbLockMixin] Non-lock error, re-raising: {type(e).__name__}: {str(e)[:100]}")
                    raise
        
        # If we exhausted all retries, raise the last exception
        if last_exception:
            logger.error(f"[RetryOnDbLockMixin] All retries exhausted, raising exception: {type(last_exception).__name__}: {str(last_exception)[:200]}")
            raise last_exception

    def save_model(self, request, obj, form, change):
        """Override save_model to add retry mechanism."""
        def _save():
            return super(RetryOnDbLockMixin, self).save_model(request, obj, form, change)
        
        try:
            self._retry_db_operation(_save)
        except (OperationalError, Exception) as e:
            error_str = str(e).lower()
            if 'database is locked' in error_str or 'locked' in error_str or 'OperationalError' in type(e).__name__:
                from django.contrib import messages
                messages.error(
                    request,
                    _("Die Datenbank ist derzeit ausgelastet. Bitte versuchen Sie es in ein paar Sekunden erneut.")
                )
                # Re-raise to let Django handle the error properly
                raise

    def save_formset(self, request, form, formset, change):
        """Override save_formset to add retry mechanism."""
        def _save():
            return super(RetryOnDbLockMixin, self).save_formset(request, form, formset, change)
        
        try:
            self._retry_db_operation(_save)
        except (OperationalError, Exception) as e:
            error_str = str(e).lower()
            if 'database is locked' in error_str or 'locked' in error_str or 'OperationalError' in type(e).__name__:
                from django.contrib import messages
                messages.error(
                    request,
                    _("Die Datenbank ist derzeit ausgelastet. Bitte versuchen Sie es in ein paar Sekunden erneut.")
                )
                raise

    def delete_model(self, request, obj):
        """Override delete_model to add retry mechanism."""
        def _delete():
            return super(RetryOnDbLockMixin, self).delete_model(request, obj)
        
        try:
            self._retry_db_operation(_delete)
        except (OperationalError, Exception) as e:
            error_str = str(e).lower()
            if 'database is locked' in error_str or 'locked' in error_str or 'OperationalError' in type(e).__name__:
                from django.contrib import messages
                messages.error(
                    request,
                    _("Die Datenbank ist derzeit ausgelastet. Bitte versuchen Sie es in ein paar Sekunden erneut.")
                )
                raise

# --- 3. MAP WIDGETS ---

class MapInputWidget(forms.TextInput):
    """Widget for GPS single points - map and fields without the annoying admin sidebar"""
    def render(self, name, value, attrs=None, renderer=None):
        attrs.update({'style': 'width: 200px; height: 30px; margin: 5px 0; border: 1px solid #ccc;'})
        input_html = super().render(name, value, attrs, renderer)

        # We use a container that overlays the left admin column
        # 'margin-left: -170px' shifts everything left, 'padding-left: 170px' compensates for content
        wrapper_style = "display: block; width: 100%; clear: both; margin-left: -170px; padding-left: 5px;"

        if name == 'gps_latitude':
            return mark_safe(f'''
                <div style="{wrapper_style}">
                    <div id="leaflet_map" style="height: 400px; width: calc(100% + 150px); max-width: 950px; border: 1px solid #ccc; margin-bottom: 15px; border-radius: 4px; z-index: 1;"></div>
                    <div style="margin-bottom: 10px; display: block;">
                        <label style="display: inline-block; width: 120px; font-weight: bold; color: #444;">Latitude:</label> {input_html}
                    </div>
                </div>
            ''')

        if name == 'gps_longitude':
            return mark_safe(f'''
                <div style="{wrapper_style} margin-top: -5px;">
                    <div style="margin-bottom: 10px; display: block;">
                        <label style="display: inline-block; width: 120px; font-weight: bold; color: #444;">Longitude:</label> {input_html}
                    </div>
                </div>
                <script>
                    (function() {{
                        function initMap() {{
                            var latIn = document.getElementById('id_gps_latitude');
                            var lonIn = document.getElementById('id_gps_longitude');
                            var mapDiv = document.getElementById('leaflet_map');
                            if (!latIn || !lonIn || !mapDiv) return;

                            var sLat = parseFloat(latIn.value) || 51.1657;
                            var sLon = parseFloat(lonIn.value) || 10.4515;

                            var map = L.map('leaflet_map').setView([sLat, sLon], (latIn.value ? 13 : 6));
                            L.tileLayer('https://{{s}}.tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png').addTo(map);
                            var marker = L.marker([sLat, sLon], {{draggable: true}}).addTo(map);

                            function updateFields(lat, lon) {{
                                latIn.value = lat.toFixed(6);
                                lonIn.value = lon.toFixed(6);
                            }}

                            map.on('click', function(e) {{
                                marker.setLatLng(e.latlng);
                                updateFields(e.latlng.lat, e.latlng.lng);
                            }});

                            marker.on('dragend', function(e) {{
                                var p = marker.getLatLng();
                                updateFields(p.lat, p.lng);
                            }});

                            // InvalidateSize fixes display errors on load
                            setTimeout(function(){{ map.invalidateSize(); }}, 200);

                            // Remove the original admin labels from the first column
                            var rows = document.querySelectorAll('.field-gps_latitude, .field-gps_longitude');
                            rows.forEach(function(row) {{
                                var originalLabel = row.querySelector('label');
                                if (originalLabel && originalLabel.style.display !== 'none') {{
                                    originalLabel.style.visibility = 'hidden'; // Keep space but invisible
                                    originalLabel.style.width = '0px';
                                }}
                            }});
                        }}
                        if (window.L) {{
                            initMap();
                        }}
                        if (!window.L) {{
                            window.addEventListener('load', initMap);
                        }}
                    }})();
                </script>
            ''')
        return input_html

class ShortNameWidget(forms.TextInput):
    """Widget for short_name field with limited width (max 15 characters)"""
    def __init__(self, attrs=None):
        default_attrs = {'style': 'width: 180px; max-width: 180px;'}
        if attrs:
            default_attrs.update(attrs)
        super().__init__(attrs=default_attrs)

class TrackMapWidget(forms.Textarea):
    """Widget for displaying track map in textarea."""

class LimitedDescriptionWidget(forms.Textarea):
    """Widget for milestone description with character limit (500 chars)."""
    def __init__(self, attrs=None):
        default_attrs = {
            'maxlength': '500',
            'rows': '4',
            'cols': '40',
            'style': 'max-width: 100%;'
        }
        if attrs:
            default_attrs.update(attrs)
        super().__init__(attrs=default_attrs)

class MilestoneAdminForm(forms.ModelForm):
    """Custom form for Milestone admin with limited description field and automatic GPS calculation."""
    class Meta:
        model = Milestone
        fields = '__all__'
        widgets = {
            'description': LimitedDescriptionWidget()
        }
    
    def clean(self):
        """Validate and automatically calculate GPS coordinates if missing."""
        cleaned_data = super().clean()
        
        gps_latitude = cleaned_data.get('gps_latitude')
        gps_longitude = cleaned_data.get('gps_longitude')
        distance_km = cleaned_data.get('distance_km')
        track = cleaned_data.get('track')
        
        # Skip validation for start milestones (distance_km = 0)
        if distance_km and float(distance_km) < 0.001:
            return cleaned_data
        
        # Check if GPS coordinates are valid (not None, not 0)
        has_valid_gps = (
            gps_latitude is not None and 
            gps_longitude is not None and
            float(gps_latitude) != 0 and 
            float(gps_longitude) != 0
        )
        
        # Check if distance_km is set
        has_distance_km = distance_km is not None and float(distance_km) > 0.001
        
        # If GPS coordinates are set but distance_km is missing, calculate distance_km
        if has_valid_gps and not has_distance_km and track:
            if track.geojson_data:
                calculated_distance = calculate_distance_from_gps(
                    track.geojson_data, 
                    gps_latitude, 
                    gps_longitude
                )
                if calculated_distance is not None and calculated_distance > 0.001:
                    cleaned_data['distance_km'] = Decimal(str(round(calculated_distance, 5)))
                    logger.info(f"Auto-calculated distance_km for milestone: {calculated_distance} km from GPS coordinates")
                else:
                    # Calculation failed or too close to start
                    logger.warning(f"Could not calculate distance_km from GPS coordinates for milestone")
        
        # If GPS coordinates are missing or invalid, try to calculate them
        if not has_valid_gps and distance_km and track:
            # Check if track has GeoJSON data
            if track.geojson_data:
                lat, lon = calculate_gps_from_distance(track.geojson_data, distance_km)
                if lat is not None and lon is not None:
                    # Automatically set GPS coordinates
                    cleaned_data['gps_latitude'] = Decimal(str(round(lat, 6)))
                    cleaned_data['gps_longitude'] = Decimal(str(round(lon, 6)))
                    logger.info(f"Auto-calculated GPS coordinates for milestone: lat={lat}, lon={lon} from distance_km={distance_km}")
                else:
                    # Calculation failed
                    raise forms.ValidationError({
                        'gps_latitude': _('GPS-Koordinaten konnten nicht automatisch berechnet werden. Bitte setzen Sie die Koordinaten manuell oder verwenden Sie die Inline-Ansicht mit Karten-Interaktion.'),
                        'gps_longitude': _('GPS-Koordinaten konnten nicht automatisch berechnet werden. Bitte setzen Sie die Koordinaten manuell oder verwenden Sie die Inline-Ansicht mit Karten-Interaktion.')
                    })
            else:
                # Track has no GeoJSON data
                raise forms.ValidationError({
                    'gps_latitude': _('Die Route hat keine GeoJSON-Daten. GPS-Koordinaten können nicht automatisch berechnet werden. Bitte setzen Sie die Koordinaten manuell oder verwenden Sie die Inline-Ansicht mit Karten-Interaktion.'),
                    'gps_longitude': _('Die Route hat keine GeoJSON-Daten. GPS-Koordinaten können nicht automatisch berechnet werden. Bitte setzen Sie die Koordinaten manuell oder verwenden Sie die Inline-Ansicht mit Karten-Interaktion.')
                })
        elif not has_valid_gps and not distance_km:
            # No GPS coordinates and no distance_km
            raise forms.ValidationError({
                'gps_latitude': _('GPS-Koordinaten oder KM-Marke müssen gesetzt sein. Wenn die KM-Marke gesetzt ist, werden die GPS-Koordinaten automatisch berechnet.'),
                'gps_longitude': _('GPS-Koordinaten oder KM-Marke müssen gesetzt sein. Wenn die KM-Marke gesetzt ist, werden die GPS-Koordinaten automatisch berechnet.')
            })
        elif not has_valid_gps and not track:
            # No GPS coordinates and no track
            raise forms.ValidationError({
                'gps_latitude': _('GPS-Koordinaten müssen gesetzt sein, wenn keine Route ausgewählt ist.'),
                'gps_longitude': _('GPS-Koordinaten müssen gesetzt sein, wenn keine Route ausgewählt ist.')
            })
        
        return cleaned_data

class WheelSizeWidget(forms.NumberInput):
    """Custom widget for wheel size selection with preset checkboxes."""
    
    def __init__(self, attrs=None):
        default_attrs = {'step': '1', 'min': '500', 'max': '3000'}
        if attrs:
            default_attrs.update(attrs)
        super().__init__(default_attrs)
    
    def render(self, name, value, attrs=None, renderer=None):
        """Render the widget with preset dropdown and manual input."""
        if renderer is None:
            renderer = forms.renderers.get_default_renderer()
        
        # Get widget ID first (needed for labels and JavaScript)
        widget_id = attrs.get('id', name) if attrs else name
        if not widget_id:
            widget_id = f"id_{name}"
        
        # Ensure attrs has the correct ID
        if attrs is None:
            attrs = {}
        if 'id' not in attrs:
            attrs['id'] = widget_id
        
        # Get the base HTML from parent (NumberInput)
        number_input_html = super().render(name, value, attrs, renderer)
        
        # Wheel size presets (inches -> mm)
        presets = [
            {'inches': 20, 'mm': 1590},
            {'inches': 24, 'mm': 1910},
            {'inches': 26, 'mm': 2075},
            {'inches': 28, 'mm': 2224},
            {'inches': 29, 'mm': 2300},
        ]
        
        # Determine which preset is selected (with 5mm tolerance)
        current_value = float(value) if value else 2075.0
        current_size_int = int(current_value + 0.5)
        selected_preset = None
        for preset in presets:
            if abs(current_size_int - preset['mm']) <= 5:
                selected_preset = preset
                break
        
        # Generate preset selection HTML (dropdown select)
        select_id = f"wheel_size_preset_{name}"
        selected_value = selected_preset['mm'] if selected_preset else ''
        
        # Sanitize name for use in JavaScript function name (replace special chars)
        # Django formsets use names like "form-0-wheel_size" which need to be cleaned
        import re
        js_function_name = re.sub(r'[^a-zA-Z0-9_]', '_', name)
        
        preset_html = '<div class="wheel-size-presets" style="margin-bottom: 10px;">'
        preset_html += '<label for="' + select_id + '" style="font-weight: bold; display: block; margin-bottom: 5px;">' + str(_("Radgröße (Standard):")) + '</label>'
        preset_html += '<select id="' + select_id + '" name="wheel_size_preset_' + name + '" onchange="updateWheelSizeFromPreset_' + js_function_name + '(); return false;" style="width: 100%; padding: 8px; margin-bottom: 10px; border: 1px solid #ddd; border-radius: 4px; box-sizing: border-box;">'
        preset_html += '<option value="">-- Manuelle Eingabe --</option>'
        
        for preset in presets:
            selected = 'selected' if selected_preset and selected_preset['inches'] == preset['inches'] else ''
            preset_html += f'<option value="{preset["mm"]}" {selected}>{preset["inches"]} Zoll ({preset["mm"]} mm)</option>'
        
        preset_html += '</select></div>'
        
        # Add label for manual input
        manual_label = f'<label for="{widget_id}" style="font-weight: bold; display: block; margin-bottom: 5px; margin-top: 10px;">{_("Radumfang (mm):")}</label>'
        
        # JavaScript to sync preset selection with number input
        # Use a more robust approach to find the number input field
        js_code = f'''
        <script>
        function updateWheelSizeFromPreset_{js_function_name}() {{
            var selectId = 'wheel_size_preset_{name}';
            var presetSelect = document.getElementById(selectId);
            if (!presetSelect) {{
                console.error('WheelSizeWidget: Could not find select element:', selectId);
                return;
            }}
            
            // Try multiple ways to find the number input
            var numberInput = null;
            
            // Method 1: Try by ID
            numberInput = document.getElementById('{widget_id}');
            
            // Method 2: Find by name attribute in the same container
            if (!numberInput) {{
                var container = presetSelect.closest('.form-row, .field-box, fieldset, .inline-group');
                if (container) {{
                    numberInput = container.querySelector('input[name*="{name}"][type="number"]');
                }}
            }}
            
            // Method 3: Find by name attribute anywhere
            if (!numberInput) {{
                numberInput = document.querySelector('input[name*="{name}"][type="number"]');
            }}
            
            // Method 4: Find the next number input after the select
            if (!numberInput) {{
                var nextInput = presetSelect.parentElement.nextElementSibling;
                while (nextInput && !numberInput) {{
                    numberInput = nextInput.querySelector('input[type="number"]');
                    nextInput = nextInput.nextElementSibling;
                }}
            }}
            
            if (!numberInput) {{
                console.error('WheelSizeWidget: Could not find number input for field:', '{name}');
                console.log('Tried ID:', '{widget_id}');
                console.log('Select element:', presetSelect);
                return;
            }}
            
            if (presetSelect.value) {{
                // Update the number input value immediately
                var oldValue = numberInput.value;
                numberInput.value = presetSelect.value;
                
                console.log('WheelSizeWidget: Updated value from', oldValue, 'to', presetSelect.value);
                
                // Visual feedback that value was updated
                numberInput.style.backgroundColor = '#d4edda';
                numberInput.style.transition = 'background-color 0.5s';
                setTimeout(function() {{
                    numberInput.style.backgroundColor = '';
                }}, 500);
                
                // Trigger events to ensure Django recognizes the change
                // Use jQuery if available (Django admin uses jQuery)
                if (typeof jQuery !== 'undefined') {{
                    jQuery(numberInput).val(presetSelect.value).trigger('input').trigger('change');
                }} else {{
                    // Fallback: native events
                    try {{
                        var inputEvent = new Event('input', {{ bubbles: true, cancelable: true }});
                        var changeEvent = new Event('change', {{ bubbles: true, cancelable: true }});
                        numberInput.dispatchEvent(inputEvent);
                        numberInput.dispatchEvent(changeEvent);
                    }} catch(e) {{
                        console.error('Error dispatching events:', e);
                    }}
                }}
                
                // Trigger focus/blur to ensure form field is marked as changed
                numberInput.focus();
                setTimeout(function() {{
                    numberInput.blur();
                }}, 50);
            }}
        }}
        
        function updatePresetFromManual_{js_function_name}() {{
            var numberInput = document.getElementById('{widget_id}');
            if (!numberInput) return;
            var manualValue = parseFloat(numberInput.value);
            if (isNaN(manualValue)) return;
            
            var manualValueInt = Math.round(manualValue);
            var presets = [
                {{value: '1590', mm: 1590}},
                {{value: '1910', mm: 1910}},
                {{value: '2075', mm: 2075}},
                {{value: '2224', mm: 2224}},
                {{value: '2300', mm: 2300}}
            ];
            
            var selectId = 'wheel_size_preset_{name}';
            var presetSelect = document.getElementById(selectId);
            if (!presetSelect) return;
            
            var matched = false;
            for (var i = 0; i < presets.length; i++) {{
                if (Math.abs(manualValueInt - presets[i].mm) <= 5) {{
                    presetSelect.value = presets[i].value;
                    matched = true;
                    break;
                }}
            }}
            
            if (!matched) {{
                presetSelect.value = '';
            }}
        }}
        
        // Initialize on page load
        (function() {{
            var numberInput = document.getElementById('{widget_id}');
            if (numberInput) {{
                // Listen to both input and change events
                numberInput.addEventListener('input', updatePresetFromManual_{js_function_name});
                numberInput.addEventListener('change', updatePresetFromManual_{js_function_name});
                // Initialize preset selection on page load
                updatePresetFromManual_{js_function_name}();
            }}
        }})();
        </script>
        '''
        
        return mark_safe(preset_html + manual_label + number_input_html + js_code)

class CollapsibleCheckboxSelectMultiple(forms.CheckboxSelectMultiple):
    """Collapsible checkbox widget for ManyToMany fields to save space in inline forms."""
    
    def __init__(self, attrs=None, collapse_by_default=True):
        super().__init__(attrs)
        self.collapse_by_default = collapse_by_default
    
    def render(self, name, value, attrs=None, renderer=None):
        """Render the widget with collapsible functionality."""
        if renderer is None:
            renderer = forms.renderers.get_default_renderer()
        
        # Get the base HTML from parent
        html = super().render(name, value, attrs, renderer)
        
        # Count selected items - value can be a list of IDs or a queryset
        if value is None:
            selected_count = 0
        elif hasattr(value, '__iter__') and not isinstance(value, str):
            selected_count = len(list(value))
        else:
            selected_count = 1 if value else 0
        
        display_text = f"{selected_count} Track(s) ausgewählt" if selected_count > 0 else "Keine Tracks ausgewählt"
        
        # Get widget ID
        widget_id = attrs.get('id', name) if attrs else name
        if not widget_id:
            widget_id = f"id_{name}"
        
        # Generate unique ID for this instance to avoid conflicts
        import uuid
        unique_id = str(uuid.uuid4())[:8]
        widget_id_full = f"{widget_id}_{unique_id}"
        
        collapsed_class = 'collapsed' if self.collapse_by_default else ''
        
        return mark_safe(f'''
        <div class="collapsible-checkbox-container {collapsed_class}" data-widget-id="{widget_id_full}">
            <div class="collapsible-checkbox-header" onclick="toggleCheckboxList_{unique_id}()">
                <span class="collapsible-checkbox-toggle">▼</span>
                <span class="collapsible-checkbox-label">{display_text}</span>
            </div>
            <div class="collapsible-checkbox-content" id="{widget_id_full}_content">
                {html}
            </div>
        </div>
        <script>
        function toggleCheckboxList_{unique_id}() {{
            const container = document.querySelector('[data-widget-id="{widget_id_full}"]');
            if (!container) return;
            const content = document.getElementById('{widget_id_full}_content');
            const toggle = container.querySelector('.collapsible-checkbox-toggle');
            
            if (container.classList.contains('collapsed')) {{
                container.classList.remove('collapsed');
                if (content) content.style.display = 'block';
                if (toggle) toggle.textContent = '▲';
            }} else {{
                container.classList.add('collapsed');
                if (content) content.style.display = 'none';
                if (toggle) toggle.textContent = '▼';
            }}
        }}
        // Update label when checkboxes change
        (function() {{
            const container = document.querySelector('[data-widget-id="{widget_id_full}"]');
            if (container) {{
                const updateLabel = function() {{
                    const checkboxes = container.querySelectorAll('input[type="checkbox"]');
                    const label = container.querySelector('.collapsible-checkbox-label');
                    const checked = container.querySelectorAll('input[type="checkbox"]:checked').length;
                    if (label) {{
                        label.textContent = checked > 0 ? checked + ' Track(s) ausgewählt' : 'Keine Tracks ausgewählt';
                    }}
                }};
                // Update on page load
                setTimeout(updateLabel, 100);
                // Update on checkbox change
                container.addEventListener('change', function(e) {{
                    if (e.target.type === 'checkbox') {{
                        updateLabel();
                    }}
                }});
            }}
        }})();
        </script>
        <style>
        .collapsible-checkbox-container {{
            border: 1px solid #ddd;
            border-radius: 4px;
            margin: 2px 0;
        }}
        .collapsible-checkbox-header {{
            background: #f8f9fa;
            padding: 6px 10px;
            cursor: pointer;
            display: flex;
            align-items: center;
            gap: 8px;
            user-select: none;
            font-size: 12px;
        }}
        .collapsible-checkbox-header:hover {{
            background: #e9ecef;
        }}
        .collapsible-checkbox-toggle {{
            font-size: 10px;
            color: #666;
            transition: transform 0.2s;
            width: 12px;
            display: inline-block;
        }}
        .collapsible-checkbox-label {{
            font-size: 12px;
            color: #333;
        }}
        .collapsible-checkbox-content {{
            padding: 8px;
            max-height: 150px;
            overflow-y: auto;
        }}
        .collapsible-checkbox-container.collapsed .collapsible-checkbox-content {{
            display: none;
        }}
        .collapsible-checkbox-content ul {{
            list-style: none;
            margin: 0;
            padding: 0;
        }}
        .collapsible-checkbox-content li {{
            margin: 3px 0;
        }}
        .collapsible-checkbox-content label {{
            display: flex;
            align-items: center;
            gap: 6px;
            cursor: pointer;
            font-size: 12px;
        }}
        </style>
        ''')

class TrackMapWidget(forms.Textarea):
    """Widget for TravelTracks (polyline display)"""
    def render(self, name, value, attrs=None, renderer=None):
        attrs.update({'readonly': 'readonly', 'style': 'width: 100%; height: 60px; font-family: monospace; font-size: 10px;'})
        input_html = super().render(name, value, attrs, renderer)
        return mark_safe(f'''
            <div id="track_map" style="height: 500px; width: 100%; border: 1px solid #ccc; margin-bottom: 10px; border-radius: 4px; z-index: 1;"></div>
            {input_html}
            <script>
                // Hide the track map when the MilestoneInline template is active (has milestone-map-admin)
                window.addEventListener('load', function() {{
                    setTimeout(function() {{
                        var milestoneMap = document.getElementById('milestone-map-admin');
                        var trackMapDiv = document.getElementById('track_map');

                        if (milestoneMap && trackMapDiv) {{
                            // MilestoneInline is active, hide the track map
                            trackMapDiv.style.display = 'none';
                        }}
                        if (trackMapDiv && !milestoneMap) {{
                            // No MilestoneInline, show the track map
                            trackMapDiv.style.display = 'block';
                            var map = L.map('track_map').setView([51.1657, 10.4515], 6);
                            L.tileLayer('https://{{s}}.tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png').addTo(map);
                            try {{
                                var dataStr = document.getElementById('id_geojson_data').value;
                                if (dataStr) {{
                                    var points = JSON.parse(dataStr);
                                    if (points.length > 0) {{
                                        var polyline = L.polyline(points, {{color: '#007bff', weight: 5}}).addTo(map);
                                        map.fitBounds(polyline.getBounds());
                                    }}
                                }}
                            }} catch(e) {{ console.error(e); }}
                            // InvalidateSize korrigiert Darstellungsfehler
                            setTimeout(function(){{ map.invalidateSize(); }}, 200);
                        }}
                    }}, 100);
                }});
            </script>
        ''')

# --- 3. SAFETY CONFIRMATION ---

CONFIRM_KM_JS = f"""
<script>
document.addEventListener('DOMContentLoaded', function() {{
    const kmFields = document.querySelectorAll('input[name="distance_total"], input[name="cumulative_mileage"]');
    const velosFields = document.querySelectorAll('input[name="velos_balance"]');
    const form = document.querySelector('form');
    if (form && (kmFields.length > 0 || velosFields.length > 0)) {{
        kmFields.forEach(f => {{ f.dataset.orig = f.value; }});
        velosFields.forEach(f => {{ f.dataset.orig = f.value; }});
        form.addEventListener('submit', function(e) {{
            let kmChanged = false;
            let velosChanged = false;
            kmFields.forEach(f => {{
                let cur = parseFloat(f.value) || 0;
                let ori = parseFloat(f.dataset.orig) || 0;
                if (Math.abs(cur - ori) > 0.0001) kmChanged = true;
            }});
            velosFields.forEach(f => {{
                let cur = parseInt(f.value, 10) || 0;
                let ori = parseInt(f.dataset.orig, 10) || 0;
                if (cur !== ori) velosChanged = true;
            }});
            let message = null;
            if (kmChanged && velosChanged) {{
                message = "{_('ACHTUNG: Kilometerstand und Velos-Guthaben manuell ändern?')}";
            }} else if (kmChanged) {{
                message = "{_('ACHTUNG: Kilometerstand manuell ändern?')}";
            }} else if (velosChanged) {{
                message = "{_('ACHTUNG: Velos-Guthaben manuell ändern?')}";
            }}
            if (message && !confirm(message)) {{
                e.preventDefault();
                document.querySelectorAll('.submit-row input').forEach(b => b.disabled = false);
            }}
        }});
    }}
}});
</script>
"""

# --- 4. BASE ADMIN & FORMS ---

class KMBaseForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in ['distance_total', 'cumulative_mileage']:
            if field in self.fields and self.initial.get(field) is not None:
                # Decimal fields are already precise, no rounding needed
                pass

class BaseAdmin(admin.ModelAdmin):
    form = KMBaseForm
    def render_change_form(self, request, context, *args, **kwargs):
        res = super().render_change_form(request, context, *args, **kwargs)
        res.render()
        res.content = res.content.replace(b'</form>', CONFIRM_KM_JS.encode('utf-8') + b'</form>')
        return res

# --- 5. ADMIN REGISTRATIONS ---

LEAFLET_ASSETS = {
    'css': {'all': ('https://unpkg.com/leaflet@1.9.4/dist/leaflet.css',)},
    'js': (
        'https://unpkg.com/leaflet@1.9.4/dist/leaflet.js',
        'https://cdn.jsdelivr.net/npm/leaflet-geometryutil@0.10.3/src/leaflet.geometryutil.min.js',
    )
}

class DeviceConfigurationForm(forms.ModelForm):
    """Form for DeviceConfiguration with custom wheel size widget."""

    mqtt_distance_enabled = forms.BooleanField(
        required=False,
        label=_("MQTT Distanz-Uplink"),
        help_text=_(
            "Wenn aktiv, sendet das Gerät Distanz per MQTT; Ack und Velos kommen "
            "ebenfalls per MQTT. Aus = HTTP wie bisher. Config, Heartbeat und "
            "Firmware bleiben HTTPS."
        ),
    )

    class Meta:
        model = DeviceConfiguration
        exclude = (
            'distance_uplink_transport',
            'velos_downlink_transport',
        )
        widgets = {
            'wheel_size': WheelSizeWidget(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        mqtt = DeviceConfiguration.TransportProtocol.MQTT
        if self.instance and getattr(self.instance, "distance_uplink_transport", None):
            self.fields["mqtt_distance_enabled"].initial = (
                self.instance.distance_uplink_transport == mqtt
            )

    def save(self, commit=True):
        instance = super().save(commit=False)
        mqtt = DeviceConfiguration.TransportProtocol.MQTT
        http = DeviceConfiguration.TransportProtocol.HTTP
        proto = mqtt if self.cleaned_data.get("mqtt_distance_enabled") else http
        instance.distance_uplink_transport = proto
        instance.velos_downlink_transport = proto
        if commit:
            instance.save()
        return instance

def _fieldsets_without_fields(fieldsets, exclude_names: set):
    """Remove named fields from admin fieldsets (for permission-gated readonly blocks)."""
    cleaned = []
    for title, options in fieldsets:
        opts = dict(options)
        fields = opts.get("fields")
        if fields:
            opts["fields"] = tuple(f for f in fields if f not in exclude_names)
        cleaned.append((title, opts))
    return cleaned


class DeviceConfigurationInline(admin.StackedInline):
    """Inline configuration for Device."""
    model = DeviceConfiguration
    form = DeviceConfigurationForm
    extra = 0
    max_num = 1
    can_delete = False
    exclude = (
        'distance_uplink_transport',
        'velos_downlink_transport',
    )
    fieldsets = (
        (_("API-Key-Verwaltung"), {
            'fields': ('api_key_status_display', 'device_specific_api_key', 'api_key_rotation_enabled', 'api_key_rotation_interval_days', 'api_key_last_rotated', 'generate_api_key_button', 'test_rotation_button'),
            'description': _("Gerätespezifischer API-Key für sichere Authentifizierung. Wenn kein gerätespezifischer Key gesetzt ist, wird automatisch der IoT Device Shared API Key verwendet (konfiguriert in Geräteverwaltungs-Einstellungen). Verwenden Sie 'API-Key generieren' für sofortige Erneuerung oder 'Rotation testen' um die automatische Rotation zu prüfen.")
        }),
        (_("Geräte-Identifikation"), {
            'fields': ('reported_device_name_display', 'default_id_tag'),
            'description': _("Der Gerätename wird vom Gerät gemeldet und ist schreibgeschützt. Der Standard-ID-Tag kann konfiguriert werden.")
        }),
        (_("Kommunikation"), {
            'fields': ('send_interval_seconds', 'server_url')
        }),
        (_("MQTT (Phase 5)"), {
            'fields': (
                'mqtt_distance_enabled',
                'game_realtime_enabled',
                'game_realtime_profile',
                'steering_invert',
                'oled_steering_chevrons_enabled',
                'mqtt_status_display',
            ),
            'description': _(
                "HTTP bleibt Standard für Config, Firmware und Heartbeat. "
                "MQTT Distanz-Uplink nutzt denselben Kanal für Ack und Velos. "
                "Spiel-Echtzeit (Motion) ist unabhängig."
            ),
        }),
        (_("FTMS (Smart-Trainer)"), {
            'fields': (
                'ftms_enabled',
                'ftms_profile',
                'ftms_default_target_power_w',
                'ftms_bound_ble_mac',
                'ftms_bound_ble_name',
                'ftms_ble_name_filter',
                'last_ftms_discovery',
                'save_ftms_profile_button',
            ),
            'description': _(
                "Kopplung erfolgt im Box-Konfigmenü (AP http://192.168.4.1 → FTMS scannen/koppeln). "
                "Gebundene MAC/Name kommen per Config-Report von der Box. "
                "Start-Leistung (W) gilt nach Boot/Config-Fetch. "
                "Deckel-Tasten L=GPIO27 / R=GPIO32."
            ),
        }),
        (_("WLAN-Einstellungen"), {
            'fields': ('wifi_ssid', 'wifi_password'),
            'classes': ('collapse',)
        }),
        (_("Config-WLAN-Einstellungen"), {
            'fields': ('ap_password',),
            'classes': ('collapse',),
            'description': _("Passwort für den Config-WLAN-Hotspot (MCC_XXXX). Minimum 8 Zeichen erforderlich (WPA2-Anforderung).")
        }),
        (_("Geräte-Verhalten"), {
            'fields': ('debug_mode', 'test_mode', 'test_distance_km', 'test_interval_seconds', 'deep_sleep_seconds', 'config_fetch_interval_seconds', 'request_config_comparison')
        }),
        (_("Hardware"), {
            'fields': ('wheel_size', 'paedagogischer_bonus', 'fkm_factor_preview')
        }),
        (_("Firmware"), {
            'fields': ('assigned_firmware', 'last_synced_at')
        }),
    )
    readonly_fields = (
        'last_synced_at',
        'api_key_status_display',
        'api_key_last_rotated',
        'generate_api_key_button',
        'test_rotation_button',
        'force_rotation_button',
        'reported_device_name_display',
        'fkm_factor_preview',
        'mqtt_status_display',
        'ftms_bound_ble_mac',
        'ftms_bound_ble_name',
        'last_ftms_discovery',
        'save_ftms_profile_button',
    )
    
    def fkm_factor_preview(self, obj):
        if obj and obj.wheel_size:
            factor = get_fkm_factor(int(obj.wheel_size), float(obj.paedagogischer_bonus or 0))
            return f"{factor:.3f}"
        return "—"
    fkm_factor_preview.short_description = _("FKM-Faktor (Vorschau)")
    
    def get_queryset(self, request):
        """Ensure existing configuration is always loaded."""
        qs = super().get_queryset(request)
        return qs.select_related('device', 'assigned_firmware')
    
    def get_extra(self, request, obj=None, **kwargs):
        """
        Return 0 extra forms - existing configuration will be shown automatically.
        For OneToOneField relationships, Django automatically shows the existing object
        even when extra=0, so we don't need to add empty forms.
        """
        return 0
    
    def get_formset(self, request, obj=None, **kwargs):
        """
        Ensure that existing configuration is always included in the formset.
        This is important for OneToOneField relationships to work correctly.
        """
        from django.forms import BaseInlineFormSet
        
        formset_class = super().get_formset(request, obj, **kwargs)
        
        class DeviceConfigurationFormSet(formset_class):
            def __init__(self, *args, **kwargs):
                """Initialize formset and ensure device is set on forms."""
                super().__init__(*args, **kwargs)
                # Ensure device is set on all form instances
                if obj:
                    for form in self.forms:
                        if form.instance and not form.instance.device_id:
                            form.instance.device = obj
                        # Also set device in cleaned_data if form has been processed
                        if hasattr(form, 'cleaned_data') and form.cleaned_data and 'device' not in form.cleaned_data:
                            form.cleaned_data['device'] = obj
            
            def clean(self):
                """Validate formset and ensure device is set on all forms."""
                cleaned_data = super().clean()
                
                # Ensure device is set on all forms
                if obj:
                    for form in self.forms:
                        if form.cleaned_data and 'device' not in form.cleaned_data:
                            form.cleaned_data['device'] = obj
                        if form.instance and not form.instance.device_id:
                            form.instance.device = obj
                
                return cleaned_data
            
            def save(self, commit=True):
                """Override save to ensure device is set and instances are saved properly."""
                # Get instances from parent save (commit=False to handle device assignment)
                instances = super().save(commit=False)
                
                # Ensure device is set on all instances
                for instance in instances:
                    if instance and not instance.device_id and obj:
                        instance.device = obj
                
                # Save instances if commit=True
                if commit:
                    self.save_m2m()
                    for instance in instances:
                        if instance:  # Only save if instance exists
                            instance.save()
                
                return instances
        
        return DeviceConfigurationFormSet
    
    def test_rotation_button(self, obj):
        """Display button to test API key rotation."""
        if obj and obj.pk:
            from django.utils.html import format_html
            from django.urls import reverse
            url = reverse('admin:iot_deviceconfiguration_test_rotation', args=[obj.pk])
            return format_html(
                '<a class="button" href="{}" onclick="return confirm(\'Möchten Sie die API-Key-Rotation jetzt testen? Dies prüft, ob die Rotation aktiviert ist und ob das Intervall erreicht wurde.\');">Rotation testen</a>',
                url
            )
        return _("Speichern Sie zuerst die Gerätekonfiguration, um die Rotation zu testen")
    test_rotation_button.short_description = _("Rotation testen")
    
    def force_rotation_button(self, obj):
        """Display button to force API key rotation immediately."""
        if obj and obj.pk:
            from django.utils.html import format_html
            from django.urls import reverse
            url = reverse('admin:iot_deviceconfiguration_force_rotation', args=[obj.pk])
            return format_html(
                '<a class="button" href="{}" onclick="return confirm(\'Möchten Sie die API-Key-Rotation jetzt ausführen? Ein neuer API-Key wird generiert und das Gerät holt ihn beim nächsten Config-Report ab. Der alte Key wird ungültig.\');">Rotation jetzt ausführen</a>',
                url
            )
        return _("Speichern Sie zuerst die Gerätekonfiguration, um die Rotation auszuführen")
    force_rotation_button.short_description = _("Rotation jetzt ausführen")
    
    def reported_device_name_display(self, obj):
        """Display device name as reported by the device (not from database)."""
        if obj:
            reported_name = obj.get_reported_device_name()
            if reported_name:
                return reported_name
            return _("Noch nicht vom Gerät gemeldet")
        return "-"
    reported_device_name_display.short_description = _("Gerätename (vom Gerät gemeldet)")

    def mqtt_status_display(self, obj):
        from iot.mqtt_admin_display import render_mqtt_status_display

        return render_mqtt_status_display(obj)

    mqtt_status_display.short_description = _("MQTT-Diagnose")

    def save_ftms_profile_button(self, obj):
        """Link to create/assign FtmsCapabilityProfile from last discovery."""
        if not obj or not obj.pk:
            return _("Zuerst speichern")
        if not obj.last_ftms_discovery:
            return _("Noch keine Discovery vom Gerät")
        url = reverse("admin:iot_deviceconfiguration_save_ftms_profile", args=[obj.pk])
        return format_html(
            '<a class="button" href="{}">{}</a>',
            url,
            _("Aus Discovery als Profil speichern"),
        )

    save_ftms_profile_button.short_description = _("FTMS-Profil")

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        if request.user.has_perm("iot.view_mqtt_diagnostics"):
            return fieldsets
        return _fieldsets_without_fields(fieldsets, {"mqtt_status_display"})
    
    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if not request.user.has_perm("iot.view_mqtt_diagnostics"):
            fields = [f for f in fields if f != "mqtt_status_display"]
        return fields
    
    def api_key_status_display(self, obj):
        """Display which API key is currently being used by this device."""
        if not obj:
            return "-"
        
        if obj.device_specific_api_key:
            return format_html(
                '<span style="color: green;">✓ {}</span><br>'
                '<small>{}</small>',
                _("Gerätespezifischer API-Key aktiv"),
                _("Das Gerät verwendet einen eindeutigen, gerätespezifischen API-Key.")
            )
        else:
            # Check if IoT Shared API Key is configured
            try:
                from iot.models import DeviceManagementSettings
                mgmt_settings = DeviceManagementSettings.get_settings()
                if mgmt_settings.iot_device_shared_api_key:
                    return format_html(
                        '<span style="color: orange;">⚠ {}</span><br>'
                        '<small>{}</small>',
                        _("IoT Device Shared API Key wird verwendet"),
                        _("Das Gerät verwendet den IoT Device Shared API Key (konfiguriert in Geräteverwaltungs-Einstellungen). Verwenden Sie \"API-Key generieren\", um einen gerätespezifischen Key zuzuweisen.")
                    )
                else:
                    return format_html(
                        '<span style="color: red;">✗ {}</span><br>'
                        '<small>{}</small>',
                        _("Kein API-Key konfiguriert"),
                        _("Weder ein gerätespezifischer Key noch ein IoT Device Shared API Key ist konfiguriert. Bitte konfigurieren Sie einen IoT Device Shared API Key in Geräteverwaltungs-Einstellungen oder generieren Sie einen gerätespezifischen Key.")
                    )
            except Exception:
                return format_html(
                    '<span style="color: orange;">⚠ {}</span><br>'
                    '<small>{}</small>',
                    _("IoT Device Shared API Key wird verwendet"),
                    _("Das Gerät verwendet den IoT Device Shared API Key (falls konfiguriert).")
                )
    api_key_status_display.short_description = _("API-Key-Status")
    
    def generate_api_key_button(self, obj):
        """Display button to generate API key."""
        if obj and obj.pk:
            from django.utils.html import format_html
            from django.urls import reverse
            url = reverse('admin:iot_deviceconfiguration_generate_api_key', args=[obj.pk])
            return format_html(
                '<a class="button" href="{}" onclick="return confirm(\'Are you sure you want to generate a new API key? The old key will be invalidated.\');">Generate New API Key</a>',
                url
            )
        return _("Speichern Sie zuerst die Gerätekonfiguration, um einen API-Key zu generieren")
    generate_api_key_button.short_description = _("API-Key-Aktionen")


class DeviceConfigurationReportInline(admin.TabularInline):
    """Inline reports for Device."""
    model = DeviceConfigurationReport
    extra = 0
    max_num = 10
    readonly_fields = ('created_at', 'has_differences')
    fields = ('created_at', 'has_differences')
    can_delete = True


# --- AUTH USER ADMIN (TOP-Gruppen display) ---
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

if admin.site.is_registered(User):
    admin.site.unregister(User)


@admin.register(User)
class MCCUserAdmin(RetryOnDbLockMixin, BaseUserAdmin):
    """User admin with assigned TOP groups (via api.Group.managers)."""

    list_display = BaseUserAdmin.list_display + ("managed_top_groups_display",)

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.prefetch_related("managed_groups")

    def get_readonly_fields(self, request, obj=None):
        readonly = list(super().get_readonly_fields(request, obj))
        if obj is not None and "managed_top_groups_display" not in readonly:
            readonly.append("managed_top_groups_display")
        return readonly

    def get_fieldsets(self, request, obj=None):
        fieldsets = list(super().get_fieldsets(request, obj))
        if obj is not None:
            fieldsets.append(
                (
                    _("TOP-Gruppen"),
                    {
                        "fields": ("managed_top_groups_display",),
                        "description": _(
                            "TOP-Gruppen, denen dieser Benutzer als Manager zugeordnet ist "
                            "(Zuweisung unter Gruppen → Manager)."
                        ),
                    },
                )
            )
        return fieldsets

    @admin.display(description=_("TOP-Gruppen"))
    def managed_top_groups_display(self, obj):
        if not obj or not obj.pk:
            return "—"
        tops = _managed_top_groups_for_user(obj)
        if not tops:
            return "—"
        if len(tops) == 1:
            top = tops[0]
            url = reverse("admin:api_group_change", args=[top.pk])
            return format_html('<a href="{}">{}</a>', url, top.name)
        return format_html_join(
            ", ",
            '<a href="{}">{}</a>',
            (
                (reverse("admin:api_group_change", args=[top.pk]), top.name)
                for top in tops
            ),
        )


# --- MCC CORE API & MODELS ADMIN REGISTRATIONS ---
# Order: 1. GroupType, 2. Group, 3. Cyclist, 4. TravelTrack, 5. Milestone, 6. Event, 7. CyclistDeviceCurrentMileage, 8. GroupTravelStatus, 9. TravelHistory, 10. EventHistory, 11. HourlyMetric

@admin.register(GroupType)
class GroupTypeAdmin(admin.ModelAdmin):
    list_display = ('name', 'description', 'is_active')
    list_editable = ('is_active',)
    search_fields = ('name', 'description')
    list_filter = ('is_active',)
    
    def has_module_permission(self, request):
        """Verstecke diese Admin-Klasse für Operatoren."""
        if request.user.is_superuser:
            return True
        return False

@admin.register(Group)
class GroupAdmin(RetryOnDbLockMixin, BaseAdmin):
    list_display = ('name', 'short_name', 'group_type', 'distance_total_display', 'parent_display', 'is_visible', 'color_preview', 'logo_preview')
    list_editable = ('is_visible', 'short_name')
    search_fields = ('name', 'short_name')
    readonly_fields = (
        'logo_preview',
        'color_preview',
        'admin_luanti_shop_sell_policy',
    )
    change_list_template = 'admin/api/group_change_list.html'
    inlines = [GroupMilestoneAchievementInline]
    filter_horizontal = ('managers',)  # Verwende FilteredSelectMultiple Widget für managers-Feld
    
    def get_urls(self):
        urls = super().get_urls()
        from django.urls import path
        from mgmt import admin_views
        custom_urls = [
            path('bulk-create-school/', self.admin_site.admin_view(admin_views.bulk_create_school), name='api_group_bulk_create_school'),
            path('bulk-create-school/preview/', self.admin_site.admin_view(admin_views.bulk_create_school_preview), name='api_group_bulk_create_school_preview'),
        ]
        return custom_urls + urls
    
    def has_module_permission(self, request):
        if request.user.is_superuser:
            return True
        return (
            request.user.has_perm('api.view_group')
            or request.user.has_perm('api.add_group')
            or request.user.has_perm('api.change_group')
            or request.user.has_perm('api.delete_group')
        )
    
    def changelist_view(self, request, extra_context=None):
        """Add bulk create button to changelist."""
        extra_context = extra_context or {}
        from django.urls import reverse
        extra_context['bulk_create_url'] = reverse('admin:api_group_bulk_create_school')
        return super().changelist_view(request, extra_context)
    fieldsets = (
        (_('Gruppeninformationen'), {
            'fields': ('group_type', 'name', 'short_name', 'parent', 'is_visible')
        }),
        (_('Darstellung'), {
            'fields': ('logo', 'logo_preview', 'color', 'color_preview'),
            'description': mark_safe(_('Verwenden Sie einen <a href="https://htmlcolorcodes.com/color-picker/" target="_blank">Farbwähler</a> '
                           'oder <a href="https://colorpicker.me/" target="_blank">Color Picker</a> '
                           'um den Hex-Code zu ermitteln.'))
        }),
        (_('Statistiken'), {
            'fields': (
                'distance_total',
                'velos_total',
                'velos_spendable',
                'refund_pool_velos',
                'mc_username',
                'luanti_username',
            ),
            'description': _(
                'Shop-Pfand-Pool gilt für Luanti-Wallets (TOP-Gruppe oder Leaf unter der TOP); '
                'wird über Luanti-Shop-Käufe, Verkäufe und Craft gebucht. '
                'System-Admins können den Wert hier manuell setzen (z. B. Korrektur/Reset).'
            ),
        }),
        (_('Luanti Shop'), {
            'fields': ('luanti_shop_sell_own_wallet_credit_only',),
            'description': _(
                'Nur TOP-Gruppen (ohne übergeordnete Gruppe): Kind-Gruppen dürfen '
                'dann im Luanti-Shop kein Kaufguthaben der TOP-Wallet mehr für Verkäufe nutzen.'
            ),
        }),
        (_('Verwaltung'), {
            'fields': ('managers', 'comments')
        }),
    )

    class Media:
        js = ("admin/js/cyclist_group_link.js",)
        css = {"all": ("admin/css/group_admin.css",)}

    can_view_related = False
    can_change_related = False
    can_add_related = False
    can_delete_related = False

    def get_queryset(self, request):
        """Filter groups based on operator permissions."""
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        # Nur Gruppen, die der Operator verwaltet (inkl. Untergruppen)
        managed_group_ids = get_operator_managed_group_ids(request.user)
        return qs.filter(id__in=managed_group_ids)
    
    def has_add_permission(self, request):
        """Operator kann Untergruppen hinzufügen."""
        return request.user.has_perm('api.add_group')
    
    def has_change_permission(self, request, obj=None):
        """Operator kann nur verwaltete Gruppen bearbeiten."""
        if obj is None:
            return request.user.has_perm('api.change_group')
        if request.user.is_superuser:
            return True
        managed_group_ids = get_operator_managed_group_ids(request.user)
        return obj.id in managed_group_ids
    
    def has_delete_permission(self, request, obj=None):
        """Operator kann nur Untergruppen löschen, nicht die TOP-Gruppe selbst."""
        if obj is None:
            return request.user.has_perm('api.delete_group')
        if request.user.is_superuser:
            return True
        managed_group_ids = get_operator_managed_group_ids(request.user)
        if obj.id not in managed_group_ids:
            return False
        # Prüfen, ob es die TOP-Gruppe ist (kein parent)
        if obj.parent is None:
            # Operator kann TOP-Gruppe nicht löschen
            return False
        return True

    def _group_top(self, obj: Group) -> Group | None:
        if obj is None or obj.pk is None:
            return None
        current = obj
        while current.parent_id is not None:
            parent = current.parent
            if parent is None:
                break
            current = parent
        return current

    @admin.display(description=_('Luanti Verkauf (Kind-Gruppe)'))
    def admin_luanti_shop_sell_policy(self, obj: Group) -> str:
        top = self._group_top(obj)
        if top is None:
            return _('—')
        if top.luanti_shop_sell_own_wallet_credit_only:
            return _('Nur eigenes Kaufguthaben (TOP-Pool gesperrt)')
        return _('TOP-Pool für Verkauf erlaubt (Standard)')

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        if obj is not None and obj.parent_id is not None:
            out = []
            for title, options in fieldsets:
                if title == _('Luanti Shop'):
                    options = {
                        **options,
                        'fields': ('admin_luanti_shop_sell_policy',),
                        'description': _(
                            'Verkaufsregel der zugehörigen TOP-Gruppe (hier nicht änderbar).'
                        ),
                    }
                out.append((title, options))
            return out
        return fieldsets
    
    def get_readonly_fields(self, request, obj=None):
        """managers-Feld ist für Operatoren readonly, damit sie keine Manager hinzufügen oder entfernen können."""
        readonly = list(self.readonly_fields)
        if not request.user.is_superuser:
            readonly.append('managers')
            readonly.append('refund_pool_velos')
        return readonly
    
    def formfield_for_manytomany(self, db_field, request, **kwargs):
        """Handle managers field: Für Superuser alle User anzeigen, bereits zugewiesene Manager inkludieren."""
        if db_field.name == 'managers':
            from django.contrib.auth.models import User
            
            # Hole das aktuelle Objekt - versuche verschiedene Methoden
            obj = getattr(self, '_obj', None)
            
            # Falls nicht verfügbar, versuche es aus der URL zu extrahieren
            if not obj and hasattr(request, 'resolver_match'):
                from django.urls import resolve
                try:
                    match = resolve(request.path)
                    if 'object_id' in match.kwargs:
                        obj_id = match.kwargs['object_id']
                        if obj_id and obj_id != 'add':
                            obj = Group.objects.filter(pk=obj_id).first()
                except Exception:
                    pass
            
            if request.user.is_superuser:
                # Superuser sieht alle User und kann Manager zuweisen/entfernen
                # Django Admin zeigt automatisch bereits zugewiesene Manager im FilteredSelectMultiple Widget an,
                # auch wenn sie nicht im Queryset sind. Daher reicht es, alle User anzuzeigen.
                kwargs['queryset'] = User.objects.all()
            else:
                # Für Operatoren: Das Feld ist readonly (siehe get_readonly_fields),
                # aber wir müssen trotzdem ein Queryset setzen, das bereits zugewiesene Manager enthält,
                # damit sie im Widget angezeigt werden können (auch wenn readonly)
                if obj and obj.pk:
                    # Nur bereits zugewiesene Manager anzeigen (für Anzeige, nicht zum Bearbeiten)
                    existing_manager_ids = list(obj.managers.values_list('id', flat=True))
                    if existing_manager_ids:
                        kwargs['queryset'] = User.objects.filter(id__in=existing_manager_ids)
                    else:
                        kwargs['queryset'] = User.objects.none()
                else:
                    # Für neue Objekte: Leeres Queryset (Operatoren können keine Manager setzen)
                    kwargs['queryset'] = User.objects.none()
        
        return super().formfield_for_manytomany(db_field, request, **kwargs)
    
    def change_view(self, request, object_id, form_url='', extra_context=None):
        """Override change_view to store object for formfield_for_manytomany."""
        # Hole das Objekt und speichere es für formfield_for_manytomany
        try:
            obj = self.get_object(request, object_id)
            self._obj = obj
        except Exception:
            self._obj = None
        
        return super().change_view(request, object_id, form_url, extra_context)
    
    def get_form(self, request, obj=None, **kwargs):
        """Override to use custom widget for short_name field and filter parent groups."""
        # Speichere obj für formfield_for_manytomany
        self._obj = obj
        
        form = super().get_form(request, obj, **kwargs)
        if 'short_name' in form.base_fields:
            form.base_fields['short_name'].widget = ShortNameWidget()
        
        # Filter parent groups for operators
        if not request.user.is_superuser and 'parent' in form.base_fields:
            managed_group_ids = get_operator_managed_group_ids(request.user)
            form.base_fields['parent'].queryset = Group.objects.filter(
                id__in=managed_group_ids
            )

        if "parent" in form.base_fields:
            parent_id = obj.parent_id if obj else None
            _mcc_attach_group_admin_nav_link(
                form.base_fields["parent"],
                parent_id,
                label=_("Übergeordnete Gruppe öffnen →"),
                link_id="mcc-nav-link-parent",
            )

        if "group_type" in form.base_fields:
            group_type_id = obj.group_type_id if obj else None
            _mcc_attach_admin_nav_link(
                form.base_fields["group_type"],
                group_type_id,
                label=_("Gruppentyp öffnen →"),
                link_id="mcc-nav-link-group-type",
                change_url_name="admin:api_grouptype_change",
            )
        
        # WICHTIG: managers-Feld wird nicht mehr hier gefiltert,
        # sondern in formfield_for_manytomany() gehandhabt
        
        return form

    def distance_total_display(self, obj):
        """Display distance_total with German format (comma decimal)."""
        if obj.distance_total is None:
            return format_km_de(0)
        return format_km_de(obj.distance_total)
    distance_total_display.short_description = _("Gesamtkilometer")
    distance_total_display.admin_order_field = 'distance_total'

    def parent_display(self, obj):
        """Display parent group name only, without group_type."""
        if obj.parent:
            return obj.parent.name
        return _("Keine")
    parent_display.short_description = _("Übergeordnete Gruppe")
    parent_display.admin_order_field = 'parent__name'

    def logo_preview(self, obj):
        """Generates an HTML preview for the group logo"""
        if obj.logo:
            return mark_safe(f'<img src="{obj.logo.url}" style="height:50px; border-radius:5px;"/>')
        return _("Kein Logo")
    logo_preview.short_description = _("Logo Vorschau")
    
    def color_preview(self, obj):
        """Generates a color preview for the group color"""
        if obj and obj.color and obj.color.strip():
            color_value = obj.color.strip()
            # Validate hex color format (basic check)
            if not color_value.startswith('#'):
                color_value = '#' + color_value
            return mark_safe(
                f'<div style="width: 60px; height: 40px; background-color: {color_value}; '
                f'border: 2px solid #333; border-radius: 4px; display: inline-block; vertical-align: middle;"></div> '
                f'<span style="margin-left: 10px; vertical-align: middle; font-weight: bold;">{color_value}</span>'
            )
        color_picker_links = (
            '<a href="https://htmlcolorcodes.com/color-picker/" target="_blank" style="margin-right: 10px;">'
            '🎨 HTML Color Codes</a> | '
            '<a href="https://colorpicker.me/" target="_blank" style="margin-right: 10px;">'
            '🎨 Color Picker</a> | '
            '<a href="https://coolors.co/" target="_blank">🎨 Coolors</a>'
        )
        return mark_safe(f'{_("Keine Farbe definiert")}<br><small style="margin-top: 5px; display: block;">{color_picker_links}</small>')
    color_preview.short_description = _("Farbvorschau")

class CyclistAdminForm(forms.ModelForm):
    """Custom form for Cyclist admin with single group selection."""
    
    # Replace ManyToMany groups field with single select
    group = forms.ModelChoiceField(
        queryset=Group.objects.filter(is_visible=True).order_by('name'),
        required=True,
        label=_("Gruppe"),
        help_text=_("Wählen Sie eine Gruppe aus. Ein Radler muss immer einer Gruppe zugeordnet werden. Ein Radler darf nur einer Gruppe zugeordnet werden.")
    )

    class Media:
        js = ("admin/js/cyclist_group_link.js",)
    
    class Meta:
        model = Cyclist
        exclude = ('groups',)  # Exclude groups field, we use 'group' instead
    
    def __init__(self, *args, **kwargs):
        # Extract request from kwargs if available (passed by admin)
        self.request = kwargs.pop('request', None)
        super().__init__(*args, **kwargs)
        
        # Remove the original groups ManyToMany field if it exists
        # This must be done after super().__init__() so the field is created first
        if 'groups' in self.fields:
            del self.fields['groups']
        
        # Filter groups for operators
        if self.request and not self.request.user.is_superuser and 'group' in self.fields:
            managed_group_ids = get_operator_managed_group_ids(self.request.user)
            self.fields['group'].queryset = Group.objects.filter(
                id__in=managed_group_ids,
                is_visible=True
            ).order_by('name')
        
        # Set initial value for group field if instance exists and has groups
        # This must be done after removing 'groups' field
        if self.instance and self.instance.pk:
            try:
                existing_groups = self.instance.groups.all()
                if existing_groups.exists():
                    # Use the first group if multiple exist
                    self.fields['group'].initial = existing_groups.first().id
            except Exception:
                # If instance is not yet saved, groups might not be accessible
                pass

        group_id = None
        if "group" in self.initial and self.initial.get("group"):
            group_id = self.initial.get("group")
        elif self.instance and self.instance.pk:
            first = self.instance.groups.first()
            if first:
                group_id = first.pk
        if "group" in self.fields:
            _mcc_attach_group_admin_nav_link(
                self.fields["group"],
                group_id,
                label=_("Gruppe öffnen →"),
                link_id="mcc-nav-link-cyclist-group",
            )
        
    def clean(self):
        """Validate cyclist data."""
        cleaned_data = super().clean()
        
        # WICHTIG: Stelle sicher, dass immer eine Gruppe ausgewählt wird
        group = cleaned_data.get('group')
        if not group:
            raise forms.ValidationError({
                'group': _("Eine Gruppe muss ausgewählt werden. Ein Radler muss immer einer Gruppe zugeordnet werden.")
            })

        from api.velos import is_true_leaf_group
        if not is_true_leaf_group(group):
            raise forms.ValidationError({
                'group': _("Der Radler muss einer Leaf-Gruppe zugeordnet werden (Gruppe ohne Untergruppen).")
            })
        
        return cleaned_data
    
    def save(self, commit=True):
        """Override save to handle single group assignment."""
        instance = super().save(commit=commit)
        # Group assignment will be handled in save_related
        return instance


@admin.register(Cyclist)
class CyclistAdmin(RetryOnDbLockMixin, BaseAdmin):
    form = CyclistAdminForm
    can_view_related = False
    can_change_related = False
    can_add_related = False
    can_delete_related = False
    list_display = (
        'user_id', 'id_tag', 'groups_display', 'velos_balance_display',
        'distance_total_display', 'last_active', 'is_visible', 'is_km_collection_enabled',
        'is_arena_sim_allowed', 'avatar_preview',
    )
    list_editable = ('is_visible', 'is_km_collection_enabled', 'is_arena_sim_allowed')
    search_fields = ('user_id', 'id_tag')
    readonly_fields = ('avatar_preview',)
    list_filter = (
        ('groups', OperatorManagedGroupFieldListFilter),
        'is_visible', 'is_km_collection_enabled', 'is_arena_sim_allowed', 'last_active',
    )
    actions = ['redeem_velos_action']

    class Media:
        css = {
            "all": ("admin/css/group_admin.css",),
        }
        js = ("admin/js/cyclist_group_link.js",)

    def has_module_permission(self, request):
        if request.user.is_superuser:
            return True
        return (
            request.user.has_perm('api.view_cyclist')
            or request.user.has_perm('api.add_cyclist')
            or request.user.has_perm('api.change_cyclist')
            or request.user.has_perm('api.delete_cyclist')
        )

    def get_fields(self, request, obj=None):
        fields = list(super().get_fields(request, obj))
        if request.user.is_superuser:
            if 'is_operator_tag' not in fields:
                fields.append('is_operator_tag')
        else:
            fields = [f for f in fields if f != 'is_operator_tag']
        return fields
    
    def get_queryset(self, request):
        """Filter cyclists based on operator permissions."""
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        # Nur Radler, die zu verwalteten Gruppen gehören
        managed_group_ids = get_operator_managed_group_ids(request.user)
        return qs.filter(groups__id__in=managed_group_ids).distinct()
    
    def has_add_permission(self, request):
        """Operator kann Radler hinzufügen."""
        return request.user.has_perm('api.add_cyclist')
    
    def has_change_permission(self, request, obj=None):
        """Operator kann nur Radler aus verwalteten Gruppen bearbeiten."""
        if obj is None:
            return request.user.has_perm('api.change_cyclist')
        if request.user.is_superuser:
            return True
        managed_group_ids = get_operator_managed_group_ids(request.user)
        return obj.groups.filter(id__in=managed_group_ids).exists()
    
    def has_delete_permission(self, request, obj=None):
        """Operator kann nur Radler aus verwalteten Gruppen löschen."""
        if obj is None:
            return request.user.has_perm('api.delete_cyclist')
        if request.user.is_superuser:
            return True
        managed_group_ids = get_operator_managed_group_ids(request.user)
        return obj.groups.filter(id__in=managed_group_ids).exists()
    
    def get_form(self, request, obj=None, **kwargs):
        """Override get_form to pass request to form."""
        # Get the form class from super() first (without request in kwargs)
        form_class = super().get_form(request, obj, **kwargs)
        # Now wrap the form class to pass request to __init__
        original_init = form_class.__init__
        def __init__(self, *args, **form_kwargs):
            form_kwargs['request'] = request
            return original_init(self, *args, **form_kwargs)
        form_class.__init__ = __init__
        return form_class
    

    def groups_display(self, obj):
        """Display groups as comma-separated list."""
        groups = obj.groups.all().order_by('name')
        if groups:
            return ', '.join([group.name for group in groups])
        return _("Keine Gruppen")
    groups_display.short_description = _("Gruppen")
    groups_display.admin_order_field = 'groups__name'

    def distance_total_display(self, obj):
        """Display distance_total with German format (comma decimal)."""
        if obj.distance_total is None:
            return format_km_de(0)
        return format_km_de(obj.distance_total)
    distance_total_display.short_description = _("Gesamtkilometer")
    distance_total_display.admin_order_field = 'distance_total'

    def velos_balance_display(self, obj):
        return f"{format_velos_de(obj.velos_balance)} Velos"
    velos_balance_display.short_description = _("Velos-Guthaben")
    velos_balance_display.admin_order_field = 'velos_balance'

    @admin.action(description=_("Velos einlösen (100 %%, Session beenden)"))
    def redeem_velos_action(self, request, queryset):
        from api.services.velos_redemption import redeem_cyclist_velos
        from django.contrib import messages

        redeemed_count = 0
        for cyclist in queryset:
            result = redeem_cyclist_velos(cyclist, redeemed_by=request.user)
            if result.success:
                redeemed_count += 1
                self.message_user(
                    request,
                    f"{cyclist.user_id}: {result.message}",
                    level=messages.SUCCESS,
                )
            else:
                self.message_user(
                    request,
                    f"{cyclist.user_id}: {result.message}",
                    level=messages.WARNING,
                )
        if redeemed_count:
            self.message_user(
                request,
                _("%(count)s Radler erfolgreich eingelöst.") % {'count': redeemed_count},
                level=messages.SUCCESS,
            )

    def avatar_preview(self, obj):
        """Generates an HTML preview for the cyclist avatar"""
        if obj.avatar:
            return mark_safe(f'<img src="{obj.avatar.url}" style="height:50px; border-radius:50%;"/>')
        return _("Kein Avatar")
    avatar_preview.short_description = _("Avatar Vorschau")
    
    def save_related(self, request, form, formsets, change):
        """Override save_related to handle single group assignment."""
        # Get the selected group from the form
        # Bei Bulk-Edits (z.B. über list_editable) ist 'group' möglicherweise nicht im cleaned_data
        # In diesem Fall die bestehenden Gruppen beibehalten
        if hasattr(form, 'cleaned_data') and 'group' in form.cleaned_data:
            selected_group = form.cleaned_data.get('group')
            
            # WICHTIG: Stelle sicher, dass immer eine Gruppe zugewiesen wird
            if not selected_group:
                # Falls keine Gruppe ausgewählt wurde (sollte durch clean() verhindert werden),
                # aber als Fallback: Fehler werfen
                from django.core.exceptions import ValidationError
                raise ValidationError(_("Eine Gruppe muss ausgewählt werden. Ein Radler muss immer einer Gruppe zugeordnet werden."))
            
            # Clear existing groups and add the selected group
            form.instance.groups.clear()
            form.instance.groups.add(selected_group)
        else:
            # Bei Bulk-Edits: Stelle sicher, dass mindestens eine Gruppe vorhanden ist
            # Wenn keine Gruppe vorhanden ist, Fehler werfen
            if not form.instance.groups.exists():
                from django.core.exceptions import ValidationError
                raise ValidationError(_("Eine Gruppe muss ausgewählt werden. Ein Radler muss immer einer Gruppe zugeordnet werden."))
            # Ansonsten bestehende Gruppen beibehalten (nichts tun)
        
        # Call parent save_related (though there are no other related objects to save)
        super().save_related(request, form, formsets, change)

@admin.register(CyclistVelosRedemption)
class CyclistVelosRedemptionAdmin(BaseAdmin):
    list_display = ('redeemed_at', 'cyclist', 'leaf_group', 'velos_redeemed', 'external_currency', 'redeemed_by')
    list_filter = (
        'redeemed_at',
        ('leaf_group', OperatorManagedGroupFieldListFilter),
        'external_currency',
    )
    search_fields = ('cyclist__user_id', 'cyclist__id_tag', 'note')
    readonly_fields = (
        'cyclist', 'leaf_group', 'velos_redeemed', 'redeemed_at', 'redeemed_by', 'note', 'external_currency',
    )

    def get_queryset(self, request):
        """Filter redemptions based on operator permissions."""
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        managed_group_ids = get_operator_managed_group_ids(request.user)
        return qs.filter(leaf_group_id__in=managed_group_ids)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser

@admin.register(CyclistDeviceCurrentMileage)
class CyclistDeviceCurrentMileageAdmin(BaseAdmin):
    list_display = (
        'cyclist_link',
        'leaf_group_display',
        'top_group_display',
        'device_link',
        'cumulative_mileage_display',
        'session_velos_display',
    )
    list_display_links = ('cumulative_mileage_display',)
    readonly_fields = (
        'cyclist_admin_link',
        'device',
        'cumulative_mileage',
        'start_time',
        'last_activity',
    )
    fields = (
        'cyclist_admin_link',
        'device',
        'cumulative_mileage',
        'start_time',
        'last_activity',
    )
    
    def has_module_permission(self, request):
        """Verstecke diese Admin-Klasse für Operatoren."""
        if request.user.is_superuser:
            return True
        return False
    
    def get_queryset(self, request):
        """Optimize queryset with select_related and prefetch_related to avoid N+1 queries."""
        from django.db.models import Subquery, OuterRef, CharField, Value
        from django.db.models.functions import Coalesce
        
        qs = super().get_queryset(request)
        qs = qs.select_related('cyclist', 'device', 'device__configuration').prefetch_related(
            'cyclist__groups__parent',
            'cyclist__groups__children',
        )
        
        # Annotate with first group name for sorting
        # This allows sorting by the first group's name (as a proxy for top group sorting)
        first_group = Group.objects.filter(
            members=OuterRef('cyclist'),
            is_visible=True
        ).order_by('name').values('name')[:1]
        
        qs = qs.annotate(
            first_group_name=Coalesce(
                Subquery(first_group),
                Value(''),
                output_field=CharField()
            )
        )
        
        return qs

    def cumulative_mileage_display(self, obj):
        """Display cumulative_mileage with German format (comma decimal)."""
        if obj.cumulative_mileage is None:
            return format_km_de(0)
        return format_km_de(obj.cumulative_mileage)
    cumulative_mileage_display.short_description = _("Kumulative Kilometer")
    cumulative_mileage_display.admin_order_field = 'cumulative_mileage'

    def session_velos_display(self, obj):
        """Display session Velos using the device wheel factor."""
        if not obj.device or obj.cumulative_mileage is None:
            return f"{format_velos_de(0)} Velos"
        velos = calculate_session_velos(obj.cumulative_mileage, obj.device)
        return f"{format_velos_de(velos)} Velos"
    session_velos_display.short_description = _("Velos")

    def cyclist_link(self, obj):
        """Link to the cyclist definition in admin."""
        if not obj or not obj.cyclist:
            return "-"
        url = reverse('admin:api_cyclist_change', args=[obj.cyclist.pk])
        return format_html('<a href="{}">{}</a>', url, obj.cyclist)
    cyclist_link.short_description = _("Radler")
    cyclist_link.admin_order_field = 'cyclist__user_id'

    def cyclist_admin_link(self, obj):
        """Read-only link to cyclist on the session detail page."""
        if not obj or not obj.cyclist:
            return "-"
        url = reverse('admin:api_cyclist_change', args=[obj.cyclist.pk])
        return format_html('<a href="{}">{}</a>', url, obj.cyclist)
    cyclist_admin_link.short_description = _("Radler")

    def device_link(self, obj):
        """Link to the device change page in admin."""
        if not obj or not obj.device:
            return "-"
        url = reverse('admin:iot_device_change', args=[obj.device.pk])
        return format_html('<a href="{}">{}</a>', url, obj.device)
    device_link.short_description = _("Gerät")
    device_link.admin_order_field = 'device__name'

    def leaf_group_display(self, obj):
        """Leaf group for Velos ledger (single true leaf assignment)."""
        if not obj or not obj.cyclist:
            return "-"
        leaf = get_cyclist_leaf_group(obj.cyclist)
        if not leaf:
            return "-"
        url = reverse('admin:api_group_change', args=[leaf.pk])
        return format_html('<a href="{}">{}</a>', url, leaf.name)

    leaf_group_display.short_description = _("Leaf-Gruppe")

    def top_group_display(self, obj):
        """Display the top parent group of the cyclist with admin link."""
        if not obj or not obj.cyclist:
            return "-"
        
        # Get all groups for this cyclist (already prefetched)
        groups = obj.cyclist.groups.filter(is_visible=True)
        if not groups.exists():
            return "-"
        
        top_groups = {}
        for group in groups:
            top_group = _get_top_parent_group(group)
            if top_group:
                top_groups[top_group.pk] = top_group
        
        if not top_groups:
            return "-"
        
        sorted_top_groups = sorted(top_groups.values(), key=lambda g: g.name)
        if len(sorted_top_groups) == 1:
            top_group = sorted_top_groups[0]
            url = reverse('admin:api_group_change', args=[top_group.pk])
            return format_html('<a href="{}">{}</a>', url, top_group.name)
        
        return format_html_join(
            ', ',
            '<a href="{}">{}</a>',
            (
                (reverse('admin:api_group_change', args=[top_group.pk]), top_group.name)
                for top_group in sorted_top_groups
            ),
        )
    top_group_display.short_description = _("TOP Gruppe")
    top_group_display.admin_order_field = 'first_group_name'

class GroupEventStatusInline(admin.TabularInline):
    """Displays all groups participating in this event"""
    model = GroupEventStatus
    fk_name = 'event'
    extra = 1
    can_delete = True  # Allow deletion of group entries
    verbose_name = _("Teilnehmende Gruppe")
    verbose_name_plural = _("Teilnehmende Gruppen")
    fields = ('group', 'current_velos_display', 'best_leaf_group_display', 'best_leaf_group_goal_reached_at_display')
    readonly_fields = ('current_velos_display', 'best_leaf_group_display', 'best_leaf_group_goal_reached_at_display')
    # Exclude fields that are not shown but have defaults - they will be set automatically
    exclude = ('current_velos', 'start_velos_offset')
    template = 'admin/eventboard/groupeventstatus_inline.html'

    can_view_related = False
    can_change_related = False
    can_add_related = False
    can_delete_related = False

    class Media:
        css = {"all": ("admin/css/group_admin.css",)}
        js = ("admin/js/cyclist_group_link.js",)

    def has_view_permission(self, request, obj=None):
        """Operator kann Gruppen-Event-Status anzeigen, wenn das Event bearbeitet werden kann."""
        if request.user.is_superuser:
            return True
        if obj is None:
            return request.user.has_perm('eventboard.view_groupeventstatus')
        # obj kann ein GroupEventStatus (Inline-Objekt) oder Event (Parent-Objekt) sein
        from eventboard.models import GroupEventStatus
        if isinstance(obj, GroupEventStatus):
            # Für GroupEventStatus-Einträge: Immer True zurückgeben, wenn das Event bearbeitet werden kann
            # Die Berechtigungen werden in has_change_permission() und has_delete_permission() geprüft
            # Dies stellt sicher, dass alle Einträge angezeigt werden, auch wenn sie nicht zu verwalteten Gruppen gehören
            return True
        # Wenn es ein Event ist, erlaube Anzeige
        return True
    
    def has_add_permission(self, request, obj=None):
        """Operator kann Gruppen zu Events hinzufügen, wenn das Event bearbeitet werden kann."""
        if request.user.is_superuser:
            return True
        if obj is None:
            return request.user.has_perm('eventboard.add_groupeventstatus')
        # Prüfe, ob der Operator das Event bearbeiten kann
        managed_group_ids = get_operator_managed_group_ids(request.user)
        # Erlaube Hinzufügen, wenn:
        # 1. Event hat noch keine Gruppen (neue Events) ODER
        # 2. Event hat Gruppen aus verwalteten Gruppen
        if not obj.group_statuses.exists():
            return True  # Neue Events ohne Gruppen können bearbeitet werden
        return obj.group_statuses.filter(group__id__in=managed_group_ids).exists()
        return obj.group_statuses.filter(group__id__in=managed_group_ids).exists()
    
    def has_change_permission(self, request, obj=None):
        """Operator kann Gruppen-Event-Status bearbeiten, wenn die Gruppe zu verwalteten Gruppen gehört."""
        if request.user.is_superuser:
            return True
        if obj is None:
            return request.user.has_perm('eventboard.change_groupeventstatus')
        # obj kann ein GroupEventStatus (Inline-Objekt) oder Event (Parent-Objekt) sein
        from eventboard.models import GroupEventStatus
        if isinstance(obj, GroupEventStatus):
            # Wenn es ein GroupEventStatus ist, prüfe die Gruppe
            managed_group_ids = get_operator_managed_group_ids(request.user)
            return obj.group.id in managed_group_ids
        # Wenn es ein Event ist, erlaube Bearbeitung (die Berechtigung wird pro Eintrag geprüft)
        return True
    
    def has_delete_permission(self, request, obj=None):
        """Operator kann Gruppen-Event-Status löschen, wenn die Gruppe zu verwalteten Gruppen gehört."""
        if request.user.is_superuser:
            return True
        if obj is None:
            return request.user.has_perm('eventboard.delete_groupeventstatus')
        # obj kann ein GroupEventStatus (Inline-Objekt) oder Event (Parent-Objekt) sein
        from eventboard.models import GroupEventStatus
        if isinstance(obj, GroupEventStatus):
            # Wenn es ein GroupEventStatus ist, prüfe die Gruppe
            managed_group_ids = get_operator_managed_group_ids(request.user)
            return obj.group.id in managed_group_ids
        # Wenn es ein Event ist, erlaube Löschen (die Berechtigung wird pro Eintrag geprüft)
        return True
    
    def get_queryset(self, request):
        """Filter GroupEventStatus entries based on operator permissions."""
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs.select_related('group', 'event', 'best_leaf_group')
        # WICHTIG: Django Admin filtert automatisch nach dem Parent-Objekt (Event)
        # Für Operatoren: Zeige alle Einträge für das Event an
        # Die Berechtigungen werden pro Eintrag in has_change_permission() und has_delete_permission() geprüft
        # Dies stellt sicher, dass neu hinzugefügte Gruppen sofort angezeigt werden
        return qs.select_related('group', 'event', 'best_leaf_group')
    
    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        """Filter groups to only show managed groups for operators and customize display."""
        if db_field.name == 'group':
            if not request.user.is_superuser:
                managed_group_ids = get_operator_managed_group_ids(request.user)
                queryset = Group.objects.filter(
                    id__in=managed_group_ids,
                    is_visible=True
                ).order_by('name')
            else:
                queryset = Group.objects.filter(
                    is_visible=True
                ).order_by('name')
            
            kwargs['queryset'] = queryset
            
            # Get the form field from super()
            field = super().formfield_for_foreignkey(db_field, request, **kwargs)
            
            # Override label_from_instance to show group name and type
            def label_from_instance(obj):
                """Return group name with type."""
                return f"{obj.name} ({obj.group_type})"
            
            field.label_from_instance = label_from_instance
            _mcc_attach_group_admin_nav_link(
                field,
                None,
                label=_("Gruppe öffnen →"),
                link_id="mcc-nav-link-ges-empty",
            )
            return field
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def get_formset(self, request, obj=None, **kwargs):
        """Customize formset to filter available groups for selection."""
        formset = super().get_formset(request, obj, **kwargs)
        
        # Get managed groups for operators
        if not request.user.is_superuser:
            managed_group_ids = get_operator_managed_group_ids(request.user)
        else:
            managed_group_ids = None
        
        class GroupEventStatusFormSet(formset):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                # Import Group am Anfang, damit es im gesamten Scope verfügbar ist
                from django.db.models import Q
                from eventboard.models import GroupEventStatus
                
                # Store managed_group_ids from outer scope in a local variable to avoid closure issues
                formset_managed_group_ids = managed_group_ids
                
                # WICHTIG: Binde bestehende Instanzen an Formulare, wenn instance.pk None ist
                # Dies ist notwendig, wenn Django die Instanzen nicht automatisch bindet
                if obj and obj.pk and hasattr(self, 'data') and self.data:
                    for form in self.forms:
                        if form.instance and not form.instance.pk:
                            # Versuche, die bestehende Instanz anhand von group und event zu finden
                            group_id = form.data.get(form.add_prefix('group'), '') if hasattr(form, 'data') else None
                            if group_id:
                                try:
                                    existing_instance = GroupEventStatus.objects.get(
                                        event=obj,
                                        group_id=group_id
                                    )
                                    # Binde die bestehende Instanz an das Formular
                                    form.instance = existing_instance
                                    # Setze auch das id-Feld im Formular, damit Django es erkennt
                                    id_key = form.add_prefix('id')
                                    if hasattr(self.data, '_mutable'):
                                        self.data._mutable = True
                                    self.data[id_key] = existing_instance.pk
                                    logger.debug(f"[GroupEventStatusFormSet.__init__] Bound existing instance pk={existing_instance.pk} to form {form.prefix}")
                                except GroupEventStatus.DoesNotExist:
                                    logger.debug(f"[GroupEventStatusFormSet.__init__] No existing instance found for group_id={group_id}, event_id={obj.pk}")
                                except (ValueError, TypeError):
                                    # group_id ist möglicherweise kein gültiger Integer
                                    logger.debug(f"[GroupEventStatusFormSet.__init__] Invalid group_id={group_id}")
                
                # Saved rows keep a required group so they can be changed.
                # The empty extra row stays optional; removal uses the delete checkbox.
                for form in self.forms:
                    if 'group' in form.fields:
                        form.fields['group'].required = bool(
                            form.instance and form.instance.pk
                        )

                if obj and obj.pk:
                    existing_group_ids = obj.group_statuses.values_list('group_id', flat=True)
                    available_groups = Group.objects.exclude(
                        id__in=existing_group_ids
                    ).filter(
                        is_visible=True
                    )
                    if formset_managed_group_ids is not None:
                        available_groups = available_groups.filter(id__in=formset_managed_group_ids)
                elif formset_managed_group_ids is not None:
                    available_groups = Group.objects.filter(
                        id__in=formset_managed_group_ids,
                        is_visible=True,
                    )
                else:
                    available_groups = Group.objects.filter(is_visible=True)

                available_groups = available_groups.order_by('name')

                def group_label(group):
                    return f"{group.name} ({group.group_type})"

                for form_index, form in enumerate(self.forms):
                    if "group" not in form.fields:
                        continue
                    group_id = None
                    queryset = available_groups
                    if form.instance and form.instance.pk and form.instance.group_id:
                        group_id = form.instance.group_id
                        # Keep the assigned group selectable together with groups
                        # that are not on this event yet.
                        queryset = (
                            available_groups | Group.objects.filter(pk=group_id)
                        ).distinct().order_by('name')
                        form.fields['group'].required = True
                    form.fields['group'].queryset = queryset
                    form.fields['group'].label_from_instance = group_label
                    prefix = form.prefix or f"row-{form_index}"
                    safe_id = prefix.replace("-", "_")
                    _mcc_attach_group_admin_nav_link(
                        form.fields["group"],
                        group_id,
                        label=_("Gruppe öffnen →"),
                        link_id=f"mcc-nav-link-ges-{safe_id}",
                    )
            
            def clean(self):
                """Validate formset and handle empty forms and excluded fields."""
                cleaned_data = super().clean()
                
                logger.debug(f"[GroupEventStatusFormSet.clean] Starting clean - {len(self.forms)} forms")
                
                # WICHTIG: Binde bestehende Instanzen, wenn sie noch nicht gebunden sind
                # Dies muss vor der Validierung passieren
                if obj and obj.pk:
                    from eventboard.models import GroupEventStatus
                    for i, form in enumerate(self.forms):
                        if form.instance and not form.instance.pk and form.cleaned_data:
                            group = form.cleaned_data.get('group')
                            if group:
                                try:
                                    existing_instance = GroupEventStatus.objects.get(
                                        event=obj,
                                        group=group
                                    )
                                    form.instance = existing_instance
                                    # Setze id in cleaned_data, damit Django es erkennt
                                    form.cleaned_data['id'] = existing_instance.pk
                                    logger.debug(f"[GroupEventStatusFormSet.clean] Bound existing instance pk={existing_instance.pk} to form {i} in clean()")
                                except GroupEventStatus.DoesNotExist:
                                    logger.debug(f"[GroupEventStatusFormSet.clean] No existing instance found for form {i}, group={group}")
                                except GroupEventStatus.MultipleObjectsReturned:
                                    # Sollte nicht passieren, aber falls doch, nimm den ersten
                                    existing_instance = GroupEventStatus.objects.filter(
                                        event=obj,
                                        group=group
                                    ).first()
                                    if existing_instance:
                                        form.instance = existing_instance
                                        form.cleaned_data['id'] = existing_instance.pk
                                        logger.debug(f"[GroupEventStatusFormSet.clean] Bound first existing instance pk={existing_instance.pk} to form {i} (multiple found)")
                
                for i, form in enumerate(self.forms):
                    logger.debug(f"[GroupEventStatusFormSet.clean] Form {i}: instance.pk={form.instance.pk if form.instance else None}, errors={form.errors}, cleaned_data={form.cleaned_data}")
                    
                    # Entferne unique_together Fehler für bestehende Einträge
                    if form.instance and form.instance.pk and form.errors:
                        # Entferne unique_together Fehler, wenn es ein bestehender Eintrag ist
                        if '__all__' in form.errors:
                            # Prüfe, ob es ein unique_together Fehler ist
                            all_errors = form.errors['__all__']
                            form.errors['__all__'] = [
                                error for error in all_errors
                                if 'existiert bereits' not in str(error) or 'unique' not in str(error).lower()
                            ]
                            # Wenn keine Fehler mehr übrig sind, entferne den Key
                            if not form.errors['__all__']:
                                del form.errors['__all__']
                    
                    # Entferne id-Fehler für bestehende Einträge, wenn id gesetzt ist
                    if form.instance and form.instance.pk and 'id' in form.errors:
                        # Setze id in cleaned_data, wenn es fehlt
                        if form.cleaned_data and 'id' not in form.cleaned_data:
                            form.cleaned_data['id'] = form.instance.pk
                        form.errors.pop('id', None)
                        logger.debug(f"[GroupEventStatusFormSet.clean] Removed id error for form {i}, set id={form.instance.pk}")
                    
                    posted_id = ''
                    group_value = None
                    delete_value = False
                    if hasattr(form, 'data') and hasattr(form, 'add_prefix'):
                        posted_id = form.data.get(form.add_prefix('id'), '') or ''
                        group_value = form.data.get(form.add_prefix('group'), '')
                        delete_value = form.data.get(form.add_prefix('DELETE'), False)
                    is_existing = bool((form.instance and form.instance.pk) or posted_id)

                    # Ignore the empty extra row. Never drop a saved row just
                    # because the group value is missing from the POST body.
                    if form.errors and not group_value and not delete_value and not is_existing:
                        logger.debug(f"[GroupEventStatusFormSet.clean] Form {i} is empty - marking for deletion and clearing errors")
                        form.errors.clear()
                        if hasattr(form, 'data') and hasattr(form, 'add_prefix'):
                            delete_key = form.add_prefix('DELETE')
                            if hasattr(form.data, '_mutable'):
                                form.data._mutable = True
                            form.data[delete_key] = True

                    if form.cleaned_data:
                        group = form.cleaned_data.get('group')
                        delete = form.cleaned_data.get('DELETE', False)
                        logger.debug(f"[GroupEventStatusFormSet.clean] Form {i} cleaned_data: group={group}, DELETE={delete}")
                        if not group and not delete and not is_existing:
                            logger.debug(f"[GroupEventStatusFormSet.clean] Form {i} is empty in cleaned_data - marking for deletion")
                            form.cleaned_data['DELETE'] = True
                            if form.errors:
                                form.errors.clear()
                    
                    # Set default values for excluded fields if they're missing
                    if form.instance and form.instance.pk and form.cleaned_data:
                        # For existing entries, ensure excluded fields have values
                        if 'current_velos' not in form.cleaned_data:
                            form.cleaned_data['current_velos'] = form.instance.current_velos or 0
                        if 'start_velos_offset' not in form.cleaned_data:
                            form.cleaned_data['start_velos_offset'] = form.instance.start_velos_offset or 0
                    elif form.cleaned_data and not form.cleaned_data.get('DELETE', False):
                        # For new entries, set default values for excluded fields
                        if 'current_velos' not in form.cleaned_data:
                            form.cleaned_data['current_velos'] = 0
                        if 'start_velos_offset' not in form.cleaned_data:
                            form.cleaned_data['start_velos_offset'] = 0
                
                logger.debug(f"[GroupEventStatusFormSet.clean] Finished clean")
                return cleaned_data
            
            def save(self, commit=True):
                """Override save to ensure excluded fields are set correctly and handle deletions."""
                # WICHTIG: Handle deletions first, before calling super().save()
                if commit:
                    for form in self.deleted_forms:
                        if form.instance and form.instance.pk:
                            logger.debug(f"[GroupEventStatusFormSet.save] Deleting instance pk={form.instance.pk}")
                            form.instance.delete()
                
                # Now save the remaining instances
                instances = super().save(commit=False)
                
                logger.debug(f"[GroupEventStatusFormSet.save] Saving {len(instances)} instances, commit={commit}")
                
                for instance in instances:
                    # Ensure excluded fields have default values if not set
                    if instance.current_velos is None:
                        instance.current_velos = 0
                    if instance.start_velos_offset is None:
                        instance.start_velos_offset = 0
                    logger.debug(f"[GroupEventStatusFormSet.save] Instance {instance.pk}: current_velos={instance.current_velos}, start_velos_offset={instance.start_velos_offset}")
                
                if commit:
                    for instance in instances:
                        instance.save()
                    self.save_m2m()
                
                return instances
        
        return GroupEventStatusFormSet

    def current_velos_display(self, obj):
        """Display current_velos with German format (comma decimal)."""
        if obj and obj.current_velos is not None:
            return format_velos_de(obj.current_velos)
        return format_km_de(0)
    current_velos_display.short_description = _("Aktuelle Velos")
    
    def best_leaf_group_display(self, obj):
        """Display best leaf group with contribution."""
        if obj and obj.best_leaf_group:
            from eventboard.models import LeafGroupEventContribution
            try:
                contribution = LeafGroupEventContribution.objects.get(
                    leaf_group=obj.best_leaf_group,
                    event=obj.event
                )
                return format_html(
                    '<strong>{}</strong> ({} km)',
                    obj.best_leaf_group.name,
                    format_km_de(contribution.current_event_distance)
                )
            except LeafGroupEventContribution.DoesNotExist:
                return obj.best_leaf_group.name
        return _("Keine")
    best_leaf_group_display.short_description = _("Beste Leaf-Gruppe")
    
    def best_leaf_group_goal_reached_at_display(self, obj):
        """Display when best leaf group reached the goal."""
        if obj and obj.best_leaf_group_goal_reached_at:
            # Convert to current timezone for display
            from django.utils import timezone as tz_utils
            from datetime import timezone as dt_timezone
            
            goal_reached_dt = obj.best_leaf_group_goal_reached_at
            # If naive, assume it's UTC (as stored in DB)
            if goal_reached_dt.tzinfo is None:
                goal_reached_dt = tz_utils.make_aware(goal_reached_dt, dt_timezone.utc)
            
            # Convert to current timezone
            current_tz = tz_utils.get_current_timezone()
            if goal_reached_dt.tzinfo != current_tz:
                goal_reached_dt = goal_reached_dt.astimezone(current_tz)
            
            return goal_reached_dt.strftime('%d.%m.%Y %H:%M')
        return _("Noch nicht erreicht")
    best_leaf_group_goal_reached_at_display.short_description = _("Ziel erreicht am (Beste Leaf-Gruppe)")

class TravelTrackAdminForm(forms.ModelForm):
    """Custom form for TravelTrack admin with required assigned_to_group for operators."""
    
    class Meta:
        model = TravelTrack
        fields = '__all__'
    
    def __init__(self, *args, **kwargs):
        # Extract request from kwargs if available (passed by admin)
        self.request = kwargs.pop('request', None)
        super().__init__(*args, **kwargs)
        
        # Ensure DateTimeFields use the activated timezone
        # Convert datetime values to the current timezone for display
        from django.utils import timezone as tz_utils
        
        current_tz = tz_utils.get_current_timezone()
        
        for field_name in ['start_time', 'end_time']:
            if field_name in self.fields:
                # Get the field
                field = self.fields[field_name]
                
                # Django Admin uses AdminSplitDateTime for DateTimeFields by default
                # which automatically respects the activated timezone when USE_TZ=True
                # However, we need to ensure the values are properly converted
                
                # Override the field's prepare_value method to convert from UTC to current timezone
                from datetime import timezone as dt_timezone
                original_prepare_value = field.prepare_value
                
                def make_prepare_value(field_name, current_tz):
                    def prepare_value(value):
                        if value is None:
                            return value
                        
                        logger.debug(f"[TravelTrackAdminForm.prepare_value] {field_name} received: {value} (type: {type(value)}, tzinfo: {getattr(value, 'tzinfo', 'N/A')})")
                        
                        # If it's already a datetime object
                        if hasattr(value, 'astimezone'):
                            # Make timezone-aware if naive (assume UTC)
                            if value.tzinfo is None:
                                value_utc = tz_utils.make_aware(value, dt_timezone.utc)
                                logger.debug(f"[TravelTrackAdminForm.prepare_value] {field_name} made aware as UTC: {value_utc}")
                            else:
                                value_utc = value
                            
                            # Convert to current timezone
                            if value_utc.tzinfo != current_tz:
                                converted = value_utc.astimezone(current_tz)
                                logger.debug(f"[TravelTrackAdminForm.prepare_value] {field_name} converted to {current_tz}: {converted}")
                                return converted
                            logger.debug(f"[TravelTrackAdminForm.prepare_value] {field_name} already in current timezone: {value_utc}")
                            return value_utc
                        
                        # If it's a string, let the original method handle it
                        result = original_prepare_value(value)
                        logger.debug(f"[TravelTrackAdminForm.prepare_value] {field_name} original_prepare_value returned: {result}")
                        return result
                    
                    return prepare_value
                
                # Set the custom prepare_value method
                field.prepare_value = make_prepare_value(field_name, current_tz)
        
        # Für Operatoren: assigned_to_group ist required und nur TOP-Gruppen anzeigen
        if self.request and not self.request.user.is_superuser and 'assigned_to_group' in self.fields:
            # Hole die TOP-Gruppen des Operators (die direkt zugewiesenen Gruppen)
            managed_top_groups = self.request.user.managed_groups.all()
            if managed_top_groups.exists():
                # Nur TOP-Gruppen anzeigen, die der Operator verwaltet
                self.fields['assigned_to_group'].queryset = managed_top_groups.filter(
                    is_visible=True
                ).order_by('name')
                # Feld als required setzen
                self.fields['assigned_to_group'].required = True
                self.fields['assigned_to_group'].help_text = _(
                    "TOP-Gruppe für Berechtigungen (Pflicht für Operatoren). "
                    "Teilnehmende Leaf-Gruppen können nach dem Speichern der Route zugewiesen werden."
                )
            else:
                # Falls der Operator keine TOP-Gruppen hat, leeres Queryset
                self.fields['assigned_to_group'].queryset = Group.objects.none()
                self.fields['assigned_to_group'].required = True
        elif self.request and self.request.user.is_superuser and 'assigned_to_group' in self.fields:
            # Für Superuser: Nur TOP-Gruppen anzeigen (Gruppen ohne Parent)
            self.fields['assigned_to_group'].queryset = Group.objects.filter(
                parent__isnull=True,
                is_visible=True
            ).order_by('name')
            # Für Superuser ist es optional (kann später gesetzt werden)
            self.fields['assigned_to_group'].required = False

        if "assigned_to_group" in self.fields:
            top_group_id = None
            if self.instance and self.instance.pk and self.instance.assigned_to_group_id:
                top_group_id = self.instance.assigned_to_group_id
            _mcc_attach_group_admin_nav_link(
                self.fields["assigned_to_group"],
                top_group_id,
                label=_("TOP-Gruppe öffnen →"),
                link_id="mcc-nav-link-traveltrack-top-group",
            )

    class Media:
        js = ("admin/js/cyclist_group_link.js",)

    def clean(self):
        """Validate travel track data and convert timezone-aware datetimes."""
        cleaned_data = super().clean()
        
        # Convert datetime fields from local timezone back to UTC for storage
        # Django Admin sends datetimes in the activated timezone, but we need to store them in UTC
        from django.utils import timezone as tz_utils
        from datetime import timezone as dt_timezone
        
        current_tz = tz_utils.get_current_timezone()
        logger.debug(f"[TravelTrackAdminForm.clean] Current timezone: {current_tz}")
        
        for field_name in ['start_time', 'end_time']:
            if field_name in cleaned_data and cleaned_data[field_name]:
                dt = cleaned_data[field_name]
                logger.debug(f"[TravelTrackAdminForm.clean] {field_name} from form (before conversion): {dt} (type: {type(dt)}, tzinfo: {getattr(dt, 'tzinfo', 'N/A')})")
                
                if hasattr(dt, 'astimezone'):
                    # Django AdminSplitDateTime sends naive datetimes that are already in the activated timezone
                    # We need to interpret them as being in the current timezone and convert to UTC
                    if dt.tzinfo is not None:
                        # Already timezone-aware - convert directly to UTC
                        dt_utc = dt.astimezone(dt_timezone.utc)
                        dt_naive = dt_utc.replace(tzinfo=None)
                        logger.debug(f"[TravelTrackAdminForm.clean] {field_name} was timezone-aware ({dt.tzinfo}), converted to UTC: {dt_utc}, then naive: {dt_naive}")
                    else:
                        # Naive datetime - Django AdminSplitDateTime sends these in the activated timezone
                        # Make it aware in the current timezone, then convert to UTC
                        logger.debug(f"[TravelTrackAdminForm.clean] {field_name} is naive, interpreting as {current_tz}")
                        dt_aware = tz_utils.make_aware(dt, current_tz)
                        logger.debug(f"[TravelTrackAdminForm.clean] {field_name} made aware in {current_tz}: {dt_aware}")
                        dt_utc = dt_aware.astimezone(dt_timezone.utc)
                        logger.debug(f"[TravelTrackAdminForm.clean] {field_name} converted to UTC: {dt_utc}")
                        # CRITICAL: When USE_TZ=True, Django stores naive datetimes as UTC
                        # We need to ensure the naive datetime represents the UTC time
                        dt_naive = dt_utc.replace(tzinfo=None)
                        logger.debug(f"[TravelTrackAdminForm.clean] {field_name} made naive for DB (should be UTC): {dt_naive}")
                    
                    # Store the naive UTC datetime
                    # Django with USE_TZ=True will interpret this naive datetime as UTC when saving
                    cleaned_data[field_name] = dt_naive
                    logger.debug(f"[TravelTrackAdminForm.clean] {field_name} FINAL value to save to DB (naive UTC): {cleaned_data[field_name]}")
                else:
                    logger.warning(f"[TravelTrackAdminForm.clean] {field_name} is not a datetime object: {type(dt)}")
        
        # WICHTIG: Für Operatoren muss assigned_to_group immer gesetzt sein
        if self.request and not self.request.user.is_superuser:
            assigned_to_group = cleaned_data.get('assigned_to_group')
            if not assigned_to_group:
                raise forms.ValidationError({
                    'assigned_to_group': _(
                        "Eine TOP-Gruppe muss ausgewählt werden. Eine Reise muss immer einer TOP-Gruppe zugeordnet werden, "
                        "damit Sie sie nach dem Speichern sehen können."
                    )
                })
            
            # Prüfe, ob die ausgewählte Gruppe tatsächlich eine TOP-Gruppe des Operators ist
            managed_top_groups = self.request.user.managed_groups.all()
            if assigned_to_group not in managed_top_groups:
                raise forms.ValidationError({
                    'assigned_to_group': _("Die ausgewählte Gruppe ist keine Ihrer verwalteten TOP-Gruppen.")
                })
        
        return cleaned_data


@admin.register(TravelTrack)
class TravelTrackAdmin(admin.ModelAdmin):
    form = TravelTrackAdminForm
    list_display = ('name', 'total_length_km_display', 'groups_count', 'is_active', 'is_visible_on_map', 'auto_start', 'start_time', 'end_time')
    list_editable = ('is_active', 'is_visible_on_map', 'auto_start')
    inlines = [MilestoneInline, GroupTravelStatusInline, LeafGroupTravelContributionInline]
    fields = ('name', 'assigned_to_group', 'track_file', 'total_length_km', 'is_active', 'is_visible_on_map', 'auto_start', 'start_time', 'end_time', 'geojson_data', 'top_groups_ranking_display')
    readonly_fields = ('total_length_km', 'top_groups_ranking_display')

    can_view_related = False
    can_change_related = False
    can_add_related = False
    can_delete_related = False

    class Media:
        css = {"all": ("admin/css/group_admin.css",)}
        js = ("admin/js/cyclist_group_link.js",)

    def get_inlines(self, request, obj):
        """New routes: milestones + participating groups; leaf contributions only after save."""
        if obj is None:
            return [MilestoneInline, GroupTravelStatusInline]
        return self.inlines
    
    def get_form(self, request, obj=None, **kwargs):
        """Override get_form to pass request to form and convert datetime values."""
        # Convert datetime values from UTC to current timezone before form creation
        if obj and obj.pk:
            from django.utils import timezone as tz_utils
            from datetime import timezone as dt_timezone
            
            current_tz = tz_utils.get_current_timezone()
            logger.debug(f"[TravelTrackAdmin.get_form] Current timezone: {current_tz}")
            
            # Convert start_time and end_time from UTC to current timezone
            for field_name in ['start_time', 'end_time']:
                value = getattr(obj, field_name, None)
                if value:
                    logger.debug(f"[TravelTrackAdmin.get_form] {field_name} from obj: {value} (tzinfo: {value.tzinfo})")
                    
                    # Make timezone-aware if naive (assume UTC)
                    if value.tzinfo is None:
                        value_utc = tz_utils.make_aware(value, dt_timezone.utc)
                        logger.debug(f"[TravelTrackAdmin.get_form] {field_name} made aware as UTC: {value_utc}")
                    else:
                        value_utc = value
                    
                    # Convert to current timezone
                    if value_utc.tzinfo != current_tz:
                        converted_value = value_utc.astimezone(current_tz)
                        logger.debug(f"[TravelTrackAdmin.get_form] {field_name} converted to {current_tz}: {converted_value}")
                        # Temporarily set on instance for form rendering
                        setattr(obj, field_name, converted_value)
                    else:
                        logger.debug(f"[TravelTrackAdmin.get_form] {field_name} already in current timezone: {value_utc}")
        
        # Get the form class from super() first (without request in kwargs)
        form_class = super().get_form(request, obj, **kwargs)
        # Now wrap the form class to pass request to __init__
        original_init = form_class.__init__
        def __init__(self, *args, **form_kwargs):
            form_kwargs['request'] = request
            return original_init(self, *args, **form_kwargs)
        form_class.__init__ = __init__
        return form_class
    
    def formfield_for_dbfield(self, db_field, request, **kwargs):
        """Override to ensure DateTimeFields use the activated timezone."""
        from django.utils import timezone as tz_utils
        
        if isinstance(db_field, models.DateTimeField):
            # Get the field from parent
            # Django Admin automatically uses AdminSplitDateTime for DateTimeFields
            # which respects timezone.get_current_timezone() when USE_TZ=True
            field = super().formfield_for_dbfield(db_field, request, **kwargs)
            
            # The widget should automatically use timezone.get_current_timezone()
            # which is set by our middleware - no need to change the widget
            return field
        return super().formfield_for_dbfield(db_field, request, **kwargs)
    
    formfield_overrides = {models.TextField: {'widget': TrackMapWidget}}
    actions = ['restart_trip', 'save_trip_to_history']
    
    def get_queryset(self, request):
        """Filter travel tracks based on operator permissions."""
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        # Nur Reiserouten, die:
        # - assigned_to_group in managed_group_ids haben (auch ohne Teilnehmende Gruppen sichtbar) ODER
        # - GroupTravelStatus Einträge mit group in managed_group_ids haben
        # WICHTIG: Routen mit assigned_to_group sind auch dann sichtbar, wenn noch keine
        # Teilnehmenden Gruppen zugewiesen wurden. Dies ermöglicht es, Routen zu erstellen
        # und später Teilnehmende Gruppen hinzuzufügen.
        managed_group_ids = get_operator_managed_group_ids(request.user)
        from django.db.models import Q
        
        return qs.filter(
            Q(assigned_to_group_id__in=managed_group_ids) |
            Q(group_statuses__group__id__in=managed_group_ids)
        ).distinct()
    
    def has_add_permission(self, request):
        """Operator kann Reiserouten hinzufügen."""
        return request.user.has_perm('api.add_traveltrack')
    
    def has_change_permission(self, request, obj=None):
        """Operator kann nur Reiserouten bearbeiten, die zu verwalteten Gruppen gehören."""
        if obj is None:
            return request.user.has_perm('api.change_traveltrack')
        if request.user.is_superuser:
            return True
        managed_group_ids = get_operator_managed_group_ids(request.user)
        # Prüfe zuerst assigned_to_group
        if obj.assigned_to_group_id and obj.assigned_to_group_id in managed_group_ids:
            return True
        return obj.group_statuses.filter(group__id__in=managed_group_ids).exists()
    
    def has_delete_permission(self, request, obj=None):
        """Operator kann nur Reiserouten löschen, die zu verwalteten Gruppen gehören."""
        if obj is None:
            return request.user.has_perm('api.delete_traveltrack')
        if request.user.is_superuser:
            return True
        managed_group_ids = get_operator_managed_group_ids(request.user)
        # Prüfe zuerst assigned_to_group
        if obj.assigned_to_group_id and obj.assigned_to_group_id in managed_group_ids:
            return True
        return obj.group_statuses.filter(group__id__in=managed_group_ids).exists()
    
    def changeform_view(self, request, object_id=None, form_url='', extra_context=None):
        """Override to inject groups with travel status data for JavaScript and convert datetime values."""
        extra_context = extra_context or {}
        from api.models import GroupTravelStatus
        import json
        
        # Convert datetime values from UTC to current timezone if object exists
        if object_id:
            try:
                obj = self.get_object(request, object_id)
                if obj:
                    from django.utils import timezone as tz_utils
                    from datetime import timezone as dt_timezone
                    
                    current_tz = tz_utils.get_current_timezone()
                    logger.debug(f"[TravelTrackAdmin.changeform_view] Current timezone: {current_tz}")
                    
                    # Convert start_time and end_time from UTC to current timezone
                    for field_name in ['start_time', 'end_time']:
                        value = getattr(obj, field_name, None)
                        if value:
                            # Log original value from database
                            logger.debug(f"[TravelTrackAdmin.changeform_view] {field_name} from DB (naive): {value} (tzinfo: {value.tzinfo})")
                            
                            # Make timezone-aware if naive (assume UTC)
                            if value.tzinfo is None:
                                value_utc = tz_utils.make_aware(value, dt_timezone.utc)
                                logger.debug(f"[TravelTrackAdmin.changeform_view] {field_name} made aware as UTC: {value_utc}")
                            else:
                                value_utc = value
                            
                            # Convert to current timezone
                            if value_utc.tzinfo != current_tz:
                                converted_value = value_utc.astimezone(current_tz)
                                logger.debug(f"[TravelTrackAdmin.changeform_view] {field_name} converted to {current_tz}: {converted_value}")
                                # Set on instance for form rendering
                                setattr(obj, field_name, converted_value)
                            else:
                                logger.debug(f"[TravelTrackAdmin.changeform_view] {field_name} already in current timezone: {value_utc}")
            except Exception as e:
                logger.warning(f"Error converting datetime values in changeform_view: {e}", exc_info=True)
        
        # Get all groups with existing travel status for JavaScript
        if request.user.is_superuser:
            existing_statuses = GroupTravelStatus.objects.select_related('group', 'track').all()
        else:
            managed_group_ids = get_operator_managed_group_ids(request.user)
            existing_statuses = GroupTravelStatus.objects.filter(
                group__id__in=managed_group_ids
            ).select_related('group', 'track').all()
        
        groups_with_status = {}
        for status in existing_statuses:
            groups_with_status[str(status.group_id)] = {
                'group_name': status.group.name,
                'track_name': status.track.name,
                'current_km': float(status.current_travel_distance) if status.current_travel_distance else 0,
                'status_id': status.pk
            }
        
        extra_context['groups_with_travel_status_json'] = json.dumps(groups_with_status)
        return super().changeform_view(request, object_id, form_url, extra_context)

    def total_length_km_display(self, obj):
        """Display total_length_km with German format (comma decimal)."""
        if obj.total_length_km is None:
            return format_km_de(0)
        return format_km_de(obj.total_length_km)
    total_length_km_display.short_description = _("Gesamtlänge (km)")
    total_length_km_display.admin_order_field = 'total_length_km'
    
    def top_groups_ranking_display(self, obj):
        """Display ranking of top groups (groups defined in this travel track) as a table."""
        if not obj or not obj.pk:
            return _("Speichern Sie zuerst die Reiseroute, um das Ranking der Top-Gruppen anzuzeigen.")
        
        # Get all groups participating in this track
        statuses = list(GroupTravelStatus.objects.filter(
            track=obj
        ).select_related('group').all())
        
        if not statuses:
            return _("Noch keine Gruppen auf dieser Reiseroute.")
        
        # Sort in Python: groups with goal_reached_at first (sorted by time), then by Velos
        # IMPORTANT: Groups that reached the goal first should be ranked higher
        statuses.sort(key=lambda s: (
            0 if s.goal_reached_at else 1,  # Groups with goal_reached_at come first (0 < 1)
            s.goal_reached_at if s.goal_reached_at else timezone.now(),  # Earlier time = better rank
            -(int(s.current_travel_velos or 0)),  # Higher Velos = better (negative for descending)
            s.group.name  # Alphabetical as tiebreaker
        ))
        
        # Build HTML table
        html = '<table style="width: 100%; border-collapse: collapse; margin-top: 10px;">'
        html += '<thead><tr style="background-color: #f8f9fa; border-bottom: 2px solid #dee2e6;">'
        html += f'<th style="padding: 8px; text-align: left; border: 1px solid #dee2e6;">{_("Rang")}</th>'
        html += f'<th style="padding: 8px; text-align: left; border: 1px solid #dee2e6;">{_("Gruppe")}</th>'
        html += f'<th style="padding: 8px; text-align: right; border: 1px solid #dee2e6;">{_("Fortschritt (Velos)")}</th>'
        html += f'<th style="padding: 8px; text-align: center; border: 1px solid #dee2e6;">{_("Ziel erreicht")}</th>'
        html += f'<th style="padding: 8px; text-align: center; border: 1px solid #dee2e6;">{_("Reisezeit")}</th>'
        html += '</tr></thead><tbody>'
        
        goal_velos = get_track_goal_velos(obj)

        for rank, status in enumerate(statuses, start=1):
            # Medal emoji for top 3
            rank_display = ""
            if rank == 1:
                rank_display = "🥇 1"
            elif rank == 2:
                rank_display = "🥈 2"
            elif rank == 3:
                rank_display = "🥉 3"
            else:
                rank_display = str(rank)
            
            current_velos = int(status.current_travel_velos or 0)
            if goal_velos > 0 and current_velos > goal_velos:
                current_velos = goal_velos

            # Check if goal is reached
            goal_reached = "✅" if (goal_velos > 0 and current_velos >= goal_velos) else "⏳"
            travel_duration_display = ""
            if goal_velos > 0 and current_velos >= goal_velos:
                # Goal is reached - calculate travel duration
                # Use goal_reached_at if available, otherwise use current time as fallback
                end_time = status.goal_reached_at if status.goal_reached_at else timezone.now()
                
                if status.goal_reached_at:
                    # Convert to current timezone for display
                    from django.utils import timezone as tz_utils
                    from datetime import timezone as dt_timezone
                    
                    goal_reached_dt = status.goal_reached_at
                    # If naive, assume it's UTC (as stored in DB)
                    if goal_reached_dt.tzinfo is None:
                        goal_reached_dt = tz_utils.make_aware(goal_reached_dt, dt_timezone.utc)
                    
                    # Convert to current timezone
                    current_tz = tz_utils.get_current_timezone()
                    if goal_reached_dt.tzinfo != current_tz:
                        goal_reached_dt = goal_reached_dt.astimezone(current_tz)
                    
                    goal_reached += f"<br><small style='color: #666;'>{goal_reached_dt.strftime('%d.%m.%Y %H:%M:%S')}</small>"
                
                # Calculate travel duration from start to goal
                # IMPORTANT: Use the same logic as map/views.py to ensure consistency
                # Only use the assigned entry that comes AFTER the most recent
                # 'restarted' or 'completed' entry to avoid summing travel times across restarts
                # Only consider entries that occurred BEFORE goal_reached_at
                try:
                    from api.models import TravelHistory
                    # First, find the most recent 'restarted' or 'completed' entry
                    # that occurred BEFORE or AT goal_reached_at
                    last_restart_or_complete = TravelHistory.objects.filter(
                        track=obj,
                        group=status.group,
                        action_type__in=['restarted', 'completed'],
                        end_time__lte=end_time  # Only entries before or at goal_reached_at
                    ).order_by('-end_time').first()
                    
                    # Find the assigned entry that comes after the restart/completion
                    if last_restart_or_complete:
                        # Use assigned entry that starts after the restart/completion end time
                        # and before or at goal_reached_at
                        assigned_entry = TravelHistory.objects.filter(
                            track=obj,
                            group=status.group,
                            action_type='assigned',
                            start_time__gt=last_restart_or_complete.end_time,
                            start_time__lte=end_time  # Must be before or at goal_reached_at
                        ).order_by('-start_time').first()
                        
                        if assigned_entry:
                            start_time = assigned_entry.start_time
                        else:
                            # No assigned entry after restart - use restart end time as start
                            # This handles the case where trip was restarted but no new assignment entry was created
                            start_time = last_restart_or_complete.end_time
                    else:
                        # No restart/completion found, use the most recent assigned entry
                        # that occurred before or at goal_reached_at
                        assigned_entry = TravelHistory.objects.filter(
                            track=obj,
                            group=status.group,
                            action_type='assigned',
                            start_time__lte=end_time  # Must be before or at goal_reached_at
                        ).order_by('-start_time').first()
                        
                        if assigned_entry:
                            start_time = assigned_entry.start_time
                        else:
                            # Fallback: use track.start_time if available and before goal_reached_at
                            if obj.start_time and obj.start_time <= end_time:
                                start_time = obj.start_time
                            else:
                                # If track.start_time is after goal_reached_at, use goal_reached_at as start
                                # This should not happen in normal operation, but prevents negative durations
                                start_time = end_time
                    
                    if start_time and start_time <= end_time:
                        travel_duration = end_time - start_time
                        total_seconds = int(travel_duration.total_seconds())
                        if total_seconds > 0:
                            days = total_seconds // 86400
                            hours = (total_seconds % 86400) // 3600
                            minutes = (total_seconds % 3600) // 60
                            seconds = total_seconds % 60
                            
                            # Format: Tage:Stunden:Minuten:Sekunden
                            if days > 0:
                                travel_duration_display = f"{days}:{hours:02d}:{minutes:02d}:{seconds:02d}"
                            else:
                                travel_duration_display = f"{hours:02d}:{minutes:02d}:{seconds:02d}"
                        else:
                            travel_duration_display = ""
                    else:
                        # Invalid time range - set to empty
                        travel_duration_display = ""
                except Exception as e:
                    import logging
                    logger = logging.getLogger(__name__)
                    logger.warning(f"[top_groups_ranking_display] Error calculating travel duration for {status.group.name}: {e}", exc_info=True)
            
            html += '<tr>'
            html += f'<td style="padding: 8px; border: 1px solid #dee2e6;">{rank_display}</td>'
            html += f'<td style="padding: 8px; border: 1px solid #dee2e6;">{status.group.name}</td>'
            html += f'<td style="padding: 8px; text-align: right; border: 1px solid #dee2e6;">{format_velos_de(current_velos)} Velos</td>'
            html += f'<td style="padding: 8px; text-align: center; border: 1px solid #dee2e6;">{goal_reached}</td>'
            html += f'<td style="padding: 8px; text-align: center; border: 1px solid #dee2e6;">{travel_duration_display if travel_duration_display else "-"}</td>'
            html += '</tr>'
        
        html += '</tbody></table>'
        return mark_safe(html)
    top_groups_ranking_display.short_description = _("Top-Gruppen Ranking")

    def groups_count(self, obj):
        """Display the number of groups assigned to this track."""
        count = obj.group_statuses.count()
        return count
    groups_count.short_description = _("Zugeordnete Gruppen")
    groups_count.admin_order_field = 'group_statuses'

    def save_model(self, request, obj, form, change):
        # Log datetime values before saving
        for field_name in ['start_time', 'end_time']:
            value = getattr(obj, field_name, None)
            if value:
                logger.debug(f"[TravelTrackAdmin.save_model] {field_name} on obj before save: {value} (type: {type(value)}, tzinfo: {getattr(value, 'tzinfo', 'N/A')})")
        
        # CRITICAL FIX: Django with activated timezone interprets naive datetimes as local time
        # When USE_TZ=True and a timezone is activated, Django converts naive datetimes
        # from the current timezone to UTC. But we want to store UTC directly.
        # Solution: Temporarily deactivate timezone, set the naive UTC values, then reactivate
        from django.utils import timezone as tz_utils
        from datetime import timezone as dt_timezone
        
        # Get the cleaned values from the form (these are already naive UTC from clean())
        original_tz = None
        timezone_was_deactivated = False
        
        if hasattr(form, 'cleaned_data'):
            # Store current timezone
            original_tz = tz_utils.get_current_timezone()
            
            # Check if we need to set datetime values
            needs_timezone_fix = any(
                field_name in form.cleaned_data and form.cleaned_data[field_name]
                for field_name in ['start_time', 'end_time']
            )
            
            if needs_timezone_fix:
                # Temporarily deactivate timezone so Django treats naive as UTC
                tz_utils.deactivate()
                timezone_was_deactivated = True
                logger.debug(f"[TravelTrackAdmin.save_model] Timezone deactivated to set naive UTC values")
            
            try:
                for field_name in ['start_time', 'end_time']:
                    if field_name in form.cleaned_data and form.cleaned_data[field_name]:
                        naive_utc = form.cleaned_data[field_name]
                        logger.debug(f"[TravelTrackAdmin.save_model] {field_name} from cleaned_data (naive UTC): {naive_utc}")
                        
                        # Set the naive UTC value directly (timezone is deactivated)
                        setattr(obj, field_name, naive_utc)
                        logger.debug(f"[TravelTrackAdmin.save_model] {field_name} set as naive UTC: {naive_utc}")
                
                # Process GPX file if needed (while timezone is still deactivated)
                if obj.track_file and (not obj.geojson_data or 'track_file' in form.changed_data):
                    try:
                        gpx = gpxpy.parse(obj.track_file.open())
                        from decimal import Decimal
                        obj.total_length_km = Decimal(str(round(gpx.length_3d() / 1000.0, 5)))
                        refresh_track_goal_velos(obj, save=False)
                        points = [[p.latitude, p.longitude] for t in gpx.tracks for s in t.segments for p in s.points]
                        obj.geojson_data = json.dumps(points[::5])
                    except Exception as e:
                        self.message_user(request, f"GPX Fehler: {e}", level='ERROR')
                
                # CRITICAL: Save with timezone STILL deactivated
                # This ensures Django treats the naive datetime as UTC
                super().save_model(request, obj, form, change)
                
                # DOUBLE-CHECK: After save, verify the values were saved correctly
                # If Django still converted them, we need to update them directly in the DB
                obj.refresh_from_db()
                for field_name in ['start_time', 'end_time']:
                    if field_name in form.cleaned_data and form.cleaned_data[field_name]:
                        expected_naive_utc = form.cleaned_data[field_name]
                        actual_value = getattr(obj, field_name, None)
                        
                        if actual_value:
                            # Make timezone-aware to compare
                            if actual_value.tzinfo is None:
                                actual_aware = tz_utils.make_aware(actual_value, dt_timezone.utc)
                            else:
                                actual_aware = actual_value
                            
                            expected_aware = tz_utils.make_aware(expected_naive_utc, dt_timezone.utc)
                            
                            # If they don't match, Django converted it - fix it directly in DB
                            if actual_aware != expected_aware:
                                logger.warning(
                                    f"[TravelTrackAdmin.save_model] {field_name} was converted by Django! "
                                    f"Expected {expected_aware} UTC, got {actual_aware} UTC. Fixing directly in DB."
                                )
                                # Update directly in database using raw SQL to bypass Django's conversion
                                from django.db import connection
                                with connection.cursor() as cursor:
                                    # Django uses %s as placeholder for all databases (it handles conversion internally)
                                    cursor.execute(
                                        f"UPDATE api_traveltrack SET {field_name} = %s WHERE id = %s",
                                        [expected_naive_utc, obj.pk]
                                    )
                                # Refresh object to get the corrected value
                                obj.refresh_from_db()
                                logger.debug(f"[TravelTrackAdmin.save_model] {field_name} fixed directly in DB: {expected_naive_utc}")
                
            except Exception as e:
                # Ensure timezone is reactivated even if there's an error
                if timezone_was_deactivated and original_tz:
                    tz_utils.activate(original_tz)
                logger.error(f"[TravelTrackAdmin.save_model] Error saving: {e}", exc_info=True)
                raise
            finally:
                # Reactivate timezone AFTER saving
                if timezone_was_deactivated and original_tz:
                    tz_utils.activate(original_tz)
                    logger.debug(f"[TravelTrackAdmin.save_model] Timezone reactivated: {original_tz}")
        else:
            # No datetime fields to fix - proceed normally
            if obj.track_file and (not obj.geojson_data or 'track_file' in form.changed_data):
                try:
                    gpx = gpxpy.parse(obj.track_file.open())
                    from decimal import Decimal
                    obj.total_length_km = Decimal(str(round(gpx.length_3d() / 1000.0, 5)))
                    refresh_track_goal_velos(obj, save=False)
                    points = [[p.latitude, p.longitude] for t in gpx.tracks for s in t.segments for p in s.points]
                    obj.geojson_data = json.dumps(points[::5])
                except Exception as e:
                    self.message_user(request, f"GPX Fehler: {e}", level='ERROR')
            super().save_model(request, obj, form, change)
        
        # Log datetime values after saving (reload from DB to see what was actually saved)
        obj.refresh_from_db()
        for field_name in ['start_time', 'end_time']:
            value = getattr(obj, field_name, None)
            if value:
                logger.debug(f"[TravelTrackAdmin.save_model] {field_name} on obj after save (from DB): {value} (type: {type(value)}, tzinfo: {getattr(value, 'tzinfo', 'N/A')})")

    def get_urls(self):
        """Add custom URLs for restart and save_history actions."""
        from django.urls import path
        urls = super().get_urls()
        custom_urls = [
            path('<path:object_id>/restart/', self.admin_site.admin_view(self.restart_trip_view), name='api_traveltrack_restart'),
            path('<path:object_id>/save_history/', self.admin_site.admin_view(self.save_history_view), name='api_traveltrack_save_history'),
            path('<path:object_id>/geojson/', self.admin_site.admin_view(self.geojson_view), name='api_traveltrack_geojson'),
        ]
        return custom_urls + urls
    
    def geojson_view(self, request, object_id):
        """Return track geojson data for AJAX requests."""
        from django.http import JsonResponse
        from django.shortcuts import get_object_or_404
        
        try:
            track = get_object_or_404(TravelTrack, pk=object_id)
            if track.geojson_data:
                return JsonResponse({
                    'geojson_data': json.loads(track.geojson_data)
                })
            else:
                return JsonResponse({'error': 'No geojson data available'}, status=404)
        except Exception as e:
            logger.error(f"Error fetching geojson for track {object_id}: {e}")
            return JsonResponse({'error': str(e)}, status=500)

    def restart_trip_view(self, request, object_id):
        """Custom view to restart a single trip from detail page."""
        from django.shortcuts import redirect
        from django.contrib import messages
        obj = self.get_object(request, object_id)
        if obj:
            # Check permission for operators
            if not request.user.is_superuser:
                managed_group_ids = get_operator_managed_group_ids(request.user)
                # Prüfe zuerst assigned_to_group, dann group_statuses
                has_permission = (
                    (obj.assigned_to_group_id and obj.assigned_to_group_id in managed_group_ids) or
                    obj.group_statuses.filter(group__id__in=managed_group_ids).exists()
                )
                if not has_permission:
                    messages.error(request, _("Sie haben keine Berechtigung, diese Reise neu zu starten."))
                    return redirect('admin:api_traveltrack_changelist')
            queryset = TravelTrack.objects.filter(pk=obj.pk)
            self.restart_trip(request, queryset)
        return redirect('admin:api_traveltrack_change', object_id)

    def save_history_view(self, request, object_id):
        """Custom view to save trip history from detail page."""
        from django.shortcuts import redirect
        from django.contrib import messages
        obj = self.get_object(request, object_id)
        if obj:
            queryset = TravelTrack.objects.filter(pk=obj.pk)
            self.save_trip_to_history(request, queryset)
        return redirect('admin:api_traveltrack_change', object_id)

    def changeform_view(self, request, object_id=None, form_url='', extra_context=None):
        extra_context = extra_context or {}
        if object_id:
            try:
                obj = self.get_object(request, object_id)
                if obj:
                    milestones_data = []
                    for milestone in obj.milestones.all():
                        if milestone.gps_latitude and milestone.gps_longitude:
                            milestones_data.append({
                                'name': milestone.name,
                                'lat': float(milestone.gps_latitude),
                                'lon': float(milestone.gps_longitude),
                                'distance': float(milestone.distance_km),
                                'text': milestone.reward_text or ''
                            })
                    extra_context['milestones_json'] = json.dumps(milestones_data, ensure_ascii=False)
                else:
                    extra_context['milestones_json'] = '[]'
            except Exception as e:
                import logging
                logger = logging.getLogger(__name__)
                logger.error(f"Error loading milestones: {e}")
                extra_context['milestones_json'] = '[]'
        else:
            extra_context['milestones_json'] = '[]'
        return super().changeform_view(request, object_id, form_url, extra_context)

    def restart_trip(self, request, queryset):
        """Restart selected trips by resetting all travel statuses and milestones."""
        from api.models import TravelHistory
        
        # Filter queryset for operators
        if not request.user.is_superuser:
            managed_group_ids = get_operator_managed_group_ids(request.user)
            queryset = queryset.filter(group_statuses__group__id__in=managed_group_ids).distinct()
        
        count = 0
        for track in queryset:
            # Save current state to history before restarting
            now = timezone.now()
            for status in track.group_statuses.all():
                if status.current_travel_distance > 0 or int(status.current_travel_velos or 0) > 0:
                    # Find the most recent 'assigned' entry for this track/group to get the correct start_time
                    # This ensures we link to the correct trip instance when a track is run multiple times
                    assigned_entry = TravelHistory.objects.filter(
                        track=track,
                        group=status.group,
                        action_type='assigned'
                    ).order_by('-start_time').first()
                    
                    # Use the start_time from the assigned entry if found, otherwise use track.start_time or current time
                    if assigned_entry:
                        start_time = assigned_entry.start_time
                    else:
                        start_time = track.start_time or now
                    
                    TravelHistory.objects.create(
                        track=track,
                        group=status.group,
                        start_time=start_time,
                        end_time=now,
                        total_distance_km=status.current_travel_distance,
                        action_type='restarted'
                    )
            # Restart the trip
            track.restart_trip()
            count += 1
        self.message_user(request, f"Successfully restarted {count} trip(s). Previous progress saved to history.")
    restart_trip.short_description = _("Restart trip(s) and save to history")

    def save_trip_to_history(self, request, queryset):
        """Save current trip progress to history without restarting."""
        from api.models import TravelHistory
        
        count = 0
        now = timezone.now()
        for track in queryset:
            for status in track.group_statuses.all():
                if status.current_travel_distance > 0 or int(status.current_travel_velos or 0) > 0:
                    # Find the most recent 'assigned' entry for this track/group to get the correct start_time
                    # This ensures we link to the correct trip instance when a track is run multiple times
                    assigned_entry = TravelHistory.objects.filter(
                        track=track,
                        group=status.group,
                        action_type='assigned'
                    ).order_by('-start_time').first()
                    
                    # Use the start_time from the assigned entry if found, otherwise use track.start_time or current time
                    if assigned_entry:
                        start_time = assigned_entry.start_time
                    else:
                        start_time = track.start_time or now
                    
                    TravelHistory.objects.create(
                        track=track,
                        group=status.group,
                        start_time=start_time,
                        end_time=now,
                        total_distance_km=status.current_travel_distance,
                        action_type='completed'
                    )
                    count += 1
        self.message_user(request, f"Saved {count} trip progress entries to history.")
    save_trip_to_history.short_description = _("Save trip progress to history")

    class Media:
        css = LEAFLET_ASSETS['css']
        js = LEAFLET_ASSETS['js']

@admin.register(Milestone)
class MilestoneAdmin(admin.ModelAdmin):
    form = MilestoneAdminForm
    change_form_template = 'admin/api/milestone/change_form.html'
    list_display = ('name', 'distance_km_display', 'track', 'winner_group_display', 'reached_at', 'deletion_warning')
    list_filter = (
        ('track', OperatorManagedTravelTrackFieldListFilter),
        ('winner_group', OperatorManagedGroupFieldListFilter),
        'reached_at',
    )
    search_fields = ('name', 'track__name', 'winner_group__name', 'description')
    
    def winner_group_display(self, obj):
        """Display only the group name without group type."""
        if obj and obj.winner_group:
            return obj.winner_group.name
        return "-"
    winner_group_display.short_description = _("Gewinner")
    winner_group_display.admin_order_field = 'winner_group__name'
    formfield_overrides = {models.DecimalField: {'widget': MapInputWidget}}
    readonly_fields = ('reached_at',)
    fieldsets = (
        (_('Grundinformationen'), {
            'fields': ('track', 'assigned_to_group', 'name', 'distance_km', 'gps_latitude', 'gps_longitude')
        }),
        (_('Beschreibung & Links'), {
            'fields': ('description', 'external_link', 'reward_text'),
            'description': _('Beschreibung (max. 500 Zeichen) und externe Links werden in den Milestone-Details angezeigt. Die Beschreibung wird im Overlay mit maximal 200px Höhe angezeigt.')
        }),
        (_('Status'), {
            'fields': ('winner_group', 'reached_at'),
            'classes': ('collapse',)
        }),
    )
    
    def get_readonly_fields(self, request, obj=None):
        """assigned_to_group ist nur für Superuser editierbar."""
        readonly = list(self.readonly_fields)
        if not request.user.is_superuser:
            readonly.append('assigned_to_group_link_display')
        return readonly

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        if request.user.is_superuser:
            return fieldsets
        adjusted = []
        for title, options in fieldsets:
            options = dict(options)
            if 'fields' in options:
                fields = list(options['fields'])
                if 'assigned_to_group' in fields:
                    fields[fields.index('assigned_to_group')] = 'assigned_to_group_link_display'
                options['fields'] = tuple(fields)
            adjusted.append((title, options))
        return adjusted

    @admin.display(description=_("Zugewiesene TOP-Gruppe"))
    def assigned_to_group_link_display(self, obj):
        if not obj:
            return "—"
        group = obj.assigned_to_group
        if not group and obj.track_id and obj.track.assigned_to_group_id:
            group = obj.track.assigned_to_group
        if not group:
            return format_html(
                '<span class="quiet">{}</span>',
                _("Keine TOP-Gruppe zugewiesen"),
            )
        url = reverse("admin:api_group_change", args=[group.pk])
        return format_html(
            '{}&nbsp;<a href="{}" class="cyclist-group-admin-link" target="_blank" '
            'rel="noopener noreferrer">{}</a>',
            group.name,
            url,
            _("TOP-Gruppe öffnen →"),
        )

    can_view_related = False
    can_change_related = False
    can_add_related = False
    can_delete_related = False

    class Media:
        css = {
            "all": ("admin/css/group_admin.css",),
        }
        js = ("admin/js/cyclist_group_link.js",)
    
    def get_queryset(self, request):
        """Filter milestones based on operator permissions."""
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        # Nur Meilensteine, die:
        # - assigned_to_group in managed_group_ids haben ODER
        # - zu Reiserouten gehören, die assigned_to_group in managed_group_ids haben ODER
        # - zu Reiserouten gehören, die GroupTravelStatus Einträge mit group in managed_group_ids haben
        managed_group_ids = get_operator_managed_group_ids(request.user)
        from django.db.models import Q
        
        return qs.filter(
            Q(assigned_to_group_id__in=managed_group_ids) |
            Q(track__assigned_to_group_id__in=managed_group_ids) |
            Q(track__group_statuses__group__id__in=managed_group_ids)
        ).distinct()
    
    def has_add_permission(self, request):
        """Operator kann Meilensteine hinzufügen."""
        return request.user.has_perm('api.add_milestone')
    
    def has_change_permission(self, request, obj=None):
        """Operator kann nur Meilensteine bearbeiten, die zu verwalteten Gruppen gehören."""
        if obj is None:
            return request.user.has_perm('api.change_milestone')
        if request.user.is_superuser:
            return True
        managed_group_ids = get_operator_managed_group_ids(request.user)
        # Prüfe zuerst assigned_to_group
        if obj.assigned_to_group_id and obj.assigned_to_group_id in managed_group_ids:
            return True
        # Prüfe über Route
        if obj.track.assigned_to_group_id and obj.track.assigned_to_group_id in managed_group_ids:
            return True
        return obj.track.group_statuses.filter(group__id__in=managed_group_ids).exists()
    
    def has_delete_permission(self, request, obj=None):
        """Operator kann nur Meilensteine löschen, die zu verwalteten Gruppen gehören."""
        if obj is None:
            return request.user.has_perm('api.delete_milestone')
        if request.user.is_superuser:
            return True
        managed_group_ids = get_operator_managed_group_ids(request.user)
        # Prüfe zuerst assigned_to_group
        if obj.assigned_to_group_id and obj.assigned_to_group_id in managed_group_ids:
            return True
        # Prüfe über Route
        if obj.track.assigned_to_group_id and obj.track.assigned_to_group_id in managed_group_ids:
            return True
        return obj.track.group_statuses.filter(group__id__in=managed_group_ids).exists()
    
    def get_form(self, request, obj=None, **kwargs):
        """Filter track/assigned_to_group and attach inline admin nav links."""
        form = super().get_form(request, obj, **kwargs)

        if request.user.is_superuser and 'assigned_to_group' in form.base_fields:
            form.base_fields['assigned_to_group'].queryset = Group.objects.filter(
                parent__isnull=True,
                is_visible=True,
            ).order_by('name')

        if not request.user.is_superuser and 'track' in form.base_fields:
            managed_group_ids = get_operator_managed_group_ids(request.user)
            form.base_fields['track'].queryset = TravelTrack.objects.filter(
                group_statuses__group__id__in=managed_group_ids
            ).distinct()

        if 'track' in form.base_fields:
            track_id = obj.track_id if obj else None
            _mcc_attach_admin_nav_link(
                form.base_fields['track'],
                track_id,
                label=_("Route öffnen →"),
                link_id="mcc-nav-link-milestone-track",
                change_url_name="admin:api_traveltrack_change",
            )

        if 'assigned_to_group' in form.base_fields:
            top_group_id = None
            if obj:
                top_group_id = obj.assigned_to_group_id
                if not top_group_id and obj.track_id and obj.track.assigned_to_group_id:
                    top_group_id = obj.track.assigned_to_group_id
            _mcc_attach_group_admin_nav_link(
                form.base_fields['assigned_to_group'],
                top_group_id,
                label=_("TOP-Gruppe öffnen →"),
                link_id="mcc-nav-link-milestone-top-group",
            )

        return form
    
    def get_urls(self):
        """Add custom URL for fetching track geojson data."""
        from django.urls import path
        urls = super().get_urls()
        custom_urls = [
            path('<path:object_id>/track_geojson/', self.admin_site.admin_view(self.track_geojson_view), name='api_milestone_track_geojson'),
        ]
        return custom_urls + urls
    
    def track_geojson_view(self, request, object_id):
        """Return track geojson data for AJAX requests."""
        from django.http import JsonResponse
        from django.shortcuts import get_object_or_404
        
        try:
            milestone = get_object_or_404(Milestone, pk=object_id)
            if milestone.track and milestone.track.geojson_data:
                return JsonResponse({
                    'geojson_data': json.loads(milestone.track.geojson_data)
                })
            else:
                return JsonResponse({'error': 'No track data available'}, status=404)
        except Exception as e:
            logger.error(f"Error fetching track geojson for milestone {object_id}: {e}")
            return JsonResponse({'error': str(e)}, status=500)
    
    def changeform_view(self, request, object_id=None, form_url='', extra_context=None):
        """Add track geojson data to context for map display."""
        extra_context = extra_context or {}
        
        # Get track data if milestone has a track
        if object_id:
            try:
                obj = self.get_object(request, object_id)
                if obj and obj.track and obj.track.geojson_data:
                    extra_context['track_geojson_data'] = json.dumps(json.loads(obj.track.geojson_data), ensure_ascii=False)
            except Exception as e:
                logger.error(f"Error loading track data for milestone: {e}")
                extra_context['track_geojson_data'] = None
        else:
            # For new milestones, check if track is selected in form
            extra_context['track_geojson_data'] = None
        
        return super().changeform_view(request, object_id, form_url, extra_context)

    def save_model(self, request, obj, form, change):
        if 'distance_km' in form.changed_data or not change:
            refresh_milestone_position_velos(obj, save=False)
        super().save_model(request, obj, form, change)

    def distance_km_display(self, obj):
        """Display distance_km with German format (comma decimal)."""
        if obj.distance_km is None:
            return format_km_de(0)
        return format_km_de(obj.distance_km)
    distance_km_display.short_description = _("KM-Marke")
    distance_km_display.admin_order_field = 'distance_km'

    def deletion_warning(self, obj):
        """Display warning if milestone is used in a trip."""
        if obj.pk and obj.track_id:
            from django.utils.safestring import mark_safe
            return mark_safe('<span style="color: #ba2121; font-weight: bold;">⚠️ {}</span>'.format(_("In Reise verwendet")))
        return ""
    deletion_warning.short_description = _("Warnung")
    deletion_warning.admin_order_field = 'track'

    def delete_model(self, request, obj):
        """Delete milestone with confirmation. Also deletes related GroupMilestoneAchievement objects."""
        from django.contrib import messages
        
        # Check if milestone has achievements
        achievement_count = obj.achievements.count() if hasattr(obj, 'achievements') else 0
        
        # Delete the milestone (this will cascade delete GroupMilestoneAchievement objects)
        try:
            milestone_name = obj.name
            track_name = obj.track.name if obj.track else _("Unbekannte Route")
            
            super().delete_model(request, obj)
            
            if achievement_count > 0:
                messages.success(
                    request,
                    _("Meilenstein '{}' von Route '{}' wurde erfolgreich gelöscht. {} zugehörige Meilenstein-Erreichungen wurden ebenfalls gelöscht.").format(
                        milestone_name, track_name, achievement_count
                    )
                )
            else:
                messages.success(
                    request,
                    _("Meilenstein '{}' von Route '{}' wurde erfolgreich gelöscht.").format(
                        milestone_name, track_name
                    )
                )
        except Exception as e:
            logger.error(f"Error deleting milestone {obj.pk}: {e}")
            messages.error(
                request,
                _("Fehler beim Löschen des Meilensteins: {}").format(str(e))
            )
            raise

    def delete_queryset(self, request, queryset):
        """Bulk delete milestones with confirmation."""
        from django.contrib import messages
        
        deleted_count = 0
        achievement_count = 0
        
        for obj in queryset:
            if hasattr(obj, 'achievements'):
                achievement_count += obj.achievements.count()
            try:
                obj.delete()
                deleted_count += 1
            except Exception as e:
                logger.error(f"Error deleting milestone {obj.pk}: {e}")
                messages.error(
                    request,
                    _("Fehler beim Löschen des Meilensteins '{}': {}").format(obj.name, str(e))
                )
        
        if deleted_count > 0:
            if achievement_count > 0:
                messages.success(
                    request,
                    _("{} Meilenstein(e) wurden erfolgreich gelöscht. {} zugehörige Meilenstein-Erreichungen wurden ebenfalls gelöscht.").format(
                        deleted_count, achievement_count
                    )
                )
            else:
                messages.success(
                    request,
                    _("{} Meilenstein(e) wurden erfolgreich gelöscht.").format(deleted_count)
                )

    class Media:
        css = LEAFLET_ASSETS['css']
        js = LEAFLET_ASSETS['js']

@admin.register(GroupTravelStatus)
class GroupTravelStatusAdmin(admin.ModelAdmin):
    list_display = ('group_display', 'track', 'current_travel_distance_display', 'abort_trip_action')
    list_filter = (
        ('track', OperatorManagedTravelTrackFieldListFilter),
        ('group', OperatorManagedGroupFieldListFilter),
    )
    search_fields = ('group__name', 'track__name')
    actions = ['abort_trip_bulk_action']
    readonly_fields = ('leaf_groups_contributions_display',)

    can_view_related = False
    can_change_related = False
    can_add_related = False
    can_delete_related = False

    class Media:
        css = {"all": ("admin/css/group_admin.css",)}
        js = ("admin/js/cyclist_group_link.js",)
    
    def group_display(self, obj):
        """Display only the group name without group type."""
        if obj and obj.group:
            return obj.group.name
        return "-"
    group_display.short_description = _("Gruppe")
    group_display.admin_order_field = 'group__name'
    
    fieldsets = (
        (_("Reisestatus"), {
            'fields': ('group', 'track', 'current_travel_velos', 'current_travel_distance', 'start_velos_offset'),
        }),
        (_("Leaf-Gruppen Beiträge"), {
            'fields': ('leaf_groups_contributions_display',),
            'description': _("Ranking der Leaf-Gruppen basierend auf ihrem Beitrag zur Reise der Parent-Gruppe."),
        }),
    )
    
    def get_queryset(self, request):
        """Filter travel status based on operator permissions."""
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        # Nur Reise-Status für verwaltete Gruppen
        managed_group_ids = get_operator_managed_group_ids(request.user)
        return qs.filter(group__id__in=managed_group_ids)
    
    def has_add_permission(self, request):
        """Operator kann Reise-Status hinzufügen."""
        return request.user.has_perm('api.add_grouptravelstatus')
    
    def has_change_permission(self, request, obj=None):
        """Operator kann nur Reise-Status für verwaltete Gruppen bearbeiten."""
        if obj is None:
            return request.user.has_perm('api.change_grouptravelstatus')
        if request.user.is_superuser:
            return True
        managed_group_ids = get_operator_managed_group_ids(request.user)
        return obj.group.id in managed_group_ids
    
    def has_delete_permission(self, request, obj=None):
        """Operator kann nur Reise-Status für verwaltete Gruppen löschen."""
        if obj is None:
            return request.user.has_perm('api.delete_grouptravelstatus')
        if request.user.is_superuser:
            return True
        managed_group_ids = get_operator_managed_group_ids(request.user)
        return obj.group.id in managed_group_ids
    
    def get_form(self, request, obj=None, **kwargs):
        """Filter group and track fields for operators; inline admin nav links."""
        form = super().get_form(request, obj, **kwargs)
        if not request.user.is_superuser:
            managed_group_ids = get_operator_managed_group_ids(request.user)
            if 'group' in form.base_fields:
                form.base_fields['group'].queryset = Group.objects.filter(
                    id__in=managed_group_ids
                )
            if 'track' in form.base_fields:
                form.base_fields['track'].queryset = TravelTrack.objects.filter(
                    group_statuses__group__id__in=managed_group_ids
                ).distinct()

        if 'group' in form.base_fields:
            group_id = obj.group_id if obj else None
            _mcc_attach_group_admin_nav_link(
                form.base_fields['group'],
                group_id,
                label=_("Gruppe öffnen →"),
                link_id="mcc-nav-link-gts-group",
            )

        if 'track' in form.base_fields:
            track_id = obj.track_id if obj else None
            _mcc_attach_admin_nav_link(
                form.base_fields['track'],
                track_id,
                label=_("Route öffnen →"),
                link_id="mcc-nav-link-gts-track",
                change_url_name="admin:api_traveltrack_change",
            )

        return form
    
    def leaf_groups_contributions_display(self, obj):
        """Display leaf groups contributions as a table."""
        if not obj or not obj.pk:
            return _("Speichern Sie zuerst den Reisestatus, um die Leaf-Gruppen Beiträge anzuzeigen.")
        
        parent_group = obj.group
        track = obj.track
        
        # Get all leaf groups of the parent group
        leaf_groups = parent_group.get_leaf_groups()
        if not leaf_groups:
            return _("Diese Gruppe hat keine Leaf-Gruppen.")
        
        # Get contributions for all leaf groups
        contributions = LeafGroupTravelContribution.objects.filter(
            track=track,
            leaf_group__in=leaf_groups
        ).select_related('leaf_group').order_by('-current_travel_velos', 'leaf_group__name')
        
        if not contributions.exists():
            return _("Noch keine Beiträge von Leaf-Gruppen vorhanden.")
        
        # Build HTML table
        html = '<table style="width: 100%; border-collapse: collapse;">'
        html += '<thead><tr style="background-color: #f8f9fa; border-bottom: 2px solid #dee2e6;">'
        html += f'<th style="padding: 8px; text-align: left; border: 1px solid #dee2e6;">{_("Rang")}</th>'
        html += f'<th style="padding: 8px; text-align: left; border: 1px solid #dee2e6;">{_("Leaf-Gruppe")}</th>'
        html += f'<th style="padding: 8px; text-align: right; border: 1px solid #dee2e6;">{_("Beitrag (Velos)")}</th>'
        html += f'<th style="padding: 8px; text-align: right; border: 1px solid #dee2e6;">{_("Anteil")}</th>'
        html += '</tr></thead><tbody>'
        
        parent_velos = int(obj.current_travel_velos or 0)
        goal_velos = get_track_goal_velos(track)
        if goal_velos > 0 and parent_velos > goal_velos:
            parent_velos = goal_velos

        for rank, contrib in enumerate(contributions, start=1):
            # Medal emoji for top 3
            rank_display = ""
            if rank == 1:
                rank_display = "🥇 1"
            elif rank == 2:
                rank_display = "🥈 2"
            elif rank == 3:
                rank_display = "🥉 3"
            else:
                rank_display = str(rank)
            
            contribution_velos = int(contrib.current_travel_velos or 0)
            if goal_velos > 0 and contribution_velos > goal_velos:
                contribution_velos = goal_velos

            # Calculate percentage
            percentage = ""
            if parent_velos > 0:
                pct = (contribution_velos / parent_velos) * 100
                percentage = f"{pct:.1f}%"
            else:
                percentage = "0,0%"

            html += '<tr>'
            html += f'<td style="padding: 8px; border: 1px solid #dee2e6;">{rank_display}</td>'
            html += f'<td style="padding: 8px; border: 1px solid #dee2e6;">{contrib.leaf_group.name}</td>'
            html += f'<td style="padding: 8px; text-align: right; border: 1px solid #dee2e6;">{format_velos_de(contribution_velos)} Velos</td>'
            html += f'<td style="padding: 8px; text-align: right; border: 1px solid #dee2e6;">{percentage}</td>'
            html += '</tr>'
        
        html += '</tbody></table>'
        return mark_safe(html)
    leaf_groups_contributions_display.short_description = _("Leaf-Gruppen Beiträge (Ranking)")

    def current_travel_distance_display(self, obj):
        """Display current_travel_distance with German format (comma decimal)."""
        if obj.current_travel_distance is None:
            return format_km_de(0)
        return format_km_de(obj.current_travel_distance)
    current_travel_distance_display.short_description = _("Aktuelle Reise-Distanz (km)")
    current_travel_distance_display.admin_order_field = 'current_travel_distance'
    
    def abort_trip_action(self, obj):
        """Display abort trip button if group has travel kilometers."""
        if not obj or not obj.pk:
            return ""
        
        if obj.current_travel_distance and obj.current_travel_distance > 0:
            from django.urls import reverse
            abort_url = reverse('admin:api_grouptravelstatus_abort_trip', args=[obj.pk])
            return mark_safe(
                f'<a href="{abort_url}" class="button" '
                f'onclick="return confirm(\'{_("Möchten Sie die Reise für diese Gruppe wirklich abbrechen? Die aktuellen Reisekilometer ({}) gehen verloren.").format(format_km_de(obj.current_travel_distance))}\');">'
                f'{_("Reise abbrechen")}</a>'
            )
        return ""
    abort_trip_action.short_description = _("Aktionen")
    
    def get_urls(self):
        """Add custom URL for abort trip action."""
        from django.urls import path
        urls = super().get_urls()
        custom_urls = [
            path('<path:object_id>/abort_trip/', self.admin_site.admin_view(self.abort_trip_view), name='api_grouptravelstatus_abort_trip'),
        ]
        return custom_urls + urls
    
    def abort_trip_view(self, request, object_id):
        """Custom view to abort a trip for a group with confirmation."""
        from django.shortcuts import redirect, render
        from django.contrib import messages
        from api.models import TravelHistory
        from django.utils import timezone
        
        try:
            status = GroupTravelStatus.objects.get(pk=object_id)
        except GroupTravelStatus.DoesNotExist:
            messages.error(request, _("Reisestatus nicht gefunden."))
            return redirect('admin:api_grouptravelstatus_changelist')
        
        # Check permission for operators
        if not request.user.is_superuser:
            managed_group_ids = get_operator_managed_group_ids(request.user)
            if status.group.id not in managed_group_ids:
                messages.error(request, _("Sie haben keine Berechtigung, diese Reise abzubrechen."))
                return redirect('admin:api_grouptravelstatus_changelist')
        
        if request.method == 'POST':
            # Confirmed - abort the trip
            # Note: TravelHistory entry will be created by pre_delete signal,
            # but we create it explicitly here to ensure action_type is 'aborted'
            if status.current_travel_distance and status.current_travel_distance > 0:
                # Find the most recent 'assigned' entry for this track/group to get the correct start_time
                # This ensures we link to the correct trip instance when a track is run multiple times
                assigned_entry = TravelHistory.objects.filter(
                    track=status.track,
                    group=status.group,
                    action_type='assigned'
                ).order_by('-start_time').first()
                
                # Use the start_time from the assigned entry if found, otherwise use track.start_time or current time
                abort_time = timezone.now()
                if assigned_entry:
                    start_time = assigned_entry.start_time
                else:
                    start_time = status.track.start_time or abort_time
                
                # Save to history before aborting
                TravelHistory.objects.create(
                    track=status.track,
                    group=status.group,
                    start_time=start_time,
                    end_time=abort_time,
                    total_distance_km=status.current_travel_distance,
                    action_type='aborted'
                )
            
            # Delete the travel status (removes group from trip)
            # The pre_delete signal will also create a history entry, but we've already created one above
            # To avoid duplicates, we'll skip the signal-created entry
            group_name = status.group.name
            track_name = status.track.name
            status._skip_history_creation = True  # Flag to skip signal
            status.delete()
            
            messages.success(
                request,
                _("Reise für Gruppe '{}' wurde abgebrochen. Die Gruppe kann nun einer neuen Reise zugeordnet werden.").format(group_name)
            )
            return redirect('admin:api_grouptravelstatus_changelist')
        
        # GET - Show confirmation page
        context = {
            'title': _("Reise abbrechen"),
            'status': status,
            'group_name': status.group.name,
            'track_name': status.track.name,
            'current_km': format_km_de(status.current_travel_distance) if status.current_travel_distance else format_km_de(0),
            'opts': self.model._meta,
            'has_view_permission': self.has_view_permission(request, status),
            'has_change_permission': self.has_change_permission(request, status),
            'has_delete_permission': self.has_delete_permission(request, status),
        }
        return render(request, 'admin/api/grouptravelstatus_abort_confirmation.html', context)
    
    def abort_trip_bulk_action(self, request, queryset):
        """Admin action to abort trips for selected groups."""
        from api.models import TravelHistory
        from django.utils import timezone
        from django.contrib import messages
        
        # Filter queryset for operators
        if not request.user.is_superuser:
            managed_group_ids = get_operator_managed_group_ids(request.user)
            queryset = queryset.filter(group__id__in=managed_group_ids)
        
        aborted_count = 0
        for status in queryset:
            # Note: TravelHistory entry will be created by pre_delete signal,
            # but we create it explicitly here to ensure action_type is 'aborted'
            if status.current_travel_distance and status.current_travel_distance > 0:
                # Find the most recent 'assigned' entry for this track/group to get the correct start_time
                # This ensures we link to the correct trip instance when a track is run multiple times
                assigned_entry = TravelHistory.objects.filter(
                    track=status.track,
                    group=status.group,
                    action_type='assigned'
                ).order_by('-start_time').first()
                
                # Use the start_time from the assigned entry if found, otherwise use track.start_time or current time
                abort_time = timezone.now()
                if assigned_entry:
                    start_time = assigned_entry.start_time
                else:
                    start_time = status.track.start_time or abort_time
                
                # Save to history before aborting
                TravelHistory.objects.create(
                    track=status.track,
                    group=status.group,
                    start_time=start_time,
                    end_time=abort_time,
                    total_distance_km=status.current_travel_distance,
                    action_type='aborted'
                )
            # Skip signal-created entry to avoid duplicates
            status._skip_history_creation = True
            status.delete()
            aborted_count += 1
        
        messages.success(
            request,
            _("{} Reise(n) wurde(n) abgebrochen. Die Gruppen können nun neuen Reisen zugeordnet werden.").format(aborted_count)
        )
    abort_trip_bulk_action.short_description = _("Ausgewählte Reisen abbrechen")

@admin.register(TravelHistory)
class TravelHistoryAdmin(admin.ModelAdmin):
    list_display = ('track', 'group_display', 'action_type', 'start_time', 'end_time', 'total_distance_km_display', 'travel_duration_display', 'created_at')
    list_filter = (
        ('track', OperatorManagedTravelTrackFieldListFilter),
        ('group', OperatorManagedGroupFieldListFilter),
        'action_type', 'start_time', 'end_time',
    )
    search_fields = ('track__name', 'group__name')
    readonly_fields = ('track', 'group', 'action_type', 'start_time', 'end_time', 'total_distance_km', 'created_at', 'travel_duration_display')
    date_hierarchy = 'end_time'
    
    def group_display(self, obj):
        """Display only the group name without group type."""
        if obj and obj.group:
            return obj.group.name
        return "-"
    group_display.short_description = _("Gruppe")
    group_display.admin_order_field = 'group__name'
    
    def get_queryset(self, request):
        """Filter travel history based on operator permissions."""
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        # Nur Reise-Historie für verwaltete Gruppen
        managed_group_ids = get_operator_managed_group_ids(request.user)
        return qs.filter(group__id__in=managed_group_ids)
    
    def has_add_permission(self, request):
        """Prevent adding new history entries."""
        return False
    
    def has_change_permission(self, request, obj=None):
        """Prevent editing history entries."""
        return False

    def total_distance_km_display(self, obj):
        """Display total_distance_km with German format (comma decimal)."""
        if obj.total_distance_km is None:
            return format_km_de(0)
        return format_km_de(obj.total_distance_km)
    total_distance_km_display.short_description = _("Gesammelte Kilometer")
    total_distance_km_display.admin_order_field = 'total_distance_km'
    
    def travel_duration_display(self, obj):
        """Display travel duration from start_time to end_time."""
        if not obj.start_time or not obj.end_time:
            return "-"
        
        travel_duration = obj.end_time - obj.start_time
        total_seconds = int(travel_duration.total_seconds())
        days = total_seconds // 86400
        hours = (total_seconds % 86400) // 3600
        minutes = (total_seconds % 3600) // 60
        seconds = total_seconds % 60
        
        # Format: Tage:Stunden:Minuten:Sekunden
        if days > 0:
            return f"{days}:{hours:02d}:{minutes:02d}:{seconds:02d}"
        else:
            return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    travel_duration_display.short_description = _("Reisezeit")

@admin.register(GroupMilestoneAchievement)
class GroupMilestoneAchievementAdmin(admin.ModelAdmin):
    list_display = ('leaf_group_display', 'top_group_display', 'milestone_display', 'track', 'reached_at', 'reward_text', 'is_redeemed', 'redeemed_at', 'redeem_reward_action')
    list_filter = (
        ('track', OperatorManagedTravelTrackFieldListFilter),
        ('group', OperatorManagedGroupFieldListFilter),
        ('milestone', OperatorManagedMilestoneFieldListFilter),
        'is_redeemed', 'reached_at', 'redeemed_at',
    )
    search_fields = ('group__name', 'milestone__name', 'track__name', 'reward_text')
    readonly_fields = ('group', 'milestone_display_detail', 'track', 'reached_at', 'reached_distance', 'reward_text', 'redeemed_at', 'redeem_reward_action')
    date_hierarchy = 'reached_at'
    
    fieldsets = (
        (_("Erreichung"), {
            'fields': ('group', 'milestone_display_detail', 'track', 'reached_at', 'reached_distance'),
            'description': _("Diese Informationen sind historische Daten und können nicht mehr geändert werden. "
                           "Die 'Gruppe' ist die Leaf-Gruppe (z.B. Klasse), die den Meilenstein erreicht hat. "
                           "Die 'Erreichte Distanz' ist die Reise-Distanz dieser Leaf-Gruppe zum Zeitpunkt des Erreichens.")
        }),
        (_("Belohnung"), {
            'fields': ('reward_text', 'is_redeemed', 'redeemed_at'),
            'description': _("Die Belohnung wurde zum Zeitpunkt des Erreichens des Meilensteins gespeichert und bleibt unverändert, auch wenn die Meilenstein-Belohnung später geändert wird.")
        }),
    )
    
    def get_queryset(self, request):
        """
        Filter milestone achievements based on operator permissions.
        
        Prüft für jeden Meilenstein, ob seine Gruppe tatsächlich zur TOP-Gruppe des Operators gehört,
        indem die Parent-Hierarchie bis zur TOP-Gruppe geprüft wird.
        """
        if request.user.is_superuser:
            return super().get_queryset(request)
        
        # Hole die TOP-Gruppen des Operators (die direkt zugewiesenen Gruppen)
        managed_top_groups = request.user.managed_groups.all()
        if not managed_top_groups.exists():
            return GroupMilestoneAchievement.objects.none()
        
        top_group_ids = set(managed_top_groups.values_list('id', flat=True))
        
        # Lade alle Meilensteine mit ihren Gruppen
        # WICHTIG: Verwende GroupMilestoneAchievement.objects direkt, nicht super().get_queryset()
        all_achievements = list(GroupMilestoneAchievement.objects.select_related('group', 'milestone', 'track'))
        
        if not all_achievements:
            return GroupMilestoneAchievement.objects.none()
        
        # Lade alle Gruppen mit ihren vollständigen Parent-Hierarchien
        all_group_ids = {achievement.group_id for achievement in all_achievements}
        
        # Lade alle Gruppen mit ihren Parent-Beziehungen
        # WICHTIG: Wir müssen die Parent-Hierarchie vollständig laden
        groups_dict = {}
        groups_to_load = set(all_group_ids)
        
        # Lade alle Gruppen rekursiv (auch Parent-Gruppen)
        while groups_to_load:
            loaded_groups = Group.objects.filter(id__in=groups_to_load).select_related('parent')
            groups_to_load = set()
            
            for group in loaded_groups:
                groups_dict[group.id] = group
                # Wenn die Gruppe einen Parent hat, den wir noch nicht geladen haben, lade ihn auch
                if group.parent_id and group.parent_id not in groups_dict:
                    groups_to_load.add(group.parent_id)
        
        # Prüfe für jeden Meilenstein, ob seine Gruppe zu einer TOP-Gruppe gehört
        valid_achievement_ids = []
        
        for achievement in all_achievements:
            group_id = achievement.group_id
            
            if group_id not in groups_dict:
                # Gruppe nicht gefunden - überspringe
                continue
            
            # Prüfe rekursiv die Parent-Hierarchie nach oben
            current_group = groups_dict[group_id]
            visited = set()
            belongs_to_top = False
            
            while current_group and current_group.id not in visited:
                visited.add(current_group.id)
                
                # Wenn die aktuelle Gruppe eine TOP-Gruppe ist, gehört die ursprüngliche Gruppe dazu
                if current_group.id in top_group_ids:
                    belongs_to_top = True
                    break
                
                # Gehe zur Parent-Gruppe
                if current_group.parent_id and current_group.parent_id in groups_dict:
                    current_group = groups_dict[current_group.parent_id]
                else:
                    # Keine Parent-Gruppe mehr oder Gruppe nicht gefunden
                    break
            
            if belongs_to_top:
                valid_achievement_ids.append(achievement.id)
        
        # Wenn keine gültigen Meilensteine gefunden wurden, gib leeren QuerySet zurück
        if not valid_achievement_ids:
            return GroupMilestoneAchievement.objects.none()
        
        # Filtere nach den validierten Meilenstein-IDs
        # WICHTIG: Verwende GroupMilestoneAchievement.objects direkt
        return GroupMilestoneAchievement.objects.filter(
            id__in=valid_achievement_ids
        ).select_related('group', 'milestone', 'track')
    
    def has_change_permission(self, request, obj=None):
        """Operator kann Meilensteinerfolge bearbeiten (z.B. is_redeemed setzen)."""
        if obj is None:
            return request.user.has_perm('api.change_groupmilestoneachievement')
        if request.user.is_superuser:
            return True
        managed_group_ids = get_operator_managed_group_ids(request.user)
        return obj.group.id in managed_group_ids
    
    def get_readonly_fields(self, request, obj=None):
        """is_redeemed is editable for operators, redeemed_at is readonly."""
        readonly = list(self.readonly_fields)
        # is_redeemed is editable, so remove it from readonly if present
        if 'is_redeemed' in readonly:
            readonly.remove('is_redeemed')
        return readonly

    def leaf_group_display(self, obj):
        """Display the leaf group (the group that actually reached the milestone)."""
        if obj and obj.group:
            return obj.group.name
        return "-"
    leaf_group_display.short_description = _("Gruppe")
    leaf_group_display.admin_order_field = 'group__name'
    
    def top_group_display(self, obj):
        """Display the top parent group (root group in hierarchy)."""
        if obj and obj.group:
            return obj.group.top_parent_name
        return "-"
    top_group_display.short_description = _("Top-Gruppe")
    top_group_display.admin_order_field = 'group__name'
    
    def milestone_display(self, obj):
        """Display milestone name without distance."""
        if obj and obj.milestone:
            return obj.milestone.name
        return "-"
    milestone_display.short_description = _("Meilenstein")
    milestone_display.admin_order_field = 'milestone__name'
    
    def milestone_display_detail(self, obj):
        """Display milestone name without distance in detail view."""
        if obj and obj.milestone:
            return obj.milestone.name
        return "-"
    milestone_display_detail.short_description = _("Meilenstein")
    
    def group_path_display(self, obj):
        """Display the full group path from top to leaf group."""
        if not obj or not obj.group:
            return "-"
        
        # Build path from leaf to top, then reverse
        path_parts = []
        visited = set()
        current = obj.group
        
        # Collect all groups from leaf to top
        while current and current.id not in visited:
            visited.add(current.id)
            path_parts.append(current.name)
            if current.parent:
                current = current.parent
            else:
                break
        
        # Reverse to show top to leaf
        path_parts.reverse()
        
        return " > ".join(path_parts) if path_parts else obj.group.name
    group_path_display.short_description = _("Gruppen-Pfad")
    
    def reached_distance_display(self, obj):
        """Display reached_distance with German format (comma decimal)."""
        if obj.reached_distance is not None:
            return format_km_de(obj.reached_distance)
        return format_km_de(0)
    reached_distance_display.short_description = _("Erreichte Distanz (km)")
    reached_distance_display.admin_order_field = 'reached_distance'
    
    def redeem_reward_action(self, obj):
        """Display button to redeem reward if not already redeemed."""
        if not obj or not obj.pk:
            return ""
        
        # Only show button if reward exists and is not yet redeemed
        if obj.reward_text and obj.reward_text.strip() and not obj.is_redeemed:
            from django.urls import reverse
            redeem_url = reverse('admin:api_groupmilestoneachievement_redeem_reward', args=[obj.pk])
            return mark_safe(
                f'<a href="{redeem_url}" class="button" '
                f'onclick="return confirm(\'{_("Möchten Sie die Belohnung wirklich einlösen?")}\');" '
                f'style="white-space: nowrap; padding: 4px 8px; font-size: 11px; line-height: 1.2;">'
                f'{_("Einlösen")}</a>'
            )
        elif obj.is_redeemed:
            return mark_safe(f'<span style="color: #28a745; white-space: nowrap;">✓ {_("Eingelöst")}</span>')
        elif not obj.reward_text or not obj.reward_text.strip():
            return mark_safe('<span style="color: #6c757d;">-</span>')
        return ""
    redeem_reward_action.short_description = _("Aktionen")
    
    def get_urls(self):
        """Add custom URL for redeem reward action."""
        from django.urls import path
        urls = super().get_urls()
        custom_urls = [
            path('<path:object_id>/redeem_reward/', self.admin_site.admin_view(self.redeem_reward_view), name='api_groupmilestoneachievement_redeem_reward'),
        ]
        return custom_urls + urls
    
    def redeem_reward_view(self, request, object_id):
        """Custom view to redeem a milestone reward."""
        from django.shortcuts import redirect
        from django.contrib import messages
        from api.models import GroupMilestoneAchievement
        from django.utils import timezone
        from django.db import transaction
        
        try:
            achievement = GroupMilestoneAchievement.objects.get(pk=object_id)
        except GroupMilestoneAchievement.DoesNotExist:
            messages.error(request, _("Meilenstein-Erreichung nicht gefunden."))
            return redirect('admin:api_groupmilestoneachievement_changelist')
        
        # Check permission for operators
        if not request.user.is_superuser:
            managed_group_ids = get_operator_managed_group_ids(request.user)
            if achievement.group.id not in managed_group_ids:
                messages.error(request, _("Sie haben keine Berechtigung, diese Belohnung einzulösen."))
                return redirect('admin:api_groupmilestoneachievement_changelist')
        
        if request.method == 'POST':
            # Check if already redeemed
            if achievement.is_redeemed:
                messages.warning(request, _("Die Belohnung wurde bereits eingelöst."))
                return redirect('admin:api_groupmilestoneachievement_change', object_id)
            
            # Check if reward exists
            if not achievement.reward_text or achievement.reward_text.strip() == '':
                messages.warning(request, _("Keine Belohnung für diesen Meilenstein definiert."))
                return redirect('admin:api_groupmilestoneachievement_change', object_id)
            
            # Redeem the reward
            with transaction.atomic():
                achievement.is_redeemed = True
                achievement.redeemed_at = timezone.now()
                achievement.save()
            
            messages.success(request, _("Belohnung erfolgreich eingelöst."))
            logger.info(f"[redeem_reward_view] Reward redeemed for achievement {object_id} (group: {achievement.group.name}, milestone: {achievement.milestone.name})")
            return redirect('admin:api_groupmilestoneachievement_change', object_id)
        
        # GET - Show confirmation page
        from django.shortcuts import render
        context = {
            'title': _("Belohnung einlösen"),
            'achievement': achievement,
            'opts': self.model._meta,
            'has_view_permission': self.has_view_permission(request, achievement),
            'has_change_permission': self.has_change_permission(request, achievement),
        }
        return render(request, 'admin/api/groupmilestoneachievement_redeem_confirmation.html', context)

class EventAdminForm(forms.ModelForm):
    """Custom form for Event admin with required top_group for operators."""
    
    class Meta:
        model = Event
        fields = '__all__'
    
    def __init__(self, *args, **kwargs):
        # Extract request from kwargs if available (passed by admin)
        self.request = kwargs.pop('request', None)
        super().__init__(*args, **kwargs)
        instance = kwargs.get('instance', None)
        
        # Für Operatoren: top_group ist required und nur TOP-Gruppen anzeigen
        if self.request and not self.request.user.is_superuser and 'top_group' in self.fields:
            # Hole die TOP-Gruppen des Operators (die direkt zugewiesenen Gruppen)
            managed_top_groups = self.request.user.managed_groups.all()
            if managed_top_groups.exists():
                # Nur TOP-Gruppen anzeigen, die der Operator verwaltet
                queryset = managed_top_groups.filter(is_visible=True).order_by('name')
                # Für bestehende Events: Stelle sicher, dass die aktuelle top_group im Queryset ist
                if instance and instance.pk and instance.top_group_id:
                    if not queryset.filter(id=instance.top_group_id).exists():
                        from django.db.models import Q
                        queryset = queryset | Group.objects.filter(id=instance.top_group_id)
                self.fields['top_group'].queryset = queryset
                self.fields['top_group'].required = True
                self.fields['top_group'].help_text = _(
                    "Wählen Sie eine TOP-Gruppe aus. Ein Event muss immer einer TOP-Gruppe zugeordnet werden, "
                    "damit Sie es nach dem Speichern sehen können."
                )
            else:
                # Falls der Operator keine TOP-Gruppen hat, leeres Queryset
                # Aber für bestehende Events: Zeige die aktuelle top_group an
                if instance and instance.pk and instance.top_group_id:
                    self.fields['top_group'].queryset = Group.objects.filter(id=instance.top_group_id)
                else:
                    self.fields['top_group'].queryset = Group.objects.none()
                self.fields['top_group'].required = True
        elif self.request and self.request.user.is_superuser and 'top_group' in self.fields:
            # Für Superuser: Nur TOP-Gruppen anzeigen (Gruppen ohne Parent)
            queryset = Group.objects.filter(
                parent__isnull=True,
                is_visible=True
            ).order_by('name')
            # Für bestehende Events: Stelle sicher, dass die aktuelle top_group im Queryset ist
            if instance and instance.pk and instance.top_group_id:
                if not queryset.filter(id=instance.top_group_id).exists():
                    from django.db.models import Q
                    queryset = queryset | Group.objects.filter(id=instance.top_group_id)
            self.fields['top_group'].queryset = queryset
            self.fields['top_group'].required = True

        if "top_group" in self.fields:
            top_group_id = None
            if self.instance and self.instance.pk:
                top_group_id = self.instance.top_group_id
            _mcc_attach_group_admin_nav_link(
                self.fields["top_group"],
                top_group_id,
                label=_("TOP-Gruppe öffnen →"),
                link_id="mcc-nav-link-event-top-group",
            )

    class Media:
        js = ("admin/js/cyclist_group_link.js",)

    def clean(self):
        """Validate event data."""
        cleaned_data = super().clean()
        
        # WICHTIG: Für Operatoren muss top_group immer gesetzt sein
        if self.request and not self.request.user.is_superuser:
            top_group = cleaned_data.get('top_group')
            if not top_group:
                raise forms.ValidationError({
                    'top_group': _(
                        "Eine TOP-Gruppe muss ausgewählt werden. Ein Event muss immer einer TOP-Gruppe zugeordnet werden, "
                        "damit Sie es nach dem Speichern sehen können."
                    )
                })
            
            # Prüfe, ob die ausgewählte Gruppe tatsächlich eine TOP-Gruppe des Operators ist
            managed_top_groups = self.request.user.managed_groups.all()
            if top_group not in managed_top_groups:
                raise forms.ValidationError({
                    'top_group': _("Die ausgewählte Gruppe ist keine Ihrer verwalteten TOP-Gruppen.")
                })
        
        return cleaned_data


@admin.register(Event)
class EventAdmin(RetryOnDbLockMixin, admin.ModelAdmin):
    form = EventAdminForm
    list_display = ('name', 'event_type', 'total_distance_km_display', 'groups_count', 'is_active', 'is_visible_on_map', 'start_time', 'end_time', 'hide_after_date')
    list_editable = ('is_active', 'is_visible_on_map')
    inlines = [GroupEventStatusInline]
    fields = ('name', 'event_type', 'top_group', 'description', 'is_active', 'is_visible_on_map', 'start_time', 'end_time', 'hide_after_date', 'target_velos', 'update_interval_seconds', 'left_logo', 'right_logo')
    list_filter = ('event_type', 'is_active', 'is_visible_on_map')
    search_fields = ('name', 'description')
    actions = ['restart_event', 'save_event_to_history']
    change_form_template = 'admin/eventboard/event/change_form.html'

    can_view_related = False
    can_change_related = False
    can_add_related = False
    can_delete_related = False

    class Media:
        css = {"all": ("admin/css/group_admin.css",)}
        js = ("admin/js/cyclist_group_link.js",)
    
    def get_form(self, request, obj=None, **kwargs):
        """Override get_form to pass request to form."""
        # Get the form class from super() first (without request in kwargs)
        form_class = super().get_form(request, obj, **kwargs)
        # Now wrap the form class to pass request to __init__
        original_init = form_class.__init__
        
        def new_init(self, *args, **kwargs):
            kwargs['request'] = request
            return original_init(self, *args, **kwargs)
        
        form_class.__init__ = new_init
        return form_class
    
    def get_queryset(self, request):
        """Filter events based on operator permissions."""
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        # Nur Events, die zu verwalteten Gruppen gehören
        managed_group_ids = get_operator_managed_group_ids(request.user)
        if not managed_group_ids:
            return qs.none()
        
        # Hole die TOP-Gruppen-IDs des Operators (nur direkt zugewiesene, nicht Untergruppen)
        managed_top_group_ids = list(
            request.user.managed_groups.filter(parent__isnull=True, is_visible=True)
            .values_list('id', flat=True)
        )
        
        # Zeige Events, die:
        # 1. top_group in managed_top_group_ids haben ODER
        # 2. GroupEventStatus Einträge mit group in managed_group_ids haben ODER
        # 3. Noch keine GroupEventStatus Einträge haben (neue Events)
        #    (Wichtig: Damit ein Operator sein neu erstelltes Event sofort sehen kann,
        #     auch wenn noch keine Gruppen zugeordnet sind)
        from django.db.models import Q
        
        return qs.filter(
            Q(top_group_id__in=managed_top_group_ids) |  # Event ist TOP-Gruppe zugeordnet
            Q(group_statuses__group__id__in=managed_group_ids) |  # Event hat Gruppen aus verwalteten Gruppen
            Q(group_statuses__isnull=True)  # Events ohne zugewiesene Gruppen (neue Events)
        ).distinct()
    
    def has_add_permission(self, request):
        """Operator kann Events hinzufügen."""
        return request.user.has_perm('eventboard.add_event')
    
    def has_change_permission(self, request, obj=None):
        """Operator kann nur Events bearbeiten, die zu verwalteten Gruppen gehören oder noch keine Gruppen haben."""
        if obj is None:
            return request.user.has_perm('eventboard.change_event')
        if request.user.is_superuser:
            return True
        # Hole die TOP-Gruppen-IDs des Operators (nur direkt zugewiesene, nicht Untergruppen)
        managed_top_group_ids = list(
            request.user.managed_groups.filter(parent__isnull=True, is_visible=True)
            .values_list('id', flat=True)
        )
        managed_group_ids = get_operator_managed_group_ids(request.user)
        # Erlaube Bearbeitung, wenn:
        # 1. Event hat top_group in managed_top_group_ids ODER
        # 2. Event hat Gruppen aus verwalteten Gruppen ODER
        # 3. Event hat noch keine Gruppen (neue Events, damit Operatoren Gruppen hinzufügen können)
        if obj.top_group_id and obj.top_group_id in managed_top_group_ids:
            return True  # Event ist TOP-Gruppe zugeordnet
        if not obj.group_statuses.exists():
            return True  # Neue Events ohne Gruppen können bearbeitet werden
        return obj.group_statuses.filter(group__id__in=managed_group_ids).exists()
    
    def has_delete_permission(self, request, obj=None):
        """Operator kann nur Events löschen, die zu verwalteten Gruppen gehören."""
        if obj is None:
            return request.user.has_perm('eventboard.delete_event')
        if request.user.is_superuser:
            return True
        # Hole die TOP-Gruppen-IDs des Operators (nur direkt zugewiesene, nicht Untergruppen)
        managed_top_group_ids = list(
            request.user.managed_groups.filter(parent__isnull=True, is_visible=True)
            .values_list('id', flat=True)
        )
        managed_group_ids = get_operator_managed_group_ids(request.user)
        # Erlaube Löschen, wenn:
        # 1. Event hat top_group in managed_top_group_ids ODER
        # 2. Event hat Gruppen aus verwalteten Gruppen
        if obj.top_group_id and obj.top_group_id in managed_top_group_ids:
            return True  # Event ist TOP-Gruppe zugeordnet
        return obj.group_statuses.filter(group__id__in=managed_group_ids).exists()

    def total_distance_km_display(self, obj):
        """Display total kilometers collected in this event with German format."""
        total = obj.get_total_distance_km()
        if total is None:
            return format_km_de(0)
        return format_km_de(total)
    total_distance_km_display.short_description = _("Gesamtkilometer")
    
    def groups_count(self, obj):
        """Display the number of groups assigned to this event."""
        count = obj.group_statuses.count()
        return count
    groups_count.short_description = _("Zugeordnete Gruppen")
    groups_count.admin_order_field = 'group_statuses'

    def save_event_to_history(self, request, queryset):
        """Save event progress to history and reset event statuses."""
        # Filter queryset for operators
        if not request.user.is_superuser:
            managed_group_ids = get_operator_managed_group_ids(request.user)
            queryset = queryset.filter(group_statuses__group__id__in=managed_group_ids).distinct()
        
        count = 0
        for event in queryset:
            event.save_event_to_history()
            count += 1
        self.message_user(request, _("{} Event(s) wurden in die Historie gespeichert und zurückgesetzt.").format(count))
    save_event_to_history.short_description = _("Event(s) in Historie speichern und zurücksetzen")

    def get_urls(self):
        """Add custom URLs for restart_event and save_history actions."""
        from django.urls import path
        urls = super().get_urls()
        custom_urls = [
            path('<path:object_id>/restart/', self.admin_site.admin_view(self.restart_event_view), name='eventboard_event_restart'),
            path('<path:object_id>/save_history/', self.admin_site.admin_view(self.save_history_view), name='eventboard_event_save_history'),
        ]
        return custom_urls + urls

    def restart_event(self, request, queryset):
        """Restart selected events by resetting all event statuses."""
        # Filter queryset for operators
        if not request.user.is_superuser:
            managed_group_ids = get_operator_managed_group_ids(request.user)
            queryset = queryset.filter(group_statuses__group__id__in=managed_group_ids).distinct()
        
        count = 0
        for event in queryset:
            # Save current state to history before restarting
            event.save_event_to_history()
            # Restart the event
            event.restart_event()
            count += 1
        self.message_user(request, _("{} Event(s) wurden zurückgesetzt. Vorheriger Fortschritt wurde in die Historie gespeichert.").format(count), messages.SUCCESS)
    restart_event.short_description = _("Event(s) zurücksetzen und in Historie speichern")
    
    def restart_event_view(self, request, object_id):
        """Custom view to restart a single event from detail page."""
        from django.shortcuts import redirect
        from django.contrib import messages
        obj = self.get_object(request, object_id)
        if obj:
            # Check permission for operators
            if not request.user.is_superuser:
                managed_group_ids = get_operator_managed_group_ids(request.user)
                if not obj.group_statuses.filter(group__id__in=managed_group_ids).exists():
                    messages.error(request, _("Sie haben keine Berechtigung, dieses Event zurückzusetzen."))
                    return redirect('admin:eventboard_event_changelist')
            # Save to history and restart
            obj.save_event_to_history()
            obj.restart_event()
            self.message_user(request, _("Event wurde zurückgesetzt. Vorheriger Fortschritt wurde in die Historie gespeichert."), messages.SUCCESS)
        return redirect('admin:eventboard_event_change', object_id)

    def save_history_view(self, request, object_id):
        """Custom view to save event history from detail page."""
        from django.shortcuts import redirect
        from django.contrib import messages
        obj = self.get_object(request, object_id)
        if obj:
            # Check permission for operators
            if not request.user.is_superuser:
                managed_group_ids = get_operator_managed_group_ids(request.user)
                if not obj.group_statuses.filter(group__id__in=managed_group_ids).exists():
                    messages.error(request, _("Sie haben keine Berechtigung, dieses Event in die Historie zu speichern."))
                    return redirect('admin:eventboard_event_changelist')
            obj.save_event_to_history()
            self.message_user(request, _("Event wurde in die Historie gespeichert und zurückgesetzt."), messages.SUCCESS)
        return redirect('admin:eventboard_event_change', object_id)

# TravelHistory registration moved to after TravelTrack

@admin.register(EventHistory)
class EventHistoryAdmin(admin.ModelAdmin):
    list_display = ('event', 'group', 'start_time', 'end_time', 'total_velos_display', 'best_leaf_group_display', 'best_leaf_group_goal_reached_at_display', 'created_at')
    list_filter = (
        'event',
        ('group', OperatorManagedGroupFieldListFilter),
        'start_time', 'end_time',
    )
    search_fields = ('event__name', 'group__name', 'best_leaf_group__name')
    readonly_fields = ('event', 'group', 'start_time', 'end_time', 'total_velos', 'best_leaf_group', 'best_leaf_group_goal_reached_at', 'created_at')
    date_hierarchy = 'end_time'
    
    def best_leaf_group_display(self, obj):
        """Display best leaf group."""
        if obj and obj.best_leaf_group:
            return obj.best_leaf_group.name
        return _("Keine")
    best_leaf_group_display.short_description = _("Beste Leaf-Gruppe")
    
    def best_leaf_group_goal_reached_at_display(self, obj):
        """Display when best leaf group reached the goal."""
        if obj and obj.best_leaf_group_goal_reached_at:
            # Convert to current timezone for display
            from django.utils import timezone as tz_utils
            from datetime import timezone as dt_timezone
            
            goal_reached_dt = obj.best_leaf_group_goal_reached_at
            # If naive, assume it's UTC (as stored in DB)
            if goal_reached_dt.tzinfo is None:
                goal_reached_dt = tz_utils.make_aware(goal_reached_dt, dt_timezone.utc)
            
            # Convert to current timezone
            current_tz = tz_utils.get_current_timezone()
            if goal_reached_dt.tzinfo != current_tz:
                goal_reached_dt = goal_reached_dt.astimezone(current_tz)
            
            return goal_reached_dt.strftime('%d.%m.%Y %H:%M')
        return _("Noch nicht erreicht")
    best_leaf_group_goal_reached_at_display.short_description = _("Ziel erreicht am (Beste Leaf-Gruppe)")
    
    def get_queryset(self, request):
        """Filter event history based on operator permissions."""
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        # Nur Event-Historie für verwaltete Gruppen
        managed_group_ids = get_operator_managed_group_ids(request.user)
        return qs.filter(group__id__in=managed_group_ids)
    
    def has_add_permission(self, request):
        """Prevent adding new history entries."""
        return False
    
    def has_change_permission(self, request, obj=None):
        """Prevent editing history entries."""
        return False
    
    def has_delete_permission(self, request, obj=None):
        """Allow deleting history entries (analog to TravelHistory)."""
        if request.user.is_superuser:
            return True
        # First check if user has the generic delete permission
        if not request.user.has_perm('eventboard.delete_eventhistory'):
            return False
        # If obj is None, return True if user has permission
        if obj is None:
            return True
        # For specific objects, also check if group is in managed groups
        managed_group_ids = get_operator_managed_group_ids(request.user)
        return obj.group.id in managed_group_ids

    def total_velos_display(self, obj):
        """Display total_velos with German format."""
        if obj is None or obj.total_velos is None:
            return format_velos_de(0)
        return f"{format_velos_de(obj.total_velos)} Velos"
    total_velos_display.short_description = _("Gesammelte Velos")
    total_velos_display.admin_order_field = 'total_velos'

@admin.register(HourlyMetric)
class HourlyMetricAdmin(admin.ModelAdmin):
    list_display = ('timestamp', 'cyclist', 'distance_km_display', 'velos', 'energy_wh', 'device', 'group_at_time')
    readonly_fields = ('device', 'cyclist', 'timestamp', 'distance_km', 'velos', 'energy_wh', 'group_at_time')
    list_filter = (
        'timestamp',
        'device',
        ('cyclist', OperatorManagedCyclistFieldListFilter),
        ('group_at_time', OperatorManagedGroupFieldListFilter),
    )
    search_fields = ('cyclist__user_id', 'cyclist__id_tag', 'device__name')
    
    def has_module_permission(self, request):
        """Verstecke diese Admin-Klasse für Operatoren."""
        if request.user.is_superuser:
            return True
        return False
    date_hierarchy = 'timestamp'
    list_per_page = 50
    
    def get_search_results(self, request, queryset, search_term):
        """Custom search that handles nullable ForeignKey relationships."""
        # Only perform search if search_term is provided
        if not search_term:
            return queryset, False
        
        from django.db.models import Q
        
        # Build search query manually to avoid ForeignKey lookup issues
        search_queries = Q()
        
        # Search in cyclist fields
        search_queries |= Q(cyclist__user_id__icontains=search_term)
        search_queries |= Q(cyclist__id_tag__icontains=search_term)
        
        # Search in device name
        search_queries |= Q(device__name__icontains=search_term)
        
        # Search in group_at_time name (nullable ForeignKey - use isnull check to avoid lookup issues)
        # Only search if group_at_time is not null
        search_queries |= Q(group_at_time__isnull=False, group_at_time__name__icontains=search_term)
        
        queryset = queryset.filter(search_queries).distinct()
        return queryset, True
    
    def distance_km_display(self, obj):
        """Display distance_km with German format (comma decimal)."""
        if obj.distance_km is None:
            return format_km_de(0)
        return format_km_de(obj.distance_km)
    distance_km_display.short_description = _("Kilometer")
    distance_km_display.admin_order_field = 'distance_km'
    
    def has_add_permission(self, request):
        """Prevent adding new history entries."""
        return False
    
    def has_change_permission(self, request, obj=None):
        """Prevent editing history entries."""
        return False
    
    def has_delete_permission(self, request, obj=None):
        """Allow deleting hourly metrics."""
        return True

# --- KIOSK MANAGEMENT ---
class KioskPlaylistEntryInline(admin.TabularInline):
    """Inline admin for playlist entries with drag-and-drop ordering support."""
    model = KioskPlaylistEntry
    extra = 0  # Don't show empty forms by default - user must click "Add another"
    fields = ('order', 'view_type', 'event_filter', 'group_filter', 'track_filter', 'display_duration', 'is_active')
    ordering = ('order', 'id')
    verbose_name = _("Playlist Entry")
    verbose_name_plural = _("Playlist Entries")
    can_delete = True
    min_num = 0  # Allow zero entries
    
    def get_extra(self, request, obj=None, **kwargs):
        """Return 0 extra forms - user must explicitly add entries."""
        return 0
    
    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        """Filter foreign key fields for operators."""
        if db_field.name == 'group_filter':
            # Für Operatoren: Nur Gruppen aus ihrer TOP-Gruppe anzeigen
            if not request.user.is_superuser:
                managed_group_ids = get_operator_managed_group_ids(request.user)
                if managed_group_ids:
                    kwargs['queryset'] = Group.objects.filter(id__in=managed_group_ids, is_visible=True)
                else:
                    kwargs['queryset'] = Group.objects.none()
        elif db_field.name == 'event_filter':
            # Für Operatoren: Nur Events aus ihrer TOP-Gruppe anzeigen
            if not request.user.is_superuser:
                managed_group_ids = get_operator_managed_group_ids(request.user)
                if managed_group_ids:
                    from eventboard.models import Event
                    from django.db.models import Q
                    # Hole die TOP-Gruppen-IDs des Operators (nur direkt zugewiesene, nicht Untergruppen)
                    managed_top_group_ids = list(
                        request.user.managed_groups.filter(parent__isnull=True, is_visible=True)
                        .values_list('id', flat=True)
                    )
                    # Zeige Events, die:
                    # 1. top_group in managed_top_group_ids haben ODER
                    # 2. GroupEventStatus Einträge mit group in managed_group_ids haben ODER
                    # 3. Noch keine GroupEventStatus Einträge haben (neue Events)
                    kwargs['queryset'] = Event.objects.filter(
                        Q(top_group_id__in=managed_top_group_ids) |  # Event ist TOP-Gruppe zugeordnet
                        Q(group_statuses__group_id__in=managed_group_ids) |  # Event hat Gruppen aus verwalteten Gruppen
                        Q(group_statuses__isnull=True)  # Events ohne zugewiesene Gruppen (neue Events)
                    ).distinct()
                else:
                    from eventboard.models import Event
                    kwargs['queryset'] = Event.objects.none()
        return super().formfield_for_foreignkey(db_field, request, **kwargs)
    
    def formfield_for_manytomany(self, db_field, request, **kwargs):
        """Use collapsible checkbox widget for track_filter field and filter for operators."""
        if db_field.name == 'track_filter':
            kwargs['widget'] = CollapsibleCheckboxSelectMultiple(attrs={'class': 'collapsible-checkbox'})
            # Für Operatoren: Nur Tracks aus ihrer TOP-Gruppe anzeigen
            if not request.user.is_superuser:
                managed_group_ids = get_operator_managed_group_ids(request.user)
                if managed_group_ids:
                    from api.models import TravelTrack
                    kwargs['queryset'] = TravelTrack.objects.filter(
                        group_statuses__group_id__in=managed_group_ids
                    ).distinct()
                else:
                    from api.models import TravelTrack
                    kwargs['queryset'] = TravelTrack.objects.none()
        return super().formfield_for_manytomany(db_field, request, **kwargs)
    
    def get_formset(self, request, obj=None, **kwargs):
        """Customize formset to ensure proper saving and auto-assign order starting from 1."""
        from django.forms.models import BaseInlineFormSet
        
        class KioskPlaylistEntryFormSet(BaseInlineFormSet):
            """Custom formset that ensures forms with view_type are saved and auto-assigns order."""
            
            def clean(self):
                """Validate formset, auto-assign order numbers, and ensure order values are unique."""
                if any(self.errors):
                    return
                
                # Get device_id from forms or instance, avoiding recursion
                device_id = None
                for form in self.forms:
                    if hasattr(form, 'instance') and form.instance and hasattr(form.instance, 'device_id'):
                        device_id = form.instance.device_id
                        break
                    elif hasattr(form, 'cleaned_data') and form.cleaned_data and 'device' in form.cleaned_data:
                        device_obj = form.cleaned_data['device']
                        if device_obj and hasattr(device_obj, 'pk'):
                            device_id = device_obj.pk
                            break
                
                # Fallback: get from parent instance if available
                if not device_id and hasattr(self, 'instance') and self.instance and self.instance.pk:
                    device_id = self.instance.pk
                
                # Get existing orders for this device
                # Use direct model query instead of related manager to avoid recursion
                if device_id:
                    from kiosk.models import KioskPlaylistEntry
                    # Exclude forms that are being deleted or updated in this formset
                    exclude_ids = []
                    for form in self.forms:
                        if hasattr(form, 'instance') and form.instance.pk:
                            # Exclude if being deleted
                            if form.cleaned_data and form.cleaned_data.get('DELETE', False):
                                exclude_ids.append(form.instance.pk)
                            # Exclude if being updated (has cleaned_data and not being deleted)
                            elif form.cleaned_data and not form.cleaned_data.get('DELETE', False):
                                exclude_ids.append(form.instance.pk)
                    
                    if exclude_ids:
                        existing_entries = KioskPlaylistEntry.objects.filter(
                            device_id=device_id
                        ).exclude(id__in=exclude_ids)
                    else:
                        existing_entries = KioskPlaylistEntry.objects.filter(
                            device_id=device_id
                        )
                    existing_orders = set(existing_entries.values_list('order', flat=True))
                else:
                    existing_orders = set()
                
                # Find the maximum order number
                max_order = max(existing_orders) if existing_orders else 0
                next_order = max(1, max_order + 1)
                
                # Get parent device for setting device on new entries
                parent_device = None
                if hasattr(self, 'instance') and self.instance:
                    parent_device = self.instance
                
                # Collect orders from forms and auto-assign for new entries
                orders = []
                for form in self.forms:
                    # Skip empty forms (forms that haven't been filled out)
                    if not form.cleaned_data:
                        continue
                    
                    # Skip forms marked for deletion
                    if form.cleaned_data.get('DELETE', False):
                        continue
                    
                    # Skip forms with errors
                    if form.errors:
                        continue
                    
                    # Ensure device is set for new entries
                    if hasattr(form, 'instance') and form.instance:
                        if not form.instance.device_id and parent_device:
                            form.instance.device = parent_device
                            # Also set in cleaned_data for Django's internal processing
                            if 'device' not in form.cleaned_data:
                                form.cleaned_data['device'] = parent_device
                    
                    # Check if this is a new form (no instance pk)
                    is_new = not hasattr(form, 'instance') or not form.instance.pk
                    
                    order = form.cleaned_data.get('order')
                    
                    # Auto-assign order for new entries
                    if is_new and (not order or order == 0):
                        # Find next available order number
                        while next_order in existing_orders or next_order in orders:
                            next_order += 1
                        order = next_order
                        form.cleaned_data['order'] = order
                        # Also update the form instance if it exists
                        if hasattr(form, 'instance'):
                            form.instance.order = order
                        next_order += 1
                    
                    if order is not None and order > 0:
                        if order in orders:
                            raise forms.ValidationError(
                                _("Die Order-Nummer {} ist bereits vergeben. Jede Order-Nummer darf nur einmal pro Gerät verwendet werden.").format(order)
                            )
                        orders.append(order)
                        existing_orders.add(order)
            
            def save(self, commit=True):
                """Override save to ensure order numbers are set correctly and handle deletions."""
                logger.info(f"KioskPlaylistEntryFormSet.save called with commit={commit}")
                logger.info(f"Total forms: {len(self.forms)}")
                
                # Log form details for debugging
                for i, form in enumerate(self.forms):
                    logger.info(f"Form {i}: has_errors={bool(form.errors)}, has_cleaned_data={bool(form.cleaned_data)}, "
                              f"instance_pk={form.instance.pk if form.instance else None}, "
                              f"is_bound={form.is_bound if hasattr(form, 'is_bound') else 'N/A'}")
                    if form.cleaned_data:
                        logger.info(f"Form {i} cleaned_data keys: {list(form.cleaned_data.keys())}")
                    if hasattr(form, 'data') and form.data:
                        # Log relevant form data
                        form_prefix = form.prefix if hasattr(form, 'prefix') else ''
                        view_type_key = f'{form_prefix}-view_type' if form_prefix else 'view_type'
                        if view_type_key in form.data:
                            logger.info(f"Form {i} raw data view_type: {form.data[view_type_key]}")
                
                # Get device from parent instance (required for new entries)
                parent_device = None
                if hasattr(self, 'instance') and self.instance:
                    parent_device = self.instance
                    logger.info(f"Parent device: {parent_device.name if parent_device else None}, PK: {parent_device.pk if parent_device else None}")
                    # Ensure parent has a PK (should be set by Django admin)
                    if not parent_device.pk and commit:
                        # This shouldn't happen, but if it does, we can't save
                        raise ValueError("Parent device must be saved before saving playlist entries")
                
                # First, manually collect instances from forms that have data
                # Django's super().save() might skip forms it considers "unchanged"
                manual_instances = []
                for i, form in enumerate(self.forms):
                    # Skip deleted forms
                    if form in self.deleted_forms:
                        logger.debug(f"Form {i}: Marked for deletion, skipping")
                        continue
                    
                    # Check if form has errors
                    if form.errors:
                        logger.warning(f"Form {i}: Has errors: {form.errors}, skipping")
                        continue
                    
                    # Get instance from form
                    instance = form.instance
                    
                    # Check if form has data - check both cleaned_data and raw POST data
                    has_data = False
                    view_type = None
                    
                    # First check cleaned_data
                    if form.cleaned_data:
                        view_type = form.cleaned_data.get('view_type')
                        if view_type:
                            has_data = True
                            logger.debug(f"Form {i}: Has cleaned_data with view_type={view_type}")
                    
                    # If no cleaned_data, check if instance has view_type set (might be set from POST)
                    if not has_data and instance:
                        # Check if instance has view_type (might be set directly)
                        if hasattr(instance, 'view_type') and instance.view_type:
                            has_data = True
                            view_type = instance.view_type
                            logger.debug(f"Form {i}: Instance has view_type={view_type}")
                        # Also check if this is an existing instance
                        elif instance.pk:
                            has_data = True
                            logger.debug(f"Form {i}: Existing instance with PK={instance.pk}")
                    
                    # If still no data, check form's initial data or POST data
                    if not has_data:
                        # Try to get from form's initial or bound data
                        if hasattr(form, 'initial') and form.initial.get('view_type'):
                            view_type = form.initial.get('view_type')
                            has_data = True
                            logger.debug(f"Form {i}: Has initial data with view_type={view_type}")
                        elif hasattr(form, 'data'):
                            # Check raw form data
                            form_prefix = form.prefix if hasattr(form, 'prefix') else ''
                            view_type_key = f'{form_prefix}-view_type' if form_prefix else 'view_type'
                            if view_type_key in form.data:
                                view_type = form.data[view_type_key]
                                if view_type:
                                    has_data = True
                                    logger.debug(f"Form {i}: Has raw data with view_type={view_type}")
                    
                    if has_data:
                        # Ensure device is set
                        if not instance.device_id and parent_device:
                            instance.device = parent_device
                            logger.debug(f"Form {i}: Set device to parent device")
                        
                        # Set view_type if we found it but it's not on the instance
                        if view_type and not instance.view_type:
                            instance.view_type = view_type
                            logger.debug(f"Form {i}: Set view_type on instance")
                        
                        # Set other fields from cleaned_data if available
                        if form.cleaned_data:
                            for field_name in ['order', 'display_duration', 'is_active', 'event_filter', 'group_filter']:
                                if field_name in form.cleaned_data and form.cleaned_data[field_name] is not None:
                                    setattr(instance, field_name, form.cleaned_data[field_name])
                        
                        manual_instances.append(instance)
                        logger.info(f"Form {i}: Added instance (PK: {instance.pk}, view_type: {instance.view_type}, device_id: {instance.device_id})")
                    else:
                        logger.debug(f"Form {i}: No data found, skipping")
                
                # Also call parent save to get Django's instances (for compatibility)
                instances = super().save(commit=False)
                logger.info(f"Parent save returned {len(instances)} instances")
                
                # Merge manual instances with Django's instances (avoid duplicates)
                all_instances = []
                seen_pks = set()
                for inst in manual_instances + instances:
                    if inst.pk:
                        if inst.pk not in seen_pks:
                            all_instances.append(inst)
                            seen_pks.add(inst.pk)
                    else:
                        # New instance - check if it's a duplicate by comparing fields
                        is_duplicate = False
                        for existing in all_instances:
                            if not existing.pk and existing.device_id == inst.device_id:
                                is_duplicate = True
                                break
                        if not is_duplicate:
                            all_instances.append(inst)
                
                instances = all_instances
                logger.info(f"Total instances to save (before device check): {len(instances)}")
                
                # Ensure device is set for all instances (required for new entries)
                # Filter out instances without device_id
                valid_instances = []
                for instance in instances:
                    if not instance.device_id and parent_device:
                        instance.device = parent_device
                    # Only include instances with device_id
                    if instance.device_id:
                        valid_instances.append(instance)
                    else:
                        logger.warning(f"Skipping playlist entry: no device_id set. Parent device PK: {parent_device.pk if parent_device else None}")
                
                instances = valid_instances
                logger.info(f"Total instances to save (after device check): {len(instances)}")
                
                if not instances:
                    logger.info("No instances to save - returning early")
                    return []
                
                try:
                    # Handle deletions first - delete marked objects
                    if commit:
                        for form in self.deleted_forms:
                            if form.instance.pk:
                                form.instance.delete()
                    
                    # Get device_id from instances or instance, avoiding recursion
                    device_id = None
                    if instances:
                        # Get device_id from first instance
                        device_id = instances[0].device_id if hasattr(instances[0], 'device_id') else None
                        logger.info(f"Got device_id from first instance: {device_id}")
                    elif parent_device and parent_device.pk:
                        # Fallback: get from parent instance
                        device_id = parent_device.pk
                        logger.info(f"Got device_id from parent device: {device_id}")
                    else:
                        logger.warning("No device_id found!")
                    
                    # Get existing orders for this device (excluding instances being deleted or updated)
                    # Use direct model query instead of related manager to avoid recursion
                    if device_id:
                        # Exclude instances that are being deleted or updated
                        deleted_ids = [form.instance.pk for form in self.deleted_forms if form.instance.pk]
                        updated_ids = [inst.id for inst in instances if inst.pk]
                        exclude_ids = deleted_ids + updated_ids
                        logger.info(f"Excluding IDs: {exclude_ids}")
                        
                        # Query directly via model to avoid recursion through related manager
                        from kiosk.models import KioskPlaylistEntry
                        if exclude_ids:
                            existing_entries = KioskPlaylistEntry.objects.filter(
                                device_id=device_id
                            ).exclude(id__in=exclude_ids)
                        else:
                            existing_entries = KioskPlaylistEntry.objects.filter(
                                device_id=device_id
                            )
                        existing_orders = set(existing_entries.values_list('order', flat=True))
                        logger.info(f"Existing orders: {existing_orders}")
                    else:
                        existing_orders = set()
                        logger.info("No device_id, using empty existing_orders")
                    
                    # Collect all orders that will be used (from existing entries)
                    used_orders = set(existing_orders)
                    
                    # First pass: collect orders from instances that already have them set
                    # and check for duplicates within the instances being saved
                    # Use index as key since instances without PK are not hashable
                    instance_orders = {}
                    for idx, instance in enumerate(instances):
                        # Get order value safely (might be None or 0)
                        current_order = getattr(instance, 'order', None)
                        if current_order and current_order > 0:
                            # Check if this order is already used by another instance in this batch
                            if current_order in instance_orders.values():
                                # Duplicate order found within batch - mark for reassignment
                                instance.order = None
                                logger.info(f"Instance {idx} has duplicate order {current_order}, marking for reassignment")
                            else:
                                instance_orders[idx] = current_order
                                # Check if order conflicts with existing entries
                                if current_order in used_orders:
                                    # Conflict with existing entry - mark for reassignment
                                    instance.order = None
                                    logger.info(f"Instance {idx} order {current_order} conflicts with existing, marking for reassignment")
                                else:
                                    used_orders.add(current_order)
                    
                    # Find the maximum order number
                    max_order = max(used_orders) if used_orders else 0
                    logger.info(f"Max order: {max_order}, used_orders: {used_orders}")
                    
                    # Second pass: auto-assign order numbers for instances that don't have one or had conflicts
                    for instance in instances:
                        current_order = getattr(instance, 'order', None)
                        if not current_order or current_order == 0:
                            # Find next available order number
                            next_order = max(1, max_order + 1)
                            while next_order in used_orders:
                                next_order += 1
                            instance.order = next_order
                            used_orders.add(next_order)
                            max_order = max(max_order, next_order)
                            logger.info(f"Assigned order {next_order} to instance (PK: {instance.pk}, view_type: {instance.view_type})")
                    
                    logger.info(f"Before commit: {len(instances)} instances ready to save")
                    for i, instance in enumerate(instances):
                        logger.debug(f"Instance {i}: PK={instance.pk}, device_id={instance.device_id}, view_type={instance.view_type}, order={instance.order}")
                except Exception as e:
                    logger.error(f"Error in order assignment logic: {e}", exc_info=True)
                    raise
                
                if commit:
                    # Save all instances in a transaction to ensure atomicity
                    try:
                        with transaction.atomic():
                            saved_instances = []
                            for instance in instances:
                                # Only save instances that have a device set and are not empty
                                if not instance.device_id:
                                    logger.warning(f"Skipping playlist entry: no device_id. Instance: {instance}")
                                    continue
                                
                                # Ensure view_type is set (required field)
                                if not instance.view_type:
                                    logger.warning(f"Skipping playlist entry: missing view_type. Device: {instance.device_id}")
                                    continue
                                
                                try:
                                    logger.info(f"Saving playlist entry: PK={instance.pk}, device_id={instance.device_id}, view_type={instance.view_type}, order={instance.order}")
                                    instance.save()
                                    saved_instances.append(instance)
                                    logger.info(f"Successfully saved playlist entry: PK={instance.pk}")
                                except Exception as e:
                                    logger.error(f"Error saving playlist entry: {e}. Instance: {instance}, device_id: {instance.device_id}, view_type: {instance.view_type}", exc_info=True)
                                    raise
                            
                            # Only save M2M if we have saved instances
                            if saved_instances:
                                logger.info(f"Saving M2M relationships for {len(saved_instances)} instances")
                                self.save_m2m()
                            else:
                                logger.warning("No instances were saved - M2M save skipped")
                    except Exception as e:
                        logger.error(f"Error in playlist formset save: {e}", exc_info=True)
                        raise
                
                return instances
        
        kwargs['formset'] = KioskPlaylistEntryFormSet
        return super().get_formset(request, obj, **kwargs)


class KioskDeviceAdminForm(forms.ModelForm):
    """Custom form for KioskDevice admin with required assigned_to_group for operators."""
    
    class Meta:
        model = KioskDevice
        fields = '__all__'
    
    def __init__(self, *args, **kwargs):
        # Extract request from kwargs if available (passed by admin)
        self.request = kwargs.pop('request', None)
        super().__init__(*args, **kwargs)
        
        # Für Operatoren: assigned_to_group ist required und nur TOP-Gruppen anzeigen
        if self.request and not self.request.user.is_superuser and 'assigned_to_group' in self.fields:
            # Hole die TOP-Gruppen des Operators (die direkt zugewiesenen Gruppen)
            managed_top_groups = self.request.user.managed_groups.all()
            if managed_top_groups.exists():
                # Nur TOP-Gruppen anzeigen, die der Operator verwaltet
                self.fields['assigned_to_group'].queryset = managed_top_groups.filter(
                    is_visible=True
                ).order_by('name')
                # Feld als required setzen
                self.fields['assigned_to_group'].required = True
                self.fields['assigned_to_group'].help_text = _(
                    "Wählen Sie eine TOP-Gruppe aus. Ein Kiosk-Gerät muss immer einer TOP-Gruppe zugeordnet werden, "
                    "damit Sie es nach dem Speichern sehen können."
                )
            else:
                # Falls der Operator keine TOP-Gruppen hat, leeres Queryset
                self.fields['assigned_to_group'].queryset = Group.objects.none()
                self.fields['assigned_to_group'].required = True
        elif self.request and self.request.user.is_superuser and 'assigned_to_group' in self.fields:
            # Für Superuser: Nur TOP-Gruppen anzeigen (Gruppen ohne Parent)
            self.fields['assigned_to_group'].queryset = Group.objects.filter(
                parent__isnull=True,
                is_visible=True
            ).order_by('name')
            # Für Superuser ist es optional (kann später gesetzt werden)
            self.fields['assigned_to_group'].required = False
    
    def clean(self):
        """Validate kiosk device data."""
        cleaned_data = super().clean()
        
        # WICHTIG: Für Operatoren muss assigned_to_group immer gesetzt sein
        if self.request and not self.request.user.is_superuser:
            assigned_to_group = cleaned_data.get('assigned_to_group')
            if not assigned_to_group:
                raise forms.ValidationError({
                    'assigned_to_group': _(
                        "Eine TOP-Gruppe muss ausgewählt werden. Ein Kiosk-Gerät muss immer einer TOP-Gruppe zugeordnet werden, "
                        "damit Sie es nach dem Speichern sehen können."
                    )
                })
            
            # Prüfe, ob die ausgewählte Gruppe tatsächlich eine TOP-Gruppe des Operators ist
            managed_top_groups = self.request.user.managed_groups.all()
            if assigned_to_group not in managed_top_groups:
                raise forms.ValidationError({
                    'assigned_to_group': _("Die ausgewählte Gruppe ist keine Ihrer verwalteten TOP-Gruppen.")
                })
        
        return cleaned_data


@admin.register(KioskDevice)
class KioskDeviceAdmin(RetryOnDbLockMixin, admin.ModelAdmin):
    form = KioskDeviceAdminForm
    list_display = ('name', 'uid', 'is_active', 'brightness', 'playlist_count', 'playlist_url', 'pending_commands_count', 'updated_at')
    list_editable = ('is_active', 'brightness')
    search_fields = ('name', 'uid')
    fieldsets = (
        (_("Device Information"), {
            'fields': ('name', 'uid', 'is_active', 'assigned_to_group')
        }),
        (_("Hardware Control"), {
            'fields': ('brightness', 'command_queue'),
            'description': _("Helligkeit: 0-100. Befehls-Warteschlange: JSON-Array mit ausstehenden Befehlen (z.B. ['RELOAD', 'SET_BRIGHTNESS:50', 'REBOOT'])")
        }),
        (_("Timestamps"), {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )
    readonly_fields = ('created_at', 'updated_at', 'command_queue')
    
    def get_form(self, request, obj=None, **kwargs):
        """Override get_form to pass request to form."""
        # Get the form class from super() first (without request in kwargs)
        form_class = super().get_form(request, obj, **kwargs)
        # Now wrap the form class to pass request to __init__
        original_init = form_class.__init__
        def __init__(self, *args, **form_kwargs):
            form_kwargs['request'] = request
            return original_init(self, *args, **form_kwargs)
        form_class.__init__ = __init__
        return form_class
    inlines = [KioskPlaylistEntryInline]
    
    def has_module_permission(self, request):
        """Kiosk Management ist für Operatoren verfügbar."""
        # Operatoren und Superuser haben Zugriff
        return request.user.is_staff
    
    def get_queryset(self, request):
        """Filter Kiosk devices based on operator permissions."""
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        
        # Für Operatoren: Nur Geräte anzeigen, die Playlist-Einträge mit group_filter
        # oder event_filter in der TOP-Gruppe des Operators haben
        managed_group_ids = get_operator_managed_group_ids(request.user)
        if not managed_group_ids:
            return qs.none()
        
        # Hole alle Events, die zu verwalteten Gruppen gehören
        from eventboard.models import Event
        managed_event_ids = Event.objects.filter(
            group_statuses__group_id__in=managed_group_ids
        ).values_list('id', flat=True).distinct()
        
        # Filtere Geräte, die:
        # - assigned_to_group in managed_group_ids haben ODER
        # - Playlist-Einträge mit group_filter in managed_group_ids haben ODER
        # - Playlist-Einträge mit event_filter in managed_event_ids haben
        from django.db.models import Q
        
        return qs.filter(
            Q(assigned_to_group_id__in=managed_group_ids) |
            Q(playlist_entries__group_filter_id__in=managed_group_ids) |
            Q(playlist_entries__event_filter_id__in=managed_event_ids)
        ).distinct()
    
    def has_add_permission(self, request):
        """Operatoren können neue Kiosk-Geräte erstellen."""
        return request.user.has_perm('kiosk.add_kioskdevice')
    
    def has_change_permission(self, request, obj=None):
        """Operatoren können ihre eigenen Kiosk-Geräte bearbeiten."""
        if request.user.is_superuser:
            return True
        if obj is None:
            return request.user.has_perm('kiosk.change_kioskdevice')
        
        # Prüfe, ob das Gerät assigned_to_group in der TOP-Gruppe des Operators hat,
        # ODER ob Playlist-Einträge mit group_filter oder event_filter in der TOP-Gruppe haben
        managed_group_ids = get_operator_managed_group_ids(request.user)
        if not managed_group_ids:
            return False
        
        # Prüfe zuerst assigned_to_group
        if obj.assigned_to_group_id and obj.assigned_to_group_id in managed_group_ids:
            return True
        
        # Prüfe, ob Playlist-Einträge zur TOP-Gruppe gehören
        managed_event_ids = Event.objects.filter(
            group_statuses__group_id__in=managed_group_ids
        ).values_list('id', flat=True).distinct()
        
        return obj.playlist_entries.filter(
            group_filter_id__in=managed_group_ids
        ).exists() or obj.playlist_entries.filter(
            event_filter_id__in=managed_event_ids
        ).exists()
    
    def has_delete_permission(self, request, obj=None):
        """Operatoren können ihre eigenen Kiosk-Geräte löschen."""
        if request.user.is_superuser:
            return True
        if obj is None:
            return request.user.has_perm('kiosk.delete_kioskdevice')
        
        # Gleiche Prüfung wie bei has_change_permission
        managed_group_ids = get_operator_managed_group_ids(request.user)
        if not managed_group_ids:
            return False
        
        # Prüfe zuerst assigned_to_group
        if obj.assigned_to_group_id and obj.assigned_to_group_id in managed_group_ids:
            return True
        
        # Prüfe, ob Playlist-Einträge zur TOP-Gruppe gehören
        managed_event_ids = Event.objects.filter(
            group_statuses__group_id__in=managed_group_ids
        ).values_list('id', flat=True).distinct()
        
        return obj.playlist_entries.filter(
            group_filter_id__in=managed_group_ids
        ).exists() or obj.playlist_entries.filter(
            event_filter_id__in=managed_event_ids
        ).exists()
    
    def changelist_view(self, request, extra_context=None):
        """Store request for use in list_display methods."""
        self._request = request
        return super().changelist_view(request, extra_context)
    
    def playlist_count(self, obj):
        """Display number of active playlist entries."""
        return obj.playlist_entries.filter(is_active=True).count()
    playlist_count.short_description = _("Aktive Einträge")
    
    def playlist_url(self, obj):
        """Display the URL to access the kiosk playlist page."""
        if not obj.pk:
            return "-"
        try:
            from django.urls import reverse
            from django.utils.safestring import mark_safe
            
            # Build relative URL
            relative_url = reverse('kiosk:kiosk_playlist_page', args=[obj.uid])
            
            # Get request from stored reference
            request = getattr(self, '_request', None)
            
            # Build absolute URL if we have request info
            if request:
                absolute_url = request.build_absolute_uri(relative_url)
                return mark_safe(f'<a href="{absolute_url}" target="_blank">{absolute_url}</a>')
            else:
                # Fallback: use relative URL
                return mark_safe(f'<a href="{relative_url}" target="_blank">{relative_url}</a>')
        except Exception as e:
            return f"- ({str(e)})"
    playlist_url.short_description = _("Playlist URL")
    
    def pending_commands_count(self, obj):
        """Display number of pending commands."""
        if isinstance(obj.command_queue, list):
            return len(obj.command_queue)
        return 0
    pending_commands_count.short_description = _("Ausstehende Befehle")
    
    def get_urls(self):
        """Add custom URLs for remote actions."""
        from django.urls import path
        urls = super().get_urls()
        custom_urls = [
            path('<path:object_id>/reload/', self.admin_site.admin_view(self.reload_device_view), name='kiosk_kioskdevice_reload'),
            path('<path:object_id>/reboot/', self.admin_site.admin_view(self.reboot_device_view), name='kiosk_kioskdevice_reboot'),
            path('<path:object_id>/set_brightness/<int:brightness>/', self.admin_site.admin_view(self.set_brightness_view), name='kiosk_kioskdevice_set_brightness'),
        ]
        return custom_urls + urls
    
    def reload_device_view(self, request, object_id):
        """Trigger a remote reload on the device."""
        from django.shortcuts import redirect
        from django.contrib import messages
        obj = self.get_object(request, object_id)
        if obj:
            obj.add_command('RELOAD')
            messages.success(request, _("Reload command queued for device '{}'.").format(obj.name))
        return redirect('admin:kiosk_kioskdevice_change', object_id)
    
    def reboot_device_view(self, request, object_id):
        """Trigger a remote reboot on the device."""
        from django.shortcuts import redirect
        from django.contrib import messages
        obj = self.get_object(request, object_id)
        if obj:
            obj.add_command('REBOOT')
            messages.success(request, _("Reboot command queued for device '{}'.").format(obj.name))
        return redirect('admin:kiosk_kioskdevice_change', object_id)
    
    def set_brightness_view(self, request, object_id, brightness):
        """Trigger a remote brightness change on the device."""
        from django.shortcuts import redirect
        from django.contrib import messages
        obj = self.get_object(request, object_id)
        if obj:
            obj.add_command(f'SET_BRIGHTNESS:{brightness}')
            messages.success(request, _("Set brightness command queued for device '{}' to {}%.").format(obj.name, brightness))
        return redirect('admin:kiosk_kioskdevice_change', object_id)
    
    def changeform_view(self, request, object_id=None, form_url='', extra_context=None):
        """Add action buttons to the change form."""
        extra_context = extra_context or {}
        if object_id:
            obj = self.get_object(request, object_id)
            if obj:
                extra_context['action_buttons'] = [
                    {
                        'label': _("Reload Device"),
                        'url': f'admin:kiosk_kioskdevice_reload',
                        'class': 'default',
                    },
                    {
                        'label': _("Reboot Device"),
                        'url': f'admin:kiosk_kioskdevice_reboot',
                        'class': 'default',
                    },
                    {
                        'label': _("Set Brightness: 50%"),
                        'url': f'admin:kiosk_kioskdevice_set_brightness',
                        'params': {'brightness': 50},
                        'class': 'default',
                    },
                    {
                        'label': _("Set Brightness: 100%"),
                        'url': f'admin:kiosk_kioskdevice_set_brightness',
                        'params': {'brightness': 100},
                        'class': 'default',
                    },
                ]
        return super().changeform_view(request, object_id, form_url, extra_context)


# --- IOT MANAGEMENT ---
@admin.register(Device)
class DeviceAdmin(RetryOnDbLockMixin, BaseAdmin):
    search_fields = ('name', 'display_name')
    list_display = (
        'display_name', 'name', 'group',
        'distance_total_display', 'distance_lifetime_display', 'config_status',
        'is_visible', 'is_km_collection_enabled', 'is_arena_sim_allowed',
    )
    list_display_links = ('name',)
    list_editable = ('display_name', 'is_visible', 'is_km_collection_enabled', 'is_arena_sim_allowed')
    list_filter = (
        ('group', OperatorManagedGroupFieldListFilter),
        'is_visible', 'is_km_collection_enabled', 'is_arena_sim_allowed',
    )
    fields = (
        'name', 'display_name', 'group', 'is_visible', 'is_km_collection_enabled',
        'is_arena_sim_allowed', 'distance_total', 'distance_lifetime_km',
        'gps_latitude', 'gps_longitude',
        'last_active', 'comments',
    )
    formfield_overrides = {models.DecimalField: {'widget': MapInputWidget}}
    inlines = [DeviceConfigurationInline, DeviceConfigurationReportInline]

    def get_queryset(self, request):
        """Filter devices based on operator permissions."""
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        managed_group_ids = get_operator_managed_group_ids(request.user)
        return qs.filter(group_id__in=managed_group_ids)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'group' and not request.user.is_superuser:
            managed_group_ids = get_operator_managed_group_ids(request.user)
            kwargs['queryset'] = Group.objects.filter(
                id__in=managed_group_ids, is_visible=True
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def get_fields(self, request, obj=None):
        fields = list(super().get_fields(request, obj))
        if request.user.is_superuser and 'is_operator_box' not in fields:
            insert_at = fields.index('is_km_collection_enabled') + 1 if 'is_km_collection_enabled' in fields else 3
            fields.insert(insert_at, 'is_operator_box')
        elif not request.user.is_superuser:
            fields = [f for f in fields if f != 'is_operator_box']
        return fields

    def get_readonly_fields(self, request, obj=None):
        readonly = list(super().get_readonly_fields(request, obj))
        if not request.user.is_superuser:
            readonly = list(readonly) + ['is_operator_box', 'distance_lifetime_km']
        return readonly

    def distance_total_display(self, obj):
        """Display period distance_total with German format."""
        if obj.distance_total is None:
            return format_km_de(0)
        return format_km_de(obj.distance_total)
    distance_total_display.short_description = _("Periode KM")
    distance_total_display.admin_order_field = 'distance_total'

    def distance_lifetime_display(self, obj):
        """Display lifetime km with German format."""
        val = getattr(obj, 'distance_lifetime_km', None)
        if val is None:
            return format_km_de(0)
        return format_km_de(val)
    distance_lifetime_display.short_description = _("Lebenslauf KM")
    distance_lifetime_display.admin_order_field = 'distance_lifetime_km'

    def config_status(self, obj):
        """Display configuration status with differences indicator."""
        try:
            config = obj.configuration
            unresolved_diffs = obj.configuration_diffs.filter(is_resolved=False).count()
            if unresolved_diffs > 0:
                return mark_safe(f'<span style="color: red;">⚠️ {unresolved_diffs} Unterschiede</span>')
            elif config.last_synced_at:
                return mark_safe(f'<span style="color: green;">✓ Synchronisiert</span>')
            else:
                return mark_safe('<span style="color: orange;">⚠ Nicht synchronisiert</span>')
        except DeviceConfiguration.DoesNotExist:
            return mark_safe('<span style="color: gray;">- Keine Konfiguration</span>')
    config_status.short_description = _("Konfigurationsstatus")

    def save_model(self, request, obj, form, change):
        """Override save_model to automatically create DeviceConfiguration for new devices."""
        old_name = None
        if change and obj.pk:
            old_name = (
                Device.objects.filter(pk=obj.pk).values_list("name", flat=True).first()
            )
        # Save the device first
        super().save_model(request, obj, form, change)
        
        # If this is a new device (not changed), create default configuration
        if not change:
            # Check if configuration already exists (shouldn't happen, but be safe)
            DeviceConfiguration.objects.get_or_create(
                device=obj,
                defaults={
                    'device_name': obj.name,
                    'send_interval_seconds': 60,
                    'config_fetch_interval_seconds': 3600,
                    'test_distance_km': 0.01,
                    'test_interval_seconds': 5,
                    'wheel_size': 2075.0,  # 26 Zoll Standard = 2075 mm
                    'debug_mode': False,
                    'test_mode': False,
                    'deep_sleep_seconds': 0,
                    'api_key_rotation_enabled': False,
                    'api_key_rotation_interval_days': 90,
                    'request_config_comparison': False,
                    # device_specific_api_key is left empty - will use IoT Shared API Key
                }
            )
        elif old_name and old_name != obj.name:
            try:
                cfg = obj.configuration
            except DeviceConfiguration.DoesNotExist:
                cfg = None
            if cfg and (cfg.device_specific_api_key or "").strip():
                from iot.mqtt.acl_sync import maybe_sync_broker_acl_after_credential_change

                maybe_sync_broker_acl_after_credential_change(
                    reason=f"device_rename:{old_name}->{obj.name}"
                )

    def save_formset(self, request, form, formset, change):
        key_changed = False
        if getattr(formset, "model", None) is DeviceConfiguration:
            for inline_form in formset.forms:
                if not hasattr(inline_form, "cleaned_data"):
                    continue
                if inline_form.cleaned_data.get("DELETE"):
                    key_changed = True
                    continue
                if "device_specific_api_key" in getattr(inline_form, "changed_data", []):
                    key_changed = True
        super().save_formset(request, form, formset, change)
        if key_changed:
            from iot.mqtt.acl_sync import maybe_sync_broker_acl_after_credential_change

            maybe_sync_broker_acl_after_credential_change(reason="admin_inline_deviceconfiguration")

    class Media:
        css = LEAFLET_ASSETS['css']
        js = LEAFLET_ASSETS['js']


# --- DEVICE MANAGEMENT ADMIN ---

class DeviceConfigurationDiffInline(admin.TabularInline):
    """Inline differences for Configuration Report."""
    model = DeviceConfigurationDiff
    extra = 0
    readonly_fields = ('field_name', 'server_value', 'device_value', 'created_at', 'is_resolved', 'resolved_at')
    fields = ('field_name', 'server_value', 'device_value', 'is_resolved', 'resolved_at')
    can_delete = False


@admin.register(DeviceConfigurationReport)
class DeviceConfigurationReportAdmin(admin.ModelAdmin):
    list_display = ('device', 'created_at', 'has_differences', 'diff_count')
    list_filter = ('has_differences', 'created_at', 'device')
    search_fields = ('device__name', 'device__display_name')
    readonly_fields = ('device', 'reported_config', 'has_differences', 'created_at')
    inlines = [DeviceConfigurationDiffInline]
    
    def has_module_permission(self, request):
        """Verstecke diese Admin-Klasse für Operatoren."""
        if request.user.is_superuser:
            return True
        return False
    
    fieldsets = (
        (_("Berichts-Informationen"), {
            'fields': ('device', 'created_at', 'has_differences')
        }),
        (_("Gemeldete Konfiguration"), {
            'fields': ('reported_config',),
            'classes': ('collapse',)
        }),
    )
    
    def diff_count(self, obj):
        """Display number of differences."""
        count = obj.diffs.filter(is_resolved=False).count()
        if count > 0:
            return mark_safe(f'<span style="color: red;">{count} Unterschiede</span>')
        return "0"
    diff_count.short_description = _("Offene Unterschiede")


@admin.register(FtmsCapabilityProfile)
class FtmsCapabilityProfileAdmin(admin.ModelAdmin):
    list_display = ("name", "source", "updated_at")
    list_filter = ("source",)
    search_fields = ("name", "notes")
    readonly_fields = ("created_at", "updated_at")
    fieldsets = (
        (None, {"fields": ("name", "source", "features", "notes")}),
        (_("Zeitstempel"), {"fields": ("created_at", "updated_at")}),
    )


@admin.register(DeviceGameRealtimeBinding)
class DeviceGameRealtimeBindingAdmin(admin.ModelAdmin):
    list_display = (
        "device",
        "game_session_id",
        "luanti_session",
        "target_kind",
        "arena_lane",
        "is_active",
        "active_until",
        "created_at",
    )
    list_filter = ("is_active", "target_kind")
    search_fields = ("device__name", "game_session_id")
    raw_id_fields = ("device", "luanti_session", "arena_lane")
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "device",
                    "luanti_session",
                    "game_session_id",
                    "is_active",
                    "active_until",
                )
            },
        ),
        (
            _("Luanti Motion-Ziel"),
            {
                "fields": (
                    "target_kind",
                    "arena_lane",
                    "entity_name",
                    "steering_gain",
                    "max_speed_mps",
                ),
            },
        ),
    )


@admin.register(DeviceConfigurationDiff)
class DeviceConfigurationDiffAdmin(admin.ModelAdmin):
    list_display = ('device', 'field_name', 'server_value_preview', 'device_value_preview', 'is_resolved', 'created_at')
    list_filter = ('is_resolved', 'created_at', 'device')
    search_fields = ('device__name', 'field_name')
    readonly_fields = ('device', 'report', 'field_name', 'server_value', 'device_value', 'created_at')
    list_editable = ('is_resolved',)
    
    def has_module_permission(self, request):
        """Verstecke diese Admin-Klasse für Operatoren."""
        if request.user.is_superuser:
            return True
        return False
    
    fieldsets = (
        (_("Unterschieds-Informationen"), {
            'fields': ('device', 'report', 'field_name', 'created_at', 'is_resolved', 'resolved_at')
        }),
        (_("Werte"), {
            'fields': ('server_value', 'device_value')
        }),
    )
    
    def server_value_preview(self, obj):
        """Display server value with truncation."""
        if obj.server_value:
            value = str(obj.server_value)
            if len(value) > 30:
                return value[:30] + '...'
            return value
        return '-'
    server_value_preview.short_description = _("Server-Wert")
    
    def device_value_preview(self, obj):
        """Display device value with truncation."""
        if obj.device_value:
            value = str(obj.device_value)
            if len(value) > 30:
                return value[:30] + '...'
            return value
        return '-'
    device_value_preview.short_description = _("Geräte-Wert")
    
    def save_model(self, request, obj, form, change):
        """Mark resolved_at when is_resolved is set to True."""
        if change and 'is_resolved' in form.changed_data:
            if obj.is_resolved and not obj.resolved_at:
                obj.resolved_at = timezone.now()
            elif not obj.is_resolved:
                obj.resolved_at = None
        super().save_model(request, obj, form, change)


@admin.register(FirmwareImage)
class FirmwareImageAdmin(admin.ModelAdmin):
    list_display = ('name', 'version', 'environment', 'is_stable', 'is_active', 'file_size_display', 'assigned_devices_count', 'created_at')
    list_filter = ('is_stable', 'is_active', 'environment', 'created_at')
    search_fields = ('name', 'version', 'description', 'environment')
    list_editable = ('is_stable', 'is_active')
    readonly_fields = ('file_size', 'checksum_md5', 'checksum_sha256', 'environment', 'assigned_devices_list', 'created_at', 'updated_at')
    change_list_template = 'admin/iot/firmwareimage_change_list.html'
    
    fieldsets = (
        (_("Firmware-Informationen"), {
            'fields': ('name', 'version', 'environment', 'description', 'is_stable', 'is_active')
        }),
        (_("Zugewiesene Geräte"), {
            'fields': ('assigned_devices_list',),
            'description': _("Liste aller Geräte, denen diese Firmware zugewiesen wurde.")
        }),
        (_("Firmware-Datei"), {
            'fields': ('firmware_file', 'file_size', 'checksum_md5', 'checksum_sha256')
        }),
        (_("Zeitstempel"), {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )
    
    def get_urls(self):
        """Add custom URL for firmware import."""
        from django.urls import path
        urls = super().get_urls()
        custom_urls = [
            path('import-zip/', self.admin_site.admin_view(self.import_zip_view), name='iot_firmwareimage_import_zip'),
        ]
        return custom_urls + urls
    
    def import_zip_view(self, request):
        """Redirect to import view."""
        from mgmt.admin_firmware_import import import_firmware_from_zip
        return import_firmware_from_zip(request)
    
    def changelist_view(self, request, extra_context=None):
        """Add import button to changelist."""
        extra_context = extra_context or {}
        from django.urls import reverse
        extra_context['import_url'] = reverse('admin:iot_firmwareimage_import_zip')
        return super().changelist_view(request, extra_context)
    
    def file_size_display(self, obj):
        """Display file size in human-readable format."""
        if obj.file_size:
            size_kb = obj.file_size / 1024
            if size_kb < 1024:
                return f"{size_kb:.1f} KB"
            else:
                size_mb = size_kb / 1024
                return f"{size_mb:.1f} MB"
        return "-"
    file_size_display.short_description = _("Dateigröße")
    
    def assigned_devices_count(self, obj):
        """Display number of devices assigned to this firmware."""
        count = obj.assigned_devices.count()
        return count
    assigned_devices_count.short_description = _("Zugewiesene Geräte")
    
    def assigned_devices_list(self, obj):
        """Display list of devices assigned to this firmware with links."""
        if not obj or not obj.pk:
            return _("Keine Geräte zugewiesen")
        
        devices = obj.assigned_devices.select_related('device').all()
        if not devices:
            return _("Keine Geräte zugewiesen")
        
        from django.urls import reverse
        
        device_links = []
        for device_config in devices:
            device = device_config.device
            url = reverse('admin:iot_device_change', args=[device.pk])
            device_links.append(f'<a href="{url}">{device.name}</a>')
        
        if device_links:
            return format_html('<br>'.join(device_links))
        return _("Keine Geräte zugewiesen")
    assigned_devices_list.short_description = _("Zugewiesene Geräte")
    
    def has_delete_permission(self, request, obj=None):
        """Prevent deletion if firmware is assigned to any device."""
        if obj and obj.pk:
            assigned_count = obj.assigned_devices.count()
            if assigned_count > 0:
                # Show custom error message
                messages.error(
                    request,
                    _("Diese Firmware wird von {} Gerät(en) verwendet und kann nicht gelöscht werden.").format(assigned_count)
                )
                return False
        return super().has_delete_permission(request, obj)
    
    def get_readonly_fields(self, request, obj=None):
        """Make firmware file readonly if firmware is assigned to devices."""
        readonly = list(self.readonly_fields)
        if obj and obj.pk:
            if obj.assigned_devices.count() > 0:
                # Add firmware_file to readonly if assigned
                if 'firmware_file' not in readonly:
                    readonly.append('firmware_file')
        return readonly
    
    def changeform_view(self, request, object_id=None, form_url='', extra_context=None):
        """Add warning message if firmware is assigned to devices."""
        extra_context = extra_context or {}
        if object_id:
            try:
                obj = self.get_object(request, object_id)
                if obj:
                    assigned_count = obj.assigned_devices.count()
                    if assigned_count > 0:
                        messages.warning(
                            request,
                            _("Diese Firmware wird von {} Gerät(en) verwendet und kann nicht gelöscht werden.").format(assigned_count)
                        )
            except:
                pass
        return super().changeform_view(request, object_id, form_url, extra_context)
    
    def delete_model(self, request, obj):
        """Override delete to show error message if firmware is assigned."""
        assigned_count = obj.assigned_devices.count()
        if assigned_count > 0:
            from django.contrib import messages
            messages.error(
                request,
                _("Firmware '{}' kann nicht gelöscht werden, da sie {} Gerät(en) zugewiesen ist. "
                  "Bitte entfernen Sie die Zuweisung zuerst von den Geräten.").format(
                    obj.name, assigned_count
                )
            )
            from django.http import HttpResponseRedirect
            from django.urls import reverse
            return HttpResponseRedirect(reverse('admin:iot_firmwareimage_change', args=[obj.pk]))
        return super().delete_model(request, obj)
    
    def delete_queryset(self, request, queryset):
        """Override bulk delete to prevent deletion of firmware assigned to devices."""
        from django.contrib import messages
        
        protected = []
        deletable = []
        
        for obj in queryset:
            assigned_count = obj.assigned_devices.count()
            if assigned_count > 0:
                protected.append((obj, assigned_count))
            else:
                deletable.append(obj)
        
        if protected:
            protected_count = len(protected)
            total_devices = sum(count for _, count in protected)
            messages.error(
                request,
                _("{} Firmware-Image(s) werden von {} Gerät(en) verwendet und können nicht gelöscht werden.").format(
                    protected_count, total_devices
                )
            )
        
        if deletable:
            # Only delete firmware that is not assigned
            for obj in deletable:
                super().delete_model(request, obj)
            messages.success(
                request,
                _("{} Firmware-Image(s) erfolgreich gelöscht.").format(len(deletable))
            )
        
        if protected and not deletable:
            # All selected items are protected, redirect back
            from django.http import HttpResponseRedirect
            from django.urls import reverse
            return HttpResponseRedirect(reverse('admin:iot_firmwareimage_changelist'))


@admin.register(ExternalDisplaySettings)
class ExternalDisplaySettingsAdmin(admin.ModelAdmin):
    """Singleton admin for km display in public GUIs."""

    list_display = (
        'settings_changelist_label',
        'show_km_in_leaderboard_footer',
        'show_km_in_ranking_headers',
        'show_km_in_eventboard',
        'km_display_decimals',
        'updated_at',
    )
    list_display_links = ('settings_changelist_label',)

    class Media:
        css = {"all": ("admin/css/external_display_settings_admin.css",)}

    fieldsets = (
        (_('Kilometer-Anzeige'), {
            'fields': (
                'show_km_in_leaderboard_footer',
                'show_km_in_ranking_headers',
                'show_km_in_eventboard',
                'km_display_decimals',
            ),
            'description': _(
                'Steuert, ob und wie Kilometer zusätzlich zu Velos in Leaderboard, '
                'Ranking und Eventboard angezeigt werden. Leaderboard-km entsprechen '
                'dem Ranking (Group.distance_total); Velos bleiben die primäre '
                'Wettbewerbsmetrik mit HourlyMetric-Zeiträumen.'
            ),
        }),
        (_('Zeitstempel'), {
            'fields': ('updated_at',),
            'classes': ('collapse',),
        }),
    )
    readonly_fields = ('updated_at',)

    @admin.display(description=_("Konfiguration"))
    def settings_changelist_label(self, obj):
        return _("Einstellungen bearbeiten — Kilometer in externen GUIs")

    def has_add_permission(self, request):
        return not ExternalDisplaySettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(MapPopupSettings)
class MapPopupSettingsAdmin(admin.ModelAdmin):
    """Singleton admin for map popup display time settings."""
    list_display = ('weltmeister_popup_duration_seconds', 'milestone_popup_duration_seconds', 'updated_at')
    
    fieldsets = (
        (_("Popup-Dauer"), {
            'fields': ('weltmeister_popup_duration_seconds', 'milestone_popup_duration_seconds'),
            'description': _("Anzeigedauer der Popups in Sekunden (1-300)")
        }),
        (_("Kilometer-Weltmeister Popup Styling"), {
            'fields': ('weltmeister_popup_background_color', 'weltmeister_popup_bg_color_preview', 'weltmeister_popup_background_color_end', 'weltmeister_popup_bg_color_end_preview', 'weltmeister_popup_opacity'),
            'description': mark_safe(_("Hintergrundfarbe und Transparenz des Kilometer-Weltmeister Popups. "
                           "Verwenden Sie einen <a href='https://htmlcolorcodes.com/color-picker/' target='_blank'>Farbwähler</a> "
                           "oder <a href='https://colorpicker.me/' target='_blank'>Color Picker</a> "
                           "um den Hex-Code zu ermitteln."))
        }),
        (_("Meilenstein Popup Styling"), {
            'fields': ('milestone_popup_background_color', 'milestone_popup_bg_color_preview', 'milestone_popup_opacity'),
            'description': mark_safe(_("Hintergrundfarbe und Transparenz des Meilenstein Popups. "
                           "Verwenden Sie einen <a href='https://htmlcolorcodes.com/color-picker/' target='_blank'>Farbwähler</a> "
                           "oder <a href='https://colorpicker.me/' target='_blank'>Color Picker</a> "
                           "um den Hex-Code zu ermitteln."))
        }),
        (_("Zeitstempel"), {
            'fields': ('updated_at',),
            'classes': ('collapse',)
        }),
    )
    
    readonly_fields = ('updated_at', 'weltmeister_popup_bg_color_preview', 'weltmeister_popup_bg_color_end_preview', 'milestone_popup_bg_color_preview')
    
    def weltmeister_popup_bg_color_preview(self, obj):
        """Generates a color preview for the weltmeister popup background color"""
        if obj and obj.weltmeister_popup_background_color and obj.weltmeister_popup_background_color.strip():
            color_value = obj.weltmeister_popup_background_color.strip()
            # Validate hex color format (basic check)
            if not color_value.startswith('#'):
                color_value = '#' + color_value
            return mark_safe(
                f'<div style="width: 60px; height: 40px; background-color: {color_value}; '
                f'border: 2px solid #333; border-radius: 4px; display: inline-block; vertical-align: middle;"></div> '
                f'<span style="margin-left: 10px; vertical-align: middle; font-weight: bold;">{color_value}</span>'
            )
        return mark_safe(_("Keine Farbe definiert"))
    weltmeister_popup_bg_color_preview.short_description = _("Farbvorschau (Start)")
    
    def weltmeister_popup_bg_color_end_preview(self, obj):
        """Generates a color preview for the weltmeister popup background color end (gradient)"""
        if obj and obj.weltmeister_popup_background_color_end and obj.weltmeister_popup_background_color_end.strip():
            color_value = obj.weltmeister_popup_background_color_end.strip()
            # Validate hex color format (basic check)
            if not color_value.startswith('#'):
                color_value = '#' + color_value
            return mark_safe(
                f'<div style="width: 60px; height: 40px; background-color: {color_value}; '
                f'border: 2px solid #333; border-radius: 4px; display: inline-block; vertical-align: middle;"></div> '
                f'<span style="margin-left: 10px; vertical-align: middle; font-weight: bold;">{color_value}</span>'
            )
        return mark_safe(_("Keine Farbe definiert"))
    weltmeister_popup_bg_color_end_preview.short_description = _("Farbvorschau (Ende)")
    
    def milestone_popup_bg_color_preview(self, obj):
        """Generates a color preview for the milestone popup background color"""
        if obj and obj.milestone_popup_background_color and obj.milestone_popup_background_color.strip():
            color_value = obj.milestone_popup_background_color.strip()
            # Validate hex color format (basic check)
            if not color_value.startswith('#'):
                color_value = '#' + color_value
            return mark_safe(
                f'<div style="width: 60px; height: 40px; background-color: {color_value}; '
                f'border: 2px solid #333; border-radius: 4px; display: inline-block; vertical-align: middle;"></div> '
                f'<span style="margin-left: 10px; vertical-align: middle; font-weight: bold;">{color_value}</span>'
            )
        return mark_safe(_("Keine Farbe definiert"))
    milestone_popup_bg_color_preview.short_description = _("Farbvorschau")
    
    def has_add_permission(self, request):
        """Only allow one settings instance."""
        return not MapPopupSettings.objects.exists()
    
    def has_delete_permission(self, request, obj=None):
        """Prevent deletion of settings."""
        return False
    
    def changelist_view(self, request, extra_context=None):
        """Redirect to the single settings object if it exists."""
        settings_obj = MapPopupSettings.get_settings()
        return self.change_view(request, str(settings_obj.pk), extra_context)

@admin.register(DeviceManagementSettings)
class DeviceManagementSettingsAdmin(admin.ModelAdmin):
    """Singleton admin for device management settings."""
    
    def has_add_permission(self, request):
        """Only allow one settings instance."""
        return not DeviceManagementSettings.objects.exists()
    
    def has_delete_permission(self, request, obj=None):
        """Prevent deletion of settings."""
        return False
    
    list_display = ('email_notifications_enabled', 'notification_email', 'last_notification_sent', 'updated_at')
    fieldsets = (
        (_("IoT Device Shared API Key"), {
            'fields': ('iot_device_shared_api_key',),
        }),
        (_("E-Mail-Benachrichtigungen"), {
            'fields': ('email_notifications_enabled', 'notification_email', 'last_notification_sent'),
            'description': _("Konfigurieren Sie tägliche E-Mail-Benachrichtigungen für Gerätekonfigurationsunterschiede.")
        }),
        (_("Zeitstempel"), {
            'fields': ('updated_at',),
            'classes': ('collapse',)
        }),
    )
    readonly_fields = ('last_notification_sent', 'updated_at')
    
    def changelist_view(self, request, extra_context=None):
        """Redirect to the single settings object if it exists."""
        settings_obj = DeviceManagementSettings.get_settings()
        return self.change_view(request, str(settings_obj.pk), extra_context)


# --- ADDITIONAL DEVICE MANAGEMENT ADMIN ---

@admin.register(DeviceHealth)
class DeviceHealthAdmin(admin.ModelAdmin):
    list_display = ('device', 'status', 'last_heartbeat', 'consecutive_failures', 'is_offline_display', 'updated_at')
    list_filter = ('status', 'updated_at')
    search_fields = ('device__name', 'device__display_name')
    readonly_fields = ('device', 'status', 'last_heartbeat', 'consecutive_failures', 'last_error_message', 'updated_at', 'is_offline_display')
    
    fieldsets = (
        (_("Geräte-Informationen"), {
            'fields': ('device',)
        }),
        (_("Gesundheitsstatus"), {
            'fields': ('status', 'last_heartbeat', 'is_offline_display', 'consecutive_failures', 'last_error_message')
        }),
        (_("Konfiguration"), {
            'fields': ('heartbeat_interval_seconds', 'offline_threshold_seconds')
        }),
        (_("Zeitstempel"), {
            'fields': ('updated_at',),
            'classes': ('collapse',)
        }),
    )
    
    def is_offline_display(self, obj):
        """Display offline status."""
        if obj.is_offline():
            return mark_safe('<span style="color: red;">⚠ Offline</span>')
        return mark_safe('<span style="color: green;">✓ Online</span>')
    is_offline_display.short_description = _("Online-Status")


@admin.register(ConfigTemplate)
class ConfigTemplateAdmin(admin.ModelAdmin):
    list_display = ('name', 'is_active', 'created_at', 'updated_at')
    list_filter = ('is_active', 'created_at')
    search_fields = ('name', 'description')
    list_editable = ('is_active',)
    readonly_fields = ('created_at', 'updated_at')
    
    fieldsets = (
        (_("Template-Informationen"), {
            'fields': ('name', 'description', 'is_active')
        }),
        (_("Template-Konfiguration"), {
            'fields': ('template_config',),
            'description': _("JSON-Objekt mit Konfigurationswerten. Beispiel: {'send_interval_seconds': 60, 'wheel_size': 26}")
        }),
        (_("Zeitstempel"), {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )


@admin.register(DeviceAuditLog)
class DeviceAuditLogAdmin(admin.ModelAdmin):
    list_display = ('device', 'action', 'user', 'ip_address', 'created_at')
    list_filter = ('action', 'created_at', 'device')
    search_fields = ('device__name', 'user__username', 'ip_address')
    readonly_fields = ('device', 'action', 'user', 'details', 'ip_address', 'created_at')
    
    def has_module_permission(self, request):
        """Verstecke diese Admin-Klasse für Operatoren."""
        if request.user.is_superuser:
            return True
        return False
    
    fieldsets = (
        (_("Protokoll-Informationen"), {
            'fields': ('device', 'action', 'user', 'ip_address', 'created_at')
        }),
        (_("Details"), {
            'fields': ('details',),
            'classes': ('collapse',)
        }),
    )
    
    def has_add_permission(self, request):
        """Prevent manual creation of audit logs."""
        return False


@admin.register(WebhookConfiguration)
class WebhookConfigurationAdmin(admin.ModelAdmin):
    list_display = ('name', 'url', 'is_active', 'events_count', 'created_at')
    list_filter = ('is_active', 'created_at')
    search_fields = ('name', 'url')
    list_editable = ('is_active',)
    readonly_fields = ('created_at', 'updated_at')
    
    fieldsets = (
        (_("Webhook-Informationen"), {
            'fields': ('name', 'url', 'is_active')
        }),
        (_("Konfiguration"), {
            'fields': ('events', 'secret_key'),
            'description': _("Wählen Sie Ereignisse aus, die diesen Webhook auslösen sollen. Geheimer Schlüssel ist optional für die Authentifizierung.")
        }),
        (_("Zeitstempel"), {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )
    
    def events_count(self, obj):
        """Display number of configured events."""
        if isinstance(obj.events, list):
            return len(obj.events)
        return 0
    events_count.short_description = _("Ereignisse")


# Add custom view for API key generation
@admin.register(DeviceConfiguration)
class DeviceConfigurationAdmin(admin.ModelAdmin):
    """Standalone admin for DeviceConfiguration with API key generation."""
    
    form = DeviceConfigurationForm
    readonly_fields = (
        'reported_device_name_display',
        'api_key_status_display',
        'api_key_last_rotated',
        'generate_api_key_button',
        'test_rotation_button',
        'force_rotation_button',
        'fkm_factor_preview',
        'mqtt_status_display',
        'ftms_bound_ble_mac',
        'ftms_bound_ble_name',
        'last_ftms_discovery',
        'save_ftms_profile_button',
    )
    exclude = (
        'apache_base64_auth_key',
        'device_name',
        'distance_uplink_transport',
        'velos_downlink_transport',
    )
    
    fieldsets = (
        (_("API-Key-Verwaltung"), {
            'fields': ('api_key_status_display', 'device_specific_api_key', 'api_key_rotation_enabled', 'api_key_rotation_interval_days', 'api_key_last_rotated', 'generate_api_key_button', 'test_rotation_button', 'force_rotation_button'),
            'description': _("Gerätespezifischer API-Key für sichere Authentifizierung. Wenn kein gerätespezifischer Key gesetzt ist, wird automatisch der IoT Device Shared API Key verwendet (konfiguriert in Geräteverwaltungs-Einstellungen). Verwenden Sie 'API-Key generieren' für sofortige Erneuerung, 'Rotation jetzt ausführen' um die Rotation manuell zu triggern, oder 'Rotation testen' um die automatische Rotation zu prüfen.")
        }),
        (_("Geräte-Identifikation"), {
            'fields': ('reported_device_name_display', 'default_id_tag'),
            'description': _("Der Gerätename wird vom Gerät gemeldet und ist schreibgeschützt. Der Standard-ID-Tag kann konfiguriert werden.")
        }),
        (_("Kommunikation"), {
            'fields': ('send_interval_seconds', 'server_url')
        }),
        (_("MQTT (Phase 5)"), {
            'fields': (
                'mqtt_distance_enabled',
                'game_realtime_enabled',
                'game_realtime_profile',
                'steering_invert',
                'oled_steering_chevrons_enabled',
                'mqtt_status_display',
            ),
            'description': _(
                "HTTP bleibt Standard für Config, Firmware und Heartbeat. "
                "MQTT Distanz-Uplink nutzt denselben Kanal für Ack und Velos. "
                "Spiel-Echtzeit (Motion) ist unabhängig."
            ),
        }),
        (_("FTMS (Smart-Trainer)"), {
            'fields': (
                'ftms_enabled',
                'ftms_profile',
                'ftms_default_target_power_w',
                'ftms_bound_ble_mac',
                'ftms_bound_ble_name',
                'ftms_ble_name_filter',
                'last_ftms_discovery',
                'save_ftms_profile_button',
            ),
            'description': _(
                "Kopplung im Box-Konfigmenü (AP http://192.168.4.1). "
                "Start-Leistung (W) nach Boot/Config-Fetch. "
                "Gebundene MAC/Name werden von der Box gemeldet."
            ),
        }),
        (_("WLAN-Einstellungen"), {
            'fields': ('wifi_ssid', 'wifi_password'),
            'classes': ('collapse',)
        }),
        (_("Config-WLAN-Einstellungen"), {
            'fields': ('ap_password',),
            'classes': ('collapse',),
            'description': _("Passwort für den Config-WLAN-Hotspot. Minimum 8 Zeichen erforderlich (WPA2-Anforderung).")
        }),
        (_("Geräte-Verhalten"), {
            'fields': ('debug_mode', 'test_mode', 'test_distance_km', 'test_interval_seconds', 'deep_sleep_seconds', 'config_fetch_interval_seconds', 'request_config_comparison')
        }),
        (_("Hardware"), {
            'fields': ('wheel_size', 'paedagogischer_bonus', 'fkm_factor_preview')
        }),
        (_("Firmware"), {
            'fields': ('assigned_firmware', 'last_synced_at')
        }),
    )
    
    def reported_device_name_display(self, obj):
        """Display device name as reported by the device (not from database)."""
        if obj:
            reported_name = obj.get_reported_device_name()
            if reported_name:
                return reported_name
            return _("Noch nicht vom Gerät gemeldet")
        return "-"
    reported_device_name_display.short_description = _("Gerätename (vom Gerät gemeldet)")

    def mqtt_status_display(self, obj):
        from iot.mqtt_admin_display import render_mqtt_status_display

        return render_mqtt_status_display(obj)

    mqtt_status_display.short_description = _("MQTT-Diagnose")

    def save_ftms_profile_button(self, obj):
        if not obj or not obj.pk:
            return _("Zuerst speichern")
        if not obj.last_ftms_discovery:
            return _("Noch keine Discovery vom Gerät")
        url = reverse("admin:iot_deviceconfiguration_save_ftms_profile", args=[obj.pk])
        return format_html(
            '<a class="button" href="{}">{}</a>',
            url,
            _("Aus Discovery als Profil speichern"),
        )

    save_ftms_profile_button.short_description = _("FTMS-Profil")

    def get_urls(self):
        from django.urls import path

        urls = super().get_urls()
        custom = [
            path(
                "<path:object_id>/save-ftms-profile/",
                self.admin_site.admin_view(self.save_ftms_profile_view),
                name="iot_deviceconfiguration_save_ftms_profile",
            ),
        ]
        return custom + urls

    def save_ftms_profile_view(self, request, object_id):
        from django.contrib import messages
        from django.shortcuts import get_object_or_404, redirect

        config = get_object_or_404(DeviceConfiguration, pk=object_id)
        if not request.user.has_perm("iot.change_deviceconfiguration"):
            messages.error(request, _("Keine Berechtigung."))
            return redirect("admin:iot_deviceconfiguration_change", object_id)

        discovery = config.last_ftms_discovery or {}
        if not discovery:
            messages.error(request, _("Keine FTMS-Discovery vorhanden."))
            return redirect("admin:iot_deviceconfiguration_change", object_id)

        ble_name = (discovery.get("ble_name") or "trainer").strip() or "trainer"
        base_name = f"FTMS {ble_name}"
        name = base_name
        n = 2
        while FtmsCapabilityProfile.objects.filter(name=name).exists():
            name = f"{base_name} ({n})"
            n += 1

        profile = FtmsCapabilityProfile.objects.create(
            name=name,
            features=FtmsCapabilityProfile.features_from_discovery(discovery),
            source=FtmsCapabilityProfile.Source.DISCOVERED,
            notes=_("Erzeugt aus Discovery von Gerät %(device)s")
            % {"device": config.device.name},
        )
        config.ftms_profile = profile
        config.save(update_fields=["ftms_profile"])
        messages.success(
            request,
            _("FTMS-Profil „%(name)s“ gespeichert und zugewiesen.") % {"name": profile.name},
        )
        return redirect("admin:iot_deviceconfiguration_change", object_id)

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        if request.user.has_perm("iot.view_mqtt_diagnostics"):
            return fieldsets
        return _fieldsets_without_fields(fieldsets, {"mqtt_status_display"})

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if not request.user.has_perm("iot.view_mqtt_diagnostics"):
            fields = [f for f in fields if f != "mqtt_status_display"]
        return fields
    
    def fkm_factor_preview(self, obj):
        if obj and obj.wheel_size:
            factor = get_fkm_factor(int(obj.wheel_size), float(obj.paedagogischer_bonus or 0))
            return f"{factor:.3f}"
        return "—"
    fkm_factor_preview.short_description = _("FKM-Faktor (Vorschau)")
    
    def api_key_status_display(self, obj):
        """Display which API key is currently being used by this device."""
        if not obj:
            return "-"
        
        if obj.device_specific_api_key:
            return format_html(
                '<span style="color: green;">✓ {}</span><br>'
                '<small>{}</small>',
                _("Gerätespezifischer API-Key aktiv"),
                _("Das Gerät verwendet einen eindeutigen, gerätespezifischen API-Key.")
            )
        else:
            # Check if IoT Shared API Key is configured
            try:
                from iot.models import DeviceManagementSettings
                mgmt_settings = DeviceManagementSettings.get_settings()
                if mgmt_settings.iot_device_shared_api_key:
                    return format_html(
                        '<span style="color: orange;">⚠ {}</span><br>'
                        '<small>{}</small>',
                        _("IoT Device Shared API Key wird verwendet"),
                        _("Das Gerät verwendet den IoT Device Shared API Key (konfiguriert in Geräteverwaltungs-Einstellungen). Verwenden Sie \"API-Key generieren\", um einen gerätespezifischen Key zuzuweisen.")
                    )
                else:
                    return format_html(
                        '<span style="color: red;">✗ {}</span><br>'
                        '<small>{}</small>',
                        _("Kein API-Key konfiguriert"),
                        _("Weder ein gerätespezifischer Key noch ein IoT Device Shared API Key ist konfiguriert. Bitte konfigurieren Sie einen IoT Device Shared API Key in Geräteverwaltungs-Einstellungen oder generieren Sie einen gerätespezifischen Key.")
                    )
            except Exception:
                return format_html(
                    '<span style="color: orange;">⚠ {}</span><br>'
                    '<small>{}</small>',
                    _("IoT Device Shared API Key wird verwendet"),
                    _("Das Gerät verwendet den IoT Device Shared API Key (falls konfiguriert).")
                )
    api_key_status_display.short_description = _("API-Key-Status")
    
    def generate_api_key_button(self, obj):
        """Display button to generate API key."""
        if obj and obj.pk:
            from django.utils.html import format_html
            from django.urls import reverse
            url = reverse('admin:iot_deviceconfiguration_generate_api_key', args=[obj.pk])
            return format_html(
                '<a class="button" href="{}" onclick="return confirm(\'Sind Sie sicher, dass Sie einen neuen API-Key generieren möchten? Der alte Key wird ungültig.\');">API-Key generieren</a>',
                url
            )
        return _("Speichern Sie zuerst die Gerätekonfiguration, um einen API-Key zu generieren")
    generate_api_key_button.short_description = _("API-Key-Aktionen")
    
    def test_rotation_button(self, obj):
        """Display button to test API key rotation."""
        if obj and obj.pk:
            from django.utils.html import format_html
            from django.urls import reverse
            url = reverse('admin:iot_deviceconfiguration_test_rotation', args=[obj.pk])
            return format_html(
                '<a class="button" href="{}" onclick="return confirm(\'Möchten Sie die API-Key-Rotation jetzt testen? Dies prüft, ob die Rotation aktiviert ist und ob das Intervall erreicht wurde.\');">Rotation testen</a>',
                url
            )
        return _("Speichern Sie zuerst die Gerätekonfiguration, um die Rotation zu testen")
    test_rotation_button.short_description = _("Rotation testen")
    
    def force_rotation_button(self, obj):
        """Display button to force API key rotation immediately."""
        if obj and obj.pk:
            from django.utils.html import format_html
            from django.urls import reverse
            url = reverse('admin:iot_deviceconfiguration_force_rotation', args=[obj.pk])
            return format_html(
                '<a class="button" href="{}" onclick="return confirm(\'Möchten Sie die API-Key-Rotation jetzt ausführen? Ein neuer API-Key wird generiert und das Gerät holt ihn beim nächsten Config-Report ab. Der alte Key wird ungültig.\');">Rotation jetzt ausführen</a>',
                url
            )
        return _("Speichern Sie zuerst die Gerätekonfiguration, um die Rotation auszuführen")
    force_rotation_button.short_description = _("Rotation jetzt ausführen")

    def save_model(self, request, obj, form, change):
        key_changed = (not change) or ("device_specific_api_key" in getattr(form, "changed_data", []))
        super().save_model(request, obj, form, change)
        if key_changed:
            from iot.mqtt.acl_sync import maybe_sync_broker_acl_after_credential_change

            maybe_sync_broker_acl_after_credential_change(
                reason=f"admin_save_deviceconfiguration:{obj.pk}"
            )
    
    def get_urls(self):
        """Add custom URLs for API key generation and rotation testing."""
        from django.urls import path
        urls = super().get_urls()
        custom_urls = [
            path('<path:object_id>/generate_api_key/', self.admin_site.admin_view(self.generate_api_key_view), name='iot_deviceconfiguration_generate_api_key'),
            path('<path:object_id>/test_rotation/', self.admin_site.admin_view(self.test_rotation_view), name='iot_deviceconfiguration_test_rotation'),
            path('<path:object_id>/force_rotation/', self.admin_site.admin_view(self.force_rotation_view), name='iot_deviceconfiguration_force_rotation'),
        ]
        return custom_urls + urls
    
    def generate_api_key_view(self, request, object_id):
        """View to generate a new API key for a device configuration."""
        from django.shortcuts import redirect
        from django.contrib import messages
        
        try:
            config = DeviceConfiguration.objects.get(pk=object_id)
            old_key = config.device_specific_api_key
            new_key = config.generate_api_key()
            
            # Create audit log
            DeviceAuditLog.objects.create(
                device=config.device,
                action='api_key_generated',
                user=request.user if request.user.is_authenticated else None,
                ip_address=get_client_ip(request) if hasattr(request, 'META') else None,
                details={'old_key_preview': old_key[:8] + '...' if old_key else None}
            )
            
            messages.success(request, f'Neuer API-Key für Gerät {config.device.name} generiert. Neuer Key: {new_key}')
            logger.info(f"[generate_api_key] Generated new API key for device {config.device.name}")
        except DeviceConfiguration.DoesNotExist:
            messages.error(request, 'Gerätekonfiguration nicht gefunden.')
        except Exception as e:
            messages.error(request, f'Fehler beim Generieren des API-Keys: {str(e)}')
            logger.error(f"[generate_api_key] Error: {str(e)}", exc_info=True)
        
        return redirect('admin:iot_device_change', object_id=config.device.pk)
    
    def test_rotation_view(self, request, object_id):
        """View to test API key rotation logic."""
        from django.shortcuts import redirect
        from django.contrib import messages
        from django.utils import timezone
        
        try:
            config = DeviceConfiguration.objects.get(pk=object_id)
            
            # Test rotation logic
            rotation_test_result = {
                'rotation_enabled': config.api_key_rotation_enabled,
                'last_rotated': config.api_key_last_rotated,
                'rotation_interval_days': config.api_key_rotation_interval_days,
            }
            
            if config.api_key_rotation_enabled:
                if config.api_key_last_rotated:
                    days_since_rotation = (timezone.now() - config.api_key_last_rotated).days
                    rotation_test_result['days_since_rotation'] = days_since_rotation
                    rotation_test_result['should_rotate'] = days_since_rotation >= config.api_key_rotation_interval_days
                    
                    if rotation_test_result['should_rotate']:
                        messages.warning(
                            request,
                            f'Rotation ist fällig! Letzte Rotation: {config.api_key_last_rotated.strftime("%Y-%m-%d %H:%M")}, '
                            f'Intervall: {config.api_key_rotation_interval_days} Tage, '
                            f'Vergangene Tage: {days_since_rotation}. '
                            f'Die Rotation wird beim nächsten Config-Report automatisch durchgeführt.'
                        )
                    else:
                        days_until_rotation = config.api_key_rotation_interval_days - days_since_rotation
                        messages.info(
                            request,
                            f'Rotation ist aktiviert. Letzte Rotation: {config.api_key_last_rotated.strftime("%Y-%m-%d %H:%M")}, '
                            f'Intervall: {config.api_key_rotation_interval_days} Tage, '
                            f'Vergangene Tage: {days_since_rotation}, '
                            f'Verbleibende Tage bis zur nächsten Rotation: {days_until_rotation}.'
                        )
                else:
                    messages.warning(
                        request,
                        f'Rotation ist aktiviert, aber noch keine Rotation durchgeführt. '
                        f'Die erste Rotation erfolgt beim nächsten Config-Report. '
                        f'Intervall: {config.api_key_rotation_interval_days} Tage.'
                    )
            else:
                messages.info(
                    request,
                    f'Rotation ist deaktiviert. Letzte Rotation: '
                    f'{config.api_key_last_rotated.strftime("%Y-%m-%d %H:%M") if config.api_key_last_rotated else "Nie"}.'
                )
            
            logger.info(f"[test_rotation] Rotation test for device {config.device.name}: {rotation_test_result}")
        except DeviceConfiguration.DoesNotExist:
            messages.error(request, 'Gerätekonfiguration nicht gefunden.')
        except Exception as e:
            messages.error(request, f'Fehler beim Testen der Rotation: {str(e)}')
            logger.error(f"[test_rotation] Error: {str(e)}", exc_info=True)
        
        # Redirect to DeviceConfiguration change page (standalone admin) or Device change page (inline admin)
        if str(object_id) == str(config.pk):
            return redirect('admin:iot_deviceconfiguration_change', object_id=config.pk)
        else:
            return redirect('admin:iot_device_change', object_id=config.device.pk)
    
    def force_rotation_view(self, request, object_id):
        """View to force API key rotation immediately (regardless of interval)."""
        from django.shortcuts import redirect
        from django.contrib import messages
        
        try:
            config = DeviceConfiguration.objects.get(pk=object_id)
            old_key = config.device_specific_api_key
            new_key = config.generate_api_key()
            
            # Create audit log
            DeviceAuditLog.objects.create(
                device=config.device,
                action='api_key_rotated_manually',
                user=request.user if request.user.is_authenticated else None,
                ip_address=get_client_ip(request) if hasattr(request, 'META') else None,
                details={
                    'old_key_preview': old_key[:8] + '...' if old_key else None,
                    'rotation_triggered_by': 'admin_manual',
                    'rotation_interval_days': config.api_key_rotation_interval_days,
                    'rotation_enabled': config.api_key_rotation_enabled
                }
            )
            
            messages.success(
                request,
                f'API-Key-Rotation für Gerät {config.device.name} erfolgreich ausgeführt. '
                f'Neuer Key: {new_key}. '
                f'Das Gerät wird den neuen Key beim nächsten Config-Report automatisch abholen.'
            )
            logger.info(f"[force_rotation] Manually triggered API key rotation for device {config.device.name}")
        except DeviceConfiguration.DoesNotExist:
            messages.error(request, 'Gerätekonfiguration nicht gefunden.')
        except Exception as e:
            messages.error(request, f'Fehler beim Ausführen der Rotation: {str(e)}')
            logger.error(f"[force_rotation] Error: {str(e)}", exc_info=True)
        
        # Redirect to DeviceConfiguration change page (standalone admin) or Device change page (inline admin)
        # Check if we're in standalone admin by checking if object_id matches config.pk
        if str(object_id) == str(config.pk):
            return redirect('admin:iot_deviceconfiguration_change', object_id=config.pk)
        else:
            return redirect('admin:iot_device_change', object_id=config.device.pk)


def get_client_ip(request):
    """Get client IP address from request."""
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        ip = x_forwarded_for.split(',')[0].strip()
    else:
        ip = request.META.get('REMOTE_ADDR')
    return ip


# --- APPLICATION LOGS ---
from mgmt.models import LoggingConfig, GunicornConfig, MaintenanceConfig, GameConfiguration, RequestLog, PerformanceMetric, AlertRule
from mgmt import admin_scheduler  # noqa: F401  # registers ScheduledJob / ScheduledJobRun
from mgmt import admin_backup  # noqa: F401  # registers MccBackupConfig


@admin.register(LoggingConfig)
class LoggingConfigAdmin(admin.ModelAdmin):
    """
    Admin interface for configuring application logging levels.
    
    This is a singleton model - only one configuration instance exists.
    Changes take effect immediately for new log entries.
    """
    list_display = ('min_log_level_display', 'enable_request_logging_display', 'updated_at', 'updated_by')
    fieldsets = (
        (_('Log Level Configuration'), {
            'fields': ('min_log_level',),
            'description': _(
                'Select the minimum log level that will be written to log files. '
                'Only logs with this level or higher will be written to log files. '
                'Changes apply immediately to new log entries. '
                'Log files can be viewed in the Admin tool under "Log File Viewer".'
            ),
        }),
        (_('Request Logging'), {
            'fields': ('enable_request_logging',),
            'description': _(
                'Enable Request Logging to store all HTTP requests in the database (RequestLog). '
                'Disable this to avoid overloading the database. '
                'Changes apply immediately to new requests.'
            ),
        }),
        (_('Information'), {
            'fields': ('updated_at', 'updated_by'),
            'classes': ('collapse',)
        }),
    )
    readonly_fields = ('updated_at', 'updated_by')
    
    def min_log_level_display(self, obj):
        """Display the minimum log level with description."""
        level = obj.get_min_log_level_display()
        colors = {
            'DEBUG': '#666666',
            'INFO': '#0066CC',
            'WARNING': '#FF9900',
            'ERROR': '#CC0000',
            'CRITICAL': '#990000',
        }
        color = colors.get(obj.min_log_level, '#000000')
        return mark_safe(
            f'<span style="color: {color}; font-weight: bold;">{level}</span>'
        )
    min_log_level_display.short_description = _('Minimum Log Level')
    
    def enable_request_logging_display(self, obj):
        """Display request logging status with color."""
        if obj.enable_request_logging:
            return mark_safe(
                '<span style="color: #00AA00; font-weight: bold;">✓ Enabled</span>'
            )
        else:
            return mark_safe(
                '<span style="color: #CC0000; font-weight: bold;">✗ Disabled</span>'
            )
    enable_request_logging_display.short_description = _('Request Logging')
    
    def changelist_view(self, request, extra_context=None):
        """Redirect to the single config object if it exists."""
        config_obj = LoggingConfig.get_config()
        return self.change_view(request, str(config_obj.pk), extra_context)
    
    def save_model(self, request, obj, form, change):
        """Set the user who made the change."""
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)
    
    def has_add_permission(self, request):
        """Only allow one instance (singleton)."""
        return not LoggingConfig.objects.exists()
    
    def has_delete_permission(self, request, obj=None):
        """Prevent deletion of the configuration."""
        return False


@admin.register(MaintenanceConfig)
class MaintenanceConfigAdmin(admin.ModelAdmin):
    """
    Admin interface for maintenance configuration.
    
    This is a singleton model - only one configuration instance exists.
    """
    fieldsets = (
        (_('IP Whitelist'), {
            'fields': ('ip_whitelist',),
            'description': _(
                'Geben Sie eine IP-Adresse oder einen CIDR-Block pro Zeile ein. '
                'Beispiele:\n'
                '192.168.1.100\n'
                '10.0.0.0/8\n'
                '172.16.0.0/12\n'
                'Diese IPs können während der Wartung auf die Website zugreifen.'
            ),
        }),
        (_('Admin Access'), {
            'fields': ('allow_admin_during_maintenance',),
            'description': _(
                'Wenn aktiviert, können Superuser auch ohne IP-Whitelist auf /admin/ zugreifen. '
                'Dies ist für Notfälle empfohlen.'
            ),
        }),
        (_('Information'), {
            'fields': ('updated_at', 'updated_by'),
            'classes': ('collapse',)
        }),
    )
    readonly_fields = ('updated_at', 'updated_by')
    
    def changelist_view(self, request, extra_context=None):
        """Redirect to the single config object if it exists."""
        from mgmt.models import MaintenanceConfig
        config_obj = MaintenanceConfig.get_config()
        return self.change_view(request, str(config_obj.pk), extra_context)
    
    def save_model(self, request, obj, form, change):
        """Set the user who made the change."""
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)
    
    def has_add_permission(self, request):
        """Only allow one instance (singleton)."""
        from mgmt.models import MaintenanceConfig
        from django.db import OperationalError
        try:
            return not MaintenanceConfig.objects.exists()
        except OperationalError as e:
            # Tabelle existiert noch nicht (Migration nicht ausgeführt)
            if 'no such table' in str(e).lower() or 'does not exist' in str(e).lower():
                # Erlaube Erstellung, damit Migration ausgeführt werden kann
                return True
            raise  # Re-raise if it's a different OperationalError
    
    def has_delete_permission(self, request, obj=None):
        """Prevent deletion."""
        return False


@admin.register(GameConfiguration)
class GameConfigurationAdmin(admin.ModelAdmin):
    """Singleton settings for game workflow (FEZitty / MCC counters)."""

    list_display = (
        'device_session_timeout_minutes',
        'end_device_sessions_on_round_start',
        'end_device_sessions_on_round_stop',
        'updated_at',
        'updated_by',
    )
    fieldsets = (
        (_('Geräte-Sessions'), {
            'fields': (
                'device_session_timeout_minutes',
                'end_device_sessions_on_round_start',
                'end_device_sessions_on_round_stop',
            ),
            'description': _(
                'Steuert, wann aktive Geräte-Sessions beendet werden. '
                'Standalone-Radler am Counter (nicht im Game) haben immer Vorrang.'
            ),
        }),
        (_('Information'), {
            'fields': ('updated_at', 'updated_by'),
            'classes': ('collapse',),
        }),
    )
    readonly_fields = ('updated_at', 'updated_by')

    def has_add_permission(self, request):
        return not GameConfiguration.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(GunicornConfig)
class GunicornConfigAdmin(admin.ModelAdmin):
    """
    Admin interface for configuring Gunicorn server settings.
    
    This is a singleton model - only one configuration instance exists.
    Changes require a server restart to take effect.
    """
    list_display = ('log_level_display', 'workers_display', 'threads_display', 'worker_class_display', 'updated_at', 'updated_by')
    fieldsets = (
        (_('Gunicorn Log Level Configuration'), {
            'fields': ('log_level',),
            'description': _(
                'Select the log level for the Gunicorn server. '
                'Changes require a server restart to take effect.'
            ),
        }),
        (_('Worker Configuration'), {
            'fields': ('workers', 'threads', 'worker_class'),
            'description': _(
                'Configure the number of workers and threads. '
                '<strong>Recommended combinations:</strong><br>'
                '<ul>'
                '<li><strong>Small servers (1-2 CPU):</strong> 2-3 Workers, 2-4 Threads</li>'
                '<li><strong>Medium servers (4 CPU):</strong> 5-7 Workers, 2-4 Threads</li>'
                '<li><strong>Large servers (8+ CPU):</strong> 9-17 Workers, 2-4 Threads</li>'
                '</ul>'
                '<strong>Formula:</strong> Workers = (CPU * 2) + 1, Threads = 2-4 (depending on I/O intensity)<br>'
                '<strong>Note:</strong> Threads are only used when worker_class="gthread".'
            ),
        }),
        (_('Information'), {
            'fields': ('updated_at', 'updated_by'),
            'classes': ('collapse',)
        }),
    )
    readonly_fields = ('updated_at', 'updated_by')
    
    def log_level_display(self, obj):
        """Display the log level with description."""
        level = obj.get_log_level_display()
        colors = {
            'debug': '#666666',
            'info': '#0066CC',
            'warning': '#FF9900',
            'error': '#CC0000',
            'critical': '#990000',
        }
        color = colors.get(obj.log_level, '#000000')
        return mark_safe(
            f'<span style="color: {color}; font-weight: bold;">{level}</span>'
        )
    log_level_display.short_description = _('Log Level')
    
    def workers_display(self, obj):
        """Display worker count with auto-calculation info."""
        if obj.workers > 0:
            return f"{obj.workers} ({_('manual')})"
        import multiprocessing
        auto_count = multiprocessing.cpu_count() * 2 + 1
        return f"{auto_count} ({_('automatic')})"
    workers_display.short_description = _('Workers')
    
    def threads_display(self, obj):
        """Display thread count."""
        return f"{obj.threads}"
    threads_display.short_description = _('Threads')
    
    def worker_class_display(self, obj):
        """Display worker class with description."""
        return obj.get_worker_class_display()
    worker_class_display.short_description = _('Worker Class')
    
    def changelist_view(self, request, extra_context=None):
        """Redirect to the single config object if it exists."""
        config_obj = GunicornConfig.get_config()
        return self.change_view(request, str(config_obj.pk), extra_context)
    
    def save_model(self, request, obj, form, change):
        """Set the user who made the change and show restart notice."""
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)
        
        # Show message that restart is required with link to server control
        from django.urls import reverse
        server_control_url = reverse('admin:mgmt_server_control')
        messages.warning(
            request,
            mark_safe(
                _(
                    'Gunicorn-Konfiguration wurde aktualisiert. '
                    'Bitte starten Sie den Server neu, damit die Änderungen wirksam werden. '
                    '<a href="{}">Server Control öffnen</a>'
                ).format(server_control_url)
            )
        )
    
    def has_add_permission(self, request):
        """Only allow one instance (singleton)."""
        return not GunicornConfig.objects.exists()
    
    def has_delete_permission(self, request, obj=None):
        """Prevent deletion of the configuration."""
        return False
    
    def response_change(self, request, obj):
        """Add link to server control after saving."""
        response = super().response_change(request, obj)
        # Add link to server control in the message
        from django.urls import reverse
        server_control_url = reverse('admin:mgmt_server_control')
        return response


# --- ANALYTICS & REPORTING ---
# Register analytics URLs with the admin site
from mgmt.analytics import analytics_dashboard, analytics_data_api, export_data, hierarchy_breakdown
from django.urls import path

# Override admin site's get_urls to include analytics URLs
# Override get_app_list to control app ordering in admin menu
_original_get_app_list = admin.site.get_app_list


def _order_models_after_cyclist(api_models, trailing_custom=None):
    """Place cyclist-related menu entries directly under Cyclist (Radler)."""
    followup_object_names = ['CyclistDeviceCurrentMileage']
    by_object = {m.get('object_name'): m for m in api_models if m.get('object_name')}

    followups = []
    for name in followup_object_names:
        entry = by_object.get(name)
        if entry:
            followups.append(entry)
    if trailing_custom:
        followups.extend(trailing_custom)

    skip_names = set(followup_object_names)
    skip_names.add('Velos Redeem')

    result = []
    inserted = False
    for model in api_models:
        name = model.get('object_name')
        if name in skip_names:
            continue
        result.append(model)
        if name == 'Cyclist':
            result.extend(followups)
            inserted = True

    if not inserted and followups:
        result.extend(followups)

    return result


def get_app_list_with_custom_ordering(self, request, app_label=None):
    """
    Custom app list ordering: MCC Core API & Models first, then Kiosk, then IOT Management last.
    Also adds Server Management links to the Mgmt app menu.
    """
    from django.urls import reverse
    from django.utils.translation import gettext_lazy as _
    
    app_dict = self._build_app_dict(request, app_label)

    from mgmt.velos_redeem_views import user_can_redeem_velos
    from api.velo_consolidate_views import user_can_transfer_group_velos

    velos_redeem_menu = None
    if user_can_redeem_velos(request.user):
        if 'api' not in app_dict:
            app_dict['api'] = {
                'name': _('Gruppen & Radler'),
                'app_label': 'api',
                'app_url': reverse('admin:api_velos_redeem'),
                'has_module_perms': True,
                'models': [],
            }
        velos_redeem_menu = {
            'name': _('Velos einlösen'),
            'object_name': 'Velos Redeem',
            'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
            'admin_url': reverse('admin:api_velos_redeem'),
            'add_url': None,
            'view_only': True,
        }

    velos_consolidate_menu = None
    if user_can_transfer_group_velos(request.user):
        if 'api' not in app_dict:
            app_dict['api'] = {
                'name': _('Gruppen & Radler'),
                'app_label': 'api',
                'app_url': reverse('admin:api_group_velo_consolidate'),
                'has_module_perms': True,
                'models': [],
            }
        velos_consolidate_menu = {
            'name': _('Velo-Konsolidierung'),
            'object_name': 'Group Velo Consolidate',
            'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
            'admin_url': reverse('admin:api_group_velo_consolidate'),
            'add_url': None,
            'view_only': True,
        }
    
    # Extract Travel-related models from api app to create separate "Reisen" menu
    travel_models = []
    if 'api' in app_dict:
        api_models = app_dict['api']['models']
        travel_model_names = ['TravelTrack', 'Milestone', 'GroupTravelStatus', 'TravelHistory', 'GroupMilestoneAchievement', 'LeafGroupTravelContribution']
        # Separate travel models from other api models
        travel_models = [m for m in api_models if m.get('object_name') in travel_model_names]
        # Remove travel models from api app
        app_dict['api']['models'] = [m for m in api_models if m.get('object_name') not in travel_model_names]

    if 'api' in app_dict:
        trailing = []
        if velos_redeem_menu:
            trailing.append(velos_redeem_menu)
        if velos_consolidate_menu:
            trailing.append(velos_consolidate_menu)
        app_dict['api']['models'] = _order_models_after_cyclist(
            app_dict['api']['models'],
            trailing_custom=trailing,
        )

    if request.user.has_perm("iot.view_mqtt_diagnostics"):
        mqtt_diag_menu = {
            "name": _("MQTT-Diagnose"),
            "object_name": "MQTT Diagnostics",
            "perms": {"add": False, "change": False, "delete": False, "view": True},
            "admin_url": reverse("admin:iot_mqtt_diagnostics"),
            "add_url": None,
            "view_only": True,
        }
        if "iot" in app_dict:
            app_dict["iot"]["models"].insert(0, mqtt_diag_menu)
        else:
            app_dict["iot"] = {
                "name": _("IoT Management"),
                "app_label": "iot",
                "app_url": reverse("admin:iot_mqtt_diagnostics"),
                "has_module_perms": True,
                "models": [mqtt_diag_menu],
            }
    
    # Keep Eventboard app in menu (will be reordered below)
    
    # Add Server Management links to Mgmt app menu (only for superusers)
    if 'mgmt' in app_dict and request.user.is_superuser:
        server_management_models = [
            {
                'name': _('Server Control'),
                'object_name': 'Server Control',
                'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                'admin_url': reverse('admin:mgmt_server_control'),
                'add_url': None,
                'view_only': True,
            },
            {
                'name': _('Maintenance Control'),
                'object_name': 'Maintenance Control',
                'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                'admin_url': reverse('admin:mgmt_maintenance_control'),
                'add_url': None,
                'view_only': True,
            },
            {
                'name': _('View Application Logs'),
                'object_name': 'View Application Logs',
                'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                'admin_url': reverse('admin:mgmt_log_file_list'),
                'add_url': None,
                'view_only': True,
            },
            {
                'name': _('Backup Management'),
                'object_name': 'Backup Management',
                'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                'admin_url': reverse('admin:mgmt_backup_control'),
                'add_url': None,
                'view_only': True,
            },
        ]
        # Insert Server Management models at the beginning of the models list
        app_dict['mgmt']['models'] = server_management_models + app_dict['mgmt']['models']
    
    from minecraft.services.preset_permissions import (
        user_can_access_minecraft_city,
        user_can_access_minecraft_control,
        user_can_access_minecraft_shop,
        user_can_manage_assigned_protected_regions,
        user_can_manage_auth_failover,
        user_can_manage_builder_sessions,
        user_can_manage_grant_catalog,
        user_can_manage_vehiclesplus_packs,
        user_can_manage_minecraft_accounts,
        user_can_manage_minecraft_operators,
        user_can_manage_minecraft_stations,
        user_can_manage_player_sessions,
        user_can_run_arena_sim,
    )
    from luanti.services.permissions import (
        user_can_access_luanti_arena,
        user_can_access_luanti_city,
        user_can_access_luanti_control,
        user_can_access_luanti_shop,
        user_can_manage_luanti_accounts,
        user_can_manage_luanti_regions,
        user_can_manage_luanti_sessions,
        user_can_manage_luanti_stations,
        user_can_manage_luanti_game_mods,
        user_can_run_luanti_arena_sim,
    )
    from luanti.services.city_preset_permissions import user_can_manage_city_presets

    # Custom perms (e.g. manage_player_sessions) do not put 'minecraft' into
    # Django's default app_dict — inject an empty app so operator tiles appear.
    needs_minecraft_menu = (
        user_can_access_minecraft_control(request.user)
        or user_can_access_minecraft_city(request.user)
        or user_can_access_minecraft_shop(request.user)
        or user_can_manage_player_sessions(request.user)
        or user_can_manage_builder_sessions(request.user)
        or user_can_manage_grant_catalog(request.user)
        or user_can_manage_vehiclesplus_packs(request.user)
        or user_can_manage_minecraft_accounts(request.user)
        or user_can_manage_minecraft_operators(request.user)
        or user_can_manage_minecraft_stations(request.user)
        or user_can_manage_auth_failover(request.user)
        or user_can_manage_assigned_protected_regions(request.user)
        or user_can_run_arena_sim(request.user)
        or request.user.has_perm('minecraft.view_minecraftshopitem')
        or request.user.has_perm('minecraft.view_minecraftshopcategory')
        or request.user.has_perm('minecraft.view_minecraftplayaccount')
        or request.user.has_perm('minecraft.change_minecraftplayaccount')
        or request.user.has_perm('minecraft.view_minecraftarenalane')
        or request.user.has_perm('minecraft.change_minecraftarenalane')
        or request.user.has_perm('minecraft.view_minecraftarenamotionsettings')
        or request.user.has_perm('minecraft.change_minecraftarenamotionsettings')
    )
    if 'minecraft' not in app_dict and needs_minecraft_menu:
        app_dict['minecraft'] = {
            'name': _('Minecraft'),
            'app_label': 'minecraft',
            'app_url': '/admin/minecraft/',
            'has_module_perms': True,
            'models': [],
        }

    if 'minecraft' in app_dict:
        minecraft_management_models = []
        default_models = list(app_dict['minecraft']['models'])
        models_by_object = {m['object_name']: m for m in default_models}

        # --- Steuerung ---
        if user_can_access_minecraft_control(request.user):
            minecraft_management_models.append(
                {
                    'name': _('Control'),
                    'object_name': 'Minecraft Control',
                    'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:minecraft_control'),
                    'add_url': None,
                    'view_only': True,
                }
            )
        if user_can_manage_auth_failover(request.user):
            minecraft_management_models.append(
                {
                    'name': _('Auth-Failover'),
                    'object_name': 'Minecraft Auth Failover',
                    'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:minecraft_auth_failover'),
                    'add_url': None,
                    'view_only': True,
                }
            )

        # --- Account-Management + Sessions (directly under Auth-Failover) ---
        if user_can_manage_minecraft_accounts(request.user) or user_can_manage_minecraft_operators(
            request.user
        ):
            minecraft_management_models.append(
                {
                    'name': _('Account-Management'),
                    'object_name': 'Minecraft Accounts',
                    'perms': {
                        'add': user_can_manage_minecraft_accounts(request.user),
                        'change': user_can_manage_minecraft_accounts(request.user),
                        'delete': user_can_manage_minecraft_accounts(request.user),
                        'view': True,
                    },
                    'admin_url': reverse('admin:minecraft_accounts'),
                    'add_url': reverse('admin:minecraft_accounts') + '?create=1'
                    if user_can_manage_minecraft_accounts(request.user)
                    else None,
                    'view_only': not user_can_manage_minecraft_accounts(request.user),
                }
            )
        elif (
            request.user.has_perm('minecraft.view_minecraftplayaccount')
            or request.user.has_perm('minecraft.change_minecraftplayaccount')
        ):
            # Legacy fallback only when unified account perm is missing.
            minecraft_management_models.append(
                {
                    'name': _('Spieler-Accounts'),
                    'object_name': 'MinecraftPlayAccount',
                    'perms': {
                        'add': request.user.has_perm('minecraft.add_minecraftplayaccount'),
                        'change': request.user.has_perm('minecraft.change_minecraftplayaccount'),
                        'delete': request.user.has_perm('minecraft.delete_minecraftplayaccount'),
                        'view': request.user.has_perm('minecraft.view_minecraftplayaccount'),
                    },
                    'admin_url': reverse('admin:minecraft_minecraftplayaccount_changelist'),
                    'add_url': reverse('admin:minecraft_minecraftplayaccount_add')
                    if request.user.has_perm('minecraft.add_minecraftplayaccount')
                    else None,
                    'view_only': not request.user.has_perm('minecraft.change_minecraftplayaccount'),
                }
            )
        if user_can_manage_minecraft_stations(request.user):
            minecraft_management_models.append(
                {
                    'name': _('Stationen (PCs)'),
                    'object_name': 'Minecraft Stations',
                    'perms': {
                        'add': True,
                        'change': True,
                        'delete': True,
                        'view': True,
                    },
                    'admin_url': reverse('admin:minecraft_stations'),
                    'add_url': reverse('admin:minecraft_stations') + '?create=1',
                    'view_only': False,
                }
            )
        if user_can_manage_player_sessions(request.user):
            minecraft_management_models.append(
                {
                    'name': _('Spieler-Sessions'),
                    'object_name': 'Minecraft Player Sessions',
                    'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:minecraft_player_sessions'),
                    'add_url': None,
                    'view_only': True,
                }
            )
        if user_can_manage_builder_sessions(request.user):
            if not user_can_manage_minecraft_accounts(request.user):
                minecraft_management_models.append(
                    {
                        'name': _('Bau-Accounts'),
                        'object_name': 'Bau-Accounts',
                        'perms': {'add': False, 'change': True, 'delete': False, 'view': True},
                        'admin_url': reverse('admin:minecraft_minecraftbuilderaccount_changelist'),
                        'add_url': None,
                        'view_only': False,
                    }
                )
            minecraft_management_models.append(
                {
                    'name': _('Bau-Sessions'),
                    'object_name': 'Minecraft Builder Sessions',
                    'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:minecraft_builder_sessions'),
                    'add_url': None,
                    'view_only': True,
                }
            )

        if user_can_manage_player_sessions(request.user) or user_can_manage_builder_sessions(request.user):
            minecraft_management_models.append(
                {
                    'name': _('Session-Warteliste'),
                    'object_name': 'Minecraft Waitlist',
                    'perms': {'add': False, 'change': True, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:minecraft_waitlist_manage'),
                    'add_url': None,
                    'view_only': False,
                }
            )
            minecraft_management_models.append(
                {
                    'name': _('Wartelisten-Anzeige'),
                    'object_name': 'Minecraft Waitlist Display',
                    'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:minecraft_waitlist_display'),
                    'add_url': None,
                    'view_only': True,
                }
            )

        if user_can_manage_grant_catalog(request.user):
            minecraft_management_models.append(
                {
                    'name': _('Vergabe-Katalog'),
                    'object_name': 'Minecraft Grant Catalog',
                    'perms': {'add': True, 'change': True, 'delete': True, 'view': True},
                    'admin_url': reverse('admin:minecraft_grant_catalog_list'),
                    'add_url': reverse('admin:minecraft_grant_catalog_add'),
                    'view_only': False,
                }
            )
        if user_can_manage_vehiclesplus_packs(request.user):
            minecraft_management_models.append(
                {
                    'name': _('VehiclesPlus Resourcepack'),
                    'object_name': 'Minecraft VehiclesPlus Pack',
                    'perms': {'add': False, 'change': True, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:minecraft_vehiclesplus_pack'),
                    'add_url': None,
                    'view_only': False,
                }
            )

        if user_can_access_minecraft_city(request.user):
            minecraft_management_models.append(
                {
                    'name': _('Stadtsteuerung'),
                    'object_name': 'Minecraft City',
                    'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:minecraft_city'),
                    'add_url': None,
                    'view_only': True,
                }
            )
        if user_can_manage_assigned_protected_regions(request.user):
            minecraft_management_models.append(
                {
                    'name': _('Meine Bauzonen'),
                    'object_name': 'Minecraft My Build Zones',
                    'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:minecraft_my_build_zones'),
                    'add_url': None,
                    'view_only': True,
                }
            )

        # --- Arena (directly under Meine Bauzonen) ---
        if user_can_manage_player_sessions(request.user):
            minecraft_management_models.append(
                {
                    'name': _('Arena-Steuerung'),
                    'object_name': 'Minecraft Arena Control',
                    'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:minecraft_arena_control'),
                    'add_url': None,
                    'view_only': True,
                }
            )
        if (
            request.user.has_perm('minecraft.view_minecraftarenalane')
            or request.user.has_perm('minecraft.change_minecraftarenalane')
        ):
            minecraft_management_models.append(
                {
                    'name': _('Arena-Bahnen (Geometrie)'),
                    'object_name': 'MinecraftArenaLane',
                    'perms': {
                        'add': request.user.has_perm('minecraft.add_minecraftarenalane'),
                        'change': request.user.has_perm('minecraft.change_minecraftarenalane'),
                        'delete': request.user.has_perm('minecraft.delete_minecraftarenalane'),
                        'view': request.user.has_perm('minecraft.view_minecraftarenalane'),
                    },
                    'admin_url': reverse('admin:minecraft_minecraftarenalane_changelist'),
                    'add_url': reverse('admin:minecraft_minecraftarenalane_add')
                    if request.user.has_perm('minecraft.add_minecraftarenalane')
                    else None,
                    'view_only': not request.user.has_perm('minecraft.change_minecraftarenalane'),
                }
            )
        if (
            request.user.has_perm('minecraft.view_minecraftarenamotionsettings')
            or request.user.has_perm('minecraft.change_minecraftarenamotionsettings')
        ):
            minecraft_management_models.append(
                {
                    'name': _('Arena-Motion-Einstellungen'),
                    'object_name': 'MinecraftArenaMotionSettings',
                    'perms': {
                        'add': request.user.has_perm('minecraft.add_minecraftarenamotionsettings'),
                        'change': request.user.has_perm('minecraft.change_minecraftarenamotionsettings'),
                        'delete': False,
                        'view': request.user.has_perm('minecraft.view_minecraftarenamotionsettings'),
                    },
                    'admin_url': reverse(
                        'admin:minecraft_minecraftarenamotionsettings_changelist'
                    ),
                    'add_url': None,
                    'view_only': not request.user.has_perm(
                        'minecraft.change_minecraftarenamotionsettings'
                    ),
                }
            )
        if user_can_run_arena_sim(request.user):
            minecraft_management_models.append(
                {
                    'name': _('Arena-Simulation'),
                    'object_name': 'Minecraft Arena Sim',
                    'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:minecraft_arena_sim'),
                    'add_url': None,
                    'view_only': True,
                }
            )

        # --- Shop ---
        if user_can_access_minecraft_shop(request.user):
            minecraft_management_models.append(
                {
                    'name': _('Shop-Betrieb'),
                    'object_name': 'Minecraft Shop Ops',
                    'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:minecraft_shop_ops'),
                    'add_url': None,
                    'view_only': True,
                }
            )
            minecraft_management_models.append(
                {
                    'name': _('Shop-Import'),
                    'object_name': 'EconomyShopGUI Import',
                    'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:minecraft_import_shop'),
                    'add_url': None,
                    'view_only': True,
                }
            )
            minecraft_management_models.append(
                {
                    'name': _('Shop-Kaufguthaben'),
                    'object_name': 'MinecraftShopPurchaseCredit',
                    'perms': {
                        'add': request.user.has_perm('minecraft.add_minecraftshoppurchasecredit'),
                        'change': request.user.has_perm('minecraft.change_minecraftshoppurchasecredit'),
                        'delete': request.user.has_perm('minecraft.delete_minecraftshoppurchasecredit'),
                        'view': True,
                    },
                    'admin_url': reverse('admin:minecraft_minecraftshoppurchasecredit_changelist'),
                    'add_url': reverse('admin:minecraft_minecraftshoppurchasecredit_add')
                    if request.user.has_perm('minecraft.add_minecraftshoppurchasecredit')
                    else None,
                    'view_only': not request.user.has_perm(
                        'minecraft.change_minecraftshoppurchasecredit'
                    ),
                }
            )
        if user_can_access_minecraft_shop(request.user) or request.user.has_perm(
            'minecraft.view_minecraftshopitem'
        ):
            minecraft_management_models.append(
                {
                    'name': _('Shop-Artikel'),
                    'object_name': 'Shop Item Search',
                    'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:minecraft_minecraftshopitem_changelist'),
                    'add_url': None,
                    'view_only': True,
                }
            )
        shop_categories = models_by_object.get('MinecraftShopCategory')
        if shop_categories and (
            user_can_access_minecraft_shop(request.user)
            or request.user.has_perm('minecraft.view_minecraftshopcategory')
        ):
            category_entry = dict(shop_categories)
            category_entry['name'] = _('Shop-Kategorien')
            minecraft_management_models.append(category_entry)

        hidden_object_names = frozenset({
            'MinecraftTeamRegistration',
            'MinecraftBuilderAccount',
            'MinecraftPlayAccount',
            'MinecraftShopItem',
            'MinecraftShopCategory',
            'MinecraftShopPurchaseCredit',
        })
        technical_order = [
            'MinecraftIntegrationConfig',
            'MinecraftOutboxEvent',
            'MCSession',
            'MinecraftPlayerScoreboardSnapshot',
            'MinecraftWorkerState',
        ]
        order_index = {name: index for index, name in enumerate(technical_order)}
        remaining_models = [
            model
            for model in default_models
            if model.get('object_name') not in hidden_object_names
        ]
        remaining_models.sort(
            key=lambda model: order_index.get(model.get('object_name'), 999)
        )

        if minecraft_management_models or remaining_models:
            app_dict['minecraft']['models'] = minecraft_management_models + remaining_models

    needs_luanti_menu = (
        user_can_access_luanti_control(request.user)
        or user_can_access_luanti_city(request.user)
        or user_can_access_luanti_shop(request.user)
        or user_can_access_luanti_arena(request.user)
        or user_can_manage_luanti_accounts(request.user)
        or user_can_manage_luanti_sessions(request.user)
        or user_can_manage_luanti_stations(request.user)
        or user_can_manage_luanti_regions(request.user)
        or user_can_manage_luanti_game_mods(request.user)
        or user_can_manage_city_presets(request.user)
        or request.user.has_perm('luanti.view_luantiaccount')
    )
    if 'luanti' not in app_dict and needs_luanti_menu:
        app_dict['luanti'] = {
            'name': _('Luanti'),
            'app_label': 'luanti',
            'app_url': '/admin/luanti/',
            'has_module_perms': True,
            'models': [],
        }
    if 'luanti' in app_dict:
        luanti_tiles = []
        if user_can_access_luanti_control(request.user):
            luanti_tiles.append(
                {
                    'name': _('Control'),
                    'object_name': 'Luanti Control',
                    'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:luanti_control'),
                    'add_url': None,
                    'view_only': True,
                }
            )
        luanti_game_mods_tile = None
        if user_can_manage_luanti_game_mods(request.user):
            luanti_game_mods_tile = {
                'name': _('Spiel-Mods'),
                'object_name': 'Luanti Game Mods',
                'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                'admin_url': reverse('admin:luanti_game_mods'),
                'add_url': None,
                'view_only': True,
            }
        if user_can_manage_luanti_accounts(request.user):
            luanti_tiles.append(
                {
                    'name': _('Accounts'),
                    'object_name': 'Luanti Accounts',
                    'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:luanti_accounts'),
                    'add_url': None,
                    'view_only': True,
                }
            )
        if user_can_manage_luanti_sessions(request.user):
            luanti_tiles.append(
                {
                    'name': _('Sessions'),
                    'object_name': 'Luanti Sessions',
                    'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:luanti_sessions'),
                    'add_url': None,
                    'view_only': True,
                }
            )
        luanti_shop_ops_tile = None
        if user_can_access_luanti_shop(request.user):
            luanti_shop_ops_tile = {
                'name': _('Shop'),
                'object_name': 'Luanti Shop Ops',
                'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                'admin_url': reverse('admin:luanti_shop_ops'),
                'add_url': None,
                'view_only': True,
            }
        if user_can_access_luanti_city(request.user):
            luanti_tiles.append(
                {
                    'name': _('Stadtsteuerung'),
                    'object_name': 'Luanti City',
                    'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:luanti_city'),
                    'add_url': None,
                    'view_only': True,
                }
            )
        if user_can_manage_city_presets(request.user) or user_can_access_luanti_city(request.user):
            luanti_tiles.append(
                {
                    'name': _('Stadt-Presets'),
                    'object_name': 'Luanti City Presets',
                    'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:luanti_preset_list'),
                    'add_url': None,
                    'view_only': True,
                }
            )
        if user_can_manage_luanti_regions(request.user):
            luanti_tiles.append(
                {
                    'name': _('Geschützte Regionen'),
                    'object_name': 'Luanti Protected Regions',
                    'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:luanti_regions'),
                    'add_url': None,
                    'view_only': True,
                }
            )
        luanti_arena_tile = None
        if user_can_access_luanti_arena(request.user):
            luanti_arena_tile = {
                'name': _('Arena / Loren'),
                'object_name': 'Luanti Arena',
                'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                'admin_url': reverse('admin:luanti_arena'),
                'add_url': None,
                'view_only': True,
            }
        luanti_stations_tile = None
        if user_can_manage_luanti_stations(request.user):
            luanti_stations_tile = {
                'name': _('Spiel-PCs (Operator)'),
                'object_name': 'Luanti Stations',
                'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                'admin_url': reverse('admin:luanti_stations'),
                'add_url': None,
                'view_only': True,
            }
        default_luanti = list(app_dict['luanti'].get('models') or [])
        luanti_shop_model_order = (
            'LuantiShopCategory',
            'LuantiShopItem',
            'LuantiShopPurchaseCredit',
            'LuantiShopTransaction',
            'LuantiPlanMaterializeTransaction',
        )
        models_by_object = {
            m.get('object_name'): m for m in default_luanti if m.get('object_name')
        }
        luanti_shop_section = []
        if luanti_shop_ops_tile:
            luanti_shop_section.append(luanti_shop_ops_tile)
        for object_name in luanti_shop_model_order:
            entry = models_by_object.get(object_name)
            if entry:
                luanti_shop_section.append(entry)
        hidden_luanti_shop = frozenset(luanti_shop_model_order)
        luanti_arena_model_order = (
            'LuantiArenaLane',
            'LuantiArenaMotionSettings',
        )
        hidden_luanti_arena = frozenset(luanti_arena_model_order)
        luanti_arena_section = []
        if luanti_arena_tile:
            luanti_arena_section.append(luanti_arena_tile)
        if user_can_run_luanti_arena_sim(request.user):
            luanti_arena_section.append(
                {
                    'name': _('Arena-Simulation'),
                    'object_name': 'Luanti Arena Sim',
                    'perms': {'add': False, 'change': False, 'delete': False, 'view': True},
                    'admin_url': reverse('admin:luanti_arena_sim'),
                    'add_url': None,
                    'view_only': True,
                }
            )
        for object_name in luanti_arena_model_order:
            entry = models_by_object.get(object_name)
            if entry:
                luanti_arena_section.append(entry)
        hidden_luanti_stations = frozenset({'LuantiStation'})
        luanti_stations_section = []
        if luanti_stations_tile:
            luanti_stations_section.append(luanti_stations_tile)
        station_mgmt = models_by_object.get('LuantiStation')
        if station_mgmt:
            luanti_stations_section.append(station_mgmt)
        hidden_luanti_registry = frozenset({'LuantiRegisteredItem'})
        hidden_luanti_game_mod_db = frozenset(
            {'LuantiGameMod', 'LuantiGameModInstallLog'}
        )
        registry_entry = models_by_object.get('LuantiRegisteredItem')
        other_luanti_models = [
            m
            for m in default_luanti
            if m.get('object_name') not in hidden_luanti_shop
            and m.get('object_name') not in hidden_luanti_arena
            and m.get('object_name') not in hidden_luanti_stations
            and m.get('object_name') not in hidden_luanti_registry
            and m.get('object_name') not in hidden_luanti_game_mod_db
        ]
        merged_luanti = []
        for tile in luanti_tiles:
            merged_luanti.append(tile)
        merged_luanti.extend(luanti_arena_section)
        luanti_menu_tail = []
        if luanti_game_mods_tile:
            luanti_menu_tail.append(luanti_game_mods_tile)
        if registry_entry:
            luanti_menu_tail.append(registry_entry)
        if luanti_shop_section:
            luanti_menu_tail.extend(luanti_shop_section)
        app_dict['luanti']['models'] = (
            merged_luanti + other_luanti_models + luanti_menu_tail + luanti_stations_section
        )
    
    app_list = list(app_dict.values())
    
    # Add custom menu item for "Reisen" (Travels) with travel-related models
    # Show for superusers and operators (if they have permissions)
    if travel_models:
        try:
            # Check if user has any travel-related permissions
            has_travel_perms = (
                request.user.is_superuser or
                request.user.has_perm('api.view_traveltrack') or
                request.user.has_perm('api.view_milestone') or
                request.user.has_perm('api.view_grouptravelstatus') or
                request.user.has_perm('api.view_travelhistory')
            )
            
            if has_travel_perms:
                travel_app = {
                    'name': _('Reisen'),
                    'app_label': 'travels',
                    'app_url': reverse('admin:api_traveltrack_changelist'),
                    'has_module_perms': has_travel_perms,
                    'models': travel_models,
                }
                app_list.append(travel_app)
        except Exception:
            # Silently fail if URLs are not available
            pass
    
    # Add custom menu items for "Historische Berichte & Analysen" and "Session Management"
    # These appear as separate apps in the admin menu, positioned above Mgmt
    # Only show these menus for superusers (not for operators)
    if request.user.is_superuser:
        try:
            analytics_app = {
                'name': _('Historical Reports & Analytics'),
                'app_label': 'analytics',
                'app_url': reverse('admin:api_analytics_dashboard'),
                'has_module_perms': request.user.is_superuser,
                'models': [
                    {
                        'name': _('Analytics Dashboard'),
                        'object_name': 'Analytics Dashboard',
                        'perms': {'add': False, 'change': False, 'delete': False, 'view': request.user.is_superuser},
                        'admin_url': reverse('admin:api_analytics_dashboard'),
                        'add_url': None,
                        'view_only': True,
                    },
                    {
                        'name': _('Hierarchy Breakdown'),
                        'object_name': 'Hierarchy Breakdown',
                        'perms': {'add': False, 'change': False, 'delete': False, 'view': request.user.is_superuser},
                        'admin_url': reverse('admin:api_analytics_hierarchy'),
                        'add_url': None,
                        'view_only': True,
                    },
                ],
            }
            
            session_app = {
                'name': _('Session Management'),
                'app_label': 'session_management',
                'app_url': reverse('admin:game_session_dashboard'),
                'has_module_perms': request.user.is_superuser,
                'models': [
                    {
                        'name': _('Session Dashboard'),
                        'object_name': 'Session Dashboard',
                        'perms': {'add': False, 'change': False, 'delete': False, 'view': request.user.is_superuser},
                        'admin_url': reverse('admin:game_session_dashboard'),
                        'add_url': None,
                        'view_only': True,
                    },
                ],
            }
            
            app_list.append(analytics_app)
            app_list.append(session_app)
        except Exception:
            # Silently fail if URLs are not available
            pass
    
    # Define custom ordering
    # Apps with lower numbers appear first, higher numbers appear last
    # Note: Include both German and English translations for proper ordering in both locales
    app_ordering = {
        # Top level - Groups & Cyclists
        'Gruppen & Radler': 0,  # German
        'Groups & Cyclists': 0,  # English
        'MCC Core API & Models': 0,  # Old name (for compatibility)
        # Travels
        'Reisen': 2,  # German
        'Travels': 2,  # English
        # Eventboard
        'Eventboard': 3,
        # MCC Game Interface
        'MCC Game Interface': 4,  # English
        'MCC Spiel-Interface': 4,  # German
        # Historical Reports & Analytics
        'Historical Reports & Analytics': 5,  # English
        'Historische Berichte & Analysen': 5,  # German
        # Session Management
        'Session Management': 6,
        # IOT Management
        'IOT Management': 7,
        # Kiosk Management
        'Kiosk Management': 8,
        # MCC Live Map
        'MCC Live Map': 9,
        # Leaderboard
        'Leaderboard': 10,
        # Ranking
        'Ranking': 11,
        # Minecraft Verwaltung and Mgmt at the end
        'Minecraft Verwaltung': 98,  # German
        'Minecraft': 97,
        'Luanti': 96,
        'Mgmt': 99,
        # Authentication and Authorization at the very end (under Mgmt)
        'Authentication and Authorization': 100,  # English
        'Authentifizierung und Autorisierung': 100,  # German
    }
    
    # Sort apps by custom ordering, then alphabetically for others
    # Convert lazy translation strings to actual strings for comparison
    app_list.sort(key=lambda x: (app_ordering.get(str(x['name']), 50), str(x['name']).lower()))

    # Hide empty app sections (e.g. "Gruppen & Radler" when operator has no group/cyclist perms)
    app_list = [app for app in app_list if app.get('models')]

    return app_list

admin.site.get_app_list = get_app_list_with_custom_ordering.__get__(admin.site, type(admin.site))

# Import performance admin
from mgmt.admin_performance import RequestLogAdmin, PerformanceMetricAdmin, AlertRuleAdmin

# --- YEAR END SNAPSHOT ADMIN ---
@admin.register(YearEndSnapshot)
class YearEndSnapshotAdmin(admin.ModelAdmin):
    list_display = ('group', 'period_type_display', 'snapshot_date', 'period_start_date', 'period_end_date', 
                    'group_total_km_display', 'group_total_velos', 'group_total_spendable',
                    'is_undone', 'undo_action', 'created_by', 'created_at')
    list_filter = ('period_type', 'is_undone', 'snapshot_date', 'created_at')
    search_fields = ('group__name',)
    readonly_fields = ('group', 'snapshot_date', 'period_start_date', 'period_end_date', 'period_type',
                       'group_total_km', 'group_total_velos', 'group_total_spendable',
                       'created_by', 'created_at',
                       'is_undone', 'undone_at', 'undone_by', 'details_count', 'details_link', 'undo_action')
    date_hierarchy = 'snapshot_date'
    change_list_template = 'admin/api/yearendsnapshot_change_list.html'
    change_form_template = 'admin/api/yearendsnapshot_change_form.html'
    
    fieldsets = (
        (_("Abschluss-Informationen"), {
            'fields': ('group', 'period_type', 'snapshot_date', 'period_start_date', 'period_end_date')
        }),
        (_("Gespeicherte Werte"), {
            'fields': (
                'group_total_km', 'group_total_velos', 'group_total_spendable',
                'details_count', 'details_link',
            )
        }),
        (_("Erstellt"), {
            'fields': ('created_by', 'created_at')
        }),
        (_("Rückgängig gemacht"), {
            'fields': ('is_undone', 'undone_at', 'undone_by', 'undo_action'),
            'classes': ('collapse',)
        }),
    )
    
    def period_type_display(self, obj):
        """Display period type in German."""
        return dict(YearEndSnapshot.PERIOD_TYPE_CHOICES).get(obj.period_type, obj.period_type)
    period_type_display.short_description = _("Periodentyp")
    period_type_display.admin_order_field = 'period_type'
    
    def group_total_km_display(self, obj):
        """Display total kilometers with German format."""
        return format_km_de(obj.group_total_km)
    group_total_km_display.short_description = _("Gruppen-Gesamt-KM")
    group_total_km_display.admin_order_field = 'group_total_km'
    
    def details_count(self, obj):
        """Display number of detail entries."""
        if obj.pk:
            return obj.details.count()
        return 0
    details_count.short_description = _("Anzahl Details")
    
    def details_link(self, obj):
        """Link to detail entries."""
        if obj.pk:
            url = reverse('admin:api_yearendsnapshotdetail_changelist')
            return format_html('<a href="{}?snapshot__id__exact={}">{} {}</a>',
                             url, obj.id, obj.details.count(), _("Details anzeigen"))
        return "-"
    details_link.short_description = _("Details")

    def undo_action(self, obj):
        """Superuser-only link to undo confirmation."""
        if not obj or not obj.pk or obj.is_undone:
            return "—"
        request = getattr(self, "_request", None)
        if request is not None and not request.user.is_superuser:
            return "—"
        url = reverse("admin:api_yearendsnapshot_undo", args=[obj.pk])
        return format_html(
            '<a class="button" style="background:#c62828;color:#fff;padding:4px 8px;" href="{}">{}</a>',
            url,
            _("Rückgängig"),
        )
    undo_action.short_description = _("Undo")

    def changelist_view(self, request, extra_context=None):
        """Store request for undo_action; add create URL."""
        self._request = request
        extra_context = extra_context or {}
        extra_context["create_url"] = reverse("admin:api_yearendsnapshot_create")
        return super().changelist_view(request, extra_context)

    def change_view(self, request, object_id, form_url="", extra_context=None):
        self._request = request
        extra_context = extra_context or {}
        extra_context["is_superuser"] = request.user.is_superuser
        if object_id and request.user.is_superuser:
            extra_context["undo_url"] = reverse(
                "admin:api_yearendsnapshot_undo", args=[object_id]
            )
        return super().change_view(request, object_id, form_url, extra_context)
    
    def get_queryset(self, request):
        """Filter snapshots based on operator permissions."""
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        # Only snapshots for managed groups
        managed_group_ids = get_operator_managed_group_ids(request.user)
        return qs.filter(group__id__in=managed_group_ids)
    
    def get_urls(self):
        """Add custom URLs for create and undo."""
        from django.urls import path
        urls = super().get_urls()
        custom_urls = [
            path(
                "create/",
                self.admin_site.admin_view(self.create_year_end_view),
                name="api_yearendsnapshot_create",
            ),
            path(
                "<path:object_id>/undo/",
                self.admin_site.admin_view(self.undo_year_end_view),
                name="api_yearendsnapshot_undo",
            ),
        ]
        return custom_urls + urls
    
    def undo_year_end_view(self, request, object_id):
        """Superuser-only: preview + confirm undo of a year-end snapshot."""
        from django.shortcuts import render, redirect, get_object_or_404
        from django.contrib import messages
        from django.core.exceptions import PermissionDenied
        from api.services.year_end import (
            YearEndError,
            collect_year_end_undo_preview,
            undo_year_end_snapshot,
        )

        if not request.user.is_superuser:
            raise PermissionDenied

        snapshot = get_object_or_404(
            YearEndSnapshot.objects.select_related("group"),
            pk=object_id,
        )

        if snapshot.is_undone:
            messages.error(request, _("Dieser Jahresabschluss wurde bereits rückgängig gemacht."))
            return redirect("admin:api_yearendsnapshot_changelist")

        try:
            preview = collect_year_end_undo_preview(snapshot)
        except YearEndError as exc:
            messages.error(request, _("Fehler: %(code)s") % {"code": exc.code})
            return redirect("admin:api_yearendsnapshot_changelist")

        if request.method == "POST" and request.POST.get("confirm") == "1":
            try:
                result = undo_year_end_snapshot(snapshot=snapshot, user=request.user)
                messages.success(
                    request,
                    _(
                        "Jahresabschluss #%(id)s rückgängig gemacht "
                        "(%(g)s Gruppen, %(c)s Radler, %(d)s Geräte)."
                    )
                    % {
                        "id": result["snapshot_id"],
                        "g": result["groups"],
                        "c": result["cyclists"],
                        "d": result["devices"],
                    },
                )
                return redirect("admin:api_yearendsnapshot_changelist")
            except YearEndError as exc:
                messages.error(request, _("Fehler: %(code)s") % {"code": exc.code})
                return redirect("admin:api_yearendsnapshot_changelist")
            except Exception as exc:
                logger.error("Error undoing year-end snapshot: %s", exc, exc_info=True)
                messages.error(
                    request,
                    _("Fehler beim Rückgängigmachen: {}").format(str(exc)),
                )
                return redirect("admin:api_yearendsnapshot_changelist")

        return render(
            request,
            "admin/api/undo_year_end_snapshot.html",
            {
                "title": _("Jahresabschluss rückgängig machen"),
                "snapshot": snapshot,
                "preview": preview,
                "opts": self.model._meta,
            },
        )

    def create_year_end_view(self, request):
        """Two-step year-end: form → preview of all entities → confirm create."""
        from django.shortcuts import render, redirect
        from django.contrib import messages
        from api.services.year_end import (
            YearEndError,
            collect_year_end_preview,
            execute_year_end_snapshot,
        )
        from api.helpers import invalidate_cache_for_top_group

        def _top_groups_for(user):
            if user.is_superuser:
                return Group.objects.filter(parent__isnull=True).order_by("name")
            managed_group_ids = get_operator_managed_group_ids(user)
            return Group.objects.filter(
                id__in=managed_group_ids,
                parent__isnull=True,
            ).order_by("name")

        def _form_context(**extra):
            ctx = {
                "title": _("Jahresabschluss erstellen"),
                "top_groups": _top_groups_for(request.user),
                "period_types": YearEndSnapshot.PERIOD_TYPE_CHOICES,
            }
            ctx.update(extra)
            return ctx

        if request.method == "GET":
            return render(
                request,
                "admin/api/create_year_end_snapshot.html",
                _form_context(),
            )

        # POST: preview or confirm
        group_id = request.POST.get("group_id")
        snapshot_date_str = request.POST.get("snapshot_date")
        period_start_date_str = request.POST.get("period_start_date")
        period_end_date_str = request.POST.get("period_end_date")
        period_type = request.POST.get("period_type")
        step = (request.POST.get("step") or "preview").strip()
        form_values = {
            "group_id": group_id or "",
            "period_type": period_type or "",
            "snapshot_date": snapshot_date_str or "",
            "period_start_date": period_start_date_str or "",
            "period_end_date": period_end_date_str or "",
        }

        if not all([group_id, snapshot_date_str, period_type]):
            messages.error(request, _("Bitte füllen Sie alle erforderlichen Felder aus."))
            return render(
                request,
                "admin/api/create_year_end_snapshot.html",
                _form_context(form=form_values),
            )

        try:
            snapshot_date = self._parse_date(snapshot_date_str)
            period_start_date = (
                self._parse_date(period_start_date_str) if period_start_date_str else snapshot_date
            )
            period_end_date = (
                self._parse_date(period_end_date_str) if period_end_date_str else snapshot_date
            )
        except ValueError as e:
            messages.error(request, _("Ungültiges Datumsformat: {}").format(str(e)))
            return render(
                request,
                "admin/api/create_year_end_snapshot.html",
                _form_context(form=form_values),
            )

        try:
            top_group = Group.objects.get(id=group_id)
        except Group.DoesNotExist:
            messages.error(request, _("Gruppe nicht gefunden."))
            return redirect("admin:api_yearendsnapshot_create")

        if top_group.parent is not None:
            messages.error(request, _("Die ausgewählte Gruppe ist keine TOP-Gruppe."))
            return redirect("admin:api_yearendsnapshot_create")

        if not request.user.is_superuser:
            managed_group_ids = get_operator_managed_group_ids(request.user)
            if top_group.id not in managed_group_ids:
                messages.error(request, _("Sie haben keine Berechtigung für diese Gruppe."))
                return redirect("admin:api_yearendsnapshot_create")

        try:
            preview = collect_year_end_preview(top_group)
        except YearEndError as exc:
            messages.error(request, _("Fehler: %(code)s") % {"code": exc.code})
            return redirect("admin:api_yearendsnapshot_create")

        # Step 1: show full preview for manual review (no DB writes)
        if step != "confirm" or request.POST.get("confirm") != "1":
            return render(
                request,
                "admin/api/create_year_end_snapshot.html",
                _form_context(
                    form=form_values,
                    preview=preview,
                    title=_("Jahresabschluss — Vorschau prüfen"),
                ),
            )

        # Step 2: confirmed — create snapshot and reset
        try:
            snapshot = execute_year_end_snapshot(
                top_group=top_group,
                snapshot_date=snapshot_date,
                period_start_date=period_start_date,
                period_end_date=period_end_date,
                period_type=period_type,
                user=request.user,
            )
            invalidate_cache_for_top_group(top_group)
            messages.success(
                request,
                _("Jahresabschluss erfolgreich erstellt! Snapshot ID: {}").format(snapshot.id),
            )
            return redirect("admin:api_yearendsnapshot_changelist")
        except Exception as e:
            logger.error(f"Error creating year-end snapshot: {e}", exc_info=True)
            messages.error(
                request,
                _("Fehler beim Erstellen des Jahresabschlusses: {}").format(str(e)),
            )
            return redirect("admin:api_yearendsnapshot_create")
    
    def _parse_date(self, date_str):
        """Parse date string in various formats."""
        from datetime import datetime
        from django.utils import timezone
        
        if not date_str:
            return None
        
        formats = [
            '%Y-%m-%dT%H:%M:%S',  # datetime-local format with seconds
            '%Y-%m-%dT%H:%M',     # datetime-local format (standard)
            '%Y-%m-%d %H:%M:%S',
            '%Y-%m-%d %H:%M',
            '%Y-%m-%d',
            '%d.%m.%Y %H:%M:%S',
            '%d.%m.%Y %H:%M',
            '%d.%m.%Y',
        ]
        
        for fmt in formats:
            try:
                return timezone.make_aware(datetime.strptime(date_str, fmt))
            except ValueError:
                continue
        
        raise ValueError(f"Unable to parse date: {date_str}")
    
    def has_add_permission(self, request):
        """Prevent standard add button - use custom create view instead."""
        return False
    
    def has_view_permission(self, request, obj=None):
        """Check if user can view this snapshot."""
        if request.user.is_superuser:
            return True
        if obj is None:
            return request.user.has_perm('api.view_yearendsnapshot')
        # Check if user manages the group of this snapshot
        managed_group_ids = get_operator_managed_group_ids(request.user)
        return obj.group.id in managed_group_ids
    
    def has_change_permission(self, request, obj=None):
        """Prevent editing snapshots."""
        return False
    
    def has_delete_permission(self, request, obj=None):
        """Prevent deleting snapshots (use undo function instead)."""
        return False


@admin.register(YearEndSnapshotDetail)
class YearEndSnapshotDetailAdmin(admin.ModelAdmin):
    list_display = (
        'snapshot', 'entity_display', 'distance_total_display',
        'velos_total', 'velos_spendable', 'entity_type',
    )
    list_filter = (
        'snapshot',
        ('snapshot__group', OperatorManagedGroupFieldListFilter),
        'snapshot__snapshot_date',
    )
    search_fields = ('snapshot__group__name', 'group__name', 'cyclist__user_id', 'device__name')
    readonly_fields = (
        'snapshot', 'group', 'cyclist', 'device',
        'distance_total', 'velos_total', 'velos_spendable', 'entity_type',
    )
    date_hierarchy = 'snapshot__snapshot_date'
    
    fieldsets = (
        (_("Abschluss"), {
            'fields': ('snapshot',)
        }),
        (_("Entität"), {
            'fields': ('group', 'cyclist', 'device', 'entity_type')
        }),
        (_("Gespeicherte Werte"), {
            'fields': ('distance_total', 'velos_total', 'velos_spendable')
        }),
    )
    
    def entity_display(self, obj):
        """Display the entity (group, cyclist, or device)."""
        if obj.group:
            return obj.group.name
        elif obj.cyclist:
            return obj.cyclist.user_id
        elif obj.device:
            return obj.device.name
        return "-"
    entity_display.short_description = _("Entität")
    
    def entity_type(self, obj):
        """Display the type of entity."""
        if obj.group:
            return _("Gruppe")
        elif obj.cyclist:
            return _("Radler")
        elif obj.device:
            return _("Gerät")
        return "-"
    entity_type.short_description = _("Typ")
    
    def distance_total_display(self, obj):
        """Display total kilometers with German format."""
        return format_km_de(obj.distance_total)
    distance_total_display.short_description = _("Gesamt-KM")
    distance_total_display.admin_order_field = 'distance_total'
    
    def get_queryset(self, request):
        """Filter details based on operator permissions."""
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        # Only details for snapshots of managed groups
        managed_group_ids = get_operator_managed_group_ids(request.user)
        return qs.filter(snapshot__group__id__in=managed_group_ids)
    
    def has_view_permission(self, request, obj=None):
        """Check if user can view this detail."""
        if request.user.is_superuser:
            return True
        if obj is None:
            return request.user.has_perm('api.view_yearendsnapshotdetail')
        # Check if user manages the group of the snapshot
        managed_group_ids = get_operator_managed_group_ids(request.user)
        return obj.snapshot.group.id in managed_group_ids
    
    def has_add_permission(self, request):
        """Prevent manual creation of details (created automatically with snapshot)."""
        return False
    
    def has_change_permission(self, request, obj=None):
        """Prevent editing details."""
        return False
    
    def has_delete_permission(self, request, obj=None):
        """Prevent deleting details."""
        return False

# Register analytics, log file viewer, server control, and deployment URLs with the admin site
from mgmt.log_file_viewer import log_file_list, log_file_viewer, log_file_api
from mgmt.server_control import server_control, server_action, server_metrics_api, server_health_api
from iot.mqtt_diagnostics_views import mqtt_diagnostics_overview
from mgmt.views_deployment import backup_control, create_backup, download_backup, delete_backup
from mgmt.maintenance_control import maintenance_control, maintenance_action
from minecraft.admin_views import (
    minecraft_action,
    minecraft_city,
    minecraft_control,
    minecraft_deactivate_team,
    minecraft_import_shop,
    minecraft_reactivate_team,
    minecraft_register_team,
    minecraft_shop_ops,
)
from minecraft.region_views import minecraft_my_build_zones
from minecraft.auth_failover_views import minecraft_auth_failover
from minecraft.preset_views import (
    minecraft_preset_add,
    minecraft_preset_delete,
    minecraft_preset_duplicate,
    minecraft_preset_edit,
    minecraft_preset_export,
    minecraft_preset_import,
    minecraft_preset_list,
    minecraft_run_preset,
)
from minecraft.grant_views import (
    minecraft_grant_catalog_delete,
    minecraft_grant_catalog_edit,
    minecraft_grant_catalog_list,
)
from minecraft.pack_authoring_views import minecraft_vehiclesplus_pack_authoring
from minecraft.session_views import (
    minecraft_builder_sessions,
    minecraft_player_sessions,
)
from minecraft.account_views import minecraft_accounts
from minecraft.station_views import minecraft_stations
from minecraft.arena_views import (
    minecraft_arena_control,
    minecraft_arena_cyclists_json,
    minecraft_arena_devices_json,
    minecraft_arena_sim,
    minecraft_arena_status_json,
)
from minecraft.waitlist_views import (
    minecraft_waitlist_display,
    minecraft_waitlist_manage,
)
from luanti.arena_views import (
    luanti_arena,
    luanti_arena_cyclists_json,
    luanti_arena_devices_json,
    luanti_arena_sim,
    luanti_arena_sim_status_json,
    luanti_arena_status_json,
)
from luanti.admin_views import (
    luanti_accounts,
    luanti_account_detail,
    luanti_account_inventory_edit,
    luanti_account_reveal_password,
    luanti_action,
    luanti_city,
    luanti_control,
    luanti_game_mod_detail,
    luanti_game_mods,
    luanti_game_mods_install_preview,
    luanti_sessions,
    luanti_shop_ops,
    luanti_stations,
)
from luanti.region_views import luanti_regions_admin
from luanti.preset_views import (
    luanti_preset_add,
    luanti_preset_delete,
    luanti_preset_duplicate,
    luanti_preset_edit,
    luanti_preset_ensure_seeds,
    luanti_preset_export,
    luanti_preset_import,
    luanti_preset_list,
    luanti_run_preset,
)
from mgmt.velos_redeem_views import velos_redeem_lookup_api, velos_redeem_view
from api.velo_consolidate_views import group_velo_consolidate_view

_original_get_urls = admin.site.get_urls
def get_urls_with_custom_views():
    """Add analytics, log file viewer, server control, and deployment URLs to admin site."""
    urls = _original_get_urls()
    custom_urls = [
        path('api/velos-redeem/', admin.site.admin_view(velos_redeem_view), name='api_velos_redeem'),
        path(
            'api/velos-redeem/lookup.json',
            admin.site.admin_view(velos_redeem_lookup_api),
            name='api_velos_redeem_lookup',
        ),
        path(
            'api/velo-consolidate/',
            admin.site.admin_view(group_velo_consolidate_view),
            name='api_group_velo_consolidate',
        ),
        # Analytics URLs
        path('analytics/', admin.site.admin_view(analytics_dashboard), name='api_analytics_dashboard'),
        path('analytics/data/', admin.site.admin_view(analytics_data_api), name='api_analytics_data_api'),
        path('analytics/export/', admin.site.admin_view(export_data), name='api_analytics_export'),
        path('analytics/hierarchy/', admin.site.admin_view(hierarchy_breakdown), name='api_analytics_hierarchy'),
        # Log file viewer URLs
        path('logs/', admin.site.admin_view(log_file_list), name='mgmt_log_file_list'),
        path('logs/view/<str:file_key>/', admin.site.admin_view(log_file_viewer), name='mgmt_log_file_viewer'),
        path('logs/view/<str:file_key>/rotated/<int:rotated_index>/', admin.site.admin_view(log_file_viewer), name='mgmt_log_file_viewer_rotated'),
        path('logs/api/<str:file_key>/', admin.site.admin_view(log_file_api), name='mgmt_log_file_api'),
        # Server control URLs
        path('server/', admin.site.admin_view(server_control), name='mgmt_server_control'),
        path('server/action/<str:action>/', admin.site.admin_view(server_action), name='mgmt_server_action'),
        path('server/metrics/', admin.site.admin_view(server_metrics_api), name='mgmt_server_metrics_api'),
        path('server/health/', admin.site.admin_view(server_health_api), name='mgmt_server_health_api'),
        path('iot/mqtt-diagnostics/', admin.site.admin_view(mqtt_diagnostics_overview), name='iot_mqtt_diagnostics'),
        # Backup URLs
        path('backup/', admin.site.admin_view(backup_control), name='mgmt_backup_control'),
        path('backup/create/', admin.site.admin_view(create_backup), name='mgmt_backup_create'),
        path('backup/delete/', admin.site.admin_view(delete_backup), name='mgmt_backup_delete'),
        path(
            'backup/download/<str:kind>/<str:filename>/',
            admin.site.admin_view(download_backup),
            name='mgmt_backup_download',
        ),
        # Legacy DB download URL (kind defaults to database)
        path(
            'backup/download/<str:filename>/',
            admin.site.admin_view(download_backup),
            name='mgmt_backup_download_legacy',
        ),
        # Maintenance control URLs
        path('maintenance/', admin.site.admin_view(maintenance_control), name='mgmt_maintenance_control'),
        path('maintenance/action/<str:action>/', admin.site.admin_view(maintenance_action), name='mgmt_maintenance_action'),
        # Minecraft control URLs
        path('minecraft/', admin.site.admin_view(minecraft_control), name='minecraft_control'),
        # Luanti control URLs
        path('luanti/', admin.site.admin_view(luanti_control), name='luanti_control'),
        path(
            'luanti/action/<str:action>/',
            admin.site.admin_view(luanti_action),
            name='luanti_action',
        ),
        path(
            'luanti/game-mods/',
            admin.site.admin_view(luanti_game_mods),
            name='luanti_game_mods',
        ),
        path(
            'luanti/game-mods/install-preview/',
            admin.site.admin_view(luanti_game_mods_install_preview),
            name='luanti_game_mods_install_preview',
        ),
        path(
            'luanti/game-mods/<int:mod_id>/',
            admin.site.admin_view(luanti_game_mod_detail),
            name='luanti_game_mod_detail',
        ),
        path('luanti/accounts/', admin.site.admin_view(luanti_accounts), name='luanti_accounts'),
        path(
            'luanti/accounts/<int:account_id>/reveal-password/',
            admin.site.admin_view(luanti_account_reveal_password),
            name='luanti_account_reveal_password',
        ),
        path(
            'luanti/accounts/<int:account_id>/',
            admin.site.admin_view(luanti_account_detail),
            name='luanti_account_detail',
        ),
        path(
            'luanti/accounts/<int:account_id>/inventory/<str:mode>/',
            admin.site.admin_view(luanti_account_inventory_edit),
            name='luanti_account_inventory_edit',
        ),
        path('luanti/sessions/', admin.site.admin_view(luanti_sessions), name='luanti_sessions'),
        path('luanti/shop-ops/', admin.site.admin_view(luanti_shop_ops), name='luanti_shop_ops'),
        path('luanti/city/', admin.site.admin_view(luanti_city), name='luanti_city'),
        path(
            'luanti/regions/',
            admin.site.admin_view(luanti_regions_admin),
            name='luanti_regions',
        ),
        path('luanti/presets/', admin.site.admin_view(luanti_preset_list), name='luanti_preset_list'),
        path('luanti/presets/add/', admin.site.admin_view(luanti_preset_add), name='luanti_preset_add'),
        path(
            'luanti/presets/<int:preset_id>/edit/',
            admin.site.admin_view(luanti_preset_edit),
            name='luanti_preset_edit',
        ),
        path(
            'luanti/presets/<int:preset_id>/duplicate/',
            admin.site.admin_view(luanti_preset_duplicate),
            name='luanti_preset_duplicate',
        ),
        path(
            'luanti/presets/<int:preset_id>/delete/',
            admin.site.admin_view(luanti_preset_delete),
            name='luanti_preset_delete',
        ),
        path(
            'luanti/presets/export/',
            admin.site.admin_view(luanti_preset_export),
            name='luanti_preset_export',
        ),
        path(
            'luanti/presets/import/',
            admin.site.admin_view(luanti_preset_import),
            name='luanti_preset_import',
        ),
        path(
            'luanti/presets/ensure-seeds/',
            admin.site.admin_view(luanti_preset_ensure_seeds),
            name='luanti_preset_ensure_seeds',
        ),
        path(
            'luanti/preset/<int:preset_id>/run/',
            admin.site.admin_view(luanti_run_preset),
            name='luanti_run_preset',
        ),
        path('luanti/arena/', admin.site.admin_view(luanti_arena), name='luanti_arena'),
        path(
            'luanti/arena/sim/',
            admin.site.admin_view(luanti_arena_sim),
            name='luanti_arena_sim',
        ),
        path(
            'luanti/arena/sim/status.json',
            admin.site.admin_view(luanti_arena_sim_status_json),
            name='luanti_arena_sim_status_json',
        ),
        path(
            'luanti/arena/status.json',
            admin.site.admin_view(luanti_arena_status_json),
            name='luanti_arena_status_json',
        ),
        path(
            'luanti/arena/cyclists.json',
            admin.site.admin_view(luanti_arena_cyclists_json),
            name='luanti_arena_cyclists_json',
        ),
        path(
            'luanti/arena/devices.json',
            admin.site.admin_view(luanti_arena_devices_json),
            name='luanti_arena_devices_json',
        ),
        path('luanti/stations/', admin.site.admin_view(luanti_stations), name='luanti_stations'),
        path(
            'minecraft/auth-failover/',
            admin.site.admin_view(minecraft_auth_failover),
            name='minecraft_auth_failover',
        ),
        path('minecraft/city/', admin.site.admin_view(minecraft_city), name='minecraft_city'),
        path(
            'minecraft/my-build-zones/',
            admin.site.admin_view(minecraft_my_build_zones),
            name='minecraft_my_build_zones',
        ),
        path('minecraft/shop-ops/', admin.site.admin_view(minecraft_shop_ops), name='minecraft_shop_ops'),
        path('minecraft/import-shop/', admin.site.admin_view(minecraft_import_shop), name='minecraft_import_shop'),
        path(
            'minecraft/accounts/',
            admin.site.admin_view(minecraft_accounts),
            name='minecraft_accounts',
        ),
        path(
            'minecraft/stations/',
            admin.site.admin_view(minecraft_stations),
            name='minecraft_stations',
        ),
        path(
            'minecraft/player-sessions/',
            admin.site.admin_view(minecraft_player_sessions),
            name='minecraft_player_sessions',
        ),
        path(
            'minecraft/arena/',
            admin.site.admin_view(minecraft_arena_control),
            name='minecraft_arena_control',
        ),
        path(
            'minecraft/arena/sim/',
            admin.site.admin_view(minecraft_arena_sim),
            name='minecraft_arena_sim',
        ),
        path(
            'minecraft/arena/status.json',
            admin.site.admin_view(minecraft_arena_status_json),
            name='minecraft_arena_status_json',
        ),
        path(
            'minecraft/arena/cyclists.json',
            admin.site.admin_view(minecraft_arena_cyclists_json),
            name='minecraft_arena_cyclists_json',
        ),
        path(
            'minecraft/arena/devices.json',
            admin.site.admin_view(minecraft_arena_devices_json),
            name='minecraft_arena_devices_json',
        ),
        path(
            'minecraft/builder-sessions/',
            admin.site.admin_view(minecraft_builder_sessions),
            name='minecraft_builder_sessions',
        ),
        path(
            'minecraft/waitlist/',
            admin.site.admin_view(minecraft_waitlist_manage),
            name='minecraft_waitlist_manage',
        ),
        path(
            'minecraft/waitlist/display/',
            admin.site.admin_view(minecraft_waitlist_display),
            name='minecraft_waitlist_display',
        ),
        path('minecraft/action/<str:action>/', admin.site.admin_view(minecraft_action), name='minecraft_action'),
        path(
            'minecraft/preset/<int:preset_id>/run/',
            admin.site.admin_view(minecraft_run_preset),
            name='minecraft_run_preset',
        ),
        path('minecraft/presets/', admin.site.admin_view(minecraft_preset_list), name='minecraft_preset_list'),
        path('minecraft/presets/add/', admin.site.admin_view(minecraft_preset_add), name='minecraft_preset_add'),
        path('minecraft/presets/<int:preset_id>/edit/', admin.site.admin_view(minecraft_preset_edit), name='minecraft_preset_edit'),
        path('minecraft/presets/<int:preset_id>/duplicate/', admin.site.admin_view(minecraft_preset_duplicate), name='minecraft_preset_duplicate'),
        path('minecraft/presets/<int:preset_id>/delete/', admin.site.admin_view(minecraft_preset_delete), name='minecraft_preset_delete'),
        path('minecraft/presets/export/', admin.site.admin_view(minecraft_preset_export), name='minecraft_preset_export'),
        path('minecraft/presets/import/', admin.site.admin_view(minecraft_preset_import), name='minecraft_preset_import'),
        path(
            'minecraft/grant-catalog/',
            admin.site.admin_view(minecraft_grant_catalog_list),
            name='minecraft_grant_catalog_list',
        ),
        path(
            'minecraft/grant-catalog/add/',
            admin.site.admin_view(minecraft_grant_catalog_edit),
            name='minecraft_grant_catalog_add',
        ),
        path(
            'minecraft/grant-catalog/<int:item_id>/edit/',
            admin.site.admin_view(minecraft_grant_catalog_edit),
            name='minecraft_grant_catalog_edit',
        ),
        path(
            'minecraft/grant-catalog/<int:item_id>/delete/',
            admin.site.admin_view(minecraft_grant_catalog_delete),
            name='minecraft_grant_catalog_delete',
        ),
        path(
            'minecraft/vehiclesplus-pack/',
            admin.site.admin_view(minecraft_vehiclesplus_pack_authoring),
            name='minecraft_vehiclesplus_pack',
        ),
        path('minecraft/register/<int:group_id>/', admin.site.admin_view(minecraft_register_team), name='minecraft_register_team'),
        path('minecraft/deactivate/<int:registration_id>/', admin.site.admin_view(minecraft_deactivate_team), name='minecraft_deactivate_team'),
        path('minecraft/reactivate/<int:registration_id>/', admin.site.admin_view(minecraft_reactivate_team), name='minecraft_reactivate_team'),
        # Firmware import URL (already handled by FirmwareImageAdmin.get_urls, but kept for consistency)
    ]
    return custom_urls + urls

admin.site.get_urls = get_urls_with_custom_views
