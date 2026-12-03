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
from luanti.services.shop_icon import registry_item_map

from luanti.models import (
    LuantiAccount,
    LuantiArenaLane,
    LuantiArenaMotionSettings,
    LuantiBridgeConnection,
    LuantiCityPreset,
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
    LuantiShopPurchaseCredit,
    LuantiShopTransaction,
    LuantiStation,
    LuantiWaitingPlayer,
)
from luanti.services.inventory_admin import (
    format_inventory_table_html,
    inventory_item_count,
)
from luanti.services.purchase_credit_transfer import (
    PurchaseCreditTransferError,
    transfer_all_credits_from_groups,
    transfer_purchase_credits_to_group,
)
from luanti.services.session_control import clear_account_inventory
from api.models import Group


@admin.register(LuantiIntegrationConfig)
class LuantiIntegrationConfigAdmin(admin.ModelAdmin):
    list_display = (
        "pk",
        "default_session_minutes",
        "session_end_warning_seconds",
        "updated_at",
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
    actions = ("action_move_to_category",)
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


@admin.register(LuantiShopPurchaseCredit)
class LuantiShopPurchaseCreditAdmin(admin.ModelAdmin):
    list_display = ("group", "item_name", "quantity")
    list_filter = ("group",)
    search_fields = ("item_name", "group__name")
    actions = ("action_transfer_to_group", "action_transfer_all_from_group")

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        formfield = super().formfield_for_dbfield(db_field, request, **kwargs)
        if (
            db_field.name == "group"
            and formfield is not None
            and isinstance(formfield.widget, RelatedFieldWidgetWrapper)
        ):
            formfield.widget = formfield.widget.widget
        return formfield

    def _groups_for_transfer_picker(self):
        return Group.objects.filter(is_visible=True).order_by("name")

    @admin.action(description=_("Auswahl auf andere Gruppe übertragen…"))
    def action_transfer_to_group(self, request, queryset):
        if request.POST.get("post") != "yes":
            return self._render_transfer_confirmation(
                request,
                queryset,
                admin_action_name=self.action_transfer_to_group.__name__,
                transfer_all_from_groups=False,
            )
        return self._execute_transfer(request, queryset, transfer_all_from_groups=False)

    @admin.action(description=_("Gesamtes Kaufguthaben der Quell-Gruppe(n) übertragen…"))
    def action_transfer_all_from_group(self, request, queryset):
        if not queryset.exists():
            self.message_user(
                request,
                _("Bitte mindestens ein Guthaben aus einer Quell-Gruppe auswählen."),
                level=messages.WARNING,
            )
            return HttpResponseRedirect(
                reverse("admin:luanti_luantishoppurchasecredit_changelist")
            )
        source_group_ids = list(queryset.values_list("group_id", flat=True).distinct())
        if request.POST.get("post") != "yes":
            return self._render_transfer_confirmation(
                request,
                queryset,
                admin_action_name=self.action_transfer_all_from_group.__name__,
                transfer_all_from_groups=True,
                source_group_ids=source_group_ids,
            )
        return self._execute_transfer(
            request,
            queryset,
            transfer_all_from_groups=True,
            source_group_ids=source_group_ids,
        )

    def _render_transfer_confirmation(
        self,
        request,
        queryset,
        *,
        admin_action_name: str,
        transfer_all_from_groups: bool,
        source_group_ids: list[int] | None = None,
    ):
        source_group_ids = source_group_ids or list(
            queryset.values_list("group_id", flat=True).distinct()
        )
        source_groups = list(
            Group.objects.filter(pk__in=source_group_ids).order_by("name")
        )
        context = {
            **self.admin_site.each_context(request),
            "title": _("Kaufguthaben auf andere Gruppe übertragen"),
            "queryset": queryset,
            "selected_count": queryset.count(),
            "action_checkbox_name": ACTION_CHECKBOX_NAME,
            "admin_action_name": admin_action_name,
            "select_across": request.POST.get("select_across", "0"),
            "index": request.POST.get("index", "0"),
            "groups": self._groups_for_transfer_picker(),
            "cancel_url": reverse("admin:luanti_luantishoppurchasecredit_changelist"),
            "transfer_all_from_groups": transfer_all_from_groups,
            "source_groups": source_groups,
            "source_group_count": len(source_groups),
            "source_group_id_list": source_group_ids,
        }
        return TemplateResponse(
            request,
            "admin/luanti/luantishoppurchasecredit/transfer_group_confirmation.html",
            context,
        )

    def _execute_transfer(
        self,
        request,
        queryset,
        *,
        transfer_all_from_groups: bool,
        source_group_ids: list[int] | None = None,
    ):
        changelist_url = reverse("admin:luanti_luantishoppurchasecredit_changelist")
        raw_pk = (request.POST.get("target_group_pk") or "").strip()
        if not raw_pk.isdigit():
            self.message_user(
                request,
                _("Ungültige Ziel-Gruppe."),
                level=messages.ERROR,
            )
            return HttpResponseRedirect(changelist_url)
        try:
            target = Group.objects.get(pk=int(raw_pk))
        except Group.DoesNotExist:
            self.message_user(
                request,
                _("Ziel-Gruppe existiert nicht."),
                level=messages.ERROR,
            )
            return HttpResponseRedirect(changelist_url)

        try:
            if transfer_all_from_groups:
                ids = source_group_ids or list(
                    queryset.values_list("group_id", flat=True).distinct()
                )
                result = transfer_all_credits_from_groups(
                    target_group=target,
                    source_group_ids=ids,
                )
            else:
                selected = request.POST.getlist(ACTION_CHECKBOX_NAME)
                if not selected and queryset.exists():
                    credit_ids = list(queryset.values_list("pk", flat=True))
                else:
                    credit_ids = [int(x) for x in selected if str(x).isdigit()]
                result = transfer_purchase_credits_to_group(
                    target_group=target,
                    credit_ids=credit_ids,
                )
        except PurchaseCreditTransferError:
            self.message_user(
                request,
                _("Übertragung fehlgeschlagen."),
                level=messages.ERROR,
            )
            return HttpResponseRedirect(changelist_url)

        if result.transferred_rows:
            self.message_user(
                request,
                _(
                    "%(rows)s Position(en), %(qty)s Einheiten nach „%(group)s“ "
                    "übertragen (Quell-Gruppen: %(src)s)."
                )
                % {
                    "rows": result.transferred_rows,
                    "qty": result.total_quantity,
                    "group": target.name,
                    "src": result.source_groups,
                },
                messages.SUCCESS,
            )
        if result.skipped_same_group:
            self.message_user(
                request,
                _("%(n)s Position(en) übersprungen (lagen bereits auf der Ziel-Gruppe).")
                % {"n": result.skipped_same_group},
                messages.INFO,
            )
        if result.transferred_rows == 0 and result.skipped_same_group == 0:
            self.message_user(
                request,
                _("Nichts zu übertragen (leere Auswahl oder Ziel = Quelle)."),
                level=messages.WARNING,
            )
        return HttpResponseRedirect(changelist_url)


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
    list_display = ("pk", "enabled", "default_speed", "updated_at")

    def has_add_permission(self, request):
        return not LuantiArenaMotionSettings.objects.exists()


@admin.register(LuantiArenaLane)
class LuantiArenaLaneAdmin(admin.ModelAdmin):
    list_display = ("name", "enabled", "sort_order", "assigned_account")


@admin.register(LuantiStation)
class LuantiStationAdmin(admin.ModelAdmin):
    list_display = ("name", "hostname", "is_active", "default_account", "last_seen_at")
    readonly_fields = ("api_key", "last_seen_at", "reported_config", "last_error")


@admin.register(LuantiWaitingPlayer)
class LuantiWaitingPlayerAdmin(admin.ModelAdmin):
    list_display = ("login_name", "account", "server_id", "first_seen_at", "last_seen_at")
    readonly_fields = ("login_name", "account", "server_id", "first_seen_at", "last_seen_at")
    search_fields = ("login_name",)
