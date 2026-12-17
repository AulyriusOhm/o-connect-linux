"""Découverte SDP (:10150) : répond aux QUERY du téléphone par notre ANNOUNCE.

Porté de `oconnect/protocol/sdp_responder.py` legacy. Seule adaptation : l'entête
`CSP` annonce le port SCP réellement écouté (le legacy annonçait 10151, port mort,
cf. docs/ETAT-CAST.md §« Restes »), et SDP n'a plus de boucle ANNOUNCE vers une IP
de téléphone en dur (cible éventuelle par `DSP_ANNOUNCE_TARGETS`).
"""

from __future__ import annotations

import asyncio
import socket
from typing import Callable, Optional

SDP_PORT = 10150
ACCOUNT_DIGEST = "2fe175"


class SdpResponder:
    def __init__(self, *, device_id: str, device_name: str, device_type: int,
                 local_ip: str, csp_port: int,
                 log: Callable[[str], None],
                 on_query: Optional[Callable[[str], None]] = None) -> None:
        self.device_id = device_id.upper()
        self.device_name = device_name
        self.device_type = int(device_type)
        self.local_ip = local_ip
        self.csp_port = csp_port
        self.dsp_port = SDP_PORT
        self.log = log
        self.on_query = on_query
        self._server: Optional[asyncio.AbstractServer] = None

    def announce(self) -> bytes:
        return (
            f"ANNOUNCE * HTTP/1.1\r\n"
            f'MAN: "sdp/1"\r\n'
            f"NS: scp.device\r\n"
            f"DSP: {self.dsp_port}\r\n"
            f"CSP: {self.csp_port}\r\n"
            f"DMS: 0\r\n"
            f"PDID: {self.device_id}\r\n"
            f"AD: {ACCOUNT_DIGEST}\r\n"
            f"DT: {self.device_type}\r\n"
            f"DN: {self.device_name}\r\n"
            f"VIRTUAL_IP: {self.local_ip}\r\n"
            f"\r\n"
        ).encode()

    async def start(self, host: str, port: int) -> int:
        self._server = await asyncio.start_server(self._handle, host, port)
        self.dsp_port = self._server.sockets[0].getsockname()[1]
        return self.dsp_port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle(self, reader: asyncio.StreamReader,
                      writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername") or ("?", 0)
        try:
            try:
                data = await asyncio.wait_for(reader.read(8192), 8)
            except (asyncio.TimeoutError, OSError):
                data = b""
            if data.startswith(b"QUERY"):
                writer.write(self.announce())
                await writer.drain()
                self.log(f"SDP QUERY de {peer[0]} -> ANNOUNCE ({self.device_name})")
                if self.on_query is not None:
                    try:
                        self.on_query(peer[0])
                    except Exception as exc:  # noqa: BLE001 — un abonné ne casse pas SDP
                        self.log(f"SDP on_query en échec : {exc!r}")
            elif data.startswith(b"SENSELESS"):
                self.log(f"SDP SENSELESS de {peer[0]}")
            elif data:
                self.log(f"SDP requête inconnue de {peer[0]} ({len(data)} o.)")
        except OSError:
            pass
        finally:
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

    async def announce_once(self, host: str, port: int = SDP_PORT) -> bool:
        """Pousse un ANNOUNCE vers `host:port` (fire-and-forget, comme le legacy)."""
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port), 3)
        except (OSError, asyncio.TimeoutError) as exc:
            self.log(f"SDP ANNOUNCE vers {host}:{port} échec : {exc!r}")
            return False
        try:
            writer.write(self.announce())
            await writer.drain()
        except OSError as exc:
            self.log(f"SDP ANNOUNCE vers {host}:{port} échec : {exc!r}")
            return False
        finally:
            writer.close()
        self.log(f"SDP ANNOUNCE envoyé à {host}:{port}")
        return True


def free_port() -> int:
    """Port TCP libre (tests)."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
