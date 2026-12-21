"""Minimal protobuf decoder for UBPet IM / RISP messages (KaringBee C10).

Pure standard library, no dependencies.  Used by local.py to turn a raw MQTT
PUBLISH payload into a dict with `risp_cmd`, `risp_body_hex`, `w_mode`, ...

Wire format (all protobuf, see docs/PROTOCOL.md):

  IM message
   1 cid (string)         2 gid (string)        3 created_at_ms (varint)
   4 from_uid (string)    5 to_uid (string)     6 message_type (varint)
   7 message_content (bytes)                    8 protocol_version ("1.0.1")

  message_content
   1 content_type ("custom")
   2 Any { 1 type_url = "type.googleapis.com/google.protobuf.BytesValue",
           2 value = BytesValue { 1 command_proto } }

  command_proto
   1 command_protype = 2 (RISP)
   2 risp_frame

  risp_frame: 0xDB | header_len | header | crc8(header) | body | crc8(body)
  header fields: 1 dev, 2 cmd, 4 dataLen, 5 attr, 7 seq
  cmd: 0x3FB (1019) operation, 0x3FD (1021) all-state request/response,
       0x400 (1024) periodic state report, 0x401 (1025) scale/visit report

The decoder is deliberately forgiving: garbage or unknown frames never raise
out of summarize_im_message() into the network loop.
"""

from __future__ import annotations

from typing import Any

WIRE_VARINT = 0
WIRE_FIXED64 = 1
WIRE_BYTES = 2
WIRE_FIXED32 = 5

START_BYTE = 0xDB
DEV_AIRPET = 0x02
CMD_OPERATION = 0x3FB      # 1019
CMD_ALL_STATE = 0x3FD      # 1021
ATTR_REQUEST = 1
ATTR_RESPONSE = 2

WORK_MODE_NAMES = {0: "idle", 1: "reset", 2: "clean", 3: "smooth", 4: "clear", 5: "rakeup"}
WORK_MODE_APP_NAMES = {
    0: "IDLE", 1: "RESETTING", 2: "CLEANING", 3: "SMOOTHING", 4: "REPLACING", 5: "RAKING_UP",
}
WORK_STATE_NAMES = {0: "idle", 1: "running", 2: "block", 3: "paused"}
WORK_STATE_APP_NAMES = {0: "PENDING", 1: "RUNNING", 2: "BLOCKED", 3: "PAUSED"}

HEADER_FIELD_NAMES = {1: "dev", 2: "cmd", 3: "id", 4: "dataLen", 5: "attr", 6: "ack", 7: "seq"}
ALL_STATE_FIELD_NAMES = {
    1: "w_mode", 2: "w_state", 3: "w_cause", 4: "toilet_state", 5: "foreign_state",
    6: "weigh_state", 7: "lid_state", 8: "motor_state", 9: "key_state", 10: "object_state",
    11: "camera_state", 12: "image_ctrl_state", 13: "pic_ctrl_state", 14: "update_state",
    15: "hall_state", 16: "infrared_state", 17: "box_state", 18: "timestamp",
    19: "weigh_sensor", 20: "led_state",
}


def decode_varint(data: bytes, offset: int = 0) -> tuple[int, int]:
    value = 0
    shift = 0
    while True:
        if offset >= len(data):
            raise ValueError("truncated protobuf varint")
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return value, offset
        shift += 7
        if shift >= 64:
            raise ValueError("protobuf varint is too long")


def decode_fields(data: bytes) -> list[dict[str, Any]]:
    """Decode a protobuf message into [{field, wire_type, value}, ...]."""
    fields: list[dict[str, Any]] = []
    offset = 0
    while offset < len(data):
        tag, offset = decode_varint(data, offset)
        field_number = tag >> 3
        wire_type = tag & 0x07
        if wire_type == WIRE_VARINT:
            value, offset = decode_varint(data, offset)
        elif wire_type == WIRE_BYTES:
            length, offset = decode_varint(data, offset)
            end = offset + length
            if end > len(data):
                raise ValueError("truncated protobuf bytes field")
            value = data[offset:end]
            offset = end
        elif wire_type == WIRE_FIXED64:
            end = offset + 8
            if end > len(data):
                raise ValueError("truncated protobuf fixed64 field")
            value = int.from_bytes(data[offset:end], "little")
            offset = end
        elif wire_type == WIRE_FIXED32:
            end = offset + 4
            if end > len(data):
                raise ValueError("truncated protobuf fixed32 field")
            value = int.from_bytes(data[offset:end], "little")
            offset = end
        else:
            raise ValueError(f"unsupported protobuf wire type {wire_type}")
        fields.append({"field": field_number, "wire_type": wire_type, "value": value})
    return fields


def first_value(fields: list[dict[str, Any]], field_number: int, wire_type: int | None = None) -> Any:
    for field in fields:
        if field["field"] == field_number and (wire_type is None or field["wire_type"] == wire_type):
            return field["value"]
    return None


def first_string(fields: list[dict[str, Any]], field_number: int) -> str | None:
    value = first_value(fields, field_number, WIRE_BYTES)
    if not isinstance(value, bytes):
        return None
    return value.decode("utf-8", errors="replace")


def summarize_im_message(payload: bytes) -> dict[str, Any]:
    """Decode a whole MQTT payload into a flat, log-friendly dictionary."""
    fields = decode_fields(payload)
    summary: dict[str, Any] = {
        "cid": first_string(fields, 1),
        "gid": first_string(fields, 2),
        "created_at_ms": first_value(fields, 3, WIRE_VARINT),
        "from_uid": first_string(fields, 4),
        "to_uid": first_string(fields, 5),
        "message_type": first_value(fields, 6, WIRE_VARINT),
        "protocol_version": first_string(fields, 8),
    }
    message_content = first_value(fields, 7, WIRE_BYTES)
    if isinstance(message_content, bytes):
        summary.update(summarize_message_content(message_content))
    return summary


def summarize_message_content(payload: bytes) -> dict[str, Any]:
    fields = decode_fields(payload)
    summary: dict[str, Any] = {"content_type": first_string(fields, 1)}
    content_any = first_value(fields, 2, WIRE_BYTES)
    if isinstance(content_any, bytes):
        summary.update(summarize_any(content_any))
    return summary


def summarize_any(payload: bytes) -> dict[str, Any]:
    fields = decode_fields(payload)
    type_url = first_string(fields, 1)
    value = first_value(fields, 2, WIRE_BYTES)
    summary: dict[str, Any] = {"type_url": type_url}
    if not isinstance(value, bytes):
        return summary
    if type_url == "type.googleapis.com/google.protobuf.BytesValue":
        command_proto = first_value(decode_fields(value), 1, WIRE_BYTES)
        if isinstance(command_proto, bytes):
            summary.update(summarize_command_proto(command_proto))
    return summary


def summarize_command_proto(payload: bytes) -> dict[str, Any]:
    fields = decode_fields(payload)
    summary: dict[str, Any] = {"command_protype": first_value(fields, 1, WIRE_VARINT)}
    risp_frame = first_value(fields, 2, WIRE_BYTES)
    if isinstance(risp_frame, bytes):
        summary.update(summarize_frame(risp_frame))
    return summary


def summarize_frame(frame: bytes) -> dict[str, Any]:
    if len(frame) < 3 or frame[0] != START_BYTE:
        raise ValueError("not a RISP frame")
    header_len = frame[1]
    header_end = 2 + header_len
    if header_end >= len(frame):
        raise ValueError("truncated RISP frame")
    header_values: dict[str, Any] = {}
    for field in decode_fields(frame[2:header_end]):
        if field["wire_type"] == WIRE_VARINT:
            name = HEADER_FIELD_NAMES.get(field["field"], f"field_{field['field']}")
            header_values[name] = field["value"]
    data_len = int(header_values.get("dataLen", 0) or 0)
    body_start = header_end + 1
    body = frame[body_start:body_start + data_len]
    cmd = header_values.get("cmd")
    summary: dict[str, Any] = {
        "risp_cmd": cmd,
        "risp_seq": header_values.get("seq"),
        "risp_attr": header_values.get("attr"),
        "risp_data_len": data_len,
        "risp_body_hex": body.hex(),
    }
    if cmd == CMD_OPERATION:
        op_fields = decode_fields(body) if body else []
        summary["op_mode"] = first_value(op_fields, 1, WIRE_VARINT)
        summary["op_state"] = first_value(op_fields, 2, WIRE_VARINT)
    elif cmd == CMD_ALL_STATE:
        summary.update(summarize_all_state_body(body))
    return summary


def summarize_all_state_body(body: bytes) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for field in decode_fields(body) if body else []:
        name = ALL_STATE_FIELD_NAMES.get(field["field"])
        if name and field["wire_type"] == WIRE_VARINT:
            summary[name] = field["value"]
    w_mode = summary.setdefault("w_mode", 0)
    w_state = summary.setdefault("w_state", 0)
    if isinstance(w_mode, int):
        summary["w_mode_name"] = WORK_MODE_NAMES.get(w_mode, f"unknown_{w_mode}")
        summary["w_mode_app_name"] = WORK_MODE_APP_NAMES.get(w_mode, f"UNKNOWN_{w_mode}")
    if isinstance(w_state, int):
        summary["w_state_name"] = WORK_STATE_NAMES.get(w_state, f"unknown_{w_state}")
        summary["w_state_app_name"] = WORK_STATE_APP_NAMES.get(w_state, f"UNKNOWN_{w_state}")
    return summary


if __name__ == "__main__":
    import json
    import sys

    if len(sys.argv) < 2:
        print("usage: python3 ubpet_wire.py <hex payload of an MQTT PUBLISH>", file=sys.stderr)
        sys.exit(2)
    print(json.dumps(summarize_im_message(bytes.fromhex(sys.argv[1].strip())), ensure_ascii=False, indent=2))
