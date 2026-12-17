"""Faux source WFD/HeyCast 14.x (pour selftest) : serveur RTSP + RTP/MPEG-TS.

Imite le serveur RTSP du téléphone 14.x (`libheycastcore.so`, fork
`WifiDisplaySource`) : M1 OPTIONS, M3 GET_PARAMETER (paramètres source), M4
SET_PARAMETER (exige les choix du sink, y compris les modes fork
`wfd_pc_display_mode`/`wfd_car_display_mode`/`osc_display_mode`), SETUP
`streamid=0` en `RTP/AVP/UDP;unicast`, PLAY puis flux RTP/MPEG-TS d'une capture.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PUBLIC = ("org.wfa.wfd1.0, SETUP, TEARDOWN, PLAY, PAUSE, GET_PARAMETER, "
          "SET_PARAMETER, RECONFIG, SET_INPUT_FPS")
VIDEO_CAPS = "00 00 01 01 00000040 00000000 00000000 00 0000 0000 00 none none"
AUDIO_CAPS = "LPCM 00000002 00"
REQUIRED_M4 = ("wfd_video_formats", "wfd_audio_codecs", "wfd_client_rtp_ports",
               "wfd_uibc_capability", "wfd_pc_display_mode",
               "wfd_car_display_mode", "osc_display_mode")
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
        self.requests: list[tuple[str, int]] = []
        self.m4_params: dict = {}
        self.client_port = 0
        self.played = False
        self._server: asyncio.AbstractServer | None = None
        self._sender: subprocess.Popen | None = None
        self._writer: asyncio.StreamWriter | None = None

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._on_client, self.host, 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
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

    # --- RTSP ---------------------------------------------------------------
    async def _on_client(self, reader: asyncio.StreamReader,
                         writer: asyncio.StreamWriter) -> None:
        self._writer = writer
        buf = b""
        try:
            while True:
                chunk = await reader.read(65536)
                if not chunk:
                    return
                buf += chunk
                while True:
                    end = buf.find(b"\r\n\r\n")
                    if end < 0:
                        break
                    head = buf[:end].decode("iso-8859-1", "replace")
                    lines = head.split("\r\n")
                    headers = {}
                    for line in lines[1:]:
                        key, sep, value = line.partition(":")
                        if sep:
                            headers[key.strip().lower()] = value.strip()
                    length = int(headers.get("content-length", "0") or 0)
                    if len(buf) < end + 4 + length:
                        break
                    body = buf[end + 4:end + 4 + length]
                    buf = buf[end + 4 + length:]
                    parts = lines[0].split(" ")
                    method, url = parts[0], (parts[1] if len(parts) > 1 else "")
                    await self._on_request(writer, method, url, headers, body)
        except (ConnectionError, OSError, asyncio.CancelledError):
            return
        finally:
            self._kill_sender()

    async def _reply(self, writer: asyncio.StreamWriter, cseq: str, status: int,
                     headers: dict | None = None, body: bytes = b"") -> None:
        reason = {200: "OK", 400: "Bad Request", 454: "Session Not Found",
                  461: "Unsupported Transport"}.get(status, "OK")
        lines = [f"RTSP/1.0 {status} {reason}", f"CSeq: {cseq}",
                 "Server: fake-wfd-source/1.0"]
        for key, value in (headers or {}).items():
            lines.append(f"{key}: {value}")
        if body:
            lines.append(f"Content-Length: {len(body)}")
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("iso-8859-1") + body)
        await writer.drain()

    def _params_body(self) -> bytes:
        lines = [
            f"wfd_video_formats: {VIDEO_CAPS}",
            f"wfd_audio_codecs: {AUDIO_CAPS}",
            "wfd_client_rtp_ports: RTP/AVP/UDP;unicast 19000 0 mode=play",
            f"wfd_presentation_URL: rtsp://{self.host}:{self.port}/wfd1.0/streamid=0 none",
            "wfd_pc_display_mode: 1272 2772",
            "wfd_car_display_mode: 0 0",
            "osc_display_mode: 0",
            "wfd_uibc_capability: input_category_list=GENERIC;"
            "generic_cap_list=SingleTouch;port=4321",
        ]
        return ("\r\n".join(lines) + "\r\n").encode("utf-8")

    async def _on_request(self, writer, method: str, url: str, headers: dict,
                          body: bytes) -> None:
        cseq = headers.get("cseq", "0")
        self.requests.append((method, int(cseq)))
        if method == "OPTIONS":
            await self._reply(writer, cseq, 200, {
                "Public": PUBLIC, "Require": "org.wfa.wfd1.0"})
        elif method == "GET_PARAMETER":
            await self._reply(writer, cseq, 200,
                              {"Content-Type": "text/parameters"},
                              self._params_body())
        elif method == "SET_PARAMETER":
            params = _parse_params(body)
            missing = [key for key in REQUIRED_M4 if key not in params]
            if missing:
                self.errors.append(f"M4 incomplet : {missing}")
                await self._reply(writer, cseq, 400)
                return
            self.m4_params = params
            match = re.search(r"unicast\s+(\d+)", params["wfd_client_rtp_ports"])
            if match:
                self.client_port = int(match.group(1))
            await self._reply(writer, cseq, 200)
        elif method == "SETUP":
            match = re.search(r"client_port=(\d+)-(\d+)", headers.get("transport", ""))
            if not match or not url.endswith("streamid=0"):
                self.errors.append(f"SETUP invalide : {url} {headers.get('transport')}")
                await self._reply(writer, cseq, 461)
                return
            await self._reply(writer, cseq, 200, {
                "Transport": f"RTP/AVP/UDP;unicast;client_port={match.group(1)}-"
                             f"{match.group(2)};server_port=40000-40001",
                "Session": "1;timeout=60"})
        elif method == "PLAY":
            await self._reply(writer, cseq, 200, {"Session": "1;timeout=60",
                                                  "Range": "npt=now-"})
            self.played = True
            self._start_stream()
        elif method == "TEARDOWN":
            await self._reply(writer, cseq, 200, {"Session": "1;timeout=60"})
            self._kill_sender()
        else:
            await self._reply(writer, cseq, 200, {"Session": "1;timeout=60"})

    # --- flux RTP/MPEG-TS ---------------------------------------------------
    def _start_stream(self) -> None:
        if self.client_port <= 0 or self._sender is not None:
            return
        parser = PAYLOADER.get(self.codec, "h265parse")
        desc = (f"filesrc location={self.source_file} ! qtdemux ! {parser} "
                f"! mpegtsmux ! rtpmp2tpay ! udpsink host={self.host} "
                f"port={self.client_port}")
        self.log(f"[fake-wfd] PLAY -> gst-launch {desc}")
        self._sender = subprocess.Popen(
            ["gst-launch-1.0", "-q"] + desc.split(),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
