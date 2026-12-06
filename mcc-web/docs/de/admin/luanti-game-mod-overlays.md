# Spiel-Mods: MCC Locale-Overlays

## Ziel

Deutsche (oder andere) **Übersetzungen und kleine Locale-Dateien** für Upstream-Spiel-Mods versionieren im NAS-Repo, ohne den kompletten Mod zu forken.

Basis-Mod weiterhin per **ContentDB** oder **manifest.yaml** installieren; danach Overlays darüberlegen.

## Layout im Repo

`mcc-web/luanti_game/mycyclingcity/overlays/<technischer_modname>/`

- Nur geänderte Dateien (z. B. `locale/advtrains.de.po`)
- `MCC_OVERLAY.yaml` — Metadaten (Upstream-Pin, Hinweise); wird **nicht** ins Spiel kopiert
- Eintrag unter `mcc_overlays:` in [`manifest.yaml`](../../../luanti_game/mycyclingcity/manifest.yaml)

## Workflow

1. Upstream-Mod installieren (Admin **Spiel-Mods** → ContentDB oder Install-Skript).
2. Übersetzung unter `overlays/<mod>/` pflegen (Ordnername = technischer Mod-Name).
3. Anwenden:
   ```bash
   cd mcc-web
   ./scripts/apply_luanti_game_mod_overlays.sh --dry-run
   ./scripts/apply_luanti_game_mod_overlays.sh
   ```
4. Luanti-Server neu starten (Admin Control oder `luanti_server.sh restart`).
5. Im Spiel testen (Sprache DE, ggf. `/help` / Mod-UI).

Nach **ContentDB-Update** des Basis-Pakets: Basis neu installieren, dann Overlay-Skript erneut ausführen (Admin zeigt bei Overlay-Mods einen Hinweis).

Details zum Anlegen neuer Overlays und zur Arbeit mit Cursor: Abschnitt **Neuer Mod / Cursor-Workflow**.

## Neuer Mod / Cursor-Workflow

### Wann ein Overlay nötig ist

- **Oft kein MCC-Overlay:** Der Upstream-Mod liefert ein ausreichendes `locale/*.de.po` mit (z. B. viele AdvTrains-Nebenmods). Dann reicht ContentDB-Install; nach Updates ggf. nur `apply_luanti_game_mod_overlays.sh`, falls ihr für andere Mods bereits Overlays habt.
- **Overlay im Repo pflegen**, wenn mindestens eines zutrifft:
  - kein brauchbares Deutsch in den Upstream-Locale-Dateien;
  - bewusst abweichende MCC-Formulierungen;
  - Shop oder Registry zeigen weiterhin englische Anzeigenamen trotz Spielsprache DE;
  - ihr wollt Übersetzungen versionieren und nach jedem ContentDB-Reinstall wieder darauflegen (ohne Host-Ordner von Hand zu editieren).

**Source of Truth** ist immer das **NAS-Mono-Repo** (`mcc-web/luanti_game/…`), nicht der Produktiv-Host. Deploy-Richtung: **Repo → Server** (rsync, Release, `deploy_production.py`). Locale-Dateien vom Server zurück ins Git spiegeln ist kein vorgesehener Workflow.

### Neuen Overlay-Ordner anlegen (manuell)

Technischer Mod-Name = Ordnername unter `games/mycyclingcity/mods/` (z. B. `advtrains_interlocking`).

```text
mcc-web/luanti_game/mycyclingcity/overlays/<technical_name>/
  MCC_OVERLAY.yaml
  locale/<name>.de.po
```

- **`MCC_OVERLAY.yaml`:** Metadaten (Upstream-Pin, Hinweise); Vorlage: [`overlays/advtrains/MCC_OVERLAY.yaml`](../../../luanti_game/mycyclingcity/overlays/advtrains/MCC_OVERLAY.yaml).
- **`.de.po`:** Dateiname entspricht oft dem `name` aus `mod.conf`, nicht zwingend dem Ordnernamen — bei AdvTrains-Overlays in diesem Repo die bestehenden Beispiele vergleichen.
- **Optional, empfohlen:** Eintrag unter `mcc_overlays:` in [`manifest.yaml`](../../../luanti_game/mycyclingcity/manifest.yaml).

Den Inhalt der `.po` legt ihr im Repo an (siehe Cursor unten). Einmalig dürft ihr eine Upstream-Datei vom DEV-Host als **Referenz** lesen; dauerhafte Pflege gehört in git.

### Übersetzungen mit Cursor

- Arbeit in **Cursor im NAS-Checkout**, nicht dauerhaft in `/data/games/.../mods/` auf dem Host.
- Typische Quellen für englische Texte: Upstream-`msgid` in `.po`/`.en.po`, installierte Mod-Locale auf DEV (Stichprobe), Einträge in der Item-Registry, fehlende Shop-Labels nach Sync.
- **Im Spiel (gettext):** `msgid` / `msgstr` in der Overlay-`.po`. Luanti/AdvTrains laden `.po` zur Laufzeit.
- **Im MCC-Shop (AdvTrains):** zusätzlich [`advtrains_shop_de.yaml`](../../../luanti_game/mycyclingcity/advtrains_shop_de.yaml) für Item-Namen und wiederkehrende englische Titel (z. B. viele Signal-Varianten mit gleichem EN-Text).

Im MCC-Code ist **keine** externe Übersetzungs-API angebunden (kein DeepL/Google o. Ä.). Die Texte entstehen durch redaktionelle Pflege bzw. KI-Unterstützung in Cursor; Qualität durch Stichproben im Spiel und im Shop prüfen.

### Kindgerechte Texte (MCC)

Für Overlays und AdvTrains-Shop (`advtrains_shop_de.yaml`) gilt:

- **Du**-Form, kurze Tooltips, Alltagswörter (z. B. „Gleis“, „Hauptsignal“, „Dampflok“).
- Kein Fachjargon in Item-Namen (keine „orthogonalen Gleiskreuzungen“ in der Schnellinfo).
- Sensibles (Panzer, Raketen) neutral als Spielzeug/Deko kennzeichnen, wo es nur Deko ist.

### Deploy und Verifikation

**DEV**

1. Änderungen unter `luanti_game/` ins deployete `mcc-web`-Verzeichnis syncen (falls Container nicht das NAS mountet).
2. `./scripts/apply_luanti_game_mod_overlays.sh`
3. Luanti-Server neu starten.
4. Sprache DE im Client; Shop-Tabs stichprobenartig prüfen.

**Produktion**

Release bzw. `deploy_production.py` — derselbe Overlay-Apply läuft dort ebenfalls, wenn `luanti_game/mycyclingcity/overlays/` im Paket enthalten ist.

**Shop DE-Labels:** siehe Abschnitt „Shop DE-Labels (AdvTrains)“.

### Nach ContentDB-Update eines Overlay-Mods

1. Mod in Admin **Spiel-Mods** aktualisieren/installieren.
2. Overlays anwenden (geschieht u. a. automatisch nach Install; bei Bedarf Skript manuell).
3. Prüfen, ob Upstream **neue** `msgid` hat → Overlay-`.po` im Repo ergänzen, erneut deployen, Luanti neu starten.

### Bewusst nicht vorgesehen

- Eine Admin-GUI, die auf dem Server Overlay-Dateien erzeugt oder ins Repo zurückschreibt.
- Pflicht, jede Upstream-`.de.po` vollständig ins Git zu spiegeln — sinnvoll nur, wenn ihr Upstream-DE bewusst „einfrieren“ oder anpassen wollt (Beispiel im Repo: großes Interlocking-Overlay). Sonst reichen Deltas, Kernmod-Locale und Shop-YAML.

## AdvTrains-Beispiel

Pilot: [`overlays/advtrains/locale/advtrains.de.po`](../../../luanti_game/mycyclingcity/overlays/advtrains/locale/advtrains.de.po) auf Basis von Upstream-Release `orwell/advtrains` (Pin in Manifest).

Luanti/AdvTrains nutzen gettext: nach dem Anwenden erzeugt `apply_luanti_game_mod_overlays.sh` (falls `msgfmt` vorhanden) `locale/de/LC_MESSAGES/*.mo`. **Ohne gültige `.po`-Syntax** (besonders: kein Kommentar zwischen `msgid ""` und `msgstr ""` im Dateikopf) fehlen deutsche Texte u. a. in **`/help`**.

Chat-Befehle: `core.get_translator` / `S("…")` im Mod-Code + Eintrag in `locale/*.de.tr` oder `.po`.

## Admin-GUI

Unter **Luanti → Spiel-Mods** zeigt die Spalte **Quelle** bei Overlay-Mods „MCC Locale-Overlay“ bzw. den Zusatz **(Locale-Overlay)**.

## Shop DE-Labels (AdvTrains)

1. Overlays anwenden (`apply_luanti_game_mod_overlays.sh`), Luanti neu starten.
2. **Registry vom Server aktualisieren** (optional, für deutsche `description` in der Registry).
3. Shop Ops → **DE-Labels reparieren** — nutzt jetzt auch `*.de.po` unter `MCC_LUANTI_LOCALE_ROOT` und `advtrains_shop_de.yaml` für die AdvTrains-Kategorie.

Alternativ:

```bash
# Einzelne Kategorie:
python manage.py sync_luanti_shop_labels --category-slug advtrains --overwrite
# Alle AdvTrains-Shop-Tabs:
python manage.py sync_luanti_shop_labels --all-advtrains-categories --overwrite
```

Auf DEV typischerweise: `./scripts/mcc-docker.sh manage sync_luanti_shop_labels --all-advtrains-categories --overwrite`

## Lizenz

Upstream-Lizenzen im Mod-Ordner unverändert lassen. Eigene Übersetzungen im Overlay sind MCC-Arbeit (AGPL-Repo). Bei AGPL-Mods (AdvTrains) Änderungen im Repo versionieren, nicht nur auf dem Host editieren.