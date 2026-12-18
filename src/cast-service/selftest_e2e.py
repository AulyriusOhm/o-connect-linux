"""Chaîne cast complète avec un faux téléphone, sans téléphone physique.

    source scripts/oc_gst_env.sh
    python3 src/cast-service/selftest_e2e.py

Lance le **vrai** `cast-service` (`python3 -m main 1 0`) comme le fait `phoneCast.exe`
avec des sockets isolés dans un dossier temporaire, puis joue le téléphone :

* `cast_service_enable` -> `/tmp/.../identity.json` déjà publié (contrat dsp-service) ;
* `GET /start_mirror?scope=1&params=<base64>}}` sur la socket IPC (forme exacte de
  l'officiel, avec les `}}` parasites) -> cible 1272x2772@60 ;
* deux sockets ODMF (bus vidéo 8 chiffres, bus audio 13 chiffres) sur loopback :
  auth ECDH P-256, `AuthSuccess`, `PairRequest`/`PairSuccess` ;
* offre du PC : `a=group:BUNDLE`, `m=video`, `a=recvonly`, H265, `b=AS:10000` /
  `x-google-min/max-bitrate` ; `SET_PARAMETER` 1272x2772@60 ; `TimeSyncServer` ;
* le téléphone répond (webrtcbin `sendonly`) et envoie un vrai flux H.265 (capture) ;
* le PC décode (`libde265dec`) et émet `onCastSuccess` sur la socket d'événements ;
* `REMOTE_DISCONNECT` du téléphone -> `onCastEnd`, puis arrêt propre (SIGTERM, code 0).

Le port de signalisation par défaut est 7236 s'il est libre (isolé sur 127.0.0.1),
sinon un port éphémère — la pile réelle de @pc-run n'est jamais perturbée.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstWebRTC", "1.0")
gi.require_version("GstSdp", "1.0")
from gi.repository import GLib, Gst, GstSdp, GstWebRTC  # noqa: E402

from media import pipeline as gst_pipeline  # noqa: E402
from media import sdp as sdp_tools  # noqa: E402
from media.selftest import default_source  # noqa: E402
from odmf import commands  # noqa: E402
from odmf.auth import Identity  # noqa: E402
from odmf.phone_client import PhoneSocket  # noqa: E402

RESULTS: list[tuple[bool, str, str]] = []


def check(condition, label: str, detail: str = "") -> bool:
    passed = bool(condition)
    RESULTS.append((passed, label, detail))
    print(("  OK   " if passed else "  FAIL ") + label
          + (f"  [{detail}]" if detail else ""), flush=True)
    return passed


def section(title: str) -> None:
    print(f"\n== {title}", flush=True)


def report() -> int:
    ok = all(passed for passed, _, _ in RESULTS)
    print(("\nSELF-CHECK E2E OK   " if ok else "\nSELF-CHECK E2E ÉCHEC ")
          + f"({len(RESULTS)} vérifications, {sum(1 for r in RESULTS if r[0])} ok)")
    return 0 if ok else 1


# --------------------------------------------------------------- port isolé
def choose_port() -> int:
    forced = os.environ.get("E2E_FAKE_PHONE_PORT")
    if forced:
        return int(forced)
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", 7236))
        return 7236
    except OSError:
        pass
    finally:
        probe.close()
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def free_udp_tcp_port() -> int:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def _has_ipv4(address: str) -> bool:
    """Vrai si cette IPv4 est portée par une interface de l'hôte."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.bind((address, 0))
        return True
    except OSError:
        return False
    finally:
        probe.close()


# --------------------------------------------------------- côté téléphone
class Runner(threading.Thread):
    """Contexte GLib du webrtcbin du faux téléphone (comme `media.session`)."""

    def __init__(self) -> None:
        super().__init__(name="phone-glib", daemon=True)
        self.context = GLib.MainContext.new()
        self.loop: GLib.MainLoop | None = None
        self.ready = threading.Event()

    def run(self) -> None:
        self.context.push_thread_default()
        self.loop = GLib.MainLoop.new(self.context, False)
        self.ready.set()
        self.loop.run()

    def post(self, command) -> None:
        def invoke(*_args):
            try:
                command()
            except Exception:                              # noqa: BLE001
                import traceback
                traceback.print_exc()
            return False

        source = GLib.idle_source_new()
        source.set_callback(invoke)
        source.attach(self.context)
        self.context.wakeup()

    def stop(self) -> None:
        if self.loop is not None:
            self.loop.quit()


def _make(factory: str, **properties) -> Gst.Element:
    element = Gst.ElementFactory.make(factory, None)
    if element is None:
        raise RuntimeError(f"élément introuvable: {factory}")
    for name, value in properties.items():
        element.set_property(name, value)
    return element


class PhoneMedia:
    """Le téléphone : répond à l'offre du PC (`sendonly`), envoie le H.265 et l'OPUS.

    L'offre du PC est `recvonly` (m=audio puis m=video) : on ajoute deux
    transceivers `sendonly` (OPUS puis H265) AVANT `set-remote-description`, sinon
    webrtcbin crée des transceivers `recvonly` et l'answer reste sans média. Les
    chaînes `audiotestsrc ! opusenc ! rtpopuspay` et `filesrc ! qtdemux ! h265parse !
    rtph265pay ! queue` sont montées sur les pads entrants dès qu'ils existent.
    """

    def __init__(self, source: str, runner: Runner, *, on_answer, on_candidate) -> None:
        self.runner = runner
        self.on_answer = on_answer
        self.on_candidate = on_candidate
        self.keep: list = []
        self._attached: set[str] = set()
        self.pipeline = Gst.Pipeline.new("fake-phone")
        self.webrtc = _make("webrtcbin", name="phone-pc")
        self.webrtc.set_property("stun-server", gst_pipeline.STUN_SERVER)
        self.webrtc.set_property("bundle-policy", "max-bundle")
        self.pipeline.add(self.webrtc)

        audio_caps = Gst.Caps.from_string(
            "application/x-rtp,media=audio,encoding-name=OPUS,clock-rate=48000,payload=111")
        video_caps = Gst.Caps.from_string(
            "application/x-rtp,media=video,encoding-name=H265,clock-rate=90000,payload=96;"
            "application/x-rtp,media=video,encoding-name=H264,clock-rate=90000,payload=97")
        self.keep.extend((audio_caps, video_caps))
        self.webrtc.emit("add-transceiver",
                         GstWebRTC.WebRTCRTPTransceiverDirection.SENDONLY, audio_caps)
        self.webrtc.emit("add-transceiver",
                         GstWebRTC.WebRTCRTPTransceiverDirection.SENDONLY, video_caps)

        self.audio = Gst.parse_bin_from_description(
            "audiotestsrc is-live=true wave=silence ! audio/x-raw,rate=48000,channels=2 "
            "! opusenc ! rtpopuspay ! queue", True)
        self.filesrc = _make("filesrc", location=source)
        self.demux = _make("qtdemux")
        self.parser = _make("h265parse")
        self.payloader = _make("rtph265pay", **{"config-interval": -1})
        self.queue = _make("queue")
        self.demux.connect("pad-added", self._on_demux_pad)
        self.webrtc.connect("on-ice-candidate", self._on_ice_candidate)
        self.webrtc.connect("pad-added", self._on_pad_added)
        self.pipeline.set_state(Gst.State.PLAYING)

    # --- answer ------------------------------------------------------------
    def set_remote_offer(self, sdp: str) -> None:
        result, message = GstSdp.SDPMessage.new_from_text(sdp)
        if result != GstSdp.SDPResult.OK:
            raise RuntimeError(f"offre du PC illisible ({result})")
        remote = GstWebRTC.WebRTCSessionDescription.new(
            GstWebRTC.WebRTCSDPType.OFFER, message)

        def apply() -> None:
            self.webrtc.emit(
                "set-remote-description", remote,
                Gst.Promise.new_with_change_func(self._on_remote_set, None, None))

        self.runner.post(apply)

    def _on_remote_set(self, promise, *_args) -> None:
        self.runner.post(lambda: self.webrtc.emit(
            "create-answer", None,
            Gst.Promise.new_with_change_func(self._on_answer_created, None, None)))

    def _on_answer_created(self, promise, *_args) -> None:
        reply = promise.get_reply()
        description = reply.get_value("answer") if reply is not None else None
        if description is None:
            raise RuntimeError("create-answer: aucune réponse")
        self.keep.append(reply)
        self.webrtc.emit("set-local-description", description, Gst.Promise.new())
        self.on_answer(description.sdp.as_text())

    def add_candidate(self, index: int, candidate: str) -> None:
        if candidate:
            self.runner.post(
                lambda: self.webrtc.emit("add-ice-candidate", int(index), candidate))

    # --- média -------------------------------------------------------------
    def _on_demux_pad(self, _demux, pad: Gst.Pad) -> None:
        if pad.get_direction() != Gst.PadDirection.SRC:
            return
        pad.link(self.parser.get_static_pad("sink"))

    def _on_ice_candidate(self, _webrtc, index: int, candidate: str) -> None:
        self.on_candidate(int(index), candidate)

    def _on_pad_added(self, _webrtc, pad: Gst.Pad) -> None:
        if pad.get_direction() != Gst.PadDirection.SINK:
            return
        media = None
        caps = pad.get_current_caps() or pad.query_caps(None)
        if caps is not None and caps.get_size() > 0:
            structure = caps.get_structure(0)
            if structure.has_name("application/x-rtp") and structure.has_field("media"):
                media = structure.get_string("media")
        if media not in ("audio", "video"):
            return
        if media in self._attached:
            return
        self._attached.add(media)
        if media == "audio":
            self.runner.post(lambda: self._attach_audio(pad))
        else:
            self.runner.post(lambda: self._attach_video(pad))

    def _attach_audio(self, pad: Gst.Pad) -> None:
        self.pipeline.add(self.audio)
        result = self.audio.get_static_pad("src").link(pad)
        if result != Gst.PadLinkReturn.OK:
            raise RuntimeError(f"audio -> {pad.get_name()}: {result}")
        self.audio.sync_state_with_parent()

    def _attach_video(self, pad: Gst.Pad) -> None:
        for element in (self.queue, self.payloader, self.parser, self.demux,
                        self.filesrc):
            self.pipeline.add(element)
        self.filesrc.link(self.demux)
        self.parser.link(self.payloader)
        self.payloader.link(self.queue)
        result = self.queue.get_static_pad("src").link(pad)
        if result != Gst.PadLinkReturn.OK:
            raise RuntimeError(f"queue -> {pad.get_name()}: {result}")
        for element in (self.queue, self.payloader, self.parser, self.demux,
                        self.filesrc):
            element.sync_state_with_parent()

    def close(self) -> None:
        self.runner.post(lambda: self.pipeline.set_state(Gst.State.NULL))


# ------------------------------------------------------------ faux téléphone
class FakePhone:
    """Les deux sockets ODMF du téléphone + le média qui répond à l'offre."""

    def __init__(self, identity: Identity, pc: Identity, port: int, media: PhoneMedia):
        self.video = PhoneSocket(identity, port, "12345678")
        self.audio = PhoneSocket(identity, port, "0000000123456")
        self.pc = pc
        self.media = media
        self.loop = asyncio.get_running_loop()

        self.offer_sdp = ""
        self.answer_sdp = ""
        self.set_parameters: list[dict] = []
        self.timesync: dict | None = None
        self.candidates_pc = 0
        self.candidates_phone = 0
        self.pc_candidates: list[str] = []
        self.pending_candidates: list[tuple[int, str]] = []
        self.offer_seen = asyncio.Event()
        self.set_parameter_seen = asyncio.Event()
        self.answer_sent = asyncio.Event()

    async def connect(self) -> None:
        await self.video.open()
        await self.audio.open()

    async def handshake(self) -> None:
        await self.video.authenticate(self.pc, self.video.identity)
        await self.audio.authenticate(self.pc, self.audio.identity)
        await self.video.pair()
        await self.audio.pair()

    def start(self) -> None:
        self.tasks = [asyncio.ensure_future(self._pump(self.video)),
                      asyncio.ensure_future(self._pump(self.audio))]

    async def stop(self) -> None:
        for task in getattr(self, "tasks", []):
            task.cancel()
        self.video.close()
        self.audio.close()

    # --- envois (depuis un thread GStreamer -> boucle asyncio) -------------
    def send_phone_candidate(self, index: int, candidate: str) -> None:
        mids = [line[6:] for line in self.answer_sdp.splitlines()
                if line.startswith("a=mid:")]
        mid = mids[index] if index < len(mids) else ("audio0" if index == 0 else "video0")
        message = {"cmd": "send", "msg": json.dumps(
            {"type": "candidate", "id": mid, "label": index,
             "candidate": candidate}, separators=(",", ":"))}
        self.loop.call_soon_threadsafe(
            lambda: asyncio.ensure_future(self._send(self.video, message)))
        self.candidates_phone += 1

    def send_phone_answer(self, sdp: str) -> None:
        self.answer_sdp = sdp
        message = {"cmd": "send", "msg": json.dumps(
            {"type": "answer", "sdp": sdp}, separators=(",", ":"))}
        self.loop.call_soon_threadsafe(
            lambda: asyncio.ensure_future(self._send_answer(message)))

    async def _send(self, link: PhoneSocket, message: dict) -> None:
        try:
            await link.send(message)
        except (ConnectionError, OSError, RuntimeError):
            pass

    async def _send_answer(self, message: dict) -> None:
        await self._send(self.video, message)
        self.answer_sent.set()

    async def send_remote_disconnect(self, reason: str = "Source Release") -> None:
        await self.video.send({"cmd": "customBroadcast", "data": {"msg": json.dumps(
            {"COMMAND": "REMOTE_DISCONNECT", "error": reason})}})

    # --- lecture ------------------------------------------------------------
    async def _pump(self, link: PhoneSocket) -> None:
        while True:
            try:
                _, body = await link.recv(timeout=120)
            except (EOFError, ConnectionError, OSError, asyncio.IncompleteReadError):
                return
            except asyncio.CancelledError:
                return
            except TimeoutError:
                continue
            try:
                await self._on_frame(link, body)
            except Exception:                              # noqa: BLE001
                import traceback
                traceback.print_exc()

    async def _on_frame(self, link: PhoneSocket, body: dict) -> None:
        cmd = body.get("cmd")
        if cmd == "send":
            inner = commands.parse(body.get("msg")) if body.get("msg") else body
            if not isinstance(inner, dict):
                return
            kind = inner.get("type")
            if kind == "offer":
                self.offer_sdp = inner.get("sdp") or ""
                self.media.set_remote_offer(self.offer_sdp)
                for index, candidate in self.pending_candidates:
                    self.media.add_candidate(index, candidate)
                self.pending_candidates.clear()
                self.offer_seen.set()
            elif kind == "candidate":
                self.candidates_pc += 1
                index = int(inner.get("label", 0) or 0)
                candidate = str(inner.get("candidate") or "")
                self.pc_candidates.append(candidate)
                if self.offer_sdp:
                    self.media.add_candidate(index, candidate)
                else:
                    self.pending_candidates.append((index, candidate))
        elif cmd == "customBroadcast":
            data = body.get("data")
            message = data.get("msg") if isinstance(data, dict) else data
            inner = commands.parse(message) if message is not None else None
            if not isinstance(inner, dict):
                return
            name = commands.name(inner)
            if name == "SET_PARAMETER":
                self.set_parameters.append(inner)
                self.set_parameter_seen.set()
        elif cmd == "TimeSyncServer":
            self.timesync = dict(body)


# --------------------------------------------------------------------- IPC
async def ipc_get(path: str, target: str) -> tuple[int, dict]:
    reader, writer = await asyncio.open_unix_connection(path)
    head = (f"GET {target} HTTP/1.1\r\nHost: localhost\r\n"
            f"Content-Length: 0\r\nConnection: close\r\n\r\n")
    writer.write(head.encode("iso-8859-1"))
    await writer.drain()
    raw = await reader.read()
    writer.close()
    head_bytes, _, payload = raw.partition(b"\r\n\r\n")
    status = int(head_bytes.split(b" ")[1])
    return status, json.loads(payload)


def start_mirror_target(params: dict) -> str:
    encoded = base64.b64encode(
        json.dumps(params, separators=(",", ":")).encode()).decode()
    return "/start_mirror?scope=1&params=" + encoded + "}}"


# ------------------------------------------------------------------ events
async def connect_unix(path: str, timeout: float = 15.0):
    deadline = time.monotonic() + timeout
    last: Exception | None = None
    while time.monotonic() < deadline:
        try:
            return await asyncio.open_unix_connection(path)
        except (FileNotFoundError, ConnectionRefusedError, OSError) as exc:
            last = exc
            await asyncio.sleep(0.05)
    raise TimeoutError(f"{path} injoignable: {last}")


class EventLog:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []
        self.ready = asyncio.Event()
        self.success = asyncio.Event()
        self.end = asyncio.Event()
        self.front_windows = asyncio.Event()
        self.audio_output = asyncio.Event()
        self.front_windows_body: dict = {}
        self.audio_output_body: dict = {}

    async def run(self, path: str) -> None:
        reader, writer = await connect_unix(path)
        self.writer = writer
        while True:
            line = await reader.readline()
            if not line:
                return
            message = json.loads(line)
            name = message.get("event", "")
            body = commands.parse(message.get("msg") or "{}") or {}
            self.events.append((name, body))
            print(f"  event {name} {json.dumps(body, separators=(',', ':'))}",
                  flush=True)
            if name == "cast_service_enable":
                self.ready.set()
            elif name == "onCastSuccess":
                self.success.set()
            elif name == "onCastEnd":
                self.end.set()
            elif name == "onShowFrontWindows":
                self.front_windows_body = body
                self.front_windows.set()
            elif name == "onAudioOutputChanged":
                self.audio_output_body = body
                self.audio_output.set()

    def names(self) -> list[str]:
        return [name for name, _ in self.events]


# --------------------------------------------------------------------- run
def child_env(tmpdir: Path, port: int, timesync_port: int, sink: str) -> dict:
    env = dict(os.environ)
    env.pop("ODMF_AUTH", None)
    env.update({
        "CAST_IPC_SOCKET": str(tmpdir / "cast-ipc.sock"),
        "CAST_EVENT_SOCKET": str(tmpdir / "cast-event.sock"),
        "CAST_IDENTITY_KEY": str(tmpdir / "identity.pem"),
        "CAST_IDENTITY_ID": str(tmpdir / "identity.id"),
        "CAST_IDENTITY_PUBLISH": str(tmpdir / "identity.json"),
        "CAST_SIGNALING_PORT": str(port),
        "CAST_SIGNALING_HOST": "127.0.0.1",
        "CAST_TIMESYNC_PORT": str(timesync_port),
        "CAST_MEDIA_SINK": sink,
        "CAST_LOG_LEVEL": "INFO",
        "OC_EMULATOR_CAST_TRIGGER": "0",
        "SYNERGY_TRIGGER_FILE": str(tmpdir / "synergy-trigger.json"),
    })
    return env


async def run(args) -> int:
    tmpdir = Path(tempfile.mkdtemp(prefix="cast-e2e-"))
    port = args.port or choose_port()
    timesync_port = free_udp_tcp_port()
    log_path = tmpdir / "cast-service.log"
    env = child_env(tmpdir, port, timesync_port, args.sink)

    print(f"GStreamer {Gst.version_string()}")
    print(f"faux téléphone : signalisation 127.0.0.1:{port}, source {args.source}")
    print(f"dossier isolé  : {tmpdir}")

    section("(a) configuration réelle : bind LAN et port 7236")
    clean = {key: value for key, value in os.environ.items() if not key.startswith("CAST_")}
    probe = subprocess.run(
        [sys.executable, "-c",
         "import config; print(config.SIGNALING_HOST, config.SIGNALING_PORT, "
         "config.IDENTITY_PUBLISH_PATH)"],
        cwd=str(ROOT), env=clean, capture_output=True, text=True)
    check(probe.returncode == 0 and probe.stdout.split()[:2] == ["0.0.0.0", "7236"],
          "défauts : CAST_SIGNALING_HOST=0.0.0.0, CAST_SIGNALING_PORT=7236",
          probe.stdout.strip() or probe.stderr.strip()[:120])
    check(probe.stdout.strip().split()[-1:] == ["/tmp/oplus-cast-identity.json"],
          "identité publiée dans /tmp/oplus-cast-identity.json")

    section("(b) démarrage du vrai cast-service (sous-processus isolé)")
    with open(log_path, "wb") as log_handle:
        child = subprocess.Popen(
            [sys.executable, "-m", "main", "1", "0"], cwd=str(ROOT), env=env,
            stdout=log_handle, stderr=subprocess.STDOUT)
    events = EventLog()
    events_task = asyncio.ensure_future(events.run(env["CAST_EVENT_SOCKET"]))
    runner: Runner | None = None
    media: PhoneMedia | None = None
    phone: FakePhone | None = None
    code = None
    try:
        try:
            await asyncio.wait_for(events.ready.wait(), 20)
            ready = True
        except asyncio.TimeoutError:
            ready = False
        check(ready, "événement cast_service_enable reçu", str(events.names()))
        log_text = log_path.read_text(errors="replace")
        check(f"signalisation 127.0.0.1:{port}" in log_text,
              "serveur de signalisation lié sur le port du test",
              next((l for l in log_text.splitlines() if "signalisation" in l), "")[-90:])

        identity_file = Path(env["CAST_IDENTITY_PUBLISH"])
        published = None
        if ready and identity_file.is_file():
            published = json.loads(identity_file.read_text())
        check(published is not None and published.get("auth_version") == 1
              and bool(published.get("id")) and bool(published.get("public_key")),
              "identité publiée AVANT cast_service_enable (contrat dsp-service)",
              str(published)[:80])
        if published:
            key = Identity.load_or_create(env["CAST_IDENTITY_KEY"], env["CAST_IDENTITY_ID"])
            check(published["id"] == key.id_b64
                  and published["public_key"] == key.public_b64,
                  "identité publiée = clé privée du service (même paire P-256)")
            publish_at = log_text.find("identité publiée")
            ready_at = log_text.find("cast-service prêt")
            check(0 <= publish_at < ready_at,
                  "logs : identité publiée puis cast-service prêt",
                  f"{publish_at} < {ready_at}")
            pc_identity = key
        else:
            pc_identity = Identity.generate()

        # ------------------------------------------------ /start_mirror (IPC)
        section("(c) /start_mirror sur la socket IPC (forme officielle avec }})")
        target = start_mirror_target({
            "deviceId": "FAKEPHONE01", "phone_width": 1272, "phone_height": 2772,
            "image_quality": "auto", "audio_output_source": 0, "theme": "LIGHT",
            "component_name": "", "application_name": "", "cast_mode": 0,
            "welt_auto_hide": True, "show_front_windows": False,
            "shortcut_key": {"screen_control": "Alt+W"}, "notify_key": "nkey",
            "mirage_from": 1,
            "main_window_bounds": {"x": 0, "y": 0, "width": 1280, "height": 720,
                                   "is_focus": True},
            "current_language": "fr-FR", "is_same_account": True, "version": "17.100.10",
        })
        status, reply = await ipc_get(env["CAST_IPC_SOCKET"], target)
        data = reply.get("data") or {}
        check(status == 200 and reply.get("status") == 200
              and data.get("width") == 1272 and data.get("height") == 2772
              and data.get("fps") == 60,
              "/start_mirror -> 200, cible 1272x2772@60", json.dumps(data))
        check(data.get("audio_output_source") == 0 and data.get("cast_mode") == 0
              and data.get("welt_auto_hide") is True
              and data.get("show_front_windows") is False,
              "B13 : clés de /start_mirror lues et renvoyées (audio PC, mode, auto-hide)",
              json.dumps({k: data.get(k) for k in (
                  "audio_output_source", "cast_mode", "welt_auto_hide",
                  "show_front_windows")}))
        log_text = log_path.read_text(errors="replace")
        check("audio_output_source=0" in log_text and "cast_mode=0" in log_text
              and "welt_auto_hide=True" in log_text,
              "B13 : /start_mirror journalise les clés auparavant ignorées",
              next((l.strip() for l in log_text.splitlines()
                    if "/start_mirror device=" in l), "")[-160:])
        sig_path = Path(env["SYNERGY_TRIGGER_FILE"])
        check(sig_path.exists(),
              "signal canal B déposé pour dsp-service (fichier trigger)", str(sig_path))
        sig = json.loads(sig_path.read_text()) if sig_path.exists() else {}
        check(sig.get("event") == "start_mirror"
              and sig.get("source") == "cast-service"
              and (sig.get("params") or {}).get("deviceId") == "FAKEPHONE01",
              "signal canal B : start_mirror/deviceId", json.dumps(sig)[:160])

        # ------------------------------------------------------- faux téléphone
        section("(d) sockets ODMF loopback, auth ECDH, PairSuccess")
        phone_key = Identity.generate()
        media: PhoneMedia | None = None

        def on_answer(sdp: str) -> None:
            phone.send_phone_answer(sdp)

        def on_candidate(index: int, candidate: str) -> None:
            phone.send_phone_candidate(index, candidate)

        runner = Runner()
        runner.start()
        runner.ready.wait(5)
        media = PhoneMedia(args.source, runner,
                           on_answer=on_answer, on_candidate=on_candidate)
        phone = FakePhone(phone_key, pc_identity, port, media)
        await phone.connect()
        await phone.handshake()
        check(len(phone.video.odmf_key or b"") == 32
              and len(phone.audio.odmf_key or b"") == 32,
              "auth ECDH P-256 OK sur les 2 bus (odmf_key 32 o)")
        check("PairSuccess" in phone.video.commands_seen()
              and "PairSuccess" in phone.audio.commands_seen(),
              "PairRequest -> PairSuccess sur les 2 bus")
        phone.start()

        try:
            await asyncio.wait_for(phone.offer_seen.wait(), 15)
            offer = phone.offer_sdp
        except asyncio.TimeoutError:
            offer = ""
        check(bool(offer), "offre WebRTC reçue du PC",
              f"{len(offer)} o" if offer else str(phone.video.commands_seen()[-6:]))
        if offer:
            lines = offer.splitlines()
            check("a=group:BUNDLE" in offer, "offre avec a=group:BUNDLE (max-bundle)")
            check(sdp_tools.media_kinds(offer) == ["audio", "video"],
                  "F13 : audio_output_source=0 (PC) -> offre m=audio puis m=video",
                  str(sdp_tools.media_kinds(offer)))
            directions = sdp_tools.directions(offer)
            check(directions.get("video") == "recvonly"
                  and directions.get("audio") == "recvonly",
                  "m=audio et m=video recvonly", json.dumps(directions))
            check(any(l.startswith("a=rtpmap:111 OPUS/48000") for l in lines),
                  "transceiver audio OPUS/48000 payload 111",
                  str([l for l in lines if "opus" in l.lower()][:2]))
            check("a=rtpmap:96 H265/90000" in offer and "b=AS:10000" in offer
                  and "a=x-google-min-bitrate:10000" in offer
                  and "a=x-google-max-bitrate:10000" in offer,
                  "H265 + plage de débit 2K (b=AS:10000, x-google-min/max-bitrate)")
            check("a=rtcp-mux-only" not in offer
                  and any(l.startswith("a=rtcp-mux") and l.strip() == "a=rtcp-mux"
                          for l in lines),
                  "a=rtcp-mux seul (pas de a=rtcp-mux-only)")
            check(any(l.startswith("a=ice-ufrag:") for l in lines)
                  and any(l.startswith("a=fingerprint:sha-256") for l in lines),
                  "ICE + DTLS : ice-ufrag et fingerprint présents")
            check(not offer.endswith("\r\n\r\n") and offer.endswith("\r\n"),
                  "B6 : SDP local sans ligne vide finale (un seul séparateur)")

        try:
            await asyncio.wait_for(phone.set_parameter_seen.wait(), 10)
        except asyncio.TimeoutError:
            pass
        check(bool(phone.set_parameters)
              and phone.set_parameters[0] == {
                  "COMMAND": "SET_PARAMETER", "width": 1272, "height": 2772,
                  "fps": 60, "rotatesWithContent": True,
                  "foldRotatesWithContent": False},
              "SET_PARAMETER 1272x2772@60 reçu du PC (customBroadcast chiffré)",
              json.dumps(phone.set_parameters[:1]))

        section("(e) réponse du téléphone -> décodage H265 -> onCastSuccess")
        try:
            await asyncio.wait_for(phone.answer_sent.wait(), 10)
        except asyncio.TimeoutError:
            pass
        answer = phone.answer_sdp
        answer_lines = [l for l in answer.splitlines()
                        if l.startswith(("m=", "a=send", "a=recv", "a=mid", "a=rtpmap"))]
        check("a=sendonly" in answer and "m=video" in answer
              and "a=mid:video1" in answer and "m=audio" in answer,
              "answer du téléphone : m=audio + m=video a=sendonly (mid audio0/video1)",
              str(answer_lines))

        try:
            await asyncio.wait_for(events.success.wait(), args.timeout)
            success = True
        except asyncio.TimeoutError:
            success = False
        log_text = log_path.read_text(errors="replace")
        check(success, "onCastSuccess émis sur la socket d'événements",
              str(events.names()[-4:]))
        check("première trame décodée (1272x2772)" in log_text,
              "première trame H265 décodée 1272x2772",
              next((l.strip() for l in log_text.splitlines()
                    if "première trame décodée" in l), "")[-100:])
        render = next((l.strip() for l in log_text.splitlines()
                       if "branche vidéo" in l), "")
        print(f"  rendu PC : {render[-140:]}", flush=True)
        check("branche vidéo H265" in render
              and ("glimagesink" in render or "waylandsink" in render
                   or "fakesink" in render),
              "branche vidéo montée (glimagesink/waylandsink, fakesink si sans écran)")
        audio_render = next((l.strip() for l in log_text.splitlines()
                             if "branche audio" in l), "")
        print(f"  audio PC : {audio_render[-140:]}", flush=True)
        check("première trame audio décodée (OPUS -> PCM)" in log_text,
              "F13 : première trame audio OPUS décodée/routée vers la sortie PC",
              audio_render[-120:])
        check("branche audio" in audio_render and "rtpopusdepay" in audio_render,
              "branche audio montée (rtpopusdepay -> opusdec -> sortie PC)",
              audio_render[-120:])
        check("MEDIA STATS (consult" in log_text and "frames=" in log_text,
              "B7 : MediaStats (frames/fps/bitrate) journalisés au consult",
              next((l.strip() for l in log_text.splitlines()
                    if "MEDIA STATS" in l), "")[-120:])
        check("bascule #" in log_text and "ice-connection-state:" in log_text,
              "B7 : bascules ice-connection-state comptées",
              next((l.strip() for l in log_text.splitlines()
                    if "ice-connection-state:" in l), "")[-120:])
        check(phone.candidates_pc > 0 and phone.candidates_phone > 0,
              "candidats ICE échangés dans les deux sens",
              f"pc={phone.candidates_pc} phone={phone.candidates_phone}")
        lan_hosts = [c for c in phone.pc_candidates
                     if " typ host" in c and " UDP " in c.upper()
                     and " 127." not in c and " fe80:" not in c]
        check(bool(lan_hosts), "candidats ICE du PC : au moins un host IPv4 non loopback",
              str(lan_hosts[:2]))
        check(all(sdp_tools.is_useful_ice_candidate(c) for c in phone.pc_candidates),
              "B7 : seuls les candidats IPv4 UDP host/srflx sont annoncés (ni IPv6 ni TCP)",
              str(phone.pc_candidates))
        check("CANDIDATE local filtré" in log_text,
              "B7 : candidats IPv6/TCP/loopback filtrés et journalisés")
        if _has_ipv4("192.168.42.1"):
            check(any(" 192.168.42.1 " in c for c in phone.pc_candidates),
                  "candidat ICE sur l'IP LAN 192.168.42.1 annoncé au téléphone")
        check(phone.timesync is not None
              and phone.timesync.get("time_sync_server_ip") in ("127.0.0.1", "0.0.0.0")
              and phone.timesync.get("time_sync_server_port") == timesync_port,
              "TimeSyncServer annoncé après PairSuccess",
              json.dumps(phone.timesync))

        section("(f) B11/B13 : routes chaudes de l'UI 16.0.33 + audio PC/téléphone")
        status, reply = await ipc_get(
            env["CAST_IPC_SOCKET"],
            "/change_welt_auto_hide?scope=1&params="
            + base64.b64encode(json.dumps({"weltAutoHide": False}).encode()).decode())
        check(status == 200 and (reply.get("data") or {}).get("weltAutoHide") is False,
              "/change_welt_auto_hide {weltAutoHide:false} -> 200", json.dumps(reply))
        status, reply = await ipc_get(
            env["CAST_IPC_SOCKET"],
            "/change_show_front_windows?scope=1&params="
            + base64.b64encode(json.dumps({"showFrontWindows": True}).encode()).decode())
        check(status == 200 and (reply.get("data") or {}).get("showFrontWindows") is True,
              "/change_show_front_windows {showFrontWindows:true} -> 200", json.dumps(reply))
        try:
            await asyncio.wait_for(events.front_windows.wait(), 5)
            showed = True
        except asyncio.TimeoutError:
            showed = False
        check(showed and events.front_windows_body == {"showFrontWindows": True},
              "onShowFrontWindows émis avec {showFrontWindows:true} vers l'UI",
              str(events.front_windows_body) + " " + str(events.names()[-3:]))
        status, reply = await ipc_get(
            env["CAST_IPC_SOCKET"],
            "/change_audio_output?scope=1&params="
            + base64.b64encode(json.dumps({"audio_output_source": 1}).encode()).decode())
        try:
            await asyncio.wait_for(events.audio_output.wait(), 5)
            audio_evt = True
        except asyncio.TimeoutError:
            audio_evt = False
        check(status == 200 and (reply.get("data") or {}).get("audio_output_source") == 1
              and audio_evt and events.audio_output_body == {"audio_output_source": 1},
              "F13 : /change_audio_output 1 -> 200 + onAudioOutputChanged",
              json.dumps(reply) + " " + str(events.audio_output_body))
        check("première trame audio décodée" in log_path.read_text(errors="replace"),
              "F13 : trame audio effectivement décodée pendant la session")

        section("(g) fin de session : REMOTE_DISCONNECT -> onCastEnd")
        await phone.send_remote_disconnect()
        try:
            await asyncio.wait_for(events.end.wait(), 8)
            ended = True
        except asyncio.TimeoutError:
            ended = False
        check(ended, "REMOTE_DISCONNECT -> onCastEnd", str(events.names()[-4:]))
        await asyncio.sleep(0.2)
        status, reply = await ipc_get(env["CAST_IPC_SOCKET"], "/stop_all_cast?scope=1&params=e30=")
        check(status == 200 and (reply.get("data") or {}).get("closed") == 0,
              "/stop_all_cast après fin : 0 session restante", json.dumps(reply.get("data")))
        log_text = log_path.read_text(errors="replace")
        check("SESSION FIN" in log_text and "erreur média" not in log_text,
              "session média fermée sans erreur (ni onCastFailed)",
              str([n for n in events.names() if n == "onCastFailed"]))

        await phone.stop()
        media.close()
    finally:
        child.send_signal(signal.SIGTERM)
        try:
            code = child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()
            code = child.wait()
        events_task.cancel()
        try:
            await events_task
        except (asyncio.CancelledError, ConnectionError, OSError):
            pass
        if runner is not None:
            runner.stop()

    log_text = log_path.read_text(errors="replace")
    check(code == 0, "arrêt propre sur SIGTERM (code 0)", f"code={code}")
    check("Traceback" not in log_text, "aucune trace d'exception dans les journaux",
          f"{len(log_text.splitlines())} lignes")
    if not args.keep:
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)
    else:
        print(f"journaux conservés : {log_path}")
    return report()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Chaîne cast complète avec un faux téléphone (sans téléphone)")
    parser.add_argument("--source", default=None)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--sink", default="auto", choices=("auto", "gl", "wayland", "fake"))
    parser.add_argument("--timeout", type=float, default=25.0)
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()
    if args.source is None:
        args.source = default_source("h265")
    Gst.init(None)
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
