#!/bin/sh
# Server-side iptables rules: send :443 from the litter box and from the lotok
# Docker container to local.py's REST port (8443 by default).
#
# Why: nginx already occupies :443 on the server, so local.py listens on 8443
# and the kernel redirects the two sources that need it.
#
# Called by lotok-local.service (ExecStartPre=).  Re-run manually after
# restarting the Docker network (the container IP can change then).
# Values come from config.json: device_ip, lotok_container_ip, rest_port.
set -eu

BASE_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
CFG=""
for cand in "${KARINGBEE_CONFIG:-}" "$BASE_DIR/config.json" "$BASE_DIR/../config.json"; do
    if [ -n "$cand" ] && [ -f "$cand" ]; then CFG="$cand"; break; fi
done
if [ -z "$CFG" ]; then echo "redirect.sh: config.json not found" >&2; exit 1; fi

cfg() {
    python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get(sys.argv[2], ""))' "$CFG" "$1"
}

DEVICE_IP=$(cfg device_ip)
CONTAINER_IP=$(cfg lotok_container_ip)
REST_PORT=$(cfg rest_port)
[ -n "$REST_PORT" ] || REST_PORT=8443

add_rule() {
    ip="$1"
    iptables -t nat -C PREROUTING -s "$ip" -p tcp --dport 443 -j REDIRECT --to-port "$REST_PORT" 2>/dev/null \
        || iptables -t nat -I PREROUTING -s "$ip" -p tcp --dport 443 -j REDIRECT --to-port "$REST_PORT"
}

if [ -n "$DEVICE_IP" ]; then add_rule "$DEVICE_IP"; fi
if [ -n "$CONTAINER_IP" ]; then add_rule "$CONTAINER_IP"; fi
