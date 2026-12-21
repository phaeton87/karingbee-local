#!/bin/sh
# Router-side watchdog: DNAT DNS queries from the litter box to karingbee-local.
#
# Keenetic NDMS periodically flushes custom iptables rules, so re-check and
# re-add them every 10 seconds.  Tested on Keenetic with Entware.
#
# EDIT THE TWO LINES BELOW (or export the variables before running):
#   DEVICE_IP  — static LAN IP of the KaringBee C10
#   SERVER_IP  — LAN IP of the server running local.py
DEVICE_IP="${DEVICE_IP:-192.168.1.100}"
SERVER_IP="${SERVER_IP:-192.168.1.10}"

while true; do
    for proto in udp tcp; do
        if ! iptables -t nat -C PREROUTING -s "$DEVICE_IP" -p "$proto" --dport 53 \
                -j DNAT --to-destination "$SERVER_IP:53" 2>/dev/null; then
            iptables -t nat -I PREROUTING -s "$DEVICE_IP" -p "$proto" --dport 53 \
                -j DNAT --to-destination "$SERVER_IP:53"
        fi
    done
    sleep 10
done
