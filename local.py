#!/usr/bin/env python3
"""karingbee-local — a local stand-in for the KaringBee C10 (UBPet) cloud.

One process, three listeners:

  * DNS   udp/53   — answers the vendor hostnames with `server_ip`,
                     forwards every other query to `router_ip`;
  * MQTT  tls/21000 — accepts the litter box and the `lotok` client;
                     every PUBLISH is delivered to all *other* subscribers
                     (the real cloud routes by the IM envelope `to_uid`,
                     not by MQTT topic name);
  * HTTPS tls/8443  — the device boot/login REST API, the lotok REST API and
                     the visit-record store.

Configuration: `config.json` next to this file (or $KARINGBEE_CONFIG).
See README.md, docs/SETUP.md and docs/PROTOCOL.md.
"""

from __future__ import annotations

import datetime
import json
import os
import random
import socket
import ssl
import string
import struct
import threading
import time

from ubpet_wire import summarize_im_message

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
with open(os.environ.get("KARINGBEE_CONFIG", os.path.join(BASE_DIR, "config.json")), encoding="utf-8") as _f:
    CFG = json.load(_f)

SERVER_IP = CFG["server_ip"]
ROUTER_IP = CFG.get("router_ip", "")
SERIAL = CFG["serial"]
USER_UID = CFG.get("user_uid")
DEVICE_UID = CFG.get("device_uid")
CATS = CFG.get("cats") or []
WIFI_NAME = CFG.get("wifi_name", "")
GMT_TIMEZONE = CFG.get("gmt_timezone", "GMT+03:00")
TZ_OFFSET_SECONDS = int(CFG.get("timezone_offset_seconds", 10800))
ZGO_APP_ID = CFG.get("zgo_app_id", "")
ZGO_APP_SIGN = CFG.get("zgo_app_sign", "")
BOX_CFG = CFG.get("box") or {}

STATE = CFG.get("state_path", os.path.join(BASE_DIR, "state.json"))
LOG_PATH = CFG.get("log_path", os.path.join(BASE_DIR, "monitor.log"))
CERT_PATH = CFG.get("cert_path", os.path.join(BASE_DIR, "cert.pem"))
KEY_PATH = CFG.get("key_path", os.path.join(BASE_DIR, "key.pem"))

DNS_PORT = int(CFG.get("dns_port", 53))
MQTT_PORT = int(CFG.get("mqtt_port", 21000))
REST_PORT = int(CFG.get("rest_port", 8443))

VENDOR_HOSTS = ("apis-ru.airrobo-home.com", "apis-eu.airrobo-home.com")


def log(*args):
    LOG.write(datetime.datetime.now().isoformat() + " " + " ".join(str(a) for a in args) + "\n")


LOG = open(LOG_PATH, "a", buffering=1)


def load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"records": [], "device_creds": None, "lotok_creds": None}


def save_state():
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(ST, f)
    os.replace(tmp, STATE)


ST = load_state()


def rnd(n):
    return "".join(random.choice(string.ascii_letters + string.digits) for _ in range(n))


# ---------------------------------------------------------------- DNS --------

def dns_resp(data):
    tid = struct.unpack(">H", data[:2])[0]
    off = 12
    labels = []
    while data[off] != 0:
        ln = data[off]
        labels.append(data[off + 1:off + 1 + ln].decode(errors="replace"))
        off += 1 + ln
    off += 1
    qtype, qclass = struct.unpack(">HH", data[off:off + 4])
    qname = ".".join(labels).lower()
    log("DNS", qname, qtype)
    if qname in VENDOR_HOSTS and qtype == 1:
        out = struct.pack(">HHHHHH", tid, 0x8180, 1, 1, 0, 0) + data[12:off + 4]
        out += b"\xc0\x0c" + struct.pack(">HHHI", 1, 1, 300, 4) + socket.inet_aton(SERVER_IP)
        return out
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(3)
        s.sendto(data, (ROUTER_IP, 53))
        return s.recvfrom(4096)[0]
    except Exception as e:
        log("DNS forward fail", e)
        return None


def dns_server():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((SERVER_IP, DNS_PORT))
    log("fake DNS :%d up" % DNS_PORT)
    while True:
        data, addr = s.recvfrom(4096)
        r = dns_resp(data)
        if r:
            s.sendto(r, addr)


# --------------------------------------------------------------- MQTT --------

SUBS = {}  # topic -> set(conn)
LOCK = threading.Lock()


def mqtt_str(body, off):
    ln = struct.unpack(">H", body[off:off + 2])[0]
    return body[off + 2:off + 2 + ln].decode(errors="replace"), off + 2 + ln


def read_packet(conn):
    hdr = conn.recv(1)
    if not hdr:
        return None, None
    mult = 1
    rl = 0
    while True:
        b = conn.recv(1)
        if not b:
            return None, None
        rl += (b[0] & 127) * mult
        mult *= 128
        if not (b[0] & 128):
            break
    body = b""
    while len(body) < rl:
        chunk = conn.recv(rl - len(body))
        if not chunk:
            return None, None
        body += chunk
    return hdr[0], body


def send_pub(conn, topic, payload):
    rl = len(topic.encode()) + 2 + len(payload)
    enc = bytearray()
    while True:
        d = rl % 128
        rl //= 128
        enc.append(d | (0x80 if rl else 0))
        if not rl:
            break
    conn.sendall(bytes([0x30]) + bytes(enc) + struct.pack(">H", len(topic.encode())) + topic.encode() + payload)


def forward(topic, payload, src):
    """Deliver every PUBLISH to every other subscribed connection.

    The real cloud routes by the IM envelope (to_uid), not by MQTT topic, so
    simply fan out everything except the sender.
    """
    for t, conns in list(SUBS.items()):
        for c in list(conns):
            if c is not src:
                try:
                    send_pub(c, t, payload)
                except Exception:
                    pass


def parse_1025(dec):
    """Decode a 1025 (scale / visit) report body.

    Returns (cid, catInfoId, has_field_7, weight_kg).
    Field 8 (fixed32 float) is the cat weight and is only present while a cat
    is on the scale.  Empty box reports have neither field 6 nor 7 nor 8.
    """
    if not isinstance(dec, dict) or dec.get("risp_cmd") != 1025:
        return None, None, False, None
    try:
        b = bytes.fromhex(dec["risp_body_hex"])
        i = 0
        cat = None
        has7 = False
        w = None
        while i < len(b):
            tag = 0
            shift = 0
            while True:
                x = b[i]
                i += 1
                tag |= (x & 127) << shift
                shift += 7
                if not (x & 128):
                    break
            field, wire = tag >> 3, tag & 7
            if wire == 2:
                ln = 0
                shift = 0
                while True:
                    x = b[i]
                    i += 1
                    ln |= (x & 127) << shift
                    shift += 7
                    if not (x & 128):
                        break
                i += ln
            elif wire == 0:
                v = 0
                shift = 0
                while True:
                    x = b[i]
                    i += 1
                    v |= (x & 127) << shift
                    shift += 7
                    if not (x & 128):
                        break
                if field == 6:
                    cat = v
                if field == 7:
                    has7 = True
            elif wire == 1:
                i += 8
            elif wire == 5:
                if field == 8:
                    w = struct.unpack("<f", b[i:i + 4])[0]
                i += 4
            else:
                break
        return dec.get("cid"), cat, has7, w
    except Exception:
        pass
    return dec.get("cid"), None, False, None


OPEN_VISIT = {"cid": None, "weight": None, "cat": None, "t0": None}


def choose_cat(weight):
    """Выбрать кота по весу: ближайший baseWeight из cat/info.

    Поле 6 (catInfoId) для этого не используем: в наблюдениях оно не всегда
    согласовывалось с ручными назначениями, а при похожем весе возможна
    ошибка — её исправляют вручную в lotok.
    """
    if not CATS:
        return 0
    return min(CATS, key=lambda c: abs(float(c.get("baseWeight") or c.get("weight") or 0) - weight))["catInfoId"]


def finish_open_visit():
    """Закрыть текущий визит, записать его и очистить OPEN_VISIT."""
    if not OPEN_VISIT["t0"]:
        return
    default_cat = CATS[0]["catInfoId"] if CATS else 0
    event_time = (int(OPEN_VISIT["cid"].split("+")[0])
                  if isinstance(OPEN_VISIT["cid"], str) and "+" in OPEN_VISIT["cid"]
                  else int(time.time() * 1000))
    rec = {
        "eventTime": event_time,
        "catInfoId": OPEN_VISIT.get("cat") or default_cat,
        "weight": OPEN_VISIT["weight"],
        "costTime": max(1, int(time.time() - OPEN_VISIT["t0"])),
        "eventType": 3,  # lotok: 3 = recognised cat visit (VISIT_EVENT_TYPES)
        "serialNumber": SERIAL,
    }
    ST["records"].append(rec)
    save_state()
    log("VISIT recorded", rec)
    OPEN_VISIT.update(cid=None, weight=None, cat=None, t0=None)


def on_1025(dec):
    cid, cat, has7, w = parse_1025(dec)
    if cid is None:
        return
    if w is not None and w > 0:
        if OPEN_VISIT["cid"] != cid:
            # Новый cid при открытом визите: следующий кот уже в лотке.
            # Пустого 1025 между такими визитами может не быть, поэтому
            # прошлый визит закрываем здесь, а не теряем при перезаписи.
            if OPEN_VISIT["t0"]:
                finish_open_visit()
            OPEN_VISIT.update(cid=cid, weight=round(w, 2), cat=choose_cat(w), t0=time.time())
    elif OPEN_VISIT["t0"]:
        finish_open_visit()
    else:
        OPEN_VISIT.update(cid=None, weight=None, cat=None, t0=None)


# ---- waste-bin counter -----------------------------------------------------
# lotok reads GET /catbox-server/box/config/box-use-times/ and shows
# uses / boxFullMax.  The vendor cloud keeps the counter server-side; here we
# keep it in state.json and count every entry into a cleaning (w_mode 2) or
# flatten (w_mode 3) cycle seen in 1021/1024 reports.  Initial value comes
# from config.json ("box") so a counter carried over from the vendor cloud
# survives the switch; "reset" (PUT .../box-use-times/reset) zeroes it.
LAST_W_MODE = None


def _cfg_int(key, default):
    try:
        return int(BOX_CFG.get(key, default))
    except (TypeError, ValueError):
        return default


def box_state():
    box = ST.get("box")
    if not isinstance(box, dict):
        box = {
            "boxUseTimes": _cfg_int("boxUseTimes", 0),
            "boxUseTimesResetTime": BOX_CFG.get("boxUseTimesResetTime"),
            "boxFullMax": _cfg_int("boxFullMax", 50),
            "boxFullAlert": _cfg_int("boxFullAlert", 25),
        }
        ST["box"] = box
        save_state()
    return box


def box_payload():
    box = box_state()
    uses = int(box.get("boxUseTimes") or 0)
    max_uses = int(box.get("boxFullMax") or 0)
    return {
        "boxUseTimes": uses,
        "boxUseTimesResetTime": box.get("boxUseTimesResetTime"),
        "boxFullMax": max_uses or None,
        "boxFullAlert": box.get("boxFullAlert"),
        "percentage": round(uses * 100 / max_uses) if max_uses else None,
    }


def on_state(dec):
    global LAST_W_MODE
    if not isinstance(dec, dict):
        return
    if dec.get("risp_cmd") not in (1021, 1024):
        return
    if dec.get("risp_attr") == 1:
        return  # our own request_state request, not a report
    w = dec.get("w_mode")
    if not isinstance(w, int):
        return
    prev, LAST_W_MODE = LAST_W_MODE, w
    if w in (2, 3) and prev != w:
        box = box_state()
        box["boxUseTimes"] = int(box.get("boxUseTimes") or 0) + 1
        save_state()
        log("BOX counter incremented", box["boxUseTimes"])

def handle_mqtt(conn, addr):
    log("MQTT TCP", addr)
    my_topics = []
    try:
        while True:
            hdr, body = read_packet(conn)
            if hdr is None:
                break
            t = hdr >> 4
            if t == 1:
                log("MQTT CONNECT", addr, body.hex())
                conn.sendall(bytes([0x20, 0x02, 0x00, 0x00]))
            elif t == 3:
                topic, off = mqtt_str(body, 0)
                qos = (hdr >> 1) & 3
                pid = None
                if qos:
                    pid = struct.unpack(">H", body[off:off + 2])[0]
                    off += 2
                payload = body[off:]
                try:
                    dec = summarize_im_message(payload)
                except Exception as e:
                    dec = {"decode_error": str(e), "hex": payload.hex()}
                log("MQTT PUBLISH", topic, "qos", qos, "pid", pid, "decoded", dec)
                if isinstance(dec, dict):
                    on_1025(dec)
                    on_state(dec)
                forward(topic, payload, conn)
            elif t == 8:
                pid = struct.unpack(">H", body[:2])[0]
                topic, _ = mqtt_str(body, 2)
                with LOCK:
                    SUBS.setdefault(topic, set()).add(conn)
                    my_topics.append(topic)
                log("MQTT SUBSCRIBE", pid, topic)
                conn.sendall(bytes([0x90, 0x03]) + struct.pack(">H", pid) + b"\x01")
            elif t == 12:
                conn.sendall(bytes([0xd0, 0x00]))
            elif t == 14:
                conn.sendall(bytes([0xe0, 0x00]))
    except Exception as e:
        log("MQTT err", addr, e)
    finally:
        with LOCK:
            for tp in my_topics:
                SUBS.get(tp, set()).discard(conn)
        try:
            conn.close()
        except Exception:
            pass


def mqtt_server():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(CERT_PATH, KEY_PATH)
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", MQTT_PORT))
    s.listen(20)
    log("fake MQTT :%d up" % MQTT_PORT)
    while True:
        c, a = s.accept()
        try:
            tls = ctx.wrap_socket(c, server_side=True)
        except Exception as e:
            log("MQTT TLS fail", a, e)
            continue
        threading.Thread(target=handle_mqtt, args=(tls, a), daemon=True).start()


# --------------------------------------------------------------- REST --------

def json_resp(obj, status=200):
    b = json.dumps(obj).encode()
    return (f"HTTP/1.1 {status} OK\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(b)}\r\nConnection: close\r\n\r\n").encode() + b


def device_creds():
    if not ST.get("device_creds"):
        tid = rnd(32).lower()
        ST["device_creds"] = {
            "uid": DEVICE_UID,
            "mqttUserName": rnd(10) + "1221",
            "mqttPassword": rnd(8),
            "subTopic": f"im/msg/receive/{tid}",
            "pubTopic": f"im/msg/send/{tid}",
            "clientId": f"im@{tid}",
            "refreshToken": tid,
            "url": f"ssl://{VENDOR_HOSTS[0]}:{MQTT_PORT}",
            "zgoAppId": ZGO_APP_ID,
            "zgoAppSign": ZGO_APP_SIGN,
        }
        save_state()
    return ST["device_creds"]


def lotok_creds():
    if not ST.get("lotok_creds"):
        tid = "lotok" + rnd(16)
        ST["lotok_creds"] = {
            "uid": USER_UID,
            "mqttUserName": "lotokuser",
            "mqttPassword": "lotokpass",
            "subTopic": f"im/msg/receive/{tid}",
            "pubTopic": f"im/msg/send/{tid}",
            "clientId": f"im@{tid}",
            "refreshToken": tid,
            "url": f"ssl://{VENDOR_HOSTS[0]}:{MQTT_PORT}",
            "zgoAppId": ZGO_APP_ID,
            "zgoAppSign": ZGO_APP_SIGN,
        }
        save_state()
    return ST["lotok_creds"]


def handle_rest(conn, addr):
    try:
        data = b""
        conn.settimeout(5)
        while b"\r\n\r\n" not in data:
            data += conn.recv(4096)
        head, _, rest = data.partition(b"\r\n\r\n")
        clen = 0
        for line in head.split(b"\r\n"):
            if line.lower().startswith(b"content-length:"):
                clen = int(line.split(b":", 1)[1].strip())
        while len(rest) < clen:
            rest += conn.recv(4096)
        req = head.decode(errors="replace").split("\r\n")[0]
        body = rest[:clen]
        log("REST", addr, req, "body", body, "headers",
            head.decode(errors="replace").replace("\r\n", " | "))
        try:
            j = json.loads(body) if body else {}
        except Exception:
            j = {}
        method, path = req.split(" ")[0], req.split(" ")[1]
        if "?" in path:
            path = path.split("?")[0]

        # ---- device boot sequence ----
        if path == "/v1/client-auth-service/api/timestamp":
            conn.sendall(json_resp({"timestamp": int(time.time())}))
            return
        if path == "/user-service-rest/v2/robot-login":
            conn.sendall(json_resp({
                "token": "localdevtoken",
                "expireAt": int(time.time() * 1000) + 86400000,
                "refreshToken": rnd(32),
                "user": {"userId": DEVICE_UID, "userName": None, "userEmail": None, "userPhone": None,
                         "userGender": None, "userImage": None, "countryCode": None, "nickName": None,
                         "userBirthday": None, "countryName": None, "emailVerify": None,
                         "pwdCreateType": None, "userExtraPhone": None, "userExtraEmail": None,
                         "roleId": None, "roleName": None, "accountType": None, "isOversea": None,
                         "schoolAccountSource": None, "guestIdentifier": None,
                         "schoolAccountUserInfo": None, "attentionWxFlag": None},
            }))
            return
        if path == "/user-service-rest/v2/robot/common/queryMemberList":
            conn.sendall(json_resp([{"userId": USER_UID, "iconPath": None, "nickname": None,
                                     "roleType": None, "isAdmin": 1, "userName": None,
                                     "relationDate": None}]))
            return
        if path == "/v1/ubtechinc-im-manager/im/login":
            creds = device_creds() if j.get("type") == 1 else lotok_creds()
            conn.sendall(json_resp({"code": 0, "msg": "success", "currentTimes": int(time.time() * 1000),
                                    "data": creds}))
            return
        if path == "/user-service-rest/v2/user/login":
            conn.sendall(json_resp({"code": 0, "data": {
                "token": {"token": "localtoken", "refreshToken": "localrt", "expireAt": int(time.time() * 1000) + 3600000},
                "user": {"userId": USER_UID}}}))
            return
        if path == "/user-service-rest/v2/robot/common/device/list":
            conn.sendall(json_resp({"code": 0, "data": [
                {"serialNumber": SERIAL, "deviceName": "KaringBee C10", "online": True}]}))
            return
        if path == "/v1/ubtechinc-im-manager/im/friends":
            conn.sendall(json_resp({"code": 0, "data": [{"userName": SERIAL, "userId": DEVICE_UID}]}))
            return
        if path == "/v1/ubtechinc-im-manager/im/online/device/":
            conn.sendall(json_resp({"code": 0, "data": {"online": True}}))
            return

        # ---- cats / box config ----
        if path in ("/catbox-server/web/cat/info", "/catbox-server/app/cat/info"):
            conn.sendall(json_resp({"code": 0, "message": "success", "data": CATS, "success": True}))
            return
        if path == "/catbox-server/app/notify/config":
            conn.sendall(json_resp({"code": 0, "message": "success", "data": [
                {"notifyConfigId": None, "type": 4, "openSwitch": 0, "timeHour": 19, "timeMinute": 0, "period": None},
                {"notifyConfigId": None, "type": 1, "openSwitch": 0, "timeHour": None, "timeMinute": None, "period": None},
                {"notifyConfigId": None, "type": 3, "openSwitch": 1, "timeHour": None, "timeMinute": None, "period": None},
            ], "success": True}))
            return
        if path in ("/catbox-server/app/box/config", "/catbox-server/box/config/allConfig"):
            conn.sendall(json_resp({"code": 0, "message": "success", "data": {
                "configId": 43065, "serialNumber": SERIAL, "name": "", "wifiName": WIFI_NAME,
                "gmtTimeZone": GMT_TIMEZONE, "offsetSeconds": TZ_OFFSET_SECONDS, "dst": 0,
                "sensorSwitch": 1, "cameraSwitch": 1, "lightSwitch": None, "lazyTime": 60,
                "controlBoardSwitch": 0, "uplogSwitch": 0, "uplogLevel": 1, "videoPushFlag": 1,
                "forcedUpgradeSwitch": 0, "weighUnit": 0, "litterType": 0, "boxUseTimes": box_state()["boxUseTimes"],
                "boxFullAlertSwitch": 0, "taskConfigList": [], "disturbTimeConfigList": [],
                "lightTimeConfigList": [], "boxFunctionVOList": [], "notifyConfigList": None,
                "boxColor": None, "silenceUpgradeSwitch": 1}, "success": True}))
            return
        if path == "/catbox-server/box/config/box-use-times/":
            conn.sendall(json_resp({"code": 0, "data": box_payload()}))
            return
        if method == "PUT" and path == "/catbox-server/box/config/box-use-times/reset":
            box = box_state()
            box["boxUseTimes"] = 0
            box["boxUseTimesResetTime"] = int(time.time() * 1000)
            save_state()
            log("BOX counter reset")
            conn.sendall(json_resp({"code": 0, "data": {}}))
            return
        if path == "/catbox-server/app/deodorant-block/status":
            conn.sendall(json_resp({"code": 0, "data": {}}))
            return

        # ---- lotok polls this endpoint for visits ----
        if path == "/catbox-server/web/box/record/new":
            try:
                with open(STATE, encoding="utf-8") as f:
                    ST.update(json.load(f))
            except Exception:
                pass
            recs = sorted(ST.get("records", []), key=lambda r: r.get("eventTime") or 0, reverse=True)
            if int(j.get("messageType", 0) or 0) == 1:
                recs = []
            conn.sendall(json_resp({"code": 0, "data": {"records": recs[:int(j.get("size", 30) or 30)]}}))
            return

        log("REST unknown", method, path)
        conn.sendall(json_resp({"code": 0, "data": {}}))
    except Exception as e:
        log("REST err", addr, e)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def rest_server():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(CERT_PATH, KEY_PATH)
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", REST_PORT))
    s.listen(20)
    log("fake REST :%d up" % REST_PORT)
    while True:
        c, a = s.accept()
        try:
            tls = ctx.wrap_socket(c, server_side=True)
        except Exception as e:
            log("REST TLS fail", a, e)
            continue
        threading.Thread(target=handle_rest, args=(tls, a), daemon=True).start()


if __name__ == "__main__":
    threading.Thread(target=dns_server, daemon=True).start()
    threading.Thread(target=mqtt_server, daemon=True).start()
    threading.Thread(target=rest_server, daemon=True).start()
    while True:
        time.sleep(3600)
