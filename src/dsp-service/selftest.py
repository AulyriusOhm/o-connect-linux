"""Preuves du socle dsp-service : IPC HTTP, databus, device, événements, enfants.

    cd src/dsp-service && python3 selftest.py

(a) HTTP sur socket Unix : les 40 endpoints `dspipc` (CONTRATS-DSP §2.1 + surface
    officielle 16.0.33), en GET `?scope=1&params=<base64(JSON)>` (y compris les `}}`
    parasites de l'officiel) et en POST JSON, avec un moteur factice injecté ;
(b) flux d'événements `/tmp/oplus-dsp-event` : `{event, msg}` avec `msg` en chaîne
    (double encodage), vocabulaire officiel (§2.2), `child_process_callback` au
    format `{event:"OnChildProcessExit", data:{status,pid}}` ;
(c) databus local : `create_publisher`/`create_subscribe`/`publish_message` routé
    vers `DspEngine.publish` ET aux abonnés locaux (`databus_callback`), y compris
    `publish_message_to_device` et les messages reçus du téléphone ;
(d) modèle device : `agent_found`/`peer_info`/`agent_lost` du moteur →
    `onAgentFound`/`onPeerDeviceInfoChanged`/`onAgentLost` + `/get_local_device`,
    `/get_remote_device`, `/get_channel_local_ip*`, `/get_feature_enable` ;
(e) processus enfants : `/start_child_process`, `/kill_child_process` et
    l'événement de sortie.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import sys
import time
import urllib.parse

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ["DSP_DEVICE_NAME"] = "DeepPurple"
os.environ["DSP_DEVICE_ID"] = "9f0928687f48"
os.environ["DSP_LOCAL_IP"] = "192.0.2.10"
os.environ["DSP_DEVICE_MODEL"] = "Linux"
os.environ["DSP_VERSIONCODE"] = "1710010"
os.environ["DSP_MIRROR_INPUT"] = "0"

from ipc.events import EVENTS, EventBus                         # noqa: E402
from ipc.http_server import UnixHttpServer, decode_params        # noqa: E402
from ipc.routes import ALIASES, ENDPOINTS, ROUTES, DspRoutes     # noqa: E402
from main import DspService                                      # noqa: E402

IPC_PATH = "/tmp/dsp-selftest-ipc.sock"
EVENT_PATH = "/tmp/dsp-selftest-event.sock"

EXPECTED_ENDPOINTS = {
    "init", "ping", "get_local_device", "get_remote_device", "register_app",
    "create_publisher", "create_subscribe", "publish_message",
    "publish_message_to_device", "get_channel_local_ip_with_device_id",
    "get_feature_enable", "update_device_status", "cancel_all_connection",
    "reject_connection", "start_child_process", "kill_child_process",
    "notify_process_restart", "ui_process_exit", "set_log_mode", "set_file_path",
    "auto_upload_log_feedback", "statistics_setting", "statistics_record",
    "file_transfer_status", "file_transfer_list", "file_transfer_send",
    "file_transfer_cancel",
    "set_websocket_status", "cleanup_committed_backup",
    "prepare_app_update", "commit_app_update",
    "request_connection", "stop_connection", "cancel_connection",
    "accept_connection", "discovery_query", "probe_devices",
    "enable_senseless_discovery", "get_qr_info", "get_usb_device_list",
    "check_local_network_permission", "update_senseless_toggle_status",
    "statistics_record_raw", "logout", "login_and_get_user_info",
    "kms_status", "kms_move", "kms_click", "kms_tap", "kms_swipe",
    "kms_scroll", "kms_drag", "kms_long_press", "kms_pinch",
    "kms_three_finger", "kms_key", "kms_text",
}

RESULTS: list[tuple[bool, str, str]] = []


def check(condition, label: str, detail: str = "") -> bool:
    passed = bool(condition)
    RESULTS.append((passed, label, detail))
    print(("  OK   " if passed else "  FAIL ") + label
          + (f"  [{detail}]" if detail else ""), flush=True)
    return passed


def section(title: str) -> None:
    print(f"\n== {title}", flush=True)


def report() -> int:
    ok = all(passed for passed, _, _ in RESULTS)
    print(("\nSELF-CHECK DSP OK   " if ok else "\nSELF-CHECK DSP ÉCHEC ")
          + f"({len(RESULTS)} vérifications, {sum(1 for r in RESULTS if r[0])} ok)")
    return 0 if ok else 1


def params_of(obj) -> str:
    """`base64(JSON.stringify(obj))` — forme exacte de l'officiel pour scope=1."""
    return base64.b64encode(json.dumps(obj, separators=(",", ":")).encode()).decode()


class FakeEngine:
    """Moteur factice conforme à l'interface DspEngine de CONTRATS-DSP §2.4."""

    def __init__(self, *, on_event=None, remotes=None) -> None:
        self.on_event = on_event
        self.local = {
            "deviceId": "9f0928687f48",
            "deviceName": "DeepPurple",
            "deviceType": 1,
            "ip": "192.0.2.10",
            "isSameAccount": False,
            "abilityInfo": {"Resolution": "", "PhoneModel": "Linux"},
            "online": True,
            "connected": True,
        }
        self.remotes = list(remotes or [])
        self.published: list[tuple] = []
        self.started = False
        self.stopped = False
        self.connection_requests: list[dict] = []
        self.disconnect_calls: list = []
        self.discovery_calls: list = []
        self.probe_calls: list = []
        self.senseless_calls: list = []
        self.toggle_calls: list = []
        self.disconnect_closes = True
        self.disconnect_data: dict = {}
        self.list_calls: list[dict] = []
        self.push_calls: list[dict] = []
        self.accept_calls: list[dict] = []
        self.reject_calls: list[dict] = []
        self.kms_calls: list[tuple[str, dict]] = []
        self.kms_disconnected = False

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def publish(self, topic, payload, device_id=None) -> int:
        self.published.append((topic, payload, device_id))
        return 1 if device_id else 3

    def local_device(self) -> dict:
        return dict(self.local)

    def remote_devices(self) -> list[dict]:
        return list(self.remotes)

    async def request_connection(self, params: dict) -> dict:
        self.connection_requests.append(dict(params))
        return {"pending": True}

    def accept_connection(self, params: dict) -> dict:
        self.accept_calls.append(dict(params))
        return {"accepted": True}

    def reject_connection(self, params: dict) -> dict:
        self.reject_calls.append(dict(params))
        return {"rejected": True}

    def disconnect(self, device_id=None) -> int:
        self.disconnect_calls.append(device_id)
        if not self.disconnect_closes:
            return 0
        data = dict(self.disconnect_data or {"device_id": device_id or ""})
        self.emit("connect", {"event": "onDisconnected", "data": data})
        self.emit("agent_lost", {"deviceId": data.get("device_id") or device_id or ""})
        return 1

    async def discovery_query(self, interval) -> dict:
        self.discovery_calls.append(interval)
        return {"discovering": bool(interval)}

    async def probe_devices(self, devices) -> int:
        self.probe_calls.append(devices)
        return len(devices)

    def enable_senseless_discovery(self, enable: bool) -> bool:
        self.senseless_calls.append(enable)
        return bool(enable)

    def update_senseless_toggle_status(self, value) -> int:
        self.toggle_calls.append(value)
        return value

    async def request_file_list(self, *, x=0, y=0, cast_width=0,
                                cast_height=0, file_type="", session_code="",
                                left_num=0, timeout=5.0) -> dict:
        self.list_calls.append({"x": x, "y": y, "cast_width": cast_width,
                                "cast_height": cast_height,
                                "file_type": file_type,
                                "session_code": session_code,
                                "left_num": left_num, "timeout": timeout})
        return {"cmd": 1002, "cmd_name": "SEND_FILE_PREVIEW_TO_PC_DONE",
                "fileType": file_type or "image", "fileNum": 1,
                "leftnum": left_num, "point_x": x, "point_y": y,
                "castwidth": cast_width, "castheight": cast_height,
                "fileServerIp": "", "fileServerPort": 0,
                "sessionCode": session_code, "reason": "",
                "files": [{"fileName": "cat.jpg", "fileSize": 4321,
                           "file_md5": "deadbeef",
                           "fileUri": "content://cat", "img_base64": ""}]}

    def revoke_downloads(self, session_code):
        return 2 if session_code == "push-1" else 0

    def send_file_to_phone(self, files, *, file_server_ip,
                           file_server_port, **kwargs) -> dict:
        self.push_calls.append({"files": files, "file_server_ip": file_server_ip,
                                "file_server_port": file_server_port, **kwargs})
        return {"cmd": 2001, "cmd_name": "SEND_FILE_TO_PHONE",
                "fileType": kwargs.get("file_type", ""),
                "fileServerIp": file_server_ip,
                "fileServerPort": file_server_port,
                "sessionCode": kwargs.get("session_code", ""),
                "files": files}

    def kms_state(self) -> dict:
        return {"cast": {"connected": True, "peer": "192.0.2.20:41000"},
                "pointer": {"connected": not self.kms_disconnected},
                "port": 36931, "pointer_port": 36932, "codec": "plaintext",
                "cursor": None, "gain": 2.0, "display_id": -1,
                "width": 1272, "height": 2772}

    def _kms_fake(self, name: str, **kwargs):
        if self.kms_disconnected and name != "kms_point":
            from engine.kms import KmsNotConnected
            raise KmsNotConnected("canal KMS non connecté")
        self.kms_calls.append((name, kwargs))
        if name == "kms_point":
            if kwargs.get("fx") is not None:
                return float(kwargs["fx"]) * 1272, float(kwargs["fy"]) * 2772
            return float(kwargs["x"]), float(kwargs["y"])
        if name == "kms_move":
            return {"cursor": [636.0, 1386.0], "x": 636.0, "y": 1386.0}
        if name == "kms_click":
            return {"button": kwargs.get("button_type", 0),
                    "action": "click" if kwargs.get("pressed") is None else "down"}
        if name == "kms_tap":
            return {"x": kwargs.get("x"), "y": kwargs.get("y")}
        if name == "kms_swipe":
            return {"from": [1, 2], "to": [3, 4], "ms": kwargs.get("duration_ms")}
        if name == "kms_scroll":
            return {"type": 5, "deltaX": kwargs.get("delta_x", 0),
                    "deltaY": kwargs.get("delta_y", 0)}
        if name == "kms_drag":
            return {"from": [1, 2], "to": [3, 4], "ms": kwargs.get("duration_ms")}
        if name == "kms_long_press":
            return {"ms": kwargs.get("duration_ms")}
        if name == "kms_pinch":
            return {"magnification": kwargs.get("magnification")}
        if name == "kms_three_finger":
            return {"action": kwargs.get("action")}
        if name == "kms_key":
            from engine.kms import vk_code
            return vk_code(kwargs.get("keycode"))
        if name == "kms_input_text":
            return {"text": kwargs.get("text"), "mode": kwargs.get("mode"),
                    "keys": [65]}
        return {}

    async def kms_move(self, **kwargs):
        return self._kms_fake("kms_move", **kwargs)

    async def kms_click(self, **kwargs):
        return self._kms_fake("kms_click", **kwargs)

    async def kms_point(self, x=None, y=None, fx=None, fy=None):
        return self._kms_fake("kms_point", x=x, y=y, fx=fx, fy=fy)

    async def kms_tap(self, x, y, display_id=None):
        return self._kms_fake("kms_tap", x=x, y=y, display_id=display_id)

    async def kms_swipe(self, x1, y1, x2, y2, duration_ms=300):
        return self._kms_fake("kms_swipe", x1=x1, y1=y1, x2=x2, y2=y2,
                              duration_ms=duration_ms)

    async def kms_scroll(self, delta_x=0, delta_y=0, **kwargs):
        return self._kms_fake("kms_scroll", delta_x=delta_x, delta_y=delta_y,
                              **kwargs)

    async def kms_drag(self, **kwargs):
        return self._kms_fake("kms_drag", **kwargs)

    async def kms_long_press(self, **kwargs):
        return self._kms_fake("kms_long_press", **kwargs)

    async def kms_pinch(self, magnification=0.6, steps=4, gap_ms=80, **kwargs):
        return self._kms_fake("kms_pinch", magnification=magnification,
                              steps=steps, gap_ms=gap_ms, **kwargs)

    async def kms_three_finger(self, action="home", **kwargs):
        return self._kms_fake("kms_three_finger", action=action, **kwargs)

    async def kms_key(self, keycode, **kwargs):
        return self._kms_fake("kms_key", keycode=keycode, **kwargs)

    async def kms_input_text(self, text, **kwargs):
        return self._kms_fake("kms_input_text", text=text, **kwargs)

    def emit(self, event: str, body: dict) -> None:
        if self.on_event is not None:
            self.on_event(event, body)


class IpcClient:
    """Client HTTP/1.1 minimal sur socket Unix (comme `http.request({socketPath})`)."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.reader = None
        self.writer = None

    async def connect(self) -> None:
        self.reader, self.writer = await asyncio.open_unix_connection(self.path)

    def close(self) -> None:
        if self.writer is not None:
            self.writer.close()

    async def request(self, target: str, method: str = "GET", body: bytes = b"",
                      connection: str = "keep-alive") -> tuple[int, dict]:
        head = (f"{method} {target} HTTP/1.1\r\nHost: localhost\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\n"
                f"Connection: {connection}\r\n\r\n")
        self.writer.write(head.encode("iso-8859-1") + body)
        await self.writer.drain()
        raw_head = await self.reader.readuntil(b"\r\n\r\n")
        status = int(raw_head.split(b" ")[1])
        length = 0
        for line in raw_head.decode("iso-8859-1").split("\r\n"):
            key, _, value = line.partition(":")
            if key.strip().lower() == "content-length":
                length = int(value.strip())
        payload = await self.reader.readexactly(length)
        return status, json.loads(payload)


class EventSubscriber:
    """Abonné du flux d'événements : une ligne JSON `{event, msg}` (§2.3)."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.reader = None
        self.writer = None

    async def connect(self) -> None:
        self.reader, self.writer = await asyncio.open_unix_connection(self.path)

    def close(self) -> None:
        if self.writer is not None:
            self.writer.close()

    async def next_event(self, timeout: float = 5.0) -> tuple[str, str, dict]:
        line = await asyncio.wait_for(self.reader.readline(), timeout)
        if not line:
            raise EOFError("flux d'événements fermé")
        message = json.loads(line)
        return message["event"], message["msg"], message

    async def expect(self, name: str, timeout: float = 5.0) -> tuple[str, dict]:
        """Lit jusqu'à l'événement `name` (ignore les autres) et renvoie (msg, ligne)."""
        deadline = asyncio.get_running_loop().time() + timeout
        seen = []
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError(f"événement {name} absent (vu: {seen})")
            event, msg, line = await self.next_event(remaining)
            if event == name:
                return msg, line
            seen.append(event)


async def check_http_and_events() -> None:
    section("(a) HTTP sur socket Unix — 28 endpoints dspipc (CONTRATS-DSP §2.1)")
    events = EventBus(EVENT_PATH, log=lambda message: None)
    await events.start()
    service = DspService(events=events, log=lambda message: None)
    fake = FakeEngine(on_event=service.handle_engine_event)
    service.engine = fake
    http = UnixHttpServer(IPC_PATH, DspRoutes(service, log=lambda message: None),
                          log=lambda message: None)
    await http.start()

    check(set(ROUTES) == EXPECTED_ENDPOINTS,
          "57 endpoints : 42 CONTRATS-DSP §2.1 + surface officielle 16.0.33 "
          "+ 3 file_transfer (T33) + 12 KMS (T46)", f"{len(ROUTES)} routes")
    check(len(ENDPOINTS) == 57 and set(ENDPOINTS) == EXPECTED_ENDPOINTS,
          "ENDPOINTS == les 57 endpoints (contrat + appels renderer/main + T33 + T46)")
    check(ALIASES == {"get_channel_local_ip": "get_channel_local_ip_with_device_id"},
          "alias officiel 16.0.33 /get_channel_local_ip accepté")
    check(os.path.exists(IPC_PATH), "socket Unix IPC créée", IPC_PATH)

    await service.start()
    check(fake.started, "engine.start() appelé par le socle")

    subscriber = EventSubscriber(EVENT_PATH)
    await subscriber.connect()
    name, msg, line = await subscriber.next_event()
    check(name == "bind_service" and json.loads(msg) == {"status": "service_connected"},
          "bind_service service_connected rejoué à l'abonné", repr(msg))
    check(isinstance(line["msg"], str), "msg est une CHAÎNE JSON (double encodage §2.3)")
    name, msg, _ = await subscriber.next_event()
    check(name == "bind_service" and json.loads(msg) == {"status": "transport_enable"},
          "bind_service transport_enable rejoué à l'abonné", repr(msg))

    client = IpcClient(IPC_PATH)
    await client.connect()

    # --- /ping ------------------------------------------------------------
    status, reply = await client.request("/ping?scope=1&params=")
    check(status == 200 and reply["status"] == 200, "/ping -> 200", reply["msg"])
    ping = json.loads(reply["data"])
    check(isinstance(reply["data"], str) and ping["pid"] == os.getpid()
          and ping["versioncode"] == 1710010,
          "/ping data = JSON en chaîne {pid, versioncode} (officiel background.js@891155)",
          reply["data"])
    status, reply = await client.request("/ping")
    check(status == 200 and json.loads(reply["data"])["pid"] == os.getpid(),
          "/ping sans params -> 200")

    # --- /init ------------------------------------------------------------
    status, reply = await client.request(
        "/init?scope=1&params=" + params_of({"user_path": "/tmp/oplus-home"}))
    check(status == 200 and reply["data"] == {} and reply["msg"] == "",
          "/init {user_path} -> 200 data={}", json.dumps(reply))
    check(service.init_user_path == "/tmp/oplus-home", "user_path mémorisé")

    msg, _ = await subscriber.expect("databus_callback")
    inner = json.loads(msg)
    check(inner == {"event": "on_dbs_status_result", "dbs_status": 2},
          "on_dbs_status_result dbs_status=2 (OK) émis après /init", repr(msg))
    msg, _ = await subscriber.expect("databus_callback")
    check(json.loads(msg) == {"event": "databus_callback_enable"},
          "databus_callback_enable émis après /init", repr(msg))

    # --- /get_local_device ------------------------------------------------
    status, reply = await client.request("/get_local_device?scope=2&params=")
    check(status == 200, "/get_local_device?scope=2 -> 200")
    local = json.loads(reply["data"])
    check(isinstance(reply["data"], str), "data = JSON en chaîne (officiel JSON.parse(t.data))")
    check(local["deviceId"] == "9f0928687f48" and local["deviceName"] == "DeepPurple"
          and local["deviceType"] == 1 and local["ip"] == "192.0.2.10"
          and local["online"] is True and local["connected"] is True
          and isinstance(local["abilityInfo"], dict),
          "device local : champs CONTRATS-DSP §2.3", json.dumps(local))
    check(local["client_device_id"] == "9f0928687f48"
          and local["local_device_id"] == "9f0928687f48"
          and local["local_device_name"] == "DeepPurple"
          and local["local_module_id"] == "Linux",
          "getRegionInfo : client_device_id/local_device_id/local_device_name présents")

    status, reply = await client.request("/get_remote_device?scope=1&params=")
    check(status == 200 and reply["status"] == 0
          and json.loads(reply["data"]) == {},
          "/get_remote_device sans téléphone -> HTTP 200, status 0, data '{}'",
          json.dumps(reply)[:120])

    # --- /get_channel_local_ip(_with_device_id) ---------------------------
    status, reply = await client.request(
        "/get_channel_local_ip_with_device_id?scope=1&params="
        + params_of({"deviceId": "phone-1"}))
    ip_info = json.loads(reply["data"])
    check(status == 200 and ip_info["ip"] == "192.0.2.10",
          "/get_channel_local_ip_with_device_id {deviceId} -> ip", reply["data"])
    status, reply = await client.request("/get_channel_local_ip?scope=1&params=")
    check(status == 200 and json.loads(reply["data"])["ip"] == "192.0.2.10",
          "alias /get_channel_local_ip -> 200", reply["data"])

    # --- /get_feature_enable ----------------------------------------------
    status, reply = await client.request(
        "/get_feature_enable?scope=9&params=" + params_of({"feature_id_list": [1, 2]}))
    features = json.loads(reply["data"])
    check(status == 200 and reply["status"] == 0 and features == [
        {"feature_id": 1, "is_enable": True},
        {"feature_id": 2, "is_enable": False}],
        "/get_feature_enable [1,2] -> HTTP 200, status 0, p2p oui/usb non",
        json.dumps(reply)[:160])

    # --- /register_app + accusé -------------------------------------------
    status, reply = await client.request(
        "/register_app?scope=1&params=" + params_of({"app_name": "O+Connect"}))
    app_id = reply["data"]["app_id"]
    check(status == 200 and isinstance(app_id, int) and app_id > 0,
          "/register_app -> app_id", json.dumps(reply["data"]))
    msg, _ = await subscriber.expect("databus_callback")
    check(json.loads(msg) == {"event": "on_register_app_result", "app_id": app_id},
          "on_register_app_result {app_id} émis", repr(msg))

    # --- databus : create_publisher / create_subscribe --------------------
    topic = "Oplus_MacConnect"
    for endpoint in ("create_publisher", "create_subscribe"):
        status, reply = await client.request(
            f"/{endpoint}?scope=1&params="
            + params_of({"app_id": app_id, "topic_name": topic, "topic_tag": 0}))
        check(status == 200 and reply["data"] == {},
              f"/{endpoint} {{app_id, topic_name, topic_tag}} -> 200")
    check(service.databus.subscriber_count(topic) == 1,
          "abonné local enregistré sur le topic")

    # --- publish_message (GET base64) -------------------------------------
    payload = {"key": "pcAbility", "value": {"PCVersion": "17.100.10",
                                             "CastAbility": 1000}}
    msg_text = json.dumps(payload, separators=(",", ":"))
    publish_params = {"app_id": app_id, "topic_tag": 0, "topic_name": topic,
                      "msg": msg_text}
    status, reply = await client.request(
        "/publish_message?scope=1&params=" + params_of(publish_params))
    check(status == 200 and reply["data"] == {"recipients": 3, "subscribers": 1},
          "/publish_message GET -> 200 {recipients, subscribers}",
          json.dumps(reply["data"]))
    check(fake.published[-1] == (topic, payload, None),
          "publish_message routé au moteur via DspEngine.publish(topic, payload, None)",
          repr(fake.published[-1]))
    msg, _ = await subscriber.expect("databus_callback")
    inner = json.loads(msg)
    check(inner["event"] == "on_topic_received" and inner["topic_name"] == topic
          and inner["topic_tag"] == 0 and inner["app_id"] == app_id
          and inner["topic_message"] == msg_text,
          "databus_callback on_topic_received (topic_name/topic_message)",
          repr(msg))
    check(json.loads(inner["topic_message"]) == payload,
          "topic_message est la chaîne JSON {key, value} d'origine")

    # --- publish_message (POST JSON) --------------------------------------
    payload2 = {"key": "MacClientVersion", "value": "17.100.10"}
    status, reply = await client.request(
        "/publish_message", method="POST",
        body=json.dumps({"app_id": app_id, "topic_tag": 0, "topic_name": topic,
                         "msg": json.dumps(payload2, separators=(",", ":"))}).encode())
    check(status == 200 and fake.published[-1] == (topic, payload2, None),
          "/publish_message POST JSON routé au moteur", repr(fake.published[-1]))
    msg, _ = await subscriber.expect("databus_callback")
    check(json.loads(json.loads(msg)["topic_message"]) == payload2,
          "POST : databus_callback on_topic_received émis")

    # --- publish_message_to_device ----------------------------------------
    status, reply = await client.request(
        "/publish_message_to_device?scope=1&params="
        + params_of({"app_id": app_id, "topic_tag": 0, "topic_name": topic,
                     "msg": msg_text, "device_ids": ["phone-1", "phone-2"]}))
    check(status == 200 and reply["data"]["recipients"] == 2
          and reply["data"]["subscribers"] == 1,
          "/publish_message_to_device 2 device_ids -> 2 destinataires",
          json.dumps(reply["data"]))
    check(fake.published[-2:] == [(topic, payload, "phone-1"),
                                  (topic, payload, "phone-2")],
          "publish_message_to_device appelle DspEngine.publish par device_id",
          repr(fake.published[-2:]))
    msg, _ = await subscriber.expect("databus_callback")
    check(json.loads(msg)["event"] == "on_topic_received",
          "publish_message_to_device notifie aussi l'abonné local")

    # --- événements moteur : agent_found / peer_info / databus / agent_lost
    section("(b) callbacks moteur → modèle device → événements (§2.2/§2.3/§2.4)")
    device = {"deviceId": "phone-1", "deviceName": "Find X9", "deviceType": 2,
              "ip": "192.168.42.16", "isSameAccount": True,
              "abilityInfo": {"Resolution": "1272*2772", "PhoneModel": "Find X9"},
              "connected": True}
    fake.emit("agent_found", device)
    msg, _ = await subscriber.expect("onAgentFound")
    found = json.loads(msg)
    check(found["deviceId"] == "phone-1" and found["deviceName"] == "Find X9"
          and found["deviceType"] == 2 and found["ip"] == "192.168.42.16"
          and found["isSameAccount"] is True and found["online"] is True
          and found["connected"] is True
          and found["abilityInfo"]["Resolution"] == "1272*2772",
          "onAgentFound : device CONTRATS-DSP §2.3", repr(msg))
    status, reply = await client.request("/get_remote_device?scope=1&params=")
    remote = json.loads(reply["data"])
    check(status == 200 and reply["status"] == 0
          and remote["deviceId"] == "phone-1" and remote["lan_ip"] == "192.168.42.16",
          "/get_remote_device expose le device connecté (+ lan_ip, status 0)",
          json.dumps(reply)[:160])

    fake.emit("peer_info", {"deviceId": "phone-1", "batteryLevel": 87,
                            "batteryCharging": True})
    msg, _ = await subscriber.expect("onPeerDeviceInfoChanged")
    peer = json.loads(msg)
    battery = json.loads(peer["batteryInfo"])
    check(peer["deviceId"] == "phone-1"
          and battery == {"batteryLevel": 87, "batteryCharging": True},
          "onPeerDeviceInfoChanged : batteryInfo en chaîne JSON (officiel)",
          repr(msg))

    phone_msg = json.dumps({"key": "batteryInfo",
                            "value": {"batteryLevel": 87}}, separators=(",", ":"))
    fake.emit("databus", {"topic": topic, "msg": phone_msg, "device_id": "phone-1"})
    msg, _ = await subscriber.expect("databus_callback")
    inner = json.loads(msg)
    check(inner["event"] == "on_topic_received" and inner["topic_name"] == topic
          and inner["topic_message"] == phone_msg,
          "databus téléphone → databus_callback on_topic_received", repr(msg))

    # --- T37 : pont databus 17.x -> main 16.0.33 -------------------------
    section("databus 17.x : alias PcConnect→MacConnect, formats VerificationCode/clipboard, notifications")
    ver_raw = json.dumps({
        "key": "VerificationCode",
        "value": {"verification_code": "123456", "message_title": "Messages",
                  "sms_content": "Code 123456", "app_name": "Messages"},
    }, separators=(",", ":"))
    fake.emit("databus", {"topic": "Oplus_PcConnect", "msg": ver_raw,
                          "device_id": "phone-1"})
    msg, _ = await subscriber.expect("databus_callback")
    inner = json.loads(msg)
    parsed = json.loads(inner.get("topic_message") or "{}")
    ver_val = json.loads(parsed.get("value") or "{}")
    check(inner.get("event") == "on_topic_received"
          and inner.get("topic_name") == topic and inner.get("app_id") == app_id
          and parsed.get("key") == "VerificationCode"
          and isinstance(parsed.get("value"), str)
          and ver_val.get("verification_code") == "123456"
          and ver_val.get("message_title") == "Messages"
          and ver_val.get("sms_content") == "Code 123456"
          and ver_val.get("app_name") == "Messages"
          and ver_val.get("appName") == "Messages",
          "VerificationCode Oplus_PcConnect (value objet) → MacConnect, "
          "value JSON string + app_name/appName", repr(msg)[:220])
    fake.emit("databus", {"topic": "Oplus_MacConnect", "msg": ver_raw,
                          "device_id": "phone-1"})
    dup = None
    try:
        dup = await subscriber.next_event(0.3)
    except (asyncio.TimeoutError, TimeoutError):
        pass
    check(dup is None,
          "doublon VerificationCode PcConnect/MacConnect sous 2 s ignoré",
          repr(dup)[:140])

    clip_obj = {"crossdeviceClipboardVersion": "1000", "source": "phone",
                "data": {"text": {"content": "bonjour", "encoding": "utf-8"}}}
    clip_raw = json.dumps({"key": "clipboard_data", "value": clip_obj},
                          separators=(",", ":"))
    fake.emit("databus", {"topic": "Oplus_PcConnect", "msg": clip_raw,
                          "device_id": "phone-1"})
    msg, _ = await subscriber.expect("databus_callback")
    inner = json.loads(msg)
    parsed = json.loads(inner.get("topic_message") or "{}")
    clip_val = json.loads(parsed.get("value") or "{}")
    check(inner.get("topic_name") == topic
          and parsed.get("key") == "clipboard_data"
          and isinstance(parsed.get("value"), str) and clip_val == clip_obj,
          "clipboard_data Oplus_PcConnect (ClipboardBean objet) → MacConnect, "
          "value JSON string", repr(msg)[:200])

    state_raw = json.dumps({
        "key": "clipboard_state_active",
        "value": {"crossdeviceClipboardVersion": "1000",
                  "source": "phone", "state": 1},
    }, separators=(",", ":"))
    fake.emit("databus", {"topic": "Oplus_PcConnect", "msg": state_raw,
                          "device_id": "phone-1"})
    msg, _ = await subscriber.expect("databus_callback")
    inner = json.loads(msg)
    parsed = json.loads(inner.get("topic_message") or "{}")
    state_val = json.loads(parsed.get("value") or "{}")
    check(inner.get("topic_name") == topic
          and parsed.get("key") == "clipboard_state_active"
          and isinstance(parsed.get("value"), str)
          and state_val.get("state") == 1,
          "clipboard_state_active Oplus_PcConnect → MacConnect (état JSON string)",
          repr(msg)[:180])

    notify_topic = "Oplus_HeySynergy_PcConnect_SyncNotification_Publisher"
    status, reply = await client.request(
        "/create_subscribe?scope=1&params="
        + params_of({"app_id": app_id, "topic_name": notify_topic,
                     "topic_tag": 0}))
    check(status == 200 and reply["data"] == {},
          "/create_subscribe SyncNotification_Publisher -> 200")
    notify_raw = json.dumps({
        "key": "SYNERGY_NOTIFICATION_ADD",
        "value": {"key": "notif-1", "title": "Message",
                  "body": "Bonjour", "packageName": "com.test.sms"},
    }, separators=(",", ":"))
    fake.emit("databus", {
        "topic": "Oplus_HeySynergy_PcConnect_SyncNotification",
        "msg": notify_raw, "device_id": "phone-1"})
    msg, _ = await subscriber.expect("databus_callback")
    inner = json.loads(msg)
    parsed = json.loads(inner.get("topic_message") or "{}")
    notify_val = json.loads(parsed.get("value") or "{}")
    check(inner.get("topic_name") == notify_topic
          and inner.get("app_id") == app_id
          and parsed.get("key") == "SYNERGY_NOTIFICATION_ADD"
          and isinstance(parsed.get("value"), str)
          and notify_val.get("key") == "notif-1"
          and notify_val.get("title") == "Message",
          "notification SyncNotification → alias SyncNotification_Publisher "
          "(value objet stringifié)", repr(msg)[:200])

    fake.emit("input", {"msg_cmd": "enable_key_event", "enabled": True,
                        "device_id": "phone-1"})
    msg, _ = await subscriber.expect("input_service")
    input_body = json.loads(msg)
    check(input_body == {"msg_cmd": "enable_key_event", "enabled": True,
                         "device_id": "phone-1"},
          "on_event('input') → événement IPC input_service (B15)", repr(msg))
    fake.emit("kms", {"event": "connected", "channel": "cast",
                      "peer": "192.0.2.5:40000"})
    msg, _ = await subscriber.expect("onLogBroadcast")
    kms_log = json.loads(msg)
    check(kms_log.get("event") == "kms"
          and (kms_log.get("data") or {}).get("event") == "connected"
          and (kms_log.get("data") or {}).get("channel") == "cast",
          "on_event('kms') relayé sur onLogBroadcast {event:kms, data:{event, channel, peer}}",
          repr(msg))

    fake.emit("agent_lost", {"deviceId": "phone-1"})
    msg, _ = await subscriber.expect("onAgentLost")
    lost = json.loads(msg)
    check(lost["deviceId"] == "phone-1" and lost["online"] is False
          and lost["connected"] is False,
          "onAgentLost : device online=False connected=False", repr(msg))

    fake.emit("agent_found", device)
    msg, _ = await subscriber.expect("onAgentFound")
    check(json.loads(msg)["deviceId"] == "phone-1"
          and json.loads(msg)["online"] is True,
          "onAgentFound : retour du device dans la liste", repr(msg))

    connect_data = {"device_id": "phone-1", "device_name": "Find X9",
                    "device_type": 8, "device_address": "192.168.42.10",
                    "is_same_account": True, "connect_type": 8,
                    "lan_ip": "192.168.42.10"}
    fake.emit("connect", {"event": "onConnected", "data": connect_data})
    msg, _ = await subscriber.expect("connect_callback")
    connect_obj = json.loads(msg)
    check(connect_obj.get("event") == "onConnected"
          and connect_obj.get("data") == connect_data,
          "connect_callback onConnected : {event, data{device_id, device_name, "
          "device_type:8, device_address, lan_ip, is_same_account, connect_type}}",
          repr(msg))
    status, reply = await client.request("/get_remote_device?scope=1&params=")
    remote_conn = json.loads(reply["data"])
    check(status == 200 and reply["status"] == 0
          and remote_conn["deviceId"] == "phone-1"
          and remote_conn["device_name"] == "Find X9"
          and remote_conn["device_type"] == 8
          and remote_conn["device_address"] == "192.168.42.10"
          and remote_conn["lan_ip"] == "192.168.42.10"
          and remote_conn["connect_type"] == 8
          and remote_conn["is_same_account"] is True
          and remote_conn["connected"] is True,
          "/get_remote_device après onConnected : device complet + status 0",
          reply["data"])
    fake.disconnect_data = dict(connect_data)

    service.devices.upsert({"deviceId": "phone-2"}, online=True, connected=True)
    check(service.remote_device_data() == "{}", "Deux téléphones connectés : aucune cible implicite")
    service.devices.mark_lost("phone-2")
    service._remember_connected_device({**connect_data, "desktop_session": "session-a"})
    desktop_send = {"desktop_session": "session-a", "session_code": "file-a",
                    "desktop_identity": ["1", "12", "1234"],
                    "files": [{"path": "/mock/document"}]}
    for ready, session, expected in [(False, "session-a", 409), (True, "old", 409),
                                     (True, "session-a", 200)]:
        fake.desktop_files_ready = lambda ident, ip: ready and ident == "phone-1" and ip == "192.168.42.10"
        status, _ = await client.request("/file_transfer_send?scope=1&params=" + params_of(
            {**desktop_send, "desktop_session": session}))
        check(status == expected, f"Envoi bureau : canal={ready}, session={session} → {expected}")
    check(len(fake.push_calls) == 1 and fake.push_calls.pop()["desktop_peer"] == "192.168.42.10",
          "Seule la session active peut publier pour son propre téléphone")
    del fake.desktop_files_ready

    from engine import switch_status
    status = switch_status(device_name="Find X9")
    sw_msg = json.dumps({"key": "switchStatus",
                         "value": json.dumps(status, separators=(",", ":"))},
                        separators=(",", ":"))
    fake.emit("databus", {"topic": topic, "msg": sw_msg, "device_id": "phone-1"})
    msg, _ = await subscriber.expect("databus_callback")
    inner = json.loads(msg)
    sw = json.loads(inner["topic_message"])
    sw_val = json.loads(sw["value"])
    check(inner["event"] == "on_topic_received" and inner["topic_name"] == topic
          and inner["app_id"] == app_id and sw.get("key") == "switchStatus"
          and isinstance(sw.get("value"), str)
          and sw_val.get("CastAbility") == 1000
          and int(sw_val.get("OPverionCode", "0")) >= 160000000
          and sw_val.get("Resolution") == "1272*2772"
          and sw_val.get("PhoneModel") == "Find X9",
          "switchStatus (Oplus_MacConnect) → databus_callback on_topic_received "
          "pour l'abonné UI (isCastButton si device_type=8 et CastAbility>=1000)",
          repr(msg))

    # --- B14 : abonné tardif (UI/mini-fenêtre relancée) -------------------
    section("(b2) abonné tardif : rejeu connect_callback / switchStatus / devices")
    late = EventSubscriber(EVENT_PATH)
    await late.connect()
    replayed = []
    for _ in range(7):
        name, replayed_msg, _ = await late.next_event(2.0)
        replayed.append((name, json.loads(replayed_msg)))
    late.close()
    names = [name for name, _ in replayed]
    check(names == ["bind_service", "bind_service", "connect_callback",
                    "databus_callback", "databus_callback", "onAgentFound",
                    "databus_callback"],
          "abonné tardif : bind_service×2, connect_callback, dbs_status/enable, "
          "onAgentFound, databus_callback (rejeu dans cet ordre)", str(names))
    check(replayed[2][1].get("event") == "onConnected"
          and replayed[2][1].get("data") == connect_data,
          "rejeu connect_callback onConnected (connectCallbackInfo de l'UI)",
          json.dumps(replayed[2][1]))
    check(replayed[5][1].get("deviceId") == "phone-1",
          "rejeu onAgentFound : liste des devices", repr(replayed[5][1])[:120])
    replayed_sw = json.loads(replayed[6][1].get("topic_message") or "{}")
    check(replayed[6][1].get("event") == "on_topic_received"
          and replayed[6][1].get("topic_name") == topic
          and replayed[6][1].get("app_id") == app_id
          and replayed_sw.get("key") == "switchStatus"
          and json.loads(replayed_sw.get("value") or "{}").get("CastAbility") == 1000,
          "rejeu switchStatus (isHaveCastAbility/isCastButton de la mini-fenêtre)",
          json.dumps(replayed[6][1])[:200])

    fake.emit("connect", {"event": "onDisconnected", "data": connect_data})
    msg, _ = await subscriber.expect("connect_callback")
    check(json.loads(msg).get("event") == "onDisconnected",
          "connect_callback onDisconnected")
    late2 = EventSubscriber(EVENT_PATH)
    await late2.connect()
    after = []
    for _ in range(5):
        name, after_msg, _ = await late2.next_event(2.0)
        after.append((name, json.loads(after_msg)))
    try:
        extra = await late2.next_event(0.3)
        after.append((extra[0], json.loads(extra[1])))
    except (asyncio.TimeoutError, TimeoutError):
        pass
    late2.close()
    check([name for name, _ in after] == ["bind_service", "bind_service",
                                          "databus_callback", "databus_callback",
                                          "onAgentFound"],
          "après onDisconnected : connect_callback et switchStatus oubliés "
          "(plus rejoués)", str([name for name, _ in after]))
    try:
        events.connect_callback("onInvention", {})
        check(False, "connect_callback : événement hors liste refusé")
    except ValueError:
        check(True, "connect_callback : événement hors liste refusé")
    status, reply = await client.request("/get_remote_device?scope=1&params=")
    check(status == 200 and reply["status"] == 0
          and json.loads(reply["data"]) == {},
          "/get_remote_device après onDisconnected -> {} (status 0)")

    # --- endpoints réels restants -----------------------------------------
    section("(c) endpoints réels et no-ops journalisés")
    status, reply = await client.request(
        "/update_device_status?scope=9&params=" + params_of({"status_name": "screen",
                                                            "state": 0}))
    check(status == 200 and reply["data"] == {} and service.device_status["screen"] == 0,
          "/update_device_status {status_name, state} mémorisé")
    status, reply = await client.request(
        "/cancel_all_connection?scope=1&params=" + params_of({"connect_type": 8}))
    check(status == 200 and service.connections[-1]["action"] == "cancel_all",
          "/cancel_all_connection journalisé")
    status, reply = await client.request(
        "/reject_connection?scope=1&params="
        + params_of({"connect_type": 1, "device_id": "phone-1",
                     "device_address": "192.168.42.16"}))
    check(status == 200 and service.connections[-1]["action"] == "reject"
          and fake.reject_calls and fake.reject_calls[-1].get("device_id") == "phone-1",
          "/reject_connection journalisé et transmis au moteur")

    status, reply = await client.request(
        "/set_websocket_status?scope=1&params=" + params_of(True))
    check(status == 200 and service.websocket_status is True,
          "/set_websocket_status params scalaire JSON true accepté",
          repr(service.websocket_status))
    status, reply = await client.request(
        "/set_log_mode?scope=9&params=" + params_of({"mode": "debug"}))
    check(status == 200 and service.log_level_mode == "debug", "/set_log_mode mémorisé")
    status, reply = await client.request(
        "/set_file_path?scope=1&params=" + params_of({"log_path": "/tmp/oplus-logs"}))
    check(status == 200 and service.file_paths["log_path"] == "/tmp/oplus-logs",
          "/set_file_path mémorisé")
    status, reply = await client.request(
        "/statistics_setting?scope=10&params="
        + params_of({"version": "17.100.10", "region": "CN", "is_open": True}))
    check(status == 200 and service.statistics_enabled is True,
          "/statistics_setting accepté")
    status, reply = await client.request(
        "/statistics_record?scope=10&params=" + params_of({"eventID": "cast_start",
                                                           "cast_soure": 1}))
    check(status == 200 and service.statistics_events == 1
          and service.statistics_last["eventID"] == "cast_start",
          "/statistics_record compté")
    status, reply = await client.request(
        "/file_transfer_status?scope=9&params=" + params_of({"is_file_transferring": True}))
    check(status == 200 and service.file_transfer is True,
          "/file_transfer_status mémorisé")

    status, reply = await client.request(
        "/file_transfer_list?scope=1&params="
        + params_of({"x": 120, "y": 340, "cast_width": 1272,
                     "cast_height": 2772, "file_type": "image",
                     "timeout": 2}))
    check(status == 200 and reply["status"] == 200
          and reply["data"]["cmd"] == 1002
          and reply["data"]["files"][0]["fileName"] == "cat.jpg"
          and fake.list_calls[-1] == {"x": 120, "y": 340,
                                      "cast_width": 1272,
                                      "cast_height": 2772,
                                      "file_type": "image",
                                      "session_code": "", "left_num": 0,
                                      "timeout": 2.0},
          "/file_transfer_list {x,y,cast_*,file_type} -> 1002 (fichiers)",
          json.dumps(reply)[:160])
    status, reply = await client.request(
        "/file_transfer_list?scope=1&params=" + params_of({"x": "abc"}))
    check(status == 400, "/file_transfer_list x invalide -> HTTP 400",
          json.dumps(reply))

    status, _ = await client.request("/file_transfer_cancel")
    check(status == 405, "/file_transfer_cancel refuse GET")
    for code, expected in [("", 400), ("push-1", 200)]:
        status, reply = await client.request(
            "/file_transfer_cancel", method="POST",
            body=json.dumps({"session_code": code}).encode())
        check(status == expected and (not code or reply["data"] == {"revoked": 2}),
              f"/file_transfer_cancel session {code!r} -> {expected}")

    send_files = [{"fileName": "dog.mp4", "fileSize": 2048,
                   "file_md5": "cafe", "fileUri": "file:///tmp/dog.mp4",
                   "img_base64": ""}]
    status, reply = await client.request(
        "/file_transfer_send?scope=1&params="
        + params_of({"files": send_files, "file_server_ip": "127.0.0.1",
                     "file_server_port": 7236, "file_type": "video",
                     "session_code": "push-1"}))
    push_call = fake.push_calls[-1]
    check(status == 200 and reply["data"]["cmd"] == 2001
          and reply["data"]["fileServerIp"] == "127.0.0.1"
          and reply["data"]["files"][0]["fileName"] == "dog.mp4"
          and push_call["file_server_ip"] == "127.0.0.1"
          and push_call["file_server_port"] == 7236
          and push_call["file_type"] == "video"
          and push_call["session_code"] == "push-1",
          "/file_transfer_send -> 2001 (files, ip/port, session)",
          json.dumps(reply)[:160])
    status, reply = await client.request(
        "/file_transfer_send?scope=1&params="
        + params_of({"file_server_ip": "127.0.0.1", "file_server_port": 7236}))
    check(status == 400, "/file_transfer_send sans files -> HTTP 400",
          json.dumps(reply))

    fake.emit("filetransfer", {"event": "filetransfer", "direction": "in",
                               "cmd": 1002,
                               "cmd_name": "SEND_FILE_PREVIEW_TO_PC_DONE",
                               "body": {"cmd": 1002},
                               "files": [{"fileName": "cat.jpg"}], "ts": 1})
    msg, _ = await subscriber.expect("synergy_file_transfer_callback")
    ft_evt = json.loads(msg)
    check(ft_evt.get("direction") == "in" and ft_evt.get("cmd") == 1002
          and ft_evt.get("files", [{}])[0].get("fileName") == "cat.jpg"
          and service.file_transfer_events
          and service.file_transfer_events[-1]["cmd"] == 1002,
          "événement moteur filetransfer -> abonné IPC "
          "synergy_file_transfer_callback", msg)
    status, reply = await client.request(
        "/auto_upload_log_feedback?scope=1&params="
        + params_of({"randomid": "r1", "switch": 1, "devices_list": []}))
    check(status == 200 and service.auto_upload["randomid"] == "r1",
          "/auto_upload_log_feedback accepté")

    # --- T46 : routes contrôle PC -> téléphone -----------------------------
    status, reply = await client.request("/kms_status")
    check(status == 200 and reply["data"]["cast"]["connected"] is True
          and reply["data"]["pointer_port"] == 36932,
          "/kms_status -> état des deux canaux KMS", json.dumps(reply["data"])[:120])
    status, reply = await client.request(
        "/kms_move?scope=1&params=" + params_of({"fx": 0.5, "fy": 0.5}))
    check(status == 200 and reply["data"]["x"] == 636.0
          and fake.kms_calls[-1][0] == "kms_move"
          and fake.kms_calls[-1][1]["fx"] == 0.5,
          "/kms_move {fx,fy} -> point téléphone", json.dumps(reply["data"])[:140])
    status, reply = await client.request(
        "/kms_move?scope=1&params=" + params_of({"dx": 20, "dy": -10}))
    check(status == 200 and fake.kms_calls[-1][1]["dx"] == 20.0
          and fake.kms_calls[-1][1]["dy"] == -10.0,
          "/kms_move {dx,dy} -> déplacement relatif")
    status, reply = await client.request(
        "/kms_click?scope=1&params=" + params_of(
            {"fx": 0.25, "fy": 0.75, "button": 1, "pressed": True}))
    check(status == 200 and reply["data"]["action"] == "down"
          and fake.kms_calls[-1][1]["button_type"] == 1
          and fake.kms_calls[-1][1]["pressed"] is True
          and fake.kms_calls[-1][1]["fx"] == 0.25,
          "/kms_click {fx,fy,button,pressed} -> clic tenu", json.dumps(reply["data"]))
    status, reply = await client.request(
        "/kms_tap?scope=1&params=" + params_of({"fx": 0.5, "fy": 0.5}))
    check(status == 200 and fake.kms_calls[-1][0] == "kms_tap"
          and fake.kms_calls[-1][1]["x"] == 636.0
          and fake.kms_calls[-1][1]["y"] == 1386.0,
          "/kms_tap {fx,fy} -> tap pixels téléphone", json.dumps(reply["data"]))
    status, reply = await client.request(
        "/kms_swipe?scope=1&params=" + params_of(
            {"fx1": 0.5, "fy1": 0.9, "fx2": 0.5, "fy2": 0.3, "ms": 120}))
    check(status == 200 and fake.kms_calls[-1][0] == "kms_swipe"
          and fake.kms_calls[-1][1]["x2"] == 636.0
          and fake.kms_calls[-1][1]["duration_ms"] == 120,
          "/kms_swipe {fx1,fy1,fx2,fy2,ms} -> swipe", json.dumps(reply["data"]))
    status, reply = await client.request(
        "/kms_scroll?scope=1&params=" + params_of(
            {"dy": -30, "continuous": False}))
    check(status == 200 and fake.kms_calls[-1][1]["delta_y"] == -30
          and fake.kms_calls[-1][1]["continuous"] is False,
          "/kms_scroll {dy,continuous} -> molette")
    status, reply = await client.request(
        "/kms_drag?scope=1&params=" + params_of(
            {"fx1": 0.2, "fy1": 0.2, "fx2": 0.8, "fy2": 0.8,
             "ms": 300, "hold_ms": 50}))
    check(status == 200 and fake.kms_calls[-1][0] == "kms_drag"
          and fake.kms_calls[-1][1]["fx2"] == 0.8
          and fake.kms_calls[-1][1]["hold_ms"] == 50,
          "/kms_drag {fx1,fy1,fx2,fy2,ms,hold_ms} -> glisser tenu")
    status, reply = await client.request(
        "/kms_long_press?scope=1&params=" + params_of(
            {"fx": 0.5, "fy": 0.5, "ms": 900}))
    check(status == 200 and fake.kms_calls[-1][0] == "kms_long_press"
          and fake.kms_calls[-1][1]["duration_ms"] == 900,
          "/kms_long_press {fx,fy,ms} -> appui long")
    status, reply = await client.request(
        "/kms_pinch?scope=1&params=" + params_of(
            {"magnification": 1.5, "steps": 5, "fx": 0.5, "fy": 0.5}))
    check(status == 200 and fake.kms_calls[-1][0] == "kms_pinch"
          and fake.kms_calls[-1][1]["magnification"] == 1.5
          and fake.kms_calls[-1][1]["steps"] == 5,
          "/kms_pinch {magnification,steps,fx,fy} -> pincement")
    status, reply = await client.request(
        "/kms_three_finger?scope=1&params=" + params_of({"action": "recents"}))
    check(status == 200 and fake.kms_calls[-1][0] == "kms_three_finger"
          and fake.kms_calls[-1][1]["action"] == "recents",
          "/kms_three_finger {action} -> geste 3 doigts")
    status, reply = await client.request(
        "/kms_key?scope=1&params=" + params_of({"name": "enter"}))
    check(status == 200 and reply["data"]["keyCode"] == 13
          and fake.kms_calls[-1][0] == "kms_key"
          and fake.kms_calls[-1][1]["pressed"] is None,
          "/kms_key {name:enter} -> VK 13", json.dumps(reply["data"]))
    status, reply = await client.request(
        "/kms_key?scope=1&params=" + params_of({"keycode": "0x24"}))
    check(status == 200 and reply["data"]["keyCode"] == 36,
          "/kms_key {keycode:0x24} -> VK 36 (hex)")
    status, reply = await client.request(
        "/kms_key?scope=1&params=" + params_of({"name": "recents"}))
    check(status == 200 and fake.kms_calls[-1][0] == "kms_three_finger"
          and fake.kms_calls[-1][1]["action"] == "recents",
          "/kms_key {name:recents} -> geste 3 doigts recents")
    status, reply = await client.request(
        "/kms_text?scope=1&params=" + params_of(
            {"text": "bonjour", "mode": "commit", "gap": 0.01}))
    check(status == 200 and fake.kms_calls[-1][0] == "kms_input_text"
          and fake.kms_calls[-1][1]["text"] == "bonjour"
          and fake.kms_calls[-1][1]["mode"] == "commit"
          and fake.kms_calls[-1][1]["gap"] == 0.01,
          "/kms_text {text,mode,gap} -> texte", json.dumps(reply["data"]))
    status, reply = await client.request(
        "/kms_text?scope=1&params=" + params_of({"text": ""}))
    check(status == 400, "/kms_text sans texte -> HTTP 400")
    status, reply = await client.request(
        "/kms_move?scope=1&params=" + params_of({}))
    check(status == 400, "/kms_move sans coordonnées -> HTTP 400")
    status, reply = await client.request(
        "/kms_click?scope=1&params=" + params_of({"button": 9, "pressed": 1}))
    check(status == 200 and fake.kms_calls[-1][1]["button_type"] == 9,
          "/kms_click transmet button au moteur (validation dialecte côté moteur)")
    fake.kms_disconnected = True
    status, reply = await client.request(
        "/kms_tap?scope=1&params=" + params_of({"x": 10, "y": 10}))
    check(status == 501 and "KMS" in (reply.get("msg") or ""),
          "/kms_tap sans lien pointeur -> HTTP 501", reply.get("msg"))
    fake.kms_disconnected = False
    status, reply = await client.request(
        "/kms_point_absent?scope=1&params=" + params_of({}))
    check(status == 404, "route KMS inconnue -> HTTP 404")

    for name in ("notify_process_restart", "ui_process_exit",
                 "cleanup_committed_backup", "prepare_app_update", "commit_app_update"):
        status, reply = await client.request(
            f"/{name}?scope=9&params=" + params_of({}))
        check(status == 200 and reply["data"] == {} and reply["msg"] == ""
              and any(called == name for called, _ in service.noop_calls),
              f"/{name} (no-op Linux) -> 200 data={{}} journalisé")

    # --- processus enfants -------------------------------------------------
    section("(d) processus enfants — /start_child_process, /kill_child_process")
    status, reply = await client.request(
        "/start_child_process?scope=9&params="
        + params_of({"name": "test-child", "path": sys.executable,
                     "args": ["-c", "import time; time.sleep(30)"],
                     "require_elevation": False}))
    pid = reply["data"]
    check(status == 200 and isinstance(pid, int) and pid > 0,
          "/start_child_process -> data = pid", repr(reply["data"]))
    status, reply = await client.request(
        "/kill_child_process?scope=1&params=" + params_of({"pid": pid}))
    check(status == 200 and reply["data"] == {"killed": True},
          "/kill_child_process {pid} -> terminé", json.dumps(reply["data"]))
    msg, _ = await subscriber.expect("child_process_callback")
    child = json.loads(msg)
    check(child["event"] == "OnChildProcessExit" and child["data"]["pid"] == pid
          and child["data"]["status"] != 0,
          "child_process_callback {event:OnChildProcessExit, data:{status,pid}}",
          repr(msg))

    status, reply = await client.request(
        "/start_child_process?scope=9&params="
        + params_of({"name": "quick", "path": "/bin/true", "args": [],
                     "require_elevation": False}))
    quick_pid = reply["data"]
    msg, _ = await subscriber.expect("child_process_callback")
    child = json.loads(msg)
    check(isinstance(quick_pid, int) and child["data"]["pid"] == quick_pid
          and child["data"]["status"] == 0,
          "sortie naturelle (status=0) émise aussi", repr(msg))
    status, reply = await client.request(
        "/kill_child_process?scope=1&params=" + params_of({"pid": 999999}))
    check(status == 200 and reply["data"] == {"killed": False},
          "/kill_child_process pid inconnu -> {killed:False}")

    # --- surface IPC officielle 16.0.33 (T24) ------------------------------
    section("(d2) routeur 16.0.33 : connexion, découverte, QR, USB, databus")
    status, reply = await client.request(
        "/request_connection?scope=1&params="
        + params_of({"connect_type": 0, "device_id": "phone-1",
                     "device_address": "192.168.42.16", "is_same_account": True,
                     "usb_serial": None, "device_type": 8}))
    check(status == 200 and reply["status"] == 200 and reply["data"] == {}
          and fake.connection_requests
          and fake.connection_requests[-1]["device_id"] == "phone-1"
          and fake.connection_requests[-1]["connect_type"] == 0
          and service.connections[-1]["action"] == "request",
          "/request_connection -> ack 200 + moteur prévenu (PC passif)")

    for name, payload in (
            ("cancel_connection", {"connect_type": 128, "device_id": "usb-1",
                                   "usb_serial": "SERIAL1"}),
            ("accept_connection", {"connect_type": 8, "device_id": "phone-1",
                                   "device_address": "192.168.42.16"})):
        status, reply = await client.request(
            f"/{name}?scope=1&params=" + params_of(payload))
        check(status == 200 and reply["status"] == 200 and reply["data"] == {}
              and service.connections[-1]["action"] == name.replace("_connection", "")
              and (not name.startswith("accept") or fake.accept_calls),
              f"/{name} -> 200 data={{}} journalisé")

    status, reply = await client.request(
        "/discovery_query?scope=1&params=" + params_of({"is": 5}))
    check(status == 200 and reply["data"] == {}
          and fake.discovery_calls[-1] == 5 and service.discovery_interval == 5,
          "/discovery_query {is:5} -> sonde SDP relancée")
    status, reply = await client.request(
        "/discovery_query?scope=1&params=" + params_of({"is": 0}))
    check(status == 200 and fake.discovery_calls[-1] == 0
          and service.discovery_interval == 0,
          "/discovery_query {is:0} -> arrêt de la sonde SDP")

    probe_list = [{"deviceId": "phone-1", "deviceName": "Find X9",
                   "deviceType": 8, "ip": "192.168.42.16"},
                  {"deviceId": "phone-2", "deviceName": "Pad",
                   "deviceType": 10, "ip": "192.168.42.17"}]
    probe_raw = base64.b64encode(urllib.parse.quote(json.dumps(
        probe_list, separators=(",", ":")), safe="").encode()).decode()
    status, reply = await client.request(
        "/probe_devices?scope=1&params=" + probe_raw)
    check(status == 200 and reply["data"] == {}
          and fake.probe_calls[-1] == probe_list,
          "/probe_devices (liste base64+encodeURIComponent) -> moteur prévenu",
          repr(fake.probe_calls[-1])[:120])

    status, reply = await client.request(
        "/enable_senseless_discovery?scope=1&params=" + params_of({"enable": True}))
    check(status == 200 and service.senseless_discovery is True
          and fake.senseless_calls[-1] is True,
          "/enable_senseless_discovery {enable:true} mémorisé + moteur")
    status, reply = await client.request(
        "/enable_senseless_discovery?scope=1&params=" + params_of({"enable": False}))
    check(status == 200 and service.senseless_discovery is False,
          "/enable_senseless_discovery {enable:false} mémorisé")

    status, reply = await client.request(
        "/update_senseless_toggle_status?scope=9&params="
        + params_of({"senseless_toggle": 1}))
    check(status == 200 and service.senseless_toggle == 1
          and fake.toggle_calls[-1] == 1,
          "/update_senseless_toggle_status scope=9 {senseless_toggle:1} mémorisé")
    status, reply = await client.request(
        "/update_senseless_toggle_status?scope=9&params="
        + params_of({"senseless_toggle": 0}))
    check(status == 200 and service.senseless_toggle == 0,
          "/update_senseless_toggle_status {senseless_toggle:0}")

    status, reply = await client.request("/get_qr_info?scope=1&params=")
    qr = json.loads(reply["data"])
    check(status == 200 and reply["status"] == 0
          and qr["ip"] == "192.0.2.10"
          and qr["device_id"] == "9f0928687f48"
          and qr["device_name"] == "DeepPurple"
          and qr["lan_connect"]["ip"] == "192.0.2.10"
          and qr["lan_connect"]["port"] == 10152
          and qr["lan_connect"]["device_type"] == 6,
          "/get_qr_info : HTTP 200, status 0, data JSON lan_connect",
          json.dumps(reply)[:180])

    status, reply = await client.request(
        "/check_local_network_permission?scope=1&params=")
    check(status == 200 and reply["status"] == 200
          and json.loads(reply["data"]) == {"granted": True},
          "/check_local_network_permission -> granted (Linux)")

    raw_stat = base64.b64encode(urllib.parse.quote(json.dumps(
        {"eventID": "file_sync", "value": 1}, separators=(",", ":")),
        safe="").encode()).decode()
    status, reply = await client.request(
        "/statistics_record_raw?scope=10&params=" + raw_stat)
    check(status == 200 and reply["status"] == 200
          and service.statistics_raw_events == 1
          and service.statistics_raw_last.get("eventID") == "file_sync",
          "/statistics_record_raw scope=10 (encodeURIComponent+base64) compté")

    status, reply = await client.request("/logout?scope=0&params=")
    check(status == 200 and reply["status"] == 0 and reply["data"] == {},
          "/logout scope=0 -> HTTP 200, status 0 (plus de 404)")
    status, reply = await client.request(
        "/login_and_get_user_info?scope=0&params="
        + params_of({"access_token": "", "sso_id": "", "domain": "x",
                     "brand": "Heytap", "access_domain": ""}))
    check(status == 200 and reply["status"] == 0
          and json.loads(json.loads(reply["data"])) == {},
          "/login_and_get_user_info scope=0 -> status 0, user vide",
          repr(reply["data"]))

    login_path = "/login_and_get_user_info?scope=0&params="
    marker = "test-donnee-confidentielle"
    invalid = base64.b64encode(marker.encode()).decode()
    messages = []
    previous_logs = http.log, service.log
    http.log = service.log = messages.append
    try:
        for encoded, expected in [(params_of({"access_token": marker}), 501),
                                  (params_of({"sso_id": marker}), 501), (invalid, 400)]:
            status, reply = await client.request(login_path + encoded)
            output = json.dumps(reply) + str(messages)
            check(status == expected and not reply["data"] and marker not in output
                  and encoded[:12] not in output,
                  f"compte OPPO : HTTP {expected} sans divulguer les paramètres")
    finally:
        http.log, service.log = previous_logs

    adb_script = "/tmp/dsp-selftest-adb.sh"
    with open(adb_script, "w", encoding="utf-8") as handle:
        handle.write("#!/bin/sh\n"
                     "printf 'List of devices attached\\n'\n"
                     "printf 'DEMO000000000001\\tdevice product:CPH2791 "
                     "model:CPH2791 device:OP5D2BL1 transport_id:1\\n'\n")
    os.chmod(adb_script, 0o755)
    slow_script = "/tmp/dsp-selftest-adb-slow.sh"
    with open(slow_script, "w", encoding="utf-8") as handle:
        handle.write("#!/bin/sh\nsleep 5\n")
    os.chmod(slow_script, 0o755)
    os.environ["DSP_ADB_BIN"] = adb_script
    os.environ["DSP_ADB_TIMEOUT"] = "2"
    status, reply = await client.request("/get_usb_device_list?scope=1&params=")
    usb_list = json.loads(reply["data"])
    check(status == 200 and reply["status"] == 0 and len(usb_list) == 1
          and usb_list[0]["usb_serial"] == "DEMO000000000001"
          and usb_list[0]["device_id"] == "DEMO000000000001"
          and usb_list[0]["device_name"] == "CPH2791"
          and usb_list[0]["usb_link_state"] == "LogicConnected"
          and usb_list[0]["connect_type"] == 128,
          "/get_usb_device_list : HTTP 200, status 0, adb devices parsé",
          reply["data"][:200])
    os.environ["DSP_ADB_BIN"] = "/tmp/dsp-selftest-adb-absent"
    status, reply = await client.request("/get_usb_device_list?scope=1&params=")
    check(status == 200 and reply["status"] == 0
          and json.loads(reply["data"]) == [],
          "/get_usb_device_list adb absent -> [] sans erreur")
    os.environ["DSP_ADB_BIN"] = slow_script
    os.environ["DSP_ADB_TIMEOUT"] = "0.2"
    started = time.monotonic()
    status, reply = await client.request("/get_usb_device_list?scope=1&params=")
    elapsed = time.monotonic() - started
    check(status == 200 and reply["status"] == 0
          and json.loads(reply["data"]) == [] and elapsed < 1.5,
          "/get_usb_device_list adb bloqué -> timeout non bloquant",
          f"{elapsed:.2f}s")
    os.environ.pop("DSP_ADB_BIN", None)
    os.environ.pop("DSP_ADB_TIMEOUT", None)

    fake.disconnect_closes = True
    status, reply = await client.request(
        "/stop_connection?scope=1&params="
        + params_of({"connect_type": 0, "device_id": "phone-1",
                     "add_blacklist": 0, "is_sticky": 0}))
    check(status == 200 and reply["status"] == 200 and reply["data"] == {},
          "/stop_connection -> HTTP 200, status 200 (renderer home:1866)")
    msg, _ = await subscriber.expect("connect_callback")
    disc = json.loads(msg)
    check(disc.get("event") == "onDisconnected"
          and disc["data"]["device_id"] == "phone-1"
          and fake.disconnect_calls[-1] == "phone-1"
          and service.connections[-1]["action"] == "stop",
          "/stop_connection : moteur disconnect + connect_callback onDisconnected",
          repr(msg)[:180])
    msg, _ = await subscriber.expect("onAgentLost")
    check(json.loads(msg).get("deviceId") == "phone-1",
          "/stop_connection : device list mise à jour (onAgentLost)")

    fake.emit("connect", {"event": "onConnected", "data": {
        "device_id": "phone-2", "device_name": "Find X9 Pro", "device_type": 8,
        "device_address": "192.168.42.11", "is_same_account": False,
        "connect_type": 8, "lan_ip": "192.168.42.11"}})
    msg, _ = await subscriber.expect("connect_callback")
    check(json.loads(msg).get("event") == "onConnected",
          "onConnected phone-2 enregistré dans le modèle")
    fake.disconnect_closes = False
    status, reply = await client.request(
        "/stop_connection?scope=1&params="
        + params_of({"connect_type": 0, "device_id": "phone-2",
                     "add_blacklist": 1, "is_sticky": 0}))
    check(status == 200 and fake.disconnect_calls[-1] == "phone-2",
          "/stop_connection sans session active -> moteur appelé malgré tout")
    msg, _ = await subscriber.expect("connect_callback")
    check(json.loads(msg).get("event") == "onDisconnected"
          and json.loads(msg)["data"]["device_id"] == "phone-2",
          "/stop_connection : fallback onDisconnected depuis le modèle device")
    msg, _ = await subscriber.expect("onAgentLost")
    check(json.loads(msg).get("deviceId") == "phone-2",
          "/stop_connection : fallback device list (onAgentLost)")
    status, reply = await client.request("/get_remote_device?scope=1&params=")
    check(reply["status"] == 0 and json.loads(reply["data"]) == {},
          "/get_remote_device vide après /stop_connection")

    topic_pc = "Oplus_PcConnect"
    for endpoint in ("create_publisher", "create_subscribe"):
        status, reply = await client.request(
            f"/{endpoint}?scope=1&params="
            + params_of({"app_id": app_id, "topic_name": topic_pc, "topic_tag": 0}))
        check(status == 200 and reply["data"] == {},
              f"/{endpoint} {topic_pc} -> 200")
    payload_pc = {"key": "pc_info", "value": "hello"}
    msg_pc = json.dumps(payload_pc, separators=(",", ":"))
    status, reply = await client.request(
        "/publish_message?scope=1&params="
        + params_of({"app_id": app_id, "topic_tag": 0,
                     "topic_name": topic_pc, "msg": msg_pc}))
    check(status == 200 and reply["data"] == {"recipients": 3, "subscribers": 1}
          and fake.published[-1] == (topic_pc, payload_pc, None),
          "/publish_message Oplus_PcConnect -> moteur + abonné local",
          json.dumps(reply["data"]))
    msg, _ = await subscriber.expect("databus_callback")
    inner = json.loads(msg)
    check(inner.get("event") == "on_topic_received"
          and inner.get("topic_name") == topic_pc
          and inner.get("topic_message") == msg_pc,
          "databus_callback Oplus_PcConnect on_topic_received", repr(msg)[:160])

    # --- erreurs -----------------------------------------------------------
    section("(e) erreurs")
    status, reply = await client.request(
        "/create_publisher?scope=1&params=" + params_of({"app_id": app_id}))
    check(status == 400 and "topic_name" in reply["msg"],
          "/create_publisher sans topic_name -> 400", reply["msg"])
    status, reply = await client.request(
        "/publish_message?scope=1&params=" + params_of({"topic_name": topic}))
    check(status == 400 and "msg" in reply["msg"],
          "/publish_message sans msg -> 400", reply["msg"])
    status, reply = await client.request(
        "/publish_message_to_device?scope=1&params="
        + params_of({"topic_name": topic, "msg": "{}"}))
    check(status == 400 and "device_ids" in reply["msg"],
          "/publish_message_to_device sans device_ids -> 400", reply["msg"])
    status, reply = await client.request(
        "/start_child_process?scope=9&params=" + params_of({"name": "x"}))
    check(status == 400 and "path" in reply["msg"],
          "/start_child_process sans path -> 400", reply["msg"])
    status, reply = await client.request(
        "/get_local_device?scope=1&params="
        + base64.b64encode(b"pas du json").decode())
    check(status == 400, "params base64 non JSON -> 400", reply["msg"])
    status, reply = await client.request("/endpoint_inconnu")
    check(status == 404, "endpoint inconnu -> 404", reply["msg"])
    status, reply = await client.request(
        "/init?scope=1&params=" + params_of({"user_path": "/tmp/x"}) + "}}")
    check(status == 200, "params avec les }} parasites de l'officiel -> 200")

    # --- arrêt -------------------------------------------------------------
    await service.stop()
    check(fake.stopped, "engine.stop() appelé à l'arrêt")
    msg, _ = await subscriber.expect("bind_service")
    check(json.loads(msg) == {"status": "service_disconnected"},
          "bind_service service_disconnected émis à l'arrêt", repr(msg))

    check(len(EVENTS) == 13 and "connect_callback" in EVENTS
          and "synergy_file_transfer_callback" in EVENTS and "input_service" in EVENTS,
          "vocabulaire dsp-event : 10 événements §2.2 + connect_callback "
          "+ synergy_file_transfer_callback (T33) + input_service (T34)", str(len(EVENTS)))
    try:
        events.emit("onInvention", {})
        check(False, "événement hors vocabulaire refusé")
    except ValueError:
        check(True, "événement hors vocabulaire refusé")
    check(http.requests >= 40, "toutes les requêtes servies sur la même socket",
          f"{http.requests} requêtes")

    subscriber.close()
    client.close()
    await http.stop()
    await events.stop()


def check_helpers() -> None:
    section("(f) décodage des params")
    check(decode_params(params_of({"a": 1})) == {"a": 1}, "base64(JSON) -> dict")
    check(decode_params(params_of({"a": 1}) + "}}") == {"a": 1},
          "base64(JSON) + }} -> dict identique")
    check(decode_params(params_of(True)) is True,
          "params scalaire JSON true (set_websocket_status) -> True")
    check(decode_params(params_of(False)) is False, "params scalaire JSON false -> False")
    check(decode_params("") == {}, "params vide -> {}")
    check(decode_params(base64.b64encode(
        b"%7B%22a%22%3A1%7D").decode()) == {"a": 1},
        "scope=5 : base64(encodeURIComponent(JSON)) accepté")
    check(decode_params(base64.b64encode(json.dumps(
        {"clé": "valeur accentuée"}).encode()).decode()) == {"clé": "valeur accentuée"},
        "UTF-8 non ASCII conservé")


async def main_async() -> None:
    await check_http_and_events()


def main() -> int:
    import config
    from unittest.mock import patch

    with patch.dict(os.environ, {"DSP_DEVICE_NAME": "", "OCONNECT_DEVICE_NAME": ""}), \
            patch("socket.gethostname", return_value="pc-bureau"):
        check(config.device_name() == "pc-bureau", "nom du PC issu du système")
        os.environ["OCONNECT_DEVICE_NAME"] = "Salon"
        check(config.device_name() == "Salon", "nom personnalisé")
        os.environ["DSP_DEVICE_NAME"] = "  Portable  "
        check(config.device_name() == "Portable", "surcharge DSP prioritaire")
        os.environ["DSP_DEVICE_NAME"] = "PC\r\nDN: invalide"
        check(config.device_name() == "Salon", "nom multiligne refusé")
    logging.basicConfig(level=logging.CRITICAL)
    check_helpers()
    asyncio.run(main_async())
    return report()


if __name__ == "__main__":
    sys.exit(main())
