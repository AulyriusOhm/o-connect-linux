"""Preuve complète de rc-service, sans toucher aux services de l'hôte.

    python3 src/rc-service/selftest.py

(a) valeurs par défaut : `/tmp/dsprc-ipc`, `/tmp/dsprcui-ipc`, `/tmp/dsprc-event`,
    `/tmp/dsprcui-event` ;
(b) serveur complet sur sockets temporaires + hôte en dry-run : chaque route RC et
    rcui est appelée par HTTP sur socket Unix (statuts, formes de réponse
    attendues par l'UI 16.0.33 : permissions `"true"`, historique = chaîne JSON,
    `active_task`, `verified` filepath décodé, etc.) ;
(c) événements : `bind_service` `rc_service_connected` rejoué aux abonnés,
    `rc_service_disconnected` à l'arrêt, événements nommés ;
(d) commandes hôte vérifiées en dry-run (aucune exécution réelle) : loginctl,
    systemd-inhibit, wpctl, pactl ;
(e) sous-processus `python3 -m main` : démarrage, /ping, SIGTERM code 0, sockets
    supprimées.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from host import HostActions                                   # noqa: E402
from ipc.events import CLOSED_STATUS, READY_STATUS             # noqa: E402
from ipc.events import EventBus                                # noqa: E402
from ipc.http_server import HttpError, Request, UnixHttpServer  # noqa: E402
from ipc.http_server import decode_params                      # noqa: E402
from routes import RC_ROUTES, RCUI_ROUTES, RcRoutes, RcUiRoutes  # noqa: E402
from service import RcService                                  # noqa: E402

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
    print(("\nSELF-CHECK RC OK   " if ok else "\nSELF-CHECK RC ÉCHEC ")
          + f"({len(RESULTS)} vérifications, {sum(1 for r in RESULTS if r[0])} ok)")
    return 0 if ok else 1


def params_of(obj) -> str:
    return base64.b64encode(json.dumps(obj, separators=(",", ":")).encode()).decode()


def params_scope5(obj) -> str:
    """Forme officielle scope=5 : base64(encodeURIComponent(JSON))."""
    return base64.b64encode(urllib.parse.quote(
        json.dumps(obj, separators=(",", ":")), safe="~()*!.'").encode()).decode()


class IpcClient:
    """Client HTTP sur socket Unix (une socket par requête, comme l'UI)."""

    def __init__(self, path: str) -> None:
        self.path = path

    async def connect(self) -> None:
        return None

    def close(self) -> None:
        return None

    async def request(self, target: str, method: str = "GET",
                      body: bytes | None = None) -> tuple[int, dict]:
        reader, writer = await asyncio.open_unix_connection(self.path)
        head = (f"{method} {target} HTTP/1.1\r\nHost: localhost\r\n"
                f"Content-Length: {len(body or b'')}\r\nConnection: close\r\n\r\n")
        writer.write(head.encode("iso-8859-1") + (body or b""))
        await writer.drain()
        raw = await reader.read()
        writer.close()
        head_bytes, _, payload = raw.partition(b"\r\n\r\n")
        status = int(head_bytes.split(b" ")[1])
        return status, json.loads(payload) if payload else {}


class EventSubscriber:
    def __init__(self, path: str) -> None:
        self.path = path
        self.reader = None
        self.writer = None

    async def connect(self) -> None:
        self.reader, self.writer = await asyncio.open_unix_connection(self.path)

    def close(self) -> None:
        if self.writer is not None:
            self.writer.close()

    async def next_event(self, timeout: float = 5.0) -> tuple[str, str]:
        line = await asyncio.wait_for(self.reader.readline(), timeout)
        if not line:
            raise EOFError("flux d'événements fermé")
        message = json.loads(line)
        return message["event"], message["msg"]


def check_helpers() -> None:
    section("(a) décodage des params (scope=5 et scope=1)")
    obj = {"event_num": 3, "device_id": "dev-1", "message_id": "m1"}
    check(decode_params(params_scope5(obj)) == obj,
          "scope=5 base64(encodeURIComponent(JSON)) -> objet")
    check(decode_params(params_of(obj) + "}}") == obj,
          "scope=1 base64(JSON) + }} parasites -> objet")
    check(decode_params(urllib.parse.quote("{}", safe="")) == {},
          "params=encodeURIComponent('{}') (cancel_file_task) -> {}")
    check(decode_params("") == {}, "params vide -> {}")


def check_defaults() -> None:
    section("(a) valeurs par défaut (env RC_* retiré)")
    clean = {k: v for k, v in os.environ.items() if not k.startswith("RC")}
    probe = subprocess.run(
        [sys.executable, "-c",
         "import config; print(config.IPC_SOCKET, config.RCUI_IPC_SOCKET, "
         "config.EVENT_SOCKET, config.RCUI_EVENT_SOCKET)"],
        cwd=str(ROOT), env=clean, capture_output=True, text=True)
    values = probe.stdout.split()
    check(values[:4] == ["/tmp/dsprc-ipc", "/tmp/dsprcui-ipc",
                         "/tmp/dsprc-event", "/tmp/dsprcui-event"],
          "défauts /tmp/dsprc-ipc, /tmp/dsprcui-ipc, /tmp/dsprc-event, /tmp/dsprcui-event",
          " ".join(values))


class Harness:
    """Serveur rc-service en mémoire sur sockets temporaires, hôte dry-run."""

    def __init__(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="rc-selftest-"))
        self.ipc = str(self.tmp / "rc-ipc.sock")
        self.ipc_ui = str(self.tmp / "rcui-ipc.sock")
        self.events_path = str(self.tmp / "rc-event.sock")
        self.events_ui_path = str(self.tmp / "rcui-event.sock")
        self.history_path = self.tmp / "history.json"
        self.queue_path = self.tmp / "queue.json"

    async def start(self) -> None:
        self.events = EventBus(self.events_path, log=lambda m: None, name="rc")
        self.events_ui = EventBus(self.events_ui_path, log=lambda m: None, name="rcui")
        await self.events.start()
        await self.events_ui.start()
        self.host = HostActions(dry_run=True, log=lambda m: None,
                                which=lambda name: name in (
                                    "loginctl", "xdg-screensaver", "wpctl", "pactl",
                                    "systemd-inhibit", "arecord"))
        self.service = RcService(host=self.host, events=self.events,
                                 events_ui=self.events_ui,
                                 history_path=str(self.history_path),
                                 queue_path=str(self.queue_path),
                                 log=lambda m: None)
        self.http = UnixHttpServer(self.ipc, RcRoutes(self.service, log=lambda m: None),
                                   log=lambda m: None, name="rc")
        self.http_ui = UnixHttpServer(self.ipc_ui,
                                      RcUiRoutes(self.service, log=lambda m: None),
                                      log=lambda m: None, name="rcui")
        await self.http.start()
        await self.http_ui.start()
        self.events.service_ready()
        self.events_ui.service_ready()

    async def stop(self) -> None:
        self.events.service_closed()
        self.events_ui.service_closed()
        await self.http.stop()
        await self.http_ui.stop()
        await self.events.stop()
        await self.events_ui.stop()

    def cleanup(self) -> None:
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)


async def check_routes() -> None:
    section("(b) routes RC sur socket Unix (37 routes, hôte dry-run)")
    harness = Harness()
    await harness.start()
    service = harness.service
    client = IpcClient(harness.ipc)
    await client.connect()

    check(len(RC_ROUTES) == 35 and len(RCUI_ROUTES) == 2,
          "tables de routes : 35 RC + 2 rcui", f"{len(RC_ROUTES)}/{len(RCUI_ROUTES)}")
    handler_names = {name[len("route_"):] for name in dir(RcRoutes)
                     if name.startswith("route_")}
    check(set(RC_ROUTES) <= handler_names,
          "chaque route déclarée a un handler", str(sorted(set(RC_ROUTES) - handler_names)))
    handler_ui = {name[len("route_"):] for name in dir(RcUiRoutes)
                  if name.startswith("route_")}
    check(set(RCUI_ROUTES) <= handler_ui, "routes rcui couvertes")

    status, reply = await client.request("/ping?scope=5&params=")
    check(status == 200 and reply["status"] == 200 and reply["data"]["service"] == "rc-service",
          "/ping -> 200", json.dumps(reply))

    status, reply = await client.request(
        "/init?scope=5&params=" + params_of({"user_path": "/home/test"}))
    check(status == 200 and service.state["initialized"] is True
          and service.state["user_path"] == "/home/test",
          "/init {user_path} -> 200", json.dumps(reply))

    status, reply = await client.request("/get_system_version?scope=5&params=")
    check(status == 200 and isinstance(reply["data"], str) and len(reply["data"]) > 0,
          "/get_system_version -> data = chaîne version", repr(reply["data"])[:60])

    status, reply = await client.request("/get_screen_capture_permission?scope=5&params=")
    check(status == 200 and reply["data"] in ("true", "false"),
          "/get_screen_capture_permission -> data chaîne \"true\"|\"false\"",
          repr(reply["data"]))

    status, reply = await client.request("/apply_auxiliary_permission?scope=5&params=")
    check(status == 200 and reply["data"] == "true",
          "/apply_auxiliary_permission -> data == \"true\" (test UI strict)", repr(reply["data"]))

    status, reply = await client.request("/get_auxiliary_permission?scope=5&params=")
    check(status == 200 and isinstance(reply["data"], dict)
          and "microphone" in reply["data"] and reply["data"]["full_disk_access"] is True,
          "/get_auxiliary_permission -> data dict truthy", json.dumps(reply["data"]))

    status, reply = await client.request("/lock_screen?scope=5&params=")
    check(status == 200 and ["loginctl", "lock-session"] in harness.host.commands,
          "/lock_screen -> loginctl lock-session (dry-run)", str(harness.host.commands[-1:]))

    status, reply = await client.request("/unlock_screen?scope=5&params=")
    check(status == 200 and ["loginctl", "unlock-session"] in harness.host.commands,
          "/unlock_screen -> loginctl unlock-session")

    status, reply = await client.request("/query_lock_status?scope=5&params=")
    check(status == 200 and reply["data"].get("locked") is False,
          "/query_lock_status -> {locked:false}", json.dumps(reply["data"]))

    status, reply = await client.request(
        "/prevent_sleep_event?scope=5&params=" + params_scope5({"prevent_flag": True}))
    check(status == 200 and reply["data"].get("ok") is True
          and service.state["prevent_sleep"] is True
          and any("systemd-inhibit" in " ".join(cmd) for cmd in harness.host.commands),
          "/prevent_sleep_event {prevent_flag:true} -> systemd-inhibit (dry-run)",
          str(harness.host.commands[-1:]))
    status, reply = await client.request(
        "/prevent_sleep_event?scope=5&params=" + params_scope5({"prevent_flag": False}))
    check(status == 200 and service.state["prevent_sleep"] is False,
          "/prevent_sleep_event {prevent_flag:false} -> inhibition relâchée")

    status, reply = await client.request(
        "/client_set_mute?scope=5&params=" + params_scope5({"set_mute": True}))
    check(status == 200 and ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1"]
          in harness.host.commands and service.state["muted"] is True,
          "/client_set_mute {set_mute:true} -> wpctl set-mute 1", str(harness.host.commands[-1:]))

    status, reply = await client.request(
        "/set_audio?scope=5&params=" + params_scope5({"id": "404"}))
    check(status == 200 and service.state["audio_id"] == "404",
          "/set_audio {id:'404'} -> 200 + state", json.dumps(reply["data"]))

    status, reply = await client.request(
        "/set_audio_by_type?scope=5&params=" + params_scope5(
            {"device_type": "bltn", "type_uid": "BuiltInSpeakerDevice"}))
    check(status == 200 and service.state["audio_type"]["type_uid"] == "BuiltInSpeakerDevice",
          "/set_audio_by_type {bltn/BuiltInSpeakerDevice} -> 200")

    # --- historique : start/stop RC ------------------------------------------
    status, reply = await client.request(
        "/rc_and_rf_event?scope=5&params=" + params_scope5({
            "event_num": 1, "device_id": "dev-rc-1", "device_name": "Phone RC",
            "connect_method": "8", "message_id": "m-start"}))
    check(status == 200 and reply["data"]["state"] == "started"
          and service.session is not None,
          "/rc_and_rf_event event_num=1 (début) -> state started", json.dumps(reply["data"]))
    status, reply = await client.request(
        "/rc_and_rf_event?scope=5&params=" + params_scope5(
            {"event_num": 6, "message_id": "m-stop"}))
    check(status == 200 and reply["data"]["state"] == "stopped"
          and len(service.history) == 1 and service.session is None,
          "/rc_and_rf_event event_num=6 (fin) -> historique 1 entrée",
          json.dumps(service.history[-1] if service.history else {}))
    record = service.history[0] if service.history else {}
    check(record.get("device_id") == "dev-rc-1" and record.get("device_name") == "Phone RC"
          and isinstance(record.get("start_time"), int)
          and isinstance(record.get("end_time"), int),
          "historique : champs snake_case device_id/device_name/start_time/end_time")

    status, reply = await client.request("/get_history_list?scope=5&params=")
    parsed = json.loads(reply["data"]) if isinstance(reply.get("data"), str) else None
    check(status == 200 and isinstance(parsed, list) and len(parsed) == 1,
          "/get_history_list -> data = chaîne JSON d'une liste (JSON.parse côté UI)",
          str(reply["data"])[:80])

    status, reply = await client.request(
        "/update_history_device_name?scope=5&params=" + params_scope5(
            {"device_id": "dev-rc-1", "device_name": "Phone Renommé"}))
    check(status == 200 and service.history[0]["device_name"] == "Phone Renommé",
          "/update_history_device_name -> nom mis à jour")

    status, reply = await client.request(
        "/delete_history_list?scope=5&params=" + params_of({"device_id": "dev-rc-1"}))
    remaining = json.loads(reply["data"]) if isinstance(reply.get("data"), str) else None
    check(status == 200 and remaining == [] and not json.loads(
        harness.history_path.read_text()),
        "/delete_history_list {device_id} -> data JSON [] + fichier vidé", str(reply["data"]))

    # --- transferts de fichiers ---------------------------------------------
    file_path = str(harness.tmp / "sample file.txt")
    Path(file_path).write_text("hello", encoding="utf-8")
    encoded = urllib.parse.quote(file_path, safe="~()*!.'")
    status, reply = await client.request(
        "/send_file?scope=5&params=" + params_of({"filepath": encoded, "resume": True}))
    data = reply.get("data") or {}
    check(status == 200 and data.get("accepted") is True
          and data.get("file_path") == file_path and data.get("resume") is True
          and data.get("exists") is True and data.get("task_id"),
          "/send_file {filepath encodé, resume} -> tâche en file, chemin décodé",
          json.dumps(data))
    check(harness.queue_path.is_file()
          and len(json.loads(harness.queue_path.read_text())) == 1,
          "file d'attente persistée (rc-file-queue.json)")

    status, reply = await client.request(
        "/retry_send_file?scope=5&params=" + params_of({
            "filepath": encoded, "resume": True, "isRetry": True,
            "retryTimestamp": 1700000000}))
    check(status == 200 and (reply.get("data") or {}).get("retry") is True,
          "/retry_send_file -> tâche dédupliquée marquée retry (pas d'API_NOT_FOUND)",
          json.dumps(reply.get("data"))[:120])

    status, reply = await client.request("/get_file_task_info?scope=5&params="
                                         + urllib.parse.quote("{}", safe=""))
    active = reply.get("active_task") or {}
    check(status == 200 and active.get("status") not in ("error", "")
          and active.get("task_id"),
          "/get_file_task_info -> active_task à la racine (non error)", json.dumps(active))

    status, reply = await client.request("/check_file_task_status?scope=5&params="
                                         + urllib.parse.quote("{}", safe=""))
    check(status == 200 and reply["status"] == 200 and "inactive" != reply.get("status")
          and reply["data"].get("state") == "active",
          "/check_file_task_status -> status 200 (jamais 'inactive' pendant une tâche)",
          json.dumps(reply))

    status, reply = await client.request("/ping_file_task?scope=5&params="
                                         + urllib.parse.quote("{}", safe=""))
    check(status == 200 and "error" not in reply and reply["data"].get("alive") is True,
          "/ping_file_task -> sans champ error (sonde UI)", json.dumps(reply))

    status, reply = await client.request("/cancel_file_task?scope=5&params="
                                         + urllib.parse.quote("{}", safe=""))
    check(status == 200 and reply["data"].get("cancelled") == 1
          and all(t["status"] == "cancelled" for t in service.tasks),
          "/cancel_file_task -> 1 tâche annulée", json.dumps(reply["data"]))

    status, reply = await client.request("/get_file_task_info?scope=5&params="
                                         + urllib.parse.quote("{}", safe=""))
    check(status == 200 and reply["active_task"].get("status") == "idle",
          "/get_file_task_info sans tâche active -> idle")

    # --- data_trans_session ---------------------------------------------------
    battery = {"data_string": json.dumps({
        "dateTransEvent": "3002", "dateTransType": "battery",
        "dateTransMsgBody": {"batteryLevel": 80, "batteryCharging": 1}},
        separators=(",", ":"))}
    status, reply = await client.request(
        "/data_trans_session?scope=5&params=" + params_of(battery))
    check(status == 200 and reply["data"].get("event") == "3002"
          and service.last_data_trans.get("type") == "battery"
          and service.last_data_trans["body"].get("batteryLevel") == 80,
          "/data_trans_session (batterie 3002) décodée et mémorisée",
          json.dumps(service.last_data_trans))

    system_version = {"data_string": json.dumps({
        "dateTransEvent": "3002", "dateTransType": "systemVersion",
        "dateTransMsgBody": {"version": "Linux"}}, separators=(",", ":"))}
    status, reply = await client.request(
        "/data_trans_session_encode?scope=5&params=" + params_of(system_version))
    check(status == 200 and service.last_data_trans.get("type") == "systemVersion",
          "/data_trans_session_encode (scope=5) -> 200")

    # --- état, privacité, divers ---------------------------------------------
    status, reply = await client.request(
        "/set_privacy_screen?scope=5&params=" + params_of({"status": True}))
    check(status == 200 and service.state["privacy_status"] is True,
          "/set_privacy_screen {status:true} -> 200 + state", json.dumps(reply["data"]))

    status, reply = await client.request("/get_remote_control_active_state?scope=5&params=")
    check(status == 200 and reply["data"].get("active") is False,
          "/get_remote_control_active_state -> {active:false}")

    status, reply = await client.request(
        "/set_file_path?scope=1&params=" + params_of({"p_opt_val": "/tmp/rc-files"}))
    check(status == 200 and service.state["file_path"] == "/tmp/rc-files",
          "/set_file_path {p_opt_val} (appelé par le renderer sur rc) -> 200",
          json.dumps(reply["data"]))

    for route, payload in (("/clear_state", {"device_id": "d", "message_id": "m"}),
                           ("/silent_clear_state", {"device_id": "d", "message_id": "m"}),
                           ("/restart_session_opt", {"device_id": "d"}),
                           ("/accept_oppo_addr_session", {"device_id": "d"}),
                           ("/UPDATE_DEVICE", {"device_id": "d"}),
                           ("/WS_STATE", {"state": "local"}),
                           ("/CONTROL_STATE", {"state": 0})):
        status, reply = await client.request(
            f"{route}?scope=5&params=" + params_scope5(payload))
        check(status == 200 and reply.get("status") == 200,
              f"{route} -> 200 typé", json.dumps(reply)[:90])

    status, reply = await client.request(
        "/start_mirror?scope=5&params=" + params_of({}))
    check(status == 404 and reply.get("status") == 404,
          "route inconnue -> HTTP 404 + corps status 404", json.dumps(reply))
    status, reply = await client.request("/ping", method="POST",
                                         body=b'{"x":1}')
    check(status == 200, "POST avec corps JSON accepté sur route RC")

    # --- rcui -----------------------------------------------------------------
    section("(b) socket rcui : /set_privacy_screen_user")
    ui_client = IpcClient(harness.ipc_ui)
    await ui_client.connect()
    status, reply = await ui_client.request(
        "/set_privacy_screen_user?scope=5&params=" + params_of({"status": False}))
    check(status == 200 and service.state["privacy_user_status"] is False,
          "/set_privacy_screen_user {status:false} -> 200 + state")
    status, reply = await ui_client.request("/set_privacy_screen?scope=5&params=")
    check(status == 404, "/set_privacy_screen absent du socket rcui -> 404")
    ui_client.close()

    # --- événements -----------------------------------------------------------
    section("(c) événements rc/rcui : bind_service rejoué + événements nommés")
    subscriber = EventSubscriber(harness.events_path)
    await subscriber.connect()
    name, message = await subscriber.next_event()
    check(name == "bind_service" and isinstance(message, str)
          and json.loads(message) == {"status": READY_STATUS},
          "bind_service rc_service_connected rejoué (msg = chaîne JSON)",
          repr(message))

    subscriber_ui = EventSubscriber(harness.events_ui_path)
    await subscriber_ui.connect()
    name, message = await subscriber_ui.next_event()
    check(name == "bind_service" and json.loads(message) == {"status": READY_STATUS},
          "bind_service rejoué aussi sur /tmp/dsprcui-event", repr(message))

    harness.events_ui.emit("privacy_screen_callback",
                           {"event": "OnRCQuitePrivacyScreen"})
    name, message = await subscriber_ui.next_event()
    check(name == "privacy_screen_callback"
          and json.loads(message) == {"event": "OnRCQuitePrivacyScreen"},
          "privacy_screen_callback émis avec msg JSON en chaîne", message)

    harness.events.emit("remote_control_callback", {"event": "OnRCStateChange"})
    name, message = await subscriber.next_event()
    check(name == "remote_control_callback"
          and json.loads(message)["event"] == "OnRCStateChange",
          "remote_control_callback émis sur le flux rc", message)

    # --- hôte : commandes exactes --------------------------------------------
    section("(d) hôte : commandes déléguées en dry-run, aucune exécution réelle")
    check(harness.host.system_version() == harness.host.system_version()
          and len(harness.host.system_version()) > 0,
          "system_version lit /etc/os-release", harness.host.system_version()[:60])
    recorded = [" ".join(cmd) for cmd in harness.host.commands]
    check(any(c.startswith("loginctl lock-session") for c in recorded)
          and any(c.startswith("systemd-inhibit") for c in recorded)
          and any(c.startswith("wpctl set-mute") for c in recorded)
          and any(c.startswith("pactl set-default-sink") for c in recorded),
          "commandes hôte enregistrées (loginctl, systemd-inhibit, wpctl, pactl)",
          str(len(recorded)))

    # --- shim neon-bridge : plus d'erreur d'abonnement ------------------------
    section("(c) shim neon-bridge : subscribeRc/subscribeRcUi sur les sockets rc")
    node = shutil.which("node")
    events_js = ROOT.parents[1] / "harness" / "shims" / "neon-bridge" / "events.js"
    if node and events_js.is_file():
        script = r'''
const { EventHub } = require(process.env.EVENTS_JS);
const hub = new EventHub();
const got = [];
function done() {
  if (got.length >= 2) { console.log(JSON.stringify(got)); hub.closeAll(); process.exit(0); }
}
hub.subscribe('rc', 'bind_service', (v) => { got.push(['rc', v]); done(); });
hub.subscribe('rcui', 'bind_service', (v) => { got.push(['rcui', v]); done(); });
setTimeout(() => { console.error('timeout ' + JSON.stringify(got)); process.exit(2); }, 5000);
'''
        node_env = dict(os.environ)
        node_env.update({
            "EVENTS_JS": str(events_js),
            "RC_EVENT_SOCKET": harness.events_path,
            "RCUI_EVENT_SOCKET": harness.events_ui_path,
        })
        proc = await asyncio.to_thread(
            lambda: subprocess.run([node, "-e", script], env=node_env,
                                   capture_output=True, text=True, timeout=15))
        received = []
        try:
            received = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.stdout.strip() else []
        except ValueError:
            received = []
        check(proc.returncode == 0 and len(received) == 2
              and all(json.loads(value) == {"status": READY_STATUS}
                      for _, value in received),
              "events.js : subscribeRc/subscribeRcUi reçoivent bind_service",
              proc.stdout.strip()[:100] + " " + proc.stderr.strip()[:100])
        check("ENOENT" not in proc.stderr and "retrying" not in proc.stderr,
              "events.js : aucune erreur de connexion (sockets rc/rcui présents)",
              proc.stderr.strip()[:120])
    else:
        check(True, "shim neon-bridge : node/events.js absent, vérification ignorée")

    subscriber.close()
    subscriber_ui.close()
    client.close()
    await harness.stop()
    subscriber2 = EventSubscriber(harness.events_path)
    # socket événements supprimé après arrêt
    check(not os.path.exists(harness.events_path) and not os.path.exists(harness.ipc)
          and not os.path.exists(harness.ipc_ui),
          "sockets supprimées à l'arrêt")
    harness.cleanup()


async def check_subprocess() -> None:
    section("(e) sous-processus `python3 -m main` : démarrage, /ping, SIGTERM")
    tmp = Path(tempfile.mkdtemp(prefix="rc-subproc-"))
    env = dict(os.environ)
    env.update({
        "RC_IPC_SOCKET": str(tmp / "rc-ipc.sock"),
        "RCUI_IPC_SOCKET": str(tmp / "rcui-ipc.sock"),
        "RC_EVENT_SOCKET": str(tmp / "rc-event.sock"),
        "RCUI_EVENT_SOCKET": str(tmp / "rcui-event.sock"),
        "RC_HISTORY_PATH": str(tmp / "history.json"),
        "RC_FILE_QUEUE_PATH": str(tmp / "queue.json"),
        "RC_DRY_RUN": "1",
        "RC_LOG_LEVEL": "INFO",
    })
    log_path = tmp / "rc-service.log"
    with open(log_path, "wb") as log_handle:
        child = subprocess.Popen([sys.executable, "-m", "main"], cwd=str(ROOT), env=env,
                                 stdout=log_handle, stderr=subprocess.STDOUT)
    ipc = env["RC_IPC_SOCKET"]
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not Path(ipc).exists():
        await asyncio.sleep(0.05)
    check(Path(ipc).exists() and Path(env["RCUI_IPC_SOCKET"]).exists()
          and Path(env["RC_EVENT_SOCKET"]).exists()
          and Path(env["RCUI_EVENT_SOCKET"]).exists(),
          "les 4 sockets (IPC rc/rcui + événements) sont créés")

    events = EventSubscriber(env["RC_EVENT_SOCKET"])
    await events.connect()
    name, message = await events.next_event(timeout=5)
    check(name == "bind_service" and json.loads(message)["status"] == READY_STATUS,
          "bind_service rc_service_connected au démarrage du sous-processus", message)

    client = IpcClient(ipc)
    await client.connect()
    status, reply = await client.request("/ping?scope=5&params=")
    check(status == 200 and reply["status"] == 200, "/ping sur le sous-processus -> 200")
    status, reply = await client.request(
        "/get_system_version?scope=5&params=")
    check(status == 200 and isinstance(reply.get("data"), str) and reply["data"],
          "/get_system_version sur le sous-processus -> chaîne non vide",
          repr(reply.get("data"))[:60])
    client.close()
    events.close()

    child.send_signal(signal.SIGTERM)
    try:
        code = child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        child.kill()
        code = child.wait()
    log_text = log_path.read_text(errors="replace")
    check(code == 0, "arrêt propre sur SIGTERM (code 0)", f"code={code}")
    check("Traceback" not in log_text, "aucune trace d'exception dans le journal",
          f"{len(log_text.splitlines())} lignes")
    check(not Path(ipc).exists() and not Path(env["RC_EVENT_SOCKET"]).exists(),
          "sockets nettoyées après SIGTERM")
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    check_helpers()
    check_defaults()
    asyncio.run(check_routes())
    asyncio.run(check_subprocess())
    return report()


if __name__ == "__main__":
    sys.exit(main())
