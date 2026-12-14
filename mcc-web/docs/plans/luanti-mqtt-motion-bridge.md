# Luanti MQTT Motion Bridge (Umsetzungsplan)

## Admin: WebSocket & Motion-Bridge ohne SSH

Unter **Luanti → Control** (`/admin/luanti/control/`):

| Aktion | Bedeutung |
|--------|-----------|
| **WebSocket-Verbindungen an** | Setzt `websocket_listener_enabled` (DB); `LuantiEventConsumer` akzeptiert Clients (`MCC_LUANTI_WS_ENABLED` in `.env` weiterhin Voraussetzung). |
| **WebSocket-Verbindungen aus** | Lehnt neue WS-Connects ab; bestehende Clients werden getrennt (Code 4002). |
| **WS-Bridge starten/stoppen** | Host-Prozess `run_luanti_ws_bridge` (Script `scripts/luanti_ws_bridge.sh`): WS-Client → Django, Befehle in Queue-Datei für `mcc_bridge`. |
| **Motion-Bridge starten/stoppen** | `run_luanti_motion_bridge`: Redis `mcc:motion:session:*` → `MOTION_TICK` via `push_to_all_sync`. |

Daphne (`asgi`-Container) bleibt laufend; Operatoren schalten **Zulassung** und **Bridge-Worker** nur über die Admin-GUI.

## Architektur (Kurz)

ESP → MQTT motion → `mqtt_ingest` → Redis PUBLISH → `run_luanti_motion_bridge` → `LuantiEventConsumer` → WS + HTTP-Queue → `mcc_bridge` (Lua).

## Phasen

1. WS-Admin + WS-Bridge-Client + Lua Queue-Reader + `MOTION_TICK` / `CART_COMMAND` Arena-Basis
2. Binding FK `luanti_session` / `lane`, Admin IoT
3. Motion schema v2 + Steering (ESP Hardware separat)
4. Profiles `luanti_bike` / vehicles