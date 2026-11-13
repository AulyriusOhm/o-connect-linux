r"""Flux d'événements sortants — équivalent de `\\.\pipe\castevent`.

Sources (docs/NATIFS-CONTRATS.md) :
  §2.3  les événements `cast_callback` sont des chaînes JSON `{event, msg}`, `msg`
        étant **du JSON en chaîne** (double encodage : le JS fait
        `JSON.parse(_.msg)`), lus par `neon-bridge.subscribeCast`.
  §2.3  pipes officiels : `\\.\pipe\castevent` (Windows), `/tmp/oplus-*` (Unix).
  §4.5  vocabulaire reconnu, verbatim : `cast_service_unable`, `cast_service_enable`,
        `onImageQualityChanged`, `onAudioOutputChanged`, `onShowFrontWindows`,
        `onCastSuccess`, `onCastFailed`, `onCastEnd` (plus `onMirageNotInWhiteList`,
        `onWindowDestory`, `firstUnlockToast`, `onAutoGameCasted`, `onHelpCallback`).

Transport Linux : socket Unix orienté flux, écoutée par ce service ; chaque abonné
reçoit une ligne JSON par événement (`\n` comme délimiteur).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Callable, Optional

EVENTS = (
    "cast_service_unable",
    "cast_service_enable",
    "onImageQualityChanged",
    "onAudioOutputChanged",
    "onShowFrontWindows",
    "onCastSuccess",
    "onMirageNotInWhiteList",
    "onWindowDestory",
    "onCastFailed",
    "onCastEnd",
    "firstUnlockToast",
    "onAutoGameCasted",
    "onHelpCallback",
)

SERVICE_READY_EVENTS = ("cast_service_enable", "cast_service_unable")


class EventBus:
    """Serveur d'événements sur socket Unix ; `emit()` est appelable de n'importe où."""

    def __init__(self, path: str, log: Optional[Callable[[str], None]] = None) -> None:
        self.path = path
        self.log = log or logging.getLogger("cast.events").info
        self._server: Optional[asyncio.AbstractServer] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._subscribers: set[asyncio.StreamWriter] = set()
        self.state: Optional[str] = None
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
            import socket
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
        if self.state in SERVICE_READY_EVENTS:
            self._write(writer, self.state, {})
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

    def emit(self, event: str, body: Optional[dict] = None) -> None:
        """Publie `{event, msg}` (msg = JSON en chaîne, §2.3)."""
        if event not in EVENTS:
            raise ValueError(f"événement hors vocabulaire officiel : {event!r}")
        if event in SERVICE_READY_EVENTS:
            self.state = event
        if self._loop is None:
            self.log(f"événement {event} perdu : bus non démarré")
            return
        self._loop.call_soon_threadsafe(self._broadcast, event, body or {})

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
    def service_ready(self) -> None:
        self.emit("cast_service_enable", {})

    def service_unable(self, reason: str = "") -> None:
        self.emit("cast_service_unable", {"error": reason})

    def cast_success(self, body: Optional[dict] = None) -> None:
        self.emit("onCastSuccess", body)

    def cast_failed(self, error: str = "") -> None:
        self.emit("onCastFailed", {"error": error})

    def cast_end(self, body: Optional[dict] = None) -> None:
        self.emit("onCastEnd", body)

    def image_quality_changed(self, body: Optional[dict] = None) -> None:
        self.emit("onImageQualityChanged", body)

    def audio_output_changed(self, body: Optional[dict] = None) -> None:
        self.emit("onAudioOutputChanged", body)

    def show_front_windows(self, body: Optional[dict] = None) -> None:
        self.emit("onShowFrontWindows", body)
