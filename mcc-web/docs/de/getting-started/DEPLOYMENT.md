# Deployment-Anleitung

Diese Anleitung erklärt, wie Sie ein Deployment-Archiv erstellen und die MCC-Web-Anwendung in der Produktion bereitstellen.

## Übersicht

Der Deployment-Prozess besteht aus zwei Hauptschritten:

1. **Deployment-Archiv erstellen**: Alle notwendigen Dateien in ein tar.gz-Archiv packen
2. **In Produktion bereitstellen**: Das Produktionssystem initialisieren oder aktualisieren

## Schritt 1: Deployment-Archiv erstellen

Verwenden Sie `utils/create_deployment_archive.py`, um ein Deployment-Paket zu erstellen.

### Verwendung

```bash
# Grundlegende Verwendung (erstellt Archiv im Projektverzeichnis)
python utils/create_deployment_archive.py

# Ausgabeverzeichnis angeben
python utils/create_deployment_archive.py -o /pfad/zum/ausgabe

# Oder direkt ausführen
./utils/create_deployment_archive.py
```

### Was enthalten ist

Das Archiv enthält:
- Alle Python-Quelldateien
- Templates
- Statische Dateiquellen (nicht `staticfiles/` - wird auf dem Server generiert)
- Datenbank-Migrationen
- Übersetzungsdateien (`.po` Dateien)
- `requirements.txt`
- `manage.py`
- Konfigurationsdateien
- README und Dokumentation

### Was ausgeschlossen ist

Das Archiv schließt automatisch aus:
- `__pycache__/` Verzeichnisse
- `staticfiles/` (wird auf dem Server generiert)
- `media/` (benutzergenerierte Inhalte)
- Datenbankdateien (`data/db.sqlite3*`)
- Virtuelle Umgebungen
- IDE-Dateien
- Testdateien und Coverage-Reports
- Git-Repository

**Hinweis:** Kompilierte Übersetzungsdateien (`.mo`) im `locale/` Verzeichnis werden **eingeschlossen**, da sie in der Entwicklung kompiliert werden und in die Produktion bereitgestellt werden.

### Archiv-Benennung

Archive werden benannt: `mcc-web-deployment-{version}-{timestamp}.tar.gz`

Die Version wird bestimmt aus:
1. `version.txt` Datei (falls vorhanden)
2. Git-Tag/describe (Fallback)
3. "dev" (wenn keines verfügbar ist)

### version.txt generieren

Sie können `version.txt` automatisch generieren mit:

```bash
# Automatisch von Git erkennen
python utils/generate_version.py
# Oder mit make
make version

# Spezifische Version setzen
python utils/generate_version.py --version 1.2.3

# Aktuellen Git-Tag verwenden (wenn HEAD auf einem Tag ist)
python utils/generate_version.py --tag

# version.txt entfernen (Fallback zu git describe)
python utils/generate_version.py --clean
# Oder mit make
make version-clean
```

## Schritt 2: In Produktion bereitstellen

Verwenden Sie `utils/deploy_production.py`, um die Anwendung auf dem Produktionsserver bereitzustellen.

### Voraussetzungen

1. **Datenverzeichnisse in `/data/var/mcc` erstellen:**
   
   **Produktion:**
   Die folgenden Verzeichnisse müssen in `/data/var/mcc` angelegt werden:
   ```bash
   # Basisverzeichnis erstellen
   mkdir -p /data/var/mcc
   
   # Unterverzeichnisse erstellen
   mkdir -p /data/var/mcc/db          # Datenbank
   mkdir -p /data/var/mcc/logs       # Log-Dateien
   mkdir -p /data/var/mcc/tmp         # Temporäre Dateien (PID-Dateien)
   mkdir -p /data/var/mcc/staticfiles # Statische Dateien
   mkdir -p /data/var/mcc/media       # Media-Dateien (hochgeladene Inhalte)
   mkdir -p /data/var/mcc/backups    # Datenbank-Backups
   ```
   
   **Hinweis:** Die Verzeichnisse werden mit dem konfigurierten Benutzeraccount erstellt, der die Anwendung startet.

2. Das Deployment-Archiv auf dem Produktionsserver extrahieren

3. Python virtuelle Umgebung einrichten:
   
   **Produktion:**
   Das virtuelle Umgebung liegt außerhalb der Software in `/data/appl/mcc/venv`:
   ```bash
   # Falls noch nicht vorhanden, erstellen:
   python3 -m venv /data/appl/mcc/venv
   
   # Virtuelle Umgebung aktivieren:
   source /data/appl/mcc/venv/bin/activate
   
   # Pip aktualisieren (empfohlen):
   pip install --upgrade pip
   ```
   
   **Entwicklung:**
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   ```
4. Abhängigkeiten installieren:
   ```bash
   pip install -r requirements.txt
   ```

### Verwendung

```bash
# Vollständiges Deployment (empfohlen)
python utils/deploy_production.py

# Backup überspringen (nicht empfohlen für Produktion)
python utils/deploy_production.py --skip-backup

# Statische Dateien vor dem Sammeln löschen
python utils/deploy_production.py --clear-static

# Statische Dateien-Sammlung überspringen (wenn bereits durchgeführt)
python utils/deploy_production.py --skip-static

# Übersetzungskompilierung überspringen
python utils/deploy_production.py --skip-compilemessages
```

### Was das Script macht

Das Deployment-Script führt die folgenden Schritte in dieser Reihenfolge aus:

1. **Python-Abhängigkeiten**: `pip install -r requirements.txt` (Host-venv)
2. **Django-Umgebungsprüfung**
3. **Docker-Infrastruktur**: `mcc-docker.sh start` für **postgres** und **redis**; auf **cbm-srv1** danach **Image-Build** (kein Bind-Mount)
4. **Datenbank-Backup** (Host oder `mcc-docker.sh manage run_backup_mcc` auf cbm-srv1)
5. **Migration** (`manage migrate` im Container auf cbm-srv1 — nicht Host-`127.0.0.1`)
6. **Statische Dateien** (`collectstatic` im Container auf cbm-srv1)
7. **Media-Verzeichnisse**
8. **Übersetzungen** (`compilemessages`, optional)
9. **Luanti-Mod-Sync** (NAS/rsync)
10. **Luanti-Symlinks** im Spieleverzeichnis
11. **Docker-Anwendung**: `mcc-docker.sh start` (voller Stack) und **restart** von **web**/**asgi**
12. **Luanti-Spielserver**: `luanti_server.sh restart`
13. **Validierung**

### Sicherheitsfunktionen

- **Automatisches Backup**: Datenbank wird vor jeder Migration gesichert
- **Fehlerbehandlung**: Script stoppt bei kritischen Fehlern
- **Validierung**: Prüfungen werden nach dem Deployment durchgeführt
- **Benutzerbestätigung**: Fordert Bestätigung an, wenn Backup fehlschlägt

### Befehlszeilen-Optionen

| Option | Beschreibung |
|--------|-------------|
| `--project-dir DIR` | Projektverzeichnis (Standard: aktuelles Verzeichnis) |
| `--skip-backup` | Datenbank-Backup überspringen (nicht empfohlen) |
| `--skip-static` | Statische Dateien-Sammlung überspringen |
| `--skip-compilemessages` | Übersetzungskompilierung überspringen |
| `--clear-static` | Vorhandene statische Dateien vor dem Sammeln löschen |
| `--fake-initial` | Initiale Migrationen als angewendet markieren, ohne sie auszuführen |
| `--skip-docker` | Keine Docker-Schritte (nur Host; danach manuell `mcc-web.sh restart`) |
| `--docker-build` | Vor Start `mcc-docker.sh build` (Prod ohne Code-Bind-Mount) |
| `--skip-luanti-mods` | Kein Mod-Sync und keine Symlinks |
| `--skip-luanti-server-restart` | Kein `luanti_server.sh restart` |

## Vollständiger Deployment-Workflow

### Auf dem Entwicklungsrechner

```bash
# 1. Deployment-Archiv erstellen
python utils/create_deployment_archive.py

# 2. Archiv auf Produktionsserver übertragen
scp mcc-web-deployment-*.tar.gz benutzer@produktions-server:/tmp/
```

### Auf dem Produktionsserver

**Wichtig:** Stellen Sie sicher, dass die virtuelle Umgebung bereits eingerichtet ist (siehe Voraussetzungen oben).

```bash
# 1. In das Basisverzeichnis wechseln
cd /data/appl/mcc

# 2. Archiv extrahieren (erstellt ein Verzeichnis wie mcc-web-1.2.3)
tar xzf /tmp/mcc-web-deployment-*.tar.gz

# 3. Symbolischen Link setzen, damit mcc-web auf die aktuelle Version zeigt
# (Alten Link entfernen, falls vorhanden)
rm -f mcc-web
ln -s mcc-web-* mcc-web

# 4. In das Anwendungsverzeichnis wechseln
cd mcc-web

# 5. Deployment-Script ausführen (venv-Python; Pflicht nach jedem Release)
# Enthält ab 1.8.x: pip install, Docker postgres/redis, migrate, static, Luanti-Mod-Sync,
# mcc-docker.sh start/restart (web/asgi), luanti_server.sh restart
cd /data/appl/mcc/mcc-web
/data/appl/mcc/venv/bin/python utils/deploy_production.py

# Prod ohne Code-Bind-Mount (z. B. cbm-srv1): Images neu bauen
# /data/appl/mcc/venv/bin/python utils/deploy_production.py --docker-build

# Nur bei Host-Gunicorn ohne Docker:
# /data/appl/mcc/venv/bin/python utils/deploy_production.py --skip-docker
# ./scripts/mcc-web.sh restart
```

### Luanti-Mods

| Ort | Inhalt |
|-----|--------|
| NAS-Dev (Git) | `mcc-web/luanti_mod/` — Entwicklung in Cursor |
| PROD | **`/data/appl/mcc/mcc-web/luanti_mod/`** — echte Mod-Dateien (rsync beim Deploy) |
| Luanti | **`/data/games/mcc/luanti/games/mycyclingcity/mods/`** — `mcc_*` als **Kopien** (Prod-Default) oder Symlinks auf `…/mcc-web/luanti_mod/mcc_*` (DEV) |

`deploy_production.py` führt `scripts/sync_luanti_mod.sh` (NAS → `mcc-web/luanti_mod`) und danach `link_luanti_mods.sh` aus (`MCC_LUANTI_MODS_DEPLOY_MODE=copy` wenn `/data/games/mcc/luanti` existiert). `luanti_server.sh` aktualisiert die Spiel-Mods beim Start erneut.

Quelle überschreiben: `MCC_LUANTI_MODS_SYNC_SRC=/pfad/nas/.../mcc-web/luanti_mod`

Manuell:

```bash
MCC_WEB_DIR=/data/appl/mcc/mcc-web /data/appl/mcc/mcc-web/scripts/sync_luanti_mod.sh
MCC_WEB_DIR=/data/appl/mcc/mcc-web /data/appl/mcc/mcc-web/scripts/link_luanti_mods.sh
```

## Einmaliger Wechsel SQLite → PostgreSQL

Für den **einmaligen** Datenbankwechsel (nicht für normale Releases) steht ein eigenes Management-Command bereit. Es behebt typische Altlasten automatisch:

- Gruppenrechte auf verschobene Event-Modelle (`api.event`, `api.groupeventstatus`, …) werden auf `eventboard.*` umgebogen
- Historische Content-Types für alte Admin-Logzeilen (ehem. `api.*` Event-Modelle, `mgmt.applicationlog`, `game.session`)
- `django_session`-Zeilen werden direkt aus SQLite ergänzt (stehen nicht im `dumpdata`)
- PostgreSQL-FKs werden während `loaddata` aufgeschoben; Modell-Signale werden stummgeschaltet

**Voraussetzung venv (einmalig nach Upgrade auf 1.8.x):**

```bash
/data/appl/mcc/venv/bin/pip install -r /data/appl/mcc/mcc-web/requirements.txt
```

(`deploy_production.py` führt diesen Schritt ab 1.8.0 standardmäßig mit aus. Für PostgreSQL werden u. a. `psycopg[binary]` und `channels-redis` benötigt.)

**Vorbereitung (ohne PostgreSQL zu löschen):**

```bash
cd /data/appl/mcc/mcc-web
source /data/appl/mcc/venv/bin/activate
# Solange die .env noch sqlite nutzt, reicht das. Sonst einmalig:
# DB_ENGINE=sqlite python manage.py import_sqlite_to_postgres --prepare-only
export DB_ENGINE=postgresql   # wenn .env bereits postgresql und psycopg installiert ist
python manage.py import_sqlite_to_postgres --prepare-only
```

**Cutover (Gunicorn vorher stoppen, Postgres/Redis laufen):**

```bash
/data/appl/mcc/mcc-web/scripts/mcc-web.sh stop
python manage.py import_sqlite_to_postgres --confirm
/data/appl/mcc/mcc-web/scripts/mcc-web.sh restart
```

Vor dem Import wird eine Kopie der SQLite-Datei unter `DATA_DIR/backups/migration/` angelegt. Das bereinigte JSON liegt dort als `mcc-import.json`. Normale Deployments nutzen weiter `utils/deploy_production.py` mit `manage.py migrate` — **ohne** vollständigen Daten-Neulade.

## Wichtige Hinweise

### Datenbank-Backups

- Backups werden im `backups/` Verzeichnis im Projektverzeichnis gespeichert
- Mehrere Backups für Rollback-Fähigkeit behalten
- Automatische Backup-Rotation implementieren

### Statische Dateien

- Statische Dateien **müssen** auf dem Produktionsserver gesammelt werden
- Das `staticfiles/` Verzeichnis wird von Apache bedient, nicht von Django
- Verwenden Sie `--clear-static`, wenn Sie alte statische Dateien entfernen möchten

### Media-Dateien

- Das `media/` Verzeichnis enthält benutzergenerierte Inhalte
- **Niemals** `media/` während des Deployments überschreiben
- Sicherstellen, dass Media-Dateien separat gesichert werden

### Umgebungsvariablen

**Produktion:**
Die `.env` Datei liegt außerhalb der Software in `/data/appl/mcc/.env`

**Entwicklung:**
Die `.env` Datei kann im Projektverzeichnis (`mcc-web/.env`) oder individuell konfiguriert sein.

Stellen Sie sicher, dass diese Umgebungsvariablen gesetzt sind (über `.env` Datei oder System):

- `SECRET_KEY`: Django Secret Key
- `DEBUG`: Auf `False` für Produktion setzen
- `ALLOWED_HOSTS`: Komma-separierte Liste erlaubter Hostnamen
- `CSRF_TRUSTED_ORIGINS`: HTTPS-Origins für CSRF-Schutz
- Andere anwendungsspezifische Variablen (siehe `config/settings.py`)

**Hinweis:** In Entwicklungsumgebungen können die Pfade individuell sein, da die Anwendung relativ im Projektverzeichnis alle Informationen findet.

### Berechtigungen

Sicherstellen, dass die Dateiberechtigungen korrekt sind:
- Anwendungsdateien: lesbar für den konfigurierten Benutzer (der Benutzer, der die Anwendung startet)
- `media/` Verzeichnis: beschreibbar für den konfigurierten Benutzer
- Datenbankdatei: lesbar/beschreibbar für den konfigurierten Benutzer

**Hinweis:** Der Benutzer wird vom Admin konfiguriert und startet die Anwendung. Der Benutzer `mcc` ist nicht zwingend erforderlich.

## Fehlerbehebung

### Migration schlägt fehl

- Prüfen, ob Datenbank-Backup erstellt wurde
- Dateiberechtigungen für Datenbankdatei überprüfen
- Django-Logs auf spezifische Fehlermeldungen prüfen
- Bei Bedarf von Backup wiederherstellen

### Statische Dateien werden nicht aktualisiert

- `--clear-static` Flag verwenden, um Aktualisierung zu erzwingen
- `STATIC_ROOT` Einstellung in `config/settings.py` prüfen
- Apache-Konfiguration überprüfen, ob sie auf das korrekte `staticfiles/` Verzeichnis zeigt

### Übersetzungsprobleme

- Sicherstellen, dass `.po` Dateien im Archiv enthalten sind
- `compilemessages` bei Bedarf manuell ausführen: `python manage.py compilemessages`
- `LOCALE_PATHS` Einstellung prüfen

## Rollback-Verfahren

Wenn das Deployment fehlschlägt oder Probleme entdeckt werden:

1. **Anwendungsserver stoppen**
2. **Datenbank aus Backup wiederherstellen**:
   ```bash
   cp backups/db_backup_YYYYMMDD_HHMMSS.sqlite3 data/db.sqlite3
   ```
3. **Vorherige Code-Version wiederherstellen** (falls nötig)
4. **Anwendungsserver neu starten**

## Zusätzliche Ressourcen

- Django Deployment Checklist: https://docs.djangoproject.com/en/stable/howto/deployment/checklist/
- Projekt README: Siehe `README` Datei für zusätzliche Setup-Informationen
