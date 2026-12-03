# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Shop vs registry consistency checks (place/dig / missing registry).

from __future__ import annotations

from dataclasses import dataclass, field

from django.contrib import messages
from django.utils.translation import ngettext
from django.utils.translation import gettext as _

from luanti.models import LuantiRegisteredItem, LuantiShopItem
from luanti.services.shop_place_dig import dig_tool_label_for_registry


@dataclass
class ShopItemCheckResult:
    not_placeable: list[str] = field(default_factory=list)
    not_diggable: list[str] = field(default_factory=list)
    missing_registry: list[str] = field(default_factory=list)

    @property
    def has_issues(self) -> bool:
        return bool(self.not_placeable or self.not_diggable or self.missing_registry)


def collect_shop_item_check(*, enabled_only: bool = True) -> ShopItemCheckResult:
    """Inspect shop items against LuantiRegisteredItem place/dig flags."""
    qs = LuantiShopItem.objects.all()
    if enabled_only:
        qs = qs.filter(enabled=True)
    names = list(qs.order_by("item_name").values_list("item_name", flat=True).distinct())
    reg_map = {
        row.item_name: row
        for row in LuantiRegisteredItem.objects.filter(item_name__in=names)
    }
    result = ShopItemCheckResult()
    for name in names:
        reg = reg_map.get(name)
        if reg is None:
            result.missing_registry.append(name)
            continue
        if not reg.is_placeable:
            result.not_placeable.append(name)
        if not reg.is_diggable:
            result.not_diggable.append(name)
    return result


def shop_item_names_not_in_registry(*, enabled_only: bool = True) -> list[str]:
    return collect_shop_item_check(enabled_only=enabled_only).missing_registry


def _format_item_preview_lines(
    names: list[str],
    reg_map: dict[str, LuantiRegisteredItem],
    *,
    with_dig_tool: bool = False,
    max_lines: int = 25,
) -> tuple[str, str]:
    """Return (summary_count_text, detail_block_or_empty)."""
    if not names:
        return "", ""
    preview = names[:max_lines]
    lines: list[str] = []
    for name in preview:
        if with_dig_tool and name in reg_map:
            tool = dig_tool_label_for_registry(reg_map[name])
            lines.append(f"{name} → {tool}")
        else:
            lines.append(name)
    more = len(names) - len(preview)
    tail = _(" … (+%(n)s)") % {"n": more} if more > 0 else ""
    detail = "\n".join(lines) + tail
    count = ngettext(
        "%(count)s Artikel",
        "%(count)s Artikel",
        len(names),
    ) % {"count": len(names)}
    return count, detail


def post_shop_item_check_messages(
    request,
    result: ShopItemCheckResult,
    *,
    enabled_only: bool = True,
    max_preview: int = 25,
) -> None:
    """Emit Django admin messages after a registry/shop place-dig check (Shop-Ops GUI)."""
    scope = _("aktive") if enabled_only else _("alle")
    if not result.has_issues:
        messages.success(
            request,
            _(
                "Shop-Prüfung (%(scope)s): Alle Artikel haben Registry-Daten; "
                "Platzieren und Hand-Abbau sind konsistent."
            )
            % {"scope": scope},
        )
        return

    messages.warning(
        request,
        _(
            "Shop-Prüfung (%(scope)s): %(missing)s ohne Registry, "
            "%(np)s nicht platzierbar, %(nd)s nicht mit Hand abbaubar "
            "(Abbau-Werkzeug siehe Auszug)."
        )
        % {
            "scope": scope,
            "missing": len(result.missing_registry),
            "np": len(result.not_placeable),
            "nd": len(result.not_diggable),
        },
    )
    all_names = (
        result.missing_registry
        + result.not_placeable
        + result.not_diggable
    )
    reg_map = {
        row.item_name: row
        for row in LuantiRegisteredItem.objects.filter(item_name__in=all_names)
    }
    if result.missing_registry:
        _head, detail = _format_item_preview_lines(
            result.missing_registry, reg_map, max_lines=max_preview
        )
        messages.error(
            request,
            _("Ohne Registry-Eintrag:\n%(list)s") % {"list": detail},
        )
    if result.not_placeable:
        _head, detail = _format_item_preview_lines(
            result.not_placeable, reg_map, max_lines=max_preview
        )
        messages.warning(
            request,
            _("Nicht platzierbar:\n%(list)s") % {"list": detail},
        )
    if result.not_diggable:
        _head, detail = _format_item_preview_lines(
            result.not_diggable,
            reg_map,
            with_dig_tool=True,
            max_lines=max_preview,
        )
        messages.info(
            request,
            _("Nicht mit Hand abbaubar (Registry-Werkzeug):\n%(list)s") % {"list": detail},
        )