# HIL DEV-WLAN (MCC-DEV-LAB)

Der Debian-Entwicklungsrechner hängt am **internen LAN** (`eno1`). Das **Fritzbox-WLAN** erreicht dieses LAN nicht (Firewall dazwischen). ESP32 und Tablet für Hardware-Tests werden deshalb nur im **isolierten DEV-WLAN** des Rechners betrieben — nicht über Fritzbox oder das interne LAN.

## Topologie

| Netz | Rolle | Wer nutzt es |
|------|--------|----------------|
| Internes LAN (`eno1`, z. B. `192.168.90.x`) | NAS, Docker-Host, Cursor, Firefox `http://127.0.0.1:8001` | Nur der Entwicklungs-PC |
| **DEV-WLAN** `MCC-DEV-LAB` (`10.42.0.0/24`, Gateway **`10.42.0.1`**) | MCC-HTTP/API, später MQTT/NTP | ESP32, Tablet |
| Fritzbox-WLAN | — | **nicht** für MCC-HIL |

Testverkehr (HTTP, MQTT, NTP) bleibt zwischen Clients im `10.42.0.0/24` und Diensten auf **`10.42.0.1`**. Kein Forwarding ins interne LAN.

## Einrichtung (einmalig)

1. WLAN-Passwort setzen:
   ```bash
   cp mcc-web/hil-lab.env.example /data/appl/mcc/hil-lab.env
   # HIL_WLAN_PSK bearbeiten (min. 8 Zeichen)
   ```
2. Hotspot, Firewall, NTP, udev:
   ```bash
   sudo mcc-web/scripts/setup_hil_host.sh install
   ```
3. Docker mit HIL-Ports auf `10.42.0.1` (erst **nach** laufendem Hotspot, damit die IP existiert):
   ```bash
   cd mcc-web
   MCC_DOCKER_HIL_OVERRIDE=1 ./scripts/mcc-docker.sh start
   # oder nach Änderung: MCC_DOCKER_HIL_OVERRIDE=1 docker compose -f docker-compose.yml -f docker-compose.hil.override.yml up -d web asgi
   ```

## Nach Neustart des Entwicklungs-PCs (Boot-Reihenfolge)

Das OLED zeigt kurz **„WLAN verbunden“**, danach oft **„keine Verbindung“** oder keinen Radler — typisch wenn **WLAN ok**, aber **`10.42.0.1:8001`** (noch) nicht erreichbar ist. Die Firmware prüft danach per HTTP (`config/report`, `get-user-id`); schlägt das fehl, bleibt die Anzeige ohne gültigen Benutzer.

| Schritt | Prüfen / starten |
|--------|-------------------|
| 1 | Hotspot: `nmcli device status` → `wlp9s0` **MCC-DEV-LAB**, IP **10.42.0.1** (Connection autoconnect ist ok) |
| 2 | **`route_localnet`** (einmal pro Boot): `sudo sysctl -w net.ipv4.conf.wlp9s0.route_localnet=1` (auch in `setup_hil_host.sh` beim Hotspot-Start) |
| 3 | **`ip_forward=1` + nft `mcc_hil`**: Docker published `10.42.0.1:8001` per DNAT → Compose-Bridge braucht FORWARD. Isolation: AP→Docker-Ports erlaubt, AP→`eno1` drop. Prüfen: `cat /proc/sys/net/ipv4/ip_forward` → **1**; bei Bedarf `sudo ./scripts/setup_hil_host.sh install` |
| 4 | **Docker-Stack** inkl. `mosquitto` + `mqtt_ingest` (wird nach manuellem `docker compose stop` **nicht** von `restart: unless-stopped` wieder hochgefahren): `cd /data/appl/mcc/mcc-web && MCC_DOCKER_HIL_OVERRIDE=1 ./scripts/mcc-docker.sh start` — MQTTS auf `10.42.0.1:8883` (DEV-Zertifikate unter `/data/var/mcc/mosquitto/certs/`); bei leerem/veraltetem Broker-ACL einmal Admin **MQTT-Diagnose → ACL synchronisieren** oder `./scripts/mcc-docker.sh manage sync_mqtt_broker_acl` |
| 5 | API: `curl -s -o /dev/null -w '%{http_code}\n' http://10.42.0.1:8001/admin/login/` → **302** |
| 6 | **Erst dann** ESP32 resetten (oder Config-Timeout abwarten), damit er nicht gegen einen noch gestoppten Gunicorn sendet |

Ohne Schritt 2–4: Serial **`connection refused`** auf `http://10.42.0.1:8001/...`, obwohl `WiFi.localIP()` z. B. `10.42.0.204` ist und `curl` vom Host auf `10.42.0.1:8001` funktioniert (Host nutzt docker-proxy/INPUT, ESP den DNAT/FORWARD-Pfad).

## USB-Seriell (Flash/Monitor) – Box „dran“, aber kein Port

**Symptom:** `lsusb` zeigt **kein** neues Gerät (kein `10c4:…` CP210x, kein `1a86:…` CH340, kein `303a:…` CDC), kein `/dev/ttyUSB*`.

Das ist **kein** PlatformIO-/udev-Problem: Linux enumeriert die Box auf USB-Ebene nicht.

| Schritt | Aktion |
|--------|--------|
| 1 | In einem Terminal: `sudo dmesg -w`, dann USB **ab- und wieder anstecken** |
| 2 | **Keine** Zeile `new full-speed USB device` / `cp210x` / `ch341` → Kabel (Datenleitungen), Hub-Port oder Board-USB defekt |
| 3 | Anderen Port: direkt am PC (nicht nur am HUB), anderes **Daten**-Kabel |
| 4 | LED/Spannung am Wemos: leuchtet etwas bei USB? (nur Netzteil ohne Daten-USB zählt nicht) |
| 5 | `sudo mcc-web/scripts/setup_hil_host.sh status` — listet geladene Treiber und `lsusb`-Filter |
| 6 | Erst wenn `lsusb` + `/dev/ttyUSB*` da sind: `/dev/ttyMCC_BOX` (udev Hub-Port `1-2`) |

CH340-Boards: `sudo modprobe ch341` (wird bei `setup_hil_host.sh install` mit versucht).

## IoT-Gerät

- Server-URL in der Device-Configuration: `http://10.42.0.1:8001`
- WLAN: SSID `MCC-DEV-LAB`, Passwort wie in `hil-lab.env` (per Config-Fetch oder Admin setzen)
- **Firmware (MCC-Box):** PlatformIO-Environment `wemos_d1_mini32_hil` — Config-Hotspot (`MCC_XXXX`) endet nach **10 s** statt 5 Min., danach Verbindung zu `MCC-DEV-LAB` (ohne Taster). Produktion weiter mit `wemos_d1_mini32` (300 s).
  ```bash
  cd mcc-esp32
  pio run -e wemos_d1_mini32_hil -t upload --upload-port /dev/ttyMCC_BOX
  ./scripts/flash_hil_nvs.sh mccentw01_6C90   # optional: WLAN/Keys in NVS
  ```
  Nach NVS-Flash einmalig `configExit` im Skript: nächster Kaltstart überspringt den Config-AP komplett; ohne `configExit` gilt nur der verkürzte Timeout.

### FTMS-Simulator (zweiter Wemos D1 Mini32)

Zweiter ESP32 als BLE-Peripheral (kein WLAN). Quellbaum: `mcc-esp32/ftms_simulator/`.

| Thema | Details |
|--------|---------|
| Flash | `cd mcc-esp32/ftms_simulator && pio run -e ftms_simulator -t upload --upload-port /dev/ttyFTMS_SIM` |
| Serial | `115200`, Prefix `[FTMS-SIM]`, CLI: `SET SPEED=…`, `DEBUG ON\|OFF`, `GET STATUS`, `HELP` |
| OLED | I2C SSD1306 128×64 an **SDA=21 / SCL=22** (wie MCC-Box): Link, Ist-Telemetrie, Control-Point-Sollwerte |
| MCC-Box FTMS | Env `wemos_d1_mini32_hil_ftms` (NimBLE). **Kopplung:** Config-AP `MCC_…` → `http://192.168.4.1` → Abschnitt FTMS → scannen → **Koppeln** (MAC landet in NVS und per Config-Report im Admin). Zwei Trainer im Raum = zwei Boxen, jeweils eigene MAC. |
| udev | Symlinks nach **USB-Hub-Port** (unabhängig vom Chip: CP2102, CH340, …): `1-2` → `/dev/ttyMCC_BOX`, `1-3` → `/dev/ttyFTMS_SIM`. Einmalig: `sudo mcc-web/scripts/setup_hil_host.sh install`. Upload/Monitor in PlatformIO: `scripts/pio_resolve_upload_port.py` (sonst `ttyUSB*`/`ttyACM*`, nie `/dev/ttyS0`). |

Deckel-Tasten an der Box (nur bei FTMS): L=GPIO27, R=GPIO32 — kurz ±, beide lang Modus W/%, beide >20 s Neustart. (GPIO4 bleibt Tacho/PCNT.) Deep Sleep: Aufwachen per **Deckel-Taste L** (GPIO27); Tacho-Betrieb weiter per Puls auf GPIO4.

**FTMS koppeln (mehrere D100):** Beim Start der Box SoftAP verbinden, Konfigseite öffnen, **FTMS scannen**, den gewünschten Trainer wählen und koppeln, speichern. Ohne gebundene MAC verbindet die Box keinen Trainer (kein first-match). Die gebundene MAC/Name erscheinen in Admin → Gerätekonfiguration (readonly, Quelle Box).

**Config-Mode verlassen (FTMS):** Kurz **Deckel-Taste L oder R**, oder **strampeln** (Instant Speed ≥ 1 km/h am gekoppelten Trainer) — analog zum Tacho-Puls. Weiterhin: RFID, Timeout, Neustart-Button.

## Tablet

- WLAN: `MCC-DEV-LAB`
- Admin: `http://10.42.0.1:8001/admin/` (CSRF-Origin ist in `settings.py` für HIL vorgesehen)

### SSID erscheint nicht (z. B. Samsung S9)

Zuerst auf dem **Entwicklungs-PC** prüfen, ob der Hotspot wirklich sendet:

```bash
mcc-web/scripts/setup_hil_host.sh status
nmcli device status   # wlp9s0 → verbunden → MCC-DEV-LAB
nmcli device wifi list ifname wlp9s0 | grep MCC-DEV-LAB   # sollte ~2437 MHz / WPA2 zeigen
```

Wenn das passt, liegt das Problem meist am **Client** oder an **Reichweite/Antenne**:

| Check | Aktion |
|--------|--------|
| Android WLAN-Scan | **Standort** einschalten (Android braucht das oft für SSID-Listen). WLAN aus/an, Liste aktualisieren. |
| Reichweite | Direkt neben dem PC testen; **2,4-GHz-Antennen** am Gehäuse fest stecken. |
| Manuell verbinden | „Netzwerk hinzufügen“ → SSID `MCC-DEV-LAB`, WPA2-Persönlich, Passwort wie in `/data/appl/mcc/hil-lab.env`. |
| Gegenprobe | Zweites Gerät (Handy/Laptop) scannt 2,4 GHz — erscheint die SSID dort? |

**Realtek RTL8922AE (`rtw89`)**: NetworkManager meldet AP oft korrekt (`10.42.0.1`), während manche Clients trotzdem nichts sehen. Dann (mit `sudo`):

1. Paket `iw` installieren: `sudo apt install iw`
2. Modus prüfen: `sudo iw dev wlp9s0 info` → `type AP`
3. Hotspot neu: `sudo mcc-web/scripts/setup_hil_host.sh hotspot`
4. Wenn weiterhin kein Client die SSID sieht: **USB-WLAN-Stick** mit bewährtem AP (z. B. ältere `rtw88`/MediaTek-Sticks) nur für `MCC-DEV-LAB`, oder **hostapd** mit reinem 802.11g (`ieee80211n=0`) — Interface vorher von NM freigeben (`nmcli device set wlp9s0 managed no`). Details: Arch Wiki „Software access point“.

Passwort auf dem PC anzeigen (wenn NM den Hotspot angelegt hat): `nmcli dev wifi show-password`.

Planungsdetails: Cursor-Plan **HIL DEV-LAB Testumgebung**.