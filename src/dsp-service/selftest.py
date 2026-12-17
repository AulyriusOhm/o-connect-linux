"""Preuves du socle dsp-service : IPC HTTP, databus, device, événements, enfants.

    cd src/dsp-service && python3 selftest.py

(a) HTTP sur socket Unix : les 28 endpoints `dspipc` de CONTRATS-DSP §2.1, en GET
    `?scope=1&params=<base64(JSON)>` (y compris les `}}` parasites de l'officiel) et
    en POST JSON, avec un moteur factice injecté ;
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

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ["DSP_DEVICE_NAME"] = "DeepPurple"
os.environ["DSP_DEVICE_ID"] = "9f0928687f48"
os.environ["DSP_LOCAL_IP"] = "192.0.2.10"
os.environ["DSP_DEVICE_MODEL"] = "Linux"
os.environ["DSP_VERSIONCODE"] = "1710010"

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
    "file_transfer_status", "set_websocket_status", "cleanup_committed_backup",
    "prepare_app_update", "commit_app_update",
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

    check(set(ROUTES) == EXPECTED_ENDPOINTS == EXPECTED_ENDPOINTS,
          "28 endpoints relevés dans CONTRATS-DSP §2.1", f"{len(ROUTES)} routes")
    check(len(ENDPOINTS) == 28 and set(ENDPOINTS) == EXPECTED_ENDPOINTS,
          "ENDPOINTS == les 28 endpoints contractuels")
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
    check(status == 200 and json.loads(reply["data"]) == {},
          "/get_remote_device sans téléphone -> data '{}'", reply["data"])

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
    check(status == 200 and features == [
        {"feature_id": 1, "is_enable": True},
        {"feature_id": 2, "is_enable": False}],
        "/get_feature_enable [1,2] -> p2p oui, usb non", reply["data"])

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
    check(remote["deviceId"] == "phone-1" and remote["lan_ip"] == "192.168.42.16",
          "/get_remote_device expose le device connecté (+ lan_ip)", reply["data"])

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

    fake.emit("agent_lost", {"deviceId": "phone-1"})
    msg, _ = await subscriber.expect("onAgentLost")
    lost = json.loads(msg)
    check(lost["deviceId"] == "phone-1" and lost["online"] is False
          and lost["connected"] is False,
          "onAgentLost : device online=False connected=False", repr(msg))

    connect_data = {"device_id": "phone-1", "device_name": "Find X9",
                    "device_type": 1, "device_address": "192.168.42.10",
                    "is_same_account": False, "connect_type": 8,
                    "lan_ip": "192.168.42.10"}
    fake.emit("connect", {"event": "onConnected", "data": connect_data})
    msg, _ = await subscriber.expect("connect_callback")
    connect_obj = json.loads(msg)
    check(connect_obj.get("event") == "onConnected"
          and connect_obj.get("data") == connect_data,
          "connect_callback onConnected : {event, data{device_id, device_name, "
          "device_type, device_address, is_same_account, connect_type}}", repr(msg))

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
    fake.emit("connect", {"event": "onDisconnected", "data": connect_data})
    msg, _ = await subscriber.expect("connect_callback")
    check(json.loads(msg).get("event") == "onDisconnected",
          "connect_callback onDisconnected")
    try:
        events.connect_callback("onInvention", {})
        check(False, "connect_callback : événement hors liste refusé")
    except ValueError:
        check(True, "connect_callback : événement hors liste refusé")
    status, reply = await client.request("/get_remote_device?scope=1&params=")
    check(json.loads(reply["data"]) == {},
          "/get_remote_device après agent_lost -> {}")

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
    check(status == 200 and service.connections[-1]["action"] == "reject",
          "/reject_connection journalisé")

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
        "/auto_upload_log_feedback?scope=1&params="
        + params_of({"randomid": "r1", "switch": 1, "devices_list": []}))
    check(status == 200 and service.auto_upload["randomid"] == "r1",
          "/auto_upload_log_feedback accepté")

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

    check(len(EVENTS) == 11 and "connect_callback" in EVENTS,
          "vocabulaire dsp-event : 10 événements §2.2 + connect_callback (officiel)",
          str(len(EVENTS)))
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
    logging.basicConfig(level=logging.CRITICAL)
    check_helpers()
    asyncio.run(main_async())
    return report()


if __name__ == "__main__":
    sys.exit(main())
