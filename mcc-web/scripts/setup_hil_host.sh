#!/usr/bin/env bash
# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Isolated DEV-WLAN (MCC-DEV-LAB) on this Debian host for ESP32/tablet HIL tests.
# Internal corporate LAN (eno*) and Fritzbox WLAN are NOT used for device traffic.
#
# Usage:
#   sudo ./scripts/setup_hil_host.sh install    # udev, hotspot, firewall, chrony
#   sudo ./scripts/setup_hil_host.sh hotspot    # start AP only
#   sudo ./scripts/setup_hil_host.sh status
#
# Config (secrets): copy hil-lab.env.example → /data/appl/mcc/hil-lab.env

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

CONF_PATHS=(
  "/data/appl/mcc/hil-lab.env"
  "$PROJECT_DIR/hil-lab.env"
)

HIL_WIFI_IF="${HIL_WIFI_IF:-wlp9s0}"
HIL_SSID="${HIL_SSID:-MCC-DEV-LAB}"
HIL_HOST_IP="${HIL_HOST_IP:-10.42.0.1}"
HIL_IPV4_CIDR="${HIL_IPV4_CIDR:-10.42.0.0/24}"
HIL_WLAN_PSK="${HIL_WLAN_PSK:-}"
HIL_UPLINK_IF="${HIL_UPLINK_IF:-eno1}"
HIL_CONN_NAME="${HIL_CONN_NAME:-MCC-DEV-LAB}"

load_hil_env() {
  local f
  for f in "${CONF_PATHS[@]}"; do
    if [[ -f "$f" ]]; then
      # shellcheck disable=SC1090
      set -a
      source "$f"
      set +a
      echo "Loaded $f"
      return 0
    fi
  done
  return 0
}

require_root() {
  if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
    echo "Run as root: sudo $0 $*" >&2
    exit 1
  fi
}

load_usb_serial_modules() {
  # Common ESP32 dev-board bridges (no-op if built-in / missing)
  for mod in cp210x ch341 ftdi_sio cdc_acm; do
    if modinfo "$mod" >/dev/null 2>&1; then
      modprobe "$mod" 2>/dev/null || true
    fi
  done
}

install_udev() {
  load_usb_serial_modules
  local rules="/etc/udev/rules.d/99-mcc-esp32.rules"
  # Distinguish boards by USB hub port (KERNELS), not by UART chip (CP2102/CH340/CDC…).
  # Host inventory 2025-12 / 2026-03: port 1-2 = MCC-Box, 1-3 = FTMS-Sim. Re-check:
  #   udevadm info -a -n /dev/ttyUSB0 | grep KERNELS
  cat >"$rules" <<'EOF'
# MCC HIL: stable serial symlinks by USB hub port (any USB-UART / CDC serial)
SUBSYSTEM=="tty", KERNELS=="1-2", SYMLINK+="ttyMCC_BOX", GROUP="dialout", MODE="0666"
SUBSYSTEM=="tty", KERNELS=="1-3", SYMLINK+="ttyFTMS_SIM", GROUP="dialout", MODE="0666"
EOF
  udevadm control --reload-rules
  udevadm trigger
  echo "Installed $rules"
  echo "  /dev/ttyMCC_BOX  ← USB hub port 1-2"
  echo "  /dev/ttyFTMS_SIM  ← USB hub port 1-3"
  ls -la /dev/ttyMCC_BOX /dev/ttyFTMS_SIM 2>/dev/null || echo "  (re-plug boards or: sudo udevadm trigger)"
  hil_serial_diagnose
}

hil_serial_diagnose() {
  echo "=== USB-Seriell (MCC-Box / FTMS) ==="
  local usb_uart
  usb_uart="$(lsusb 2>/dev/null | grep -iE '10c4:ea60|1a86:7523|1a86:55d4|0403:6001|2341:0043|2341:0001|303a:' || true)"
  if [[ -n "$usb_uart" ]]; then
    echo "$usb_uart"
  else
    echo "Kein USB-UART/CDC in lsusb — der Kernel sieht kein Seriell-USB-Gerät."
    echo "  → Datenkabel + anderen USB-Port testen; während Anstecken: sudo dmesg -w"
    echo "  → Erscheint in dmesg nichts Neues: Kabel/Stecker/5V am Board prüfen (kein reines Ladekabel)."
  fi
  if ls /dev/ttyUSB* /dev/ttyACM* /dev/ttyMCC_BOX /dev/ttyFTMS_SIM 2>/dev/null; then
    :
  else
    echo "(keine /dev/ttyUSB* / ttyACM* / ttyMCC_* — normal, solange kein Board erkannt wird)"
  fi
  local first=""
  for first in /dev/ttyUSB* /dev/ttyACM*; do
    [[ -e "$first" ]] || continue
    break
  done
  if [[ -n "$first" && -e "$first" ]]; then
    echo "udev KERNELS für $first (muss zu 99-mcc-esp32.rules passen, z. B. KERNELS==\"1-2\"):"
    udevadm info -a -n "$first" 2>/dev/null | grep 'KERNELS==' | head -12 || true
  fi
}

setup_hotspot_nmcli() {
  if [[ -z "$HIL_WLAN_PSK" ]] || [[ ${#HIL_WLAN_PSK} -lt 8 ]]; then
    echo "Set HIL_WLAN_PSK (min 8 chars) in /data/appl/mcc/hil-lab.env" >&2
    exit 1
  fi
  if command -v rfkill >/dev/null 2>&1; then
    rfkill unblock wifi || true
  fi
  nmcli radio wifi on || true
  if nmcli -t -f NAME connection show | grep -qx "$HIL_CONN_NAME"; then
    nmcli connection delete "$HIL_CONN_NAME" || true
  fi
  nmcli device set "$HIL_WIFI_IF" managed yes || true
  # shared = NM acts as DHCP/DNS; default gateway on AP is typically 10.42.0.1
  # 2.4 GHz, fixed channel, WPA2-PSK (no PMF) — best compatibility for ESP32 / older Android.
  # Realtek rtw89 (e.g. RTL8922AE): if clients do not see the SSID, see docs/de/getting-started/hil-dev-lab.md
  nmcli connection add type wifi ifname "$HIL_WIFI_IF" con-name "$HIL_CONN_NAME" autoconnect yes \
    ssid "$HIL_SSID" \
    802-11-wireless.mode ap \
    802-11-wireless.band bg \
    802-11-wireless.channel 6 \
    ipv4.method shared \
    ipv4.addresses "${HIL_HOST_IP}/24" \
    wifi-sec.key-mgmt wpa-psk \
    wifi-sec.proto rsn \
    wifi-sec.pairwise ccmp \
    wifi-sec.group ccmp \
    802-11-wireless-security.pmf disable \
    wifi-sec.psk "$HIL_WLAN_PSK"
  nmcli connection up "$HIL_CONN_NAME"
  echo "Hotspot $HIL_SSID up on $HIL_WIFI_IF ($HIL_HOST_IP)"
  # ESP/tablet reach Docker on 10.42.0.1:8001 (AP clients → gateway on same NIC)
  sysctl -w "net.ipv4.conf.${HIL_WIFI_IF}.route_localnet=1" 2>/dev/null || true
  sysctl -w "net.ipv4.conf.all.route_localnet=1" 2>/dev/null || true
}

setup_firewall_isolation() {
  # Docker publishes 10.42.0.1:8001 via iptables DNAT into the compose bridge.
  # That path is FORWARD (not INPUT), so ip_forward must be on. Isolation means:
  # allow AP → Docker MCC ports, never AP → corporate uplink.
  sysctl -w net.ipv4.ip_forward=1
  local hil_if="$HIL_WIFI_IF"
  local uplink_if="$HIL_UPLINK_IF"
  if ! ip link show "$hil_if" >/dev/null 2>&1; then
    hil_if="$(nmcli -t -f DEVICE,TYPE device | awk -F: '$2=="wifi" && $1!~/^p2p/{print $1; exit}')"
  fi
  if command -v nft >/dev/null 2>&1; then
    nft list table inet mcc_hil >/dev/null 2>&1 && nft delete table inet mcc_hil || true
    nft -f - <<EOF
table inet mcc_hil {
  chain forward {
    type filter hook forward priority 0; policy drop;
    ct state established,related accept
    iifname "$hil_if" oifname "$uplink_if" drop
    iifname "$hil_if" tcp dport { 8001, 8002, 1883, 8883 } accept
  }
  chain input {
    type filter hook input priority 0; policy accept;
    iifname "$hil_if" ip saddr $HIL_IPV4_CIDR tcp dport { 8001, 8002, 1883, 8883, 123 } accept
    iifname "$hil_if" ip saddr $HIL_IPV4_CIDR udp dport 123 accept
    iifname "$hil_if" icmp type echo-request accept
  }
}
EOF
    echo "nftables mcc_hil isolation applied (ip_forward=1; AP→Docker MCC ports; no AP→$uplink_if)."
  else
    iptables -P FORWARD DROP
    iptables -C FORWARD -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT 2>/dev/null \
      || iptables -I FORWARD 1 -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
    iptables -C FORWARD -i "$hil_if" -o "$uplink_if" -j DROP 2>/dev/null \
      || iptables -I FORWARD 2 -i "$hil_if" -o "$uplink_if" -j DROP
    iptables -C FORWARD -i "$hil_if" -p tcp -m multiport --dports 8001,8002,1883,8883 -j ACCEPT 2>/dev/null \
      || iptables -I FORWARD 3 -i "$hil_if" -p tcp -m multiport --dports 8001,8002,1883,8883 -j ACCEPT
    iptables -A INPUT -i "$hil_if" -s "$HIL_IPV4_CIDR" -p tcp -m multiport --dports 8001,8002,1883,8883 -j ACCEPT
    iptables -A INPUT -i "$hil_if" -s "$HIL_IPV4_CIDR" -p udp --dport 123 -j ACCEPT
    echo "iptables: ip_forward=1; AP→Docker MCC ports; DROP AP→$uplink_if"
  fi
}

setup_chrony() {
  local snippet="/etc/chrony/conf.d/mcc-hil.conf"
  mkdir -p /etc/chrony/conf.d
  cat >"$snippet" <<EOF
# NTP for ESP32/tablet on isolated DEV-WLAN
allow $HIL_IPV4_CIDR
bindaddress $HIL_HOST_IP
EOF
  systemctl restart chrony 2>/dev/null || systemctl restart chronyd 2>/dev/null || echo "chrony restart skipped"
  echo "Wrote $snippet"
}

cmd_status() {
  load_hil_env
  echo "=== NM WiFi ==="
  nmcli -f DEVICE,TYPE,STATE,CONNECTION device
  echo "=== $HIL_WIFI_IF addresses ==="
  ip -4 addr show "$HIL_WIFI_IF" 2>/dev/null || true
  echo "=== ip_forward (must be 1 for Docker publish on ${HIL_HOST_IP}) ==="
  cat /proc/sys/net/ipv4/ip_forward 2>/dev/null || true
  echo "=== nft mcc_hil (forward) ==="
  nft list chain inet mcc_hil forward 2>/dev/null || echo "(no mcc_hil table — run: sudo $0 install)"
  echo "=== Listening 8001 ==="
  ss -tlnp | grep 8001 || true
  hil_serial_diagnose
}

cmd_install() {
  require_root
  load_hil_env
  install_udev
  setup_hotspot_nmcli
  setup_firewall_isolation
  setup_chrony
  cmd_status
}

main() {
  local cmd="${1:-status}"
  case "$cmd" in
    install) cmd_install ;;
    hotspot)
      require_root
      load_hil_env
      setup_hotspot_nmcli
      ;;
    status) cmd_status ;;
    *)
      echo "Usage: $0 {install|hotspot|status}" >&2
      echo "  status includes USB-serial check for /dev/ttyMCC_BOX" >&2
      exit 1
      ;;
  esac
}

main "$@"