r"""Flux d'événements rc / rcui — équivalent de `\\.\pipe\dsprcevent` / `dsprcuievent`.

Le shim `neon-bridge` (events.js, kinds `rc` et `rcui`) se connecte en client sur
`/tmp/dsprc-event` et `/tmp/dsprcui-event`, lit une ligne JSON par événement
`{"event": "<id>", "msg": "<JSON en chaîne>"}` et rappelle les abonnés
`subscribeRc(id)` / `subscribeRcUi(id)`.

Comme cast-service, l'état de service est rejoué au nouvel abonné :
`bind_service` avec `{"status": "rc_service_connected"}` (valeur attendue par
`bridgeManager.initRcBridge`, background.js@398217) ; `rc_service_disconnected` à
l'arrêt.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
from typing import Callable, Optional

READY_EVENT = "bind_service"
READY_STATUS = "rc_service_connected"
CLOSED_STATUS = "rc_service_disconnected"


class EventBus:
    """Serveur d'événements sur socket Unix ; `emit()` est appelable de n'importe où."""

    def __init__(self, path: str, *, log: Optional[Callable[[str], None]] = None,
                 name: str = "rc") -> None:
        self.path = path
        self.name = name
        self.log = log or logging.getLogger(f"{name}.events").info
        self._server: Optional[asyncio.AbstractServer] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._subscribers: set[asyncio.StreamWriter] = set()
        self.ready_status: Optional[str] = None
        self.emitted = 0

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._unlink_stale()
        self._server = await asyncio.start_unix_server(self._on_subscriber, self.path)
        os.chmod(self.path, 0o600)
        self.log(f"événements {self.name} : socket {self.path} à l'écoute")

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
        self.log(f"événements {self.name} : abonné connecté ({len(self._subscribers)})")
        if self.ready_status:
            self._write(writer, READY_EVENT, {"status": self.ready_status})
        try:
            while await reader.read(4096):
                pass
        except (ConnectionError, OSError):
            pass
        finally:
            self._close(writer)
            self.log(f"événements {self.name} : abonné déconnecté ({len(self._subscribers)})")

    def _close(self, writer: asyncio.StreamWriter) -> None:
        self._subscribers.discard(writer)
        try:
            writer.close()
        except (ConnectionError, RuntimeError):
            pass

    def service_ready(self) -> None:
        self.ready_status = READY_STATUS
        self.emit(READY_EVENT, {"status": READY_STATUS})

    def service_closed(self) -> None:
        self.ready_status = None
        self.emit(READY_EVENT, {"status": CLOSED_STATUS})

    def emit(self, event: str, body: Optional[dict] = None) -> None:
        """Publie `{event, msg}` (msg = JSON en chaîne, attendu par events.js)."""
        if self._loop is None:
            self.log(f"événement {event} perdu : bus non démarré")
            return
        self._loop.call_soon_threadsafe(self._broadcast, event, body or {})

    def _broadcast(self, event: str, body: dict) -> None:
        self.emitted += 1
        for writer in list(self._subscribers):
            self._write(writer, event, body)

    def _write(self, writer: asyncio.StreamWriter, event: str, body: dict) -> None:
        msg = json.dumps(body, separators=(",", ":"))
        if event == READY_EVENT and "status" in body:
            msg = json.dumps({"status": body["status"]}, separators=(",", ":"))
        line = json.dumps({"event": event, "msg": msg}, separators=(",", ":")) + "\n"
        try:
            writer.write(line.encode("utf-8"))
        except (ConnectionError, RuntimeError):
            self._close(writer)
