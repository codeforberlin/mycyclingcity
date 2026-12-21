# MQTT Phase 5 (Buchführung vs. Spiel-Echtzeit)

## Überblick

| Pfad | Transport | Persistenz |
|------|-----------|------------|
| Config, Firmware, Heartbeat, `get-user-id` | **HTTPS** (unverändert) | PostgreSQL |
| Distanz / Velos / Dynamo (`update_data`) | **HTTP** (Default) oder optional **MQTT** | PostgreSQL |
| Spiel-Motion (Lore, Kadenz) | **MQTT** → Redis → WS (Bridge) | flüchtig |

## Geräte-Konfiguration (Admin)

Pro **Device Configuration**:

- **MQTT Distanz-Uplink** (Checkbox): aktiv = Distanz, Ack und Velos per MQTT; aus = HTTP wie bisher
- **Spiel-Echtzeit (Motion)** + Profil (unabhängig)
- **Spiel-Echtzeit-Bindung** (separates Modell): `game_session_id`, aktiv bis …

MQTT-Zugangsdaten erscheinen nur in **`config/fetch`** (HTTPS), wenn ein MQTT-Modus aktiv ist und ein **gerätespezifischer API-Key** gesetzt ist. Geräte nutzen **MQTTS** (`mqtt_use_tls`, Port **8883**); optional `mqtt_ca_pem` (DEV Self-Signed).

## Docker

- **`mosquitto`**: Klartext **1883** nur Docker-intern / localhost; **MQTTS 8883** für Geräte (HIL: `10.42.0.1:8883`)
- **`mqtt_ingest`**: `python manage.py run_mqtt_ingest` (verbindet intern auf **1883**, ohne TLS)
- Zertifikate: `/data/var/mcc/mosquitto/certs/{fullchain.pem,privkey.pem}` (+ `ca.pem` auf DEV)

`mcc-docker.sh start|restart` erzeugt fehlende DEV-Zertifikate per `scripts/generate_mqtt_dev_certs.sh` (SANs u. a. `localhost`, `10.42.0.1`). Vorhandene Dateien werden nicht überschrieben (`FORCE=1` zum Neuzeugen).

Nach Key-Änderung oder neuem MQTT-Gerät: die ACL wird **automatisch** nachgezogen (API-Key generieren/rotieren/speichern) und lässt sich in **IoT → MQTT-Diagnose** mit **„ACL jetzt synchronisieren“** manuell anstoßen (Berechtigung `iot.sync_mqtt_broker_acl`). Sync schreibt als Web-App-User (kein Host-Root); Mosquitto bekommt optional SIGHUP über `docker.sock`.

CLI-Fallback:

```bash
./scripts/mcc-docker.sh manage sync_mqtt_broker_acl
```

Voraussetzung: `/data/var/mcc/mosquitto` ist für den Web-Container-User beschreibbar (nicht rekursiv `certs/`).

`.env` (Secret): `MQTT_INGEST_PASSWORD=…` für Benutzer `mcc_ingest` (Publisher/Ingest).

Geräte-Broker (Compose/`settings`): `MQTT_CLIENT_HOST`, `MQTT_CLIENT_PORT=8883`, `MQTT_CLIENT_TLS=true`, optional `MQTT_CLIENT_CA_FILE` (DEV: `…/certs/ca.pem`).

### MQTTS / Zertifikate

| Umgebung | Zertifikat | ESP-CA |
|----------|------------|--------|
| **DEV / HIL** | Self-Signed Mini-CA → `generate_mqtt_dev_certs.sh` | `mqtt_ca_pem` aus `ca.pem` |
| **PROD** | Kopie Let's Encrypt (`mycyclingcity.net`) | System-Trust (kein `mqtt_ca_pem`) |

PROD-Sync (gleiche Dateipfade, später nur Dateitausch):

```bash
# einmalig / als Certbot deploy-hook auf cbm-srv1:
/data/appl/mcc/mcc-web/scripts/sync_mqtt_tls_certs.sh
```

Hook-Beispiel: `/etc/letsencrypt/renewal-hooks/deploy/mcc-mqtt-certs.sh` ruft das Sync-Skript auf (kopiert `fullchain.pem`/`privkey.pem`, entfernt DEV-`ca.pem`, sendet SIGHUP an Mosquitto). Firewall: **8883/tcp** öffentlich; **1883** bleibt localhost.

## Topics (Default-Präfix `mcc/device`)

| Topic | Richtung |
|-------|----------|
| `{prefix}/{device}/distance` | ESP → Server |
| `{prefix}/{device}/distance/ack` | Server → ESP (Antwort wie HTTP JSON) |
| `{prefix}/{device}/velos` | Server → ESP (optional Push) |
| `{prefix}/{device}/motion` | ESP → Server (nur mit Bindung) |

Distance-Payload = identisch zu HTTP `update_data` (+ optional `seq` für Dedup).

Motion-Payload Schema v1/v2: `schema_version` (1 oder 2), `device_id`, `game_session_id`, `seq`, `device_ts_ms`, `speed_mps`, `steering_deg`. v2 ist Standard in `config/fetch` (`motion_schema_version: 2`).

Nach dem Ingest publiziert Redis `mcc:motion:session:{uuid}`; die **Motion-Bridge** (`run_luanti_motion_bridge`, Companion mit Luanti-Server / Luanti Control) liefert `MOTION_TICK` an den Spielserver (JSONL-Queue / WS, siehe Luanti-Doku).

### Manueller Motion-Teststrom (ESP-Simulation)

Zum Verifizieren der Kette **MQTT → mqtt_ingest → Redis → Motion-Bridge → Lore** ohne Hardware:

```bash
cd /home/roland/nas/public/dev/mycyclingcity/mcc-web   # oder DEV-Tree
# optional: cp scripts/luanti_mqtt_motion.toml.example scripts/luanti_mqtt_motion.toml
/data/appl/mcc/venv/bin/python scripts/test_luanti_mqtt_motion.py \
  --from-arena-assignments --hz 10 --speed 2.0
# Einzelgerät:
/data/appl/mcc/venv/bin/python scripts/test_luanti_mqtt_motion.py \
  --device mccentw01_6C90 --speed 2.5 --duration 60
# Nur Payload prüfen:
/data/appl/mcc/venv/bin/python scripts/test_luanti_mqtt_motion.py --dry-run --from-arena-assignments
```

Checkliste: Arena-Zuweisung speichern → **Init** → **API-Live** oder passende Bindung → Mosquitto/`mqtt_ingest`/`luanti_motion_bridge` → MQTT-Diagnose „ACL aktuell“ (sonst syncen) → Skript starten. Auth = Gerätename + `device_specific_api_key` auf Topic `{prefix}/{device}/motion`. Interne Publisher (Admin **Simulation starten**, Host-CLI) nutzen Klartext-MQTT **1883** wie `mqtt_ingest` — im Container `mosquitto:1883`, auf dem Host `127.0.0.1:1883`. MQTTS **8883** bleibt den ESP-Geräten vorbehalten. Payload und Topic bleiben ESP-kompatibel.

## HIL

`MCC_DOCKER_HIL_OVERRIDE=1` setzt `MQTT_CLIENT_HOST=10.42.0.1`, Port **8883**, TLS an und publish’t Mosquitto auf `10.42.0.1:8883`. ESP32 nutzt `wemos_d1_mini32_hil` wie bisher; MQTT schaltet per Admin um (Firmware mit MQTTS/`mqtt_ca_pem` erforderlich).

**OLED:** Bei aktivem MQTT-Distanz-Uplink zeigt Zeile 1 `TACHO MQTT` (bzw. `TEST MQTT` im Testmodus); HTTP bleibt `TACHO HTTP`. Details: `mcc-esp32/README.md` (OLED layout).

## Diagnose in der Admin-GUI

**Berechtigungen:** `iot.view_mqtt_diagnostics` (Anzeige), `iot.sync_mqtt_broker_acl` (Sync-Button); Gruppen `mcc_operator` / `Operatoren` nach Migration.

| Ort | Inhalt |
|-----|--------|
| **IoT → MQTT-Diagnose** | Broker-ACL-Status (aktuell / Sync nötig), Sync-Button, Broker TCP, `mqtt_ingest`-Heartbeat, optional `$SYS`, Compose-Status, Gerätetabelle |
| **Device Configuration → MQTT (Phase 5)** | Feld **MQTT-Diagnose** pro Gerät (Infrastruktur + letzte Distanz/Motion aus Ingest-Telemetrie) |

**Was angezeigt wird**

- **Broker-ACL:** Vergleich DB ↔ Manifest/`passwd`/`acl`; Drift z. B. nach manueller Dateiänderung oder Gerätenamen-Änderung ohne Auto-Sync.
- **Broker:** nur Erreichbarkeit (TCP) und aggregierte `$SYS`-Metriken — **keine** Nachrichten-Historie (`persistence false`).
- **mqtt_ingest:** Heartbeat-Key `mcc:mqtt:ingest:heartbeat` (TTL ~60 s); pro Gerät letzte erfolgreiche Distanz (`mcc:mqtt:device:{name}:distance`) bzw. Fehlergrund. Ein erfolgreicher Distanz-Ingest löscht den letzten Fehler (`transport_http` bleibt sonst bis zu 7 Tage stehen).
- **HB HTTP / Heartbeat (HTTPS)** bleibt in **Device Health** — letzter HTTP-Kontakt der Box (Heartbeat, `config/fetch` oder Config-Report), unabhängig vom MQTT-Uplink. Anzeige in lokaler Zeit (`TIME_ZONE`, Europe/Berlin).
- **ACL pro Gerät:** ob ein `user {gerät}`-Eintrag existiert.

**Ampel Distanz (nur bei Uplink MQTT):** Tooltip an der Spalte und am Farbwert. Grün = letzte OK-Distanz jünger als 2× Sendeintervall (mind. 120 s); gelb = bis 4×; rot = älter oder nie; `na` = Uplink HTTP.

Es werden **keine** MQTT-Payloads dauerhaft gespeichert (nur Zeitstempel, Seq, Fehlercode).