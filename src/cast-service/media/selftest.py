"""Autotest du plan média, sans téléphone.

Deux `webrtcbin` dans le même processus :

* **A**, émetteur : `filesrc ! qtdemux ! h26Xparse ! rtph26Xpay` branché sur un
  `webrtcbin` `sendonly` (le rôle du téléphone) ;
* **B**, notre `GstMediaSession` `recvonly` (le rôle du PC).

Les SDP et les candidats ICE sont échangés en local ; l'orchestration tourne dans
la boucle asyncio, ce qui prouve au passage que le marshalling
GLib <-> asyncio de `GstMediaSession` fonctionne. La réussite est **chiffrée** :
nombre de trames décodées, fps mesuré, résolution, codec.

Usage :
    python3 src/cast-service/media/selftest.py
    python3 src/cast-service/media/selftest.py --duration 10 --sink fake
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstWebRTC", "1.0")
gi.require_version("GstSdp", "1.0")
from gi.repository import Gst, GstSdp, GstWebRTC  # noqa: E402

from media import pipeline as gst_pipeline  # noqa: E402
from media import quality, sdp as sdp_tools  # noqa: E402
from media.base import IceCandidate, MediaStats, SdpDescription  # noqa: E402
from media.session import GstMediaSession  # noqa: E402
from media.window import MIRROR_TITLE, MirrorWindow, fit_size  # noqa: E402

DEFAULT_WIDTH = 1272
DEFAULT_HEIGHT = 2772

CAPTURE_ENV = "OCONNECT_MEDIA_CAPTURE"
CAPTURE_DIRS = (
    Path(__file__).resolve().parents[3] / "captures",
    Path("/home/user/Documents/perso/developpement/oconnect-linux/captures"),
    Path("/home/user/Documents/local/oconnect-linux/captures"),
)
CAPTURE_FILES = {
    "h265": ("flux_20261111_live.mp4", "flux_20261111_30s_light.mp4"),
    "h264": (
        "odmf_flux_10nov_1401_49trames.mp4",
        "odmf_flux_10nov_1358_61trames.mp4",
        "preuve_miroir_10nov.mp4",
    ),
}


def default_source(codec: str) -> str:
    """Capture du téléphone : $OCONNECT_MEDIA_CAPTURE, sinon les captures connues."""
    override = os.environ.get(CAPTURE_ENV)
    if override:
        return override
    for directory in CAPTURE_DIRS:
        for name in CAPTURE_FILES[codec]:
            candidate = directory / name
            if candidate.is_file():
                return str(candidate)
    raise SystemExit(
        "aucune capture %s trouvée (cherché %s) : passer --source ou définir %s"
        % (codec, [str(d) for d in CAPTURE_DIRS], CAPTURE_ENV)
    )


class Sender:
    """Le téléphone : encode un fichier H.26X en RTP et l'envoie en `sendonly`."""

    def __init__(self, source: str, codec: str, on_local_description, on_local_candidate) -> None:
        self.on_local_description = on_local_description
        self.on_local_candidate = on_local_candidate
        self._keep_alive: list = []

        self.pipeline = Gst.Pipeline.new("selftest-sender")
        self.webrtc = Gst.ElementFactory.make("webrtcbin", "sender-pc")
        self.webrtc.set_property("stun-server", gst_pipeline.STUN_SERVER)
        self.pipeline.add(self.webrtc)

        examples = {
            "h265": ("h265parse", "rtph265pay", "H265"),
            "h264": ("h264parse", "rtph264pay", "H264"),
        }
        parser_name, payloader_name, encoding = examples[codec]

        self.filesrc = _make("filesrc", location=source)
        self.demux = _make("qtdemux")
        self.parser = _make(parser_name)
        self.payloader = _make(payloader_name, **{"config-interval": -1})
        self.queue = _make("queue")
        self.clock = _make("identity", sync=True)
        for element in (self.filesrc, self.demux, self.parser, self.payloader, self.queue, self.clock):
            self.pipeline.add(element)
        self.filesrc.link(self.demux)
        self.demux.connect("pad-added", self._on_demux_pad)
        self.parser.link(self.payloader)
        self.payloader.link(self.clock)
        self.clock.link(self.queue)

        # Le téléphone envoie l'audio puis la vidéo (§3.2) : on reproduit l'ordre.
        self.audio = Gst.parse_bin_from_description(
            "audiotestsrc is-live=true wave=silence ! audio/x-raw,rate=48000,channels=2 "
            "! opusenc ! rtpopuspay ! queue",
            True,
        )
        self.pipeline.add(self.audio)
        self.audiopad = self.webrtc.request_pad_simple("sink_%u")
        self.audiopad.get_property("transceiver").set_property(
            "direction", GstWebRTC.WebRTCRTPTransceiverDirection.SENDONLY
        )
        self.audio.get_static_pad("src").link(self.audiopad)

        self.sinkpad = self.webrtc.request_pad_simple("sink_%u")
        self.sinkpad.get_property("transceiver").set_property(
            "direction", GstWebRTC.WebRTCRTPTransceiverDirection.SENDONLY
        )
        self.queue.get_static_pad("src").link(self.sinkpad)
        print(
            f"émetteur: opusenc->rtpopuspay sur {self.audiopad.get_name()}, "
            f"{parser_name}->{payloader_name} (encoding {encoding}) sur {self.sinkpad.get_name()}"
        )

        self.webrtc.connect("on-negotiation-needed", self._on_negotiation_needed)
        self.webrtc.connect("on-ice-candidate", self._on_ice_candidate)
        self.webrtc.connect("pad-added", self._on_pad_added)
        self.webrtc.connect("notify::connection-state", self._on_connection_state)

    def start(self) -> None:
        self.pipeline.set_state(Gst.State.PLAYING)

    def close(self) -> None:
        self.pipeline.set_state(Gst.State.NULL)

    def set_remote_description(self, description: SdpDescription) -> None:
        typ = GstWebRTC.WebRTCSDPType.OFFER if description.typ == "offer" else GstWebRTC.WebRTCSDPType.ANSWER
        resultat, message = GstSdp.SDPMessage.new_from_text(description.sdp)
        if resultat != GstSdp.SDPResult.OK:
            raise RuntimeError(f"émetteur: SDP distant illisible ({resultat})")
        remote = GstWebRTC.WebRTCSessionDescription.new(typ, message)
        self.webrtc.emit("set-remote-description", remote, Gst.Promise.new())

    def add_remote_candidate(self, candidate: IceCandidate) -> None:
        if candidate.candidate:
            self.webrtc.emit("add-ice-candidate", int(candidate.index), candidate.candidate)

    def fetch_pli_count(self) -> dict:
        """Compteur de PLI reçus par l'émetteur (preuve d'une demande de keyframe)."""
        compteur: dict = {"pli": None}


        def on_stats(promise, *args) -> None:
            reply = promise.get_reply()
            if reply is None:
                return
            valeur = _stat_max(reply, "recv-pli-count")
            compteur["pli"] = int(valeur) if valeur is not None else 0
            compteur["brut"] = reply.to_string()
            self._keep_alive.append(reply)

        self.webrtc.emit("get-stats", None, Gst.Promise.new_with_change_func(on_stats, None, None))
        return compteur

    def _on_negotiation_needed(self, webrtc: Gst.Element) -> None:
        webrtc.emit(
            "create-offer",
            None,
            Gst.Promise.new_with_change_func(self._on_offer_created, None, None),
        )

    def _on_offer_created(self, promise: Gst.Promise, *args) -> None:
        reply = promise.get_reply()
        if reply is None:
            raise RuntimeError("émetteur: create-offer sans réponse")
        description = reply.get_value("offer")
        self._keep_alive.append(reply)
        self.webrtc.emit("set-local-description", description, Gst.Promise.new())
        self.on_local_description(SdpDescription(sdp=description.sdp.as_text(), typ="offer"))

    def _on_ice_candidate(self, webrtc: Gst.Element, mlineindex: int, candidate: str) -> None:
        self.on_local_candidate(IceCandidate(mid="", index=mlineindex, candidate=candidate))

    def _on_demux_pad(self, demux: Gst.Element, pad: Gst.Pad) -> None:
        if pad.get_direction() != Gst.PadDirection.SRC:
            return
        if pad.link(self.parser.get_static_pad("sink")) != Gst.PadLinkReturn.OK:
            raise RuntimeError("émetteur: qtdemux ne se lie pas au parseur")

    def _on_pad_added(self, webrtc: Gst.Element, pad: Gst.Pad) -> None:
        print(f"émetteur: pad entrant {pad.get_name()} (RTCP)")

    def _on_connection_state(self, webrtc: Gst.Element, *args) -> None:
        print(f"émetteur: connection-state {webrtc.get_property('connection-state')}")


def _make(factory: str, **properties) -> Gst.Element:
    element = Gst.ElementFactory.make(factory, None)
    if element is None:
        raise RuntimeError(f"élément introuvable: {factory}")
    for name, value in properties.items():
        element.set_property(name, value)
    return element


def _stat_max(structure: Gst.Structure, field: str, depth: int = 0):
    """Maximum d'un champ réparti sur plusieurs flux (audio + vidéo)."""
    valeurs = []
    if structure.has_field(field):
        valeurs.append(structure.get_value(field))
    if depth < 6:
        for index in range(structure.n_fields()):
            try:
                value = structure.get_value(structure.nth_field_name(index))
            except TypeError:
                continue
            if isinstance(value, Gst.Structure):
                trouve = _stat_max(value, field, depth + 1)
                if trouve is not None:
                    valeurs.append(trouve)
    return max(valeurs) if valeurs else None


class Loopback:
    def __init__(self, args) -> None:
        self.args = args
        self.receiver: GstMediaSession | None = None
        self.sender: Sender | None = None
        self.errors: list[str] = []
        self.stats_seen = 0
        self.last_stats: MediaStats | None = None
        self.answer_sdp: str = ""
        self.offer_sdp_receiver: str = ""

    # --- phase 1 : offre de NOTRE session (artefact SDP) -------------------
    async def offer_artifact(self) -> str:
        return await self._offer(set_bitrate=True)

    async def offer_without_bitrate(self) -> str:
        """B6 : offre sans plage de débit (repli non imposé) -> SDP valide."""
        return await self._offer(set_bitrate=False)

    async def _offer(self, set_bitrate: bool) -> str:
        recu = asyncio.Event()
        offre = {}

        def on_description(description: SdpDescription) -> None:
            offre["sdp"] = description.sdp
            offre["typ"] = description.typ
            recu.set()

        session = GstMediaSession(
            on_local_description=on_description,
            on_local_candidate=lambda candidate: None,
            loop=asyncio.get_running_loop(),
            sink=self.args.sink,
            name="odmf-cast-offer",
        )
        if set_bitrate:
            plage = quality.bitrate_range(self.args.width, self.args.height)
            session.set_bitrate_range(plage.min_kbps, plage.max_kbps)
        session.create_offer()
        try:
            await asyncio.wait_for(recu.wait(), timeout=15)
        finally:
            session.close()
        if offre.get("typ") != "offer":
            raise RuntimeError(f"offre attendue, reçu {offre.get('typ')}")
        return offre["sdp"]

    # --- phase 2 : boucle complète émetteur -> notre session --------------
    async def loopback(self, duration: float) -> MediaStats:
        boucle = asyncio.get_running_loop()
        self.sender = Sender(
            self.args.source,
            self.args.codec,
            on_local_description=self._sender_description,
            on_local_candidate=self._sender_candidate,
        )
        self.receiver = GstMediaSession(
            on_local_description=self._receiver_description,
            on_local_candidate=self._receiver_candidate,
            on_stats=self._receiver_stats,
            on_error=self.errors.append,
            loop=boucle,
            sink=self.args.sink,
            name="odmf-cast",
        )
        plage = quality.bitrate_range(self.args.width, self.args.height)
        self.receiver.set_bitrate_range(plage.min_kbps, plage.max_kbps)

        premiere_trame = asyncio.Event()
        debut = time.monotonic()
        self.sender.start()
        while time.monotonic() - debut < 15:
            if self.errors:
                raise RuntimeError(f"erreurs de session: {self.errors}")
            if self.receiver.stats().frames > 0:
                premiere_trame.set()
                break
            await asyncio.sleep(0.1)
        if not premiere_trame.is_set():
            raise RuntimeError("aucune trame décodée en 15 s")

        avant = self.receiver.stats()
        instant = time.monotonic()
        await asyncio.sleep(duration / 2)
        self.receiver.request_keyframe()
        await asyncio.sleep(duration / 2)
        apres = self.receiver.stats()
        ecoule = time.monotonic() - instant
        apres.fps = (apres.frames - avant.frames) / ecoule if ecoule > 0 else 0.0
        return apres

    # --- callbacks ---------------------------------------------------------
    def _sender_description(self, description: SdpDescription) -> None:
        print(f"\n=== SDP d'offre du téléphone simulé ({description.typ}) ===\n{description.sdp}")
        self.receiver.set_remote_description(description)
        self.receiver.create_answer()

    def _sender_candidate(self, candidate: IceCandidate) -> None:
        self.receiver.add_remote_candidate(candidate)

    def _receiver_description(self, description: SdpDescription) -> None:
        print(f"\n=== SDP local de notre session ({description.typ}) ===\n{description.sdp}")
        self.answer_sdp = description.sdp
        self.sender.set_remote_description(description)

    def _receiver_candidate(self, candidate: IceCandidate) -> None:
        self.sender.add_remote_candidate(candidate)

    def _receiver_stats(self, stats: MediaStats) -> None:
        self.stats_seen += 1
        self.last_stats = stats


def check_sdp_units() -> bool:
    """B6 (SDP valide sans plage de débit) et B7 (filtre de candidats ICE)."""
    base = "\r\n".join([
        "v=0", "o=- 1 2 IN IP4 127.0.0.1", "s=-", "t=0 0",
        "a=group:BUNDLE video0",
        "m=video 9 UDP/TLS/RTP/SAVPF 96", "c=IN IP4 0.0.0.0",
        "a=mid:video0", "a=recvonly", "a=rtcp-mux", "a=rtcp-mux-only",
        "a=rtpmap:96 H265/90000", "",
    ])
    stripped = sdp_tools.strip_rtcp_mux_only(base)
    ok = True
    try:
        sdp_tools.validate_local_description(stripped)
    except Exception as exc:                                     # noqa: BLE001
        print(f"  ÉCHEC  SDP sans plage de débit refusé: {exc}")
        ok = False
    trailing = stripped.endswith("\r\n") and not stripped.endswith("\r\n\r\n")
    print(f"  {'OK   ' if trailing else 'ÉCHEC '} a=rtcp-mux-only retiré sans doubler le séparateur final")
    ok = ok and trailing
    idempotent = sdp_tools.strip_rtcp_mux_only(stripped) == stripped
    print(f"  {'OK   ' if idempotent else 'ÉCHEC '} strip_rtcp_mux_only idempotent")
    ok = ok and idempotent
    injected = sdp_tools.inject_bitrate(stripped, 10000, 10000)
    try:
        sdp_tools.validate_local_description(injected)
        print("  OK    inject_bitrate puis validate_local_description")
    except Exception as exc:                                     # noqa: BLE001
        print(f"  ÉCHEC  inject_bitrate: {exc}")
        ok = False

    cas = [
        ("candidate:7 1 UDP 2015363839 192.168.42.71 59040 typ host", True),
        ("candidate:25 1 UDP 1763705599 82.65.214.214 59040 typ srflx "
         "raddr 192.168.42.71 rport 59040", True),
        ("a=candidate:1 1 udp 2122260223 10.0.0.4 5000 typ host", True),
        ("candidate:1 1 UDP 2015363327 2a01:e0a:b1e:12c0::1 48539 typ host", False),
        ("candidate:2 1 TCP 1015021823 192.168.42.71 9 typ host tcptype active", False),
        ("candidate:3 1 udp 2121539327 127.0.0.1 33445 typ host", False),
        ("candidate:4 1 UDP 2015363839 192.168.42.71 59040 typ relay", False),
        ("", False),
    ]
    mauvais = [c for c, attendu in cas
               if sdp_tools.is_useful_ice_candidate(c) is not attendu]
    mauvais += [c for c, attendu in (
        ("candidate:25 1 UDP 1763705599 86.202.67.49 59040 typ srflx "
         "raddr 192.168.42.71 rport 59040", False),
        ("candidate:7 1 UDP 2015363839 192.168.42.71 59040 typ host", True),
    ) if sdp_tools.is_useful_ice_candidate(c, "192.168.42.71") is not attendu]
    print(f"  {'OK   ' if not mauvais else 'ÉCHEC '} filtre ICE : IPv4 UDP host/srflx "
          f"({len(cas)} cas, {len(mauvais)} écart(s))")
    ok = ok and not mauvais
    cas_distants = [
        ("candidate:1 1 UDP 2121801471 192.168.1.18 42783 typ host", "192.168.1.29", True),
        ("candidate:1 1 UDP 2121801471 192.168.1.18 42783 typ host", "", True),
        ("candidate:591733734 1 udp 2121932543 172.30.193.167 58135 typ host", "192.168.1.29", False),
        ("candidate:3669529849 1 udp 2121539327 127.0.0.1 52989 typ host", "192.168.1.29", False),
        ("candidate:9 1 TCP 1010828031 192.168.1.18 42783 typ host", "192.168.1.29", False),
        ("candidate:1 1 UDP 2015363327 2a01::1 48539 typ host", "192.168.1.29", False),
        ("", "192.168.1.29", False),
    ]
    mauvais_distants = [c for c, ip, attendu in cas_distants
                        if sdp_tools.is_useful_remote_candidate(c, ip) is not attendu]
    print(f"  {'OK   ' if not mauvais_distants else 'ÉCHEC '} filtre ICE distant : "
          f"IPv4 LAN UDP seulement ({len(cas_distants)} cas, {len(mauvais_distants)} écart(s))")
    return ok and not mauvais_distants


def sink_checks() -> bool:
    """Repli d'affichage : sans serveur X11/Wayland joignable -> fakesink."""
    saved = {name: os.environ.get(name) for name in ("DISPLAY", "WAYLAND_DISPLAY")}
    try:
        for name in saved:
            os.environ.pop(name, None)
        sans = gst_pipeline._sink_elements("auto")
        os.environ["DISPLAY"] = ":98765"
        mort = gst_pipeline._sink_elements("auto")
        os.environ["DISPLAY"] = ":0"
        x11 = gst_pipeline._sink_elements("auto")
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
    print("sinks auto : sans affichage=" + ",".join(f for f, _ in sans)
          + " | DISPLAY mort=" + ",".join(f for f, _ in mort)
          + " | DISPLAY=:0=" + ",".join(f for f, _ in x11))
    ok = sans == gst_pipeline.SINK_FAKE and mort == gst_pipeline.SINK_FAKE
    if os.path.exists("/tmp/.X11-unix/X0"):
        ok = ok and x11 == gst_pipeline.SINK_GL
    portrait = fit_size(1272, 2772, 1536, 907)
    fenetre_ok = (MIRROR_TITLE == "O+ Connect mirror"
                  and portrait[0] < portrait[1]
                  and abs(portrait[0] / portrait[1] - 1272 / 2772) < 0.002)
    print(f"  {'OK   ' if fenetre_ok else 'ÉCHEC '} MirrorWindow portrait 1272x2772 -> "
          f"{portrait[0]}x{portrait[1]} (titre {MIRROR_TITLE!r})")
    display = os.environ.get("DISPLAY", "")
    _, sep, rest = display.rpartition(":")
    x11_socket = f"/tmp/.X11-unix/X{rest.split('.')[0]}" if sep else ""
    if x11_socket and os.path.exists(x11_socket):
        fenetre = MirrorWindow(1272, 2772, log=lambda _m: None)
        xid = fenetre.start()
        fenetre_ok = fenetre_ok and xid is not None
        if xid is not None:
            print(f"  OK    fenêtre X11 {MIRROR_TITLE!r} xid=0x{xid:x}")
        else:
            print(f"  ÉCHEC  fenêtre X11 {MIRROR_TITLE!r} : {fenetre.error!r}")
        fenetre.close()
    return ok and fenetre_ok


async def amain(args) -> int:
    print(f"GStreamer {Gst.version_string()}")
    print(f"sink demandé: {args.sink} ; source: {args.source} ({args.codec})")
    affichage_ok = sink_checks()
    print(f"choix du sink : {'OK' if affichage_ok else 'ÉCHEC'}")
    sdp_ok = check_sdp_units()
    print(f"unités SDP/ICE : {'OK' if sdp_ok else 'ÉCHEC'}")
    boucle = Loopback(args)

    print("\n--- phase 0 : offre SANS plage de débit (B6 : SDP valide quand même) ---")
    try:
        sans_plage = await boucle.offer_without_bitrate()
        kinds = sdp_tools.media_kinds(sans_plage)
        single_crlf = sans_plage.endswith("\r\n") and not sans_plage.endswith("\r\n\r\n")
        no_bitrate = "b=AS:" not in sans_plage
        print(f"  {'OK   ' if single_crlf and no_bitrate and kinds == ['audio', 'video'] else 'ÉCHEC '}"
              f" offre sans plage de débit valide : {kinds}, b=AS={'non' if no_bitrate else 'oui'}, "
              f"séparateur final unique={single_crlf}")
        sdp_ok = sdp_ok and single_crlf and no_bitrate and kinds == ["audio", "video"]
    except Exception as exc:                                    # noqa: BLE001
        print(f"  ÉCHEC  offre sans plage de débit : {exc}")
        sdp_ok = False

    print("\n--- phase 1 : offre de notre session, plage de débit injectée ---")
    offer = await boucle.offer_artifact()
    print(f"\n=== SDP d'offre de NOTRE session (artefact) ===\n{offer}")

    print("\n--- phase 2 : boucle émetteur -> GstMediaSession ---")
    stats = await boucle.loopback(args.duration)

    pli = {}
    if boucle.sender is not None:
        compteur = boucle.sender.fetch_pli_count()
        for _ in range(100):
            if compteur["pli"] is not None:
                break
            await asyncio.sleep(0.05)
        pli = compteur
        if args.verbose and pli.get("brut"):
            brut = pli["brut"]
            position = brut.find("pli-count")
            print("stats émetteur (extrait):", brut[max(0, position - 80):position + 80])

    print("\n=== RÉSULTATS ===")
    print(f"trames décodées : {stats.frames}")
    print(f"fps mesuré      : {stats.fps:.2f}")
    print(f"résolution      : {stats.width}x{stats.height}")
    print(f"codec décodé    : {stats.codec}")
    print(f"débit mesuré    : {stats.bitrate_kbps:.1f} kbps")
    print(f"paquets perdus  : {stats.dropped}")
    print(f"PLI reçus par l'émetteur après request_keyframe : {pli.get('pli')}")
    print(f"callbacks on_stats reçus : {boucle.stats_seen}")
    print(f"erreurs de session : {boucle.errors or 'aucune'}")
    audio_frames = boucle.receiver.audio_frames() if boucle.receiver is not None else 0
    ice = boucle.receiver.ice_stats() if boucle.receiver is not None else {}
    candidats = boucle.receiver.candidate_stats() if boucle.receiver is not None else {}
    print(f"trames audio OPUS décodées : {audio_frames}")
    print(f"bascules ICE : {ice}")
    print(f"candidats locaux : {candidats}")
    audio_ok = audio_frames > 0
    ice_ok = ice.get("changes", 0) > 0
    print(f"  {'OK   ' if audio_ok else 'ÉCHEC '} branche audio : au moins une trame OPUS "
          f"décodée (F13)")
    print(f"  {'OK   ' if ice_ok else 'ÉCHEC '} bascules ice-connection-state comptées "
          f"({ice.get('changes', 0)})")
    print(f"  {'OK   ' if candidats.get('sent', 0) > 0 else 'ÉCHEC '} candidats ICE "
          f"annoncés après filtre : {candidats.get('sent', 0)} "
          f"(filtrés {candidats.get('filtered', 0)})")

    ok = (stats.frames > 0 and stats.fps > 1.0 and stats.codec in sdp_tools.VIDEO_CODECS
          and affichage_ok and sdp_ok and audio_ok and ice_ok
          and candidats.get("sent", 0) > 0)
    if boucle.sender is not None:
        boucle.sender.close()
    if boucle.receiver is not None:
        boucle.receiver.close()
    print("\nVERDICT:", "OK" if ok else "ÉCHEC")
    return 0 if ok else 1


def main() -> int:
    os.environ.setdefault("CAST_SOFTWARE_DECODE", "1")
    parser = argparse.ArgumentParser(description="Autotest du plan média (sans téléphone)")
    parser.add_argument("--source", default=None)
    parser.add_argument("--codec", choices=("h265", "h264"), default="h265")
    parser.add_argument("--duration", type=float, default=6.0)
    parser.add_argument("--sink", default="auto", choices=("auto", "gl", "wayland", "fake"))
    parser.add_argument("--width", type=int, default=DEFAULT_WIDTH)
    parser.add_argument("--height", type=int, default=DEFAULT_HEIGHT)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    if args.source is None:
        args.source = default_source(args.codec)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)-7s %(name)s: %(message)s",
    )
    Gst.init(None)
    return asyncio.run(amain(args))


if __name__ == "__main__":
    sys.exit(main())
