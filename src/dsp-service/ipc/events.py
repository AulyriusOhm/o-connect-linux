r"""Flux d'événements sortants — équivalent de `\\.\pipe\dspevent` (CONTRATS-DSP §2.2).

Format (NATIFS-CONTRATS §2.3, CONTRATS-DSP §1) : une ligne JSON par événement,
`{"event": "<nom>", "msg": "<JSON en chaîne>"}` (double encodage : le JS fait
`JSON.parse(s)` puis `JSON.parse(_.msg)`).

Vocabulaire officiel (CONTRATS-DSP §2.2) : `databus_callback`,
`child_process_callback`, `onAgentFound`, `onAgentLost`, `onPeerDeviceInfoChanged`,
`onNetworkChange`, `account_status`, `bind_service`, `ptc_exit`, `onLogBroadcast`.
S'y ajoute `connect_callback` (`BRIDGE_EVENT.CONNECT_CALLBACK` de l'officiel
16.0.33, déjà exposé par le shim `neon-bridge`) : `msg` = chaîne JSON
`{"event":"onConnected"|"onConnectRequested"|"onDisconnected"|"onError","data":{…}}`
(`Ne(e)` « callbackRes » remplit `ae.connectCallbackInfo`).

`child_process_callback` porte le corps officiel spécial
`{"event":"OnChildProcessExit","data":{"status":…,"pid":…}}` (NATIFS-CONTRATS §2.3).
`synergy_file_transfer_callback` (T33) remonte les événements `file_transfer` 17.x
du canal B (`{direction, cmd, cmd_name, body, files, ts}`) aux abonnés IPC.

S'y ajoute `input_service` (extension Linux) : messages `input_service` du téléphone
(`enable_key_event`, `synergy_pc_update_cursor_position`, `synergy_pc_input_mode_stop`)
remontés au socle tel quel (`{msg_cmd, enabled|x|y|position, device_id}`).

Transport Linux : socket Unix orienté flux, écoutée par ce service. Les événements
d'état (`bind_service`, `connect_callback onConnected`, `switchStatus`, liste des
devices…) sont mémorisés pour être rejoués à chaque nouvel abonné (UI/mini-fenêtre
relancée pendant qu'un téléphone reste connecté).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
from typing import Callable, Optional

EVENTS = (
    "databus_callback",
    "child_process_callback",
    "onAgentFound",
    "onAgentLost",
    "onPeerDeviceInfoChanged",
    "onNetworkChange",
    "account_status",
    "bind_service",
    "ptc_exit",
    "onLogBroadcast",
    "connect_callback",
    "synergy_file_transfer_callback",
    "input_service",)

CONNECT_EVENTS = ("onConnectRequested", "onConnected", "onDisconnected", "onError")

REPLAY_ORDER = {"bind_service": 0, "connect_callback": 1}


class EventBus:
    """Serveur d'événements sur socket Unix ; `emit()` est appelable de n'importe où."""

    def __init__(self, path: str, log: Optional[Callable[[str], None]] = None) -> None:
        self.path = path
        self.log = log or logging.getLogger("dsp.events").info
        self._server: Optional[asyncio.AbstractServer] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._subscribers: set[asyncio.StreamWriter] = set()
        self._replay: list[tuple[str, dict]] = []
        self._replay_keys: dict[str, int] = {}
        self.emitted = 0

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._unlink_stale()
        self._server = await asyncio.start_unix_server(self._on_subscriber, self.path)
        os.chmod(self.path, 0o600)
        self.log(f"événements : socket {self.path} à l'écoute")

    async def stop(self) -> None:
        for writer in list(self._subscribers):
            self._close(writer)
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        try:
            os.unlink(self.path)
        except OSError:
            pass

    def _unlink_stale(self) -> None:
        if not os.path.exists(self.path):
            return
        try:
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            probe.settimeout(0.2)
            probe.connect(self.path)
            probe.close()
        except OSError:
            os.unlink(self.path)
            return
        raise RuntimeError(f"{self.path} est déjà tenu par un autre processus")

    async def _on_subscriber(self, reader: asyncio.StreamReader,
                             writer: asyncio.StreamWriter) -> None:
        self._subscribers.add(writer)
        self.log(f"événements : abonné connecté ({len(self._subscribers)})")
        for event, body in self.replay_entries():
            self._write(writer, event, body)
        try:
            while await reader.read(4096):
                pass
        except (ConnectionError, OSError):
            pass
        finally:
            self._close(writer)
            self.log(f"événements : abonné déconnecté ({len(self._subscribers)})")

    def _close(self, writer: asyncio.StreamWriter) -> None:
        self._subscribers.discard(writer)
        try:
            writer.close()
        except (ConnectionError, RuntimeError):
            pass

    def remember(self, key: str, event: str, body: Optional[dict] = None) -> None:
        """Mémorise un événement d'état rejoué à chaque nouvel abonné."""
        if event not in EVENTS:
            raise ValueError(f"événement hors vocabulaire officiel : {event!r}")
        entry = (event, dict(body or {}))
        if key in self._replay_keys:
            self._replay[self._replay_keys[key]] = entry
        else:
            self._replay_keys[key] = len(self._replay)
            self._replay.append(entry)

    def forget(self, key: str) -> None:
        """Retire l'état mémorisé sous `key` (déconnexion, perte du device)."""
        index = self._replay_keys.pop(key, None)
        if index is None:
            return
        self._replay.pop(index)
        self._replay_keys = {name: (
            pos if pos < index else pos - 1)
            for name, pos in self._replay_keys.items()}

    def replay_entries(self) -> list[tuple[str, dict]]:
        """États rejoués à un nouvel abonné : `bind_service`, puis `connect_callback`,
        puis le reste (ordre d'insertion conservé à rang égal)."""
        return sorted(list(self._replay),
                      key=lambda entry: REPLAY_ORDER.get(entry[0], 2))

    def emit(self, event: str, body: Optional[dict] = None,
             replay_key: Optional[str] = None) -> None:
        """Publie `{event, msg}` (msg = JSON en chaîne, §2.3)."""
        if event not in EVENTS:
            raise ValueError(f"événement hors vocabulaire officiel : {event!r}")
        body = dict(body or {})
        if replay_key:
            self.remember(replay_key, event, body)
        if self._loop is None:
            self.log(f"événement {event} perdu : bus non démarré")
            return
        self._loop.call_soon_threadsafe(self._broadcast, event, body)

    def _broadcast(self, event: str, body: dict) -> None:
        self.emitted += 1
        for writer in list(self._subscribers):
            self._write(writer, event, body)

    def _write(self, writer: asyncio.StreamWriter, event: str, body: dict) -> None:
        line = json.dumps({"event": event,
                           "msg": json.dumps(body, separators=(",", ":"))},
                          separators=(",", ":")) + "\n"
        try:
            writer.write(line.encode("utf-8"))
        except (ConnectionError, RuntimeError):
            self._close(writer)

    # --- helpers du vocabulaire -------------------------------------------
    def databus_callback(self, body: dict,
                         replay_key: Optional[str] = None) -> None:
        self.emit("databus_callback", body, replay_key=replay_key)

    def child_process_exit(self, pid: int, status: int) -> None:
        """`{event:"OnChildProcessExit", data:{status, pid}}` (format spécial §2.3)."""
        self.emit("child_process_callback",
                  {"event": "OnChildProcessExit",
                   "data": {"status": int(status), "pid": int(pid)}})

    def agent_found(self, device: dict, replay_key: Optional[str] = None) -> None:
        self.emit("onAgentFound", device, replay_key=replay_key)

    def agent_lost(self, device: dict) -> None:
        device_id = str(device.get("deviceId") or device.get("device_id") or "")
        if device_id:
            self.forget(f"agent:{device_id}")
        self.emit("onAgentLost", device)

    def peer_device_info(self, device: dict) -> None:
        self.emit("onPeerDeviceInfoChanged", device)

    def bind_service(self, status: str, replay_key: Optional[str] = None) -> None:
        self.emit("bind_service", {"status": status}, replay_key=replay_key)

    def network_change(self, status: str) -> None:
        self.emit("onNetworkChange", {"network_status": status})

    def log_broadcast(self, body: dict) -> None:
        self.emit("onLogBroadcast", body)

    def connect_callback(self, event: str, data: dict) -> None:
        """`{"event": onConnected|…, "data": {…}}` pour `subscribe('connect_callback')`.

        `onConnected` est mémorisé par device (rejoué à l'UI/mini-fenêtre relancée) ;
        `onDisconnected`/`onError` retirent cet état.
        """
        if event not in CONNECT_EVENTS:
            raise ValueError(f"connect_callback : événement inconnu {event!r}")
        body = {"event": event, "data": dict(data or {})}
        device_id = str(body["data"].get("device_id") or "")
        key = f"connect:{device_id}" if device_id else ""
        if event == "onConnected" and key:
            self.emit("connect_callback", body, replay_key=key)
            return
        if key and event in ("onDisconnected", "onError"):
            self.forget(key)
        self.emit("connect_callback", body)

    def synergy_file_transfer_callback(self, body: dict) -> None:
        """Événement `file_transfer` du canal B 17.x (T33)."""
        self.emit("synergy_file_transfer_callback", {**body})

    def input_service(self, body: dict) -> None:
        """Message `input_service` du téléphone remonté au socle."""
        self.emit("input_service", body)