# mycyclingcity — upstream mod manifest

This directory holds the mod **manifest**, **locale overlays**, and policy notes — not full upstream mod trees.

| What | Where |
|------|--------|
| Manifest (pins, URLs, install state) | [`manifest.yaml`](manifest.yaml) |
| MCC locale overlays (partial files only) | [`overlays/<mod>/`](overlays/) |
| Live game tree | `/data/games/mcc/luanti/games/mycyclingcity` |
| MCC Luanti mods | `mcc-web/luanti_mod/` → `sync_luanti_mod.sh` |
| ContentDB installs (audit DB) | Django Admin → Luanti → **Spiel-Mods** (`LuantiGameMod`) |

The manifest remains the curated source for **pins** and MTG/git bundles. ContentDB installations are tracked primarily in the database (`contentdb_*`, install log); export to `manifest.yaml` is optional follow-up.

## Install upstream mods from the manifest

```bash
cd mcc-web
./scripts/install_luanti_game_mods.sh --dry-run   # report only
./scripts/install_luanti_game_mods.sh --apply   # copy pinned / inventory mods
./scripts/install_mycyclingcity_stufe_a_mods.sh # mesecons stack + carts (legacy script)
/data/appl/mcc/mcc-web/scripts/luanti_server.sh restart
```

Set `MINETEST_GAME_MODS` to the system MTG path (default `/usr/share/luanti/games/minetest_game/mods`) when using `bundle:system` copies for unpinned MTG mods during a refresh.

## MCC locale overlays

Upstream mods (ContentDB, manifest git copy, …) stay unmodified on disk until you **overlay** MCC-owned files from git:

```text
overlays/
  advtrains/
    MCC_OVERLAY.yaml    # metadata only (not copied to the game)
    locale/advtrains.de.po
```

Registry: `mcc_overlays:` in [`manifest.yaml`](manifest.yaml). Apply after every upstream reinstall:

```bash
cd mcc-web
./scripts/apply_luanti_game_mod_overlays.sh --dry-run
./scripts/apply_luanti_game_mod_overlays.sh
```

Also runs automatically after ContentDB install (Admin), `deploy_production.py` (when `overlays/` exists), and `luanti_server.sh start` (before server boot).

AdvTrains loads `.po` at runtime (no `.mo` required). Optional: `msgfmt` is used when available.

See [`docs/de/admin/luanti-game-mod-overlays.md`](../../docs/de/admin/luanti-game-mod-overlays.md).

## Inventory + recipe book

`sfinv` and `mtg_craftguide` are listed under `inventory:` in the manifest with a shared `pin_commit` from [minetest_game](https://github.com/luanti-org/minetest_game). Apply with `install_luanti_game_mods.sh --apply --group inventory`.