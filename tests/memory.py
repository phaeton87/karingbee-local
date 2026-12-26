"""Compare two release binaries on identical synthetic HTTPS / MQTT work.

Run on Linux with access to the child's /proc/PID/smaps_rollup. Execute with
external networking disabled. No actual device or installation data is used.
"""
import json
from pathlib import Path
import socket
from statistics import median
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time

from parity import Gateway, body_1025, field, fixture, im_payload, packet, recv_packet, risp_frame

HISTORY = "/catbox-server/web/box/record/new"


def sample(pid):
    stat = {}
    for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
        key, _, value = line.partition(":")
        if key in ("Pss", "SwapPss", "Pss_Anon", "Pss_File"):
            stat[key] = int(value.split()[0])
    return stat["Pss"] + stat["SwapPss"], stat["SwapPss"], stat["Pss_Anon"], stat["Pss_File"]


def run(binary, base, cfg, events):
    raw = json.dumps({"records": events, "box": cfg["box"], "extra": ["preserve"]})
    state = Path(cfg["state_path"])
    state.write_text(raw)
    g = Gateway(binary, base, cfg)
    with g.running() as process:
        idle = sample(process.pid)
        readings = [idle]
        done = Event()

        def monitor():
            while not done.wait(.002):
                readings.append(sample(process.pid))

        sampler = Thread(target=monitor)
        sampler.start()
        try:
            durations = []
            for repeat in range(35):
                start = time.perf_counter()
                page = g.api(HISTORY, "POST", {"size": 30})["data"]["records"]
                elapsed = (time.perf_counter() - start) * 1000
                assert page == events[:-31:-1]
                if repeat >= 5:
                    durations.append(elapsed)
            assert state.read_text() == raw
            after_page = sample(process.pid)

            def creds(which):
                return g.api("/v1/ubtechinc-im-manager/im/login", "POST", {"type": which})["data"]

            device, client = creds(1), creds(2)
            with g.mqtt(device) as tx, g.mqtt(client) as rx:
                def publish(n, weight):
                    data = im_payload(risp_frame(1025, body_1025(weight)), cid=f"{n}+100")
                    tx.sendall(packet(0x30, field(device["pubTopic"]) + data))
                    assert recv_packet(rx) == (0x30, field(client["subTopic"]) + data)

                start = time.perf_counter()
                for n in range(30):
                    publish(1701000000000+n*10000, None)
                telemetry = (time.perf_counter() - start)*1000/30
                start = time.perf_counter()
                for n in range(3):
                    stamp = 1702000000000+n*60000
                    publish(stamp, 4.11)
                    publish(stamp, 4.11)
                    publish(stamp+20000, None)
                write = (time.perf_counter() - start)*1000/3
            saved = json.loads(state.read_bytes())
            assert saved["extra"] == ["preserve"] and saved["records"][:-3] == events
            assert g.api(HISTORY, "POST", {"size": 3})["data"]["records"] == saved["records"][:-4:-1]
            time.sleep(.1)
            final = sample(process.pid)
        finally:
            done.set()
            sampler.join()
        readings.extend([after_page, final])
        hwm = next(int(line.split()[1]) for line in Path(f"/proc/{process.pid}/status").read_text().splitlines()
                   if line.startswith("VmHWM:"))
    return dict(start_kib=idle[0], after_reads_kib=after_page[0], settled_kib=final[0],
                settled_anon_kib=final[2], settled_file_kib=final[3],
                sampled_peak_kib=max(t[0] for t in readings), max_swap_pss_kib=max(t[1] for t in readings),
                peak_anon_kib=max(t[2] for t in readings),
                max_rss_kib=hwm, page_ms=median(durations), report_ms=telemetry,
                visit_ms=write)


def main(old, new):
    if not __debug__ or {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise SystemExit("Run with Python assertions inside a --network none container")
    with TemporaryDirectory() as tmp:
        base = Path(tmp)
        cfg = fixture(base)
        for count in (59, 1500):
            history = [dict(eventTime=1700000000000 + i*60000, eventType=3, weight=4.1,
                            serialNumber=cfg["serial"], catInfoId=1001, costTime=41)
                       for i in range(count)]
            results = {"old": [], "new": []}
            for order in (("old", "new"), ("new", "old"), ("old", "new")):
                for name in order:
                    results[name].append(run(old if name == "old" else new, base, cfg, history))
            for name, rows in results.items():
                print(count, name, json.dumps({
                    k: round(median(r[k] for r in rows), 3) for k in rows[0]
                }), flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:])
