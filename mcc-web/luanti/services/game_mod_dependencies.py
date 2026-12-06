# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from luanti.models import LuantiGameMod
from luanti.services.game_mod_inventory import (
    MCC_DEPLOY_MODS,
    default_mods_dir,
    default_world_mt_path,
    load_manifest_entries,
    parse_world_mt_load_flags,
    scan_installed_mods,
)
from luanti.services.mod_conf_parser import ParsedModConf, parse_mod_conf_file, parse_mod_conf_text


@dataclass
class DependencyCheckResult:
    satisfied: bool
    missing_hard: list[str] = field(default_factory=list)
    missing_optional_info: list[str] = field(default_factory=list)
    inactive_hard: list[str] = field(default_factory=list)


def _builtin_always_active() -> frozenset[str]:
    extra = getattr(settings, "MCC_LUANTI_MOD_BUILTIN_ALWAYS_ACTIVE", ()) or ()
    return frozenset(extra)


def builtin_mod_names() -> set[str]:
    names = set(load_manifest_entries().keys())
    names |= set(MCC_DEPLOY_MODS)
    names |= set(_builtin_always_active())
    return names


def available_mod_names(*, mods_dir: Path | None = None) -> set[str]:
    root = mods_dir or default_mods_dir()
    scanned = {m.technical_name for m in scan_installed_mods(root)}
    return scanned | builtin_mod_names()


def is_dependency_active(
    mod_name: str,
    *,
    world_flags: dict[str, bool | None],
    available: set[str],
) -> bool:
    if mod_name not in available:
        return False
    if mod_name in builtin_mod_names():
        return True
    # Game mods under games/<gameid>/mods/ load by default; world.mt only overrides.
    if world_flags.get(mod_name) is False:
        return False
    return True


def check_mod_dependencies(
    parsed: ParsedModConf,
    *,
    mods_dir: Path | None = None,
    world_mt: Path | None = None,
) -> DependencyCheckResult:
    mods_dir = mods_dir or default_mods_dir()
    world_flags = parse_world_mt_load_flags(world_mt or default_world_mt_path())
    available = available_mod_names(mods_dir=mods_dir)

    missing_hard: list[str] = []
    inactive_hard: list[str] = []
    missing_optional: list[str] = []

    for dep in parsed.depends:
        if dep not in available:
            missing_hard.append(dep)
            continue
        if not is_dependency_active(dep, world_flags=world_flags, available=available):
            inactive_hard.append(dep)

    for dep in parsed.optional_depends:
        if dep not in available:
            missing_optional.append(dep)

    satisfied = not missing_hard and not inactive_hard
    return DependencyCheckResult(
        satisfied=satisfied,
        missing_hard=sorted(missing_hard),
        missing_optional_info=sorted(missing_optional),
        inactive_hard=sorted(inactive_hard),
    )


def apply_dependency_result_to_model(mod: LuantiGameMod, result: DependencyCheckResult) -> None:
    mod.missing_dependencies = result.missing_hard
    mod.inactive_dependencies = result.inactive_hard
    mod.dependencies_satisfied = result.satisfied
    mod.dependency_checked_at = timezone.now()


def recompute_mod_record(
    mod: LuantiGameMod,
    *,
    mods_dir: Path | None = None,
    world_mt: Path | None = None,
) -> DependencyCheckResult:
    path = Path(mod.install_path) if mod.install_path else (mods_dir or default_mods_dir()) / mod.technical_name
    conf_path = path / "mod.conf"
    if conf_path.is_file():
        parsed = parse_mod_conf_file(conf_path)
    else:
        parsed = ParsedModConf(name=mod.technical_name)

    mod.depends = parsed.depends
    mod.optional_depends = parsed.optional_depends
    result = check_mod_dependencies(parsed, mods_dir=mods_dir, world_mt=world_mt)
    apply_dependency_result_to_model(mod, result)
    mod.save(
        update_fields=[
            "depends",
            "optional_depends",
            "missing_dependencies",
            "inactive_dependencies",
            "dependencies_satisfied",
            "dependency_checked_at",
            "updated_at",
        ]
    )
    return result


def recompute_all_installed_mods(
    *,
    mods_dir: Path | None = None,
    world_mt: Path | None = None,
) -> int:
    count = 0
    for mod in LuantiGameMod.objects.all():
        recompute_mod_record(mod, mods_dir=mods_dir, world_mt=world_mt)
        count += 1
    return count


def parsed_from_mod_path(install_path: Path) -> ParsedModConf:
    conf = install_path / "mod.conf"
    if conf.is_file():
        return parse_mod_conf_file(conf)
    return ParsedModConf(name=install_path.name, folder_name=install_path.name)


def dependencies_unsatisfied_globally() -> bool:
    return LuantiGameMod.objects.filter(is_orphaned=False, dependencies_satisfied=False).exists()