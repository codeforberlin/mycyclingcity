# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import shutil
import tempfile
import zipfile
from pathlib import Path

from django.utils import timezone

from luanti.models import LuantiGameMod, LuantiGameModInstallLog
from luanti.services.contentdb_client import (
    ContentDbError,
    ContentDbPackageRef,
    download_release,
    resolve_install_plan,
)
from luanti.services.game_mod_dependencies import (
    apply_dependency_result_to_model,
    check_mod_dependencies,
    recompute_all_installed_mods,
)
from luanti.services.game_mod_inventory import (
    MCC_DEPLOY_MODS,
    default_mods_dir,
    sync_db_from_scan,
)
from luanti.services.game_mod_overlays import apply_game_mod_overlays
from luanti.services.mod_conf_parser import (
    ParsedModConf,
    ensure_mod_conf_technical_name,
    extract_mod_from_zip,
    inspect_zip,
    parse_mod_conf_file,
)

INSTALLABLE_SOURCES = frozenset({LuantiGameMod.Source.CONTENTDB, LuantiGameMod.Source.UNKNOWN})


class GameModInstallError(Exception):
    pass


def _log_install(
    *,
    user,
    action: str,
    success: bool,
    message: str,
    technical_name: str = "",
    author: str = "",
    name: str = "",
    release: int | None = None,
) -> None:
    LuantiGameModInstallLog.objects.create(
        user=user,
        action=action,
        success=success,
        message=message[:4000],
        technical_name=technical_name,
        contentdb_author=author,
        contentdb_name=name,
        contentdb_release=release,
    )


def _write_mod_conf_metadata(path: Path, pkg: ContentDbPackageRef) -> None:
    """Write ContentDB audit fields into mod.conf without changing the technical mod name."""
    ensure_mod_conf_technical_name(path)
    conf = path / "mod.conf"
    if not conf.is_file():
        return
    lines = conf.read_text(encoding="utf-8", errors="replace").splitlines()
    meta = {
        "author": pkg.author,
        "release": str(pkg.release or ""),
    }
    existing_keys = set()
    out: list[str] = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line else ""
        if key in meta:
            out.append(f"{key} = {meta.pop(key)}")
            existing_keys.add(key)
        else:
            out.append(line)
    for key, val in meta.items():
        if key not in existing_keys and val:
            out.append(f"{key} = {val}")
    conf.write_text("\n".join(out) + "\n", encoding="utf-8")


def _upsert_mod_record(
    *,
    technical_name: str,
    install_path: Path,
    pkg: ContentDbPackageRef,
    user,
) -> LuantiGameMod:
    conf = install_path / "mod.conf"
    parsed = parse_mod_conf_file(conf) if conf.is_file() else ParsedModConf(name=technical_name)
    dep_result = check_mod_dependencies(parsed, mods_dir=install_path.parent)

    obj, _created = LuantiGameMod.objects.update_or_create(
        technical_name=technical_name,
        defaults={
            "title": pkg.title or technical_name,
            "short_description": pkg.short_description,
            "source": LuantiGameMod.Source.CONTENTDB,
            "contentdb_author": pkg.author,
            "contentdb_name": pkg.name,
            "contentdb_release": pkg.release,
            "install_path": str(install_path.resolve()),
            "installed_at": timezone.now(),
            "installed_by": user,
            "is_orphaned": False,
            "update_available": False,
            "latest_release_id": pkg.release,
            "depends": parsed.depends,
            "optional_depends": parsed.optional_depends,
        },
    )
    apply_dependency_result_to_model(obj, dep_result)
    obj.save(
        update_fields=[
            "missing_dependencies",
            "inactive_dependencies",
            "dependencies_satisfied",
            "dependency_checked_at",
            "updated_at",
        ]
    )
    return obj


def install_package_to_dir(
    pkg: ContentDbPackageRef,
    mods_dir: Path,
    *,
    user=None,
) -> list[str]:
    if not pkg.release:
        raise GameModInstallError(f"Kein Release für {pkg.author}/{pkg.name}")
    if pkg.name in MCC_DEPLOY_MODS:
        raise GameModInstallError(f"{pkg.name} wird per MCC-Deploy verwaltet")

    try:
        data = download_release(pkg.author, pkg.name, int(pkg.release))
    except ContentDbError as exc:
        raise GameModInstallError(str(exc)) from exc
    mods_dir.mkdir(parents=True, exist_ok=True)

    installed_names: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        zpath = tmp_path / "mod.zip"
        zpath.write_bytes(data)
        with zipfile.ZipFile(zpath) as zf:
            layout = inspect_zip(zf)
            if not layout.mods:
                raise GameModInstallError("ZIP enthält keinen Mod mit init.lua/mod.conf")
            for extracted in layout.mods:
                technical_name = extracted.install_dir_name or extracted.technical_name
                existing = LuantiGameMod.objects.filter(technical_name=technical_name).first()
                if existing and existing.source == LuantiGameMod.Source.MCC_DEPLOY:
                    raise GameModInstallError(f"{technical_name} ist ein MCC-Deploy-Mod")
                target = mods_dir / technical_name
                if target.is_dir():
                    backup = mods_dir / f"{technical_name}_backup_{int(timezone.now().timestamp())}"
                    shutil.move(str(target), str(backup))
                target.mkdir(parents=True, exist_ok=True)
                extract_mod_from_zip(zf, extracted, target)
                _write_mod_conf_metadata(target, pkg)
                _upsert_mod_record(
                    technical_name=technical_name,
                    install_path=target,
                    pkg=pkg,
                    user=user,
                )
                installed_names.append(technical_name)

    if installed_names:
        apply_game_mod_overlays(mods_dir=mods_dir)

    for technical_name in installed_names:
        _log_install(
            user=user,
            action=LuantiGameModInstallLog.Action.INSTALL,
            success=True,
            message=(
                f"Installed {technical_name} from {pkg.author}/{pkg.name} "
                f"release {pkg.release}"
            ),
            technical_name=technical_name,
            author=pkg.author,
            name=pkg.name,
            release=pkg.release,
        )
    return installed_names


def install_from_contentdb(
    author: str,
    name: str,
    *,
    release_id: int | None = None,
    user=None,
    mods_dir: Path | None = None,
) -> list[str]:
    try:
        plan = resolve_install_plan(author, name, release_id=release_id)
    except ContentDbError as exc:
        _log_install(
            user=user,
            action=LuantiGameModInstallLog.Action.INSTALL,
            success=False,
            message=str(exc),
            author=author,
            name=name,
            release=release_id,
        )
        raise GameModInstallError(str(exc)) from exc

    mods_dir = mods_dir or default_mods_dir()
    installed: list[str] = []
    for pkg in plan:
        if pkg.name in MCC_DEPLOY_MODS:
            continue
        if LuantiGameMod.objects.filter(
            technical_name=pkg.name, source=LuantiGameMod.Source.MCC_DEPLOY
        ).exists():
            continue
        if (mods_dir / pkg.name).is_dir():
            continue
        try:
            installed.extend(install_package_to_dir(pkg, mods_dir, user=user))
        except ContentDbError as exc:
            raise GameModInstallError(str(exc)) from exc
    sync_db_from_scan(mods_dir=mods_dir, user=user)
    recompute_all_installed_mods(mods_dir=mods_dir)
    apply_game_mod_overlays(mods_dir=mods_dir)
    _log_install(
        user=user,
        action=LuantiGameModInstallLog.Action.SYNC,
        success=True,
        message=f"Post-install sync ({len(installed)} new)",
    )
    return installed


def preview_install(author: str, name: str, *, release_id: int | None = None) -> list[dict]:
    try:
        plan = resolve_install_plan(author, name, release_id=release_id)
    except ContentDbError as exc:
        raise GameModInstallError(str(exc)) from exc
    mods_dir = default_mods_dir()
    rows = []
    for pkg in plan:
        path = mods_dir / pkg.name
        rows.append(
            {
                "author": pkg.author,
                "name": pkg.name,
                "release": pkg.release,
                "title": pkg.title,
                "already_installed": path.is_dir(),
                "mcc_deploy": pkg.name in MCC_DEPLOY_MODS,
                "depends_api_note": (
                    "Hard-Dependencies gemäß ContentDB-API; mod.conf nach Install unter Spiel-Mods prüfen."
                ),
            }
        )
    return rows


def install_missing_dependencies(mod: LuantiGameMod, *, user=None) -> list[str]:
    from luanti.services.contentdb_client import resolve_package_by_mod_name

    mods_dir = default_mods_dir()
    installed: list[str] = []
    attempts = 0
    mod.refresh_from_db()

    while mod.missing_dependencies and attempts < 24:
        attempts += 1
        dep_name = mod.missing_dependencies[0]
        if (mods_dir / dep_name).is_dir():
            from luanti.services.game_mod_dependencies import recompute_mod_record

            recompute_mod_record(mod, mods_dir=mods_dir)
            mod.refresh_from_db()
            continue
        pkg = resolve_package_by_mod_name(dep_name)
        if not pkg:
            _log_install(
                user=user,
                action=LuantiGameModInstallLog.Action.INSTALL,
                success=False,
                message=f"No ContentDB package for mod dependency {dep_name}",
                technical_name=dep_name,
            )
            break
        try:
            installed.extend(install_package_to_dir(pkg, mods_dir, user=user))
        except GameModInstallError as exc:
            _log_install(
                user=user,
                action=LuantiGameModInstallLog.Action.INSTALL,
                success=False,
                message=str(exc),
                technical_name=dep_name,
                author=pkg.author,
                name=pkg.name,
            )
            break
        sync_db_from_scan(mods_dir=mods_dir, user=user)
        recompute_all_installed_mods(mods_dir=mods_dir)
        apply_game_mod_overlays(mods_dir=mods_dir)
        mod.refresh_from_db()

    return installed