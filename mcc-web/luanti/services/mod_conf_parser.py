# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

_ARCHIVE_VERSION_RE = re.compile(r"^(.+)-\d+(\.\d+)*$")


@dataclass
class ParsedModConf:
    """Parsed fields from a Minetest/Luanti mod.conf."""

    name: str
    title: str = ""
    description: str = ""
    depends: list[str] = field(default_factory=list)
    optional_depends: list[str] = field(default_factory=list)
    folder_name: str = ""


@dataclass
class ExtractedMod:
    technical_name: str
    install_dir_name: str
    parsed: ParsedModConf
    zip_prefix: str


@dataclass
class ArchiveLayout:
    is_modpack: bool
    mods: list[ExtractedMod]


def _split_dep_list(raw: str) -> list[str]:
    if not raw:
        return []
    parts = re.split(r"[\s,]+", raw.strip())
    out: list[str] = []
    seen: set[str] = set()
    for part in parts:
        part = part.strip()
        if not part or part in seen:
            continue
        seen.add(part)
        out.append(part)
    return out


def _folder_to_default_name(folder: str) -> str:
    folder = (folder or "").strip().rstrip("/")
    if not folder:
        return ""
    base = folder.split("/")[-1]
    m = _ARCHIVE_VERSION_RE.match(base)
    if m:
        return m.group(1)
    return base


def parse_mod_conf_text(text: str, *, folder_fallback: str = "") -> ParsedModConf:
    data: dict[str, str] = {}
    list_continuation: str | None = None
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip()
            data[key] = val
            list_continuation = key if key in ("depends", "optional_depends") else None
            continue
        if list_continuation:
            prev = data.get(list_continuation, "")
            data[list_continuation] = f"{prev}, {line}" if prev else line
            continue

    folder_name = folder_fallback or ""
    name = data.get("name") or _folder_to_default_name(folder_name) or folder_name
    return ParsedModConf(
        name=name,
        title=data.get("title", ""),
        description=data.get("description", ""),
        depends=_split_dep_list(data.get("depends", "")),
        optional_depends=_split_dep_list(data.get("optional_depends", "")),
        folder_name=folder_name,
    )


def parse_mod_conf_file(path: Path) -> ParsedModConf:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    return parse_mod_conf_text(text, folder_fallback=path.parent.name)


def ensure_mod_conf_technical_name(mod_dir: Path) -> bool:
    """Align mod.conf ``name`` with the install folder (Luanti technical mod name).

    Returns True if mod.conf was updated. Used after ContentDB install (package name
    must not overwrite per-submod names in modpacks).
    """
    folder_name = mod_dir.name
    conf = mod_dir / "mod.conf"
    if not conf.is_file():
        return False
    text = conf.read_text(encoding="utf-8", errors="replace")
    parsed = parse_mod_conf_text(text, folder_fallback=folder_name)
    if parsed.name == folder_name:
        return False
    lines = text.splitlines()
    out: list[str] = []
    replaced = False
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            out.append(line)
            continue
        key, _, _val = line.partition("=")
        if key.strip() == "name":
            out.append(f"name = {folder_name}")
            replaced = True
        else:
            out.append(line)
    if not replaced:
        out.append(f"name = {folder_name}")
    conf.write_text("\n".join(out) + "\n", encoding="utf-8")
    return True


def aggregate_modpack_dependencies(mods: list[ParsedModConf]) -> tuple[list[str], list[str]]:
    """Union depends/optional_depends minus intra-pack mod names."""
    internal = {m.name for m in mods if m.name}
    hard: set[str] = set()
    optional: set[str] = set()
    for m in mods:
        for dep in m.depends:
            if dep not in internal:
                hard.add(dep)
        for dep in m.optional_depends:
            if dep not in internal:
                optional.add(dep)
    return sorted(hard), sorted(optional)


def _submod_dirs_from_zip(zf: zipfile.ZipFile, root_prefix: str) -> list[str]:
    """Directory names under root that look like mods (mod.conf + init.lua)."""
    prefix = root_prefix.rstrip("/") + "/" if root_prefix else ""
    candidates: set[str] = set()
    for name in zf.namelist():
        if name.endswith("/"):
            continue
        if not name.startswith(prefix):
            continue
        rel = name[len(prefix) :]
        if "/" not in rel:
            continue
        subdir = rel.split("/")[0]
        if subdir.startswith(".") or subdir.startswith("__"):
            continue
        candidates.add(subdir)

    mods: list[str] = []
    for sub in sorted(candidates):
        base = f"{prefix}{sub}/"
        has_init = f"{base}init.lua" in zf.namelist()
        has_conf = f"{base}mod.conf" in zf.namelist()
        if has_conf or has_init:
            mods.append(sub)
    return mods


def _zip_root_prefix(zf: zipfile.ZipFile) -> str:
    """If ZIP has single top-level folder, return it; else empty."""
    tops: set[str] = set()
    for name in zf.namelist():
        if name.endswith("/"):
            continue
        parts = name.split("/")
        if parts:
            tops.add(parts[0])
    if len(tops) == 1:
        only = next(iter(tops))
        if not only.startswith("."):
            return only
    return ""


def inspect_zip(zf: zipfile.ZipFile) -> ArchiveLayout:
    root = _zip_root_prefix(zf)
    root_prefix = f"{root}/" if root else ""
    pack_conf = f"{root_prefix}modpack.conf" if root else "modpack.conf"
    is_modpack = pack_conf in zf.namelist()

    if is_modpack:
        subdirs = _submod_dirs_from_zip(zf, root)
        mods: list[ExtractedMod] = []
        for sub in subdirs:
            conf_path = f"{root_prefix}{sub}/mod.conf"
            text = ""
            if conf_path in zf.namelist():
                text = zf.read(conf_path).decode("utf-8", errors="replace")
            parsed = parse_mod_conf_text(text, folder_fallback=sub)
            mods.append(
                ExtractedMod(
                    technical_name=parsed.name,
                    install_dir_name=sub,
                    parsed=parsed,
                    zip_prefix=f"{root_prefix}{sub}/",
                )
            )
        return ArchiveLayout(is_modpack=True, mods=mods)

    subdirs = _submod_dirs_from_zip(zf, root)
    if len(subdirs) == 1:
        sub = subdirs[0]
        conf_path = f"{root_prefix}{sub}/mod.conf"
        text = zf.read(conf_path).decode("utf-8", errors="replace") if conf_path in zf.namelist() else ""
        parsed = parse_mod_conf_text(text, folder_fallback=sub)
        return ArchiveLayout(
            is_modpack=False,
            mods=[
                ExtractedMod(
                    technical_name=parsed.name,
                    install_dir_name=sub,
                    parsed=parsed,
                    zip_prefix=f"{root_prefix}{sub}/",
                )
            ],
        )

    if len(subdirs) > 1:
        mods = []
        for sub in subdirs:
            conf_path = f"{root_prefix}{sub}/mod.conf"
            text = zf.read(conf_path).decode("utf-8", errors="replace") if conf_path in zf.namelist() else ""
            parsed = parse_mod_conf_text(text, folder_fallback=sub)
            mods.append(
                ExtractedMod(
                    technical_name=parsed.name,
                    install_dir_name=sub,
                    parsed=parsed,
                    zip_prefix=f"{root_prefix}{sub}/",
                )
            )
        return ArchiveLayout(is_modpack=True, mods=mods)

    if root:
        conf_path = f"{root}/mod.conf"
        text = zf.read(conf_path).decode("utf-8", errors="replace") if conf_path in zf.namelist() else ""
        parsed = parse_mod_conf_text(text, folder_fallback=root)
        return ArchiveLayout(
            is_modpack=False,
            mods=[
                ExtractedMod(
                    technical_name=parsed.name,
                    install_dir_name=root,
                    parsed=parsed,
                    zip_prefix=f"{root}/",
                )
            ],
        )

    return ArchiveLayout(is_modpack=False, mods=[])


def extract_mod_from_zip(zf: zipfile.ZipFile, extracted: ExtractedMod, target: Path) -> None:
    prefix = extracted.zip_prefix
    target.mkdir(parents=True, exist_ok=True)
    for member in zf.namelist():
        if not member.startswith(prefix) or member.endswith("/"):
            continue
        rel = member[len(prefix) :]
        if not rel or ".." in rel:
            continue
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(zf.read(member))