#!/usr/bin/env bash
# Generate a local CA and a TLS certificate for the vendor hostnames.
#
#   ./tools/gen-certs.sh 192.168.1.10 [directory]
#
# Output (default directory: repository root):
#   ca.pem   — CA certificate, install into lotok/Python trust (SSL_CERT_FILE)
#   ca.key   — CA private key (keep secret)
#   cert.pem — server certificate (SAN: apis-ru/eu.airrobo-home.com + server IP)
#   key.pem  — server private key (keep secret)
#
# The litter box (ESP32/mbedTLS) was observed to accept a self-signed server
# certificate without any CA, so cert.pem/key.pem are enough for the device.
# Python clients (lotok) do verify TLS: point SSL_CERT_FILE at ca.pem.
set -euo pipefail

SERVER_IP="${1:?usage: $0 <server_ip> [output_dir]}"
OUT="${2:-$(cd "$(dirname "$0")/.." && pwd)}"
mkdir -p "$OUT"
cd "$OUT"

if [ -e cert.pem ] || [ -e key.pem ] || [ -e ca.pem ]; then
    echo "certificates already exist in $OUT; remove them first if you want to regenerate" >&2
    exit 1
fi

openssl genrsa -out ca.key 4096 2>/dev/null
openssl req -x509 -new -nodes -key ca.key -sha256 -days 3650 -out ca.pem \
    -subj "/CN=karingbee-local CA"

cat > server.ext <<EOF
basicConstraints=CA:FALSE
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=DNS:apis-ru.airrobo-home.com,DNS:apis-eu.airrobo-home.com,IP:${SERVER_IP}
EOF

openssl genrsa -out key.pem 2048 2>/dev/null
openssl req -new -key key.pem -subj "/CN=apis-ru.airrobo-home.com" -out server.csr
openssl x509 -req -in server.csr -CA ca.pem -CAkey ca.key -CAcreateserial \
    -out cert.pem -days 3650 -sha256 -extfile server.ext

chmod 600 key.pem ca.key
rm -f server.csr server.ext ca.srl

echo "OK: ca.pem cert.pem key.pem written to $OUT"
echo "Now copy them to /opt/lotok-local/ (or run this script from there)."
