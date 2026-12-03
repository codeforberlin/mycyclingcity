# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    models.py
# @author  Roland Rutz
# @note    This code was developed with the assistance of AI (LLMs).

#
from django.db import models, transaction
from django.contrib.auth.models import User
from django.utils.translation import gettext_lazy as _
from django.utils import timezone
from django.core.exceptions import ValidationError
from django.core.files.images import get_image_dimensions
from django.core.validators import MinValueValidator, MaxValueValidator
from django.db.models.signals import post_save, pre_delete
from django.dispatch import receiver
from decimal import Decimal
from PIL import Image  # Pillow for image processing
import os
from django.db.models import F

# --- VALIDATION ---
def validate_logo_size(image):
    if image:
        width, height = get_image_dimensions(image)
        if width > 500 or height > 500:
            raise ValidationError(
                _("Das Logo ist mit %(w)spx x %(h)spx zu groß. Maximal 500x500px erlaubt."),
                params={'w': width, 'h': height},
            )

# --- MAP POPUP SETTINGS ---
class MapPopupSettings(models.Model):
    """Global settings for map popup display times, colors, and transparency."""
    weltmeister_popup_duration_seconds = models.IntegerField(
        default=6,
        validators=[MinValueValidator(1), MaxValueValidator(300)],
        verbose_name=_("Kilometer-Weltmeister Popup Dauer (Sekunden)"),
        help_text=_("Anzeigedauer des Kilometer-Weltmeister Popups in Sekunden (1-300)")
    )
    
    milestone_popup_duration_seconds = models.IntegerField(
        default=30,
        validators=[MinValueValidator(1), MaxValueValidator(300)],
        verbose_name=_("Meilenstein Popup Dauer (Sekunden)"),
        help_text=_("Anzeigedauer des Meilenstein Popups in Sekunden (1-300)")
    )
    
    weltmeister_popup_background_color = models.CharField(
        max_length=7,
        default='#ffd700',
        verbose_name=_("Kilometer-Weltmeister Popup Hintergrundfarbe"),
        help_text=_("Hintergrundfarbe des Kilometer-Weltmeister Popups (Hex-Farbe, z.B. #ffd700 für Gold)")
    )
    
    weltmeister_popup_background_color_end = models.CharField(
        max_length=7,
        default='#ffed4e',
        verbose_name=_("Kilometer-Weltmeister Popup Hintergrundfarbe Ende (Gradient)"),
        help_text=_("Endfarbe für den Gradient-Hintergrund (Hex-Farbe, z.B. #ffed4e für helles Gold)")
    )
    
    weltmeister_popup_opacity = models.DecimalField(
        max_digits=3,
        decimal_places=2,
        default=1.00,
        validators=[MinValueValidator(0.01), MaxValueValidator(1.00)],
        verbose_name=_("Kilometer-Weltmeister Popup Transparenz"),
        help_text=_("Transparenz des Kilometer-Weltmeister Popups (0.01 = fast transparent, 1.00 = vollständig opak)")
    )
    
    milestone_popup_background_color = models.CharField(
        max_length=7,
        default='#007bff',
        verbose_name=_("Meilenstein Popup Hintergrundfarbe"),
        help_text=_("Hintergrundfarbe des Meilenstein Popups (Hex-Farbe, z.B. #007bff für Blau)")
    )
    
    milestone_popup_opacity = models.DecimalField(
        max_digits=3,
        decimal_places=2,
        default=1.00,
        validators=[MinValueValidator(0.01), MaxValueValidator(1.00)],
        verbose_name=_("Meilenstein Popup Transparenz"),
        help_text=_("Transparenz des Meilenstein Popups (0.01 = fast transparent, 1.00 = vollständig opak)")
    )
    
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_("Aktualisiert am"))
    
    class Meta:
        verbose_name = _("Map Popup Einstellungen")
        verbose_name_plural = _("Map Popup Einstellungen")
    
    def __str__(self):
        return _("Popup-Einstellungen (Weltmeister: %(weltmeister)s, Meilenstein: %(meilenstein)s)") % {
            'weltmeister': f"{self.weltmeister_popup_duration_seconds}s",
            'meilenstein': f"{self.milestone_popup_duration_seconds}s"
        }
    
    @classmethod
    def get_settings(cls):
        """Get or create the singleton settings instance."""
        settings, _ = cls.objects.get_or_create(pk=1)
        return settings


class ExternalDisplaySettings(models.Model):
    """Admin-controlled display options for public GUIs (leaderboard, ranking)."""

    show_km_in_leaderboard_footer = models.BooleanField(
        default=False,
        verbose_name=_("Kilometer im Leaderboard-Footer"),
        help_text=_(
            "Zeigt die Summe der Gesamt-km (Group.distance_total, wie im Ranking) neben "
            "den Velos im Footer von Leaderboard und Kiosk-Leaderboard an. "
            "Standard: aus — Velos im Leaderboard nutzen weiterhin HourlyMetric-Zeiträume."
        ),
    )
    show_km_in_ranking_headers = models.BooleanField(
        default=True,
        verbose_name=_("Kilometer in Ranking-Gruppenköpfen"),
        help_text=_(
            "Zeigt Gesamt-km aus Group.distance_total zusätzlich zu Velos "
            "in den Kopfzeilen der Ranking-Hierarchie."
        ),
    )
    show_km_in_eventboard = models.BooleanField(
        default=True,
        verbose_name=_("Kilometer im Eventboard"),
        help_text=_(
            "Zeigt Event-km zusätzlich zu Velos auf dem Eventboard (Event-Auswahl, "
            "Gruppenkarten, Podest, Statistik)."
        ),
    )
    km_display_decimals = models.IntegerField(
        default=1,
        validators=[MinValueValidator(0), MaxValueValidator(2)],
        verbose_name=_("Kilometer Dezimalstellen"),
        help_text=_("Anzahl Dezimalstellen für Kilometer-Anzeigen in externen GUIs (0–2)."),
    )
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_("Aktualisiert am"))

    class Meta:
        verbose_name = _("Externe GUI-Anzeige")
        verbose_name_plural = _("Externe GUI-Anzeige")

    def __str__(self):
        return _("Anzeige-Einstellungen (Leaderboard: %(footer)s, Ranking: %(ranking)s, Eventboard: %(eventboard)s)") % {
            'footer': _('ja') if self.show_km_in_leaderboard_footer else _('nein'),
            'ranking': _('ja') if self.show_km_in_ranking_headers else _('nein'),
            'eventboard': _('ja') if self.show_km_in_eventboard else _('nein'),
        }

    @classmethod
    def get_settings(cls):
        """Get or create the singleton settings instance."""
        settings, _ = cls.objects.get_or_create(pk=1)
        return settings

# --- GROUP TYPE ---
class GroupType(models.Model):
    """Defines the type of a group (e.g., 'Schule', 'Klasse')."""
    name = models.CharField(max_length=50, unique=True, verbose_name=_("Typ-Name"))
    description = models.TextField(blank=True, null=True, verbose_name=_("Beschreibung"))
    is_active = models.BooleanField(default=True, verbose_name=_("Aktiv"))
    
    class Meta:
        verbose_name = _("Group Type")
        verbose_name_plural = _("Group Types")
        ordering = ['name']
    
    def __str__(self):
        return self.name

# --- GROUP ---
class Group(models.Model):
    group_type = models.ForeignKey(
        GroupType,
        on_delete=models.PROTECT,
        related_name='groups',
        verbose_name=_("Gruppentyp")
    )
    name = models.CharField(max_length=100, unique=True, verbose_name=_("Gruppenname"))
    distance_total = models.DecimalField(max_digits=15, decimal_places=5, default=Decimal('0.00000'), verbose_name=_("Gesamt-KM"))
    velos_total = models.IntegerField(default=0, verbose_name=_("Velos gesamt (Ledger)"))
    velos_spendable = models.IntegerField(default=0, verbose_name=_("Velos ausgebbar"))
    refund_pool_velos = models.PositiveIntegerField(
        default=0,
        verbose_name=_("Shop-Pfand-Pool (Velos)"),
        help_text=_(
            "Gebundene Velos aus Shop-Käufen/Umwandlungen; Verkauf/Craft senken den Pool."
        ),
    )
    mc_username = models.CharField(
        max_length=100,
        null=True,
        blank=True,
        verbose_name=_("Minecraft-Name (Gruppe)"),
        help_text=_("Nur für Leaf-Gruppen. Überschreibt Radler-Minecraft-Namen für die Synchronisation."),
    )
    luanti_username = models.CharField(
        max_length=100,
        null=True,
        blank=True,
        verbose_name=_("Luanti-Name (Gruppe)"),
        help_text=_("Team-Key für Luanti-Shop/Velos (Leaf-Gruppen)."),
    )

    logo = models.ImageField(
        upload_to='group_logos/',
        null=True, blank=True,
        verbose_name=_("Logo für Karte")
    )

    def save(self, *args, **kwargs):
        # First save normally so the file exists on disk
        super().save(*args, **kwargs)

        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "logo" not in update_fields:
            return
        if not self.logo:
            return
        path = self.logo.path
        if not os.path.isfile(path):
            return
        self._process_image(path, (400, 400))

    def _process_image(self, path, size):
        img = Image.open(path)
        # If the image is larger than allowed or not square
        if img.height > size[0] or img.width > size[1]:
            # thumbnail() preserves aspect ratio
            img.thumbnail(size, Image.Resampling.LANCZOS)
            img.save(path, quality=85, optimize=True)

    parent = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='children', verbose_name=_("Übergeordnete Gruppe")
    )
    managers = models.ManyToManyField(User, related_name='managed_groups', blank=True, verbose_name=_("Manager"))
    comments = models.TextField(blank=True, null=True, verbose_name=_("Interne Kommentare (Admin)"))
    luanti_shop_sell_own_wallet_credit_only = models.BooleanField(
        default=False,
        verbose_name=_("Luanti: Verkauf nur eigenes Kaufguthaben (TOP)"),
        help_text=_(
            "Nur für TOP-Gruppen: Kind-Gruppen dürfen im Luanti-Shop Blöcke "
            "nur zurückverkaufen, wenn Kaufguthaben auf ihrer eigenen Shop-Wallet liegt "
            "(nicht TOP-Pool)."
        ),
    )

    class Meta:
        verbose_name = _("Group")
        verbose_name_plural = _("Groups")
        indexes = [
            models.Index(fields=['group_type', 'name']),
        ]

    def __str__(self):
        if self.name:
            if self.group_type:
                return f"{self.group_type.name}: {self.name}"
            return self.name
        return f"Gruppe #{self.pk}" if self.pk else "Neue Gruppe"

    def add_to_totals(self, delta_km):
        # Convert delta_km to Decimal if it's not already
        if not isinstance(delta_km, Decimal):
            delta_km = Decimal(str(delta_km))
        if delta_km == 0:
            return
        Group.objects.filter(pk=self.pk).update(
            distance_total=models.F('distance_total') + delta_km,
        )
        if self.parent:
            self.parent.add_to_totals(delta_km)

    def add_velos_to_totals(self, delta_velos: int):
        """Propagate earned Velos up the group hierarchy (ledger velos_total only)."""
        if delta_velos == 0:
            return
        Group.objects.filter(pk=self.pk).update(
            velos_total=models.F('velos_total') + delta_velos,
        )
        if self.parent:
            self.parent.add_velos_to_totals(delta_velos)

    def add_velos_spendable(self, delta_velos: int):
        """Increase spendable Velos on this group (typically leaf group only)."""
        if delta_velos == 0:
            return
        Group.objects.filter(pk=self.pk).update(
            velos_spendable=models.F('velos_spendable') + delta_velos,
        )

    is_visible = models.BooleanField(default=True, verbose_name=_("In Map/Game anzeigen"))
    
    short_name = models.CharField(
        max_length=15,
        blank=True,
        null=True,
        verbose_name=_("Kurzname (z.B. 1a)"),
        help_text=_("Wird auf den Kiosk-Kacheln verwendet")
    )
    
    color = models.CharField(
        max_length=7,
        blank=True,
        null=True,
        verbose_name=_("Farbe (Hex-Code)"),
        help_text=_("Hex-Farbcode (z.B. #3b82f6) für die Darstellung im Kiosk-Leaderboard. Wird für alle Untergruppen verwendet. "
                   "Farbwähler: <a href='https://htmlcolorcodes.com/color-picker/' target='_blank'>HTML Color Codes</a> | "
                   "<a href='https://colorpicker.me/' target='_blank'>Color Picker</a> | "
                   "<a href='https://coolors.co/' target='_blank'>Coolors</a>")
    )

    def recalculate_totals(self):
        """Recalculates the kilometers of this group based on its members or subgroups."""
        # 1. Sum of direct members (participants)
        from django.db.models import Sum
        member_total = self.members.aggregate(total=Sum('distance_total'))['total'] or Decimal('0.00000')

        # 2. Sum of subgroups
        child_total = Decimal('0.00000')
        for child in self.children.all():
            child.recalculate_totals()  # Recursively downward
            child_total += child.distance_total

        # 3. Save the consolidated sum
        self.distance_total = member_total + child_total
        Group.objects.filter(pk=self.pk).update(distance_total=self.distance_total)
    
    def get_kiosk_label(self) -> str:
        """Returns the short name if present, otherwise the full name. Used for kiosk tiles."""
        # Check if short_name exists and is not empty (not None and not empty string)
        if self.short_name and self.short_name.strip():
            return self.short_name.strip()
        return self.name
    
    @property
    def top_parent_name(self) -> str:
        """Recursively finds the top-most parent group's name."""
        # Prevent infinite recursion by tracking visited groups
        visited = set()
        current = self
        while current and current.parent and current.id not in visited:
            visited.add(current.id)
            current = current.parent
        return current.name if current else self.name
    
    @property
    def school_name(self) -> str:
        """Deprecated: Use top_parent_name instead. Recursively finds the top-most parent group's name."""
        return self.top_parent_name
    
    def get_achieved_milestones(self, track=None):
        """
        Get all milestones achieved by this group.
        
        Args:
            track: Optional TravelTrack to filter by specific track.
        
        Returns:
            QuerySet of GroupMilestoneAchievement objects.
        """
        achievements = self.milestone_achievements.all()
        if track:
            achievements = achievements.filter(track=track)
        return achievements.select_related('milestone', 'track').order_by('-reached_at')
    
    def has_achieved_milestone(self, milestone):
        """
        Check if this group has achieved a specific milestone.
        
        Args:
            milestone: Milestone instance or milestone ID.
        
        Returns:
            bool: True if the milestone was achieved, False otherwise.
        """
        if isinstance(milestone, Milestone):
            milestone_id = milestone.id
        else:
            milestone_id = milestone
        return self.milestone_achievements.filter(milestone_id=milestone_id).exists()
    
    def get_achieved_milestones_count(self, track=None):
        """
        Get the count of milestones achieved by this group.
        
        Args:
            track: Optional TravelTrack to filter by specific track.
        
        Returns:
            int: Number of achieved milestones.
        """
        return self.get_achieved_milestones(track=track).count()
    
    def is_leaf_group(self):
        """
        Check if this group is a leaf group (smallest unit).
        
        A leaf group is a group that has no children (subgroups) or has direct members.
        This represents the smallest organizational unit (e.g., a class in a school).
        
        Returns:
            bool: True if this is a leaf group, False otherwise.
        """
        # A leaf group has no children OR has direct members
        return not self.children.exists() or self.members.exists()
    
    def get_leaf_groups(self):
        """
        Get all leaf groups (smallest units) that belong to this group hierarchy.
        
        Returns:
            QuerySet of Group objects that are leaf groups.
        """
        from django.db.models import Q
        # Get all descendant groups recursively
        def get_all_descendants(group_id, visited=None):
            if visited is None:
                visited = set()
            if group_id in visited:
                return set()
            visited.add(group_id)
            
            descendants = set()
            children = Group.objects.filter(parent_id=group_id, is_visible=True).values_list('id', flat=True)
            descendants.update(children)
            
            for child_id in children:
                descendants.update(get_all_descendants(child_id, visited))
            
            return descendants
        
        # Start with this group and all its descendants
        all_group_ids = {self.id}
        all_group_ids.update(get_all_descendants(self.id))
        
        # Filter to only leaf groups (no children or has members)
        leaf_groups = Group.objects.filter(
            id__in=all_group_ids,
            is_visible=True
        ).filter(
            Q(children__isnull=True) | Q(members__isnull=False)
        ).distinct()
        
        return leaf_groups

# --- CYCLIST ---
class Cyclist(models.Model):
    user_id = models.CharField(max_length=20, verbose_name=_("Symbolischer Name"))
    ##RRavatar = models.ImageField(upload_to='cyclist_avatars/', null=True, blank=True)
    avatar = models.ImageField(
        upload_to='cyclist_avatars/',
        null=True, blank=True,
        verbose_name=_("Radler Avatar")
    )
    id_tag = models.CharField(max_length=50, unique=True, verbose_name=_("RFID-UID"))
    mc_username = models.CharField(max_length=100, null=True, blank=True, verbose_name=_("Minecraft-Name"))

    distance_total = models.DecimalField(max_digits=15, decimal_places=5, default=Decimal('0.00000'), verbose_name=_("Gesamt-KM"))
    velos_balance = models.IntegerField(
        default=0,
        verbose_name=_("Velos-Guthaben (einlösbar)"),
        help_text=_("Aktuelles einlösbares Guthaben des RFID-Accounts. Wird bei Einlösung auf 0 gesetzt."),
    )

    groups = models.ManyToManyField(Group, related_name='members', blank=True, verbose_name=_("Gruppen"))
    last_active = models.DateTimeField(null=True, blank=True, verbose_name=_("Zuletzt aktiv"))

    class Meta:
        verbose_name = _("Cyclist")
        verbose_name_plural = _("Cyclists")

    def __str__(self):
        return f"{self.user_id} ({self.id_tag})"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)

        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "avatar" not in update_fields:
            return
        if not self.avatar:
            return
        path = self.avatar.path
        if not os.path.isfile(path):
            return
        self._process_image(path, (200, 200))

    def _process_image(self, path, size):
        img = Image.open(path)
        if img.height > size[0] or img.width > size[1]:
            img.thumbnail(size, Image.Resampling.LANCZOS)
            img.save(path, quality=85, optimize=True)

    is_visible = models.BooleanField(default=True, verbose_name=_("In Map/Game anzeigen"))
    is_km_collection_enabled = models.BooleanField(default=True, verbose_name=_("Kilometer-Erfassung aktiv"), help_text=_("Wenn deaktiviert, werden keine Kilometer für diesen Radler erfasst"))
    is_arena_sim_allowed = models.BooleanField(
        default=False,
        verbose_name=_("Arena-/API-Simulation erlaubt"),
        help_text=_(
            "Nur freigegebene Radler dürfen in der Arena-Simulation "
            "(intern oder über die API) verwendet werden."
        ),
    )
    is_operator_tag = models.BooleanField(
        default=False,
        verbose_name=_("Operator-RFID-Tag"),
        help_text=_(
            "Scan at an MCC counter resets the device to its default cyclist "
            "(no riding session, no Velos credit)."
        ),
    )

# --- DEVICE ---
# --- DEVICE moved to iot app ---
# --- HISTORY & SESSIONS ---
class HourlyMetric(models.Model):
    device = models.ForeignKey('iot.Device', on_delete=models.CASCADE, related_name='metrics', verbose_name=_("Gerät"))
    cyclist = models.ForeignKey(Cyclist, on_delete=models.SET_NULL, null=True, blank=True, related_name='metrics', verbose_name=_("Radler"))
    timestamp = models.DateTimeField(db_index=True, verbose_name=_("Zeitpunkt"))
    distance_km = models.DecimalField(max_digits=15, decimal_places=5, verbose_name=_("Intervall-Distanz (km)"))
    group_at_time = models.ForeignKey(Group, on_delete=models.SET_NULL, null=True, blank=True, verbose_name=_("Gruppe"))
    last_session_start_time = models.DateTimeField(null=True, blank=True, verbose_name=_("Letzte Session Startzeit"), 
                                                   help_text=_("Startzeit der zuletzt verarbeiteten Session für diese Stunde. Wird verwendet, um zu erkennen, ob eine Session bereits verarbeitet wurde."))
    last_session_distance_km = models.DecimalField(max_digits=15, decimal_places=5, null=True, blank=True, 
                                                   verbose_name=_("Letzte Session Distanz (km)"),
                                                   help_text=_("Distanz der zuletzt verarbeiteten Session für diese Stunde. Wird verwendet, um zu erkennen, ob eine Session gewachsen ist."))
    velos = models.IntegerField(default=0, verbose_name=_("Velos"))
    energy_wh = models.DecimalField(
        max_digits=15,
        decimal_places=5,
        default=Decimal('0.00000'),
        verbose_name=_("Energie (Wh)"),
        help_text=_(
            "Summierte virtuelle Nabendynamo-Energie (Wh) für diese Stunde. "
            "Wird beim Distanz-Ingest aus Intervallgeschwindigkeit berechnet."
        ),
    )

    class Meta:
        verbose_name = _("Hourly Metric")
        verbose_name_plural = _("Hourly Metrics")

    def save(self, *args, **kwargs):
        if self.device_id and self.distance_km is not None:
            from api.velos import calculate_velos_for_device
            self.velos = calculate_velos_for_device(self.distance_km, self.device)
        super().save(*args, **kwargs)


class CyclistVelosRedemption(models.Model):
    """Audit log when a cyclist's velos_balance is redeemed (100%)."""
    cyclist = models.ForeignKey(
        Cyclist,
        on_delete=models.CASCADE,
        related_name='velos_redemptions',
        verbose_name=_("Radler"),
    )
    leaf_group = models.ForeignKey(
        Group,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='velos_redemptions',
        verbose_name=_("Leaf-Gruppe"),
    )
    velos_redeemed = models.IntegerField(verbose_name=_("Eingelöste Velos"))
    redeemed_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Eingelöst am"))
    redeemed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name=_("Eingelöst von"),
    )
    note = models.TextField(blank=True, verbose_name=_("Notiz"))
    external_currency = models.CharField(
        max_length=100,
        blank=True,
        verbose_name=_("Externe Währung"),
        help_text=_("z.B. Wuhlis"),
    )

    class Meta:
        verbose_name = _("Velos-Einlösung")
        verbose_name_plural = _("Velos-Einlösungen")
        ordering = ['-redeemed_at']
        permissions = [
            ('redeem_velos', _('Velos von Radlern einlösen')),
        ]

    def __str__(self):
        return f"{self.cyclist.user_id}: {self.velos_redeemed} Velos"


class GroupVeloTransfer(models.Model):
    """Audit row for spendable-Velo consolidation / transfer between groups."""

    ACTION_CONSOLIDATE = "consolidate"
    ACTION_ZERO = "zero"
    ACTION_CHOICES = [
        (ACTION_CONSOLIDATE, _("Konsolidierung (Umbuchung)")),
        (ACTION_ZERO, _("Spendable nullen")),
    ]

    batch_id = models.UUIDField(db_index=True, verbose_name=_("Batch-ID"))
    action = models.CharField(
        max_length=16,
        choices=ACTION_CHOICES,
        default=ACTION_CONSOLIDATE,
        verbose_name=_("Aktion"),
    )
    source_group = models.ForeignKey(
        Group,
        on_delete=models.PROTECT,
        related_name="velo_transfers_out",
        verbose_name=_("Quelle"),
    )
    target_group = models.ForeignKey(
        Group,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="velo_transfers_in",
        verbose_name=_("Ziel"),
    )
    amount = models.PositiveIntegerField(verbose_name=_("Betrag (Spendable)"))
    reason = models.CharField(max_length=255, verbose_name=_("Grund / Event"))
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Zeitpunkt"))
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("Ausgeführt von"),
    )

    class Meta:
        verbose_name = _("Gruppen-Velo-Transfer")
        verbose_name_plural = _("Gruppen-Velo-Transfers")
        ordering = ["-created_at", "-id"]
        permissions = [
            ("transfer_group_velos", _("Ausgebbare Gruppen-Velos konsolidieren/umbuchen")),
        ]
        indexes = [
            models.Index(fields=["batch_id"], name="api_gvt_batch_id_idx"),
            models.Index(fields=["created_at"], name="api_gvt_created_at_idx"),
        ]

    def __str__(self):
        tgt = self.target_group.name if self.target_group_id else "—"
        return f"{self.source_group.name} → {tgt}: {self.amount}"


class CyclistDeviceCurrentMileage(models.Model):
    cyclist = models.OneToOneField(Cyclist, on_delete=models.CASCADE, primary_key=True, verbose_name=_("Radler"))
    device = models.ForeignKey('iot.Device', on_delete=models.CASCADE, verbose_name=_("Gerät"))
    cumulative_mileage = models.DecimalField(max_digits=15, decimal_places=5, default=Decimal('0.00000'), verbose_name=_("Sitzungs-Distanz (km)"))
    start_time = models.DateTimeField(default=timezone.now, verbose_name=_("Startzeit"))
    last_activity = models.DateTimeField(auto_now=True)  # Updates on every save()
    session_energy_wh = models.DecimalField(
        max_digits=15,
        decimal_places=5,
        default=Decimal('0.00000'),
        verbose_name=_("Sitzungs-Energie (Wh)"),
        help_text=_("Virtuelle Nabendynamo-Energie seit Session-Start."),
    )
    last_power_w = models.FloatField(
        default=0.0,
        verbose_name=_("Letzte Leistung (W)"),
        help_text=_("Momentanleistung aus dem letzten Distanz-Intervall."),
    )
    last_rpm = models.FloatField(
        default=0.0,
        verbose_name=_("Letzte Drehzahl (RPM)"),
        help_text=_("Mittlere Rad-Drehzahl aus dem letzten Distanz-Intervall."),
    )
    last_speed_kmh = models.FloatField(
        default=0.0,
        verbose_name=_("Letzte Geschwindigkeit (km/h)"),
        help_text=_("Mittlere Geschwindigkeit aus dem letzten Distanz-Intervall."),
    )

    class Meta:
        verbose_name = _("Cyclist - Active Session")
        verbose_name_plural = _("Cyclists - Active Sessions")

# --- TRAVEL SYSTEM ---
class TravelTrack(models.Model):
    name = models.CharField(max_length=100, unique=True, verbose_name=_("Name der Route"))
    track_file = models.FileField(upload_to='tracks/', null=True, blank=True, verbose_name=_("GPX-Datei"))
    geojson_data = models.TextField(blank=True, verbose_name=_("GeoJSON Daten"))
    total_length_km = models.DecimalField(max_digits=15, decimal_places=5, default=Decimal('0.00000'), verbose_name=_("Gesamtlänge (km)"))
    goal_velos = models.IntegerField(
        default=0,
        verbose_name=_("Ziel (Velos)"),
        help_text=_("Referenz-Velos für die volle Streckenlänge (29\"-Basis)."),
    )
    is_active = models.BooleanField(default=True, verbose_name=_("Aktiv"))
    is_visible_on_map = models.BooleanField(default=True, verbose_name=_("Auf Karte anzeigen"))
    auto_start = models.BooleanField(
        default=False,
        verbose_name=_("Automatischer Start"),
        help_text=_("Wenn aktiviert, startet die Reise automatisch beim Eintreffen der ersten Kilometer. "
                    "Wenn deaktiviert, muss eine Startzeit definiert werden.")
    )
    start_time = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_("Startzeitpunkt"),
        help_text=_("Optional: Definiert den Startzeitpunkt der Reise. Wird ignoriert, wenn 'Automatischer Start' aktiviert ist.")
    )
    end_time = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_("Endzeitpunkt"),
        help_text=_("Optional: Definiert den Endzeitpunkt der Reise. Wenn nicht gesetzt, läuft die Reise unbegrenzt.")
    )
    assigned_to_group = models.ForeignKey(
        'Group',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_travel_tracks',
        verbose_name=_("Zugewiesene TOP-Gruppe"),
        help_text=_("TOP-Gruppe, der diese Reiseroute zugewiesen ist. "
                   "Operatoren dieser TOP-Gruppe können die Route verwalten. "
                   "Kann vom System-Admin gesetzt werden, bevor GroupTravelStatus Einträge erstellt werden.")
    )

    class Meta:
        verbose_name = _("Route")
        verbose_name_plural = _("Routen")

    def __str__(self):
        return self.name

    def is_currently_active(self):
        """
        Check if the trip is currently active based on start_time and end_time.
        
        If auto_start is enabled, the trip is active if:
        - No end_time is set, OR
        - end_time is in the future
        
        If auto_start is disabled, the trip is active if:
        - start_time is set and in the past (or not set), AND
        - end_time is not set or in the future
        """
        now = timezone.now()
        
        if self.auto_start:
            # Auto-start mode: trip is active if not ended yet
            if self.end_time and now > self.end_time:
                return False  # Already ended
            return True  # Active (will start automatically on first kilometer)
        else:
            # Manual start mode: check start_time and end_time
            if self.start_time and now < self.start_time:
                return False  # Not started yet
            if self.end_time and now > self.end_time:
                return False  # Already ended
            return True

    def restart_trip(self):
        """
        Reset all travel statuses and current milestone winners for this track.
        
        Note: This does NOT delete GroupMilestoneAchievement records, so groups
        keep their historical milestone achievements and rewards.
        
        If auto_start is enabled, start_time is reset to None so it can auto-start again.
        If auto_start is disabled, start_time is preserved (manual start time remains).
        """
        # Reset all group travel statuses
        GroupTravelStatus.objects.filter(track=self).update(
            current_travel_distance=Decimal('0.00000'),
            current_travel_velos=0,
            start_km_offset=Decimal('0.00000'),
            start_velos_offset=0,
        )
        # Delete all leaf group travel contributions for this track
        # IMPORTANT: Delete instead of reset to 0, so they don't appear in the admin table after restart
        LeafGroupTravelContribution.objects.filter(track=self).delete()
        # Reset goal_reached_at for all groups on this track
        GroupTravelStatus.objects.filter(track=self).update(
            goal_reached_at=None
        )
        # Reset current milestone winners (for the current trip)
        # Historical achievements in GroupMilestoneAchievement are preserved
        Milestone.objects.filter(track=self).update(
            winner_group=None,
            reached_at=None
        )
        
        # If auto_start is enabled, reset start_time to None so it can auto-start again
        if self.auto_start:
            self.start_time = None
            self.save(update_fields=['start_time'])

class Milestone(models.Model):
    track = models.ForeignKey(TravelTrack, on_delete=models.CASCADE, related_name='milestones', verbose_name=_("Route"))
    name = models.CharField(max_length=100, unique=True, verbose_name=_("Bezeichnung"))
    description = models.TextField(blank=True, null=True, verbose_name=_("Beschreibung"))
    external_link = models.URLField(blank=True, null=True, verbose_name=_("Info-Link"))
    reward_text = models.CharField(max_length=200, blank=True, null=True, verbose_name=_("Belohnung"))
    distance_km = models.DecimalField(max_digits=15, decimal_places=5, default=Decimal('0.00000'), verbose_name=_("KM-Marke"))
    position_velos = models.IntegerField(
        default=0,
        verbose_name=_("Velos-Marke"),
        help_text=_("Velos-Schwelle für diese Position (29\"-Referenz)."),
    )
    gps_latitude = models.DecimalField(max_digits=8, decimal_places=6, verbose_name=_("Breitengrad"))
    gps_longitude = models.DecimalField(max_digits=9, decimal_places=6, verbose_name=_("Längengrad"))
    winner_group = models.ForeignKey(Group, on_delete=models.SET_NULL, null=True, blank=True, verbose_name=_("Gewinner"))
    reached_at = models.DateTimeField(null=True, blank=True, verbose_name=_("Erreicht am"))
    assigned_to_group = models.ForeignKey(
        'Group',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_milestones',
        verbose_name=_("Zugewiesene TOP-Gruppe"),
        help_text=_("TOP-Gruppe, der dieser Meilenstein zugewiesen ist. "
                   "Operatoren dieser TOP-Gruppe können den Meilenstein verwalten. "
                   "Kann vom System-Admin gesetzt werden. Falls nicht gesetzt, wird die Zugehörigkeit über die Route bestimmt.")
    )

    class Meta:
        ordering = ['distance_km']
        verbose_name = _("Meilenstein")
        verbose_name_plural = _("Meilensteine")

    def __str__(self):
        """Return only the name to avoid duplicate display in admin inline tables."""
        return self.name


class GroupMilestoneAchievement(models.Model):
    """
    Persistent storage of milestone achievements per group.
    
    This model stores historical milestone achievements that persist even after
    a track is reset. This allows groups to keep their milestone rewards.
    
    The reward_text is stored at the time of achievement, so it remains unchanged
    even if the milestone's reward is later modified.
    """
    group = models.ForeignKey(
        Group,
        on_delete=models.CASCADE,
        related_name='milestone_achievements',
        verbose_name=_("Gruppe")
    )
    milestone = models.ForeignKey(
        Milestone,
        on_delete=models.CASCADE,
        related_name='achievements',
        verbose_name=_("Meilenstein")
    )
    track = models.ForeignKey(
        TravelTrack,
        on_delete=models.CASCADE,
        related_name='milestone_achievements',
        verbose_name=_("Route")
    )
    reached_at = models.DateTimeField(
        verbose_name=_("Erreicht am")
    )
    # Store the distance at which the milestone was reached (for historical reference)
    reached_distance = models.DecimalField(
        max_digits=15,
        decimal_places=5,
        null=True,
        blank=True,
        verbose_name=_("Erreichte Distanz (km)")
    )
    # Store the reward text at the time of achievement (persistent, even if milestone reward changes)
    reward_text = models.CharField(
        max_length=200,
        blank=True,
        null=True,
        verbose_name=_("Belohnung"),
        help_text=_("Die Belohnung, die zum Zeitpunkt des Erreichens des Meilensteins definiert war. "
                   "Diese bleibt unverändert, auch wenn die Meilenstein-Belohnung später geändert wird.")
    )
    # Track if the reward has been redeemed (can only be redeemed once)
    is_redeemed = models.BooleanField(
        default=False,
        verbose_name=_("Eingelöst"),
        help_text=_("Gibt an, ob die Belohnung bereits eingelöst wurde. Eine Belohnung kann nur einmal eingelöst werden.")
    )
    redeemed_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_("Eingelöst am"),
        help_text=_("Zeitpunkt, zu dem die Belohnung eingelöst wurde.")
    )

    class Meta:
        ordering = ['-reached_at']
        verbose_name = _("Erreichte Meilensteine")
        verbose_name_plural = _("Erreichte Meilensteine")
        # Prevent duplicate achievements (same group, same milestone)
        unique_together = [['group', 'milestone']]
        indexes = [
            models.Index(fields=['group', 'reached_at']),
            models.Index(fields=['track', 'reached_at']),
            models.Index(fields=['group', 'is_redeemed']),
        ]

    def __str__(self):
        return f"{self.group.name} - {self.milestone.name} ({self.reached_at})"


class GroupTravelStatus(models.Model):
    # A group always has only ONE status (OneToOne),
    # but this status can point to any track (ForeignKey).
    group = models.OneToOneField(
        Group,
        on_delete=models.CASCADE,
        related_name='travel_status',
        verbose_name=_("Gruppe")
    )
    # IMPORTANT: ForeignKey allows multiple group statuses to point to the same track
    track = models.ForeignKey(
        TravelTrack,
        on_delete=models.CASCADE,
        related_name='group_statuses',
        verbose_name=_("Reisen-Track")
    )
    current_travel_distance = models.DecimalField(
        max_digits=15,
        decimal_places=5,
        default=Decimal('0.00000'),
        verbose_name=_("Aktuelle Reisen-Distanz (km)")
    )
    current_travel_velos = models.IntegerField(
        default=0,
        verbose_name=_("Aktuelle Reise-Velos"),
        help_text=_("Fairer Reise-Fortschritt basierend auf erstrampelten Velos."),
    )
    start_km_offset = models.DecimalField(
        max_digits=15,
        decimal_places=5,
        default=Decimal('0.00000'),
        verbose_name=_("Start-Offset (km)")
    )
    start_velos_offset = models.IntegerField(
        default=0,
        verbose_name=_("Start-Offset (Velos)"),
    )
    goal_reached_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_("Ziel erreicht am"),
        help_text=_("Zeitpunkt, zu dem die Gruppe das Ziel erreicht hat. Wird für die Sortierung am Ziel verwendet.")
    )

    class Meta:
        verbose_name = _("Gruppen-Status")
        verbose_name_plural = _("Gruppen-Status")

    def save(self, *args, **kwargs):
        """
        Override save to reset current_travel_distance when group is assigned to a track.
        
        When a group is assigned to a track (new or changed), reset the travel distance
        to zero so all groups start at the same point.
        
        Note: If the group has existing travel kilometers, the save should be prevented
        and handled via the admin confirmation view instead.
        """
        # Store if this is a new object (before save)
        is_new = self.pk is None
        
        # Check if this is a new object or if the track has changed
        if self.pk:
            # Existing object - check if track changed
            try:
                old_instance = GroupTravelStatus.objects.get(pk=self.pk)
                if old_instance.track_id != self.track_id:
                    # Track changed - check if group has existing kilometers
                    # This should be handled via admin confirmation, but as fallback reset to zero
                    # The admin formset will prevent this via validation
                    self.current_travel_distance = Decimal('0.00000')
                    self.current_travel_velos = 0
                    self.start_km_offset = Decimal('0.00000')
                    self.start_velos_offset = 0
            except GroupTravelStatus.DoesNotExist:
                # Object was deleted, treat as new
                is_new = True
                self.current_travel_distance = Decimal('0.00000')
                self.current_travel_velos = 0
                self.start_km_offset = Decimal('0.00000')
                self.start_velos_offset = 0
        else:
            # New object - ensure distance starts at zero
            self.current_travel_distance = Decimal('0.00000')
            self.current_travel_velos = 0
            self.start_km_offset = Decimal('0.00000')
            self.start_velos_offset = 0
        
        super().save(*args, **kwargs)
        
        # Store flag for signal handler
        self._was_new = is_new

    def __str__(self):
        """Returns a readable string representation of the travel status."""
        # Return empty string to avoid duplicate display in TabularInline
        # The group field will display the group name
        return ""


class LeafGroupTravelContribution(models.Model):
    """
    Tracks the travel distance contribution of each leaf group during a trip.
    
    This model allows tracking which leaf group (e.g., class) contributed the most
    kilometers to a parent group's (e.g., school) trip. This is used for:
    - Milestone assignment: The leaf group with the highest contribution wins
    - Goal achievement: The leaf group with the highest contribution is displayed at the finish
    
    IMPORTANT: This is separate from GroupTravelStatus, which tracks the parent group's
    total travel distance. Leaf groups contribute to the parent's distance, but their
    individual contributions are tracked here.
    """
    leaf_group = models.ForeignKey(
        Group,
        on_delete=models.CASCADE,
        related_name='travel_contributions',
        verbose_name=_("Leaf-Gruppe"),
        help_text=_("Die Leaf-Gruppe (z.B. Klasse), die Kilometer beiträgt")
    )
    track = models.ForeignKey(
        TravelTrack,
        on_delete=models.CASCADE,
        related_name='leaf_group_contributions',
        verbose_name=_("Reisen-Track")
    )
    current_travel_distance = models.DecimalField(
        max_digits=15,
        decimal_places=5,
        default=Decimal('0.00000'),
        verbose_name=_("Aktuelle Reise-Distanz (km)"),
        help_text=_("Die von dieser Leaf-Gruppe während der aktuellen Reise zurückgelegte Distanz")
    )
    current_travel_velos = models.IntegerField(
        default=0,
        verbose_name=_("Aktuelle Reise-Velos"),
        help_text=_("Velos-Beitrag dieser Leaf-Gruppe zur aktuellen Reise."),
    )
    updated_at = models.DateTimeField(
        auto_now=True,
        verbose_name=_("Aktualisiert am")
    )
    
    class Meta:
        verbose_name = _("Leaf-Gruppe Beitrag")
        verbose_name_plural = _("Leaf-Gruppe Beiträge")
        unique_together = [['leaf_group', 'track']]
        indexes = [
            models.Index(fields=['leaf_group', 'track']),
            models.Index(fields=['track', '-current_travel_distance']),
            models.Index(fields=['track', '-current_travel_velos']),
        ]
    
    def __str__(self):
        return f"{self.leaf_group.name} - {self.track.name}: {self.current_travel_distance} km"


# THIS FUNCTION MUST BE OUTSIDE THE CLASS:
class TravelHistory(models.Model):
    """Stores completed trips with collected kilometers per group."""
    ACTION_TYPES = [
        ('assigned', _("Zuordnung")),
        ('aborted', _("Abgebrochen")),
        ('completed', _("Beendet")),
        ('restarted', _("Neu gestartet")),
        ('removed', _("Entfernt")),
    ]
    
    track = models.ForeignKey(
        TravelTrack,
        on_delete=models.CASCADE,
        related_name='history_entries',
        verbose_name=_("Reisen - Route")
    )
    group = models.ForeignKey(
        Group,
        on_delete=models.CASCADE,
        related_name='travel_history',
        verbose_name=_("Gruppe")
    )
    start_time = models.DateTimeField(verbose_name=_("Startzeitpunkt"))
    end_time = models.DateTimeField(verbose_name=_("Endzeitpunkt"))
    total_distance_km = models.DecimalField(max_digits=15, decimal_places=5, default=Decimal('0.00000'), verbose_name=_("Gesammelte Kilometer"))
    action_type = models.CharField(
        max_length=20,
        choices=ACTION_TYPES,
        default='completed',
        verbose_name=_("Aktionstyp"),
        help_text=_("Art der Aktion, die zu diesem Historieeintrag geführt hat")
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Erstellt am"))

    class Meta:
        verbose_name = _("Historie")
        verbose_name_plural = _("Historien")
        ordering = ['-end_time']
        # Note: No unique_together constraint to allow multiple trips of the same track
        # with the same group (e.g., same route run multiple times with different groups or at different times)

    def __str__(self):
        action_display = dict(self.ACTION_TYPES).get(self.action_type, self.action_type)
        return f"{self.group.name} - {self.track.name} ({self.total_distance_km:.5f} km) - {action_display}"


# --- SIGNALS FOR TRAVEL HISTORY ---

@receiver(post_save, sender=GroupTravelStatus)
def create_travel_history_on_assignment(sender, instance, created, **kwargs):
    """
    Create a travel history entry when a group is assigned to a track.
    This records the start of a trip for the group.
    
    Note: Multiple trips of the same track with the same group are allowed,
    as a track can be run multiple times (e.g., with different groups or at different times).
    """
    if created:
        # New assignment - create history entry with action_type 'assigned'
        # Use current time for start_time to ensure uniqueness for multiple trips
        assignment_time = timezone.now()
        TravelHistory.objects.create(
            track=instance.track,
            group=instance.group,
            start_time=assignment_time,  # Use actual assignment time, not track.start_time
            end_time=assignment_time,  # Same as start for assignment
            total_distance_km=Decimal('0.00000'),  # No distance yet
            action_type='assigned'
        )


@receiver(pre_delete, sender=GroupTravelStatus)
def create_travel_history_on_removal(sender, instance, **kwargs):
    """
    Create a travel history entry when a group is removed from a track.
    This records the end/abort of a trip for the group.
    
    Note: Multiple trips of the same track with the same group are allowed,
    as a track can be run multiple times.
    """
    # Skip if history entry was already created explicitly (e.g., in admin actions)
    if hasattr(instance, '_skip_history_creation') and instance._skip_history_creation:
        return
    
    # Determine action type based on whether group has kilometers
    if instance.current_travel_distance and instance.current_travel_distance > 0:
        # Group has kilometers - this is an abort or removal
        action_type = 'aborted'
    else:
        # No kilometers - this is just a removal
        action_type = 'removed'
    
    # Find the most recent 'assigned' entry for this track/group to get the correct start_time
    # This ensures we link the end to the correct trip instance
    removal_time = timezone.now()
    assigned_entry = TravelHistory.objects.filter(
        track=instance.track,
        group=instance.group,
        action_type='assigned'
    ).order_by('-start_time').first()
    
    # Use the start_time from the assigned entry if found, otherwise use track.start_time or current time
    if assigned_entry:
        start_time = assigned_entry.start_time
    else:
        start_time = instance.track.start_time or removal_time
    
    # Create history entry
    TravelHistory.objects.create(
        track=instance.track,
        group=instance.group,
        start_time=start_time,
        end_time=removal_time,
        total_distance_km=instance.current_travel_distance or Decimal('0.00000'),
        action_type=action_type
    )


# --- EVENT MODELS moved to eventboard/models.py ---


def update_group_hierarchy_progress(group, delta_km, delta_velos: int = 0):
    """
    Adds the delta to the group's travel status and propagates
    upward through the hierarchy (recursively).
    Only updates if the group's track is currently active.
    Each group is checked individually - if a group has reached the goal,
    no more kilometers are added to its travel distance, but other groups
    can still collect kilometers.
    """
    import logging
    logger = logging.getLogger(__name__)
    
    # Import Event models from eventboard app
    from eventboard.models import GroupEventStatus, LeafGroupEventContribution, EventHistory
    
    # Convert delta_km to Decimal if it's not already
    if not isinstance(delta_km, Decimal):
        delta_km = Decimal(str(delta_km))
    
    if not group or (delta_km <= 0 and delta_velos <= 0):
        logger.debug(f"[update_group_hierarchy_progress] Skipping - group={group}, delta_km={delta_km}, delta_velos={delta_velos}")
        return
    
    logger.info(f"[update_group_hierarchy_progress] Processing group '{group.name}' (ID: {group.id}) with delta_km={delta_km}, delta_velos={delta_velos}")

    # Get the group's travel status (if exists)
    travel_status = None
    track = None
    should_update_travel_status = False
    
    try:
        travel_status = group.travel_status
        track = travel_status.track
        logger.debug(f"[update_group_hierarchy_progress] Group '{group.name}' has travel_status for track '{track.name}'")

        # Check if track is currently active (considering start_time and end_time)
        if track.is_currently_active():
            should_update_travel_status = True
            logger.debug(f"[update_group_hierarchy_progress] Track '{track.name}' is active - will update travel_status for group '{group.name}'")
            
            # Auto-start: If auto_start is enabled and start_time is not set, set it now (first kilometer)
            if track.auto_start and not track.start_time:
                now = timezone.now()
                track.start_time = now
                track.save(update_fields=['start_time'])
                logger.info(f"[update_group_hierarchy_progress] Auto-started track '{track.name}' at {now} (first kilometer received)")
        else:
            logger.debug(f"[update_group_hierarchy_progress] Track '{track.name}' is not currently active - will skip travel_status update for group '{group.name}', but still update distance_total")
    except GroupTravelStatus.DoesNotExist:
        # Group has no travel_status - this is normal, not all groups need to be assigned to a track
        logger.debug(f"[update_group_hierarchy_progress] Group '{group.name}' has no travel_status - will only update distance_total")

    # 1. Update GroupTravelStatus (for avatars on the map) - only if travel_status exists and track is active
    # Progress is based on earned Velos (fair across wheel sizes); km field is derived for geometry.
    if should_update_travel_status and travel_status and delta_velos > 0:
        from api.travel_velos import get_track_goal_velos, sync_travel_distance_km_from_velos

        goal_velos = get_track_goal_velos(track)
        old_travel_velos = int(travel_status.current_travel_velos or 0)

        if goal_velos > 0 and old_travel_velos >= goal_velos:
            logger.debug(
                "[update_group_hierarchy_progress] Group '%s' already reached Velos goal "
                "(%s >= %s) - not adding more to travel progress",
                group.name, old_travel_velos, goal_velos,
            )
        else:
            new_travel_velos = old_travel_velos + int(delta_velos)
            goal_reached = False

            if goal_velos > 0:
                if new_travel_velos >= goal_velos and old_travel_velos < goal_velos:
                    logger.info(
                        "[update_group_hierarchy_progress] Group '%s' reached Velos goal! "
                        "Capping at %s Velos (was %s)",
                        group.name, goal_velos, old_travel_velos,
                    )
                    new_travel_velos = goal_velos
                    goal_reached = True
                elif new_travel_velos > goal_velos:
                    new_travel_velos = goal_velos

            new_travel_distance = sync_travel_distance_km_from_velos(new_travel_velos, track)
            update_fields = {
                'current_travel_velos': new_travel_velos,
                'current_travel_distance': new_travel_distance,
            }
            if goal_reached:
                update_fields['goal_reached_at'] = timezone.now()
                logger.info(
                    "[update_group_hierarchy_progress] Group '%s' reached goal at %s",
                    group.name, update_fields['goal_reached_at'],
                )

            GroupTravelStatus.objects.filter(group=group).update(**update_fields)
            travel_status.refresh_from_db()
            logger.debug(
                "[update_group_hierarchy_progress] Updated GroupTravelStatus for '%s' - "
                "old_velos: %s, new_velos: %s",
                group.name, old_travel_velos, travel_status.current_travel_velos,
            )

    # 1.5. Leaf group travel contribution (Velos)
    if delta_velos > 0 and group.is_leaf_group() and group.parent:
        from api.travel_velos import get_track_goal_velos, sync_travel_distance_km_from_velos

        try:
            parent_travel_status = group.parent.travel_status
            parent_track = parent_travel_status.track
            parent_goal_velos = get_track_goal_velos(parent_track)
            parent_current_velos = int(parent_travel_status.current_travel_velos or 0)

            if parent_track.is_currently_active():
                if parent_goal_velos > 0 and parent_current_velos >= parent_goal_velos:
                    logger.debug(
                        "[update_group_hierarchy_progress] Parent '%s' at Velos goal - "
                        "skip LeafGroupTravelContribution for '%s'",
                        group.parent.name, group.name,
                    )
                else:
                    contribution, created = LeafGroupTravelContribution.objects.get_or_create(
                        leaf_group=group,
                        track=parent_track,
                        defaults={
                            'current_travel_distance': Decimal('0.00000'),
                            'current_travel_velos': 0,
                        },
                    )

                    old_contribution_velos = int(contribution.current_travel_velos or 0)
                    new_contribution_velos = old_contribution_velos + int(delta_velos)

                    if parent_goal_velos > 0 and new_contribution_velos > parent_goal_velos:
                        new_contribution_velos = parent_goal_velos

                    new_contribution_km = sync_travel_distance_km_from_velos(
                        new_contribution_velos, parent_track,
                    )
                    LeafGroupTravelContribution.objects.filter(pk=contribution.pk).update(
                        current_travel_velos=new_contribution_velos,
                        current_travel_distance=new_contribution_km,
                    )
                    contribution.refresh_from_db()
                    logger.debug(
                        "[update_group_hierarchy_progress] Updated LeafGroupTravelContribution "
                        "for '%s' - old: %s, new: %s Velos",
                        group.name, old_contribution_velos, contribution.current_travel_velos,
                    )
        except (GroupTravelStatus.DoesNotExist, AttributeError):
            pass
    
    # 2. Always update Group distance_total (for statistics/leaderboard) - regardless of travel_status or goal
    # This ensures total statistics continue to accumulate even after goal is reached
    old_group_distance = group.distance_total
    Group.objects.filter(pk=group.pk).update(
        distance_total=models.F('distance_total') + delta_km
    )
    group.refresh_from_db()
    logger.debug(f"[update_group_hierarchy_progress] Updated Group distance_total for '{group.name}' - old: {old_group_distance}, new: {group.distance_total}")

    # 2.5. Track leaf group contributions for events (Velos + real km)
    if (delta_velos > 0 or delta_km > 0) and group.is_leaf_group():
        leaf_event_statuses = group.event_statuses.select_related('event').all()
        if leaf_event_statuses.exists():
            logger.debug(f"[update_group_hierarchy_progress] Leaf group '{group.name}' directly participates in {leaf_event_statuses.count()} event(s)")
            for leaf_event_status in leaf_event_statuses:
                event = leaf_event_status.event
                if not event.is_currently_active():
                    continue

                leaf_goal_reached = (
                    leaf_event_status.goal_reached_at is not None or
                    (event.target_velos and event.target_velos > 0 and leaf_event_status.current_velos >= event.target_velos)
                )

                if not leaf_goal_reached:
                    contribution, created = LeafGroupEventContribution.objects.get_or_create(
                        leaf_group=group,
                        event=event,
                        defaults={
                            'current_event_velos': delta_velos,
                            'current_event_km': delta_km,
                        }
                    )

                    if not created:
                        old_contribution = contribution.current_event_velos
                        new_contribution = old_contribution + delta_velos
                        old_contribution_km = contribution.current_event_km
                        new_contribution_km = old_contribution_km + delta_km

                        if event.target_velos and event.target_velos > 0:
                            if new_contribution >= event.target_velos and old_contribution < event.target_velos:
                                new_contribution = event.target_velos
                                logger.debug(f"[update_group_hierarchy_progress] Leaf group '{group.name}' reached event goal in '{event.name}'! Capping at {new_contribution} Velos")
                            elif new_contribution > event.target_velos:
                                new_contribution = event.target_velos
                                logger.debug(f"[update_group_hierarchy_progress] Leaf group '{group.name}' already at goal in event '{event.name}', capping at {new_contribution} Velos")

                        LeafGroupEventContribution.objects.filter(pk=contribution.pk).update(
                            current_event_velos=new_contribution,
                            current_event_km=new_contribution_km,
                        )
                        contribution.refresh_from_db()
                        logger.debug(f"[update_group_hierarchy_progress] Updated LeafGroupEventContribution for '{group.name}' on event '{event.name}' - old: {old_contribution}, new: {contribution.current_event_velos}")

        if group.parent:
            parent_event_statuses = GroupEventStatus.objects.filter(
                group=group.parent
            ).select_related('event')

            if parent_event_statuses.exists():
                for parent_event_status in parent_event_statuses:
                    event = parent_event_status.event
                    if not event.is_currently_active():
                        continue

                    parent_goal_reached = (
                        parent_event_status.goal_reached_at is not None or
                        (event.target_velos and event.target_velos > 0 and parent_event_status.current_velos >= event.target_velos)
                    )

                    contribution, created = LeafGroupEventContribution.objects.get_or_create(
                        leaf_group=group,
                        event=event,
                        defaults={
                            'current_event_velos': delta_velos if not parent_goal_reached else 0,
                            'current_event_km': delta_km if not parent_goal_reached else Decimal('0.00000'),
                        }
                    )

                    if not created and not parent_goal_reached:
                        old_contribution = contribution.current_event_velos
                        new_contribution = old_contribution + delta_velos
                        new_contribution_km = contribution.current_event_km + delta_km
                        LeafGroupEventContribution.objects.filter(pk=contribution.pk).update(
                            current_event_velos=new_contribution,
                            current_event_km=new_contribution_km,
                        )
                        contribution.refresh_from_db()
                        logger.debug(f"[update_group_hierarchy_progress] Updated LeafGroupEventContribution for '{group.name}' on event '{event.name}' - old: {old_contribution}, new: {contribution.current_event_velos}")

                    leaf_contributions = LeafGroupEventContribution.objects.filter(
                        leaf_group__parent=group.parent,
                        event=event
                    ).select_related('leaf_group').order_by('-current_event_velos')

                    if leaf_contributions.exists():
                        best_contribution = leaf_contributions.first()
                        parent_update_fields = {'best_leaf_group': best_contribution.leaf_group}
                        if parent_goal_reached and best_contribution.leaf_group == group and not parent_event_status.best_leaf_group_goal_reached_at:
                            parent_update_fields['best_leaf_group_goal_reached_at'] = timezone.now()
                        GroupEventStatus.objects.filter(pk=parent_event_status.pk).update(**parent_update_fields)

    # 2.6. Update Event statuses for active events (Velos + real km)
    if delta_velos > 0 or delta_km > 0:
        if 'GroupEventStatus' not in locals():
            from eventboard.models import GroupEventStatus, LeafGroupEventContribution, EventHistory
        event_statuses = group.event_statuses.select_related('event').all()
        if not event_statuses.exists():
            logger.debug(f"[update_group_hierarchy_progress] Group '{group.name}' has no event statuses - skipping event updates")
        else:
            logger.info(f"[update_group_hierarchy_progress] Group '{group.name}' has {event_statuses.count()} event status(es) - checking for updates")

        for event_status in event_statuses:
            event_status.event.refresh_from_db()
            event = event_status.event

            if not event.is_currently_active():
                logger.warning(f"[update_group_hierarchy_progress] Event '{event.name}' is not currently active - skipping for group '{group.name}'")
                continue

            old_event_velos = event_status.current_velos
            goal_already_reached = (
                event_status.goal_reached_at is not None or
                (event.target_velos and event.target_velos > 0 and old_event_velos >= event.target_velos)
            )

            if goal_already_reached:
                logger.debug(f"[update_group_hierarchy_progress] Group '{group.name}' already reached goal in event '{event.name}' ({old_event_velos} >= {event.target_velos} Velos)")
            else:
                new_event_velos = old_event_velos + delta_velos
                new_event_km = event_status.current_event_km + delta_km
                goal_reached = False
                if event.target_velos and event.target_velos > 0:
                    if new_event_velos >= event.target_velos and old_event_velos < event.target_velos:
                        goal_reached = True
                        new_event_velos = event.target_velos
                        logger.info(f"[update_group_hierarchy_progress] Group '{group.name}' reached event goal in '{event.name}' at {new_event_velos} Velos")
                    elif new_event_velos > event.target_velos:
                        new_event_velos = event.target_velos

                update_fields = {
                    'current_velos': new_event_velos,
                    'current_event_km': new_event_km,
                }
                if goal_reached and not event_status.goal_reached_at:
                    update_fields['goal_reached_at'] = timezone.now()
                GroupEventStatus.objects.filter(pk=event_status.pk).update(**update_fields)
                event_status.refresh_from_db()
                logger.info(f"[update_group_hierarchy_progress] Updated GroupEventStatus for '{group.name}' in event '{event.name}' - old: {old_event_velos}, new: {event_status.current_velos}")

            if not group.is_leaf_group() and event_status:
                leaf_groups = group.get_leaf_groups()
                if leaf_groups.exists():
                    leaf_contributions = LeafGroupEventContribution.objects.filter(
                        leaf_group__parent=group,
                        event=event
                    ).select_related('leaf_group').order_by('-current_event_velos')

                    if leaf_contributions.exists():
                        best_contribution = leaf_contributions.first()
                        if event_status.best_leaf_group != best_contribution.leaf_group:
                            GroupEventStatus.objects.filter(pk=event_status.pk).update(
                                best_leaf_group=best_contribution.leaf_group
                            )

    # 3. RECURSION: Also update parent group
    # IMPORTANT: Propagate to parent even if THIS group reached the goal,
    # because the parent group might not have reached the goal yet
    if group.parent:
        logger.debug(f"[update_group_hierarchy_progress] Propagating to parent group '{group.parent.name}'")
        update_group_hierarchy_progress(group.parent, delta_km, delta_velos)


# --- KIOSK MANAGEMENT ---
# --- KIOSK DEVICE moved to kiosk app ---

# --- KIOSK PLAYLIST moved to kiosk app ---

# --- DEVICE MANAGEMENT & CONFIGURATION ---

# --- DEVICE MANAGEMENT moved to iot app ---

# --- YEAR END SNAPSHOT ---
class YearEndSnapshot(models.Model):
    """
    Speichert einen Jahresabschluss (Schuljahr oder Kalenderjahr) für eine TOP-Gruppe.
    Erhält alle Kilometerstände zum Zeitpunkt des Abschlusses.
    """
    PERIOD_TYPE_CHOICES = [
        ('school_year', _("Schuljahr")),
        ('calendar_year', _("Kalenderjahr")),
    ]
    
    group = models.ForeignKey(
        Group,
        on_delete=models.CASCADE,
        related_name='year_end_snapshots',
        verbose_name=_("TOP-Gruppe"),
        help_text=_("Die TOP-Gruppe (Schule oder Einrichtung), für die dieser Abschluss erstellt wurde")
    )
    snapshot_date = models.DateTimeField(
        verbose_name=_("Abschlussdatum"),
        help_text=_("Datum/Zeitpunkt, zu dem der Abschluss durchgeführt wurde")
    )
    period_start_date = models.DateTimeField(
        verbose_name=_("Perioden-Startdatum"),
        help_text=_("Startdatum der abgeschlossenen Periode (z.B. Schuljahresbeginn)")
    )
    period_end_date = models.DateTimeField(
        verbose_name=_("Perioden-Enddatum"),
        help_text=_("Enddatum der abgeschlossenen Periode (z.B. Schuljahresende)")
    )
    period_type = models.CharField(
        max_length=20,
        choices=PERIOD_TYPE_CHOICES,
        verbose_name=_("Periodentyp")
    )
    # Gespeicherte Kilometerstände zum Zeitpunkt des Abschlusses
    group_total_km = models.DecimalField(
        max_digits=15,
        decimal_places=5,
        default=Decimal('0.00000'),
        verbose_name=_("Gruppen-Gesamt-KM")
    )
    group_total_velos = models.IntegerField(
        default=0,
        verbose_name=_("Gruppen-Velos gesamt")
    )
    group_total_spendable = models.IntegerField(
        default=0,
        verbose_name=_("Gruppen-Velos ausgebbar (TOP)"),
        help_text=_("velos_spendable der TOP-Gruppe zum Abschlusszeitpunkt (wird nicht genullt)"),
    )
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name=_("Erstellt von")
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Erstellt am"))
    is_undone = models.BooleanField(
        default=False,
        verbose_name=_("Rückgängig gemacht"),
        help_text=_("Gibt an, ob dieser Abschluss rückgängig gemacht wurde")
    )
    undone_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_("Rückgängig gemacht am")
    )
    undone_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='undone_snapshots',
        verbose_name=_("Rückgängig gemacht von")
    )
    
    class Meta:
        verbose_name = _("Jahresabschluss")
        verbose_name_plural = _("Jahresabschlüsse")
        ordering = ['-snapshot_date']
        indexes = [
            models.Index(fields=['group', '-snapshot_date']),
            models.Index(fields=['group', 'is_undone', '-snapshot_date']),
        ]
    
    def __str__(self):
        period_type_display = dict(self.PERIOD_TYPE_CHOICES).get(self.period_type, self.period_type)
        undone_status = " (rückgängig)" if self.is_undone else ""
        return f"{self.group.name} - {period_type_display} {self.snapshot_date.strftime('%Y-%m-%d')}{undone_status}"


class YearEndSnapshotDetail(models.Model):
    """
    Detaillierte Kilometerstände für Subgruppen, Radler und Geräte zum Zeitpunkt des Abschlusses.
    """
    snapshot = models.ForeignKey(
        YearEndSnapshot,
        on_delete=models.CASCADE,
        related_name='details',
        verbose_name=_("Jahresabschluss")
    )
    # Entweder Subgruppe, Radler oder Gerät
    group = models.ForeignKey(
        Group,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='year_end_snapshot_details',
        verbose_name=_("Subgruppe")
    )
    cyclist = models.ForeignKey(
        Cyclist,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='year_end_snapshot_details',
        verbose_name=_("Radler")
    )
    device = models.ForeignKey(
        'iot.Device',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='year_end_snapshot_details',
        verbose_name=_("Gerät")
    )
    distance_total = models.DecimalField(
        max_digits=15,
        decimal_places=5,
        default=Decimal('0.00000'),
        verbose_name=_("Gesamt-KM zum Abschlusszeitpunkt")
    )
    velos_total = models.IntegerField(
        default=0,
        verbose_name=_("Velos zum Abschlusszeitpunkt")
    )
    velos_spendable = models.IntegerField(
        default=0,
        verbose_name=_("Ausgebbare Velos zum Abschlusszeitpunkt"),
        help_text=_(
            "Nur für Gruppen relevant. Radler/Geräte: 0. "
            "Spendable wird beim Abschluss nicht genullt — nur historisch gespeichert."
        ),
    )

    class Meta:
        verbose_name = _("Jahresabschluss-Detail")
        verbose_name_plural = _("Jahresabschluss-Details")
        constraints = [
            models.CheckConstraint(
                check=(
                    models.Q(group__isnull=False, cyclist__isnull=True, device__isnull=True) |
                    models.Q(group__isnull=True, cyclist__isnull=False, device__isnull=True) |
                    models.Q(group__isnull=True, cyclist__isnull=True, device__isnull=False)
                ),
                name='year_end_snapshot_detail_must_have_one'
            )
        ]
        indexes = [
            models.Index(fields=['snapshot', 'group']),
            models.Index(fields=['snapshot', 'cyclist']),
            models.Index(fields=['snapshot', 'device']),
        ]
    
    def __str__(self):
        if self.group:
            return f"{self.snapshot} - {self.group.name}: {self.distance_total} km"
        elif self.cyclist:
            return f"{self.snapshot} - {self.cyclist.user_id}: {self.distance_total} km"
        elif self.device:
            return f"{self.snapshot} - {self.device.name}: {self.distance_total} km"
        return f"{self.snapshot} - Detail"
