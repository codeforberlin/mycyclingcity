# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.contrib import admin, messages
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.admin.widgets import RelatedFieldWidgetWrapper
from django.http import HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _

from luanti.services.shop_place_dig import (
    dig_tool_label_for_registry,
    groups_summary_for_admin,
    place_dig_bool_html,
    place_dig_hint_for_item_name,
)
from luanti.services.shop_plan_ghost import (
    plan_ghost_hint_for_item_name,
    plan_ghost_hint_html,
)
from luanti.services.shop import bulk_set_shop_buy_price_velos
from luanti.services.shop_icon import registry_item_map

from luanti.models import (
    LuantiAccount,
    LuantiArenaLane,
    LuantiArenaMotionSettings,
    LuantiBridgeConnection,
    LuantiCityPreset,
    LuantiGameMod,
    LuantiIntegrationConfig,
    LuantiPendingCommand,
    LuantiPlayerInventory,
    LuantiProtectedRegion,
    LuantiRegisteredItem,
    LuantiSession,
    LuantiShopCategory,
    LuantiShopCategoryLabel,
    LuantiShopItem,
    LuantiShopItemLabel,
    LuantiPlanMaterializeTransaction,
    LuantiShopTransaction,
    LuantiStation,
    LuantiVehicleTicketCost,
    LuantiWaitingPlayer,
)
from luanti.services.permissions import (
    user_can_manage_luanti_game_mods,
    user_can_manage_luanti_vehicle_tickets,
)
from luanti.services.vehicle_ticket_costs import push_vehicle_ticket_costs_to_luanti
from luanti.services.inventory_admin import (
    format_inventory_table_html,
    inventory_item_count,
)
from luanti.services.session_control import clear_account_inventory
from api.models import Group


@admin.register(LuantiIntegrationConfig)
class LuantiIntegrationConfigAdmin(admin.ModelAdmin):
    list_display = (
        "pk",
        "default_session_minutes",
        "session_end_warning_seconds",
        "world_ticket_enabled",
        "world_ticket_velos",
        "world_ticket_max",
        "updated_at",
    )
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "session_active_hint",
                    "default_session_minutes",
                    "session_add_minutes",
                    "session_min_minutes",
                    "session_max_minutes",
                    "session_end_warning_seconds",
                    "region_outline_enabled",
                    "region_outline_enter_hint",
                    "region_outline_view_distance",
                    "websocket_listener_enabled",
                ),
            },
        ),
        (
            _("MCC-Welt-Tickets"),
            {
                "fields": (
                    "world_ticket_enabled",
                    "world_ticket_velos",
                    "world_ticket_max",
                ),
                "description": _(
                    "Ticket-Items (Meta mcc_ticket) beim Session-Start. "
                    "Bei auflösbarer Session-/Account-Wallet: Anzahl × Ticketpreis vom Guthaben."
                ),
            },
        ),
    )

    def has_add_permission(self, request):
        return not LuantiIntegrationConfig.objects.exists()


@admin.register(LuantiBridgeConnection)
class LuantiBridgeConnectionAdmin(admin.ModelAdmin):
    list_display = ("server_id", "is_connected", "connected_at", "last_seen_at")
    readonly_fields = ("server_id", "is_connected", "connected_at", "last_seen_at")


@admin.register(LuantiPendingCommand)
class LuantiPendingCommandAdmin(admin.ModelAdmin):
    list_display = ("id", "server_id", "created_at", "delivered_at")
    readonly_fields = ("server_id", "payload", "created_at", "delivered_at")
    list_filter = ("delivered_at",)


@admin.register(LuantiAccount)
class LuantiAccountAdmin(admin.ModelAdmin):
    list_display = (
        "login_name",
        "id_tag",
        "password_display",
        "password_provisioned",
        "is_active",
        "default_mode",
        "assigned_to_group_link",
        "active_wallet_link",
        "wallet_mode",
        "sort_order",
    )
    list_filter = ("is_active", "default_mode", "wallet_mode", "password_provisioned")
    search_fields = ("login_name", "id_tag", "display_name")
    readonly_fields = ("password_last_set_at", "created_at", "updated_at")
    autocomplete_fields = ("assigned_to_group", "active_wallet")

    class Media:
        css = {"all": ("admin/css/group_admin.css",)}
        js = ("admin/js/cyclist_group_link.js",)

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        group_url_pattern = reverse("admin:api_group_change", args=[0]).replace(
            "/0/", "/{id}/"
        )
        link_label = str(_("TOP-Gruppe öffnen →"))
        for field_name, link_id in (
            ("assigned_to_group", "luanti-account-home-group-link"),
            ("active_wallet", "luanti-account-wallet-link"),
        ):
            if field_name not in form.base_fields:
                continue
            widget = form.base_fields[field_name].widget
            widget.attrs["data-mcc-group-url-pattern"] = group_url_pattern
            widget.attrs["data-mcc-group-link-label"] = link_label
            widget.attrs["data-mcc-nav-link-id"] = link_id
        return form

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "active_wallet":
            kwargs["required"] = False
            kwargs["empty_label"] = _("—")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def formfield_for_choice_field(self, db_field, request, **kwargs):
        if db_field.name == "default_mode":
            kwargs["choices"] = LuantiAccount.MODE_CHOICES
        return super().formfield_for_choice_field(db_field, request, **kwargs)

    @admin.display(description=_("Heimat-Gruppe"), ordering="assigned_to_group__name")
    def assigned_to_group_link(self, obj):
        group = obj.assigned_to_group
        if not group:
            return "—"
        url = reverse("admin:api_group_change", args=[group.pk])
        return format_html(
            '<a href="{}" class="cyclist-group-admin-link" target="_blank" '
            'rel="noopener noreferrer">{}</a>',
            url,
            group.name,
        )

    @admin.display(description=_("Aktives Wallet"), ordering="active_wallet__name")
    def active_wallet_link(self, obj):
        group = obj.active_wallet
        if not group:
            return "—"
        url = reverse("admin:api_group_change", args=[group.pk])
        return format_html(
            '<a href="{}" class="cyclist-group-admin-link" target="_blank" '
            'rel="noopener noreferrer">{}</a>',
            url,
            group.name,
        )

    @admin.display(description=_("Login-Passwort"))
    def password_display(self, obj):
        return "********" if obj.login_password else "—"

    def get_exclude(self, request, obj=None):
        if not request.user.is_superuser:
            return ["login_password"]
        return super().get_exclude(request, obj)


@admin.register(LuantiSession)
class LuantiSessionAdmin(admin.ModelAdmin):
    list_display = ("login_name", "mode", "status", "source", "timestamp_start", "ends_at")
    list_filter = ("status", "mode", "source")
    search_fields = ("login_name",)

    def formfield_for_choice_field(self, db_field, request, **kwargs):
        if db_field.name == "mode":
            kwargs["choices"] = LuantiAccount.MODE_CHOICES
        return super().formfield_for_choice_field(db_field, request, **kwargs)


@admin.register(LuantiPlayerInventory)
class LuantiPlayerInventoryAdmin(admin.ModelAdmin):
    list_display = (
        "account_admin_link",
        "mode",
        "item_count",
        "revision",
        "updated_at",
    )
    list_display_links = ("mode",)
    list_filter = ("mode",)
    actions = ("action_clear_inventory",)
    search_fields = ("account__login_name",)
    readonly_fields = (
        "account",
        "mode",
        "revision",
        "updated_at",
        "last_server_id",
        "items_table",
        "payload",
        "editor_link",
    )
    fields = readonly_fields

    def formfield_for_choice_field(self, db_field, request, **kwargs):
        if db_field.name == "mode":
            kwargs["choices"] = LuantiPlayerInventory._meta.get_field("mode").choices
        return super().formfield_for_choice_field(db_field, request, **kwargs)

    class Media:
        css = {"all": ("admin/css/group_admin.css",)}
        js = ("admin/js/cyclist_group_link.js",)

    def get_form(self, request, obj=None, **kwargs):
        from mgmt.admin import _mcc_attach_admin_nav_link

        form = super().get_form(request, obj, **kwargs)
        if "account" in form.base_fields:
            _mcc_attach_admin_nav_link(
                form.base_fields["account"],
                obj.account_id if obj else None,
                label=_("Account öffnen →"),
                link_id="luanti-player-inventory-account-link",
                change_url_name="admin:luanti_account_detail",
            )
        return form

    @admin.display(description=_("Items"), ordering="revision")
    def item_count(self, obj):
        return inventory_item_count(obj.payload)

    @admin.display(description=_("Inventar (Tabelle)"))
    def items_table(self, obj):
        return format_inventory_table_html(obj.payload, account=obj.account)

    @admin.display(description=_("Bearbeiten"))
    def editor_link(self, obj):
        if not obj or not obj.pk:
            return "—"
        url = reverse(
            "admin:luanti_account_inventory_edit",
            args=[obj.account_id, obj.mode],
        )
        return format_html('<a class="button" href="{}">{}</a>', url, _("Tabellen-Editor"))

    @admin.display(description=_("Account"), ordering="account__login_name")
    def account_admin_link(self, obj):
        account = obj.account
        if not account:
            return "—"
        url = reverse("admin:luanti_account_detail", args=[account.pk])
        label = account.display_name or account.login_name
        return format_html(
            '<a href="{}" class="cyclist-group-admin-link" '
            'rel="noopener noreferrer">{}</a>',
            url,
            label,
        )

    def has_add_permission(self, request):
        return False

    @admin.action(description=_("Inventar leeren (DB + online)"))
    def action_clear_inventory(self, request, queryset):
        n = 0
        for inv in queryset.select_related("account"):
            clear_account_inventory(inv)
            n += 1
        self.message_user(
            request,
            _("Inventar geleert: %(n)s Eintrag/Einträge. Revision erhöht; "
              "bei aktiver Session gleicher Modus auch live geleert.")
            % {"n": n},
            messages.SUCCESS,
        )


class LuantiShopItemLabelInline(admin.TabularInline):
    model = LuantiShopItemLabel
    extra = 0
    fields = ("language_code", "display_name")


class LuantiShopCategoryLabelInline(admin.TabularInline):
    model = LuantiShopCategoryLabel
    extra = 0
    fields = ("language_code", "display_name")


@admin.register(LuantiShopCategory)
class LuantiShopCategoryAdmin(admin.ModelAdmin):
    list_display = ("slug", "name", "enabled", "sort_order", "admin_shop_items_count")
    search_fields = ("name", "slug", "labels__display_name")
    inlines = [LuantiShopCategoryLabelInline]
    readonly_fields = ("admin_shop_items_link",)

    def get_fields(self, request, obj=None):
        fields = list(super().get_fields(request, obj))
        if obj is not None and "admin_shop_items_link" not in fields:
            fields.append("admin_shop_items_link")
        return fields

    @admin.display(description=_("Shop-Artikel"))
    def admin_shop_items_count(self, obj: LuantiShopCategory) -> int:
        return obj.items.count()

    @admin.display(description=_("Shop-Artikel"))
    def admin_shop_items_link(self, obj: LuantiShopCategory):
        if not obj or not obj.pk:
            return "—"
        count = obj.items.count()
        url = (
            reverse("admin:luanti_luantishopitem_changelist")
            + f"?category__id__exact={obj.pk}"
        )
        return format_html(
            '<a href="{}">{}</a> — {}',
            url,
            _("%(count)s Artikel in der Shop-Artikel-Liste bearbeiten") % {"count": count},
            _("Filter: diese Kategorie."),
        )


class RegistryPlaceDigListFilter(admin.SimpleListFilter):
    title = _("Registry Platzierung/Abbau")
    parameter_name = "registry_place_dig"

    def lookups(self, request, model_admin):
        return (
            ("not_placeable", _("Nicht platzierbar")),
            ("not_diggable", _("Nicht mit Hand abbaubar")),
            ("missing", _("Nicht in Registry")),
        )

    def queryset(self, request, queryset):
        value = self.value()
        if not value:
            return queryset
        names = list(queryset.values_list("item_name", flat=True).distinct())
        reg_map = registry_item_map(names)
        if value == "missing":
            missing = [n for n in names if n not in reg_map]
            return queryset.filter(item_name__in=missing)
        if value == "not_placeable":
            bad = [n for n in names if (reg := reg_map.get(n)) and not reg.is_placeable]
            return queryset.filter(item_name__in=bad)
        if value == "not_diggable":
            bad = [n for n in names if (reg := reg_map.get(n)) and not reg.is_diggable]
            return queryset.filter(item_name__in=bad)
        return queryset


@admin.register(LuantiShopItem)
class LuantiShopItemAdmin(admin.ModelAdmin):
    list_display = (
        "item_name",
        "display_name",
        "category",
        "buy_price_velos",
        "admin_plan_ghost_column",
        "admin_registry_placeable",
        "admin_registry_diggable",
        "admin_registry_dig_tool",
        "enabled",
        "sort_order",
    )
    list_filter = ("enabled", "category", RegistryPlaceDigListFilter)
    actions = ("action_set_buy_price_velos", "action_move_to_category")
    inlines = [LuantiShopItemLabelInline]
    readonly_fields = ("admin_plan_ghost_readonly", "admin_registry_place_dig_readonly")
    search_fields = (
        "item_name",
        "display_name",
        "labels__display_name",
        "category__name",
        "category__slug",
    )
    search_help_text = _(
        "Suche in allen Shop-Artikeln: Itemstring, Anzeigename oder Kategoriename."
    )
    list_per_page = 50
    show_full_result_count = True
    ordering = ("category__sort_order", "category__name", "sort_order", "item_name")

    class Media:
        css = {"all": ("admin/css/luanti_shop_plan_ghost.css",)}

    def _registry_map_for_objects(self, objects) -> dict:
        names = list({o.item_name for o in objects})
        return registry_item_map(names) if names else {}

    def changelist_view(self, request, extra_context=None):
        self._plan_ghost_reg_map = {}
        response = super().changelist_view(request, extra_context=extra_context)
        if (
            request.method == "GET"
            and hasattr(response, "context_data")
            and (cl := response.context_data.get("cl")) is not None
        ):
            self._plan_ghost_reg_map = self._registry_map_for_objects(cl.result_list)
        return response

    @admin.display(description=_("Platzierbar"))
    def admin_registry_placeable(self, obj: LuantiShopItem):
        reg_map = getattr(self, "_plan_ghost_reg_map", None) or {}
        if not reg_map:
            reg_map = registry_item_map([obj.item_name])
        hint = place_dig_hint_for_item_name(obj.item_name, reg_map)
        return place_dig_bool_html(
            hint.get("is_placeable"),
            detail=str(hint.get("place_dig_detail") or ""),
        )

    @admin.display(description=_("Abbau-Werkzeug"))
    def admin_registry_dig_tool(self, obj: LuantiShopItem):
        reg_map = getattr(self, "_plan_ghost_reg_map", None) or {}
        if not reg_map:
            reg_map = registry_item_map([obj.item_name])
        hint = place_dig_hint_for_item_name(obj.item_name, reg_map)
        label = str(hint.get("dig_tool_label") or "—")
        detail = str(hint.get("place_dig_detail") or "")
        return format_html('<span title="{}">{}</span>', detail, label)

    @admin.display(description=_("Hand-abbau"))
    def admin_registry_diggable(self, obj: LuantiShopItem):
        reg_map = getattr(self, "_plan_ghost_reg_map", None) or {}
        if not reg_map:
            reg_map = registry_item_map([obj.item_name])
        hint = place_dig_hint_for_item_name(obj.item_name, reg_map)
        return place_dig_bool_html(
            hint.get("is_diggable"),
            detail=str(hint.get("place_dig_detail") or ""),
        )

    @admin.display(description=_("Plan-Hologramm"))
    def admin_plan_ghost_column(self, obj: LuantiShopItem):
        reg_map = getattr(self, "_plan_ghost_reg_map", None) or {}
        if not reg_map:
            reg_map = registry_item_map([obj.item_name])
        hint = plan_ghost_hint_for_item_name(obj.item_name, reg_map)
        return plan_ghost_hint_html(hint)

    @admin.display(description=_("Plan-Hologramm (Registry)"))
    def admin_plan_ghost_readonly(self, obj: LuantiShopItem):
        if not obj or not obj.item_name:
            return "—"
        reg_map = registry_item_map([obj.item_name])
        hint = plan_ghost_hint_for_item_name(obj.item_name, reg_map)
        detail = hint.get("plan_ghost_detail") or ""
        return format_html(
            "{}<br><span class=\"muted\" style=\"font-size:0.85em;\">{}</span>",
            plan_ghost_hint_html(hint),
            detail,
        )

    @admin.display(description=_("Registry: Platzierung/Abbau"))
    def admin_registry_place_dig_readonly(self, obj: LuantiShopItem):
        if not obj or not obj.item_name:
            return "—"
        reg_map = registry_item_map([obj.item_name])
        hint = place_dig_hint_for_item_name(obj.item_name, reg_map)
        detail = hint.get("place_dig_detail") or ""
        groups = hint.get("groups_summary") or ""
        dig_tool = str(hint.get("dig_tool_label") or "—")
        return format_html(
            "{} / {} / <strong>{}</strong><br><span class=\"muted\" style=\"font-size:0.85em;\">{}</span>",
            place_dig_bool_html(hint.get("is_placeable"), detail=str(detail)),
            place_dig_bool_html(hint.get("is_diggable"), detail=str(detail)),
            dig_tool,
            format_html(
                "{}<br>{}",
                detail,
                groups,
            ),
        )

    def get_fields(self, request, obj=None):
        fields = list(super().get_fields(request, obj))
        if "admin_plan_ghost_readonly" not in fields:
            fields.append("admin_plan_ghost_readonly")
        if "admin_registry_place_dig_readonly" not in fields:
            fields.append("admin_registry_place_dig_readonly")
        return fields

    @admin.action(description=_("Kaufpreis (Velos) setzen…"))
    def action_set_buy_price_velos(self, request, queryset):
        """Bulk set buy_price_velos for filtered/selected shop items."""
        changelist_url = reverse("admin:luanti_luantishopitem_changelist")
        if request.POST.get("post") != "yes":
            context = {
                **self.admin_site.each_context(request),
                "title": _("Kaufpreis für Shop-Artikel setzen"),
                "queryset": queryset,
                "selected_count": queryset.count(),
                "action_checkbox_name": ACTION_CHECKBOX_NAME,
                "admin_action_name": self.action_set_buy_price_velos.__name__,
                "select_across": request.POST.get("select_across", "0"),
                "index": request.POST.get("index", "0"),
                "cancel_url": changelist_url,
            }
            return TemplateResponse(
                request,
                "admin/luanti/luantishopitem/set_buy_price_confirmation.html",
                context,
            )

        raw_price = (request.POST.get("buy_price_velos") or "").strip()
        if not raw_price.isdigit():
            self.message_user(
                request,
                _("Ungültiger Kaufpreis — bitte eine ganze Zahl ≥ 1 eingeben."),
                level=messages.ERROR,
            )
            return HttpResponseRedirect(changelist_url)
        price = max(1, int(raw_price))
        updated = bulk_set_shop_buy_price_velos(queryset=queryset, buy_price_velos=price)
        if updated:
            self.message_user(
                request,
                _("%(n)s Artikel auf %(price)s Velos gesetzt.")
                % {"n": updated, "price": price},
                messages.SUCCESS,
            )
        else:
            self.message_user(
                request,
                _("Keine Artikel ausgewählt."),
                level=messages.WARNING,
            )
        return HttpResponseRedirect(changelist_url)

    @admin.action(description=_("In andere Kategorie verschieben…"))
    def action_move_to_category(self, request, queryset):
        """Bulk move shop items to another category (confirmation + unique-safe)."""
        if request.POST.get("post") != "yes":
            n_selected = queryset.count()
            context = {
                **self.admin_site.each_context(request),
                "title": _("Shop-Artikel in andere Kategorie verschieben"),
                "queryset": queryset,
                "selected_count": n_selected,
                "action_checkbox_name": ACTION_CHECKBOX_NAME,
                "admin_action_name": self.action_move_to_category.__name__,
                "select_across": request.POST.get("select_across", "0"),
                "index": request.POST.get("index", "0"),
                "categories": LuantiShopCategory.objects.order_by("sort_order", "slug"),
                "cancel_url": reverse("admin:luanti_luantishopitem_changelist"),
            }
            return TemplateResponse(
                request,
                "admin/luanti/luantishopitem/move_category_confirmation.html",
                context,
            )

        changelist_url = reverse("admin:luanti_luantishopitem_changelist")

        raw_pk = (request.POST.get("target_category_pk") or "").strip()
        if not raw_pk.isdigit():
            self.message_user(
                request,
                _("Ungültige Ziel-Kategorie."),
                level=messages.ERROR,
            )
            return HttpResponseRedirect(changelist_url)

        try:
            target = LuantiShopCategory.objects.get(pk=int(raw_pk))
        except LuantiShopCategory.DoesNotExist:
            self.message_user(
                request,
                _("Ziel-Kategorie existiert nicht."),
                level=messages.ERROR,
            )
            return HttpResponseRedirect(changelist_url)

        moved = 0
        skipped_same = 0
        skipped_conflict = 0
        for item in queryset.select_related("category"):
            if item.category_id == target.pk:
                skipped_same += 1
                continue
            conflict = (
                LuantiShopItem.objects.filter(category=target, item_name=item.item_name)
                .exclude(pk=item.pk)
                .exists()
            )
            if conflict:
                skipped_conflict += 1
                continue
            item.category = target
            item.save(update_fields=["category"])
            moved += 1

        if moved:
            self.message_user(
                request,
                _("%(n)s Artikel nach „%(cat)s“ verschoben.")
                % {"n": moved, "cat": target.name},
                messages.SUCCESS,
            )
        if skipped_same:
            self.message_user(
                request,
                _(
                    "%(n)s Artikel übersprungen (waren bereits in der Ziel-Kategorie)."
                )
                % {"n": skipped_same},
                messages.INFO,
            )
        if skipped_conflict:
            self.message_user(
                request,
                _(
                    "%(n)s Artikel übersprungen: gleicher Itemstring existiert "
                    "bereits in der Ziel-Kategorie (Eindeutigkeit)."
                )
                % {"n": skipped_conflict},
                messages.WARNING,
            )
        if not moved and not skipped_same and not skipped_conflict:
            self.message_user(
                request,
                _("Keine Artikel ausgewählt."),
                level=messages.WARNING,
            )

        return HttpResponseRedirect(changelist_url)


# LuantiShopPurchaseCredit deprecated — refund pool lives on api.Group.refund_pool_velos.


@admin.register(LuantiShopTransaction)
class LuantiShopTransactionAdmin(admin.ModelAdmin):
    """Audit of shop buys/sells. Plan-Kauf must have velos_delta=0; Kauf with a negative
    delta means the client sent planning=false (or omitted it)."""

    list_display = (
        "created_at",
        "login_name",
        "side",
        "item_name",
        "quantity",
        "velos_delta",
        "group",
        "client_tx_id",
    )
    list_filter = ("side",)
    search_fields = ("login_name", "item_name", "client_tx_id")
    date_hierarchy = "created_at"
    readonly_fields = (
        "client_tx_id",
        "side",
        "login_name",
        "group",
        "item_name",
        "quantity",
        "velos_delta",
        "created_at",
    )

    def has_add_permission(self, request):
        return False


@admin.register(LuantiPlanMaterializeTransaction)
class LuantiPlanMaterializeTransactionAdmin(admin.ModelAdmin):
    """Plan-pool Velos debit when holograms convert to real blocks."""

    list_display = (
        "created_at",
        "login_name",
        "region",
        "group",
        "credit_group",
        "velos_delta",
        "world",
        "x",
        "y",
        "z",
        "client_tx_id",
    )
    list_filter = ("region",)
    search_fields = ("login_name", "client_tx_id", "world")
    date_hierarchy = "created_at"
    readonly_fields = (
        "client_tx_id",
        "region",
        "group",
        "credit_group",
        "world",
        "x",
        "y",
        "z",
        "velos_delta",
        "login_name",
        "created_at",
    )

    def has_add_permission(self, request):
        return False


@admin.register(LuantiVehicleTicketCost)
class LuantiVehicleTicketCostAdmin(admin.ModelAdmin):
    list_display = (
        "entity_name",
        "display_name",
        "ticket_cost",
        "enabled",
        "updated_at",
    )
    list_editable = ("ticket_cost", "enabled", "display_name")
    list_filter = ("enabled",)
    search_fields = ("entity_name", "display_name")
    ordering = ("entity_name",)
    actions = ("action_push_to_luanti", "action_seed_defaults")

    def has_module_permission(self, request):
        return user_can_manage_luanti_vehicle_tickets(request.user)

    def has_view_permission(self, request, obj=None):
        return user_can_manage_luanti_vehicle_tickets(request.user)

    def has_change_permission(self, request, obj=None):
        return user_can_manage_luanti_vehicle_tickets(request.user)

    def has_add_permission(self, request):
        return user_can_manage_luanti_vehicle_tickets(request.user)

    def has_delete_permission(self, request, obj=None):
        return user_can_manage_luanti_vehicle_tickets(request.user)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        ok, detail = push_vehicle_ticket_costs_to_luanti()
        if ok:
            messages.info(request, _("Ticketkosten an Luanti gesendet (%(d)s).") % {"d": detail})
        else:
            messages.warning(
                request,
                _("Gespeichert; Luanti-Push: %(d)s") % {"d": detail},
            )

    def changelist_view(self, request, extra_context=None):
        response = super().changelist_view(request, extra_context=extra_context)
        if request.method == "POST" and "_save" in request.POST:
            ok, detail = push_vehicle_ticket_costs_to_luanti()
            if ok:
                messages.info(
                    request,
                    _("Ticketkosten an Luanti gesendet (%(d)s).") % {"d": detail},
                )
            else:
                messages.warning(
                    request,
                    _("Gespeichert; Luanti-Push: %(d)s") % {"d": detail},
                )
        return response

    @admin.action(description=_("An Luanti-Bridge senden"))
    def action_push_to_luanti(self, request, queryset):
        ok, detail = push_vehicle_ticket_costs_to_luanti()
        if ok:
            self.message_user(
                request,
                _("Gesendet (%(d)s).") % {"d": detail},
                level=messages.SUCCESS,
            )
        else:
            self.message_user(
                request,
                _("Push fehlgeschlagen: %(d)s") % {"d": detail},
                level=messages.WARNING,
            )

    @admin.action(description=_("Standard-Fahrzeuge seeden (fehlende)"))
    def action_seed_defaults(self, request, queryset):
        from luanti.services.vehicle_ticket_costs import seed_vehicle_ticket_costs

        result = seed_vehicle_ticket_costs(update_existing=False)
        push_vehicle_ticket_costs_to_luanti()
        self.message_user(
            request,
            _("Seed: +%(c)s neu, gesamt %(t)s.")
            % {"c": result["created"], "t": result["total"]},
            level=messages.SUCCESS,
        )


@admin.register(LuantiRegisteredItem)
class LuantiRegisteredItemAdmin(admin.ModelAdmin):
    list_display = (
        "item_name",
        "kind",
        "registry_type",
        "is_placeable",
        "is_diggable",
        "admin_dig_tool_hint",
        "admin_groups_summary",
        "drawtype",
        "plan_ghost_status",
        "plan_ghost_checked_at",
        "updated_at",
    )
    search_fields = ("item_name", "description")
    list_filter = (
        "kind",
        "registry_type",
        "is_placeable",
        "is_diggable",
        "plan_ghost_status",
    )
    readonly_fields = (
        "plan_ghost_checked_at",
        "updated_at",
        "admin_dig_tool_hint",
        "admin_groups_summary",
        "raw_groups",
    )

    @admin.display(description=_("Abbau-Werkzeug"))
    def admin_dig_tool_hint(self, obj: LuantiRegisteredItem) -> str:
        return dig_tool_label_for_registry(obj)

    @admin.display(description=_("Gruppen"))
    def admin_groups_summary(self, obj: LuantiRegisteredItem) -> str:
        return groups_summary_for_admin(obj)


@admin.register(LuantiCityPreset)
class LuantiCityPresetAdmin(admin.ModelAdmin):
    """Hidden from app index — use custom Preset-Editor GUI instead."""

    list_display = ("slug", "name", "category", "enabled", "is_system", "last_run_at", "last_run_success")
    list_filter = ("category", "enabled", "is_system")
    search_fields = ("slug", "name")

    def has_module_permission(self, request):
        return False


@admin.register(LuantiProtectedRegion)
class LuantiProtectedRegionAdmin(admin.ModelAdmin):
    """Hidden from app index — use custom Geschützte Regionen GUI instead."""

    list_display = ("region_id", "display_name", "world", "protect_build", "enabled")

    def has_module_permission(self, request):
        return False


@admin.register(LuantiArenaMotionSettings)
class LuantiArenaMotionSettingsAdmin(admin.ModelAdmin):
    list_display = (
        "pk",
        "enabled",
        "race_mode",
        "default_speed",
        "clear_aabb_label",
        "updated_at",
    )
    fieldsets = (
        (
            None,
            {
                "fields": ("enabled", "default_speed"),
            },
        ),
        (
            _("Rennen"),
            {
                "fields": (
                    "race_mode",
                    "target_laps",
                    "time_limit_seconds",
                    "continue_after_finish",
                    "end_device_sessions_on_race_start",
                    "lap_cooldown_seconds",
                    "cart_label_mode",
                    "rider_hud_enabled",
                    "spectator_board_enabled",
                ),
            },
        ),
        (
            _("Sim/Live"),
            {
                "fields": ("sim_active", "sim_mode", "sim_last_error"),
            },
        ),
        (
            _("Arena-Bereich (Loren abräumen)"),
            {
                "description": _(
                    "Cuboid der Velo-Arena. RESET / „Loren abräumen“ entfernt alle "
                    "carts:cart innerhalb dieser Box. Min/Max X und Z sind Pflicht; "
                    "Y-Defaults (−2…20) greifen, wenn Y leer bleibt. "
                    "Ohne X/Z: Fallback Sweep entlang der Spuren."
                ),
                "fields": (
                    ("clear_min_x", "clear_min_y", "clear_min_z"),
                    ("clear_max_x", "clear_max_y", "clear_max_z"),
                ),
            },
        ),
        (
            _("Meta"),
            {
                "fields": ("updated_at",),
            },
        ),
    )
    readonly_fields = ("updated_at",)

    @admin.display(description=_("Clear-AABB"))
    def clear_aabb_label(self, obj: LuantiArenaMotionSettings) -> str:
        aabb = obj.clear_aabb()
        if aabb is None:
            return "—"
        return f"{aabb[0]},{aabb[1]},{aabb[2]} … {aabb[3]},{aabb[4]},{aabb[5]}"

    def has_add_permission(self, request):
        return not LuantiArenaMotionSettings.objects.exists()


@admin.register(LuantiArenaLane)
class LuantiArenaLaneAdmin(admin.ModelAdmin):
    list_display = ("name", "enabled", "sort_order", "assigned_account", "finish_configured")
    filter_horizontal = ("preferred_stations",)
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "name",
                    "sort_order",
                    "enabled",
                    "assigned_account",
                    "preferred_stations",
                ),
            },
        ),
        (
            _("Start / Richtung"),
            {
                "fields": (
                    ("start_x", "start_y", "start_z"),
                    ("direction_x", "direction_y", "direction_z"),
                ),
            },
        ),
        (
            _("Ziel / Runden (Finish)"),
            {
                "description": _(
                    "Einmal in der World messen. X-Band + Z-Trigger (wie Minecraft) "
                    "oder optional Z-Band. Leer = keine Lap-Detection auf dieser Spur."
                ),
                "fields": (
                    ("finish_x_min", "finish_x_max"),
                    "finish_z_trigger",
                    ("finish_z_min", "finish_z_max"),
                ),
            },
        ),
    )

    @admin.display(boolean=True, description=_("Finish"))
    def finish_configured(self, obj: LuantiArenaLane) -> bool:
        return obj.finish_x_min is not None and obj.finish_x_max is not None and (
            obj.finish_z_trigger is not None
            or (obj.finish_z_min is not None and obj.finish_z_max is not None)
        )


@admin.register(LuantiStation)
class LuantiStationAdmin(admin.ModelAdmin):
    list_display = ("name", "hostname", "is_active", "default_account", "last_seen_at")
    readonly_fields = ("api_key", "last_seen_at", "reported_config", "last_error")


@admin.register(LuantiWaitingPlayer)
class LuantiWaitingPlayerAdmin(admin.ModelAdmin):
    list_display = ("login_name", "account", "server_id", "first_seen_at", "last_seen_at")
    readonly_fields = ("login_name", "account", "server_id", "first_seen_at", "last_seen_at")
    search_fields = ("login_name",)


def _deps_short(obj: LuantiGameMod) -> str:
    if obj.dependencies_satisfied:
        return "OK"
    if obj.missing_dependencies:
        return "fehlend: " + ", ".join(obj.missing_dependencies[:4])
    if obj.inactive_dependencies:
        return "inaktiv: " + ", ".join(obj.inactive_dependencies[:4])
    return "—"


@admin.register(LuantiGameMod)
class LuantiGameModAdmin(admin.ModelAdmin):
    """Read-only changelist for operators; primary UI remains Spiel-Mods custom page."""

    list_display = (
        "technical_name",
        "source",
        "dependencies_satisfied",
        "dependency_short",
        "contentdb_author",
        "contentdb_name",
        "is_orphaned",
    )
    list_filter = ("source", "dependencies_satisfied", "is_orphaned")
    search_fields = ("technical_name", "title", "contentdb_name")
    readonly_fields = (
        "technical_name",
        "title",
        "source",
        "depends",
        "optional_depends",
        "missing_dependencies",
        "inactive_dependencies",
        "dependencies_satisfied",
        "dependency_checked_at",
        "install_path",
        "contentdb_author",
        "contentdb_name",
        "contentdb_release",
        "enabled_in_world",
        "update_available",
        "is_orphaned",
        "installed_at",
        "installed_by",
        "updated_at",
    )

    @admin.display(description=_("Abhängigkeiten"))
    def dependency_short(self, obj: LuantiGameMod) -> str:
        return _deps_short(obj)

    def has_module_permission(self, request):
        return user_can_manage_luanti_game_mods(request.user)

    def has_view_permission(self, request, obj=None):
        return user_can_manage_luanti_game_mods(request.user)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    actions = ["recompute_dependencies_action"]

    @admin.action(description=_("Abhängigkeiten neu prüfen"))
    def recompute_dependencies_action(self, request, queryset):
        from luanti.services.game_mod_dependencies import recompute_mod_record

        for mod in queryset:
            recompute_mod_record(mod)
        self.message_user(request, _("Abhängigkeitsprüfung abgeschlossen."))
