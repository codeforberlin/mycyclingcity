# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import yaml
from django.conf import settings


def default_manifest_path() -> Path:
    return Path(settings.BASE_DIR) / "luanti_game" / "mycyclingcity" / "manifest.yaml"


def default_mods_dir() -> Path:
    return Path(getattr(settings, "MCC_LUANTI_GAME_MODS_DIR", "") or settings.MCC_LUANTI_LOCALE_ROOT)

OVERLAY_META_FILE = "MCC_OVERLAY.yaml"
SKIP_RSYNC_NAMES = frozenset({OVERLAY_META_FILE, ".gitkeep"})


@dataclass(frozen=True)
class OverlayEntry:
    mod_name: str
    overlay_dir: Path
    base: dict


def default_overlays_root() -> Path:
    return default_manifest_path().parent / "overlays"


def _read_manifest() -> dict:
    path = default_manifest_path()
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def load_overlay_entries(*, overlays_root: Path | None = None) -> list[OverlayEntry]:
    """Resolve overlay mods from manifest mcc_overlays and existing overlay directories."""
    root = overlays_root or default_overlays_root()
    manifest = _read_manifest()
    entries: list[OverlayEntry] = []
    seen: set[str] = set()

    for row in manifest.get("mcc_overlays") or []:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        rel = str(row.get("overlay_dir") or f"overlays/{name}").strip()
        overlay_dir = (default_manifest_path().parent / rel).resolve()
        if not overlay_dir.is_dir():
            continue
        seen.add(name)
        entries.append(
            OverlayEntry(
                mod_name=name,
                overlay_dir=overlay_dir,
                base=dict(row.get("base") or {}),
            )
        )

    if root.is_dir():
        for child in sorted(root.iterdir()):
            if not child.is_dir() or child.name in seen or child.name.startswith("."):
                continue
            if not _looks_like_overlay_dir(child):
                continue
            seen.add(child.name)
            entries.append(
                OverlayEntry(
                    mod_name=child.name,
                    overlay_dir=child.resolve(),
                    base={},
                )
            )

    return entries


def _looks_like_overlay_dir(path: Path) -> bool:
    if (path / OVERLAY_META_FILE).is_file():
        return True
    for sub in path.rglob("*"):
        if sub.is_file() and sub.name not in SKIP_RSYNC_NAMES and not sub.name.endswith(".md"):
            return True
    return False


def overlay_mod_names() -> frozenset[str]:
    return frozenset(e.mod_name for e in load_overlay_entries())


def _rsync_overlay(src: Path, dest: Path, *, dry_run: bool) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for item in sorted(src.rglob("*")):
        if item.is_dir():
            continue
        rel = item.relative_to(src)
        if rel.parts and rel.parts[0] in SKIP_RSYNC_NAMES:
            continue
        if item.name in SKIP_RSYNC_NAMES:
            continue
        target = dest / rel
        if dry_run:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, target)


def _maybe_compile_po(mod_dir: Path) -> None:
    """Optional .mo compile when msgfmt is available (AdvTrains uses .po at runtime)."""
    locale_dir = mod_dir / "locale"
    if not locale_dir.is_dir():
        return
    msgfmt = shutil.which("msgfmt")
    if not msgfmt:
        return
    for po in locale_dir.glob("*.po"):
        lang = po.stem.split(".")[-1] if "." in po.stem else "de"
        mod_part = po.stem.rsplit(".", 1)[0]
        out_dir = locale_dir / lang / "LC_MESSAGES"
        out_dir.mkdir(parents=True, exist_ok=True)
        mo = out_dir / f"{mod_part}.mo"
        result = subprocess.run(
            [msgfmt, "-o", str(mo), str(po)],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            import logging

            logging.getLogger(__name__).warning(
                "msgfmt failed for %s: %s",
                po,
                (result.stderr or "").strip() or result.returncode,
            )


def apply_game_mod_overlays(
    *,
    dry_run: bool = False,
    mods_dir: Path | None = None,
    only_mods: set[str] | None = None,
) -> list[str]:
    """Copy overlay files onto installed game mods. Returns list of mod names applied."""
    mods_dir = mods_dir or default_mods_dir()
    applied: list[str] = []
    for entry in load_overlay_entries():
        if only_mods is not None and entry.mod_name not in only_mods:
            continue
        target = mods_dir / entry.mod_name
        if not target.is_dir():
            if dry_run:
                applied.append(entry.mod_name)
            continue
        if dry_run:
            applied.append(entry.mod_name)
            continue
        _rsync_overlay(entry.overlay_dir, target, dry_run=False)
        _maybe_compile_po(target)
        applied.append(entry.mod_name)
    return applied