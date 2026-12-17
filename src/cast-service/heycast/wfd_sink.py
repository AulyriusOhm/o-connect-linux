"""Client RTSP WFD/HeyCast 14.x — le PC est le sink, le téléphone le source.

Le téléphone 14.x (`Screencast`/HeyCast 14.0.004, `libheycastcore.so` = fork de
`android::WifiDisplaySource`) ouvre, après le `start_mirror` Synergy (wss 8080), un
serveur RTSP `rtsp://<tel>:7236/wfd1.0` (`org.wfa.wfd1.0`). Le **source parle en
premier** (relevé live) : à la connexion TCP il envoie

    OPTIONS * RTSP/1.0 (Require: org.wfa.wfd1.0)
    GET_PARAMETER rtsp://localhost/wfd1.0  (noms : wfd_video_formats, wfd_audio_codecs,
                                            wfd_client_rtp_ports, wfd_uibc_capability)

et attend les **valeurs** (capacités du sink) ; toute fermeture ou erreur pendant ce
handshake fait `onDisplayError 2` / tear-down côté téléphone. Séquence du sink :

    réponse 200 à OPTIONS (Public) et à GET_PARAMETER (valeurs des capacités sink)
    GET_PARAMETER rtsp://localhost/wfd1.0   -> paramètres du source
    SET_PARAMETER rtsp://localhost/wfd1.0   -> wfd_video_formats/wfd_audio_codecs/
        wfd_client_rtp_ports/wfd_uibc_capability/wfd_presentation_URL + trigger SETUP
    (attente du trigger SETUP du source, tolérée absente)
    SETUP <wfd_presentation_URL> Transport: RTP/AVP/UDP;unicast;client_port=P-P+1
    PLAY  <wfd_presentation_URL>
    <- RTP/MPEG-TS (video/mp2ts) -> rtpmp2tdepay ! tsdemux ! parse ! décodeur ! sink

Usage :
    source scripts/oc_gst_env.sh
    python3 src/cast-service/heycast/wfd_sink.py --host 192.168.42.10 --port 7236
"""

from __future__ import annotations

import argparse
import asyncio
import json
import socket
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from media import pipeline as gst_pipeline  # noqa: E402

USER_AGENT = "oconnect-wfd-sink/1.0"
PUBLIC = ("org.wfa.wfd1.0, SETUP, TEARDOWN, PLAY, PAUSE, GET_PARAMETER, "
          "SET_PARAMETER, RECONFIG, SET_INPUT_FPS")
DEFAULT_VIDEO_FORMAT = ("00 00 01 01 00000040 00000000 00000000 "
                        "00 0000 0000 00 none none")
DEFAULT_AUDIO = "LPCM 00000002 00"
SINK_UIBC = ("input_category_list=GENERIC;generic_cap_list=SingleTouch, "
             "Keyboard, Mouse;hidc_cap_list=none;port=none")
FORK_KEYS = ("wfd_pc_display_mode", "wfd_car_display_mode", "osc_display_mode",
             "wfd_videosize_capability")
ASKED_PARAMS = ("wfd_video_formats", "wfd_audio_codecs", "wfd_client_rtp_ports",
                "wfd_uibc_capability")
CODEC_BY_CAPS = {"video/x-h265": "H265", "video/x-h264": "H264"}


def free_udp_port() -> int:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.bind(("0.0.0.0", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def parse_params(body: bytes) -> dict:
    """Corps `Content-Type: text/parameters` -> `{clé minuscule: valeur}`."""
    out: dict[str, str] = {}
    text = body.decode("utf-8", "replace").replace("\r\n", "\n")
    for line in text.split("\n"):
        key, sep, value = line.partition(":")
        if sep and key.strip():
            out[key.strip().lower()] = value.strip()
    return out


def parse_names(body: bytes) -> list[str]:
    """Corps d'un `GET_PARAMETER` (noms demandés, un par ligne)."""
    out = []
    for line in body.decode("utf-8", "replace").replace("\r\n", "\n").split("\n"):
        name = line.split(":", 1)[0].strip().lower()
        if name:
            out.append(name)
    return out


def encode_params(values: dict) -> bytes:
    return ("\r\n".join(f"{key}: {value}" for key, value in values.items())
            + "\r\n").encode("utf-8")


def format_m4(params: dict, *, video_port: int, presentation_url: str,
              video_format: str = "", audio_codecs: str = "",
              extra: dict | None = None) -> bytes:
    """Corps du `SET_PARAMETER` (M4) : choix du sink sur les capacités du source."""
    video = video_format or params.get("wfd_video_formats") or DEFAULT_VIDEO_FORMAT
    audio = (audio_codecs or params.get("wfd_audio_codecs", "").split(",")[0].strip()
             or DEFAULT_AUDIO)
    values = {
        "wfd_video_formats": video,
        "wfd_audio_codecs": audio,
        "wfd_client_rtp_ports": f"RTP/AVP/UDP;unicast {video_port} 0 mode=play",
        "wfd_content_protection": "none",
        "wfd_uibc_capability": SINK_UIBC,
        "wfd_presentation_URL": f"{presentation_url} none",
        "wfd_trigger_method": "SETUP",
    }
    for key in FORK_KEYS:
        if params.get(key):
            values[key] = params[key]
    for key, value in (extra or {}).items():
        values[key] = value
    return encode_params(values)


def presentation_url_of(params: dict, host: str, port: int) -> str:
    """URL du flux vidéo : `wfd_presentation_URL` du source, sinon convention WFD."""
    raw = params.get("wfd_presentation_url", "")
    token = raw.split()[0] if raw.split() else ""
    return token or f"rtsp://{host}:{port}/wfd1.0/streamid=0"


class WfdSink:
    """Session WFD : signaling RTSP (asyncio) + réception RTP/MP2T -> GStreamer."""

    def __init__(self, host: str, port: int = 7236, *, video_port: int = 0,
                 sink: str = "auto", video_format: str = "", audio_codecs: str = "",
                 extra_m4: dict | None = None, log=print) -> None:
        self.host = host
        self.port = int(port)
        self.video_port = int(video_port) or free_udp_port()
        self.sink = sink
        self.video_format = video_format
        self.audio_codecs = audio_codecs
        self.extra_m4 = dict(extra_m4 or {})
        self.log = log

        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self._buf = b""
        self._cseq = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._session_id = ""
        self._reader_task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._source_asked: asyncio.Event | None = None
        self._trigger_setup: asyncio.Event | None = None

        self.source_params: dict = {}
        self.source_capabilities: dict = {}
        self.transport = ""
        self.exchanges: list[tuple[str, str, int]] = []

        self._pipeline = None
        self._bus = None
        self._branch = None
        self._codec = ""
        self._width = 0
        self._height = 0
        self.frames = 0
        self.errors: list[str] = []
        self._closed = False

    # --- capacités du sink --------------------------------------------------
    def sink_capabilities(self, names: list[str] | None = None) -> dict:
        values = {
            "wfd_video_formats": self.video_format or DEFAULT_VIDEO_FORMAT,
            "wfd_audio_codecs": self.audio_codecs or DEFAULT_AUDIO,
            "wfd_client_rtp_ports": (
                f"RTP/AVP/UDP;unicast {self.video_port} 0 mode=play"),
            "wfd_uibc_capability": SINK_UIBC,
            "wfd_standby_resume_capability": "supported",
        }
        values.update(self.extra_m4)
        if names:
            wanted = [name for name in names if name in values]
            if wanted:
                return {name: values[name] for name in wanted}
        return values

    # --- RTSP ---------------------------------------------------------------
    async def _read_loop(self) -> None:
        assert self.reader is not None
        while not self._closed:
            try:
                chunk = await self.reader.read(65536)
            except (ConnectionError, OSError, asyncio.CancelledError):
                break
            if not chunk:
                break
            self._buf += chunk
            while True:
                message = self._pop_message()
                if message is None:
                    break
                if message[0] == "response":
                    _, _status, _reason, headers, _body = message
                    fut = self._pending.pop(int(headers.get("cseq", "0") or 0), None)
                    if fut is not None and not fut.done():
                        fut.set_result(message)
                else:
                    await self._on_request(message)
        self._closed = True
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(ConnectionError("session RTSP fermée"))
        self._pending.clear()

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

    async def _respond(self, cseq: str, status: int, headers: dict | None = None,
                       body: bytes = b"") -> None:
        reason = {200: "OK", 400: "Bad Request", 404: "Not Found",
                  454: "Session Not Found", 461: "Unsupported Transport"}.get(
                      status, "OK")
        lines = [f"RTSP/1.0 {status} {reason}", f"CSeq: {cseq}",
                 f"User-Agent: {USER_AGENT}"]
        for key, value in (headers or {}).items():
            lines.append(f"{key}: {value}")
        if body:
            lines.append(f"Content-Length: {len(body)}")
        raw = ("\r\n".join(lines) + "\r\n\r\n").encode("iso-8859-1") + body
        assert self.writer is not None
        self.writer.write(raw)
        await self.writer.drain()

    async def _on_request(self, message) -> None:
        _, method, _url, headers, body = message
        cseq = headers.get("cseq", "0")
        session = {"Session": self._session_id} if self._session_id else {}
        if method == "OPTIONS":
            self.log(f"[wfd] << OPTIONS cseq={cseq}")
            await self._respond(cseq, 200, {"Public": PUBLIC, **session})
        elif method == "GET_PARAMETER":
            names = parse_names(body)
            caps = self.sink_capabilities(names)
            self.log(f"[wfd] << GET_PARAMETER cseq={cseq} noms={names} -> "
                     f"capacités sink ({len(caps)})")
            await self._respond(cseq, 200,
                                {"Content-Type": "text/parameters", **session},
                                encode_params(caps))
            if self._source_asked is not None:
                self._source_asked.set()
        elif method == "SET_PARAMETER":
            text = body.decode("utf-8", "replace")
            params = parse_params(body)
            self.log(f"[wfd] << SET_PARAMETER cseq={cseq} {text[:160]!r}")
            trigger = params.get("wfd_trigger_method", "").lower()
            if "teardown" in trigger:
                await self._respond(cseq, 200, session)
                self._stop_media()
            else:
                await self._respond(cseq, 200, session)
                if "setup" in trigger and self._trigger_setup is not None:
                    self._trigger_setup.set()
        elif method == "TEARDOWN":
            await self._respond(cseq, 200, session)
            self._stop_media()
        else:
            await self._respond(cseq, 200, session)

    async def _request(self, method: str, url: str, headers: dict | None = None,
                       body: bytes = b"", timeout: float = 5.0):
        self._cseq += 1
        cseq = self._cseq
        lines = [f"{method} {url} RTSP/1.0", f"CSeq: {cseq}",
                 f"User-Agent: {USER_AGENT}"]
        if self._session_id:
            lines.append(f"Session: {self._session_id}")
        for key, value in (headers or {}).items():
            lines.append(f"{key}: {value}")
        if body:
            lines.append(f"Content-Length: {len(body)}")
        raw = ("\r\n".join(lines) + "\r\n\r\n").encode("iso-8859-1") + body
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self._pending[cseq] = fut
        assert self.writer is not None
        self.writer.write(raw)
        await self.writer.drain()
        try:
            _, status, _reason, resp_headers, resp_body = await asyncio.wait_for(
                fut, timeout)
        except asyncio.TimeoutError:
            self._pending.pop(cseq, None)
            raise
        self.exchanges.append((method, url if url == "*" else url.rsplit("/", 1)[-1],
                               status))
        self.log(f"[wfd] >> {method} {url} -> {status} ({len(resp_body)} o"
                 f"{', ' + resp_headers.get('transport', '') if resp_headers.get('transport') else ''})")
        if resp_headers.get("session"):
            self._session_id = resp_headers["session"]
        return status, resp_headers, resp_body

    # --- handshake ----------------------------------------------------------
    async def handshake(self) -> dict:
        self.reader, self.writer = await asyncio.open_connection(self.host, self.port)
        self._loop = asyncio.get_running_loop()
        self._source_asked = asyncio.Event()
        self._trigger_setup = asyncio.Event()
        self._reader_task = asyncio.create_task(self._read_loop())
        self.log(f"[wfd] connecté {self.host}:{self.port}, port RTP local "
                 f"{self.video_port}")

        # 1. Le source parle en premier (OPTIONS + GET_PARAMETER) : le lecteur y
        #    répond. On lui laisse la main, puis on interroge ses capacités.
        try:
            await asyncio.wait_for(self._source_asked.wait(), 1.0)
            self.log("[wfd] le source a demandé nos capacités (M1/M2/M3) : répondu")
        except asyncio.TimeoutError:
            self.log("[wfd] source silencieux : OPTIONS sortant (M1)")
            status, _h, _b = await self._request(
                "OPTIONS", "*", {"Require": "org.wfa.wfd1.0"})
            if status != 200:
                raise RuntimeError(f"OPTIONS -> {status}")

        status, _h, body = await self._request(
            "GET_PARAMETER", "rtsp://localhost/wfd1.0",
            {"Content-Type": "text/parameters"},
            ("\r\n".join(ASKED_PARAMS) + "\r\n").encode())
        if status != 200:
            raise RuntimeError(f"GET_PARAMETER -> {status}")
        self.source_capabilities = parse_params(body)
        self.source_params = dict(self.source_capabilities)
        self.log(f"[wfd] réponses GET_PARAMETER du source : "
                 f"{json.dumps(self.source_capabilities, ensure_ascii=False)[:400]}")

        url = presentation_url_of(self.source_params, self.host, self.port)
        m4 = format_m4(self.source_params, video_port=self.video_port,
                       presentation_url=url, video_format=self.video_format,
                       audio_codecs=self.audio_codecs, extra=self.extra_m4)
        self.log(f"[wfd] SET_PARAMETER (M4) : {m4.decode('utf-8', 'replace')!r}")
        status, _h, _b = await self._request(
            "SET_PARAMETER", "rtsp://localhost/wfd1.0",
            {"Content-Type": "text/parameters"}, m4)
        if status != 200:
            raise RuntimeError(f"SET_PARAMETER -> {status}")

        # 2. Le source peut renvoyer un trigger SETUP (sinon on enchaîne).
        try:
            await asyncio.wait_for(self._trigger_setup.wait(), 0.8)
            self.log("[wfd] trigger SETUP reçu du source")
        except asyncio.TimeoutError:
            pass

        transport_in = (f"RTP/AVP/UDP;unicast;client_port="
                        f"{self.video_port}-{self.video_port + 1}")
        status, headers, body = await self._request(
            "SETUP", url, {"Transport": transport_in})
        if status != 200:
            raise RuntimeError(f"SETUP -> {status} {body[:120]!r}")
        self.transport = headers.get("transport", "")
        self.log(f"[wfd] SETUP ok : {self.transport}")
        status, _h, body = await self._request("PLAY", url,
                                               {"Range": "npt=now-"})
        if status != 200:
            raise RuntimeError(f"PLAY -> {status} {body[:120]!r}")
        return self.source_params

    # --- média --------------------------------------------------------------
    def _attach_demux_pad(self, demux, pad: Gst.Pad) -> None:
        if pad.get_direction() != Gst.PadDirection.SRC:
            return
        caps = pad.get_current_caps() or pad.query_caps(None)
        if caps is None or caps.get_size() == 0:
            return
        name = caps.get_structure(0).get_name()
        codec = CODEC_BY_CAPS.get(name)
        if codec is None:
            self.log(f"[wfd] pad tsdemux ignoré : {name}")
            return
        try:
            branch = gst_pipeline.build_elementary_branch(codec, self.sink)
            self._pipeline.add(branch.element)
            branch.element.sync_state_with_parent()
            result = pad.link(branch.element.get_static_pad("sink"))
            if result != Gst.PadLinkReturn.OK:
                raise RuntimeError(f"liaison {pad.get_name()} -> "
                                   f"{branch.element.get_name()} refusée: {result}")
        except Exception as exc:                           # noqa: BLE001
            self.errors.append(f"branche {codec}: {exc!r}")
            self.log(f"[wfd] ERREUR branche {codec}: {exc!r}")
            return
        self._branch = branch
        self._codec = codec
        branch.decoder.get_static_pad("src").add_probe(
            Gst.PadProbeType.BUFFER, self._on_decoded, None)
        self.log(f"[wfd] branche {codec} montée ({branch.element.get_name()})")

    def _on_decoded(self, pad, info, user_data=None):
        self.frames += 1
        if self._width == 0:
            caps = pad.get_current_caps()
            if caps is not None and caps.get_size() > 0:
                structure = caps.get_structure(0)
                if structure.has_field("width") and structure.has_field("height"):
                    _, width = structure.get_int("width")
                    _, height = structure.get_int("height")
                    self._width, self._height = int(width), int(height)
        if self.frames == 1:
            self.log(f"[wfd] PREMIÈRE TRAME DÉCODÉE {self._width}x{self._height} "
                     f"({self._codec})")
        return Gst.PadProbeReturn.OK

    def _start_media(self) -> None:
        if not Gst.is_initialized():
            Gst.init(None)
        desc = (f"udpsrc name=src port={self.video_port} "
                "caps=\"application/x-rtp,media=(string)video,"
                "clock-rate=(int)90000,encoding-name=(string)MP2T\" "
                "! rtpmp2tdepay name=depay ! tsdemux name=demux")
        self._pipeline = Gst.parse_launch(desc)
        demux = self._pipeline.get_by_name("demux")
        demux.connect("pad-added", self._attach_demux_pad)
        self._bus = self._pipeline.get_bus()
        self._pipeline.set_state(Gst.State.PLAYING)
        self.log(f"[wfd] pipeline RTP/MP2T :{self.video_port} PLAYING "
                 f"(sink={self.sink})")

    def _stop_media(self) -> None:
        if self._pipeline is not None:
            try:
                self._pipeline.set_state(Gst.State.NULL)
            except Exception:                              # noqa: BLE001
                pass
            self._pipeline = None
            self._bus = None

    def _drain_bus(self) -> None:
        if self._bus is None:
            return
        while True:
            message = self._bus.pop()
            if message is None:
                return
            if message.type == Gst.MessageType.ERROR:
                err, debug = message.parse_error()
                detail = f"{err.message} ({debug})" if debug else err.message
                self.errors.append(detail)
                self.log(f"[wfd] bus ERROR: {detail}")
            elif message.type == Gst.MessageType.EOS:
                self.log("[wfd] bus EOS")

    # --- cycle de vie -------------------------------------------------------
    async def run(self, *, until_frames: int = 1, timeout: float = 25.0) -> dict:
        await self.handshake()
        self._start_media()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._drain_bus()
            if self.frames >= max(1, until_frames) or self.errors:
                break
            await asyncio.sleep(0.1)
        return self.stats()

    def stats(self) -> dict:
        return {
            "frames": self.frames,
            "width": self._width,
            "height": self._height,
            "codec": self._codec,
            "transport": self.transport,
            "exchanges": list(self.exchanges),
            "source_params": dict(self.source_params),
            "errors": list(self.errors),
        }

    async def close(self) -> None:
        try:
            if self.writer is not None and not self._closed:
                url = presentation_url_of(self.source_params, self.host, self.port)
                try:
                    await self._request("TEARDOWN", url, timeout=1.5)
                except Exception:                          # noqa: BLE001
                    pass
        finally:
            self._closed = True
            self._stop_media()
            if self._reader_task is not None:
                self._reader_task.cancel()
            if self.writer is not None:
                try:
                    self.writer.close()
                except Exception:                          # noqa: BLE001
                    pass


async def _amain(args) -> int:
    extra = {}
    for item in args.extra or []:
        key, _, value = item.partition(":")
        if key:
            extra[key.strip()] = value.strip()
    sink = WfdSink(args.host, args.port, video_port=args.video_port,
                   sink=args.sink, video_format=args.video_format,
                   audio_codecs=args.audio_codecs, extra_m4=extra,
                   log=lambda line: print(line, flush=True))
    try:
        stats = await sink.run(until_frames=args.until_frames,
                               timeout=args.timeout)
    finally:
        await sink.close()
    print("\n=== WFD SINK ===")
    print(json.dumps(stats, indent=2, ensure_ascii=False))
    ok = stats["frames"] >= max(1, args.until_frames) and not stats["errors"]
    print("VERDICT:", "OK" if ok else "ÉCHEC")
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Récepteur WFD/HeyCast 14.x (sink RTSP)")
    parser.add_argument("--host", default="192.168.42.10")
    parser.add_argument("--port", type=int, default=7236)
    parser.add_argument("--video-port", type=int, default=0,
                        help="port UDP local (0 = port libre)")
    parser.add_argument("--sink", default="auto",
                        choices=("auto", "gl", "wayland", "fake"))
    parser.add_argument("--video-format", default="")
    parser.add_argument("--audio-codecs", default="")
    parser.add_argument("--extra", action="append", default=[],
                        metavar="CLE:VALEUR", help="paramètre M4 additionnel")
    parser.add_argument("--until-frames", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=25.0)
    args = parser.parse_args()
    return asyncio.run(_amain(args))


if __name__ == "__main__":
    sys.exit(main())
