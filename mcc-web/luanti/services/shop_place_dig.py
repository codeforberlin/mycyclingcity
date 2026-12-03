# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Place/dig flags from Luanti registry dump (for Admin / shop checks).

from __future__ import annotations

from django.utils.translation import gettext_lazy as _

from luanti.models import LuantiRegisteredItem

_DIG_GROUP_KEYS = (
    "oddly_breakable_by_hand",
    "snappy",
    "cracky",
    "choppy",
    "crumbly",
    "dig_immediate",
)

# MTG-style tool classes (when hand-dig is not enough).
_DIG_GROUP_TOOL_LABEL_DE: dict[str, str] = {
    "cracky": "Spitzhacke",
    "choppy": "Axt",
    "crumbly": "Schaufel",
    "snappy": "Schere",
    "dig_immediate": "Hand (sofort)",
    "oddly_breakable_by_hand": "Hand",
}

_TOOL_HINT_GROUPS = ("cracky", "choppy", "crumbly", "snappy", "dig_immediate", "oddly_breakable_by_hand")


def _group_level(raw: dict, key: str) -> int:
    val = raw.get(key)
    if isinstance(val, bool):
        return 1 if val else 0
    if isinstance(val, (int, float)):
        return int(val)
    return 0


def dominant_dig_group(raw_groups: dict) -> tuple[str, int] | None:
    """Pick the highest-level dig group used for a tool hint (MTG / default)."""
    best: tuple[str, int] | None = None
    for key in _TOOL_HINT_GROUPS:
        level = _group_level(raw_groups, key)
        if level >= 1 and (best is None or level > best[1]):
            best = (key, level)
    return best


def dig_tool_label_for_registry(reg: LuantiRegisteredItem | None) -> str:
    """
    Human-readable dig tool for Admin (hand when is_diggable, else primary group → tool).
    """
    if reg is None:
        return "—"
    kind = (reg.kind or "").strip()
    reg_type = (reg.registry_type or "").strip()
    if kind != "node" and reg_type != "node":
        return "n/a"
    if reg.diggable is False:
        return _("Unabbaubar")
    if reg.is_diggable:
        return _("Hand")
    raw = reg.raw_groups if isinstance(reg.raw_groups, dict) else {}
    if not raw:
        return "—"
    dom = dominant_dig_group(raw)
    if not dom:
        return "—"
    group, level = dom
    tool = _DIG_GROUP_TOOL_LABEL_DE.get(group, group)
    return f"{tool} ({group}={level})"


def groups_summary_for_admin(reg: LuantiRegisteredItem | None, *, max_len: int = 120) -> str:
    if reg is None:
        return ""
    raw = reg.raw_groups if isinstance(reg.raw_groups, dict) else {}
    if not raw:
        return "—"
    parts: list[str] = []
    for key in _DIG_GROUP_KEYS:
        if key in raw:
            parts.append(f"{key}={raw[key]}")
    for key in sorted(raw.keys()):
        if key not in _DIG_GROUP_KEYS and key != "not_in_creative_inventory":
            parts.append(f"{key}={raw[key]}")
    if "not_in_creative_inventory" in raw:
        parts.append(f"not_in_creative_inventory={raw['not_in_creative_inventory']}")
    text = ", ".join(parts) if parts else "—"
    if len(text) > max_len:
        return text[: max_len - 1] + "…"
    return text


def place_dig_detail_text(reg: LuantiRegisteredItem | None) -> str:
    if reg is None:
        return "Kein Registry-Eintrag — Registry vom Server aktualisieren."
    parts: list[str] = []
    if reg.registry_type:
        parts.append(f"type={reg.registry_type}")
    parts.append(f"kind={reg.kind or '?'}")
    if reg.diggable is not None:
        parts.append(f"diggable={reg.diggable}")
    parts.append(f"is_placeable={reg.is_placeable}")
    parts.append(f"is_diggable={reg.is_diggable}")
    parts.append(f"dig_tool={dig_tool_label_for_registry(reg)}")
    groups = groups_summary_for_admin(reg, max_len=200)
    if groups and groups != "—":
        parts.append(f"groups={groups}")
    return " · ".join(parts)


def place_dig_hint_for_item_name(
    item_name: str,
    reg_map: dict[str, LuantiRegisteredItem],
) -> dict[str, object]:
    reg = reg_map.get(item_name)
    if reg is None:
        return {
            "registry_missing": True,
            "is_placeable": None,
            "is_diggable": None,
            "dig_tool_label": "—",
            "place_dig_detail": place_dig_detail_text(None),
        }
    return {
        "registry_missing": False,
        "is_placeable": reg.is_placeable,
        "is_diggable": reg.is_diggable,
        "dig_tool_label": dig_tool_label_for_registry(reg),
        "place_dig_detail": place_dig_detail_text(reg),
        "groups_summary": groups_summary_for_admin(reg),
    }


def place_dig_bool_html(value: bool | None, *, detail: str = "") -> str:
    from django.utils.html import format_html

    if value is None:
        return format_html('<span class="muted" title="{}">—</span>', detail)
    if value:
        return format_html('<span class="shop-place-dig-yes" title="{}">✓</span>', detail)
    return format_html('<span class="shop-place-dig-no" title="{}">✗</span>', detail)