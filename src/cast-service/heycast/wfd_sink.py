"""Client RTSP WFD/HeyCast 14.x — le PC est le sink, le téléphone le source.

Le téléphone 14.x (`Screencast`/HeyCast 14.0.004, `libheycastcore.so` = fork de
`android::WifiDisplaySource`) ouvre, après le `start_mirror` Synergy (wss 8080), un
serveur RTSP `rtsp://<tel>:7236/wfd1.0` (`org.wfa.wfd1.0`). **Le source pilote tout**
(relevé live des fenêtres 16:05/16:09) :

    source -> sink  OPTIONS * RTSP/1.0 (Require: org.wfa.wfd1.0)          -> 200 Public
    sink -> source  OPTIONS * RTSP/1.0 (Require: org.wfa.wfd1.0, CSeq 1000) -> 200 Public
                    (la source attend NOTRE OPTIONS avant d'envoyer son GET_PARAMETER)
    source -> sink  GET_PARAMETER rtsp://localhost/wfd1.0 (NOMS)          -> 200 text/parameters
                    corps = VALEURS des capacités sink (wfd_video_formats,
                    wfd_audio_codecs, wfd_client_rtp_ports, wfd_uibc_capability…)
    source -> sink  SET_PARAMETER rtsp://localhost/wfd1.0                 -> 200
                    (paramètres négociés + wfd_presentation_URL: … none + Rotation: 0)
    sink -> source  SETUP <wfd_presentation_URL> Transport: RTP/AVP/UDP;unicast;client_port=P-P+1
    sink -> source  PLAY  <wfd_presentation_URL>                          -> RTP/MPEG-TS vers P

Le sink n'envoie NI `GET_PARAMETER` NI `SET_PARAMETER` : le source répond
`454 Session Not Found` + `onDisplayError 2` à tout `GET_PARAMETER` du sink (constaté).
Seul `OPTIONS *` sortant est requis (la source reste muette 14 s sans lui, puis
`-104 Connection reset by peer`). CSeq du sink à partir de 1000, pas de `Session:`
avant la réponse SETUP, jamais de `TEARDOWN` ni de fermeture sur erreur.

Usage :
    source scripts/oc_gst_env.sh
    python3 src/cast-service/heycast/wfd_sink.py --host 192.168.42.10 --port 7236
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

try:
    gi.require_version("GstVideo", "1.0")
    from gi.repository import GstVideo  # noqa: E402
except (ImportError, ValueError):  # pragma: no cover - GStreamer sans GstVideo
    GstVideo = None

from media import pipeline as gst_pipeline  # noqa: E402

USER_AGENT = "oconnect-wfd-sink/1.0"
PUBLIC = ("org.wfa.wfd1.0, SETUP, TEARDOWN, PLAY, PAUSE, GET_PARAMETER, "
          "SET_PARAMETER, RECONFIG, SET_INPUT_FPS")
DEFAULT_VIDEO_FORMAT = ("00 00 01 01 00000040 00000000 00000000 "
                        "00 0000 0000 00 none none")
DEFAULT_AUDIO = "AAC 0000000F 00"
SINK_UIBC = ("input_category_list=GENERIC;generic_cap_list=Keyboard, Mouse, "
             "SingleTouch;hidc_cap_list=none;port=none")
DEFAULT_OSC_MODE = "mode=0;display=1080:2400;dpi=560;fps=30"
CODEC_BY_CAPS = {"video/x-h265": "H265", "video/x-h264": "H264"}
EMBED_TITLE = "O+ Connect"
GEOMETRY_RE = re.compile(r"^(\d+)x(\d+)(?:([+-]\d+)([+-]\d+))?$")


def free_udp_port() -> int:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.bind(("0.0.0.0", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def parse_geometry(text: str | None) -> tuple[int, int, int, int] | None:
    """`WxH+X+Y` ou `WxH` -> `(largeur, hauteur, x, y)` ; None si vide."""
    if text is None or not str(text).strip():
        return None
    match = GEOMETRY_RE.match(str(text).strip())
    if match is None:
        raise ValueError(f"géométrie invalide: {text!r} (attendu WxH+X+Y)")
    width, height, x, y = match.groups()
    return int(width), int(height), int(x or 0), int(y or 0)


def parse_xid(text: str | None) -> int | None:
    if text is None or not str(text).strip():
        return None
    try:
        return int(str(text).strip(), 0)
    except ValueError:
        raise ValueError(f"XID invalide: {text!r}") from None


def _is_wm_frame(xid: int) -> bool:
    """Vrai si `xid` est le cadre décoratif d'un WM (mutter-x11-frames)."""
    try:
        props = subprocess.run(
            ["xprop", "-id", hex(xid), "-notype", "WM_CLASS"],
            capture_output=True, text=True, timeout=2.0).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "mutter-x11-frames" in props


def find_window_by_title(title: str) -> int | None:
    """XID de la fenêtre cliente visible dont le titre exact vaut `title`."""
    pattern = "^" + re.escape(title) + "$"
    try:
        result = subprocess.run(
            ["xdotool", "search", "--onlyvisible", "--name", pattern],
            capture_output=True, text=True, timeout=2.0)
    except (OSError, subprocess.TimeoutExpired):
        return None
    candidates = []
    for token in result.stdout.split():
        try:
            xid = int(token, 0)
        except ValueError:
            continue
        if xid:
            candidates.append(xid)
    for xid in candidates:
        if not _is_wm_frame(xid):
            return xid
    return candidates[0] if candidates else None


class _X11:
    """Géométrie racine d'une fenêtre X11 (Xlib via ctypes, XGetGeometry)."""

    def __init__(self) -> None:
        import ctypes
        self.ctypes = ctypes
        self.lib = ctypes.CDLL("libX11.so.6")
        self.lib.XOpenDisplay.restype = ctypes.c_void_p
        self.lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self.lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
        self.lib.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        self.lib.XDefaultRootWindow.restype = ctypes.c_ulong
        self.lib.XGetGeometry.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)]
        self.lib.XGetGeometry.restype = ctypes.c_int
        self.lib.XTranslateCoordinates.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
            ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_ulong)]
        self.lib.XTranslateCoordinates.restype = ctypes.c_int
        handler = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
        self._handler = handler(lambda _display, _error: 0)
        self.lib.XSetErrorHandler.argtypes = [ctypes.c_void_p]
        self.lib.XSetErrorHandler.restype = ctypes.c_void_p
        self._previous = self.lib.XSetErrorHandler(
            ctypes.cast(self._handler, ctypes.c_void_p))
        self.dpy = self.lib.XOpenDisplay(None)
        if not self.dpy:
            raise RuntimeError("XOpenDisplay échoué")
        self.root = self.lib.XDefaultRootWindow(self.dpy)

    def geometry(self, xid: int) -> tuple[int, int, int, int] | None:
        c = self.ctypes
        root = c.c_ulong()
        x = c.c_int()
        y = c.c_int()
        width = c.c_uint()
        height = c.c_uint()
        border = c.c_uint()
        depth = c.c_uint()
        if not self.lib.XGetGeometry(
                self.dpy, xid, c.byref(root), c.byref(x), c.byref(y),
                c.byref(width), c.byref(height), c.byref(border), c.byref(depth)):
            return None
        dest_x = c.c_int()
        dest_y = c.c_int()
        child = c.c_ulong()
        if not self.lib.XTranslateCoordinates(
                self.dpy, xid, self.root, 0, 0,
                c.byref(dest_x), c.byref(dest_y), c.byref(child)):
            return None
        if width.value <= 0 or height.value <= 0:
            return None
        return (int(width.value), int(height.value),
                int(dest_x.value), int(dest_y.value))

    def close(self) -> None:
        if self.dpy:
            self.lib.XCloseDisplay(self.dpy)
            self.dpy = None
        if self._previous is not None:
            self.lib.XSetErrorHandler(self._previous)
            self._previous = None


class EmbedWindow:
    """Conteneur X11 sans décoration calé sur la fenêtre de l'app (ou géométrie).

    Gtk3/GdkX11 dans un thread dédié (boucle Gtk) : fenêtre transiente de la
    cible, qui suit ses déplacements et redimensionnements.
    """

    def __init__(self, *, target_xid: int | None = None,
                 geometry: tuple[int, int, int, int] | None = None,
                 log=print) -> None:
        self.target_xid = target_xid
        self.geometry = geometry
        self.log = log
        self.xid: int | None = None
        self.error: Exception | None = None
        self._window = None
        self._stop = False
        self._quit = None
        self._glib = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="wfd-embed",
                                        daemon=True)

    def start(self) -> int | None:
        self._thread.start()
        if not self._ready.wait(5.0):
            self.error = RuntimeError("délai dépassé (Gtk)")
            return None
        return None if self.error is not None else self.xid

    def close(self) -> None:
        self._stop = True
        if self._quit is not None and self._glib is not None:
            def quit_idle():
                self._quit()
                return False
            self._glib.idle_add(quit_idle)
        if self._thread.is_alive():
            self._thread.join(2.0)

    def _run(self) -> None:
        x11 = None
        try:
            os.environ["GDK_BACKEND"] = "x11"
            gi.require_version("Gtk", "3.0")
            gi.require_version("Gdk", "3.0")
            gi.require_version("GdkX11", "3.0")
            from gi.repository import Gdk, GdkX11, GLib, Gtk
            display = Gdk.Display.get_default()
            if display is None:
                raise RuntimeError("aucun affichage X11 (GDK_BACKEND=x11)")
            foreign = None
            width, height, x, y = self.geometry or (1, 1, 0, 0)
            x11 = _X11()
            if self.target_xid is not None:
                rect = x11.geometry(self.target_xid)
                if rect is None:
                    raise RuntimeError(
                        f"fenêtre X11 0x{self.target_xid:x} introuvable")
                width, height, x, y = rect
                try:
                    foreign = GdkX11.X11Window.foreign_new_for_display(
                        display, self.target_xid)
                except Exception:                      # noqa: BLE001
                    foreign = None
            window = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
            window.set_title("O+ Connect mirror")
            window.set_decorated(False)
            window.set_skip_taskbar_hint(True)
            window.set_skip_pager_hint(True)
            window.set_accept_focus(False)
            window.set_type_hint(Gdk.WindowTypeHint.UTILITY)
            window.show_all()
            window.resize(width, height)
            window.move(x, y)
            gdk_window = window.get_window()
            if foreign is not None:
                gdk_window.set_transient_for(foreign)
            self._window = window
            self.xid = gdk_window.get_xid()
            self._glib = GLib

            def stop() -> None:
                self._stop = True
                window.destroy()
                Gtk.main_quit()
            self._quit = stop
            display.sync()
            self._ready.set()

            if self.target_xid is not None:
                last = [width, height, x, y]

                def follow() -> bool:
                    if self._stop:
                        return False
                    rect = x11.geometry(self.target_xid)
                    if rect is None:
                        return False
                    if list(rect) != last:
                        last[:] = list(rect)
                        window.resize(rect[0], rect[1])
                        window.move(rect[2], rect[3])
                    return True

                GLib.timeout_add(150, follow)
            Gtk.main()
        except Exception as exc:                       # noqa: BLE001
            self.error = exc
            self._ready.set()
        finally:
            if x11 is not None:
                x11.close()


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


def build_audio_branch(sink_desc: str = "fakesink sync=false"):
    """Branche audio AAC (ADTS) : `aacparse -> avdec_aac -> convert -> resample -> sink`."""
    factories = ["aacparse", "avdec_aac", "audioconvert", "audioresample"]
    elements = []
    for factory in factories:
        element = Gst.ElementFactory.make(factory)
        if element is None:
            raise RuntimeError(f"élément GStreamer absent : {factory}")
        elements.append(element)
    parts = sink_desc.split()
    sink_element = Gst.ElementFactory.make(parts[0], "audiosink")
    if sink_element is None:
        raise RuntimeError(f"sink audio absent : {parts[0]}")
    if parts[0] == "fakesink":
        sink_element.set_property("sync", False)
    try:
        sink_element.set_property("async", False)
    except TypeError:
        pass
    elements.append(sink_element)
    bin_ = Gst.Bin.new("es-aac")
    for element in elements:
        bin_.add(element)
    for previous, current in zip(elements, elements[1:]):
        previous.link(current)
    bin_.add_pad(Gst.GhostPad.new("sink", elements[0].get_static_pad("sink")))
    return bin_, elements[1]


def presentation_url_of(params: dict, host: str, port: int) -> str:
    """URL du flux : `wfd_presentation_URL` du source, sinon convention WFD."""
    raw = params.get("wfd_presentation_url", "")
    token = raw.split()[0] if raw.split() else ""
    return token or f"rtsp://{host}:{port}/wfd1.0/streamid=0"


class WfdSink:
    """Session WFD : signaling RTSP (asyncio) + réception RTP/MP2T -> GStreamer."""

    def __init__(self, host: str, port: int = 7236, *, video_port: int = 0,
                 sink: str = "auto", video_format: str = "", audio_codecs: str = "",
                 transport: str = "udp", connect_timeout: float = 0.0,
                 handshake_timeout: float = 3.0, idr_interval: float = 0.0,
                 audio: str = "auto", embed_app: bool = False,
                 window_xid: int | None = None, embed_title: str = EMBED_TITLE,
                 geometry: tuple[int, int, int, int] | None = None,
                 log=print) -> None:
        self.host = host
        self.port = int(port)
        self.video_port = int(video_port) or free_udp_port()
        self.sink = sink
        self.video_format = video_format
        self.audio_codecs = audio_codecs
        self.transport_mode = transport
        self.connect_timeout = float(connect_timeout)
        self.handshake_timeout = float(handshake_timeout)
        self.idr_interval = float(idr_interval)
        self.audio = audio
        self.embed_app = embed_app
        self.window_xid = window_xid
        self.embed_title = embed_title or EMBED_TITLE
        self.geometry = geometry
        self.log = log
        self._embed: EmbedWindow | None = None
        self._embed_xid: int | None = None
        self._embed_done = False

        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self._buf = b""
        self._cseq = 999
        self._pending: dict[int, asyncio.Future] = {}
        self._session_id = ""
        self._reader_task: asyncio.Task | None = None
        self._source_options: asyncio.Event | None = None
        self._source_asked: asyncio.Event | None = None
        self._source_params_ready: asyncio.Event | None = None
        self._trigger_setup: asyncio.Event | None = None
        self._idr_task: asyncio.Task | None = None

        self.source_params: dict = {}
        self.transport = ""
        self.exchanges: list[tuple[str, str, int]] = []

        self._pipeline = None
        self._bus = None
        self._appsrc = None
        self._pending_rtp: list[bytes] = []
        self._branch = None
        self._codec = ""
        self._width = 0
        self._height = 0
        self.frames = 0
        self.audio_frames = 0
        self.audio_codec = ""
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self._eos = False
        self._closed = False

    # --- capacités du sink --------------------------------------------------
    def sink_capabilities(self) -> dict:
        """Toutes les capacités sont renvoyées en M2, même celles que le source
        ne liste pas dans son GET_PARAMETER (il réclame OSC ROTATES / aes key)."""
        return {
            "wfd_video_formats": self.video_format or DEFAULT_VIDEO_FORMAT,
            "wfd_audio_codecs": self.audio_codecs or DEFAULT_AUDIO,
            "wfd_client_rtp_ports": (
                f"RTP/AVP/UDP;unicast {self.video_port} 0 mode=play"),
            "wfd_uibc_capability": SINK_UIBC,
            "wfd_content_protection": "none",
            "wfd_standby_resume_capability": "supported",
            "osc_display_mode": DEFAULT_OSC_MODE,
            "osc_rotates_with_content": "true",
            "wfd_videosize_capability": "true;",
        }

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
                if self._buf[:1] == b"$":
                    if len(self._buf) < 4:
                        break
                    length = int.from_bytes(self._buf[2:4], "big")
                    if len(self._buf) < 4 + length:
                        break
                    channel = self._buf[1]
                    payload = self._buf[4:4 + length]
                    self._buf = self._buf[4 + length:]
                    if channel == 0:
                        self._on_interleaved_rtp(payload)
                    continue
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
            await self._respond(cseq, 200, {"Public": PUBLIC})
            if self._source_options is not None:
                self._source_options.set()
        elif method == "GET_PARAMETER":
            names = parse_names(body)
            caps = self.sink_capabilities()
            self.log(f"[wfd] << GET_PARAMETER cseq={cseq} noms={names} -> "
                     f"capacités sink en valeurs ({len(caps)})")
            await self._respond(cseq, 200,
                                {"Content-Type": "text/parameters"},
                                encode_params(caps))
            if self._source_asked is not None:
                self._source_asked.set()
        elif method == "SET_PARAMETER":
            params = parse_params(body)
            self.log(f"[wfd] << SET_PARAMETER cseq={cseq} "
                     f"{json.dumps(params, ensure_ascii=False)[:400]}")
            self.source_params.update(params)
            await self._respond(cseq, 200, session)
            trigger = params.get("wfd_trigger_method", "").lower()
            if "teardown" in trigger:
                self._stop_media()
            else:
                if self._source_params_ready is not None:
                    self._source_params_ready.set()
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
        self.log(f"[wfd] >> {method} {url} -> {status} ({len(resp_body)} o)")
        if resp_headers.get("session"):
            self._session_id = resp_headers["session"]
        return status, resp_headers, resp_body

    # --- handshake ----------------------------------------------------------
    async def _connect(self):
        deadline = time.monotonic() + max(0.0, self.connect_timeout)
        while True:
            try:
                return await asyncio.open_connection(self.host, self.port)
            except (ConnectionRefusedError, OSError):
                if time.monotonic() >= deadline:
                    raise
                await asyncio.sleep(0.1)

    async def handshake(self) -> dict:
        self.reader, self.writer = await self._connect()
        # Conteneur prêt avant le PLAY : le flux démarre sans latence côté sink.
        self._prepare_embed()
        self._source_options = asyncio.Event()
        self._source_asked = asyncio.Event()
        self._source_params_ready = asyncio.Event()
        self._trigger_setup = asyncio.Event()
        self._reader_task = asyncio.create_task(self._read_loop())
        self.log(f"[wfd] connecté {self.host}:{self.port}, port RTP local "
                 f"{self.video_port}")

        # 1. La source ouvre : OPTIONS * (CSeq 1) -> 200 Public.
        try:
            await asyncio.wait_for(self._source_options.wait(),
                                   self.handshake_timeout)
        except asyncio.TimeoutError:
            raise RuntimeError("la source n'a pas ouvert par OPTIONS *") from None
        # 2. La source attend NOTRE OPTIONS * avant d'émettre son GET_PARAMETER.
        status, _h, _b = await self._request(
            "OPTIONS", "*", {"Require": "org.wfa.wfd1.0"})
        if status != 200:
            raise RuntimeError(f"OPTIONS * (sink) -> {status}")
        self.log("[wfd] OPTIONS * du sink acquitté, la source enchaîne")
        # 3. OPTIONS + GET_PARAMETER(noms) -> nos capacités en valeurs, puis
        #    SET_PARAMETER(paramètres négociés + wfd_presentation_URL).
        try:
            await asyncio.wait_for(self._source_asked.wait(),
                                   self.handshake_timeout)
        except asyncio.TimeoutError:
            raise RuntimeError("le source n'a pas demandé nos capacités "
                               "(GET_PARAMETER) à temps") from None
        self.log("[wfd] M2/M3 : GET_PARAMETER du source acquitté")
        try:
            await asyncio.wait_for(self._source_params_ready.wait(),
                                   self.handshake_timeout)
        except asyncio.TimeoutError:
            raise RuntimeError("le source n'a pas envoyé ses paramètres "
                               "(SET_PARAMETER) à temps") from None
        url = presentation_url_of(self.source_params, self.host, self.port)
        self.log(f"[wfd] paramètres du source : "
                 f"{json.dumps(self.source_params, ensure_ascii=False)[:400]}")
        self.log(f"[wfd] wfd_presentation_URL = {url}")

        try:
            await asyncio.wait_for(self._trigger_setup.wait(), 1.5)
            self.log("[wfd] trigger SETUP reçu du source")
        except asyncio.TimeoutError:
            self.log("[wfd] pas de trigger SETUP du source : SETUP direct")

        transport_in = ("RTP/AVP/TCP;interleaved=0-1"
                        if self.transport_mode == "tcp" else
                        f"RTP/AVP/UDP;unicast;client_port="
                        f"{self.video_port}-{self.video_port + 1}")
        status, headers, body = await self._request(
            "SETUP", url, {"Transport": transport_in})
        if status != 200 and self.transport_mode == "auto" and not self._closed:
            self.log(f"[wfd] SETUP {transport_in} -> {status} : essai TCP "
                     f"interleaved")
            self.transport_mode = "tcp"
            status, headers, body = await self._request(
                "SETUP", url, {"Transport": "RTP/AVP/TCP;interleaved=0-1"})
        if status != 200:
            raise RuntimeError(f"SETUP -> {status} {body[:120]!r}")
        self.transport = headers.get("transport", "")
        if "TCP" in self.transport.upper():
            self.transport_mode = "tcp"
        elif self.transport or self.transport_mode != "auto":
            self.transport_mode = "udp"
        self.log(f"[wfd] SETUP ok ({self.transport_mode}) : {self.transport}")
        status, _h, body = await self._request("PLAY", url,
                                               {"Range": "npt=now-"})
        if status != 200:
            raise RuntimeError(f"PLAY -> {status} {body[:120]!r}")
        if self.idr_interval > 0:
            self._idr_task = asyncio.create_task(self._idr_loop(url))
        return self.source_params

    async def _idr_loop(self, url: str) -> None:
        """Demande un IDR (source : onSetParameterRequest -> requestIDRFrame)."""
        while not self._closed:
            await asyncio.sleep(self.idr_interval)
            if self._closed:
                return
            try:
                status, _h, _b = await self._request(
                    "SET_PARAMETER", url,
                    {"Content-Type": "text/parameters"},
                    b"wfd_idr_request: 1\r\n", timeout=2.0)
                self.log(f"[wfd] wfd_idr_request -> {status}")
            except Exception as exc:                       # noqa: BLE001
                self.log(f"[wfd] wfd_idr_request échoué : {exc!r}")
                return

    # --- média --------------------------------------------------------------
    def _prepare_embed(self) -> None:
        if self._embed_done:
            return
        self._embed_done = True
        if not Gst.is_initialized():
            Gst.init(None)
        if not (self.embed_app or self.window_xid is not None
                or self.geometry is not None):
            return
        chain = gst_pipeline.sink_chain(self.sink)
        if chain[-1][0] != "glimagesink":
            self.log(f"[wfd] embed ignoré : rendu {chain[-1][0]} (pas de VideoOverlay GL)")
            return
        if GstVideo is None:
            self.warnings.append("embed: GstVideo indisponible")
            self.log("[wfd] embed ignoré : GstVideo indisponible")
            return
        target = self.window_xid
        if target is None and self.embed_app:
            target = find_window_by_title(self.embed_title)
            if target is None:
                self.log(f"[wfd] fenêtre app « {self.embed_title} » introuvable")
        if target is None and self.geometry is None:
            self.log("[wfd] repli fenêtre autonome (glimagesink)")
            return
        embed = EmbedWindow(target_xid=target, geometry=self.geometry, log=self.log)
        xid = embed.start()
        if xid is None:
            self.warnings.append(f"embed: {embed.error!r}")
            self.log(f"[wfd] conteneur X11 indisponible ({embed.error}) : "
                     "repli fenêtre autonome")
            return
        self._embed = embed
        self._embed_xid = xid
        self.log(f"[wfd] miroir embarqué : conteneur 0x{xid:x}"
                 + (f" calé sur fenêtre 0x{target:x}" if target else
                    f" géométrie {self.geometry}"))

    def _attach_embed(self, sink) -> None:
        if self._embed_xid is None or sink is None or GstVideo is None:
            return
        try:
            GstVideo.VideoOverlay.set_window_handle(sink, self._embed_xid)
            GstVideo.VideoOverlay.handle_events(sink, True)
        except Exception as exc:                       # noqa: BLE001
            self.warnings.append(f"embed sink: {exc!r}")
            self.log(f"[wfd] attache VideoOverlay échouée : {exc!r}")
            return
        self.log(f"[wfd] sink vidéo attaché au conteneur 0x{self._embed_xid:x}")

    def _close_embed(self) -> None:
        if self._embed is not None:
            try:
                self._embed.close()
            except Exception:                          # noqa: BLE001
                pass
        self._embed = None
        self._embed_xid = None

    def _attach_demux_pad(self, demux, pad: Gst.Pad) -> None:
        if pad.get_direction() != Gst.PadDirection.SRC:
            return
        caps = pad.get_current_caps() or pad.query_caps(None)
        if caps is None or caps.get_size() == 0:
            return
        name = caps.get_structure(0).get_name()
        if name.startswith("audio/"):
            self._attach_audio(pad, caps)
            return
        codec = CODEC_BY_CAPS.get(name)
        if codec is None:
            self.log(f"[wfd] pad tsdemux ignoré : {name}")
            return
        try:
            branch = gst_pipeline.build_elementary_branch(codec, self.sink)
            self._attach_embed(branch.sink)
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

    def _audio_sink_description(self) -> str:
        if self.sink == "fake" or self.audio == "fake":
            return "fakesink sync=false"
        for factory in ("pulsesink", "pipewiresink", "autoaudiosink"):
            if gst_pipeline.has_element(factory):
                return factory
        return "fakesink sync=false"

    def _attach_audio(self, pad: Gst.Pad, caps: Gst.Caps) -> None:
        if self.audio == "none":
            self.log("[wfd] audio ignoré (--audio none)")
            return
        structure = caps.get_structure(0)
        if structure.get_name() not in ("audio/mpeg", "audio/x-aac"):
            self.log(f"[wfd] audio tsdemux ignoré : {structure.get_name()}")
            return
        try:
            bin_, decoder = build_audio_branch(self._audio_sink_description())
            self._pipeline.add(bin_)
            bin_.sync_state_with_parent()
            result = pad.link(bin_.get_static_pad("sink"))
            if result != Gst.PadLinkReturn.OK:
                raise RuntimeError(f"liaison audio refusée: {result}")
            decoder.get_static_pad("src").add_probe(
                Gst.PadProbeType.BUFFER, self._on_audio_decoded, None)
        except Exception as exc:                           # noqa: BLE001
            self.warnings.append(f"audio: {exc!r}")
            self.log(f"[wfd] audio non monté : {exc!r}")
            return
        self.audio_codec = "AAC"
        self.log(f"[wfd] branche audio AAC montée ({self._audio_sink_description()})")

    def _on_audio_decoded(self, pad, info, user_data=None):
        self.audio_frames += 1
        if self.audio_frames == 1:
            self.log("[wfd] PREMIÈRE TRAME AUDIO DÉCODÉE (AAC)")
        return Gst.PadProbeReturn.OK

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
        self._prepare_embed()
        caps = ("application/x-rtp,media=(string)video,"
                "clock-rate=(int)90000,encoding-name=(string)MP2T")
        if self.transport_mode == "tcp":
            desc = (f"appsrc name=src format=time do-timestamp=true "
                    f"caps=\"{caps}\" ! rtpmp2tdepay name=depay "
                    "! tsdemux name=demux")
        else:
            desc = (f"udpsrc name=src port={self.video_port} "
                    f"buffer-size=8388608 caps=\"{caps}\" "
                    "! rtpmp2tdepay name=depay ! tsdemux name=demux")
        self._pipeline = Gst.parse_launch(desc)
        if self.transport_mode == "tcp":
            self._appsrc = self._pipeline.get_by_name("src")
        demux = self._pipeline.get_by_name("demux")
        demux.connect("pad-added", self._attach_demux_pad)
        self._bus = self._pipeline.get_bus()
        self._pipeline.set_state(Gst.State.PLAYING)
        origin = ("TCP interleaved" if self.transport_mode == "tcp"
                  else f"RTP/MP2T :{self.video_port}")
        self.log(f"[wfd] pipeline {origin} PLAYING (sink={self.sink})")

    def _on_interleaved_rtp(self, payload: bytes) -> None:
        if self._appsrc is None:
            self._pending_rtp.append(payload)
            return
        for data in self._pending_rtp:
            self._appsrc.emit("push-buffer", Gst.Buffer.new_wrapped(bytes(data)))
        self._pending_rtp.clear()
        self._appsrc.emit("push-buffer", Gst.Buffer.new_wrapped(bytes(payload)))

    def _stop_media(self) -> None:
        if self._pipeline is not None:
            try:
                self._pipeline.set_state(Gst.State.NULL)
            except Exception:                              # noqa: BLE001
                pass
            self._pipeline = None
            self._bus = None
        self._close_embed()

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
                self._eos = True

    # --- cycle de vie -------------------------------------------------------
    async def run(self, *, until_frames: int = 1, timeout: float = 25.0) -> dict:
        await self.handshake()
        self._start_media()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._drain_bus()
            if self.frames >= max(1, until_frames) or self.errors:
                break
            if self._eos or self._closed:
                self.log(f"[wfd] session terminée (eos={self._eos}, "
                         f"rtsp_ferme={self._closed}, {self.frames} trames vidéo, "
                         f"{self.audio_frames} trames audio)")
                break
            await asyncio.sleep(0.1)
        return self.stats()

    def stats(self) -> dict:
        return {
            "frames": self.frames,
            "width": self._width,
            "height": self._height,
            "codec": self._codec,
            "audio_codec": self.audio_codec,
            "audio_frames": self.audio_frames,
            "transport": self.transport,
            "transport_mode": self.transport_mode,
            "exchanges": list(self.exchanges),
            "source_params": dict(self.source_params),
            "errors": list(self.errors),
        }

    async def close(self) -> None:
        """Ferme sans TEARDOWN : un TEARDOWN/exception ferme le cast côté tél."""
        self._closed = True
        self._stop_media()
        if self._idr_task is not None:
            self._idr_task.cancel()
        if self._reader_task is not None:
            self._reader_task.cancel()
        if self.writer is not None:
            try:
                self.writer.close()
            except Exception:                              # noqa: BLE001
                pass


async def _amain(args) -> int:
    sink = WfdSink(args.host, args.port, video_port=args.video_port,
                   sink=args.sink, video_format=args.video_format,
                   audio_codecs=args.audio_codecs, transport=args.transport,
                   connect_timeout=args.connect_timeout,
                   idr_interval=args.request_idr, audio=args.audio,
                   embed_app=args.embed_app, window_xid=args.window_xid,
                   embed_title=args.embed_title, geometry=args.geometry,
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
    parser.add_argument("--transport", default="udp",
                        choices=("udp", "tcp", "auto"),
                        help="udp=RTP/AVP/UDP (défaut), tcp=RTP/AVP/TCP;interleaved=0-1, "
                             "auto=UDP puis interleaved si échec")
    parser.add_argument("--video-format", default="")
    parser.add_argument("--audio-codecs", default="")
    parser.add_argument("--until-frames", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=25.0)
    parser.add_argument("--connect-timeout", type=float, default=0.0,
                        help="réessaie la connexion TCP jusqu'à N s (pré-armé)")
    parser.add_argument("--request-idr", type=float, default=0.0, metavar="SEC",
                        help="envoie SET_PARAMETER wfd_idr_request toutes les N s "
                             "(0 = jamais)")
    parser.add_argument("--audio", default=None,
                        choices=("auto", "fake", "none"),
                        help="piste AAC (auto=pulsesink/pipewiresink/autoaudiosink, "
                             "fake=fakesink, none=ignorée ; défaut: WFD_SINK_AUDIO=0 "
                             "-> none, sinon auto)")
    parser.add_argument("--embed-app", action="store_true",
                        help="affiche le miroir dans une fenêtre conteneur X11 sans "
                             "décoration calée sur la fenêtre de l'app (repli fenêtre "
                             "autonome si absente ; env WFD_SINK_EMBED=1)")
    parser.add_argument("--embed-title", default=None,
                        help="titre exact de la fenêtre app à suivre (défaut: "
                             f"WFD_SINK_EMBED_TITLE ou {EMBED_TITLE!r})")
    parser.add_argument("--window-xid", default=None,
                        help="XID X11 (hex|dec) de la fenêtre à suivre "
                             "(défaut: WFD_SINK_WINDOW_XID)")
    parser.add_argument("--geometry", default=None, metavar="WxH+X+Y",
                        help="géométrie fixe du conteneur "
                             "(défaut: WFD_SINK_GEOMETRY)")
    args = parser.parse_args()
    if args.audio is None:
        args.audio = ("none" if os.environ.get("WFD_SINK_AUDIO", "1").strip() == "0"
                      else "auto")
    env = os.environ
    if not args.embed_app:
        args.embed_app = env.get("WFD_SINK_EMBED", "0").strip().lower() not in (
            "", "0", "false", "no", "off")
    args.embed_title = (args.embed_title
                        or env.get("WFD_SINK_EMBED_TITLE", "").strip()
                        or EMBED_TITLE)
    xid_raw = args.window_xid or env.get("WFD_SINK_WINDOW_XID", "").strip() or None
    geometry_raw = args.geometry or env.get("WFD_SINK_GEOMETRY", "").strip() or None
    try:
        args.window_xid = parse_xid(xid_raw)
        args.geometry = parse_geometry(geometry_raw)
    except ValueError as exc:
        parser.error(str(exc))
    return asyncio.run(_amain(args))


if __name__ == "__main__":
    sys.exit(main())
