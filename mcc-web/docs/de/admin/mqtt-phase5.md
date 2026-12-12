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

MQTT-Zugangsdaten erscheinen nur in **`config/fetch`** (HTTPS), wenn ein MQTT-Modus aktiv ist und ein **gerätespezifischer API-Key** gesetzt ist.

## Docker

- **`mosquitto`**: Port `1883` (HIL: zusätzlich `10.42.0.1:1883`)
- **`mqtt_ingest`**: `python manage.py run_mqtt_ingest`

Nach Migration oder Key-Änderung:

```bash
./scripts/mcc-docker.sh manage sync_mqtt_broker_acl
docker compose restart mosquitto mqtt_ingest
```

`.env` (Secret): `MQTT_INGEST_PASSWORD=…` für Benutzer `mcc_ingest` (Publisher/Ingest).

## Topics (Default-Präfix `mcc/device`)

| Topic | Richtung |
|-------|----------|
| `{prefix}/{device}/distance` | ESP → Server |
| `{prefix}/{device}/distance/ack` | Server → ESP (Antwort wie HTTP JSON) |
| `{prefix}/{device}/velos` | Server → ESP (optional Push) |
| `{prefix}/{device}/motion` | ESP → Server (nur mit Bindung) |

Distance-Payload = identisch zu HTTP `update_data` (+ optional `seq` für Dedup).

Motion-Payload Schema v1: `schema_version`, `device_id`, `game_session_id`, `seq`, `device_ts_ms`, `speed_mps`, `steering_deg`.

## HIL

`MCC_DOCKER_HIL_OVERRIDE=1` setzt `MQTT_CLIENT_HOST=10.42.0.1` für `config/fetch`. ESP32 nutzt `wemos_d1_mini32_hil` wie bisher; MQTT schaltet per Admin um.

**OLED:** Bei aktivem MQTT-Distanz-Uplink zeigt Zeile 1 `TACHO MQTT` (bzw. `TEST MQTT` im Testmodus); HTTP bleibt `TACHO HTTP`. Details: `mcc-esp32/README.md` (OLED layout).

## Diagnose in der Admin-GUI (read-only)

**Berechtigung:** `iot.view_mqtt_diagnostics` (Gruppen `mcc_operator` / `Operatoren` nach Migration).

| Ort | Inhalt |
|-----|--------|
| **IoT → MQTT-Diagnose** | Broker TCP, `mqtt_ingest`-Heartbeat (Redis), optional Mosquitto `$SYS`, Compose-Status `mosquitto` / `mqtt_ingest`, Tabelle aller MQTT-Geräte |
| **Device Configuration → MQTT (Phase 5)** | Feld **MQTT-Diagnose** pro Gerät (Infrastruktur + letzte Distanz/Motion aus Ingest-Telemetrie) |

**Was angezeigt wird**

- **Broker:** nur Erreichbarkeit (TCP) und aggregierte `$SYS`-Metriken — **keine** Nachrichten-Historie (`persistence false`).
- **mqtt_ingest:** Heartbeat-Key `mcc:mqtt:ingest:heartbeat` (TTL ~60 s); pro Gerät letzte erfolgreiche Distanz (`mcc:mqtt:device:{name}:distance`) bzw. Fehlergrund. Ein erfolgreicher Distanz-Ingest löscht den letzten Fehler (`transport_http` bleibt sonst bis zu 7 Tage stehen).
- **HB HTTP / Heartbeat (HTTPS)** bleibt in **Device Health** — letzter HTTP-Kontakt der Box (Heartbeat, `config/fetch` oder Config-Report), unabhängig vom MQTT-Uplink. Anzeige in lokaler Zeit (`TIME_ZONE`, Europe/Berlin).
- **ACL-Dateien:** ob ein `user {gerät}`-Eintrag existiert und `mtime` der ACL (Hinweis: nach Key-Änderung `sync_mqtt_broker_acl`).

**Ampel Distanz (nur bei Uplink MQTT):** Tooltip an der Spalte und am Farbwert. Grün = letzte OK-Distanz jünger als 2× Sendeintervall (mind. 120 s); gelb = bis 4×; rot = älter oder nie; `na` = Uplink HTTP.

Es werden **keine** MQTT-Payloads dauerhaft gespeichert (nur Zeitstempel, Seq, Fehlercode).