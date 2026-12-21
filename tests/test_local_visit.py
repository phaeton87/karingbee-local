"""Visit-record logic of local.py, without opening any network sockets."""

import importlib.util
import json
import os
import struct
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def fv(n, v):
    out = bytearray()
    x = n << 3 | 0
    while True:
        out.append((x & 0x7F) | (0x80 if x > 0x7F else 0))
        x >>= 7
        if not x:
            break
    out2 = bytearray()
    while True:
        out2.append((v & 0x7F) | (0x80 if v > 0x7F else 0))
        v >>= 7
        if not v:
            break
    return bytes(out) + bytes(out2)


def fb(n, b):
    # only for short lengths (<128) used here
    return bytes([n << 3 | 2, len(b)]) + b


def body_1025(weight=None):
    b = fb(1, b"AA000000000000000") + fv(2, 1790000000000) + fv(4, 31) + fv(5, 100001)
    if weight is not None:
        b += fv(6, 1001) + fv(7, 61) + b"\x45" + struct.pack("<f", weight)
    return b


class TestVisitLogic(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cfg = {
            "server_ip": "127.0.0.1",
            "router_ip": "127.0.0.1",
            "serial": "AA000000000000000",
            "user_uid": 100001,
            "device_uid": 100002,
            "cats": [{"catInfoId": 1001, "nickname": "Cat", "weight": 4.1, "baseWeight": 4.1}],
            "state_path": os.path.join(self.tmp.name, "state.json"),
            "log_path": os.path.join(self.tmp.name, "monitor.log"),
            "cert_path": os.path.join(self.tmp.name, "cert.pem"),
            "key_path": os.path.join(self.tmp.name, "key.pem"),
        }
        p = os.path.join(self.tmp.name, "config.json")
        with open(p, "w") as f:
            json.dump(cfg, f)
        os.environ["KARINGBEE_CONFIG"] = p
        spec = importlib.util.spec_from_file_location("kb_local_under_test", os.path.join(REPO, "local.py"))
        self.local = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.local)

    def tearDown(self):
        try:
            self.local.LOG.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def test_visit_opened_and_closed(self):
        loc = self.local
        inside = {"cid": "1790000000000+1", "risp_cmd": 1025, "risp_body_hex": body_1025(4.3).hex()}
        loc.on_1025(inside)
        self.assertEqual(loc.OPEN_VISIT["weight"], 4.3)
        self.assertEqual(loc.OPEN_VISIT["cat"], 1001)

        empty = {"cid": "1790000000000+2", "risp_cmd": 1025, "risp_body_hex": body_1025().hex()}
        loc.on_1025(empty)
        rec = loc.ST["records"][-1]
        self.assertEqual(rec["eventTime"], 1790000000000)
        self.assertEqual(rec["catInfoId"], 1001)
        self.assertAlmostEqual(rec["weight"], 4.3, places=3)
        self.assertEqual(rec["eventType"], 3)
        self.assertEqual(rec["serialNumber"], "AA000000000000000")
        self.assertIsNone(loc.OPEN_VISIT["t0"])

    def test_same_cid_does_not_reopen_every_10s(self):
        loc = self.local
        for _ in range(3):
            loc.on_1025({"cid": "1790000000000+1", "risp_cmd": 1025, "risp_body_hex": body_1025(4.3).hex()})
        self.assertEqual(len(loc.ST["records"]), 0)
        self.assertTrue(loc.OPEN_VISIT["t0"])


if __name__ == "__main__":
    unittest.main()
