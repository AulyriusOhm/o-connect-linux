"""Point d'entrée de dsp-service — équivalent Linux de `daemon/devicespace.exe` +
`datatrans.dll` (volet IPC/databus/device, CONTRATS-DSP §2).

Le service expose :
  - HTTP/1.1 sur socket Unix `/tmp/oplus-dsp-ipc` (surface officielle 16.0.33, §2.1) ;
  - le flux d'événements `/tmp/oplus-dsp-event` (§2.2) ;
  - un databus local (create_publisher/create_subscribe/publish_message) relayé au
    moteur `engine.DspEngine` (§2.4) et aux abonnés locaux (`databus_callback`) ;
  - le modèle device local/distant alimenté par les callbacks `on_event` du moteur.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import signal
import subprocess
import sys
import threading
from typing import Any, Callable, Optional

import config
import usb as usb_mod
from databus import (DBS_STATUS_OK, TOPIC_MAC, TOPIC_PC, DataBus,
                     normalize_remote_message)
from device import DeviceModel, peer_event_body
from ipc.events import EventBus
from ipc.http_server import HttpError, UnixHttpServer
from ipc.routes import DspRoutes

LOG = logging.getLogger("dsp")

DATABUS_REPLAY_TOPIC = TOPIC_MAC
DATABUS_REPLAY_KEYS = ("switchStatus",)


class LocalEngine:
    """Moteur de repli quand `engine/` (T2) n'est pas encore présent.

    Contrat `DspEngine` de CONTRATS-DSP §2.4, sans aucun protocole téléphone : le
    service reste utilisable localement (IPC, databus local, /ping).
    """

    def __init__(self, *, device_id: str, device_name: str, device_type: int,
                 local_ip: str, identity_path: str,
                 log: Callable[[str], None],
                 on_event: Callable[[str, dict], None]) -> None:
        self.device_id = device_id
        self.device_name = device_name
        self.device_type = device_type
        self.local_ip = local_ip
        self.identity_path = identity_path
        self.log = log
        self.on_event = on_event
        self._local = {
            "deviceId": device_id,
            "deviceName": device_name,
            "deviceType": device_type,
            "ip": local_ip,
            "isSameAccount": False,
            "abilityInfo": {"Resolution": "", "PhoneModel": ""},
            "online": True,
            "connected": True,
        }

    async def start(self) -> None:
        self.log("LocalEngine : aucun moteur de protocole (engine/ absent)")

    async def stop(self) -> None:
        pass

    async def publish(self, topic: str, payload: dict | str,
                      device_id: str | None = None) -> int:
        self.log(f"LocalEngine.publish topic={topic!r} : aucun téléphone connecté")
        return 0

    def local_device(self) -> dict:
        return dict(self._local)

    def remote_devices(self) -> list[dict]:
        return []


class DspService:
    """Socle : databus local, modèle device, processus enfants, endpoints dspipc."""

    def __init__(self, *, events: EventBus, engine: Any = None,
                 log: Optional[Callable[[str], None]] = None,
                 settings: Any = config) -> None:
        self.events = events
        self.engine = engine
        self.log = log or LOG.info
        self.settings = settings
        self.databus = DataBus(self._emit_databus, log=self.log)
        self.devices = DeviceModel(settings.local_device(), log=self.log)
        self._children: dict[int, subprocess.Popen] = {}
        self._children_lock = threading.Lock()
        self._stopping = False
        self.initialized = False
        self.init_user_path = ""
        self.log_level_mode = ""
        self.logging_enabled = True
        self.file_paths: dict = {}
        self.auto_upload: dict = {}
        self.statistics_enabled = True
        self.statistics_events = 0
        self.statistics_last: dict = {}
        self.file_transfer = False
        self.websocket_status: Any = None
        self.device_status: dict[str, Any] = {}
        self.connections: list[dict] = []
        self.noop_calls: list[tuple[str, Any]] = []
        self.senseless_discovery = False
        self.senseless_toggle = 0
        self.discovery_interval = 0
        self.statistics_raw_events = 0
        self.statistics_raw_last: Any = {}
        self.file_transfer_events: list[dict] = []

    # --- cycle de vie -----------------------------------------------------
    async def start(self) -> None:
        if self.engine is None:
            self.engine = create_engine(self)
        result = self.engine.start()
        if inspect.isawaitable(result):
            await result
        self._refresh_local_from_engine()
        try:
            remotes = self.engine.remote_devices()
        except Exception as exc:                              # noqa: BLE001
            self.log(f"remote_devices en échec: {exc!r}")
            remotes = []
        for device in remotes or []:
            if isinstance(device, dict):
                self.devices.upsert(device, online=True)
        self.events.bind_service("service_connected", replay_key="bind_connected")
        self.events.bind_service("transport_enable", replay_key="bind_transport")
        self.log(f"dsp-service : moteur démarré, {len(remotes or [])} device(s) distant(s)")

    async def stop(self) -> None:
        self._stopping = True
        self.events.bind_service("service_disconnected")
        if self.engine is not None:
            try:
                result = self.engine.stop()
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:                          # noqa: BLE001
                self.log(f"engine.stop en échec: {exc!r}")
        with self._children_lock:
            procs = list(self._children.values())
        for proc in procs:
            if proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass
        self.log("dsp-service arrêté")

    # --- device -----------------------------------------------------------
    def _local_defaults(self) -> dict:
        return self.settings.local_device()

    def _refresh_local_from_engine(self) -> None:
        if self.engine is None:
            return
        try:
            local = self.engine.local_device()
        except Exception as exc:                              # noqa: BLE001
            self.log(f"local_device en échec: {exc!r}")
            return
        if isinstance(local, dict) and local:
            self.devices.set_local(local)

    def local_device_data(self) -> str:
        self._refresh_local_from_engine()
        device = self.devices.local_device()
        device.update({
            "client_device_id": device.get("deviceId", ""),
            "local_device_id": device.get("deviceId", ""),
            "local_module_id": self.settings.DEVICE_MODEL,
            "local_device_name": device.get("deviceName", ""),
        })
        return json.dumps(device, separators=(",", ":"))

    def _desktop_device(self) -> dict:
        peers = [d for d in self.devices.remote_devices() if d.get("connected")]
        if len(peers) != 1:
            return {} if peers else self.devices.connected_device() or {}
        device = peers[0]
        ready = getattr(self.engine, "desktop_files_ready", None)
        device["desktop_files"] = bool(
            device.get("online") and device.get("desktop_session") and ready
            and ready(device["device_id"], device.get("lan_ip", "")))
        return device

    def remote_device_data(self) -> str:
        return json.dumps(self._desktop_device(), separators=(",", ":"))

    # --- callbacks moteur (CONTRATS-DSP §2.4) -----------------------------
    def handle_engine_event(self, event: str, body: Optional[dict] = None) -> None:
        name = str(event or "")
        body = body if isinstance(body, dict) else {"value": body}
        try:
            if name == "databus":
                topic = str(body.get("topic") or "")
                device_id = str(body.get("device_id") or "")
                msg = body.get("msg")
                if not isinstance(msg, str):
                    msg = (json.dumps(msg, separators=(",", ":"))
                           if msg is not None else "")
                msg = normalize_remote_message(msg)
                self.databus.on_remote_databus(topic, msg, device_id)
                self._remember_databus_state(topic, msg, device_id)
            elif name == "agent_found":
                device = self.devices.upsert(body, online=True)
                device_id = str(device.get("deviceId") or "")
                self.events.agent_found(
                    device, replay_key=f"agent:{device_id}" if device_id else None)
            elif name == "agent_lost":
                device_id = str(body.get("deviceId") or body.get("device_id")
                                or body.get("id") or "")
                device = self.devices.mark_lost(device_id)
                if device_id:
                    self.events.forget(f"switch:{device_id}")
                self.events.agent_lost(device)
            elif name == "peer_info":
                device = self.devices.update_peer(body)
                self.events.peer_device_info(peer_event_body(device))
            elif name == "filetransfer":
                self.file_transfer_events.append(dict(body))
                if len(self.file_transfer_events) > 64:
                    del self.file_transfer_events[:-64]
                self.events.synergy_file_transfer_callback(body)
                self.log(f"file_transfer {body.get('direction')} "
                         f"cmd={body.get('cmd')} {body.get('cmd_name')} "
                         f"files={len(body.get('files') or [])}")
            elif name == "connect":
                event_name = str(body.get("event") or "")
                data = body.get("data") if isinstance(body.get("data"), dict) else {}
                if event_name == "onConnected":
                    self._remember_connected_device(data)
                elif event_name == "onDisconnected":
                    device_id = str(data.get("device_id") or "")
                    if device_id:
                        self.devices.mark_lost(device_id)
                        self.events.forget(f"switch:{device_id}")
                self.events.connect_callback(event_name, data)
                self.log(f"connect_callback {event_name} "
                         f"device={data.get('device_id')} addr={data.get('device_address')}")
            elif name == "input":
                self.events.input_service(body)
                self.log(f"input_service {body.get('msg_cmd')!r} "
                         f"device={body.get('device_id')}")
            elif name == "kms":
                self.events.log_broadcast({"event": "kms", "data": body})
            else:
                self.log(f"on_event moteur inconnu: {name!r} {body!r}")
        except Exception as exc:                              # noqa: BLE001
            self.log(f"on_event({name!r}) en échec: {exc!r}")

    def _remember_databus_state(self, topic: str, msg: str, device_id: str) -> None:
        """Mémorise le dernier `switchStatus` par device pour les abonnés tardifs."""
        if topic not in (DATABUS_REPLAY_TOPIC, TOPIC_PC):
            return
        try:
            parsed = json.loads(msg) if isinstance(msg, str) else msg
        except (TypeError, ValueError):
            return
        if not isinstance(parsed, dict) or parsed.get("key") not in DATABUS_REPLAY_KEYS:
            return
        self.events.databus_callback({
            "event": "on_topic_received",
            "app_id": self.databus.subscriber_app_id(DATABUS_REPLAY_TOPIC),
            "topic_name": DATABUS_REPLAY_TOPIC,
            "topic_tag": 0,
            "topic_message": msg,
        }, replay_key=f"switch:{device_id or topic}")

    def _remember_connected_device(self, data: dict) -> None:
        device_id = str(data.get("device_id") or "").strip()
        if not device_id:
            return
        address = str(data.get("device_address") or data.get("lan_ip") or "")
        self.devices.upsert({
            "deviceId": device_id,
            "deviceName": str(data.get("device_name") or ""),
            "deviceType": int(data.get("device_type") or 8),
            "ip": address,
            "deviceIp": address,
            "device_address": address,
            "lan_ip": str(data.get("lan_ip") or address),
            "isSameAccount": bool(data.get("is_same_account", False)),
            "connect_type": data.get("connect_type"),
            "usb_serial": data.get("usb_serial"),
            "desktop_session": data.get("desktop_session"),
        }, online=True, connected=True)

    async def _engine_call(self, method: str, *args, **kwargs):
        if self.engine is None:
            return None
        func = getattr(self.engine, method, None)
        if func is None:
            return None
        try:
            result = func(*args, **kwargs)
            if inspect.isawaitable(result):
                result = await result
            return result
        except Exception as exc:                              # noqa: BLE001
            self.log(f"engine.{method} en échec: {exc!r}")
            return None

    def _emit_databus(self, inner: dict) -> None:
        self.events.databus_callback(inner)

    def _signal_databus_ready(self) -> None:
        status = {"event": "on_dbs_status_result", "dbs_status": DBS_STATUS_OK}
        self.events.databus_callback(status, replay_key="dbs_status")
        enable = {"event": "databus_callback_enable"}
        self.events.databus_callback(enable, replay_key="dbs_enable")

    # --- endpoints --------------------------------------------------------
    def init(self, params: dict) -> dict:
        self.initialized = True
        self.init_user_path = str(params.get("user_path") or "")
        self.log(f"/init user_path={self.init_user_path!r}")
        self._signal_databus_ready()
        return {}

    def ping_data(self) -> str:
        payload = {"pid": os.getpid(), "versioncode": self.settings.VERSIONCODE}
        return json.dumps(payload, separators=(",", ":"))

    def register_app(self, params: dict) -> dict:
        app_id = self.databus.register_app(str(params.get("app_name") or ""))
        self.databus.notify_register_app(app_id)
        return {"app_id": app_id}

    def _topic_args(self, params: dict) -> tuple[int, str, int]:
        app_id = params.get("app_id")
        if app_id is None:
            raise HttpError(400, "app_id manquant")
        try:
            app_id = int(app_id)
        except (TypeError, ValueError):
            raise HttpError(400, f"app_id invalide: {app_id!r}") from None
        topic_name = params.get("topic_name")
        if not isinstance(topic_name, str) or not topic_name:
            raise HttpError(400, "topic_name manquant")
        topic_tag = params.get("topic_tag", 0)
        try:
            topic_tag = int(topic_tag or 0)
        except (TypeError, ValueError):
            raise HttpError(400, f"topic_tag invalide: {topic_tag!r}") from None
        return app_id, topic_name, topic_tag

    def create_publisher(self, params: dict) -> dict:
        app_id, topic_name, topic_tag = self._topic_args(params)
        self.databus.create_publisher(app_id, topic_name, topic_tag)
        return {}

    def create_subscribe(self, params: dict) -> dict:
        app_id, topic_name, topic_tag = self._topic_args(params)
        self.databus.create_subscribe(app_id, topic_name, topic_tag)
        return {}

    def _publish_args(self, params: dict) -> tuple[int, int, str, str]:
        app_id = params.get("app_id", 0)
        try:
            app_id = int(app_id or 0)
        except (TypeError, ValueError):
            raise HttpError(400, f"app_id invalide: {app_id!r}") from None
        topic_name = params.get("topic_name")
        if not isinstance(topic_name, str) or not topic_name:
            raise HttpError(400, "topic_name manquant")
        topic_tag = params.get("topic_tag", 0)
        try:
            topic_tag = int(topic_tag or 0)
        except (TypeError, ValueError):
            raise HttpError(400, f"topic_tag invalide: {topic_tag!r}") from None
        if "msg" not in params:
            raise HttpError(400, "msg manquant")
        msg = params.get("msg")
        if not isinstance(msg, str):
            msg = json.dumps(msg, separators=(",", ":"))
        return app_id, topic_tag, topic_name, msg

    async def publish_message(self, params: dict) -> dict:
        _, topic_tag, topic_name, msg = self._publish_args(params)
        return await self._publish(topic_name, topic_tag, msg)

    async def publish_message_to_device(self, params: dict) -> dict:
        _, topic_tag, topic_name, msg = self._publish_args(params)
        device_ids = params.get("device_ids")
        if not isinstance(device_ids, list) or not device_ids:
            raise HttpError(400, "device_ids doit être une liste non vide")
        return await self._publish(topic_name, topic_tag, msg,
                                   [str(value) for value in device_ids])

    async def _publish(self, topic_name: str, topic_tag: int, msg: str,
                       device_ids: Optional[list[str]] = None) -> dict:
        subscribers = self.databus.deliver_local(topic_name, topic_tag, msg)
        self.databus.published += 1
        payload = _payload_of(msg)
        recipients = 0
        if device_ids is None:
            recipients += await self._engine_publish(topic_name, payload, None)
        else:
            for device_id in device_ids:
                recipients += await self._engine_publish(topic_name, payload, device_id)
        targets = "tous" if device_ids is None else ",".join(device_ids)
        self.log(f"publish_message topic={topic_name} tag={topic_tag} -> {targets} "
                 f"({recipients} destinataire(s), {subscribers} abonné(s) local(aux))")
        return {"recipients": recipients, "subscribers": subscribers}

    async def _engine_publish(self, topic: str, payload: dict | str,
                              device_id: Optional[str]) -> int:
        if self.engine is None:
            return 0
        try:
            result = self.engine.publish(topic, payload, device_id)
            if inspect.isawaitable(result):
                result = await result
            return int(result or 0)
        except Exception as exc:                              # noqa: BLE001
            self.log(f"engine.publish({topic!r}) en échec: {exc!r}")
            return 0

    def channel_local_ip_data(self, params: dict) -> str:
        info: dict[str, Any] = {"ip": self.settings.LOCAL_IP}
        device_id = str(params.get("deviceId") or "")
        if device_id:
            info["deviceId"] = device_id
        return json.dumps(info, separators=(",", ":"))

    def feature_enable_data(self, params: dict) -> str:
        ids = params.get("feature_id_list")
        if ids is None:
            ids = [1, 2]
        if not isinstance(ids, list):
            ids = [ids]
        features = []
        for raw in ids:
            try:
                feature_id = int(raw)
            except (TypeError, ValueError):
                continue
            features.append({"feature_id": feature_id,
                             "is_enable": self.settings.feature_enable(feature_id)})
        return json.dumps(features, separators=(",", ":"))

    def update_device_status(self, params: dict) -> dict:
        name = str(params.get("status_name") or "")
        if name:
            self.device_status[name] = params.get("state")
        self.log(f"/update_device_status {name}={params.get('state')!r}")
        return {}

    def cancel_all_connection(self, params: dict) -> dict:
        self.connections.append({"action": "cancel_all", **params})
        self.log(f"/cancel_all_connection connect_type={params.get('connect_type')!r}")
        return {}

    @staticmethod
    def _check_lan_consent(params: dict) -> None:
        # Le simple renvoi des données de l'événement par l'UI historique ne vaut pas décision.
        if os.environ.get("OC_LAN_REQUIRE_CONSENT") == "1":
            token = params.get("request_id")
            if params.get("lan_consent") is not True or not isinstance(token, str) or not token.strip():
                raise HttpError(403, "Décision LAN explicite et request_id requis")

    async def reject_connection(self, params: dict) -> dict:
        self._check_lan_consent(params)
        self.connections.append({"action": "reject", **params})
        self.log(f"/reject_connection device_id={params.get('device_id')!r} "
                 f"connect_type={params.get('connect_type')!r}")
        await self._engine_call("reject_connection", params)
        return {}

    async def request_connection(self, params: dict) -> dict:
        self.connections.append({"action": "request", **params})
        self.log(f"/request_connection device_id={params.get('device_id')!r} "
                 f"connect_type={params.get('connect_type')!r} "
                 f"address={params.get('device_address')!r}")
        await self._engine_call("request_connection", params)
        return {}

    async def stop_connection(self, params: dict) -> dict:
        device_id = str(params.get("device_id") or "")
        self.connections.append({"action": "stop", **params})
        self.log(f"/stop_connection device_id={device_id!r} "
                 f"connect_type={params.get('connect_type')!r} "
                 f"add_blacklist={params.get('add_blacklist')!r}")
        closed = await self._engine_call("disconnect", device_id or None)
        try:
            closed = int(closed or 0)
        except (TypeError, ValueError):
            closed = 0
        if closed == 0:
            self._emit_disconnected_fallback(device_id, params.get("connect_type"))
        return {}

    def _emit_disconnected_fallback(self, device_id: str,
                                    connect_type: Any = None) -> None:
        device = (self.devices.get(device_id) if device_id
                  else self.devices.connected_device())
        if device is None or not device.get("connected"):
            return
        address = str(device.get("device_address") or device.get("ip") or "")
        did = str(device.get("deviceId") or device_id)
        data = {
            "device_id": did,
            "device_name": str(device.get("deviceName") or ""),
            "device_type": int(device.get("deviceType") or 8),
            "device_address": address,
            "is_same_account": bool(device.get("isSameAccount", False)),
            "connect_type": int(device.get("connect_type") or connect_type or 8),
            "lan_ip": str(device.get("lan_ip") or address),
        }
        lost = self.devices.mark_lost(did)
        self.events.connect_callback("onDisconnected", data)
        self.events.agent_lost(lost)

    def cancel_connection(self, params: dict) -> dict:
        self.connections.append({"action": "cancel", **params})
        self.log(f"/cancel_connection device_id={params.get('device_id')!r} "
                 f"connect_type={params.get('connect_type')!r}")
        return {}

    async def accept_connection(self, params: dict) -> dict:
        self._check_lan_consent(params)
        self.connections.append({"action": "accept", **params})
        self.log(f"/accept_connection device_id={params.get('device_id')!r} "
                 f"connect_type={params.get('connect_type')!r}")
        await self._engine_call("accept_connection", params)
        return {}

    async def discovery_query(self, params: dict) -> dict:
        raw = params.get("is", params.get("time", 0))
        try:
            interval = int(raw)
        except (TypeError, ValueError):
            interval = 0
        self.discovery_interval = interval
        self.log(f"/discovery_query is={interval}")
        await self._engine_call("discovery_query", interval)
        return {}

    async def probe_devices(self, params) -> dict:
        if isinstance(params, dict):
            devices = params.get("devices")
            if not isinstance(devices, list):
                devices = [params]
        elif isinstance(params, list):
            devices = params
        else:
            devices = []
        self.log(f"/probe_devices {len(devices)} device(s)")
        await self._engine_call("probe_devices", devices)
        return {}

    async def enable_senseless_discovery(self, params: dict) -> dict:
        self.senseless_discovery = bool(params.get("enable", True))
        self.log(f"/enable_senseless_discovery enable={self.senseless_discovery}")
        await self._engine_call("enable_senseless_discovery", self.senseless_discovery)
        return {}

    async def update_senseless_toggle_status(self, params: dict) -> dict:
        raw = params.get("senseless_toggle", params.get("value", 0))
        try:
            value = 1 if int(raw) else 0
        except (TypeError, ValueError):
            value = 1 if raw else 0
        self.senseless_toggle = value
        self.log(f"/update_senseless_toggle_status senseless_toggle={value}")
        await self._engine_call("update_senseless_toggle_status", value)
        return {}

    def qr_info_data(self) -> str:
        self._refresh_local_from_engine()
        device = self.devices.local_device()
        device_id = str(device.get("deviceId") or "")
        device_name = str(device.get("deviceName") or "")
        ports = getattr(self.engine, "ports", {}) if self.engine is not None else {}
        scp_port = 10152
        if isinstance(ports, dict) and ports.get("scp"):
            scp_port = ports["scp"]
        info = {
            "cp": "linux",
            "device_id": device_id,
            "device_name": device_name,
            "device_type": 6,
            "ip": self.settings.LOCAL_IP,
            "lan_connect": {
                "ip": self.settings.LOCAL_IP,
                "port": scp_port,
                "model": device.get("local_module_id", ""),
                "device_id": device_id,
                "device_name": device_name,
                "device_type": 6,
                "connect_type": 8,
            },
        }
        self.log("/get_qr_info : paramètres locaux")
        return json.dumps(info, separators=(",", ":"))

    async def usb_device_list(self) -> str:
        devices = await usb_mod.list_usb_devices()
        self.log(f"/get_usb_device_list -> {len(devices)} device(s) adb")
        return json.dumps(devices, separators=(",", ":"))

    def check_local_network_permission(self) -> str:
        self.log("/check_local_network_permission granted=true (Linux)")
        return json.dumps({"granted": True}, separators=(",", ":"))

    def logout(self) -> dict:
        self.log("/logout (pas de compte cloud sous Linux)")
        return {}

    def login_and_get_user_info(self, params: dict) -> str:
        if params.get("access_token") or params.get("sso_id"):
            raise HttpError(501, "Liaison au compte OPPO non disponible sous Linux.")
        # L'interface classique interroge aussi cette route sans session.
        self.log("/login_and_get_user_info : aucun compte lié")
        return json.dumps("{}")

    def start_child_process(self, params: dict) -> int:
        path = params.get("path")
        name = str(params.get("name") or "")
        args = params.get("args") or []
        elevation = bool(params.get("require_elevation", False))
        if not isinstance(path, str) or not path:
            raise HttpError(400, "path manquant")
        if not isinstance(args, list):
            raise HttpError(400, "args doit être une liste")
        argv = [path] + [str(value) for value in args]
        try:
            proc = subprocess.Popen(argv)
        except OSError as exc:
            raise HttpError(500, f"spawn {name or path!r} impossible: {exc}") from None
        with self._children_lock:
            self._children[proc.pid] = proc
        self.log(f"/start_child_process name={name!r} pid={proc.pid} argv={argv} "
                 f"require_elevation={elevation}")
        threading.Thread(target=self._watch_child, args=(proc, name), daemon=True,
                         name=f"dsp-child-{proc.pid}").start()
        return proc.pid

    def _watch_child(self, proc: subprocess.Popen, name: str) -> None:
        status = proc.wait()
        with self._children_lock:
            self._children.pop(proc.pid, None)
        self.log(f"child_process {name!r} pid={proc.pid} terminé status={status}")
        if not self._stopping:
            self.events.child_process_exit(proc.pid, status)

    def kill_child_process(self, params: dict) -> dict:
        raw_pid = params.get("pid")
        try:
            pid = int(raw_pid)
        except (TypeError, ValueError):
            raise HttpError(400, f"pid invalide: {raw_pid!r}") from None
        with self._children_lock:
            proc = self._children.get(pid)
        if proc is None or proc.poll() is not None:
            self.log(f"/kill_child_process pid={pid} inconnu (déjà terminé ?)")
            return {"killed": False}
        try:
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.0)
        except OSError as exc:
            raise HttpError(500, f"kill {pid}: {exc}") from None
        self.log(f"/kill_child_process pid={pid} terminé")
        return {"killed": True}

    def set_log_mode(self, params: dict) -> dict:
        self.log_level_mode = str(params.get("mode") or "")
        self.log(f"/set_log_mode mode={self.log_level_mode!r}")
        return {}

    def set_file_path(self, params: dict) -> dict:
        self.file_paths.update(params)
        self.log(f"/set_file_path {json.dumps(params, separators=(',', ':'))[:200]}")
        return {}

    def auto_upload_log_feedback(self, params: dict) -> dict:
        self.auto_upload = dict(params)
        self.log(f"/auto_upload_log_feedback switch={params.get('switch')!r} "
                 f"devices={len(params.get('devices_list') or [])}")
        return {}

    def statistics_setting(self, params: dict) -> dict:
        self.statistics_enabled = bool(params.get("is_open", True))
        self.log(f"/statistics_setting is_open={self.statistics_enabled} "
                 f"region={params.get('region')!r}")
        return {}

    def statistics_record(self, params: dict) -> dict:
        self.statistics_events += 1
        self.statistics_last = dict(params)
        self.log(f"/statistics_record eventID={params.get('eventID')!r}")
        return {}

    def statistics_record_raw(self, params) -> dict:
        self.statistics_raw_events += 1
        self.statistics_raw_last = params
        event_id = params.get("eventID") if isinstance(params, dict) else None
        self.log(f"/statistics_record_raw eventID={event_id!r}")
        return {}

    def file_transfer_status(self, params: dict) -> dict:
        self.file_transfer = bool(params.get("is_file_transferring", False))
        self.log(f"/file_transfer_status is_file_transferring={self.file_transfer}")
        return {}

    @staticmethod
    def _ft_int(params: dict, key: str, *aliases: str) -> int:
        raw = next((params[a] for a in aliases if params.get(a) is not None),
                   params.get(key, 0))
        try:
            return int(raw or 0)
        except (TypeError, ValueError):
            raise HttpError(400, f"{key} invalide: {raw!r}") from None

    async def file_transfer_list(self, params: dict) -> dict:
        """`/file_transfer_list` : 1001 (point écran) → réponse 1002 (fichiers)."""
        func = getattr(self.engine, "request_file_list", None)
        if func is None:
            raise HttpError(501, "moteur sans file_transfer (canal B)")
        raw_timeout = params.get("timeout", 5.0)
        try:
            timeout = float(raw_timeout)
        except (TypeError, ValueError):
            raise HttpError(400, f"timeout invalide: {raw_timeout!r}") from None
        from engine.filetransfer import FileTransferError
        try:
            result = func(
                x=self._ft_int(params, "x", "point_x"),
                y=self._ft_int(params, "y", "point_y"),
                cast_width=self._ft_int(params, "cast_width", "castwidth"),
                cast_height=self._ft_int(params, "cast_height", "castheight"),
                file_type=str(params.get("file_type", params.get("fileType")) or ""),
                session_code=str(params.get("session_code",
                                            params.get("sessionCode")) or ""),
                left_num=self._ft_int(params, "left_num", "leftnum"),
                timeout=timeout)
            if inspect.isawaitable(result):
                result = await result
        except FileTransferError as exc:
            raise HttpError(502, str(exc)) from None
        return result if isinstance(result, dict) else {"result": result}

    def file_transfer_cancel(self, params: dict) -> dict:
        code = params.get("session_code")
        if not isinstance(code, str) or not code.strip():
            raise HttpError(400, "session_code non vide requis")
        return {"revoked": self.engine.revoke_downloads(code)}

    def file_transfer_send(self, params: dict) -> dict:
        """`/file_transfer_send` : push 2001 (`files`, ip/port du serveur fichier).

        `file_server_ip`/`file_server_port` omis (ou 0) : le moteur injecte
        l'IP/le port réels de son serveur HTTP de fichiers.
        """
        func = getattr(self.engine, "send_file_to_phone", None)
        if func is None:
            raise HttpError(501, "moteur sans file_transfer (canal B)")
        files = params.get("files")
        if isinstance(files, dict):
            files = [files]
        if not isinstance(files, list) or not files:
            raise HttpError(400, "files doit être une liste non vide")
        raw_ip = params.get("file_server_ip", params.get("fileServerIp"))
        ip = raw_ip.strip() if isinstance(raw_ip, str) else ""
        port = self._ft_int(params, "file_server_port", "fileServerPort")
        if port < 0:
            raise HttpError(400, f"file_server_port invalide: {port}")
        kwargs: dict[str, Any] = {
            "file_type": str(params.get("file_type", params.get("fileType")) or ""),
            "session_code": str(params.get("session_code",
                                          params.get("sessionCode")) or ""),
            "left_num": self._ft_int(params, "left_num", "leftnum"),
            "x": self._ft_int(params, "x", "point_x"),
            "y": self._ft_int(params, "y", "point_y"),
            "cast_width": self._ft_int(params, "cast_width", "castwidth"),
            "cast_height": self._ft_int(params, "cast_height", "castheight"),
            "reason": str(params.get("reason") or ""),
        }
        if "desktop_session" in params:
            device = self._desktop_device()
            if (not device.get("desktop_files") or not device.get("connected")
                    or device.get("desktop_session") != params["desktop_session"]):
                raise HttpError(409, "session de transfert indisponible")
            if (not kwargs["session_code"] or ip or port or len(files) != 1
                    or not isinstance(files[0], dict) or not files[0].get("path")):
                raise HttpError(400, "demande de transfert invalide")
            identity = params.get("desktop_identity")
            if (not isinstance(identity, list) or len(identity) != 3
                    or not all(isinstance(n, str) and n.isdecimal() for n in identity)):
                raise HttpError(400, "identité du fichier manquante")
            kwargs.update(desktop_peer=device["lan_ip"], desktop_identity=identity)
        from engine.filetransfer import FileTransferError
        try:
            return func(files, file_server_ip=ip,
                        file_server_port=port, **kwargs)
        except FileTransferError as exc:
            if "desktop_session" in params:
                raise HttpError(502, "envoi Wi-Fi impossible") from None
            raise HttpError(502, str(exc)) from None

    # --- contrôle PC -> téléphone (T46) ------------------------------------
    @staticmethod
    def _kms_float(params: dict, *names: str, default=None):
        raw = next((params[n] for n in names if params.get(n) is not None), default)
        if raw is None:
            return None
        try:
            return float(raw)
        except (TypeError, ValueError):
            raise HttpError(400, f"{names[0]} invalide: {raw!r}") from None

    @staticmethod
    def _kms_int(params: dict, *names: str, default=None):
        raw = next((params[n] for n in names if params.get(n) is not None), default)
        if raw is None:
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            raise HttpError(400, f"{names[0]} invalide: {raw!r}") from None

    @staticmethod
    def _kms_bool(params: dict, *names: str, default=None):
        raw = next((params[n] for n in names if params.get(n) is not None), default)
        if raw is None or isinstance(raw, bool):
            return raw
        if isinstance(raw, (int, float)):
            return bool(raw)
        text = str(raw).strip().lower()
        if text in ("1", "true", "yes", "on", "down", "pressed"):
            return True
        if text in ("0", "false", "no", "off", "up", "released"):
            return False
        raise HttpError(400, f"{names[0]} invalide: {raw!r}")

    @staticmethod
    def _kms_xy(params: dict) -> dict:
        return {name: params.get(name)
                for name in ("x", "y", "fx", "fy", "x1", "y1", "x2", "y2",
                             "fx1", "fy1", "fx2", "fy2")
                if params.get(name) is not None}

    async def _kms_call(self, method: str, *args, **kwargs):
        func = getattr(self.engine, method, None)
        if func is None:
            raise HttpError(501, f"moteur sans {method} (KMS indisponible)")
        try:
            result = func(*args, **kwargs)
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:                              # noqa: BLE001
            try:
                from engine.kms import KmsError, KmsNotConnected
            except ImportError:
                raise
            if isinstance(exc, KmsNotConnected):
                raise HttpError(501, str(exc)) from None
            if isinstance(exc, KmsError):
                raise HttpError(400, str(exc)) from None
            if isinstance(exc, (TypeError, ValueError)):
                raise HttpError(400, str(exc)) from None
            raise
        self.log(f"/{method} -> {json.dumps(result, default=str)[:160]}")
        return result if result is not None else {}

    def kms_status(self) -> dict:
        func = getattr(self.engine, "kms_state", None)
        if func is None:
            raise HttpError(501, "moteur sans KMS")
        state = func()
        self.log(f"/kms_status cast={((state or {}).get('cast') or {}).get('connected')} "
                 f"pointer={((state or {}).get('pointer') or {}).get('connected')}")
        return state if isinstance(state, dict) else {}

    async def kms_move(self, params: dict) -> dict:
        coords = self._kms_xy(params)
        dx = self._kms_float(params, "dx", "delta_x", "deltaX")
        dy = self._kms_float(params, "dy", "delta_y", "deltaY")
        if dx is None and dy is None and not coords:
            raise HttpError(400, "coordonnées requises : x/y, fx/fy ou dx/dy")
        drag = self._kms_bool(params, "drag", default=False)
        return await self._kms_call("kms_move", dx=dx, dy=dy, drag=drag, **coords)

    async def kms_click(self, params: dict) -> dict:
        coords = self._kms_xy(params)
        button = self._kms_int(params, "button", "button_type", "buttonType", default=0)
        pressed = self._kms_bool(params, "pressed", "down")
        return await self._kms_call("kms_click", button_type=button,
                                    pressed=pressed, **coords)

    async def kms_tap(self, params: dict) -> dict:
        coords = self._kms_xy(params)
        if not coords:
            raise HttpError(400, "coordonnées requises : x/y ou fx/fy")
        x, y = self._kms_float(params, "x"), self._kms_float(params, "y")
        fx, fy = self._kms_float(params, "fx"), self._kms_float(params, "fy")
        if x is None and y is None and fx is None and fy is None:
            raise HttpError(400, "coordonnées requises : x/y ou fx/fy")
        point = await self._kms_call("kms_point", x=x, y=y, fx=fx, fy=fy)
        display_id = self._kms_int(params, "display_id", "displayId")
        return await self._kms_call("kms_tap", point[0], point[1], display_id)

    async def kms_swipe(self, params: dict) -> dict:
        coords = self._kms_xy(params)
        if len(coords) < 4:
            raise HttpError(400, "swipe exige x1/y1/x2/y2 ou fx1/fy1/fx2/fy2")
        duration = self._kms_int(params, "duration_ms", "ms", "duration", default=300)
        a = await self._kms_call("kms_point",
                                 x=self._kms_float(params, "x1"),
                                 y=self._kms_float(params, "y1"),
                                 fx=self._kms_float(params, "fx1"),
                                 fy=self._kms_float(params, "fy1"))
        b = await self._kms_call("kms_point",
                                 x=self._kms_float(params, "x2"),
                                 y=self._kms_float(params, "y2"),
                                 fx=self._kms_float(params, "fx2"),
                                 fy=self._kms_float(params, "fy2"))
        return await self._kms_call("kms_swipe", a[0], a[1], b[0], b[1],
                                    duration_ms=duration)

    async def kms_scroll(self, params: dict) -> dict:
        dx = self._kms_int(params, "dx", "delta_x", "deltaX", default=0)
        dy = self._kms_int(params, "dy", "delta_y", "deltaY", default=0)
        kwargs: dict[str, Any] = {}
        if params.get("platform") is not None:
            kwargs["platform"] = self._kms_int(params, "platform", default=2)
        continuous = self._kms_bool(params, "continuous", "isContinuous")
        if continuous is not None:
            kwargs["continuous"] = continuous
        if params.get("scroll_phase") is not None or params.get("scrollPhase") is not None:
            kwargs["scroll_phase"] = self._kms_int(params, "scroll_phase", "scrollPhase")
        if params.get("momentum_phase") is not None or params.get("momentumPhase") is not None:
            kwargs["momentum_phase"] = self._kms_int(params, "momentum_phase", "momentumPhase")
        return await self._kms_call("kms_scroll", dx, dy, **kwargs)

    async def kms_drag(self, params: dict) -> dict:
        coords = self._kms_xy(params)
        if len(coords) < 4:
            raise HttpError(400, "drag exige x1/y1/x2/y2 ou fx1/fy1/fx2/fy2")
        duration = self._kms_int(params, "duration_ms", "ms", "duration", default=600)
        hold = self._kms_int(params, "hold_ms", "hold", default=0)
        button = self._kms_int(params, "button", "button_type", "buttonType", default=0)
        steps = self._kms_int(params, "steps")
        return await self._kms_call("kms_drag",
                                    x1=self._kms_float(params, "x1"),
                                    y1=self._kms_float(params, "y1"),
                                    x2=self._kms_float(params, "x2"),
                                    y2=self._kms_float(params, "y2"),
                                    fx1=self._kms_float(params, "fx1"),
                                    fy1=self._kms_float(params, "fy1"),
                                    fx2=self._kms_float(params, "fx2"),
                                    fy2=self._kms_float(params, "fy2"),
                                    duration_ms=duration, hold_ms=hold,
                                    button_type=button, steps=steps)

    async def kms_long_press(self, params: dict) -> dict:
        coords = self._kms_xy(params)
        if not coords:
            raise HttpError(400, "coordonnées requises : x/y ou fx/fy")
        duration = self._kms_int(params, "duration_ms", "ms", "duration", default=800)
        button = self._kms_int(params, "button", "button_type", "buttonType", default=0)
        return await self._kms_call("kms_long_press",
                                    x=self._kms_float(params, "x"),
                                    y=self._kms_float(params, "y"),
                                    fx=self._kms_float(params, "fx"),
                                    fy=self._kms_float(params, "fy"),
                                    duration_ms=duration, button_type=button)

    async def kms_pinch(self, params: dict) -> dict:
        magnification = self._kms_float(params, "magnification", "scale", default=0.6)
        steps = self._kms_int(params, "steps", default=4)
        gap = self._kms_int(params, "gap_ms", "gap", default=80)
        return await self._kms_call("kms_pinch", magnification=magnification,
                                    steps=steps, gap_ms=gap,
                                    **self._kms_xy(params))

    async def kms_three_finger(self, params: dict) -> dict:
        action = str(params.get("action") or params.get("name") or "home").lower()
        duration = self._kms_int(params, "duration_ms", "ms", default=200)
        steps = self._kms_int(params, "steps", default=11)
        return await self._kms_call("kms_three_finger", action=action,
                                    duration_ms=duration, steps=steps)

    async def kms_key(self, params: dict) -> dict:
        raw = next((params[name] for name in ("name", "key", "keycode", "code")
                    if params.get(name) is not None), None)
        if raw is None:
            raise HttpError(400, "touche requise : name, key ou keycode")
        if isinstance(raw, str):
            stripped = raw.strip()
            if stripped.lower() in ("recents", "app_switch"):
                return await self._kms_call("kms_three_finger", action="recents")
            if stripped.lower().startswith("0x"):
                try:
                    raw = int(stripped, 16)
                except ValueError:
                    raise HttpError(400, f"keycode invalide: {raw!r}") from None
            elif stripped.isdigit():
                raw = int(stripped)
        pressed = self._kms_bool(params, "pressed", "down")
        modifier = self._kms_int(params, "modifier", default=0)
        display_id = self._kms_int(params, "display_id", "displayId")
        platform = self._kms_int(params, "platform", default=2)
        code = await self._kms_call("kms_key", raw, pressed=pressed,
                                    modifier=modifier, display_id=display_id,
                                    platform=platform)
        return {"key": str(raw), "keyCode": int(code), "pressed": pressed}

    async def kms_text(self, params: dict) -> dict:
        text = params.get("text")
        if not isinstance(text, str) or text == "":
            raise HttpError(400, "text requis (chaîne non vide)")
        mode = str(params.get("mode") or "auto")
        gap = self._kms_float(params, "gap", default=0.0)
        display_id = self._kms_int(params, "display_id", "displayId")
        device_id = params.get("device_id")
        layout = params.get("layout")
        return await self._kms_call("kms_input_text", text, mode=mode, gap=gap,
                                    display_id=display_id,
                                    device_id=str(device_id) if device_id else None,
                                    layout=str(layout) if layout else None)

    def set_websocket_status(self, params: Any) -> dict:
        self.websocket_status = params
        if isinstance(params, dict):
            params = params.get("value", params)
        self.log(f"/set_websocket_status {params!r}")
        return {}

    def record_noop(self, name: str, params: Any) -> dict:
        self.noop_calls.append((name, params))
        self.log(f"/{name} (no-op Linux) {json.dumps(params, default=str)[:160]}")
        return {}


def _payload_of(msg: str) -> dict | str:
    """`msg` est une chaîne JSON (`{"key":…,"value":…}`) : le moteur reçoit le dict."""
    try:
        value = json.loads(msg)
    except ValueError:
        return msg
    return value if isinstance(value, (dict, list)) else msg


def create_engine(service: DspService):
    """Instancie `engine.DspEngine` (CONTRATS-DSP §2.4) ou `LocalEngine`."""
    settings = service.settings
    kwargs = dict(
        device_id=settings.DEVICE_ID,
        device_name=settings.DEVICE_NAME,
        device_type=settings.DEVICE_TYPE,
        local_ip=settings.LOCAL_IP,
        identity_path=settings.IDENTITY_PATH,
        log=service.log,
        on_event=service.handle_engine_event,
    )
    try:
        from engine import DspEngine
    except ImportError as exc:
        service.log(f"engine.DspEngine absent ({exc}) : repli LocalEngine")
        return LocalEngine(**kwargs)
    kwargs["connect_auth"] = settings.CONNECT_AUTH
    return DspEngine(**kwargs)


def setup_logging(level: Optional[str] = None) -> None:
    logging.basicConfig(
        level=getattr(logging, (level or config.LOG_LEVEL).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )


async def serve() -> None:
    LOG.info("dsp-service démarrage (ipc=%s, event=%s, device=%r id=%s ip=%s)",
             config.IPC_SOCKET, config.EVENT_SOCKET, config.DEVICE_NAME,
             config.DEVICE_ID, config.LOCAL_IP)
    events = EventBus(config.EVENT_SOCKET, log=LOG.info)
    await events.start()
    service = DspService(events=events, log=LOG.info)
    http = UnixHttpServer(config.IPC_SOCKET, DspRoutes(service, log=LOG.info),
                          log=LOG.info)
    try:
        await http.start()
        await service.start()
    except Exception as exc:
        LOG.error("dsp-service démarrage en échec : %r", exc)
        await service.stop()
        await http.stop()
        await events.stop()
        raise
    LOG.info("dsp-service prêt : IPC %s, événements %s",
             config.IPC_SOCKET, config.EVENT_SOCKET)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signame in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(signame, stop.set)
        except NotImplementedError:
            signal.signal(signame, lambda *_: stop.set())
    await stop.wait()

    LOG.info("dsp-service arrêt demandé")
    await service.stop()
    await http.stop()
    await events.stop()


def main() -> int:
    setup_logging()
    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        return 0
    except Exception as exc:                                  # noqa: BLE001
        LOG.error("dsp-service arrêt sur erreur : %r", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
