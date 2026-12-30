#!/bin/sh
# Keep the two existing per-device DNS rules before XKeen's early MAC return.
# Set the real addresses only on the appliance.
DEVICE_IP="${DEVICE_IP:-192.168.1.100}"
SERVER_IP="${SERVER_IP:-192.168.1.10}"

check_rules() {
    listing=$(iptables -t nat -S PREROUTING) || return 1
    # Match exactly the two rules this service owns. Leave all other rules alone.
    shadowed=$(printf '%s\n' "$listing" | awk -v src="$DEVICE_IP/32" -v dst="$SERVER_IP:53" '
        /--match-set xkeen_deny_mac src/ && /-j RETURN/ {blocked=1}
        blocked && $1=="-A" && $2=="PREROUTING" && $3=="-s" && $4==src && $5=="-p" {
            proto=$6
            if ($0=="-A PREROUTING -s " src " -p " proto " -m " proto " --dport 53 -j DNAT --to-destination " dst)
                print proto
        }
    ') || return 1

    shadowed=" $(printf '%s\n' "$shadowed" | tr '\n' ' ') "
    for proto in udp tcp; do
        set -- PREROUTING -s "$DEVICE_IP" -p "$proto" --dport 53 -j DNAT --to-destination "$SERVER_IP:53"
        if iptables -t nat -C "$@" 2>/dev/null; then
            case "$shadowed" in
                *" $proto "*) iptables -t nat -D "$@" || return 1 ;;
                *) continue ;;
            esac
        fi
        iptables -t nat -I "$@" || return 1
    done
}

if [ "${LOTOK_WATCH_ONCE:-0}" = 1 ]; then
    check_rules
    exit $?
fi
while :; do
    check_rules || echo "Lotok DNS policy check failed" >&2
    sleep 10
done
