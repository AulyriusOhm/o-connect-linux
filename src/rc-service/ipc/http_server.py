r"""Serveur HTTP/1.1 minimal en asyncio sur socket Unix — équivalent de `\\.\pipe\dsprcipc`.

Même transport que `src/dsp-service/ipc/http_server.py` (le client officiel est
`http.request({socketPath})`), avec deux particularités du service RC :

* **réponse = JSON brut du handler** (pas d'enveloppe `{status, data, msg}`
  imposée) : les routes RC officielles renvoient des formes variées
  (`/get_history_list` -> `data` = chaîne JSON, `/get_file_task_info` ->
  `active_task` à la racine, permissions -> `data` = `"true"`). Le handler peut
  fournir `http_status` pour distinguer le code HTTP du corps.
* `scope=5` encode les params en `base64(encodeURIComponent(JSON))`, `scope=1` en
  `base64(JSON)`, et certains appels passent `params=` vide ou `%7B%7D` (`{}`) :
  `decode_params` accepte les deux et le JSON nu.

Aucune dépendance externe (stdlib seule).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import inspect
import json
import logging
import os
import re
import socket
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

MAX_HEADER = 65536
MAX_BODY = 1 << 20
B64_ALPHABET = re.compile(r"[A-Za-z0-9+/=_-]*")
STATUS_TEXT = {200: "OK", 400: "Bad Request", 404: "Not Found", 405: "Method Not Allowed",
               500: "Internal Server Error", 503: "Service Unavailable"}


class HttpError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass
class Request:
    method: str
    path: str
    scope: Optional[int] = None
    params: Any = field(default_factory=dict)
    raw_params: str = ""
    query: dict = field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.path.lstrip("/")


def decode_params(raw: str) -> Any:
    """`params=` -> valeur JSON (objet, scalaire, liste, chaîne)."""
    if not raw:
        return {}
    text = urllib.parse.unquote(raw)
    encoded = B64_ALPHABET.match(text).group()
    if not encoded:
        try:
            return json.loads(text)
        except ValueError:
            return {}
    encoded += "=" * (-len(encoded) % 4)
    blob = None
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            blob = decoder(encoded)
            break
        except (binascii.Error, ValueError):
            continue
    if blob is None:
        raise HttpError(400, f"params base64 invalide: {raw[:32]!r}")
    for candidate in (blob,
                      urllib.parse.unquote(blob.decode("utf-8", "replace")).encode()):
        try:
            return json.loads(candidate)
        except ValueError:
            continue
    raise HttpError(400, f"params n'est pas du JSON: {blob[:64]!r}")


def parse_query(query: str) -> dict:
    """`a=1&b=2` -> dict, sans transformer `+` en espace (le base64 en contient)."""
    result = {}
    for part in query.split("&"):
        if not part:
            continue
        key, _, value = part.partition("=")
        result[urllib.parse.unquote(key)] = urllib.parse.unquote(value)
    return result


def parse_target(method: str, target: str, body: bytes = b"") -> Request:
    path, _, query = target.partition("?")
    values = parse_query(query)
    raw = values.get("params", "")
    scope = values.get("scope")
    request = Request(method=method, path=path, query=values, raw_params=raw,
                      scope=int(scope) if scope and scope.isdigit() else None)
    if raw:
        request.params = decode_params(raw)
        return request
    text = body.decode("utf-8", "replace").strip() if body else ""
    request.raw_params = text
    if not text:
        request.params = {}
        return request
    try:
        request.params = json.loads(text)
    except ValueError:
        request.params = decode_params(text)
    return request


class UnixHttpServer:
    """HTTP/1.1 sur socket Unix : un handler `Request -> dict` (JSON brut)."""

    def __init__(self, path: str, handler: Callable[[Request], Any],
                 log: Optional[Callable[[str], None]] = None,
                 name: str = "rc") -> None:
        self.path = path
        self.handler = handler
        self.name = name
        self.log = log or logging.getLogger(f"{name}.ipc").info
        self._server: Optional[asyncio.AbstractServer] = None
        self.requests = 0

    async def start(self) -> None:
        self._unlink_stale()
        self._server = await asyncio.start_unix_server(self._on_client, self.path)
        os.chmod(self.path, 0o600)
        self.log(f"IPC {self.name} : socket {self.path} à l'écoute")

    async def stop(self) -> None:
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
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        probe.settimeout(0.2)
        try:
            probe.connect(self.path)
        except OSError:
            os.unlink(self.path)
            return
        finally:
            probe.close()
        raise RuntimeError(f"{self.path} est déjà tenu par un autre processus")

    async def _on_client(self, reader: asyncio.StreamReader,
                         writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                try:
                    method, target, body, keep_alive = await self._read_request(reader)
                except HttpError as exc:
                    self._respond(writer, exc.status,
                                  {"status": exc.status, "data": {}, "msg": exc.message},
                                  keep_alive=False)
                    await writer.drain()
                    return
                if method is None:
                    return
                http_status, reply = await self._serve(method, target, body)
                self.requests += 1
                self._respond(writer, http_status, reply, keep_alive)
                await writer.drain()
                if not keep_alive:
                    return
        except (ConnectionError, OSError, asyncio.IncompleteReadError):
            pass
        finally:
            try:
                writer.close()
            except (ConnectionError, RuntimeError):
                pass

    async def _serve(self, method: str, target: str,
                     body: bytes) -> tuple[int, dict]:
        try:
            request = parse_target(method, target, body)
        except HttpError as exc:
            self.log(f"IPC {self.name} {method} {target[:80]} -> {exc.status} {exc.message}")
            return exc.status, {"status": exc.status, "data": {}, "msg": exc.message}
        try:
            reply = self.handler(request)
            if inspect.isawaitable(reply):
                reply = await reply
        except HttpError as exc:
            self.log(f"IPC {self.name} {method} {request.path} -> {exc.status} {exc.message}")
            return exc.status, {"status": exc.status, "data": {}, "msg": exc.message}
        except Exception as exc:                              # noqa: BLE001
            self.log(f"IPC {self.name} {method} {request.path} -> 500 {exc!r}")
            return 500, {"status": 500, "data": {}, "msg": repr(exc)}
        if not isinstance(reply, dict):
            reply = {"status": 200, "data": reply, "msg": ""}
        http_status = int(reply.pop("http_status", 200))
        self.log(f"IPC {self.name} {method} {request.path} -> {http_status}")
        return http_status, reply

    async def _read_request(self, reader: asyncio.StreamReader):
        head = await reader.readuntil(b"\r\n\r\n")
        if len(head) > MAX_HEADER:
            raise HttpError(400, "en-têtes trop longs")
        lines = head.decode("iso-8859-1").split("\r\n")
        method, _, target = lines[0].partition(" ")
        if not method:
            return None, None, b"", False
        target = target.split(" ")[0].rstrip()
        headers = {}
        for line in lines[1:]:
            key, _, value = line.partition(":")
            if key:
                headers[key.strip().lower()] = value.strip()
        length = int(headers.get("content-length") or 0)
        if length > MAX_BODY:
            raise HttpError(400, "corps trop long")
        body = await reader.readexactly(length) if length else b""
        keep_alive = headers.get("connection", "").lower() != "close"
        return method, target, body, keep_alive

    def _respond(self, writer: asyncio.StreamWriter, http_status: int,
                 reply: dict, keep_alive: bool) -> None:
        payload = json.dumps(reply, separators=(",", ":")).encode("utf-8")
        head = (f"HTTP/1.1 {http_status} {STATUS_TEXT.get(http_status, 'Unknown')}\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: {len(payload)}\r\n"
                f"Connection: {'keep-alive' if keep_alive else 'close'}\r\n\r\n")
        writer.write(head.encode("iso-8859-1") + payload)
