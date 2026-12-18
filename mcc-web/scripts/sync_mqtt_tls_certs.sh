#!/usr/bin/env bash
# Copy Apache Let's Encrypt certs into the Mosquitto MQTTS cert directory, then SIGHUP.
# Intended for PROD (cbm-srv1) as a Certbot deploy-hook.
# Overwrites the same paths used by generate_mqtt_dev_certs.sh (fullchain.pem / privkey.pem).
set -euo pipefail

LE_LIVE="${MCC_LE_LIVE_DIR:-/etc/letsencrypt/live/mycyclingcity.net}"
CERT_DIR="${MCC_MQTT_CERT_DIR:-${MCC_DATA_DIR:-/data/var/mcc}/mosquitto/certs}"
MOSQUITTO_UID="${MCC_MOSQUITTO_UID:-1883}"
MOSQUITTO_GID="${MCC_MOSQUITTO_GID:-1883}"
COMPOSE_DIR="${COMPOSE_DIR:-${MCC_COMPOSE_DIR:-/data/appl/mcc/mcc-web}}"
SRC_FULLCHAIN="${LE_LIVE}/fullchain.pem"
SRC_PRIVKEY="${LE_LIVE}/privkey.pem"

if [[ ! -f "$SRC_FULLCHAIN" || ! -f "$SRC_PRIVKEY" ]]; then
  echo "ERROR: Let's Encrypt files missing under $LE_LIVE" >&2
  exit 1
fi

mkdir -p "$CERT_DIR"
install -m 644 "$SRC_FULLCHAIN" "$CERT_DIR/fullchain.pem"
install -m 644 "$SRC_PRIVKEY" "$CERT_DIR/privkey.pem"

# PROD uses system CA on ESP — remove DEV ca.pem so config/fetch does not send it.
rm -f "$CERT_DIR/ca.pem" "$CERT_DIR/ca-key.pem" "$CERT_DIR/server.crt" \
  "$CERT_DIR/openssl-san.cnf" 2>/dev/null || true

if chown -R "$MOSQUITTO_UID:$MOSQUITTO_GID" "$CERT_DIR" 2>/dev/null; then
  :
elif command -v sudo >/dev/null 2>&1 && sudo -n chown -R "$MOSQUITTO_UID:$MOSQUITTO_GID" "$CERT_DIR" 2>/dev/null; then
  :
fi

echo "Synced LE certs -> $CERT_DIR"

reload_mosquitto() {
  if command -v docker >/dev/null 2>&1; then
    local cid
    cid="$(docker ps -q -f name=mosquitto 2>/dev/null | head -n1 || true)"
    if [[ -n "$cid" ]]; then
      docker kill -s HUP "$cid" >/dev/null
      echo "Sent SIGHUP to Mosquitto container $cid"
      return 0
    fi
  fi
  if [[ -x "$COMPOSE_DIR/scripts/mcc-docker.sh" ]]; then
    (
      cd "$COMPOSE_DIR"
      ./scripts/mcc-docker.sh compose kill -s HUP mosquitto 2>/dev/null
    ) && echo "Sent SIGHUP via mcc-docker.sh" && return 0
  fi
  echo "WARN: Mosquitto container not found — restart mosquitto after cert sync" >&2
  return 0
}

reload_mosquitto
