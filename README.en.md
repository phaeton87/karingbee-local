# karingbee-local

> Agents: read [maintenance guidance](docs/AGENTS.md) and [operating constraints](AGENTS.md). Never reboot the host server or router.

A local replacement for the UBPet vendor cloud of the **KaringBee C10** smart
litter box (`apis-ru.airrobo-home.com`). One Python process answers DNS, REST
and MQTT/IM, decodes the box's visit reports, and feeds them to
lotok 2.0.14 (separate web UI + Android + FastAPI client).

After setup the litter box never talks to the internet: everything goes to
your own server.

> Русская версия: [README.md](README.md)

## What works

* Device boots without the vendor cloud: `local.py` answers the boot REST
  calls (`timestamp`, `robot-login`, `queryMemberList`, `im/login`,
  `cat/info`, `notify/config`, `box/config`).
* MQTT/TLS :21000 — local broker that relays messages between the box and lotok.
* State and commands: RISP `1021` (all-state), `1019` (clean / flatten
  operation), periodic `1024` reports.
* Visits: RISP `1025` — field 8 is a `float32` cat weight in kg and `cid` is
  the entry timestamp. A record `{eventTime, catInfoId, weight, costTime,
  eventType: 3, serialNumber}` is stored in `state.json` and served to lotok
  via `POST /catbox-server/web/box/record/new`. A different `cid` with a
  weight while a visit is open closes the previous visit and starts a new one.
* Autostart: `lotok-local.service` (systemd) and a DNS DNAT watchdog on the router.

## Limitations

* No camera/video/vendor health reports — the vendor does not expose them on
  the channels we reproduce.
* The box does not reliably identify a cat by face or mark. `local.py`
  picks the nearest `baseWeight` from `cat/info` for the measured weight;
  close weights can be confused, so correct the cat manually in lotok.
  Field 6 (`catInfoId`) is not used for this: observations did not always
  agree with the manual assignments.
* Restarting `local.py` in the middle of a visit loses the open visit
  (`OPEN_VISIT` is in memory).
* Firmware updates stop: the box no longer sees the vendor update server.

## Architecture

```
KaringBee C10 (192.168.1.100)
  ├─ DNS  :53        ── router DNAT ─────▶ 192.168.1.10:53     local.py DNS
  ├─ HTTPS :443      ── server REDIRECT ──▶ 192.168.1.10:8443   local.py REST
  └─ MQTT/TLS :21000 ────────────────────▶ 192.168.1.10:21000  local.py MQTT

lotok (Docker, 172.25.0.2)
  └─ extra_hosts apis-ru/apis-eu → 192.168.1.10
     + SSL_CERT_FILE=.../local-ca.crt        ──▶ same REST/MQTT endpoints
```

The device accepts a self-signed TLS certificate. `lotok` (Python) does verify
TLS, so install the local CA via `SSL_CERT_FILE` and a volume mount.

## Quick start

```bash
git clone https://github.com/phaeton87/karingbee-local.git /opt/lotok-local
cd /opt/lotok-local
cp config.example.json config.json     # fill in addresses, serial, uid, cats
$EDITOR config.json
./tools/gen-certs.sh 192.168.1.10      # or use your own cert.pem/key.pem/ca.pem

chmod +x scripts/redirect.sh
cp scripts/lotok-local.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now lotok-local
tail -f /opt/lotok-local/monitor.log
```

Router (Keenetic + Entware): copy `router/watch.sh` to `/opt/watch.sh` (edit
the two IP addresses), `router/S56lotok-watch` to `/opt/etc/init.d/`, then run
`/opt/etc/init.d/S56lotok-watch start`.

Add to lotok's `docker-compose.yml`:

```yaml
    extra_hosts:
      - "apis-ru.airrobo-home.com:192.168.1.10"
      - "apis-eu.airrobo-home.com:192.168.1.10"
    volumes:
      - /opt/lotok-local/ca.pem:/usr/local/share/ca-certificates/local-ca.crt:ro
    environment:
      - SSL_CERT_FILE=/usr/local/share/ca-certificates/local-ca.crt
      - LOTOK_REST_REFRESH_SECONDS=15
```

Then `docker compose up -d --force-recreate lotok` and reboot the litter box.
Full instructions: [docs/SETUP.md](docs/SETUP.md). Protocol notes:
[docs/PROTOCOL.md](docs/PROTOCOL.md). Agent checklist: [docs/AGENTS.md](docs/AGENTS.md).

## Files

| File | Purpose |
|---|---|
| `local.py` | DNS :53, MQTT/TLS :21000, HTTPS :8443, `1025` visits, `state.json` |
| `ubpet_wire.py` | dependency-free protobuf IM/RISP decoder |
| `config.example.json` | config template (all fields explained in the docs) |
| `tools/gen-certs.sh` | generates `ca.pem`, `cert.pem`, `key.pem` with vendor-host SANs |
| `scripts/lotok-local.service` | systemd unit |
| `scripts/redirect.sh` | iptables REDIRECT `:443 → :8443` for the box and lotok container |
| `router/watch.sh` | Keenetic-compatible DNS DNAT watchdog |
| `router/S56lotok-watch` | Entware init script |
| `docs/SETUP.md` | step-by-step setup, config values, verification, rollback |
| `docs/PROTOCOL.md` | reverse-engineered protocol: REST, MQTT/IM/RISP, `1025`, commands |
| `docs/AGENTS.md` | short checklist for agents: what to verify, what not to guess |
| `tests/` | decoder unit tests (`python3 -m unittest`) |

`config.json`, `state.json`, `monitor.log` and TLS certificates/keys are in
`.gitignore` — no serial numbers, UIDs, IPs or cat names are in this repository.

MIT licence (`LICENSE`). Not affiliated with UBTech / Airrobo / KaringBee.
