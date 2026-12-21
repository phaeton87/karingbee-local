"""Unit tests for ubpet_wire (no third-party deps: python3 -m unittest)."""

import struct
import unittest

from ubpet_wire import decode_fields, summarize_im_message


def varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def fv(n, v):
    return varint(n << 3 | 0) + varint(v)


def fb(n, b):
    return varint(n << 3 | 2) + varint(len(b)) + b


def crc8(data):
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc ^ 0x55


def risp_frame(cmd, body=b"", seq=1, attr=6, dev=2):
    header = fv(1, dev) + fv(2, cmd) + fv(4, len(body)) + fv(5, attr) + fv(7, seq)
    out = bytes([0xDB, len(header)]) + header + bytes([crc8(header)])
    if body:
        out += body + bytes([crc8(body)])
    return out


def im_payload(risp_bytes, cid="1790000000000+123456", from_uid="100002", to_uid="100001"):
    cmdproto = fv(1, 2) + fb(2, risp_bytes)
    bv = fb(1, cmdproto)
    any_ = fb(1, b"type.googleapis.com/google.protobuf.BytesValue") + fb(2, bv)
    content = fb(1, b"custom") + fb(2, any_)
    return (fb(1, cid.encode()) + fb(2, b"1") + fv(3, 1790000000000)
            + fb(4, from_uid.encode()) + fb(5, to_uid.encode())
            + fb(7, content) + fb(8, b"1.0.1"))


def body_1025(weight=None, cat_id=1001, serial=b"AA000000000000000", ts=1790000000000):
    body = fb(1, serial) + fv(2, ts) + fv(4, 31) + fv(5, 100001)
    if weight is not None:
        body += fv(6, cat_id) + fv(7, 61) + bytes([0x45]) + struct.pack("<f", weight)
    return body


class TestDecode(unittest.TestCase):
    def test_fields_1025_with_cat(self):
        fields = decode_fields(body_1025(4.2))
        by_num = {f["field"]: f for f in fields}
        self.assertEqual(by_num[1]["value"], b"AA000000000000000")
        self.assertEqual(by_num[2]["value"], 1790000000000)
        self.assertEqual(by_num[5]["value"], 100001)
        self.assertEqual(by_num[6]["value"], 1001)
        self.assertEqual(by_num[8]["wire_type"], 5)
        self.assertAlmostEqual(struct.unpack("<f", by_num[8]["value"].to_bytes(4, "little"))[0], 4.2, places=5)

    def test_fields_1025_empty_has_no_weight(self):
        nums = [f["field"] for f in decode_fields(body_1025(None))]
        self.assertEqual(nums, [1, 2, 4, 5])

    def test_summarize_1025(self):
        payload = im_payload(risp_frame(0x401, body_1025(4.3)), cid="1790000000000+123456")
        dec = summarize_im_message(payload)
        self.assertEqual(dec["risp_cmd"], 1025)
        self.assertEqual(dec["risp_attr"], 6)
        self.assertEqual(dec["risp_data_len"], len(body_1025(4.3)))
        self.assertEqual(dec["risp_body_hex"], body_1025(4.3).hex())
        self.assertEqual(dec["from_uid"], "100002")
        self.assertEqual(dec["to_uid"], "100001")
        self.assertEqual(dec["cid"], "1790000000000+123456")
        self.assertEqual(dec["protocol_version"], "1.0.1")

    def test_summarize_1021_state(self):
        # w_state=1, w_cause=90, timestamp varint (field 18)
        body = fv(2, 1) + fv(3, 90) + fv(18, 1790000000)
        dec = summarize_im_message(im_payload(risp_frame(0x3FD, body, attr=2)))
        self.assertEqual(dec["risp_cmd"], 1021)
        self.assertEqual(dec["w_mode"], 0)
        self.assertEqual(dec["w_state"], 1)
        self.assertEqual(dec["w_state_name"], "running")
        self.assertEqual(dec["w_mode_name"], "idle")
        self.assertEqual(dec["w_cause"], 90)
        self.assertEqual(dec["timestamp"], 1790000000)

    def test_summarize_1019_operation(self):
        dec = summarize_im_message(im_payload(risp_frame(0x3FB, fv(1, 3) + fv(2, 1), attr=2)))
        self.assertEqual(dec["risp_cmd"], 1019)
        self.assertEqual(dec["op_mode"], 3)
        self.assertEqual(dec["op_state"], 1)


if __name__ == "__main__":
    unittest.main()
