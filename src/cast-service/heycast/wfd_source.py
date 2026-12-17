"""Faux source WFD/HeyCast 14.x (pour selftest) : serveur RTSP + RTP/MPEG-TS.

Imite le serveur RTSP du téléphone 14.x (`libheycastcore.so`, fork
`WifiDisplaySource`) tel qu'observé en live (fenêtres 16:05/16:09) : le source
**pilote tout** à la connexion TCP :

    OPTIONS * (CSeq 1)                             -> sink 200 Public
    (la source attend l'OPTIONS * du sink avant son GET_PARAMETER)
    GET_PARAMETER rtsp://localhost/wfd1.0 (noms)   -> sink 200, VALEURS des capacités
    SET_PARAMETER rtsp://localhost/wfd1.0          -> sink 200
        (paramètres négociés + wfd_presentation_URL: rtsp://<tel>:<port>/wfd1.0/streamid=0 none)
    puis le sink enchaîne SETUP (RTP/AVP/UDP;unicast;client_port=P-P+1) et PLAY
    -> RTP/MPEG-TS. Tout GET_PARAMETER/SET_PARAMETER du sink -> 454 Session Not Found
    (comportement réel du fork).
"""

from __future__ import annotations

import asyncio
import re
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PUBLIC = ("org.wfa.wfd1.0, SETUP, TEARDOWN, PLAY, PAUSE, GET_PARAMETER, "
          "SET_PARAMETER, RECONFIG, SET_INPUT_FPS")
SOURCE_UIBC = ("input_category_list=GENERIC,HIDC;generic_cap_list=SingleTouch, "
               "MultiTouch;hidc_cap_list=Keyboard/USB, Keyboard/BT;port=4321")
SINK_REQUIRED = ("wfd_video_formats", "wfd_audio_codecs", "wfd_client_rtp_ports",
                 "wfd_uibc_capability")
PAYLOADER = {"h265": "h265parse", "h264": "h264parse"}


def _parse_params(body: bytes) -> dict:
    out = {}
    for line in body.decode("utf-8", "replace").replace("\r\n", "\n").split("\n"):
        key, sep, value = line.partition(":")
        if sep and key.strip():
            out[key.strip().lower()] = value.strip()
    return out


class WfdSource:
    """Serveur RTSP minimal + émetteur RTP/MPEG-TS (capture H.265/H.264)."""

    def __init__(self, source_file: str, codec: str = "h265", *,
                 host: str = "127.0.0.1", log=print) -> None:
        self.source_file = source_file
        self.codec = codec
        self.host = host
        self.log = log
        self.port = 0
        self.errors: list[str] = []
        self.requests: list[tuple[str, str]] = []
        self.request_statuses: list[int] = []
        self.sink_caps: dict = {}
        self.sink_caps_headers: dict = {}
        self.m1_headers: dict = {}
        self.sink_cseqs: list[int] = []
        self.sink_methods: list[str] = []
        self.sink_rejected: list[str] = []
        self.client_port = 0
        self.transport_mode = "udp"
        self.played = False
        self._server: asyncio.AbstractServer | None = None
        self._sender: subprocess.Popen | None = None
        self._relay = None
        self._writer: asyncio.StreamWriter | None = None
        self._buf = b""
        self._cseq = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._sink_options: asyncio.Event | None = None
        self._closed = False

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._on_client, self.host, 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        self._closed = True
        self._kill_sender()
        if self._writer is not None:
            try:
                self._writer.close()
            except Exception:                              # noqa: BLE001
                pass
            self._writer = None
        if self._server is not None:
            self._server.close()
            try:
                await asyncio.wait_for(self._server.wait_closed(), 2.0)
            except asyncio.TimeoutError:
                pass
            self._server = None

    def _kill_sender(self) -> None:
        if self._sender is not None and self._sender.poll() is None:
            self._sender.terminate()
            try:
                self._sender.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._sender.kill()
        self._sender = None
        if self._relay is not None:
            try:
                self._relay.close()
            except Exception:                              # noqa: BLE001
                pass
            self._relay = None

    # --- RTSP ---------------------------------------------------------------
    async def _on_client(self, reader: asyncio.StreamReader,
                         writer: asyncio.StreamWriter) -> None:
        self._writer = writer
        self._closed = False
        self._sink_options = asyncio.Event()
        driver = asyncio.ensure_future(self._source_handshake())
        try:
            while not self._closed:
                chunk = await reader.read(65536)
                if not chunk:
                    break
                self._buf += chunk
                while True:
                    message = self._pop_message()
                    if message is None:
                        break
                    if message[0] == "response":
                        _, _status, _reason, headers, _body = message
                        fut = self._pending.pop(
                            int(headers.get("cseq", "0") or 0), None)
                        if fut is not None and not fut.done():
                            fut.set_result(message)
                    else:
                        await self._on_request(message)
        except (ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            driver.cancel()
            self._kill_sender()

    def _pop_message(self):
        head_end = self._buf.find(b"\r\n\r\n")
        if head_end < 0:
            return None
        head = self._buf[:head_end].decode("iso-8859-1", "replace")
        lines = head.split("\r\n")
        headers = {}
        for line in lines[1:]:
            key, sep, value = line.partition(":")
            if sep:
                headers[key.strip().lower()] = value.strip()
        length = int(headers.get("content-length", "0") or 0)
        total = head_end + 4 + length
        if len(self._buf) < total:
            return None
        body = self._buf[head_end + 4:total]
        self._buf = self._buf[total:]
        first = lines[0]
        if first.startswith("RTSP/"):
            parts = first.split(" ", 2)
            status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
            return ("response", status, parts[2] if len(parts) > 2 else "",
                    headers, body)
        parts = first.split(" ")
        return ("request", parts[0], parts[1] if len(parts) > 1 else "",
                headers, body)

    async def _reply(self, cseq: str, status: int, headers: dict | None = None,
                     body: bytes = b"") -> None:
        reason = {200: "OK", 400: "Bad Request", 454: "Session Not Found",
                  461: "Unsupported Transport"}.get(status, "OK")
        lines = [f"RTSP/1.0 {status} {reason}", f"CSeq: {cseq}",
                 "Server: fake-wfd-source/1.0"]
        for key, value in (headers or {}).items():
            lines.append(f"{key}: {value}")
        if body:
            lines.append(f"Content-Length: {len(body)}")
        assert self._writer is not None
        self._writer.write(
            ("\r\n".join(lines) + "\r\n\r\n").encode("iso-8859-1") + body)
        await self._writer.drain()

    async def _request(self, method: str, url: str, headers: dict | None = None,
                       body: bytes = b"", timeout: float = 5.0):
        self._cseq += 1
        cseq = self._cseq
        lines = [f"{method} {url} RTSP/1.0", f"CSeq: {cseq}",
                 "Server: fake-wfd-source/1.0"]
        for key, value in (headers or {}).items():
            lines.append(f"{key}: {value}")
        if body:
            lines.append(f"Content-Length: {len(body)}")
        raw = ("\r\n".join(lines) + "\r\n\r\n").encode("iso-8859-1") + body
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self._pending[cseq] = fut
        assert self._writer is not None
        self._writer.write(raw)
        await self._writer.drain()
        try:
            _, status, _reason, resp_headers, resp_body = await asyncio.wait_for(
                fut, timeout)
        except asyncio.TimeoutError:
            self._pending.pop(cseq, None)
            raise
        self.requests.append((method, url.rsplit("/", 1)[-1] if url != "*" else "*"))
        self.request_statuses.append(status)
        return status, resp_headers, resp_body

    def _negotiated_set_parameter(self) -> bytes:
        lines = [
            f"wfd_video_formats: {self.sink_caps.get('wfd_video_formats', '')}",
            f"wfd_audio_codecs: {self.sink_caps.get('wfd_audio_codecs', '')}",
            f"wfd_presentation_URL: rtsp://{self.host}:{self.port}/wfd1.0/"
            "streamid=0 none",
            f"wfd_client_rtp_ports: "
            f"{self.sink_caps.get('wfd_client_rtp_ports', '')}",
            f"wfd_uibc_capability: {SOURCE_UIBC}",
            "Rotation: 0",
        ]
        return ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8")

    async def _source_handshake(self) -> None:
        """Le source pilote : OPTIONS, GET_PARAMETER(noms), SET_PARAMETER négocié."""
        try:
            status, m1_headers, _b = await self._request(
                "OPTIONS", "*", {"Require": "org.wfa.wfd1.0"})
            self.m1_headers = m1_headers
            if status != 200:
                self.errors.append(f"réponse OPTIONS du sink -> {status}")
                return
            try:
                await asyncio.wait_for(self._sink_options.wait(), 3.0)
            except asyncio.TimeoutError:
                self.errors.append("le sink n'a pas envoyé son OPTIONS * : "
                                   "la source reste muette (comportement réel)")
                return
            names = ("wfd_video_formats\r\nwfd_audio_codecs\r\n"
                     "wfd_client_rtp_ports\r\nwfd_uibc_capability\r\n").encode()
            status, cap_headers, body = await self._request(
                "GET_PARAMETER", "rtsp://localhost/wfd1.0",
                {"Content-Type": "text/parameters"}, names)
            if status != 200:
                self.errors.append(f"réponse GET_PARAMETER du sink -> {status}")
                return
            self.sink_caps = _parse_params(body)
            self.sink_caps_headers = cap_headers
            missing = [k for k in SINK_REQUIRED if k not in self.sink_caps]
            if missing:
                self.errors.append(f"capacités sink manquantes : {missing}")
                return
            match = re.search(r"unicast\s+(\d+)",
                              self.sink_caps.get("wfd_client_rtp_ports", ""))
            if match:
                self.client_port = int(match.group(1))
            self.log(f"[fake-wfd] capacités sink reçues : {self.sink_caps}")
            status, _h, _b = await self._request(
                "SET_PARAMETER", "rtsp://localhost/wfd1.0",
                {"Content-Type": "text/parameters"},
                self._negotiated_set_parameter())
            if status != 200:
                self.errors.append(f"réponse SET_PARAMETER du sink -> {status}")
                return
            status, _h, _b = await self._request(
                "SET_PARAMETER", "rtsp://localhost/wfd1.0",
                {"Content-Type": "text/parameters"},
                b"wfd_trigger_method: SETUP\r\n")
            if status != 200:
                self.errors.append(f"réponse trigger SETUP du sink -> {status}")
        except (asyncio.TimeoutError, ConnectionError, OSError) as exc:
            self.errors.append(f"handshake source interrompu : {exc!r}")

    async def _on_request(self, message) -> None:
        _, method, url, headers, body = message
        cseq = headers.get("cseq", "0")
        if cseq.isdigit():
            self.sink_cseqs.append(int(cseq))
        self.sink_methods.append(method)
        session = {"Session": "1;timeout=60"}
        if method == "OPTIONS":
            await self._reply(cseq, 200, {"Public": PUBLIC})
            if self._sink_options is not None:
                self._sink_options.set()
        elif method in ("GET_PARAMETER", "SET_PARAMETER"):
            self.sink_rejected.append(method)
            await self._reply(cseq, 454, session)
        elif method == "SETUP":
            transport = headers.get("transport", "")
            interleaved = re.search(r"interleaved=(\d+)-(\d+)", transport)
            if interleaved and transport.upper().startswith("RTP/AVP/TCP"):
                if not url.endswith("streamid=0"):
                    self.errors.append(f"SETUP invalide : {url} {transport}")
                    await self._reply(cseq, 461)
                    return
                self.transport_mode = "tcp"
                self.client_port = 0
                await self._reply(cseq, 200, {
                    "Transport": f"RTP/AVP/TCP;interleaved="
                                 f"{interleaved.group(1)}-{interleaved.group(2)};",
                    **session})
                return
            match = re.search(r"client_port=(\d+)-(\d+)", transport)
            if not match or not url.endswith("streamid=0"):
                self.errors.append(f"SETUP invalide : {url} {transport}")
                await self._reply(cseq, 461)
                return
            self.transport_mode = "udp"
            self.client_port = int(match.group(1))
            await self._reply(cseq, 200, {
                "Transport": f"RTP/AVP/UDP;unicast;client_port={match.group(1)}-"
                             f"{match.group(2)};server_port=40000-40001",
                **session})
        elif method == "PLAY":
            await self._reply(cseq, 200, {**session, "Range": "npt=now-"})
            self.played = True
            self._start_stream()
        elif method == "TEARDOWN":
            await self._reply(cseq, 200, session)
            self._kill_sender()
        else:
            await self._reply(cseq, 200, session)

    # --- flux RTP/MPEG-TS ---------------------------------------------------
    async def _relay_interleaved(self, data: bytes) -> None:
        if self._writer is None or self._writer.is_closing():
            return
        self._writer.write(b"$" + bytes([0]) + len(data).to_bytes(2, "big") + data)

    async def _start_interleaved_relay(self) -> int:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        sock.setblocking(False)
        loop = asyncio.get_running_loop()

        class Relay(asyncio.DatagramProtocol):
            def __init__(self, sink):
                self.sink = sink

            def datagram_received(self, data, addr):
                asyncio.ensure_future(self.sink._relay_interleaved(data))

        transport, _ = await loop.create_datagram_endpoint(
            lambda: Relay(self), sock=sock)
        self._relay = transport
        return sock.getsockname()[1]

    def _start_stream(self) -> None:
        if self._sender is not None:
            return
        if self.transport_mode == "tcp":
            asyncio.ensure_future(self._stream_tcp())
            return
        if self.client_port <= 0:
            return
        self._spawn(self.client_port)

    async def _stream_tcp(self) -> None:
        relay_port = await self._start_interleaved_relay()
        self._spawn(relay_port)

    def _spawn(self, dest_port: int) -> None:
        parser = PAYLOADER.get(self.codec, "h265parse")
        desc = (f"filesrc location={self.source_file} ! qtdemux ! {parser} "
                f"! mpegtsmux name=mux "
                f"audiotestsrc num-buffers=150 wave=sine "
                f"! audio/x-raw,rate=48000,channels=2 ! avenc_aac ! mux. "
                f"mux. ! rtpmp2tpay ! udpsink host=127.0.0.1 "
                f"port={dest_port}")
        self.log(f"[fake-wfd] PLAY -> gst-launch {desc}")
        self._sender = subprocess.Popen(
            ["gst-launch-1.0", "-q"] + desc.split(),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
