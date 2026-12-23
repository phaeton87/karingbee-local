"""Waste-bin counter: seeding, increments on cleaning/flatten entry, payload."""

import importlib.util
import json
import os
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestBoxCounter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cfg = {
            "server_ip": "127.0.0.1",
            "router_ip": "127.0.0.1",
            "serial": "AA000000000000000",
            "user_uid": 100001,
            "device_uid": 100002,
            "box": {"boxUseTimes": 50, "boxFullMax": 50, "boxFullAlert": 25},
            "state_path": os.path.join(self.tmp.name, "state.json"),
            "log_path": os.path.join(self.tmp.name, "monitor.log"),
            "cert_path": os.path.join(self.tmp.name, "cert.pem"),
            "key_path": os.path.join(self.tmp.name, "key.pem"),
        }
        p = os.path.join(self.tmp.name, "config.json")
        with open(p, "w") as f:
            json.dump(cfg, f)
        os.environ["KARINGBEE_CONFIG"] = p
        spec = importlib.util.spec_from_file_location("kb_local_box", os.path.join(REPO, "local.py"))
        self.local = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.local)
        self.local.LAST_W_MODE = None

    def tearDown(self):
        try:
            self.local.LOG.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def test_seeded_from_config(self):
        payload = self.local.box_payload()
        self.assertEqual(payload["boxUseTimes"], 50)
        self.assertEqual(payload["boxFullMax"], 50)
        self.assertEqual(payload["boxFullAlert"], 25)
        self.assertEqual(payload["percentage"], 100)

    def test_increments_once_per_cycle_entry(self):
        loc = self.local
        for mode in (0, 2, 2, 2, 0, 2, 0, 3, 3):
            loc.on_state({"risp_cmd": 1024, "risp_attr": 6, "w_mode": mode})
        self.assertEqual(loc.box_payload()["boxUseTimes"], 53)
        self.assertEqual(loc.box_payload()["percentage"], 106)

    def test_request_and_other_commands_ignored(self):
        loc = self.local
        loc.on_state({"risp_cmd": 1021, "risp_attr": 1, "w_mode": 2})
        loc.on_state({"risp_cmd": 1025, "risp_attr": 6, "w_mode": 2})
        loc.on_state({"risp_cmd": 1024, "risp_attr": 6, "w_mode": 1})
        self.assertEqual(loc.box_payload()["boxUseTimes"], 50)

    def test_persisted_in_state_file(self):
        loc = self.local
        loc.on_state({"risp_cmd": 1024, "risp_attr": 6, "w_mode": 2})
        saved = json.load(open(loc.STATE, encoding="utf-8"))
        self.assertEqual(saved["box"]["boxUseTimes"], 51)


if __name__ == "__main__":
    unittest.main()
