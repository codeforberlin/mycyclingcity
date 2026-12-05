# mycyclingcity — upstream mod manifest

This directory holds **only** the mod manifest and policy notes. It does **not** contain vendored mod sources.

| What | Where |
|------|--------|
| Manifest (pins, URLs, install state) | [`manifest.yaml`](manifest.yaml) |
| Live game tree | `/data/games/mcc/luanti/games/mycyclingcity` |
| MCC Luanti mods | `mcc-web/luanti_mod/` → `sync_luanti_mod.sh` |

## Install upstream mods from the manifest

```bash
cd mcc-web
./scripts/install_luanti_game_mods.sh --dry-run   # report only
./scripts/install_luanti_game_mods.sh --apply   # copy pinned / inventory mods
./scripts/install_mycyclingcity_stufe_a_mods.sh # mesecons stack + carts (legacy script)
/data/appl/mcc/mcc-web/scripts/luanti_server.sh restart
```

Set `MINETEST_GAME_MODS` to the system MTG path (default `/usr/share/luanti/games/minetest_game/mods`) when using `bundle:system` copies for unpinned MTG mods during a refresh.

## Inventory + recipe book

`sfinv` and `mtg_craftguide` are listed under `inventory:` in the manifest with a shared `pin_commit` from [minetest_game](https://github.com/luanti-org/minetest_game). Apply with `install_luanti_game_mods.sh --apply --group inventory`.