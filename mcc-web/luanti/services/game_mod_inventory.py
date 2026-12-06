# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from luanti.models import LuantiGameMod
from luanti.services.game_mod_overlays import overlay_mod_names
from luanti.services.mod_conf_parser import ensure_mod_conf_technical_name, parse_mod_conf_file

MCC_DEPLOY_MODS = frozenset({"mcc_bridge", "mcc_plan", "mcc_texture_painter"})


@dataclass
class InstalledModInfo:
    technical_name: str
    install_path: Path
    title: str = ""
    contentdb_author: str = ""
    contentdb_name: str = ""
    contentdb_release: int | None = None


def default_manifest_path() -> Path:
    return Path(settings.BASE_DIR) / "luanti_game" / "mycyclingcity" / "manifest.yaml"


def default_mods_dir() -> Path:
    return Path(getattr(settings, "MCC_LUANTI_GAME_MODS_DIR", "") or settings.MCC_LUANTI_LOCALE_ROOT)


def default_world_mt_path() -> Path:
    server_dir = Path(settings.MCC_LUANTI_SERVER_DIR)
    world = getattr(settings, "MCC_LUANTI_WORLD", "mycyclingcity")
    return server_dir / "worlds" / world / "world.mt"


def _parse_mod_conf(path: Path) -> dict[str, str]:
    data: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return data
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            key, _, val = line.partition("=")
            data[key.strip()] = val.strip()
    return data


def _is_mod_directory(path: Path) -> bool:
    if not path.is_dir():
        return False
    if (path / "init.lua").is_file():
        return True
    return (path / "mod.conf").is_file()


def scan_installed_mods(mods_dir: Path | None = None) -> list[InstalledModInfo]:
    root = mods_dir or default_mods_dir()
    if not root.is_dir():
        return []
    out: list[InstalledModInfo] = []
    for child in sorted(root.iterdir()):
        if not _is_mod_directory(child):
            continue
        ensure_mod_conf_technical_name(child)
        conf = _parse_mod_conf(child / "mod.conf")
        folder_name = child.name
        out.append(
            InstalledModInfo(
                technical_name=folder_name,
                install_path=child.resolve(),
                title=conf.get("title", ""),
                contentdb_author=conf.get("author", ""),
                contentdb_name="",
                contentdb_release=int(conf["release"]) if conf.get("release", "").isdigit() else None,
            )
        )
    return out


def load_manifest_entries(manifest_path: Path | None = None) -> dict[str, dict]:
    path = manifest_path or default_manifest_path()
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    default_pin = (data.get("defaults") or {}).get("minetest_game", {}).get("pin_commit")
    by_name: dict[str, dict] = {}
    for section, source_kind in (
        ("inventory", LuantiGameMod.Source.MANIFEST),
        ("mtg_bundled", LuantiGameMod.Source.MTG_BUNDLE),
        ("git_bundled", LuantiGameMod.Source.GIT_BUNDLE),
    ):
        items = data.get(section) or []
        for entry in items:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            if not name:
                continue
            by_name[str(name)] = {
                "source": source_kind,
                "pin_commit": entry.get("pin_commit") or default_pin,
                "notes": entry.get("notes", ""),
            }
    return by_name


def parse_world_mt_load_flags(world_mt: Path | None = None) -> dict[str, bool | None]:
    """Return mod name -> True/False if set, None if absent (game default load)."""
    path = world_mt or default_world_mt_path()
    flags: dict[str, bool | None] = {}
    if not path.is_file():
        return flags
    pattern = re.compile(r"^load_mod_([a-zA-Z0-9_]+)\s*=\s*(true|false)", re.IGNORECASE)
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = pattern.match(line.strip())
        if m:
            flags[m.group(1)] = m.group(2).lower() == "true"
    return flags


def _guess_source(name: str, manifest: dict[str, dict]) -> str:
    if name in MCC_DEPLOY_MODS:
        return LuantiGameMod.Source.MCC_DEPLOY
    if name in overlay_mod_names():
        return LuantiGameMod.Source.MCC_OVERLAY
    if name in manifest:
        return manifest[name]["source"]
    return LuantiGameMod.Source.UNKNOWN


@transaction.atomic
def sync_db_from_scan(*, mods_dir: Path | None = None, user=None) -> int:
    mods_dir = mods_dir or default_mods_dir()
    manifest = load_manifest_entries()
    world_flags = parse_world_mt_load_flags()
    scanned = {m.technical_name: m for m in scan_installed_mods(mods_dir)}
    seen: set[str] = set()

    for name, info in scanned.items():
        seen.add(name)
        manifest_row = manifest.get(name, {})
        defaults = {
            "title": info.title,
            "short_description": "",
            "source": _guess_source(name, manifest),
            "contentdb_author": info.contentdb_author,
            "contentdb_name": name,
            "contentdb_release": info.contentdb_release,
            "pin_commit": str(manifest_row.get("pin_commit") or "")[:64],
            "install_path": str(info.install_path),
            "enabled_in_world": world_flags.get(name),
            "is_orphaned": False,
        }
        obj, created = LuantiGameMod.objects.get_or_create(
            technical_name=name,
            defaults=defaults,
        )
        if not created:
            preserved_cdb_name = obj.contentdb_name
            preserved_cdb_author = obj.contentdb_author
            for field, value in defaults.items():
                setattr(obj, field, value)
            if preserved_cdb_name:
                obj.contentdb_name = preserved_cdb_name
            if preserved_cdb_author and not info.contentdb_author:
                obj.contentdb_author = preserved_cdb_author
        conf_path = info.install_path / "mod.conf"
        if conf_path.is_file():
            parsed = parse_mod_conf_file(conf_path)
            obj.depends = parsed.depends
            obj.optional_depends = parsed.optional_depends
        obj.save()

    from luanti.services.game_mod_dependencies import recompute_all_installed_mods

    recompute_all_installed_mods(mods_dir=mods_dir)
    orphan_qs = LuantiGameMod.objects.exclude(technical_name__in=seen)
    updated = orphan_qs.update(is_orphaned=True)
    return len(seen) + updated