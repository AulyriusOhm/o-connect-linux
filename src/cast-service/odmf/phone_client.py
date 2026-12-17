"""Côté téléphone simulé du protocole ODMF (sockets, auth ECDH, trames u16).

Partagé par `odmf/selftest.py` (plan de contrôle sur `MediaSession` factice) et
`selftest_e2e.py` (chaîne complète avec le vrai `GstMediaSession`).
"""

from __future__ import annotations

import asyncio
import base64
import json

from odmf import auth, commands, framing
from odmf.auth import Identity


class PhoneSocket:
    """Le téléphone vu par le serveur : deux sockets ODMF, auth ECDH, trames u16."""

    def __init__(self, identity: Identity, port: int, bus_id: str) -> None:
        self.identity = identity
        self.port = port
        self.bus_id = bus_id
        self.application_id = "oplus-cast"
        self.odmf_key: bytes | None = None
        self.framer = framing.FrameReader()
        self.transcript: list[tuple[bool, dict]] = []
        self.reader = None
        self.writer = None

    async def open(self) -> None:
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", self.port)

    def close(self) -> None:
        if self.writer is not None:
            self.writer.close()

    async def send(self, message: dict) -> None:
        body = framing.dumps(message)
        if self.odmf_key is not None and message.get("cmd") not in (
                "OdmfAuthResponse", "PairRequest", "ping"):
            body = framing.seal(self.odmf_key, body)
        self.writer.write(framing.frame(body))
        await self.writer.drain()

    async def recv(self, timeout: float = 5.0) -> tuple[bool, dict]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            payload = self.framer.pop()
            if payload is not None:
                encrypted = framing.is_encrypted(payload)
                plain = (framing.unseal([self.odmf_key], payload)[0]
                         if encrypted else payload)
                body = commands.parse(plain)
                self.transcript.append((encrypted, body))
                return encrypted, body
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError(f"{self.bus_id}: rien reçu ({len(self.transcript)} déjà)")
            chunk = await asyncio.wait_for(self.reader.read(65536), remaining)
            if not chunk:
                raise EOFError(f"{self.bus_id}: socket fermé")
            self.framer.feed(chunk)

    async def wait_for(self, key: str, value: str = "", timeout: float = 5.0):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            encrypted, body = await self.recv(max(0.05, deadline - loop.time()))
            if body.get(key) == value:
                return encrypted, body

    def commands_seen(self) -> list[str]:
        return [body.get("cmd") or commands.name(body) for _, body in self.transcript]

    async def authenticate(self, pc: Identity, phone_key: Identity) -> None:
        await self.send({"cmd": "ping"})
        encrypted, body = await self.wait_for("cmd", "OdmfAuthRequest")
        assert encrypted is False, "OdmfAuthRequest doit être en clair"
        assert body["auth_version"] == 1

        shared = phone_key.shared_secret(pc.public_b64)
        timestamp = str(framing.timestamp_meta().decode())
        iv, ciphertext = auth.encrypt(shared, pc.odmf_id, timestamp.encode())
        auth_info = {"public_key": phone_key.public_b64,
                     "iv": base64.b64encode(iv).decode(),
                     "encrypt_cipher": base64.b64encode(ciphertext).decode(),
                     "timestamp": timestamp,
                     "auth_version": 1}
        await self.send({"cmd": "OdmfAuthResponse",
                         "local_user_id": "1234",
                         "local_user_name": "phone",
                         "local_transportbus_id": self.bus_id,
                         "local_application_id": self.application_id,
                         "auth_info": json.dumps(auth_info)})

        encrypted, body = await self.wait_for("cmd", "AuthSuccess")
        assert encrypted is False, "AuthSuccess doit être en clair"
        inner = auth.decrypt(shared, base64.b64decode(body["iv"]),
                             base64.b64decode(body["encrypt_cipher"]),
                             body["timestamp"].encode())
        key_info = json.loads(inner)
        assert base64.b64decode(key_info["id"]) == pc.odmf_id, "id Echo"
        self.odmf_key = base64.b64decode(key_info["key"])
        assert len(self.odmf_key) == 32

    async def pair(self) -> None:
        await self.send({"cmd": "PairRequest"})
        encrypted, _ = await self.wait_for("cmd", "PairSuccess")
        assert encrypted is False, "PairSuccess doit être en clair"

    async def wait_send(self, send_type: str, timeout: float = 5.0) -> tuple:
        """Prochaine trame `send{type:...}` (offer/answer/candidate via `msg`)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            encrypted, body = await self.recv(max(0.05, deadline - loop.time()))
            if body.get("cmd") != "send":
                continue
            inner = commands.parse(body.get("msg")) if body.get("msg") else None
            if (inner or body).get("type") == send_type:
                return encrypted, body, inner

    async def wait_custom(self, command_name: str, timeout: float = 5.0) -> dict:
        """Prochaine `customBroadcast` portant ce `COMMAND`."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            _, body = await self.recv(max(0.05, deadline - loop.time()))
            if body.get("cmd") != "customBroadcast":
                continue
            inner = commands.parse(body["data"]["msg"])
            if commands.name(inner) == command_name:
                return inner

    async def drain(self, seconds: float = 0.25) -> None:
        """Lit tout ce qui est déjà arrivé, puis rend la main."""
        try:
            while True:
                await self.recv(timeout=seconds)
        except TimeoutError:
            return
