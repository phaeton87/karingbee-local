# karingbee-local

> Agents: read [maintenance guidance](docs/AGENTS.md) and [operating constraints](AGENTS.md). Never reboot the host server or router.

A local replacement for the UBPet vendor cloud of the **KaringBee C10** smart
litter box (`apis-ru.airrobo-home.com`). One Rust process answers DNS, REST
and MQTT/IM, decodes the box's visit reports, and feeds them to
Lotok (separate server, web UI and Android client).

After setup the litter box never talks to the internet: everything goes to
your own server.

> Русская версия: [README.md](README.md)

## What works

* Device boots without the vendor cloud: `src/api.rs` answers the boot REST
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
* The box does not reliably identify a cat by face or mark. The gateway
  picks the nearest `baseWeight` from `cat/info` for the measured weight;
  close weights can be confused, so correct the cat manually in lotok.
  Field 6 (`catInfoId`) is not used for this: observations did not always
  agree with the manual assignments.
* Visits survive Rust restarts. A missed exit report can cause downtime
  to be included in the reported duration.
* Firmware updates stop: the box no longer sees the vendor update server.

## Architecture

```
KaringBee C10
  ├─ DNS        ───────────────▶ gateway :53
  ├─ HTTPS      ───────────────▶ gateway :8443
  └─ MQTT/TLS   ───────────────▶ gateway :21000

Lotok (Docker)
  └─ local CA + SSL_CERT_FILE ─▶ gateway HTTPS + MQTT/TLS
```

The device accepts a self-signed TLS certificate. `lotok` does verify
TLS, so install the local CA via `SSL_CERT_FILE` and a volume mount.

## Rust build and compatibility check

Build with Rust 1.93, pkg-config and OpenSSL 3 development headers.
The compatibility suite uses Python 3, openssl, loopback, synthetic data and
temporary TLS keys. The systemd network preparation helper still uses Python.

```sh
cargo test --locked
cargo build --release --locked
python3 -B -m unittest discover -s tests
python3 -B tests/parity.py target/release/karingbee-local
```

The gateway keeps the original JSON for each record and indexes timestamps.
It selects just the requested page and streams updates through a synced,
atomically replaced file. The original on-disk order and opaque fields survive.
An external file change triggers a reload on the next history query or mutation.

On Linux, run [`tests/memory.py`](tests/memory.py) with paths to the old
and new release binaries inside a container with `--network none`. It needs
OpenSSL, writable temporary storage and access to the child process in `/proc`.
For 59 and 1,500 synthetic rows it alternates three runs per build, each with
35 HTTPS page requests, 30 MQTT/TLS reports and three visits including retries.
Output includes medians in KiB and milliseconds. PSS + SwapPss sampling at
approximately 2 ms can miss short peaks. The kernel RSS high water mark is
reported separately. Write latency includes disk synchronization.

Before switching, back up the unit, certificate, configuration, key and state.
Wait until no visit or cycle is open. Install the release binary next to the
existing configuration and run it with `--check` and the same
`KARINGBEE_CONFIG`. This validates the state and TLS files without opening a
listener or changing any files. Expect `state=existing` for an upgrade.
The [unit](scripts/lotok-local.service) launches the binary. Run a single writer.

Records, opaque fields and credentials are preserved. The new `_kb_visit`
and `_kb_mode` fields persist an open visit and last mode across restarts.
History backfill uses an exclusive `eventTime` cursor. Tied timestamps stay
on the same page so the next request cannot skip a record.
The waste-bin counter advances once per cleaning or flattening entry.
Check record counts, counter and telemetry. For rollback, wait for pending visits
to finish and restore the previous unit against the current state file.
The service logs event types without credentials or raw traffic.

## Existing network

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

Check for fresh telemetry after deployment.
Full instructions: [docs/SETUP.md](docs/SETUP.md). Protocol notes:
[docs/PROTOCOL.md](docs/PROTOCOL.md). Agent checklist: [docs/AGENTS.md](docs/AGENTS.md).

## Files

| File | Purpose |
|---|---|
| `src/` | Rust gateway, IM/RISP decoder and state management |
| `local.py` | Compatibility reference and rollback |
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
