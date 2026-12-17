"""Serveur wss Synergy du PC (port 8080) — déclencheur cast de la génération 14.x.

Le plugin `opsynergy_plugin_pcconnection` du téléphone (`PcCastEngineService` →
`WebSocketScene`) ouvre `wss://<IP PC>:<port>` après avoir lu `ScpLanInfo.port`
dans le customData du SYNC SCP (port annoncé par `SYNERGY_WSS_PORT`, défaut 8080).
Le TLS est validé contre le certificat patché côté téléphone (`SYNERGY_CERT` /
`SYNERGY_KEY`, défaut `/tmp/synergy_cert.pem` + `/tmp/synergy_key.pem`).

Enveloppe des messages (JSON texte) :
    {"category":"synergy","msg_type":"cmd"|"info",
     "msg_body":{"cmd_type":...,"cmd_body":...,"cmd_value":-1}, ...}
Le téléphone envoie `reqksc` puis ses infos (`device_name`, `resolution`, …,
`start_mirror` quand le miroir HeyCast démarre). On répond `rspksc` à `reqksc`
(sans réponse le téléphone bascule seul après 2 s par son timer interne).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import ssl
import struct
import time
from typing import Callable, Optional

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
DEFAULT_CERT = "/tmp/synergy_cert.pem"
DEFAULT_KEY = "/tmp/synergy_key.pem"
RSPKSC_BODY = "0" * 32
LOG_BODY_MAX = 120


def accept_key(key: str) -> str:
    return base64.b64encode(
        hashlib.sha1((key.strip() + WS_GUID).encode()).digest()).decode()


def encode_frame(opcode: int, payload: bytes = b"") -> bytes:
    """Trame serveur → client (non masquée)."""
    if isinstance(payload, str):
        payload = payload.encode()
    head = bytes([0x80 | (opcode & 0x0F)])
    n = len(payload)
    if n < 126:
        head += bytes([n])
    elif n < 65536:
        head += bytes([126]) + struct.pack(">H", n)
    else:
        head += bytes([127]) + struct.pack(">Q", n)
    return head + payload


async def read_frame(reader: asyncio.StreamReader) -> Optional[tuple[bool, int, bytes]]:
    """(fin, opcode, charge utile) ; None si le pair a fermé."""
    try:
        head = await reader.readexactly(2)
    except (asyncio.IncompleteReadError, ConnectionError):
        return None
    b1, b2 = head[0], head[1]
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    n = b2 & 0x7F
    if n == 126:
        n = struct.unpack(">H", await reader.readexactly(2))[0]
    elif n == 127:
        n = struct.unpack(">Q", await reader.readexactly(8))[0]
    mask = await reader.readexactly(4) if masked else b""
    data = await reader.readexactly(n) if n else b""
    if masked:
        data = bytes(c ^ mask[i % 4] for i, c in enumerate(data))
    return fin, opcode, data


def cmd_message(cmd_type: str, body: str = "") -> str:
    return json.dumps({
        "category": "synergy",
        "msg_body": {"cmd_body": body, "cmd_type": cmd_type, "cmd_value": -1},
        "msg_type": "cmd",
        "noncestr": int(time.time()),
        "signature": 268435455,
        "src_role": "synergy",
        "timestamp": int(time.time() * 1000),
    }, separators=(",", ":"))


def summarize(obj: dict) -> str:
    body = obj.get("msg_body")
    if not isinstance(body, dict):
        return f"msg_type={obj.get('msg_type')} body={body!r}"
    is_cmd = "cmd_body" in body or "cmd_type" in body
    kfield = "cmd_type" if is_cmd else "info_type"
    bfield = "cmd_body" if is_cmd else "info_body"
    kind = body.get(kfield) or "?"
    val = body.get(bfield)
    if isinstance(val, str) and len(val) > LOG_BODY_MAX:
        val = f"<{len(val)} o.>"
    extra = {k: v for k, v in body.items() if k not in (kfield, bfield)}
    text = f"msg_type={obj.get('msg_type')} {kind} {bfield}={val!r}"
    return text + (f" {json.dumps(extra, ensure_ascii=False)}" if extra else "")


class SynergyServer:
    def __init__(self, *, host: str, port: int, cert: str, key: str,
                 log: Callable[[str], None],
                 on_start_mirror: Optional[Callable[[], None]] = None) -> None:
        self.host = host
        self.port = int(port)
        self.cert = cert
        self.key = key
        self.log = log
        self.on_start_mirror = on_start_mirror
        self._server: Optional[asyncio.AbstractServer] = None
        self.connections = 0

    async def start(self) -> Optional[int]:
        if not self.cert or not self.key or not (
                os.path.exists(self.cert) and os.path.exists(self.key)):
            self.log(f"wss Synergy non démarré : certificat absent "
                     f"({self.cert} / {self.key})")
            return None
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(self.cert, self.key)
        try:
            self._server = await asyncio.start_server(
                self._handle, self.host, self.port, ssl=ctx)
        except OSError as exc:
            self.log(f"wss Synergy impossible sur {self.host}:{self.port} : {exc!r}")
            return None
        sockets = self._server.sockets or []
        if sockets:
            self.port = sockets[0].getsockname()[1]
        self.log(f"wss Synergy à l'écoute : {self.host}:{self.port} "
                 f"(cert {self.cert})")
        return self.port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:  # noqa: BLE001
                pass
            self._server = None

    async def _handle(self, reader: asyncio.StreamReader,
                      writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername") or ("?", 0)
        tag = f"{peer[0]}:{peer[1]}"
        self.connections += 1
        try:
            if not await self._handshake(reader, writer):
                return
            self.log(f"WS 101 OK {tag}")
            await self._loop(reader, writer, tag)
        except (ConnectionError, asyncio.IncompleteReadError,
                ssl.SSLError, OSError) as exc:
            self.log(f"{tag} : erreur {exc!r}")
        finally:
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

    async def _handshake(self, reader: asyncio.StreamReader,
                         writer: asyncio.StreamWriter) -> bool:
        raw = await reader.readuntil(b"\r\n\r\n")
        head = raw.decode("latin1", "replace")
        key = None
        for line in head.split("\r\n"):
            name, _, value = line.partition(":")
            if name.strip().lower() == "sec-websocket-key":
                key = value.strip()
        if not key:
            writer.write(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
            await writer.drain()
            return False
        writer.write((
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept_key(key)}\r\n\r\n").encode())
        await writer.drain()
        return True

    async def _loop(self, reader: asyncio.StreamReader,
                    writer: asyncio.StreamWriter, tag: str) -> None:
        pending = b""
        pending_op = 0
        while True:
            frame = await read_frame(reader)
            if frame is None:
                self.log(f"{tag} : fermé")
                return
            fin, opcode, data = frame
            if opcode == 0x9:
                writer.write(encode_frame(0xA, data))
                await writer.drain()
                continue
            if opcode == 0xA:
                continue
            if opcode == 0x8:
                writer.write(encode_frame(0x8, b""))
                await writer.drain()
                return
            if opcode in (0x1, 0x2):
                pending, pending_op = data, opcode
            elif opcode == 0x0:
                pending += data
            else:
                continue
            if not fin:
                continue
            payload, opcode = pending, pending_op
            pending, pending_op = b"", 0
            if opcode != 0x1:
                self.log(f"{tag} : trame binaire {len(payload)} o. ignorée")
                continue
            await self._on_text(writer, tag, payload)

    async def _on_text(self, writer: asyncio.StreamWriter, tag: str,
                       payload: bytes) -> None:
        try:
            obj = json.loads(payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self.log(f"{tag} : texte non JSON {payload[:80]!r}")
            return
        if not isinstance(obj, dict):
            return
        self.log(f"{tag} << {summarize(obj)}")
        body = obj.get("msg_body")
        if not isinstance(body, dict):
            return
        if obj.get("msg_type") == "cmd" and body.get("cmd_type") == "reqksc":
            msg = cmd_message("rspksc", RSPKSC_BODY)
            writer.write(encode_frame(0x1, msg))
            await writer.drain()
            self.log(f"{tag} >> rspksc")
        if body.get("info_type") == "start_mirror" and self.on_start_mirror:
            try:
                self.on_start_mirror()
            except Exception as exc:  # noqa: BLE001
                self.log(f"on_start_mirror en échec : {exc!r}")


def synergy_from_env(log: Callable[[str], None], host: str = "0.0.0.0",
                     on_start_mirror: Optional[Callable[[], None]] = None
                     ) -> SynergyServer:
    port = int(os.environ.get("SYNERGY_WSS_PORT", "8080"))
    cert = os.environ.get("SYNERGY_CERT", DEFAULT_CERT)
    key = os.environ.get("SYNERGY_KEY", DEFAULT_KEY)
    return SynergyServer(host=host, port=port, cert=cert, key=key, log=log,
                         on_start_mirror=on_start_mirror)
