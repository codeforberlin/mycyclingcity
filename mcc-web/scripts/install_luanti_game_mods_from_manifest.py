#!/usr/bin/env python3
# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Install upstream mycyclingcity game mods from luanti_game/mycyclingcity/manifest.yaml."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
MCC_WEB_DIR = SCRIPT_DIR.parent
DEFAULT_MANIFEST = MCC_WEB_DIR / "luanti_game" / "mycyclingcity" / "manifest.yaml"
DEFAULT_GAME_MODS = Path("/data/games/mcc/luanti/games/mycyclingcity/mods")
DEFAULT_MTG_MODS = Path("/usr/share/luanti/games/minetest_game/mods")
MTG_REPO = "https://github.com/luanti-org/minetest_game.git"


def load_manifest(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def clone_git(repo: str, commit: str | None, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest)
    if commit:
        subprocess.run(
            ["git", "clone", "--depth", "1", repo, str(dest)],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(dest), "fetch", "origin", commit, "--depth", "1"],
            check=True,
        )
        subprocess.run(["git", "-C", str(dest), "checkout", commit], check=True)
    else:
        subprocess.run(
            ["git", "clone", "--depth", "1", repo, str(dest)],
            check=True,
        )


def copy_tree(src: Path, dst: Path, apply: bool) -> None:
    if not src.is_dir():
        raise FileNotFoundError(src)
    print(f"  {'COPY' if apply else 'WOULD COPY'} {src} -> {dst}")
    if apply:
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst)


def install_mtg_mod(
    *,
    mod_name: str,
    subpath: str,
    pin: str | None,
    mtg_mods: Path,
    game_mods: Path,
    cache: Path,
    apply: bool,
) -> None:
    if pin:
        repo_dir = cache / f"minetest_game_{pin[:12]}"
        if apply:
            if not repo_dir.is_dir():
                clone_git(MTG_REPO, pin, repo_dir)
            src = repo_dir / subpath if subpath.startswith("mods/") else repo_dir / "mods" / mod_name
        else:
            print(
                f"  WOULD FETCH {MTG_REPO} @ {pin} -> {subpath} -> {game_mods / mod_name}"
            )
            return
    else:
        src = mtg_mods / mod_name
    copy_tree(src, game_mods / mod_name, apply)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--game-mods", type=Path, default=DEFAULT_GAME_MODS)
    parser.add_argument("--mtg-mods", type=Path, default=DEFAULT_MTG_MODS)
    parser.add_argument(
        "--group",
        choices=("inventory", "all-pinned"),
        default=None,
        help="Only install a manifest section (default: inventory only when --apply)",
    )
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    apply = args.apply and not args.dry_run
    group = args.group or ("inventory" if apply else None)

    if not args.manifest.is_file():
        print(f"Manifest not found: {args.manifest}", file=sys.stderr)
        return 1

    data = load_manifest(args.manifest)
    cache = Path(tempfile.gettempdir()) / "mcc_luanti_game_mod_cache"

    print(f"Manifest: {args.manifest}")
    print(f"Target:   {args.game_mods}")
    print(f"Mode:     {'apply' if apply else 'dry-run/report'}")
    if group:
        print(f"Group:    {group}")

    inventory = data.get("inventory") or []
    if group in (None, "inventory", "all-pinned"):
        for entry in inventory:
            pin = entry.get("pin_commit")
            if group == "inventory" and not pin:
                continue
            if group == "all-pinned" and not pin:
                continue
            upstream = entry.get("upstream") or {}
            path = upstream.get("path") or f"mods/{entry['name']}"
            print(f"Mod {entry['name']} (inventory) pin={pin or 'none'}")
            try:
                install_mtg_mod(
                    mod_name=entry["name"],
                    subpath=path,
                    pin=pin,
                    mtg_mods=args.mtg_mods,
                    game_mods=args.game_mods,
                    cache=cache,
                    apply=apply,
                )
            except FileNotFoundError as exc:
                print(f"  SKIP missing source: {exc}", file=sys.stderr)

    if group is None and not apply:
        print("\nOther manifest sections (mtg_bundled, git_bundled): listed in manifest.yaml")
        print("Use install_mycyclingcity_stufe_a_mods.sh for mesecons/carts until pins are set.")
        print("Run with --apply --group inventory to install sfinv + mtg_craftguide.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())