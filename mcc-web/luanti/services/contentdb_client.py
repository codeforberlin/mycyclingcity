# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from django.conf import settings

from luanti.services.luanti_engine_version import get_luanti_engine_version_for_contentdb


class ContentDbError(Exception):
    pass


@dataclass(frozen=True)
class ContentDbPackageRef:
    author: str
    name: str
    release: int | None = None
    title: str = ""
    short_description: str = ""


def _base_url() -> str:
    return str(getattr(settings, "MCC_CONTENTDB_BASE_URL", "https://content.luanti.org")).rstrip(
        "/"
    )


def _timeout() -> int:
    return int(getattr(settings, "MCC_CONTENTDB_TIMEOUT", 30))


def _hide_flags() -> tuple[str, ...]:
    flags = getattr(settings, "MCC_CONTENTDB_HIDE_FLAGS", ("nonfree",))
    return tuple(flags) if flags else ()


def _request(
    path: str,
    *,
    params: dict[str, str] | None = None,
    accept_bytes: bool = False,
) -> Any:
    query = urllib.parse.urlencode(params or {})
    url = f"{_base_url()}{path}"
    if query:
        url = f"{url}?{query}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "MyCyclingCity-LuantiAdmin/1.0",
            "Accept": "application/json" if not accept_bytes else "*/*",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=_timeout()) as resp:
            data = resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise ContentDbError(f"HTTP {exc.code}: {body[:500]}") from exc
    except urllib.error.URLError as exc:
        raise ContentDbError(str(exc)) from exc
    if accept_bytes:
        return data
    if not data:
        return None
    try:
        return json.loads(data.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise ContentDbError("Invalid JSON from ContentDB") from exc


def search_mods(
    q: str,
    *,
    engine_version: str | None = None,
    limit: int = 25,
) -> list[ContentDbPackageRef]:
    q = (q or "").strip()
    if len(q) < 2:
        return []
    engine_version = engine_version or get_luanti_engine_version_for_contentdb()
    params: list[tuple[str, str]] = [
        ("type", "mod"),
        ("q", q),
        ("engine_version", engine_version),
        ("fmt", "short"),
        ("limit", str(limit)),
    ]
    for flag in _hide_flags():
        params.append(("hide", flag))
    query = urllib.parse.urlencode(params)
    payload = _request(f"/api/packages/?{query}")
    if not isinstance(payload, list):
        return []
    out: list[ContentDbPackageRef] = []
    for row in payload:
        if not isinstance(row, dict):
            continue
        out.append(
            ContentDbPackageRef(
                author=str(row.get("author") or ""),
                name=str(row.get("name") or ""),
                release=int(row["release"]) if row.get("release") else None,
                title=str(row.get("title") or ""),
                short_description=str(row.get("short_description") or ""),
            )
        )
    return out


def package_detail(author: str, name: str) -> dict[str, Any]:
    author = (author or "").strip()
    name = (name or "").strip()
    if not author or not name:
        raise ContentDbError("author and name required")
    payload = _request(f"/api/packages/{urllib.parse.quote(author)}/{urllib.parse.quote(name)}/")
    if isinstance(payload, dict) and payload.get("success") is False:
        raise ContentDbError(payload.get("description") or "Not found")
    if not isinstance(payload, dict):
        raise ContentDbError("Unexpected package detail response")
    return payload


def latest_release_id(author: str, name: str) -> int | None:
    detail = package_detail(author, name)
    release = detail.get("release")
    return int(release) if release else None


def hard_dependency_packages(author: str, name: str) -> list[ContentDbPackageRef]:
    author = (author or "").strip()
    name = (name or "").strip()
    payload = _request(
        f"/api/packages/{urllib.parse.quote(author)}/{urllib.parse.quote(name)}/dependencies/",
        params={"only_hard": "1"},
    )
    if not isinstance(payload, dict):
        return []
    key = f"{author}/{name}"
    items = payload.get(key) or []
    out: list[ContentDbPackageRef] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict) or item.get("is_optional"):
            continue
        mod_name = str(item.get("name") or "")
        packages = item.get("packages") or []
        chosen = ""
        for pkg in packages:
            if not isinstance(pkg, str):
                continue
            if pkg.split("/")[-1] == mod_name:
                chosen = pkg
                break
        if not chosen and packages:
            chosen = str(packages[0])
        if not chosen or "/" not in chosen:
            continue
        dep_author, dep_name = chosen.split("/", 1)
        if chosen in seen:
            continue
        seen.add(chosen)
        rel = latest_release_id(dep_author, dep_name)
        out.append(
            ContentDbPackageRef(
                author=dep_author,
                name=dep_name,
                release=rel,
                title=dep_name,
            )
        )
    return out


def resolve_install_plan(
    author: str,
    name: str,
    *,
    release_id: int | None = None,
) -> list[ContentDbPackageRef]:
    """Root package plus hard dependencies (recursive, stable order)."""
    ordered: list[ContentDbPackageRef] = []
    visited: set[str] = set()

    def add_pkg(a: str, n: str, rel: int | None) -> None:
        key = f"{a}/{n}"
        if key in visited:
            return
        visited.add(key)
        for dep in hard_dependency_packages(a, n):
            add_pkg(dep.author, dep.name, dep.release)
        if rel is None:
            rel = latest_release_id(a, n)
        detail = package_detail(a, n)
        ordered.append(
            ContentDbPackageRef(
                author=a,
                name=n,
                release=rel,
                title=str(detail.get("title") or n),
                short_description=str(detail.get("short_description") or ""),
            )
        )

    root_rel = release_id
    if root_rel is None:
        root_rel = latest_release_id(author, name)
    add_pkg(author, name, root_rel)
    return ordered


def download_release(author: str, name: str, release_id: int) -> bytes:
    """Fetch release ZIP (public CDN redirect, not under /api/)."""
    max_bytes = int(getattr(settings, "MCC_CONTENTDB_MAX_DOWNLOAD_BYTES", 32 * 1024 * 1024))
    path = (
        f"/packages/{urllib.parse.quote(author)}/{urllib.parse.quote(name)}"
        f"/releases/{int(release_id)}/download/"
    )
    data = _request(path, accept_bytes=True)
    if not isinstance(data, (bytes, bytearray)):
        raise ContentDbError("Empty download")
    if len(data) > max_bytes:
        raise ContentDbError(f"ZIP exceeds limit ({max_bytes} bytes)")
    return bytes(data)


def resolve_package_by_mod_name(mod_name: str) -> ContentDbPackageRef | None:
    """Find a ContentDB mod package whose technical mod name matches mod_name."""
    mod_name = (mod_name or "").strip()
    if not mod_name:
        return None
    engine_version = get_luanti_engine_version_for_contentdb()
    params: list[tuple[str, str]] = [
        ("type", "mod"),
        ("q", mod_name),
        ("engine_version", engine_version),
        ("fmt", "short"),
        ("limit", "20"),
    ]
    for flag in _hide_flags():
        params.append(("hide", flag))
    query = urllib.parse.urlencode(params)
    payload = _request(f"/api/packages/?{query}")
    if not isinstance(payload, list):
        return None

    candidates: list[ContentDbPackageRef] = []
    for row in payload:
        if not isinstance(row, dict):
            continue
        pkg_name = str(row.get("name") or "")
        candidates.append(
            ContentDbPackageRef(
                author=str(row.get("author") or ""),
                name=pkg_name,
                release=int(row["release"]) if row.get("release") else None,
                title=str(row.get("title") or ""),
                short_description=str(row.get("short_description") or ""),
            )
        )

    exact = [c for c in candidates if c.name == mod_name]
    pool = exact or candidates
    for ref in pool:
        try:
            detail = package_detail(ref.author, ref.name)
        except ContentDbError:
            continue
        ok, _hint = game_supports_mtg_or_any(detail)
        if ok:
            rel = ref.release or latest_release_id(ref.author, ref.name)
            return ContentDbPackageRef(
                author=ref.author,
                name=ref.name,
                release=rel,
                title=ref.title or str(detail.get("title") or ref.name),
                short_description=ref.short_description
                or str(detail.get("short_description") or ""),
            )
    if pool:
        ref = pool[0]
        rel = ref.release or latest_release_id(ref.author, ref.name)
        return ContentDbPackageRef(
            author=ref.author,
            name=ref.name,
            release=rel,
            title=ref.title,
            short_description=ref.short_description,
        )
    return None


def game_supports_mtg_or_any(detail: dict[str, Any]) -> tuple[bool, str]:
    """Heuristic: warn when package does not list Minetest Game / generic support."""
    supports = detail.get("game_support") or []
    if not supports:
        return True, ""
    for row in supports:
        if not isinstance(row, dict):
            continue
        game = row.get("game") or {}
        g_author = str(game.get("author") or "")
        g_name = str(game.get("name") or "").lower()
        if row.get("supports") and (
            g_name in ("minetest", "minetest_game")
            or g_author.lower() == "minetest"
        ):
            return True, ""
    names = []
    for row in supports[:4]:
        game = (row or {}).get("game") or {}
        if game.get("title"):
            names.append(str(game["title"]))
    hint = ", ".join(names) if names else "unbekannt"
    return False, hint