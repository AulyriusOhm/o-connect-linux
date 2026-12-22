r"""Serveur HTTP/1.1 minimal en asyncio sur socket Unix — équivalent de `\\.\pipe\castipc`.

Sources (docs/NATIFS-CONTRATS.md) :
  §2.1  le client officiel est `http.request({socketPath})` ; pipe `\\.\pipe\castipc`
        (Windows) ou `/tmp/oplus-cast-ipc` (macOS) ; réponse JSON `{status, data, msg}`,
        `status` 200 attendu.
  §2.1  paramètres : `?scope=1&params=<base64(JSON.stringify(obj))>` ; pour
        `/start_mirror` le base64 est celui de `JSON.stringify` **UTF-8 safe** et l'URL
        se termine littéralement par `}}` (défaut de l'officiel, reproduit tel quel).
  §7.8  il n'est pas prouvé que le parseur du natif tolère ces `}}` : ici ils sont
        tolérés, tout caractère hors alphabet base64 en fin de `params` est ignoré.

Aucune dépendance externe (stdlib seule) : `aiohttp` n'est pas installé et pip est
bloqué par PEP 668.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import os
import re
import urllib.parse
from dataclasses import dataclass, field
from typing import Callable, Optional

MAX_HEADER = 65536
MAX_BODY = 1 << 20
B64_ALPHABET = re.compile(r"[A-Za-z0-9+/=_-]*")
STATUS_TEXT = {200: "OK", 400: "Bad Request", 404: "Not Found", 405: "Method Not Allowed",
               500: "Internal Server Error", 503: "Service Unavailable"}


class HttpError(Exception):
    """Erreur de requête transformée en réponse `{status, data, msg}`."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass
class Request:
    method: str
    path: str
    scope: Optional[int] = None
    params: dict = field(default_factory=dict)
    raw_params: str = ""
    query: dict = field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.path.lstrip("/")


def decode_params(raw: str) -> dict:
    """`params=` -> objet JSON ({} pour toute autre valeur JSON).

    `base64(JSON.stringify(obj))` pour `scope=1|2|9|10`, `base64(encodeURIComponent(
    JSON.stringify(obj)))` pour `scope=5` (§2.1) : les deux formes sont acceptées.
    Les `}}` parasites de l'officiel sortent de l'alphabet base64 et sont ignorés.
    L'UI 16.0.33 envoie `base64(JSON.stringify(""))` (= `IiI=`) pour les routes
    sans paramètres (`/stop_all_cast`, `/stop_mirror`) : la chaîne vide est un
    paramètre absent, pas une erreur 400.
    """
    if not raw:
        return {}
    text = urllib.parse.unquote(raw)
    encoded = B64_ALPHABET.match(text).group()
    if not encoded:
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
    for candidate in (blob, urllib.parse.unquote(blob.decode("utf-8", "replace")).encode()):
        try:
            value = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
        if value is None or isinstance(value, (str, int, float, bool, list)):
            return {}
    raise HttpError(400, f"params n'est pas du JSON: {blob[:64]!r}")


def parse_query(query: str) -> dict:
    """`a=1&b=2` -> dict, sans décoder `+` en espace (le base64 en contient)."""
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
    if text.startswith("{"):
        body_params = commands_parse(text)
        request.params = body_params
        return request
    request.params = decode_params(text) if text else {}
    return request


def commands_parse(text: str) -> dict:
    """Corps JSON d'un POST (`/publish_message` accepte GET et POST, §2.2)."""
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise HttpError(400, f"corps JSON invalide: {exc}") from exc
    if not isinstance(value, dict):
        raise HttpError(400, "le corps JSON doit être un objet")
    return value


class UnixHttpServer:
    """HTTP/1.1 sur socket Unix : un handler `Request -> {status, data, msg}`."""

    def __init__(self, path: str, handler: Callable[[Request], dict],
                 log: Optional[Callable[[str], None]] = None) -> None:
        self.path = path
        self.handler = handler
        self.log = log or logging.getLogger("cast.ipc").info
        self._server: Optional[asyncio.AbstractServer] = None
        self.requests = 0

    async def start(self) -> None:
        self._unlink_stale()
        self._server = await asyncio.start_unix_server(self._on_client, self.path)
        os.chmod(self.path, 0o600)
        self.log(f"IPC : socket {self.path} à l'écoute")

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
        import socket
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
                    self._respond(writer, exc.status, {}, exc.message, keep_alive=False)
                    await writer.drain()
                    return
                if method is None:
                    return
                status, data, message = self._serve(method, target, body)
                self.requests += 1
                self._respond(writer, status, data, message, keep_alive)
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

    def _serve(self, method: str, target: str, body: bytes) -> tuple[int, dict, str]:
        try:
            request = parse_target(method, target, body)
        except HttpError as exc:
            self.log(f"IPC {method} {target[:80]} -> {exc.status} {exc.message}")
            return exc.status, {}, exc.message
        try:
            reply = self.handler(request)
        except HttpError as exc:
            self.log(f"IPC {method} {request.path} -> {exc.status} {exc.message}")
            return exc.status, {}, exc.message
        except Exception as exc:                              # noqa: BLE001
            self.log(f"IPC {method} {request.path} -> 500 {exc!r}")
            return 500, {}, repr(exc)
        status = int(reply.get("status", 200))
        self.log(f"IPC {method} {request.path} -> {status}")
        return status, reply.get("data") or {}, reply.get("msg") or ""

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

    def _respond(self, writer: asyncio.StreamWriter, status: int, data: dict,
                 message: str, keep_alive: bool) -> None:
        payload = json.dumps({"status": status, "data": data, "msg": message},
                             separators=(",", ":")).encode("utf-8")
        head = (f"HTTP/1.1 {status} {STATUS_TEXT.get(status, 'Unknown')}\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: {len(payload)}\r\n"
                f"Connection: {'keep-alive' if keep_alive else 'close'}\r\n\r\n")
        writer.write(head.encode("iso-8859-1") + payload)
