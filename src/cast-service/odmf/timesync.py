"""Serveur de temps ODMF — `TimeSyncHelper` de l'officiel (`docs/ODMF-SINK-SPEC.md` §5.9).

Le téléphone écarte l'horloge des deux bouts en contactant un serveur de temps annoncé
par le PC juste après `PairSuccess` :

    PC   -> {"cmd":"TimeSyncServer","time_sync_server_ip":"<ip>","time_sync_server_port":<port>}
    tél  -> {"cmd":"TimeSyncResult","client_request_time":..., ...}
    PC   -> mêmes clés + "server_response_time" (ms)

L'officiel ouvre ce service sur un socket **séparé** de la signalisation. Le port par
défaut (7238) vient de l'implémentation prouvée (`odmf_server.py`, `TS_PORT`) ; la
spec §5.9 ne fixe que `StartTimeSyncServer(ip, port)`.

Le service répond en **UDP et TCP** : l'implémentation prouvée ouvrait les deux, et le
transport réellement choisi par le téléphone n'est pas documenté.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from typing import Callable, Optional


def reply(payload: bytes) -> bytes:
    """Réponse de temps : ajoute `server_response_time`, normalise `cmd`."""
    try:
        body = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return payload
    if not isinstance(body, dict):
        return payload
    body["server_response_time"] = body.get("server_response_time") or int(time.time() * 1000)
    if body.get("cmd") in (None, "TimeSyncResult"):
        body["cmd"] = "TimeSyncResult"
    return json.dumps(body, separators=(",", ":")).encode("utf-8")


class TimeSyncServer:
    """Écoute UDP+TCP sur `port`. `start()` est idempotent."""

    def __init__(
        self,
        port: int,
        log: Optional[Callable[[str], None]] = None,
        host: str = "0.0.0.0",
    ) -> None:
        self.port = port
        self.host = host
        self.log = log or (lambda line: None)
        self._started = False
        self._lock = threading.Lock()
        self._last_log = 0.0
        self._last_log_tcp = 0.0
        self._udp: Optional[socket.socket] = None
        self._tcp: Optional[socket.socket] = None

    # --- cycle de vie ------------------------------------------------------
    def start(self) -> bool:
        with self._lock:
            if self._started:
                return True
            try:
                udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                udp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                udp.bind((self.host, self.port))
                tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                tcp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                tcp.bind((self.host, self.port))
                tcp.listen(8)
            except OSError as exc:
                self.log(f"TIMESYNC :{self.port} impossible ({exc}) — "
                         f"le téléphone fera sans (l'officiel garde l'option)")
                return False
            self._udp, self._tcp = udp, tcp
            self._started = True
        threading.Thread(target=self._serve_udp, daemon=True,
                         name="timesync-udp").start()
        threading.Thread(target=self._serve_tcp, daemon=True,
                         name="timesync-tcp").start()
        self.log(f"TIMESYNC UDP+TCP :{self.port} à l'écoute")
        return True

    def stop(self) -> None:
        for sock in (self._udp, self._tcp):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        self._started = False

    # --- boucles -----------------------------------------------------------
    def _serve_udp(self) -> None:
        sock = self._udp
        while sock is not None:
            try:
                data, peer = sock.recvfrom(65536)
            except OSError:
                return
            now = time.monotonic()
            if now - self._last_log >= 5.0:
                self._last_log = now
                self.log(f"TIMESYNC UDP {peer} {data[:200]!r}")
            try:
                sock.sendto(reply(data), peer)
            except OSError as exc:
                self.log(f"TIMESYNC UDP réponse : {exc}")

    def _serve_tcp(self) -> None:
        sock = self._tcp
        while sock is not None:
            try:
                client, peer = sock.accept()
            except OSError:
                return
            self.log(f"TIMESYNC TCP connexion {peer}")
            threading.Thread(target=self._serve_client, args=(client, peer),
                             daemon=True).start()

    def _serve_client(self, client: socket.socket, peer) -> None:
        with client:
            while True:
                try:
                    data = client.recv(65536)
                except OSError:
                    break
                if not data:
                    break
                now = time.monotonic()
                if now - self._last_log_tcp >= 5.0:
                    self._last_log_tcp = now
                    self.log(f"TIMESYNC TCP {peer} {data[:200]!r}")
                try:
                    client.sendall(reply(data))
                except OSError as exc:
                    self.log(f"TIMESYNC TCP réponse : {exc}")
                    break
        self.log(f"TIMESYNC TCP fermé {peer}")


def announce_body(ip: str, port: int) -> dict:
    """Message `TimeSyncServer` du PC (spec §5.9)."""
    return {"cmd": "TimeSyncServer",
            "time_sync_server_ip": ip,
            "time_sync_server_port": port}
