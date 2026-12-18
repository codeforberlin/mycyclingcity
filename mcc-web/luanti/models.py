# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    models.py
# @note    Luanti integration models (accounts, sessions, shop, city, arena, stations).

from __future__ import annotations

import secrets
import uuid

from django.conf import settings as django_settings
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class LuantiIntegrationConfig(models.Model):
    """Singleton configuration for the Luanti bridge."""

    session_active_hint = models.CharField(
        max_length=200,
        default="Session ist aktiv",
        blank=True,
        verbose_name=_("Hinweis aktive Session"),
    )
    default_session_minutes = models.PositiveIntegerField(
        default=45,
        verbose_name=_("Standard-Sessiondauer (Min.)"),
    )
    session_add_minutes = models.PositiveIntegerField(
        default=15,
        verbose_name=_("Zeit hinzufügen/kürzen (Min.)"),
    )
    session_min_minutes = models.PositiveIntegerField(
        default=5,
        verbose_name=_("Standard-Minimum Dauer (Min.)"),
        help_text=_("Fallback, wenn am Account kein Minimum gesetzt ist."),
    )
    session_max_minutes = models.PositiveIntegerField(
        default=180,
        verbose_name=_("Standard-Maximum Dauer (Min.)"),
        help_text=_("Fallback, wenn am Account kein Maximum gesetzt ist."),
    )
    session_end_warning_seconds = models.PositiveIntegerField(
        default=60,
        verbose_name=_("Session-Ende-Warnung (Sek.)"),
        help_text=_(
            "Spieler erhält eine Chat-Warnung so viele Sekunden vor Session-Ende. "
            "0 = keine Warnung."
        ),
    )
    region_outline_enabled = models.BooleanField(
        default=True,
        verbose_name=_("Regionen-Markierung aktiv"),
        help_text=_("Cuboid-Grenzen als Partikel in der Nähe von Spielern zeichnen."),
    )
    region_outline_enter_hint = models.BooleanField(
        default=True,
        verbose_name=_("Hinweis beim Betreten"),
        help_text=_("Region-Namen kurz anzeigen, wenn ein Spieler eine Zone betritt."),
    )
    region_outline_view_distance = models.PositiveIntegerField(
        default=48,
        validators=[MinValueValidator(8)],
        verbose_name=_("Sichtweite Regionen (Blöcke)"),
        help_text=_("Horizontale Distanz, ab der Outline-Partikel gezeichnet werden."),
    )
    websocket_listener_enabled = models.BooleanField(
        default=False,
        verbose_name=_("WebSocket-Listener aktiv"),
        help_text=_(
            "Wenn aktiv, akzeptiert Daphne Verbindungen auf ws/luanti/events "
            "(zusätzlich zu MCC_LUANTI_WS_ENABLED). Über Luanti Control schaltbar."
        ),
    )
    world_ticket_enabled = models.BooleanField(
        default=True,
        verbose_name=_("MCC-Welt-Tickets aktiv"),
        help_text=_(
            "Zeigt den Ticket-Zähler auf den Session-Kacheln und vergibt "
            "MCC-Ticket-Items beim Freischalten (Meta mcc_ticket)."
        ),
    )
    world_ticket_velos = models.PositiveIntegerField(
        default=100,
        validators=[MinValueValidator(1)],
        verbose_name=_("Velos pro MCC-Ticket"),
        help_text=_(
            "Preis eines Tickets. Wenn eine Session-Wallet auflösbar ist, "
            "wird Anzahl × dieser Betrag vom Wallet abgezogen."
        ),
    )
    world_ticket_max = models.PositiveIntegerField(
        default=10,
        validators=[MinValueValidator(1)],
        verbose_name=_("Max. Tickets pro Freigabe"),
        help_text=_("Obergrenze für den Ticket-Zähler auf den Session-Kacheln."),
    )
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        django_settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        verbose_name = _("Luanti-Konfiguration")
        verbose_name_plural = _("Luanti-Konfiguration")
        permissions = [
            ("access_luanti_control", _("Control öffnen")),
            ("access_luanti_city", _("Stadtsteuerung öffnen")),
            ("access_luanti_shop", _("Shop öffnen")),
            ("access_luanti_arena", _("Arena/Loren öffnen")),
            ("run_luanti_arena_sim", _("Velo-Arena Simulation starten")),
            ("manage_luanti_accounts", _("Accounts verwalten")),
            ("manage_luanti_sessions", _("Sessions verwalten")),
            ("manage_luanti_stations", _("Stationen verwalten")),
            ("view_luanti_login_password", _("Luanti Login-Passwort anzeigen")),
            ("set_luanti_login_password", _("Luanti Login-Passwort setzen")),
        ]

    def __str__(self):
        return "Luanti Integration Config"

    @classmethod
    def get_config(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class LuantiBridgeConnection(models.Model):
    """Tracks MCC Luanti bridge presence (HTTP heartbeat / WebSocket)."""

    server_id = models.CharField(max_length=64, primary_key=True, verbose_name=_("Server-ID"))
    is_connected = models.BooleanField(default=False, verbose_name=_("Verbunden"))
    connected_at = models.DateTimeField(null=True, blank=True, verbose_name=_("Verbunden seit"))
    last_seen_at = models.DateTimeField(null=True, blank=True, verbose_name=_("Zuletzt gesehen"))

    class Meta:
        verbose_name = _("Bridge-Verbindung")
        verbose_name_plural = _("Bridge-Verbindungen")

    def __str__(self):
        return self.server_id


class LuantiPendingCommand(models.Model):
    """HTTP fallback queue when no Luanti WebSocket bridge is connected."""

    server_id = models.CharField(
        max_length=64,
        blank=True,
        db_index=True,
        verbose_name=_("Server-ID"),
        help_text=_("Leer = für alle Server."),
    )
    payload = models.JSONField(verbose_name=_("Payload"))
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Erstellt"))
    delivered_at = models.DateTimeField(null=True, blank=True, verbose_name=_("Zugestellt"))

    class Meta:
        ordering = ["id"]
        verbose_name = _("Ausstehender Bridge-Befehl")
        verbose_name_plural = _("Ausstehende Bridge-Befehle")
        indexes = [
            models.Index(fields=["delivered_at", "id"]),
        ]

    def __str__(self):
        cmd = ""
        if isinstance(self.payload, dict):
            cmd = str(self.payload.get("type") or "")
        return f"{cmd or 'cmd'}@{self.server_id or '*'}"


class LuantiAccount(models.Model):
    """Unified play/build account (mode switches privileges + inventory)."""

    MODE_PLAY = "play"
    MODE_PLAN = "plan"
    MODE_BUILD = "build"
    MODE_WATCH = "watch"
    MODE_CHOICES = [
        (MODE_PLAY, _("Spielen")),
        (MODE_PLAN, _("Planen")),
        (MODE_BUILD, _("Bauen")),
        (MODE_WATCH, _("Zuschauen")),
    ]

    login_name = models.CharField(
        max_length=32,
        unique=True,
        verbose_name=_("Login-Name"),
        help_text=_("Luanti-Spielername (ohne Leerzeichen)."),
    )
    id_tag = models.CharField(
        max_length=50,
        unique=True,
        verbose_name=_("RFID-UID"),
        help_text=_("Token für RFID-Session-Start."),
    )
    display_name = models.CharField(max_length=64, blank=True, verbose_name=_("Anzeigename"))
    is_active = models.BooleanField(default=True, db_index=True, verbose_name=_("Aktiv"))
    server_op = models.BooleanField(
        default=False,
        db_default=False,
        db_index=True,
        verbose_name=_("Server-Operator"),
        help_text=_(
            "Wenn aktiv: bei Session-Freigabe erweiterte Luanti-Privilegien "
            "(u. a. server, privs, ban, kick, protection_bypass, give, teleport) — "
            "vergleichbar mit Minecraft /op."
        ),
    )
    allow_fly = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name=_("Flug freigeben (Vorbelegung)"),
        help_text=_(
            "Vorbelegung der Session-Checkbox „Flug freigeben“. "
            "Zuschauen (watch) hat Flug immer; Spiel/Plan/Bau nur mit Session-Flag."
        ),
    )
    allowed_modes = models.JSONField(
        default=list,
        verbose_name=_("Erlaubte Modi"),
        help_text=_('Liste z. B. ["play","plan","build","watch"]. Leer = alle vier.'),
    )
    default_mode = models.CharField(
        max_length=16,
        choices=MODE_CHOICES,
        default=MODE_PLAY,
        verbose_name=_("Standard-Modus"),
    )
    session_duration_minutes = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name=_("Session-Dauer (Min.)"),
        help_text=_("Leer = globaler Standard."),
    )
    session_duration_min_minutes = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name=_("Min. Dauer (Min.)"),
        help_text=_("Untergrenze für Start/Kürzung. Leer = globaler Standard."),
    )
    session_duration_max_minutes = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name=_("Max. Dauer (Min.)"),
        help_text=_("Obergrenze für Start/Verlängerung. Leer = globaler Standard."),
    )
    session_add_minutes = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name=_("Zeit-Schrittgröße (Min.)"),
        help_text=_(
            "Schrittweite der ±-Buttons auf Session-Kacheln. Leer = globaler Standard."
        ),
    )
    session_unlimited = models.BooleanField(default=False, verbose_name=_("Unbegrenzte Session"))
    login_password = models.CharField(
        max_length=64,
        blank=True,
        verbose_name=_("Login-Passwort"),
        help_text=_(
            "Klartext für Admin-Anzeige und Linux-Station-Launcher. "
            "Wird auch auf dem Luanti-Server gesetzt."
        ),
    )
    password_provisioned = models.BooleanField(
        default=False,
        verbose_name=_("Passwort auf Server gesetzt"),
    )
    password_last_set_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_("Passwort gesetzt am"),
    )
    WALLET_FIXED = "fixed"
    WALLET_AUTO_LEAF = "auto_leaf"
    WALLET_POOL = "pool"
    WALLET_MODE_CHOICES = [
        (WALLET_FIXED, _("Festes Wallet")),
        (WALLET_AUTO_LEAF, _("Auto: Leaf mit meistem Spendable")),
        (WALLET_POOL, _("Pool: Heimat-Gruppe")),
    ]

    assigned_to_group = models.ForeignKey(
        "api.Group",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="luanti_accounts",
        verbose_name=_("Heimat-Gruppe"),
        help_text=_("Organisation / TOP (Filter, Pool-Modus)."),
    )
    active_wallet = models.ForeignKey(
        "api.Group",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="luanti_wallet_accounts",
        verbose_name=_("Aktives Wallet"),
        help_text=_("Gruppe, deren velos_spendable belastet wird (bei Modus „Fest“)."),
    )
    wallet_mode = models.CharField(
        max_length=16,
        choices=WALLET_MODE_CHOICES,
        default=WALLET_FIXED,
        verbose_name=_("Wallet-Modus"),
    )
    sort_order = models.PositiveIntegerField(default=0, verbose_name=_("Sortierung"))
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "login_name"]
        verbose_name = _("Account (Mgmt)")
        verbose_name_plural = _("Accounts (Mgmt)")

    def __str__(self):
        return self.display_name or self.login_name

    @property
    def label(self) -> str:
        return self.display_name or self.login_name

    def resolved_allowed_modes(self) -> list[str]:
        modes = self.allowed_modes or []
        if not modes:
            return [
                self.MODE_PLAY,
                self.MODE_PLAN,
                self.MODE_BUILD,
                self.MODE_WATCH,
            ]
        return [m for m in modes if m in dict(self.MODE_CHOICES)]

    def save(self, *args, **kwargs):
        self.login_name = (self.login_name or "").strip()
        self.id_tag = (self.id_tag or "").strip()
        if not self.id_tag and self.login_name:
            self.id_tag = self.login_name
        if not self.login_name and self.id_tag:
            self.login_name = self.id_tag
        super().save(*args, **kwargs)


class LuantiSession(models.Model):
    """Active/history session for a Luanti account."""

    STATUS_READY = "READY"
    STATUS_ACTIVE = "ACTIVE"
    STATUS_PAUSED = "PAUSED"
    STATUS_FINISHED = "FINISHED"
    STATUS_CHOICES = [
        (STATUS_READY, _("Bereit")),
        (STATUS_ACTIVE, _("Aktiv")),
        (STATUS_PAUSED, _("Pausiert")),
        (STATUS_FINISHED, _("Beendet")),
    ]
    OPEN_STATUSES = (STATUS_ACTIVE, STATUS_PAUSED)

    SOURCE_ADMIN = "admin"
    SOURCE_RFID = "rfid"
    SOURCE_SYSTEM = "system"
    SOURCE_CHOICES = [
        (SOURCE_ADMIN, _("Admin-GUI")),
        (SOURCE_RFID, _("RFID-Scan")),
        (SOURCE_SYSTEM, _("System")),
    ]

    session_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    account = models.ForeignKey(
        LuantiAccount,
        on_delete=models.CASCADE,
        related_name="sessions",
        verbose_name=_("Account"),
    )
    login_name = models.CharField(max_length=32, db_index=True, verbose_name=_("Login-Name"))
    mode = models.CharField(
        max_length=16,
        choices=LuantiAccount.MODE_CHOICES,
        default=LuantiAccount.MODE_PLAY,
        verbose_name=_("Modus"),
    )
    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_READY,
        db_index=True,
        verbose_name=_("Status"),
    )
    source = models.CharField(
        max_length=16,
        choices=SOURCE_CHOICES,
        default=SOURCE_ADMIN,
        verbose_name=_("Quelle"),
    )
    timestamp_start = models.DateTimeField(default=timezone.now, verbose_name=_("Start"))
    duration_minutes = models.PositiveIntegerField(
        default=0,
        verbose_name=_("Dauer (Minuten)"),
        help_text=_("0 = unbegrenzt."),
    )
    ends_at = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name=_("Geplantes Ende"))
    end_warning_sent_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_("Ende-Warnung gesendet"),
        help_text=_("Zeitpunkt der Chat-Vorwarnung vor Session-Ende."),
    )
    paused_at = models.DateTimeField(null=True, blank=True, verbose_name=_("Pausiert seit"))
    remaining_seconds = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name=_("Restzeit bei Pause (Sek.)"),
        help_text=_("Gespeicherte Restzeit während STATUS_PAUSED."),
    )
    timestamp_end = models.DateTimeField(null=True, blank=True, verbose_name=_("Tatsächliches Ende"))
    station = models.ForeignKey(
        "LuantiStation",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sessions",
        verbose_name=_("Station"),
    )
    started_by = models.ForeignKey(
        django_settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    wallet_group = models.ForeignKey(
        "api.Group",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="luanti_session_wallets",
        verbose_name=_("Session-Wallet"),
        help_text=_("Optional: überschreibt Account-Wallet nur für diese Session."),
    )
    teleport_to_spawn = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name=_("Zum Welt-Spawn beim Start"),
        help_text=_(
            "Wenn gesetzt: nach Freigabe einmal zum static_spawnpoint teleportieren. "
            "Sonst letzte Spielerposition behalten."
        ),
    )
    allow_fly = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name=_("Flug freigeben"),
        help_text=_(
            "Wenn gesetzt: Flugprivileg in Spiel/Plan/Bau für diese Session. "
            "Zuschauen hat Flug immer; Noclip nur Zuschauen/Server-Op."
        ),
    )
    motion_player_drive = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name=_("Fahrrad-Steuerung"),
        help_text=_(
            "Wenn gesetzt: Vorwärts/Lenken der Figur (zu Fuß) bzw. MQTT-Antrieb "
            "aus der zugewiesenen MCC-Box. Ohne Haken: normale Tastatur/Maus "
            "(Autos im vehicles-Mod: Lenken per Blickrichtung, nicht A/D)."
        ),
    )
    spawn_region = models.ForeignKey(
        "LuantiProtectedRegion",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sessions_spawned_here",
        verbose_name=_("Spawn-Region"),
        help_text=_(
            "Wenn gesetzt: Session startete mit Teleport in diese Region "
            "(statt Welt-Spawn)."
        ),
    )
    world_ticket_count = models.PositiveSmallIntegerField(
        default=0,
        db_default=0,
        verbose_name=_("MCC-Welt-Tickets"),
        help_text=_(
            "Anzahl MCC-Tickets (Meta mcc_ticket), die beim ersten Join "
            "nach Freigabe ins Inventar gelegt werden."
        ),
    )
    world_tickets_granted = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name=_("MCC-Tickets vergeben"),
        help_text=_("True, sobald die Tickets einmal ins Inventar gemergt wurden."),
    )
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-timestamp_start"]
        verbose_name = _("Session-Historie")
        verbose_name_plural = _("Sessions-Historie")

    def __str__(self):
        return f"{self.login_name} ({self.mode}/{self.status})"

    @property
    def is_active(self) -> bool:
        return self.status == self.STATUS_ACTIVE

    @property
    def is_open(self) -> bool:
        return self.status in self.OPEN_STATUSES

    @property
    def is_paused(self) -> bool:
        return self.status == self.STATUS_PAUSED


class LuantiPlayerInventory(models.Model):
    """Per-account inventory payload for play or build mode."""

    account = models.ForeignKey(
        LuantiAccount,
        on_delete=models.CASCADE,
        related_name="inventories",
        verbose_name=_("Account"),
    )
    mode = models.CharField(
        max_length=16,
        choices=[
            (LuantiAccount.MODE_PLAY, _("Spielen")),
            (LuantiAccount.MODE_PLAN, _("Planen")),
            (LuantiAccount.MODE_BUILD, _("Bauen")),
        ],
        verbose_name=_("Modus"),
    )
    payload = models.JSONField(default=list, verbose_name=_("Inventar (JSON)"))
    revision = models.PositiveIntegerField(default=0, verbose_name=_("Revision"))
    updated_at = models.DateTimeField(auto_now=True)
    last_server_id = models.CharField(max_length=64, blank=True)

    class Meta:
        verbose_name = _("Spieler-Inventar")
        verbose_name_plural = _("Spieler-Inventare")
        permissions = [
            (
                "sell_luantiplayerinventory",
                _("Spieler-Inventar verkaufen (Admin)"),
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["account", "mode"],
                name="luanti_inventory_account_mode_unique",
            ),
        ]

    def __str__(self):
        return f"{self.account.login_name}:{self.mode} r{self.revision}"


class LuantiShopCategory(models.Model):
    slug = models.SlugField(max_length=64, unique=True, verbose_name=_("Slug"))
    name = models.CharField(max_length=64, verbose_name=_("Name"))
    sort_order = models.PositiveIntegerField(default=0, verbose_name=_("Sortierung"))
    enabled = models.BooleanField(default=True, verbose_name=_("Aktiv"))

    class Meta:
        ordering = ["sort_order", "slug"]
        verbose_name = _("Shop-Kategorie")
        verbose_name_plural = _("Shop-Kategorien")

    def __str__(self):
        return self.name


class LuantiShopCategoryLabel(models.Model):
    """Localized display name for a shop category tab."""

    category = models.ForeignKey(
        LuantiShopCategory,
        on_delete=models.CASCADE,
        related_name="labels",
        verbose_name=_("Shop-Kategorie"),
    )
    language_code = models.CharField(max_length=16, verbose_name=_("Sprachcode"))
    display_name = models.CharField(max_length=64, verbose_name=_("Anzeigename"))

    class Meta:
        verbose_name = _("Shop-Kategorie-Übersetzung")
        verbose_name_plural = _("Shop-Kategorie-Übersetzungen")
        constraints = [
            models.UniqueConstraint(
                fields=["category", "language_code"],
                name="luanti_shop_category_label_unique",
            ),
        ]
        ordering = ["category", "language_code"]

    def __str__(self):
        return f"{self.language_code}: {self.display_name}"


class LuantiShopItem(models.Model):
    category = models.ForeignKey(
        LuantiShopCategory,
        on_delete=models.CASCADE,
        related_name="items",
        verbose_name=_("Kategorie"),
    )
    item_name = models.CharField(
        max_length=128,
        verbose_name=_("Item-Name"),
        help_text=_("Luanti itemstring, z. B. mcl_core:diamond"),
    )
    display_name = models.CharField(max_length=128, blank=True, verbose_name=_("Anzeigename"))
    buy_price_velos = models.PositiveIntegerField(
        validators=[MinValueValidator(1)],
        verbose_name=_("Kaufpreis (Velos)"),
    )
    stack_size = models.PositiveIntegerField(
        default=1,
        verbose_name=_("Stack-Größe"),
        help_text=_(
            "Max. Stapel im Inventar; Shop-Menge pro Kauf ist höchstens dieser Wert (max. 64)."
        ),
    )
    sort_order = models.PositiveIntegerField(default=0, verbose_name=_("Sortierung"))
    enabled = models.BooleanField(default=True, verbose_name=_("Aktiv"))

    class Meta:
        ordering = ["category", "sort_order", "item_name"]
        verbose_name = _("Shop-Artikel")
        verbose_name_plural = _("Shop-Artikel")
        constraints = [
            models.UniqueConstraint(
                fields=["category", "item_name"],
                name="luanti_shop_item_unique",
            ),
        ]

    def __str__(self):
        label = self.display_name or self.item_name
        return f"{label} ({self.buy_price_velos} Velos)"


class LuantiShopItemLabel(models.Model):
    """Localized display name for a shop item (extensible per language_code)."""

    item = models.ForeignKey(
        LuantiShopItem,
        on_delete=models.CASCADE,
        related_name="labels",
        verbose_name=_("Shop-Artikel"),
    )
    language_code = models.CharField(max_length=16, verbose_name=_("Sprachcode"))
    display_name = models.CharField(max_length=128, verbose_name=_("Anzeigename"))

    class Meta:
        verbose_name = _("Shop-Artikel-Übersetzung")
        verbose_name_plural = _("Shop-Artikel-Übersetzungen")
        constraints = [
            models.UniqueConstraint(
                fields=["item", "language_code"],
                name="luanti_shop_item_label_unique",
            ),
        ]
        ordering = ["item", "language_code"]

    def __str__(self):
        return f"{self.language_code}: {self.display_name}"


class LuantiShopPurchaseCredit(models.Model):
    group = models.ForeignKey(
        "api.Group",
        on_delete=models.CASCADE,
        related_name="luanti_shop_credits",
        verbose_name=_("Gruppe"),
    )
    item_name = models.CharField(max_length=128, verbose_name=_("Item-Name"))
    quantity = models.PositiveIntegerField(default=0, verbose_name=_("Restmenge"))

    class Meta:
        verbose_name = _("Shop-Kaufguthaben")
        verbose_name_plural = _("Shop-Kaufguthaben")
        constraints = [
            models.UniqueConstraint(
                fields=["group", "item_name"],
                name="luanti_shop_credit_unique",
            ),
        ]

    def __str__(self):
        return f"{self.group} {self.item_name}: {self.quantity}"


class LuantiShopTransaction(models.Model):
    SIDE_BUY = "buy"
    SIDE_SELL = "sell"
    SIDE_PLAN_BUY = "plan_buy"
    SIDE_CHOICES = [
        (SIDE_BUY, _("Kauf")),
        (SIDE_SELL, _("Verkauf")),
        (SIDE_PLAN_BUY, _("Plan-Kauf")),
    ]

    client_tx_id = models.CharField(max_length=64, unique=True, verbose_name=_("Client-Tx-ID"))
    side = models.CharField(max_length=8, choices=SIDE_CHOICES)
    login_name = models.CharField(max_length=32, db_index=True)
    group = models.ForeignKey(
        "api.Group",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="luanti_shop_txs",
    )
    item_name = models.CharField(max_length=128)
    quantity = models.PositiveIntegerField(default=1)
    velos_delta = models.IntegerField(verbose_name=_("Velos-Delta"))
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("Shop-Transaktion")
        verbose_name_plural = _("Shop-Transaktionen")


class LuantiVehicleTicketCost(models.Model):
    """Per-entity MCC-Ticket cost to mount (bike / vehicles / carts)."""

    entity_name = models.CharField(
        max_length=128,
        primary_key=True,
        verbose_name=_("Entity-Name"),
        help_text=_("Luanti entitystring, z. B. bike:bike oder vehicles:geep"),
    )
    display_name = models.CharField(
        max_length=128,
        blank=True,
        verbose_name=_("Anzeigename"),
    )
    ticket_cost = models.PositiveSmallIntegerField(
        default=1,
        verbose_name=_("Tickets zum Freischalten"),
        help_text=_("0 = kostenlos (kein Ticket nötig)."),
    )
    enabled = models.BooleanField(
        default=True,
        verbose_name=_("Aktiv"),
        help_text=_("Wenn aus: Mount ohne Ticketverbrauch (wie Kosten 0)."),
    )
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_("Aktualisiert"))

    class Meta:
        ordering = ["entity_name"]
        verbose_name = _("Fahrzeug-Ticketkosten")
        verbose_name_plural = _("Fahrzeug-Ticketkosten")
        permissions = [
            (
                "manage_luanti_vehicle_tickets",
                _("Fahrzeug-Ticketkosten verwalten"),
            ),
        ]

    def __str__(self):
        label = self.display_name or self.entity_name
        return f"{label}: {self.ticket_cost}"

    def effective_cost(self) -> int:
        if not self.enabled:
            return 0
        return max(0, int(self.ticket_cost or 0))


class LuantiRegisteredItem(models.Model):
    """Mineclonia itemstrings reported by mcc_bridge (for shop import / picker)."""

    item_name = models.CharField(
        max_length=128,
        primary_key=True,
        verbose_name=_("Itemstring"),
    )
    description = models.CharField(max_length=256, blank=True, verbose_name=_("Beschreibung"))
    kind = models.CharField(max_length=16, default="item", verbose_name=_("Art"))
    registry_type = models.CharField(
        max_length=16,
        blank=True,
        default="",
        verbose_name=_("Registry-Typ"),
        help_text=_("Luanti def.type (node, craft, tool)."),
    )
    drawtype = models.CharField(max_length=32, blank=True, verbose_name=_("Drawtype"))
    raw_groups = models.JSONField(default=dict, blank=True, verbose_name=_("Dig-Gruppen"))
    diggable = models.BooleanField(
        null=True,
        blank=True,
        verbose_name=_("Diggable (Registry)"),
        help_text=_("Rohwert def.diggable; nur für Nodes."),
    )
    is_placeable = models.BooleanField(
        default=False,
        verbose_name=_("Platzierbar"),
        help_text=_("Node und nicht not_in_creative_inventory (Creative-Placement)."),
    )
    is_diggable = models.BooleanField(
        default=False,
        verbose_name=_("Mit Hand abbaubar"),
        help_text=_("Abgeleitet aus Dig-Gruppen und Spielerhand (:)."),
    )
    inventory_image = models.CharField(max_length=128, blank=True, verbose_name=_("Inventarbild"))
    wield_image = models.CharField(max_length=128, blank=True, verbose_name=_("Wield-Bild"))
    not_in_creative_inventory = models.BooleanField(
        default=False,
        verbose_name=_("Nicht im Kreativ-Inventar"),
    )
    plan_ghost_status = models.CharField(
        max_length=16,
        blank=True,
        default="",
        verbose_name=_("Plan-Hologramm-Status"),
        help_text=_(
            "Vom Luanti-Server: shape = Form-Klon, fallback = Glaswürfel, na = kein Node."
        ),
    )
    plan_ghost_detail = models.CharField(
        max_length=128,
        blank=True,
        default="",
        verbose_name=_("Plan-Hologramm-Detail"),
    )
    plan_ghost_checked_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_("Plan-Hologramm geprüft am"),
    )
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_("Aktualisiert"))

    class Meta:
        ordering = ["item_name"]
        verbose_name = _("Registry")
        verbose_name_plural = _("Registry")

    def __str__(self):
        return self.item_name


class LuantiCityPreset(models.Model):
    """Semantic city/world control steps executed by the Lua bridge."""

    CATEGORY_WORLD = "world"
    CATEGORY_OTHER = "other"
    CATEGORY_CHOICES = [
        (CATEGORY_WORLD, _("Welt & Wetter")),
        (CATEGORY_OTHER, _("Sonstiges")),
    ]

    slug = models.SlugField(max_length=64, unique=True, verbose_name=_("Slug"))
    name = models.CharField(max_length=64, verbose_name=_("Name"))
    category = models.CharField(
        max_length=16,
        choices=CATEGORY_CHOICES,
        default=CATEGORY_WORLD,
        verbose_name=_("Kategorie"),
    )
    description = models.TextField(blank=True, verbose_name=_("Beschreibung"))
    steps = models.JSONField(
        default=list,
        verbose_name=_("Schritte"),
        help_text=_(
            'Semantische Bridge-Commands, z. B. [{"op":"set_time","value":6000}]. '
            "Im Preset-Editor als Zeilen bearbeitbar — nicht im Code verdrahtet."
        ),
    )
    sort_order = models.PositiveIntegerField(default=0, verbose_name=_("Sortierung"))
    enabled = models.BooleanField(default=True, verbose_name=_("Aktiv"))
    is_system = models.BooleanField(
        default=False,
        verbose_name=_("System-Preset"),
        help_text=_("Geschützt: Löschen/Slug nur mit System-Rechten."),
    )
    moderator_can_run = models.BooleanField(
        default=False,
        verbose_name=_("Moderator darf ausführen"),
        help_text=_("Erlaubt Ausführen auch ohne change-Recht (Stadtsteuerung)."),
    )
    requires_confirmation = models.BooleanField(default=True, verbose_name=_("Bestätigung"))
    last_run_at = models.DateTimeField(null=True, blank=True)
    last_run_by = models.ForeignKey(
        django_settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    last_run_success = models.BooleanField(null=True, blank=True)
    last_run_output = models.TextField(blank=True)

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name = _("Stadt-Preset")
        verbose_name_plural = _("Stadt-Presets")
        permissions = [
            ("run_citypreset", _("Stadt-Preset ausführen")),
            ("change_system_citypreset", _("System-Stadt-Preset bearbeiten")),
            ("delete_system_citypreset", _("System-Stadt-Preset löschen")),
        ]

    def __str__(self):
        return self.name

    @property
    def step_count(self) -> int:
        return len(self.steps or [])


class LuantiProtectedRegion(models.Model):
    """Cuboid build-protection zone managed from Admin, enforced by mcc_bridge.

    Master regions may be assigned to a TOP group. Subregions reference a master
    via ``parent`` and must lie inside the master cuboid. Members (LuantiAccounts)
    may dig/place inside protect_build regions while in build mode.
    """

    region_id = models.SlugField(max_length=64, unique=True, verbose_name=_("Region-ID"))
    display_name = models.CharField(max_length=120, blank=True, verbose_name=_("Anzeigename"))
    world = models.CharField(max_length=64, default="world", verbose_name=_("Welt"))
    parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="subregions",
        verbose_name=_("Master-Region"),
        help_text=_("Leer = Master-Region. Gesetzt = Subregion innerhalb der Master-Bounds."),
    )
    assigned_to_group = models.ForeignKey(
        "api.Group",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="luanti_regions",
        verbose_name=_("TOP-Gruppe"),
        help_text=_(
            "Master: Einrichtungs-TOP der Zone. Sub optional: eigene TOP für Plan/Verkauf; "
            "leer = TOP der Master-Region."
        ),
    )
    sort_order = models.PositiveIntegerField(
        default=0,
        verbose_name=_("Sortierung"),
        help_text=_("Reihenfolge in der Liste (Master untereinander, Subs je Master)."),
    )
    min_x = models.IntegerField(verbose_name=_("Min X"))
    min_y = models.IntegerField(default=-64, verbose_name=_("Min Y"))
    min_z = models.IntegerField(verbose_name=_("Min Z"))
    max_x = models.IntegerField(verbose_name=_("Max X"))
    max_y = models.IntegerField(default=320, verbose_name=_("Max Y"))
    max_z = models.IntegerField(verbose_name=_("Max Z"))
    spawn_x = models.IntegerField(
        null=True,
        blank=True,
        verbose_name=_("Spawn X"),
        help_text=_(
            "Optionaler Session-Spawn (Blockkoordinaten). "
            "Y = Block, auf dem gestanden wird (z. B. Gras); "
            "Teleport stellt die Füße darauf. Leer = Cuboid-Mitte."
        ),
    )
    spawn_y = models.IntegerField(null=True, blank=True, verbose_name=_("Spawn Y"))
    spawn_z = models.IntegerField(null=True, blank=True, verbose_name=_("Spawn Z"))
    protect_build = models.BooleanField(
        default=True,
        verbose_name=_("Bauen schützen"),
        help_text=_(
            "Wenn aktiv: im Build-Modus dürfen nur Members in diesem Cuboid bauen. "
            "Aus = Passthrough (kein eigener Bau-Schutz)."
        ),
    )
    members = models.ManyToManyField(
        "LuantiAccount",
        blank=True,
        related_name="protected_regions",
        verbose_name=_("Mitglieder (Accounts)"),
        help_text=_("Accounts, die im Build-Modus in dieser Region bauen dürfen."),
    )
    plan_funding_include_master_top = models.BooleanField(
        default=True,
        verbose_name=_("TOP der Master-Region für Plan-Velos"),
        help_text=_(
            "Spendable Velos der Master-TOP-Gruppe fließen in den Umwandlungs-Pool dieser Zone."
        ),
    )
    plan_live_convert_active = models.BooleanField(
        default=False,
        verbose_name=_("Live-Umwandlung aktiv"),
        help_text=_(
            "Server wandelt Hologramme fortlaufend um, sobald Plan-Pool-Velos "
            "(z. B. durch Radfahren) verfügbar sind — ohne /mccplan autoconvert ingame."
        ),
    )
    plan_live_convert_started_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_("Live-Umwandlung gestartet am"),
    )
    plan_live_convert_started_by = models.ForeignKey(
        django_settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("Live-Umwandlung gestartet von"),
    )
    notes = models.CharField(max_length=255, blank=True, verbose_name=_("Notiz"))
    enabled = models.BooleanField(
        default=True,
        verbose_name=_("Im Spiel wirksam"),
        help_text=_(
            "An: Region wird an Luanti übertragen (Bauschutz, Markierung, Plan, Spawn-Auswahl). "
            "Aus: nur in dieser Admin-Liste — nicht im Spiel."
        ),
    )
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        django_settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("Geändert von"),
    )

    class Meta:
        ordering = ["sort_order", "region_id"]
        verbose_name = _("Geschützte Region")
        verbose_name_plural = _("Geschützte Regionen")
        permissions = [
            ("manage_luanti_regions", _("Geschützte Regionen verwalten")),
        ]

    def __str__(self):
        label = (self.display_name or "").strip() or self.region_id
        return f"{label} ({self.region_id})"

    @property
    def is_master(self) -> bool:
        return self.parent_id is None

    def effective_top_group(self):
        if self.assigned_to_group_id:
            return self.assigned_to_group
        if self.parent_id:
            parent = self.parent
            if parent is not None:
                return parent.assigned_to_group
        return None

    def normalized_bounds(self) -> tuple[int, int, int, int, int, int]:
        return (
            min(self.min_x, self.max_x),
            min(self.min_y, self.max_y),
            min(self.min_z, self.max_z),
            max(self.min_x, self.max_x),
            max(self.min_y, self.max_y),
            max(self.min_z, self.max_z),
        )

    @property
    def has_custom_spawn(self) -> bool:
        return (
            self.spawn_x is not None
            and self.spawn_y is not None
            and self.spawn_z is not None
        )

    def contains_point(self, x: int, y: int, z: int) -> bool:
        return self.contains_bounds(x, y, z, x, y, z)

    def overlaps_bounds(
        self,
        min_x: int,
        min_y: int,
        min_z: int,
        max_x: int,
        max_y: int,
        max_z: int,
    ) -> bool:
        a_min_x, a_min_y, a_min_z, a_max_x, a_max_y, a_max_z = self.normalized_bounds()
        b_min_x, b_min_y, b_min_z = min(min_x, max_x), min(min_y, max_y), min(min_z, max_z)
        b_max_x, b_max_y, b_max_z = max(min_x, max_x), max(min_y, max_y), max(min_z, max_z)
        return (
            a_min_x < b_max_x
            and a_max_x > b_min_x
            and a_min_y < b_max_y
            and a_max_y > b_min_y
            and a_min_z < b_max_z
            and a_max_z > b_min_z
        )

    def find_overlapping_peer(self):
        qs = (
            type(self)
            .objects.filter(world=self.world, parent_id=self.parent_id)
            .only("region_id", "min_x", "min_y", "min_z", "max_x", "max_y", "max_z")
        )
        if self.pk:
            qs = qs.exclude(pk=self.pk)
        bounds = self.normalized_bounds()
        for other in qs:
            if other.overlaps_bounds(*bounds):
                return other
        return None

    def contains_bounds(
        self,
        min_x: int,
        min_y: int,
        min_z: int,
        max_x: int,
        max_y: int,
        max_z: int,
    ) -> bool:
        a_min_x, a_min_y, a_min_z, a_max_x, a_max_y, a_max_z = self.normalized_bounds()
        b_min_x, b_min_y, b_min_z = min(min_x, max_x), min(min_y, max_y), min(min_z, max_z)
        b_max_x, b_max_y, b_max_z = max(min_x, max_x), max(min_y, max_y), max(min_z, max_z)
        return (
            b_min_x >= a_min_x
            and b_min_y >= a_min_y
            and b_min_z >= a_min_z
            and b_max_x <= a_max_x
            and b_max_y <= a_max_y
            and b_max_z <= a_max_z
        )

    def clean(self):
        from django.core.exceptions import ValidationError

        errors: dict[str, str] = {}

        if self.parent_id:
            parent = self.parent
            if parent is None:
                errors["parent"] = _("Master-Region nicht gefunden.")
            else:
                if parent.parent_id is not None:
                    errors["parent"] = _(
                        "Subregionen dürfen nur einer Master-Region (ohne Parent) "
                        "untergeordnet sein."
                    )
                if self.pk and parent.pk == self.pk:
                    errors["parent"] = _("Eine Region kann nicht ihr eigener Parent sein.")
                if parent.world and self.world and parent.world != self.world:
                    errors["world"] = _(
                        "Subregion muss in derselben Welt wie die Master-Region liegen."
                    )
                if not parent.contains_bounds(*self.normalized_bounds()):
                    errors["min_x"] = _(
                        "Subregion muss vollständig innerhalb der Master-Region liegen."
                    )
        if self.assigned_to_group_id:
            group = self.assigned_to_group
            if group is not None and group.parent_id is not None:
                errors["assigned_to_group"] = _(
                    "Nur TOP-Gruppen (ohne übergeordnete Gruppe) dürfen zugewiesen werden."
                )

        if self.pk and not self.parent_id:
            for sub in type(self).objects.filter(parent_id=self.pk).only(
                "min_x", "min_y", "min_z", "max_x", "max_y", "max_z", "region_id"
            ):
                if not self.contains_bounds(*sub.normalized_bounds()):
                    errors["min_x"] = _(
                        "Master-Bounds würden Subregion „%(id)s“ ausschließen."
                    ) % {"id": sub.region_id}
                    break

        spawn_vals = (self.spawn_x, self.spawn_y, self.spawn_z)
        if any(v is not None for v in spawn_vals) and any(v is None for v in spawn_vals):
            errors["spawn_x"] = _(
                "Spawn-Punkt: X, Y und Z müssen zusammen gesetzt werden (oder alle leer)."
            )
        elif self.has_custom_spawn:
            if not self.contains_point(self.spawn_x, self.spawn_y, self.spawn_z):
                errors["spawn_x"] = _(
                    "Spawn-Punkt muss innerhalb der Regions-Bounds liegen."
                )

        peer = self.find_overlapping_peer()
        if peer is not None:
            if self.parent_id:
                errors["min_x"] = _(
                    "Subregion überlappt mit Geschwister-Region „%(id)s“."
                ) % {"id": peer.region_id}
            else:
                errors["min_x"] = _(
                    "Master-Region überlappt mit anderer Master-Region „%(id)s“."
                ) % {"id": peer.region_id}

        if errors:
            raise ValidationError(errors)


class LuantiRegionPlanFunding(models.Model):
    """Ordered Group wallet entry for hologram materialization in a region."""

    region = models.ForeignKey(
        LuantiProtectedRegion,
        on_delete=models.CASCADE,
        related_name="plan_funding_links",
        verbose_name=_("Region"),
    )
    group = models.ForeignKey(
        "api.Group",
        on_delete=models.CASCADE,
        related_name="luanti_plan_funding_regions",
        verbose_name=_("Gruppe"),
    )
    sort_order = models.PositiveIntegerField(default=0, verbose_name=_("Sortierung"))

    class Meta:
        ordering = ["sort_order", "group_id"]
        verbose_name = _("Plan-Velos Gruppe")
        verbose_name_plural = _("Plan-Velos Gruppen")
        constraints = [
            models.UniqueConstraint(
                fields=["region", "group"],
                name="luanti_region_plan_funding_unique",
            ),
        ]

    def __str__(self):
        return f"{self.region_id} ← {self.group_id}"


class LuantiPlanBlock(models.Model):
    STATUS_PLANNED = "planned"
    STATUS_MATERIALIZED = "materialized"
    STATUS_CHOICES = [
        (STATUS_PLANNED, _("Geplant")),
        (STATUS_MATERIALIZED, _("Umgewandelt")),
    ]

    region = models.ForeignKey(
        LuantiProtectedRegion,
        on_delete=models.CASCADE,
        related_name="plan_blocks",
        verbose_name=_("Region"),
    )
    world = models.CharField(max_length=64, default="world", verbose_name=_("Welt"))
    x = models.IntegerField(verbose_name=_("X"))
    y = models.IntegerField(verbose_name=_("Y"))
    z = models.IntegerField(verbose_name=_("Z"))
    shop_item_id = models.PositiveIntegerField(null=True, blank=True, verbose_name=_("Shop-Artikel-ID"))
    target_name = models.CharField(max_length=128, verbose_name=_("Ziel-Item"))
    buy_price_velos = models.PositiveIntegerField(verbose_name=_("Umwandlungspreis (Velos)"))
    param2 = models.PositiveSmallIntegerField(default=0, verbose_name=_("Param2"))
    placed_by = models.CharField(max_length=32, blank=True, verbose_name=_("Platziert von"))
    purchase_credit_granted = models.BooleanField(
        default=False,
        verbose_name=_("Kaufguthaben nach Umwandlung gebucht"),
    )
    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_PLANNED,
        db_index=True,
        verbose_name=_("Status"),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Plan-Block")
        verbose_name_plural = _("Plan-Blöcke")
        constraints = [
            models.UniqueConstraint(
                fields=["world", "x", "y", "z"],
                name="luanti_plan_block_pos_unique",
            ),
        ]
        indexes = [
            models.Index(fields=["region", "status"]),
        ]

    def __str__(self):
        return f"{self.target_name} @ {self.x},{self.y},{self.z} ({self.status})"


class LuantiPlanMaterializeTransaction(models.Model):
    client_tx_id = models.CharField(max_length=64, unique=True, verbose_name=_("Client-Tx-ID"))
    region = models.ForeignKey(
        LuantiProtectedRegion,
        on_delete=models.CASCADE,
        related_name="plan_materialize_txs",
        verbose_name=_("Region"),
    )
    group = models.ForeignKey(
        "api.Group",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="luanti_plan_materialize_txs",
        verbose_name=_("Abbuchungs-Gruppe (primär)"),
        help_text=_(
            "Primär belastete Gruppe bei der Velo-Abbuchung (nicht zwingend Verkaufsguthaben)."
        ),
    )
    credit_group = models.ForeignKey(
        "api.Group",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="luanti_plan_materialize_credit_txs",
        verbose_name=_("Verkaufsguthaben-Gruppe"),
        help_text=_(
            "Gruppe, die Kaufguthaben für Verkauf nach Umwandlung erhielt (Actor oder Regional-TOP)."
        ),
    )
    world = models.CharField(max_length=64, default="world")
    x = models.IntegerField()
    y = models.IntegerField()
    z = models.IntegerField()
    velos_delta = models.IntegerField(verbose_name=_("Velos-Delta"))
    login_name = models.CharField(max_length=32, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("Plan-Umwandlungs-Transaktion")
        verbose_name_plural = _("Plan-Umwandlungs-Transaktionen")


class LuantiArenaMotionSettings(models.Model):
    """Singleton arena motion settings."""

    SIM_MODE_SIM = "sim"
    SIM_MODE_LIVE = "live"
    SIM_MODE_CHOICES = [
        ("", _("Aus")),
        (SIM_MODE_SIM, _("Simulation (MQTT-Teststrom)")),
        (SIM_MODE_LIVE, _("API-Live (MQTT/ESP)")),
    ]

    RACE_MODE_LAPS = "laps"
    RACE_MODE_VELOS = "velos"
    RACE_MODE_DUAL = "dual"
    RACE_MODE_CHOICES = [
        (RACE_MODE_LAPS, _("Rundenrennen")),
        (RACE_MODE_VELOS, _("Velo-Rennen")),
        (RACE_MODE_DUAL, _("Doppel-Sieg")),
    ]
    CART_LABEL_NAME_ONLY = "name_only"
    CART_LABEL_FULL = "full"
    CART_LABEL_CHOICES = [
        (CART_LABEL_NAME_ONLY, _("Nur Radlername")),
        (CART_LABEL_FULL, _("Debug: Name + Werte")),
    ]

    enabled = models.BooleanField(default=False, verbose_name=_("Arena aktiv"))
    default_speed = models.FloatField(default=3.0, verbose_name=_("Standardgeschwindigkeit"))
    sim_active = models.BooleanField(
        default=False,
        verbose_name=_("Sim/Live-Lauf aktiv"),
    )
    sim_mode = models.CharField(
        max_length=16,
        choices=SIM_MODE_CHOICES,
        blank=True,
        default="",
        verbose_name=_("Sim-Modus"),
    )
    sim_last_error = models.CharField(max_length=500, blank=True, default="")
    race_mode = models.CharField(
        max_length=16,
        choices=RACE_MODE_CHOICES,
        default=RACE_MODE_DUAL,
        verbose_name=_("Rennmodus"),
    )
    target_laps = models.PositiveIntegerField(default=5, verbose_name=_("Ziel-Runden"))
    time_limit_seconds = models.PositiveIntegerField(
        default=300,
        verbose_name=_("Zeitlimit (Sekunden)"),
        help_text=_("Für Velo-Rennen; UI zeigt Minuten."),
    )
    continue_after_finish = models.BooleanField(
        default=False,
        verbose_name=_("Nach Ziel weiterfahren"),
    )
    end_device_sessions_on_race_start = models.BooleanField(
        default=True,
        verbose_name=_("Geräte-Sessions bei Race-Start beenden"),
        help_text=_("Session-km/Velos auf 0 setzen (wie MCC-Spielstart)."),
    )
    cart_label_mode = models.CharField(
        max_length=16,
        choices=CART_LABEL_CHOICES,
        default=CART_LABEL_NAME_ONLY,
        verbose_name=_("Lore-Beschriftung"),
    )
    rider_hud_enabled = models.BooleanField(
        default=True,
        verbose_name=_("Rider-HUD aktiv"),
        help_text=_("Große Live-Werte (Velos/km/Speed) für zugewiesene Spieler."),
    )
    spectator_board_enabled = models.BooleanField(
        default=True,
        verbose_name=_("Zuschauer-Board aktiv"),
        help_text=_("Gesamtübersicht für Session-Modus Zuschauen (Beamer/Smartboard)."),
    )
    lap_cooldown_seconds = models.FloatField(
        default=3.0,
        verbose_name=_("Lap-Cooldown (s)"),
        help_text=_("Mindestabstand zwischen zwei Finish-Triggern derselben Spur."),
    )
    # Cuboid used by RESET / clear_carts (all carts:cart inside). Empty = lane sweep fallback.
    clear_min_x = models.IntegerField(
        null=True,
        blank=True,
        verbose_name=_("Arena Min X"),
        help_text=_("Cuboid zum Abräumen aller Loren (RESET). Alle sechs Werte setzen."),
    )
    clear_min_y = models.IntegerField(
        null=True,
        blank=True,
        default=-2,
        verbose_name=_("Arena Min Y"),
    )
    clear_min_z = models.IntegerField(
        null=True,
        blank=True,
        verbose_name=_("Arena Min Z"),
    )
    clear_max_x = models.IntegerField(
        null=True,
        blank=True,
        verbose_name=_("Arena Max X"),
    )
    clear_max_y = models.IntegerField(
        null=True,
        blank=True,
        default=20,
        verbose_name=_("Arena Max Y"),
    )
    clear_max_z = models.IntegerField(
        null=True,
        blank=True,
        verbose_name=_("Arena Max Z"),
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Arena-Einstellungen")
        verbose_name_plural = _("Arena-Einstellungen")

    @classmethod
    def get_solo(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def clear_aabb(self) -> tuple[int, int, int, int, int, int] | None:
        """Normalized clear cuboid, or None if X/Z bounds are unset."""
        # Require horizontal footprint; Y may use defaults once X/Z are set.
        if (
            self.clear_min_x is None
            or self.clear_min_z is None
            or self.clear_max_x is None
            or self.clear_max_z is None
        ):
            return None
        min_y = self.clear_min_y if self.clear_min_y is not None else -2
        max_y = self.clear_max_y if self.clear_max_y is not None else 20
        return (
            min(int(self.clear_min_x), int(self.clear_max_x)),
            min(int(min_y), int(max_y)),
            min(int(self.clear_min_z), int(self.clear_max_z)),
            max(int(self.clear_min_x), int(self.clear_max_x)),
            max(int(min_y), int(max_y)),
            max(int(self.clear_min_z), int(self.clear_max_z)),
        )

    def __str__(self):
        return "Luanti Arena Settings"


class LuantiArenaLane(models.Model):
    name = models.CharField(max_length=64, unique=True, verbose_name=_("Name"))
    sort_order = models.PositiveIntegerField(default=0)
    start_x = models.FloatField(default=0)
    start_y = models.FloatField(default=3)
    start_z = models.FloatField(default=0)
    direction_x = models.FloatField(default=1)
    direction_y = models.FloatField(default=0)
    direction_z = models.FloatField(default=0)
    # Finish band for lap detection (Lua). Leave empty until measured in-world.
    finish_x_min = models.FloatField(
        null=True,
        blank=True,
        verbose_name=_("Ziel X min"),
    )
    finish_x_max = models.FloatField(
        null=True,
        blank=True,
        verbose_name=_("Ziel X max"),
    )
    finish_z_trigger = models.FloatField(
        null=True,
        blank=True,
        verbose_name=_("Ziel Z-Trigger"),
        help_text=_("Kreuzung der Z-Linie innerhalb des X-Bands zählt als Runde."),
    )
    finish_z_min = models.FloatField(
        null=True,
        blank=True,
        verbose_name=_("Ziel Z min"),
        help_text=_("Optional: Z-Band statt Einzel-Trigger (für anders ausgerichtete Strecken)."),
    )
    finish_z_max = models.FloatField(
        null=True,
        blank=True,
        verbose_name=_("Ziel Z max"),
    )
    enabled = models.BooleanField(default=True)
    assigned_account = models.ForeignKey(
        LuantiAccount,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="arena_lanes",
    )
    preferred_stations = models.ManyToManyField(
        "iot.Device",
        blank=True,
        related_name="luanti_preferred_arena_lanes",
        verbose_name=_("Bevorzugte Stationen"),
        help_text=_(
            "IoT-Geräte, die bei „Aktive erkennen“ bevorzugt dieser Spur "
            "zugeordnet werden. Leer = beliebige freie Session."
        ),
    )

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name = _("Arena-Spur")
        verbose_name_plural = _("Arena-Spuren")

    def __str__(self):
        return self.name


class LuantiArenaAssignment(models.Model):
    """One roster row per arena lane (cyclist + IoT device for motion)."""

    lane = models.OneToOneField(
        LuantiArenaLane,
        on_delete=models.CASCADE,
        related_name="assignment",
        verbose_name=_("Spur"),
    )
    cyclist_user_id = models.CharField(
        max_length=128,
        blank=True,
        default="",
        verbose_name=_("Radler (user_id)"),
    )
    device = models.ForeignKey(
        "iot.Device",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="luanti_arena_assignments",
        verbose_name=_("IoT-Gerät"),
    )
    luanti_account = models.ForeignKey(
        LuantiAccount,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="arena_assignments",
        verbose_name=_("Luanti-Account"),
    )
    sim_rate_mps = models.FloatField(
        default=2.0,
        verbose_name=_("Sim-Rate (m/s)"),
    )
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        django_settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        verbose_name = _("Arena-Zuweisung")
        verbose_name_plural = _("Arena-Zuweisungen")

    def __str__(self) -> str:
        return f"{self.lane.name}: {self.cyclist_user_id or '—'}"


class LuantiWaitingPlayer(models.Model):
    """Online player waiting for admin session freigabe (reported by mcc_bridge)."""

    login_name = models.CharField(
        max_length=32,
        unique=True,
        db_index=True,
        verbose_name=_("Login-Name"),
    )
    account = models.ForeignKey(
        LuantiAccount,
        on_delete=models.CASCADE,
        related_name="waiting_entries",
        verbose_name=_("Account"),
    )
    server_id = models.CharField(max_length=64, blank=True, verbose_name=_("Server-ID"))
    first_seen_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Erstmals gesehen"))
    last_seen_at = models.DateTimeField(auto_now=True, verbose_name=_("Zuletzt gesehen"))

    class Meta:
        ordering = ["-last_seen_at"]
        verbose_name = _("Wartender Spieler")
        verbose_name_plural = _("Wartende Spieler")

    def __str__(self):
        return self.login_name


class LuantiStation(models.Model):
    """Linux game PC managed from Django (desired config + heartbeat)."""

    name = models.CharField(max_length=64, unique=True, verbose_name=_("Name"))
    hostname = models.CharField(max_length=120, blank=True, verbose_name=_("Hostname"))
    location = models.CharField(max_length=120, blank=True, verbose_name=_("Standort"))
    is_active = models.BooleanField(default=True, db_index=True, verbose_name=_("Aktiv"))
    api_key = models.CharField(
        max_length=64,
        unique=True,
        blank=True,
        verbose_name=_("API-Key"),
        help_text=_("Wird beim Speichern erzeugt, wenn leer."),
    )
    default_account = models.ForeignKey(
        LuantiAccount,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="default_for_stations",
        verbose_name=_("Standard-Account"),
    )
    desired_config = models.JSONField(
        default=dict,
        blank=True,
        verbose_name=_("Desired Config"),
        help_text=_("Launcher/Server-Einstellungen für den Station-Agent."),
    )
    reported_config = models.JSONField(default=dict, blank=True, verbose_name=_("Gemeldete Config"))
    last_seen_at = models.DateTimeField(null=True, blank=True, verbose_name=_("Zuletzt gesehen"))
    last_error = models.TextField(blank=True, verbose_name=_("Letzter Fehler"))
    sort_order = models.PositiveIntegerField(default=0)
    note = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name = _("Spiel-PC (Mgmt)")
        verbose_name_plural = _("Spiel-PCs (Mgmt)")

    def __str__(self):
        return self.name

    def ensure_api_key(self) -> str:
        if not self.api_key:
            self.api_key = secrets.token_urlsafe(24)
        return self.api_key

    def save(self, *args, **kwargs):
        self.ensure_api_key()
        super().save(*args, **kwargs)


class LuantiPlayerPosReply(models.Model):
    """Short-lived bridge reply for Admin capture_pos (shared across Gunicorn workers)."""

    request_id = models.CharField(max_length=64, primary_key=True)
    x = models.IntegerField()
    y = models.IntegerField()
    z = models.IntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Spielerpositions-Antwort")
        verbose_name_plural = _("Spielerpositions-Antworten")

    def __str__(self):
        return f"{self.request_id} ({self.x},{self.y},{self.z})"


class LuantiGameMod(models.Model):
    """Installed or tracked mod under games/mycyclingcity/mods (inventory + ContentDB metadata)."""

    class Source(models.TextChoices):
        CONTENTDB = "contentdb", _("ContentDB")
        MANIFEST = "manifest", _("Manifest")
        MTG_BUNDLE = "mtg_bundle", _("Minetest Game")
        GIT_BUNDLE = "git_bundle", _("Git-Bundle")
        MCC_DEPLOY = "mcc_deploy", _("MCC Deploy")
        MCC_OVERLAY = "mcc_overlay", _("MCC Locale-Overlay")
        UNKNOWN = "unknown", _("Unbekannt")

    technical_name = models.CharField(max_length=80, unique=True, db_index=True)
    title = models.CharField(max_length=200, blank=True)
    short_description = models.TextField(blank=True)
    source = models.CharField(
        max_length=32,
        choices=Source.choices,
        default=Source.UNKNOWN,
    )
    contentdb_author = models.CharField(max_length=80, blank=True)
    contentdb_name = models.CharField(max_length=80, blank=True)
    contentdb_release = models.PositiveIntegerField(null=True, blank=True)
    pin_commit = models.CharField(max_length=64, blank=True)
    install_path = models.CharField(max_length=512, blank=True)
    installed_at = models.DateTimeField(null=True, blank=True)
    installed_by = models.ForeignKey(
        django_settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="installed_luanti_game_mods",
    )
    enabled_in_world = models.BooleanField(null=True, blank=True)
    update_available = models.BooleanField(default=False)
    latest_release_id = models.PositiveIntegerField(null=True, blank=True)
    last_check_at = models.DateTimeField(null=True, blank=True)
    is_orphaned = models.BooleanField(default=False)
    depends = models.JSONField(default=list, blank=True)
    optional_depends = models.JSONField(default=list, blank=True)
    missing_dependencies = models.JSONField(default=list, blank=True)
    inactive_dependencies = models.JSONField(default=list, blank=True)
    dependencies_satisfied = models.BooleanField(default=True, db_index=True)
    dependency_checked_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["technical_name"]
        verbose_name = _("Spiel-Mod")
        verbose_name_plural = _("Spiel-Mods")
        permissions = [
            ("manage_luanti_game_mods", _("Spiel-Mods verwalten (ContentDB)")),
        ]

    def __str__(self):
        return self.technical_name

    @property
    def contentdb_package_url(self) -> str:
        if not self.contentdb_author or not self.contentdb_name:
            return ""
        from django.conf import settings

        base = getattr(settings, "MCC_CONTENTDB_BASE_URL", "https://content.luanti.org").rstrip("/")
        return f"{base}/packages/{self.contentdb_author}/{self.contentdb_name}/"

    @property
    def dependency_status_label(self) -> str:
        if self.dependencies_satisfied:
            return "ok"
        if self.missing_dependencies:
            return "missing"
        if self.inactive_dependencies:
            return "inactive"
        return "ok"


class LuantiGameModInstallLog(models.Model):
    class Action(models.TextChoices):
        INSTALL = "install", _("Install")
        UPDATE_CHECK = "update_check", _("Update-Prüfung")
        SYNC = "sync", _("Inventar-Sync")
        RESTART = "restart", _("Server-Neustart")

    created_at = models.DateTimeField(auto_now_add=True)
    user = models.ForeignKey(
        django_settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    action = models.CharField(max_length=32, choices=Action.choices)
    technical_name = models.CharField(max_length=80, blank=True)
    contentdb_author = models.CharField(max_length=80, blank=True)
    contentdb_name = models.CharField(max_length=80, blank=True)
    contentdb_release = models.PositiveIntegerField(null=True, blank=True)
    success = models.BooleanField(default=True)
    message = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("Spiel-Mod Install-Log")
        verbose_name_plural = _("Spiel-Mod Install-Logs")

    def __str__(self):
        return f"{self.action} {self.technical_name or '-'} @ {self.created_at}"
