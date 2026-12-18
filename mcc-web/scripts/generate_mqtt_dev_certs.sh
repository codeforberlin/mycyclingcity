#!/usr/bin/env bash
# Generate DEV/HIL MQTTS certificates into /data/var/mcc/mosquitto/certs/
# Layout matches PROD (fullchain.pem + privkey.pem); ca.pem is for ESP config/fetch.
# Idempotent: skips when fullchain+privkey exist unless FORCE=1.
set -euo pipefail

CERT_DIR="${MCC_MQTT_CERT_DIR:-${MCC_DATA_DIR:-/data/var/mcc}/mosquitto/certs}"
FORCE="${FORCE:-0}"
DAYS="${MCC_MQTT_CERT_DAYS:-825}"
MOSQUITTO_UID="${MCC_MOSQUITTO_UID:-1883}"
MOSQUITTO_GID="${MCC_MOSQUITTO_GID:-1883}"

FULLCHAIN="$CERT_DIR/fullchain.pem"
PRIVKEY="$CERT_DIR/privkey.pem"
CA_PEM="$CERT_DIR/ca.pem"
CA_KEY="$CERT_DIR/ca-key.pem"
SERVER_CSR="$CERT_DIR/server.csr"
SERVER_CRT="$CERT_DIR/server.crt"
OPENSSL_CFG="$CERT_DIR/openssl-san.cnf"

if [[ -f "$FULLCHAIN" && -f "$PRIVKEY" && "$FORCE" != "1" ]]; then
  echo "MQTT TLS certs already present in $CERT_DIR (set FORCE=1 to regenerate)"
  exit 0
fi

if ! command -v openssl >/dev/null 2>&1; then
  echo "ERROR: openssl required to generate MQTT DEV certificates" >&2
  exit 1
fi

mkdir -p "$CERT_DIR"
chmod 755 "$CERT_DIR"

HOSTNAME_FQDN="$(hostname -f 2>/dev/null || hostname 2>/dev/null || echo localhost)"
HOSTNAME_SHORT="$(hostname -s 2>/dev/null || echo localhost)"

cat >"$OPENSSL_CFG" <<EOF
[req]
default_bits = 2048
prompt = no
default_md = sha256
distinguished_name = dn
req_extensions = v3_req

[dn]
CN = mcc-mqtt-dev
O = MyCyclingCity DEV
C = DE

[v3_req]
basicConstraints = CA:FALSE
keyUsage = digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = @alt_names

[alt_names]
DNS.1 = localhost
DNS.2 = mosquitto
DNS.3 = ${HOSTNAME_SHORT}
DNS.4 = ${HOSTNAME_FQDN}
DNS.5 = mycyclingcity.net
IP.1 = 127.0.0.1
IP.2 = 10.42.0.1
EOF

# Mini-CA so ESP can verify via mqtt_ca_pem (real TLS path, not setInsecure).
openssl req -x509 -newkey rsa:2048 -nodes \
  -keyout "$CA_KEY" \
  -out "$CA_PEM" \
  -days "$DAYS" \
  -subj "/CN=MCC MQTT DEV CA/O=MyCyclingCity DEV/C=DE" \
  >/dev/null 2>&1

openssl req -newkey rsa:2048 -nodes \
  -keyout "$PRIVKEY" \
  -out "$SERVER_CSR" \
  -config "$OPENSSL_CFG" \
  >/dev/null 2>&1

openssl x509 -req \
  -in "$SERVER_CSR" \
  -CA "$CA_PEM" \
  -CAkey "$CA_KEY" \
  -CAcreateserial \
  -out "$SERVER_CRT" \
  -days "$DAYS" \
  -extensions v3_req \
  -extfile "$OPENSSL_CFG" \
  >/dev/null 2>&1

# fullchain = leaf (+ CA for clients that want chain); Mosquitto uses leaf+key.
cat "$SERVER_CRT" "$CA_PEM" >"$FULLCHAIN"

chmod 644 "$FULLCHAIN" "$CA_PEM" "$SERVER_CRT"
chmod 644 "$PRIVKEY"
chmod 600 "$CA_KEY" 2>/dev/null || true

# Prefer Mosquitto container UID for key readability.
if chown -R "$MOSQUITTO_UID:$MOSQUITTO_GID" "$CERT_DIR" 2>/dev/null; then
  :
elif command -v sudo >/dev/null 2>&1 && sudo -n chown -R "$MOSQUITTO_UID:$MOSQUITTO_GID" "$CERT_DIR" 2>/dev/null; then
  :
fi

# Keep credentials dir writable by web for ACL sync (parent may have been chowned).
CRED_PARENT="$(dirname "$CERT_DIR")"
WEB_UID="${MCC_CONTAINER_UID:-$(id -u)}"
WEB_GID="${MCC_CONTAINER_GID:-$(id -g)}"
if [[ -d "$CRED_PARENT" ]]; then
  chown "$WEB_UID:$WEB_GID" "$CRED_PARENT" 2>/dev/null || true
  for f in passwd acl .acl_manifest; do
    [[ -e "$CRED_PARENT/$f" ]] || continue
    chown "$WEB_UID:$WEB_GID" "$CRED_PARENT/$f" 2>/dev/null || true
  done
fi

rm -f "$SERVER_CSR" "$CERT_DIR/ca.srl" 2>/dev/null || true

echo "Generated MQTT DEV TLS certs in $CERT_DIR"
echo "  fullchain.pem  privkey.pem  ca.pem (for ESP mqtt_ca_pem)"
