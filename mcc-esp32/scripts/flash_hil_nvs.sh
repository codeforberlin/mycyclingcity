#!/usr/bin/env bash
# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Flash bike-tacho NVS (WiFi + server + API key) for HIL DEV-WLAN from Django IoT config.
#
# Usage:
#   ./scripts/flash_hil_nvs.sh mccentw01_6C90
#   MCC_SERIAL=/dev/ttyMCC_BOX ./scripts/flash_hil_nvs.sh mccentw01_6C90
#
# IoT Device.name must match firmware device_id (base name + MAC suffix, e.g. mccentw01_6C90).
# NVS deviceName stores the base (mccentw01); firmware appends _6C90 from the WiFi MAC.
#
# Requires: PlatformIO venv with esp-idf-nvs-partition-gen, Docker mcc-web for manage shell.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEVICE_NAME="${1:-}"
MCC_SERIAL="${MCC_SERIAL:-/dev/ttyMCC_BOX}"
MCC_WEB_DIR="${MCC_WEB_DIR:-/data/appl/mcc/mcc-web}"
PIO_PY="${PLATFORMIO_PYTHON:-$HOME/.platformio/penv/bin/python}"
ESPTOOL="${ESPTOOL:-$HOME/.platformio/packages/tool-esptool/esptool}"
NVS_OFFSET="${NVS_OFFSET:-0x9000}"
NVS_SIZE="${NVS_SIZE:-0x5000}"

if [[ -z "$DEVICE_NAME" ]]; then
  echo "Usage: $0 <iot_device_name>" >&2
  exit 1
fi

if [[ ! -e "$MCC_SERIAL" ]]; then
  echo "Serial port not found: $MCC_SERIAL" >&2
  exit 1
fi

if [[ ! -x "$ESPTOOL" ]]; then
  echo "esptool not found: $ESPTOOL" >&2
  exit 1
fi

WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT
JSON="$WORKDIR/config.json"

"$MCC_WEB_DIR/scripts/mcc-docker.sh" manage shell -c "
import json, re
from iot.models import Device
d = Device.objects.get(name='$DEVICE_NAME')
c = d.configuration
m = re.match(r'^(.*)_([0-9A-Fa-f]{4})\$', d.name)
base = m.group(1) if m else d.name
print(json.dumps({
  'deviceName': base,
  'serverUrl': c.server_url or '',
  'wifi_ssid': c.wifi_ssid or '',
  'wifi_password': c.wifi_password or '',
  'default_id_tag': c.default_id_tag or base,
  'api_key': c.device_specific_api_key or '',
}))
" 2>/dev/null | tail -1 >"$JSON"

HIL_ENV="/data/appl/mcc/hil-lab.env"
if [[ -f "$HIL_ENV" ]]; then
  WIFI_PW="$(grep -E '^HIL_WLAN_PSK=' "$HIL_ENV" | cut -d= -f2- | tr -d '"' || true)"
  if [[ -n "$WIFI_PW" ]]; then
    WIFI_PW="$WIFI_PW" JSON="$JSON" "$PIO_PY" -c "
import json, os
p = os.environ['JSON']
d = json.load(open(p))
if not d.get('wifi_password'):
    d['wifi_password'] = os.environ['WIFI_PW']
    json.dump(d, open(p, 'w'))
"
  fi
fi

"$PIO_PY" <<PY
import csv, json, subprocess, sys
cfg = json.load(open("$JSON"))
if not cfg.get("api_key"):
    sys.exit("device_specific_api_key missing for $DEVICE_NAME")
rows = [
    ("key", "type", "encoding", "value"),
    ("bike-tacho", "namespace", "", ""),
    ("wifi_ssid", "data", "string", cfg["wifi_ssid"]),
    ("wifi_password", "data", "string", cfg["wifi_password"]),
    ("deviceName", "data", "string", cfg["deviceName"]),
    ("serverUrl", "data", "string", cfg["serverUrl"]),
    ("apiKey", "data", "string", cfg["api_key"]),
    ("default_id_tag", "data", "string", cfg["default_id_tag"]),
    ("idTag", "data", "string", cfg["default_id_tag"]),
    ("sendInterval", "data", "u32", "30"),
    # Skip SoftAP config on next boot (cleared by firmware after read).
    ("configExit", "data", "u8", "1"),
    # Firmware getFloat("wheel_size", 2075) default is enough after erase; blob float
    # encoding is awkward in nvs_partition_gen — omit unless needed.
    ("debugEnabled", "data", "u8", "1"),
    # FTMS off after restore (GPIO4 = tacho again).
    ("ftms_en", "data", "u8", "0"),
]
csv_path = "$WORKDIR/nvs.csv"
bin_path = "$WORKDIR/nvs.bin"
with open(csv_path, "w", newline="") as f:
    csv.writer(f).writerows(rows)
subprocess.check_call([
    "$PIO_PY", "-m", "esp_idf_nvs_partition_gen", "generate",
    csv_path, bin_path, "$NVS_SIZE",
])
PY

BIN="$WORKDIR/nvs.bin"
echo "Flashing NVS to $MCC_SERIAL at $NVS_OFFSET ..."
"$ESPTOOL" --chip esp32 -p "$MCC_SERIAL" -b 460800 write-flash "$NVS_OFFSET" "$BIN"
echo "Done. Reset the board; it should join MCC-DEV-LAB and connect to the server."