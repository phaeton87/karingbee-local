"""Exercise the release binary using synthetic devices on loopback only.

The Python reference only runs in-process on temporary state and MemoryHTTP.
No port, configuration or certificate from the working installation is used.
"""

import contextlib
import copy
import http.client
import json
import os
from pathlib import Path
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import time
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from test_decode import body_1025, fv, im_payload, risp_frame, varint
from ubpet_wire import summarize_im_message

LOOP = socket.gethostbyname("localhost")
assert LOOP.startswith("127."), "loopback only"


def free_port(sock_type):
    with socket.socket(type=sock_type) as sock:
        sock.bind((LOOP, 0))
        return sock.getsockname()[1]


def fixture(base):
    mqtt = free_port(socket.SOCK_STREAM)
    rest = free_port(socket.SOCK_STREAM)
    while rest == mqtt:
        rest = free_port(socket.SOCK_STREAM)
    cfg = {
        "bind_ip": LOOP, "server_ip": LOOP, "router_ip": "",
        "serial": "fixture", "device_uid": 100002, "user_uid": 100001,
        "cats": [{"catInfoId": 1001, "baseWeight": 4.1, "nickname": "A"},
                 {"catInfoId": 1002, "baseWeight": 4.3, "nickname": "B"}],
        "box": {"boxUseTimes": 7, "boxFullAlert": 10, "boxFullMax": 50},
        "rest_port": rest, "mqtt_port": mqtt, "dns_port": free_port(socket.SOCK_DGRAM),
        "state_path": str(base / "state.json"), "log_path": str(base / "monitor.log"),
        "cert_path": str(base / "cert.pem"), "key_path": str(base / "key.pem"),
    }
    subprocess.run([
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
        "-subj", "/CN=localhost", "-addext", f"subjectAltName=DNS:localhost,IP:{LOOP}",
        "-keyout", cfg["key_path"], "-out", cfg["cert_path"],
    ], check=True, stderr=subprocess.DEVNULL)
    return cfg


class MemoryHTTP:
    def __init__(self, method, path, data):
        body = json.dumps(data).encode()
        self.packet = (f"{method} {path} HTTP/1.1\r\nContent-Length: {len(body)}\r\n\r\n"
                       .encode() + body)

    def recv(self, _size):
        assert self.packet
        request, self.packet = self.packet, b""
        return request

    def sendall(self, response):
        self.response = json.loads(response.split(b"\r\n\r\n", 1)[1])

    def settimeout(self, _seconds):
        pass

    def close(self):
        pass


class Gateway:
    def __init__(self, binary, base, cfg):
        self.binary = str(Path(binary).resolve())
        self.cfg = cfg
        self.config = base / "rust.json"
        self.config.write_text(json.dumps(cfg))
        self.env = dict(os.environ, KARINGBEE_CONFIG=str(self.config))
        self.tls = ssl.create_default_context(cafile=cfg["cert_path"])

    def check(self):
        return subprocess.check_output([self.binary, "--check"], env=self.env, text=True)

    @contextlib.contextmanager
    def running(self):
        process = subprocess.Popen([self.binary], env=self.env)
        try:
            until = time.monotonic() + 5
            while True:
                try:
                    self.api("/v1/client-auth-service/api/timestamp")
                    break
                except ConnectionRefusedError:
                    assert process.poll() is None and time.monotonic() < until
                    time.sleep(.01)
            yield process
        finally:
            process.terminate()
            process.wait(timeout=5)

    def api(self, path, method="GET", data=None):
        c = http.client.HTTPSConnection(
            LOOP, self.cfg["rest_port"], timeout=4, context=self.tls)
        try:
            c.request(method, path, json.dumps(data or {}).encode())
            response = c.getresponse()
            assert response.status == 200, (response.status, path)
            return json.loads(response.read())
        finally:
            c.close()

    @contextlib.contextmanager
    def mqtt(self, creds):
        addr = (LOOP, self.cfg["mqtt_port"])
        with socket.create_connection(addr, timeout=4) as raw:
            with self.tls.wrap_socket(raw, server_hostname="localhost") as peer:
                body = field("MQTT") + b"\x04\xc2\0\x14"
                body += b"".join(field(creds[key]) for key in (
                    "clientId", "mqttUserName", "mqttPassword"))
                peer.sendall(packet(0x10, body))
                assert recv_packet(peer) == (0x20, b"\0\0")
                peer.sendall(packet(0x82, b"\0\x01" + field(creds["subTopic"]) + b"\x01"))
                assert recv_packet(peer) == (0x90, b"\0\x01\x01")
                peer.sendall(b"\xc0\0")
                assert recv_packet(peer) == (0xD0, b"")
                yield peer


def field(name):
    data = name.encode()
    return struct.pack(">H", len(data)) + data


def packet(hdr, payload):
    return bytes([hdr]) + varint(len(payload)) + payload


def recv_packet(peer):
    hdr = peer.recv(1)[0]
    length = 0
    for shift in range(0, 28, 7):
        byte = peer.recv(1)[0]
        length |= (byte & 127) << shift
        if byte < 128:
            break
    data = b""
    while len(data) < length:
        part = peer.recv(length-len(data))
        assert part
        data += part
    return hdr, data


def reference_test(binary, base, cfg, gateway):
    pycfg = dict(cfg, state_path=str(base / "reference-state.json"),
                 log_path=str(base / "reference.log"))
    config = base / "reference.json"
    config.write_text(json.dumps(pycfg))
    with mock.patch.dict(os.environ, {"KARINGBEE_CONFIG": str(config)}):
        import local
    local.LOG.close()
    local.log = lambda *args: None
    credentials = {k: gateway.api("/v1/ubtechinc-im-manager/im/login", "POST",
                                  {"type": i})["data"]
                   for i, k in enumerate(("device_creds", "lotok_creds"), start=1)}
    local.ST.update(credentials)
    local.save_state()
    cases = [
        ("GET", "/v1/client-auth-service/api/timestamp", {}),
        ("GET", "/user-service-rest/v2/robot-login", {}),
        ("GET", "/user-service-rest/v2/robot/common/queryMemberList?id=fixture", {}),
        ("POST", "/v1/ubtechinc-im-manager/im/login", {"type": 1}),
        ("POST", "/v1/ubtechinc-im-manager/im/login", {"type": 2}),
        ("POST", "/user-service-rest/v2/user/login", {}),
        ("GET", "/user-service-rest/v2/robot/common/device/list", {}),
        ("GET", "/v1/ubtechinc-im-manager/im/friends", {}),
        ("GET", "/v1/ubtechinc-im-manager/im/online/device/", {}),
        ("GET", "/catbox-server/app/cat/info", {}),
        ("GET", "/catbox-server/web/cat/info", {}),
        ("GET", "/catbox-server/app/notify/config", {}),
        ("GET", "/catbox-server/app/box/config", {}),
        ("GET", "/catbox-server/box/config/allConfig", {}),
        ("GET", "/catbox-server/box/config/box-use-times/", {}),
        ("GET", "/catbox-server/app/deodorant-block/status", {}),
        ("GET", "/catbox-server/box/config/box-use-times/reset", {}),
        ("POST", "/catbox-server/web/box/record/new", {}),
        ("POST", "/unsupported", {}),
    ]

    def compare(expected, actual):
        if isinstance(expected, dict):
            assert set(expected) == set(actual)
            for k, template in expected.items():
                if k in ("timestamp", "currentTimes", "expireAt"):
                    assert abs(template-actual[k]) < (2 if k == "timestamp" else 2000)
                elif k in ("token", "refreshToken") and isinstance(template, str):
                    assert isinstance(actual[k], str) and actual[k]
                else:
                    compare(template, actual[k])
        else:
            assert expected == actual

    for method, path, data in cases:
        memory = MemoryHTTP(method, path, data)
        local.handle_rest(memory, None)
        compare(memory.response, gateway.api(path, method, data))
    print(f"REST parity: {len(cases)} cases (excluding generated token values and timestamps)")
    n = 0
    for cmd, body in [(1021, fv(2, 1) + fv(18, 1700000000)),
                      (1021, fv(1, 8) + fv(2, 7)), (1019, fv(1, 3) + fv(2, 1)),
                      (1025, body_1025(4.3)), (1025, body_1025(None))]:
        for seq in (1,127,128,16383,16384,32767):
            data = im_payload(risp_frame(cmd, body, seq=seq))
            actual = json.loads(subprocess.check_output([binary, "--decode", data.hex()]))
            assert actual == summarize_im_message(data)
            n += 1
    print(f"IM/RISP decoder parity: {n} frames")
    return credentials, local


def main(binary):
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        cfg = fixture(base)
        gateway = Gateway(binary, base, cfg)
        state = Path(cfg["state_path"])
        assert "state=new" in gateway.check() and not state.exists()
        assert not Path(cfg["log_path"]).exists()
        box = "/catbox-server/box/config/box-use-times/"
        feed = "/catbox-server/web/box/record/new"

        def publish(data):
            tx.sendall(packet(0x30, field(device["pubTopic"]) + data))
            assert recv_packet(rx) == (0x30, field(client["subTopic"]) + data)

        def visit(t, weight):
            payload = im_payload(risp_frame(1025, body_1025(weight)), cid=f"{t}+100")
            publish(payload)
            local.on_1025(summarize_im_message(payload))

        def mode(cmd, value, attr):
            publish(im_payload(risp_frame(cmd, fv(1, value), attr=attr)))
            local.on_state(dict(risp_cmd=cmd, risp_attr=attr, w_mode=value))

        with gateway.running():
            credentials, local = reference_test(binary, base, cfg, gateway)
            device, client = credentials["device_creds"], credentials["lotok_creds"]
            with socket.socket(type=socket.SOCK_DGRAM) as dns:
                dns.settimeout(3)
                dest = (LOOP, cfg["dns_port"])
                dns.sendto(b"\x00", dest)
                question = b"\x07apis-eu\x0cairrobo-home\x03com\0\0\x01\0\x01"
                dns.sendto(struct.pack(">6H", 42, 256, 1, 0, 0, 0) + question, dest)
                reply = dns.recv(4096)
                assert reply[:2] == struct.pack(">H", 42)
                assert reply.endswith(socket.inet_aton(LOOP))
            with gateway.mqtt(device) as tx, gateway.mqtt(client) as rx:
                # A split packet in one direction must survive activity from its peer.
                probe = im_payload(risp_frame(1021, attr=1))
                request = packet(0x30, field(client["pubTopic"]) + probe)
                rx.sendall(request[:3])
                publish(b"opaque")
                rx.sendall(request[3:])
                assert recv_packet(tx) == (0x30, field(device["subTopic"]) + probe)
                for n in (0, 2, 2, 0, 3):
                    mode(1021, n, 2)
                mode(1021, 0, 1)
                assert gateway.api(box)["data"] == local.box_payload()
                visit(1700000010000, 4.11)
                visit(1700000010000, 4.11)
                assert not gateway.api(feed, "POST")["data"]["records"]
        before = state.read_bytes()
        assert "pending_visit=true" in gateway.check()
        assert before == state.read_bytes()
        with gateway.running():
            for i, expected in enumerate((device, client), 1):
                actual = gateway.api("/v1/ubtechinc-im-manager/im/login", "POST", {"type": i})
                assert actual["data"] == expected
            with gateway.mqtt(device) as tx, gateway.mqtt(client) as rx:
                mode(1024, 3, 6)
                mode(1024, 0, 6)
                mode(1024, 2, 6)
                assert gateway.api(box)["data"] == local.box_payload()
                visit(1700000020000, 4.3)
                visit(1700000030000, None)
                visit(1700000030000, None)
                records = gateway.api(feed, "POST")["data"]["records"]
                expected = copy.deepcopy(local.ST["records"][::-1])
                assert len(records) == len(expected) == 2
                for row, ref in zip(records, expected):
                    # Different process start/stop, no shared clock.
                    assert abs(row["costTime"]-ref["costTime"]) <= 1
                    assert row["costTime"] >= 1
                    ref["costTime"] = row["costTime"]
                assert records == expected
                assert gateway.api(feed, "POST", {"size": 1})["data"]["records"] == records[:1]
                assert gateway.api(feed, "POST", {"messageType": 1})["data"]["records"] == []
                publish(im_payload(risp_frame(1025, body_1025(4.11)), cid="1700000010000+100"))
                publish(im_payload(risp_frame(1025, body_1025(None)), cid="1700000030000+100"))
                assert gateway.api(feed, "POST")["data"]["records"] == records
                assert gateway.api(box+"reset", "PUT") == {"code": 0, "data": {}}
                assert gateway.api(box)["data"]["boxUseTimes"] == 0
        after = state.read_bytes()
        with gateway.running():
            assert gateway.api(feed, "POST")["data"]["records"] == records
            assert gateway.api(box)["data"]["boxUseTimes"] == 0
        assert state.read_bytes() == after
        assert "pending_visit=false" in gateway.check()
        log = Path(cfg["log_path"]).read_text()
        for c in (device, client):
            for key in ("mqttPassword", "refreshToken", "subTopic", "clientId"):
                assert c[key] not in log
        # Python rollback must read the complete history and the same IM peers.
        local.STATE = str(state)
        rollback = local.load_state()
        assert rollback["records"][::-1] == records
        assert rollback["box"]["boxUseTimes"] == 0
        assert all(rollback[k] == v for k, v in credentials.items())
        assert "_kb_visit" not in rollback
        print("DNS, HTTPS, MQTT/TLS relay, counters, history, restart and Python readback OK")

        # Existing Python installation with >2 pages and a timestamp tie at the boundary.
        history = [dict(recordId=i, eventTime=1700000000000 - i * 1000,
                        eventType=3, costTime=31, weight=4.3) for i in range(73)]
        history[30]["eventTime"] = history[29]["eventTime"]
        rollback["records"] = history
        state.write_text(json.dumps(rollback))
        before = state.read_bytes()
        with gateway.running():
            fetched = []
            for cursor, n in [("0", 31), (history[30]["eventTime"], 30),
                              (str(history[60]["eventTime"]), 12), (history[72]["eventTime"], 0)]:
                page = gateway.api(feed, "POST", {"eventTime": cursor, "size": 30})["data"]["records"]
                assert len(page) == n
                fetched.extend(page)
            assert fetched == history
            assert gateway.api(feed, "POST", {"size": 30})["data"]["records"] == history[:30]
        assert before == state.read_bytes()
        print("Backfill: 73 records, tied timestamps, string/integer cursors, EOF OK")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    main(str(Path(sys.argv[1]).resolve()))
