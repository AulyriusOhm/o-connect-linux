"""Session média GStreamer : implémentation de `media.base.MediaSession`.

Frontière des boucles d'événements : GStreamer exige une boucle GLib, le plan de
contrôle tourne dans une boucle asyncio. Tout GStreamer est donc confiné dans un
thread dédié qui possède **son propre** `GMainContext` :

* les méthodes publiques sont appelables depuis n'importe quel thread et ne
  bloquent jamais : chaque commande est marshalée vers la boucle GLib par une
  source *idle* attachée au contexte de la session ;
* les signaux GStreamer (`on-negotiation-needed`, `on-ice-candidate`,
  `pad-added`) et les réponses de `Gst.Promise` sont réexpédiés sur ce même
  contexte avant de toucher au pipeline ;
* les callbacks du plan de contrôle repartent par `asyncio.call_soon_threadsafe`.

Aucun appel GStreamer n'a lieu depuis le thread asyncio.

Répartition officielle reproduite (`docs/ODMF-SINK-SPEC.md` §3.2) : un seul
`webrtcbin`, un transceiver audio `recvonly` puis un transceiver vidéo `recvonly`.
"""

from __future__ import annotations

import asyncio
import dataclasses
import gc
import logging
import os
import threading
import time
from typing import Callable, Optional

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstWebRTC", "1.0")
gi.require_version("GstSdp", "1.0")
from gi.repository import GLib, Gst, GstSdp, GstWebRTC  # noqa: E402

from . import pipeline as gst_pipeline  # noqa: E402
from . import sdp as sdp_tools  # noqa: E402
from .base import IceCandidate, MediaSession, MediaStats, SdpDescription  # noqa: E402
from .window import DEFAULT_VIDEO_SIZE, MirrorWindow  # noqa: E402

try:
    gi.require_version("GstVideo", "1.0")
    from gi.repository import GstVideo  # noqa: E402
except (ImportError, ValueError):                          # pragma: no cover
    GstVideo = None

if os.environ.get("DISPLAY") and not os.environ.get("GST_GL_WINDOW"):
    os.environ["GST_GL_WINDOW"] = "x11"

log = logging.getLogger(__name__)

STATS_INTERVAL_MS = 1000
try:
    FAILURE_CONFIRM_S = float(os.environ.get("CAST_FAILURE_CONFIRM_S", "5"))
except ValueError:
    FAILURE_CONFIRM_S = 5.0

_SDP_TYPES = {
    "offer": GstWebRTC.WebRTCSDPType.OFFER,
    "answer": GstWebRTC.WebRTCSDPType.ANSWER,
}


class _GstRunner(threading.Thread):
    """Thread GLib de la session : unique propriétaire du pipeline."""

    def __init__(self, session: "GstMediaSession") -> None:
        super().__init__(name="gst-media", daemon=True)
        self._session = session
        self._main_context = GLib.MainContext.new()
        self._loop = GLib.MainLoop.new(self._main_context, False)
        self._lock = threading.Lock()
        self._pending: list[Callable[[], None]] = []
        self._ready = False
        self._stopped = False

    def run(self) -> None:
        if (self._session._sink in ("auto", "gl") and os.environ.get("DISPLAY")
                and not os.environ.get("GST_GL_WINDOW")):
            os.environ["GST_GL_WINDOW"] = "x11"
        Gst.init(None)
        self._main_context.push_thread_default()
        try:
            self._session._setup()
        except Exception as exc:  # noqa: BLE001 - remonté au plan de contrôle
            self._session._fail(f"initialisation du pipeline: {exc}")
            with self._lock:
                self._ready = True
            self._session._shutdown()
            return
        with self._lock:
            self._ready = True
            pending, self._pending = self._pending, []
        for commande in pending:
            self._attach_idle(commande)
        self._loop.run()

    def post(self, command: Callable[[], None]) -> None:
        with self._lock:
            if self._stopped:
                return
            if not self._ready:
                self._pending.append(command)
                return
        self._attach_idle(command)

    def add_timeout(self, interval_ms: int, callback: Callable[[], bool]) -> GLib.Source:
        source = GLib.timeout_source_new(interval_ms)
        source.set_callback(self._invoke_repeating, callback)
        source.attach(self._main_context)
        return source

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
        self._loop.quit()

    def _attach_idle(self, command: Callable[[], None]) -> None:
        source = GLib.idle_source_new()
        source.set_callback(self._invoke_once, command)
        source.attach(self._main_context)

    def _invoke_once(self, command: Callable[[], None]) -> bool:
        try:
            command()
        except Exception as exc:  # noqa: BLE001
            self._session._fail(f"commande GStreamer: {exc}")
        return GLib.SOURCE_REMOVE

    def _invoke_repeating(self, callback: Callable[[], bool]) -> bool:
        try:
            return bool(callback())
        except Exception as exc:  # noqa: BLE001
            self._session._fail(f"minuterie GStreamer: {exc}")
            return GLib.SOURCE_REMOVE


class GstMediaSession(MediaSession):
    """Une session de miroir : un `webrtcbin`, audio + vidéo `recvonly`."""

    def __init__(
        self,
        on_local_description: Callable[[SdpDescription], None],
        on_local_candidate: Callable[[IceCandidate], None],
        on_stats: Optional[Callable[[MediaStats], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
        stun_server: str = gst_pipeline.STUN_SERVER,
        sink: str = "auto",
        name: str = "odmf-cast",
        video_only: bool = False,
        audio_only: bool = False,
        window_size: tuple[int, int] | None = None,
    ) -> None:
        super().__init__(on_local_description, on_local_candidate, on_stats, on_error)
        self._loop = loop or _running_loop()
        self._stun_server = stun_server
        self._sink = sink
        self._name = name
        # §3.2 : cast_mode == 3 (Extended Display) n'ajoute que la vidéo.
        self._video_only = video_only
        # Le téléphone 17.x PC_CAST ouvre deux NearTransportBus (vidéo et audio) :
        # le bus audio reçoit sa propre offre audio seule.
        self._audio_only = audio_only
        if window_size and window_size[0] > 0 and window_size[1] > 0:
            self._window_size = (int(window_size[0]), int(window_size[1]))
        else:
            self._window_size = DEFAULT_VIDEO_SIZE

        self._state_lock = threading.Lock()
        self._bitrate: tuple[int, int] | None = None
        self._local_description_sent = False


        self._stats = MediaStats()
        self._frames = 0
        self._audio_frames = 0
        self._frame_window = (0, 0.0)
        self._bytes_window: tuple[int, float] | None = None
        self._bitrate_kbps = 0.0
        self._width = 0
        self._height = 0
        self._codec = ""
        self._dropped = 0
        self._rtt_ms = 0.0
        self._candidates_sent = 0
        self._candidates_filtered = 0
        self._remote_candidates_filtered = 0
        self._ice_changes = 0
        self._ice_states: dict[int, int] = {}
        self._ice_current: int | None = None
        self._connection_changes = 0
        # webrtcbin passe en FAILED dès qu'UN flux ICE échoue (flux audio jamais
        # négocié : ~28 s) alors que la vidéo circule : l'échec n'est déclaré que si
        # aucune trame n'est décodée pendant FAILURE_CONFIRM_S.
        self._failure_source: GLib.Source | None = None
        self._frames_at_failure = 0

        self._pipeline: Gst.Pipeline | None = None
        self._webrtc: Gst.Element | None = None
        self._stats_source: GLib.Source | None = None
        self._bus: Gst.Bus | None = None
        self._video_pad: Gst.Pad | None = None
        self._video_branch: gst_pipeline.Branch | None = None
        self._audio_branch: gst_pipeline.Branch | None = None
        self._mirror_window: MirrorWindow | None = None
        self._closing = False

        self._runner = _GstRunner(self)
        self._runner.start()

    # --- interface MediaSession -------------------------------------------
    def create_offer(self) -> None:
        self._runner.post(self._create_offer)

    def create_answer(self) -> None:
        self._runner.post(self._create_answer)

    def set_remote_description(self, description: SdpDescription) -> None:
        self._runner.post(lambda: self._set_remote_description(description))

    def add_remote_candidate(self, candidate: IceCandidate) -> None:
        if not candidate.candidate:
            return
        self._runner.post(lambda: self._add_remote_candidate(candidate))

    def set_bitrate_range(self, min_kbps: int, max_kbps: int) -> None:
        if min_kbps < 1 or max_kbps < 1 or min_kbps > max_kbps:
            raise ValueError(f"plage de débit invalide: {min_kbps}..{max_kbps} kbps")
        with self._state_lock:
            self._bitrate = (int(min_kbps), int(max_kbps))
            deja_envoye = self._local_description_sent
        if deja_envoye:
            log.warning(
                "set_bitrate_range(%d, %d): SDP local déjà émis, la plage ne vaudra "
                "que pour la prochaine description",
                min_kbps,
                max_kbps,
            )

    def request_keyframe(self) -> None:
        self._runner.post(self._request_keyframe)

    def stats(self) -> MediaStats:
        with self._state_lock:
            return dataclasses.replace(self._stats)

    def audio_frames(self) -> int:
        with self._state_lock:
            return self._audio_frames

    def ice_stats(self) -> dict:
        """Compteurs des bascules ICE/DTLS (B7 : tracer au lieu de logguer brut)."""
        with self._state_lock:
            return {"changes": self._ice_changes,
                    "states": dict(self._ice_states),
                    "connection_changes": self._connection_changes}

    def candidate_stats(self) -> dict:
        with self._state_lock:
            return {"sent": self._candidates_sent,
                    "filtered": self._candidates_filtered,
                    "remote_filtered": self._remote_candidates_filtered}

    def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._runner.post(self._shutdown)

    # --- thread GStreamer : mise en place ---------------------------------
    def _setup(self) -> None:
        self._pipeline, self._webrtc = gst_pipeline.create_pipeline(self._name, self._stun_server)
        gst_pipeline.wire_signals(
            self._webrtc,
            on_negotiation_needed=self._on_negotiation_needed,
            on_ice_candidate=self._on_ice_candidate,
            on_pad_added=self._on_pad_added,
        )
        self._webrtc.connect("notify::connection-state", self._on_connection_state)
        self._webrtc.connect("notify::ice-connection-state", self._on_ice_connection_state)

        direction = GstWebRTC.WebRTCRTPTransceiverDirection.RECVONLY
        if self._audio_only:
            self._webrtc.emit("add-transceiver", direction, sdp_tools.audio_codec_preferences())
        else:
            if not self._video_only:
                self._webrtc.emit("add-transceiver", direction, sdp_tools.audio_codec_preferences())
            self._webrtc.emit("add-transceiver", direction, sdp_tools.video_codec_preferences())

        # Pas de DataChannel WebRTC (`m=application`) : le téléphone le rejette dans
        # son answer (video-seul, 20/11). Le consult passe par customBroadcast ; il
        # doit être caché avant MEDIA_CONNECTED (cf. schedule_consult côté signalisation).

        self._bus = self._pipeline.get_bus()
        self._stats_source = self._runner.add_timeout(STATS_INTERVAL_MS, self._tick)
        self._pipeline.set_state(Gst.State.PLAYING)
        log.info("pipeline prêt (stun=%s, sink=%s)", self._stun_server or "aucun", self._sink)

    def _shutdown(self) -> None:
        self._cancel_failure_check()
        if self._stats_source is not None:
            self._stats_source.destroy()
            self._stats_source = None
        self._drain_bus()
        self._bus = None
        pipeline, self._pipeline = self._pipeline, None
        webrtc, self._webrtc = self._webrtc, None
        self._video_pad = None
        if pipeline is not None:
            pipeline.set_state(Gst.State.NULL)
        if self._mirror_window is not None:
            self._mirror_window.close()
            self._mirror_window = None
        log.info("session média fermée")
        threading.Thread(
            name="gst-release",
            target=self._release,
            args=(pipeline, webrtc),
            daemon=True,
        ).start()

    def _release(self, pipeline, webrtc) -> None:
        """Détruit le pipeline hors du contexte GLib : le dispose de `webrtcbin`
        attend la fin de son thread interne, qui a besoin que le contexte tourne."""
        self._video_branch = None
        self._audio_branch = None
        del pipeline, webrtc
        gc.collect()
        self._runner.stop()

    # --- négociation -------------------------------------------------------
    def _create_offer(self) -> None:
        if self._webrtc is None:
            return
        self._webrtc.emit(
            "create-offer",
            None,
            Gst.Promise.new_with_change_func(self._on_offer_created, None, None),
        )

    def _create_answer(self) -> None:
        if self._webrtc is None:
            return
        self._webrtc.emit(
            "create-answer",
            None,
            Gst.Promise.new_with_change_func(self._on_answer_created, None, None),
        )

    def _on_offer_created(self, promise: Gst.Promise, *args) -> None:
        reply = promise.get_reply()
        if reply is None:
            self._fail("create-offer: aucune réponse de webrtcbin")
            return
        description = reply.get_value("offer")
        self._runner.post(lambda: self._apply_local_description(description, "offer", reply))

    def _on_answer_created(self, promise: Gst.Promise, *args) -> None:
        reply = promise.get_reply()
        if reply is None:
            self._fail("create-answer: aucune réponse de webrtcbin")
            return
        description = reply.get_value("answer")
        self._runner.post(lambda: self._apply_local_description(description, "answer", reply))

    def _apply_local_description(self, description, typ: str, keep_alive) -> None:
        if self._webrtc is None:
            return
        tuned, message = self._tune(description.sdp.as_text())
        sdp_tools.validate_local_description(tuned)
        local = GstWebRTC.WebRTCSessionDescription.new(_SDP_TYPES[typ], message)
        self._webrtc.emit("set-local-description", local, Gst.Promise.new())
        with self._state_lock:
            self._local_description_sent = True
        self._dispatch(self.on_local_description, SdpDescription(sdp=tuned, typ=typ))

    def _tune(self, sdp: str) -> tuple[str, GstSdp.SDPMessage]:
        with self._state_lock:
            plage = self._bitrate
        sdp = sdp_tools.strip_rtcp_mux_only(sdp)
        if plage is None:
            log.info("SDP local: aucune plage de débit imposée (set_bitrate_range non appelé)")
            tuned = sdp
        elif "video" not in sdp_tools.media_kinds(sdp):
            log.info("SDP local: pas de m=video, plage de débit ignorée")
            tuned = sdp
        else:
            tuned = sdp_tools.inject_bitrate(sdp, plage[0], plage[1])
        resultat, message = GstSdp.SDPMessage.new_from_text(tuned)
        if resultat != GstSdp.SDPResult.OK:
            raise RuntimeError(f"SDP local illisible après retouche: {resultat}")
        return tuned, message

    def _set_remote_description(self, description: SdpDescription) -> None:
        if self._webrtc is None:
            return
        if description.typ not in _SDP_TYPES:
            raise ValueError(f"type de description inconnu: {description.typ}")
        resultat, message = GstSdp.SDPMessage.new_from_text(description.sdp)
        if resultat != GstSdp.SDPResult.OK:
            self._fail(f"set_remote_description: SDP distant illisible ({resultat})")
            return
        remote = GstWebRTC.WebRTCSessionDescription.new(_SDP_TYPES[description.typ], message)
        self._webrtc.emit(
            "set-remote-description",
            remote,
            Gst.Promise.new_with_change_func(self._on_remote_description_set, None, None),
        )

    def _on_remote_description_set(self, promise: Gst.Promise, *args) -> None:
        log.debug("set-remote-description appliquée (réponse: %s)", promise.get_reply())

    def _add_remote_candidate(self, candidate: IceCandidate) -> None:
        if self._webrtc is None:
            return
        local_ip = os.environ.get("CAST_SERVER_IP") or os.environ.get("DSP_LOCAL_IP") or ""
        if not sdp_tools.is_useful_remote_candidate(candidate.candidate, local_ip):
            with self._state_lock:
                self._remote_candidates_filtered += 1
            log.info("CANDIDATE distant filtré (IPv4 LAN UDP seulement): %s",
                     candidate.candidate or "<vide>")
            return
        self._webrtc.emit("add-ice-candidate", int(candidate.index), candidate.candidate)

    def _request_keyframe(self) -> None:
        pad = self._video_pad
        if pad is None:
            log.warning("request_keyframe: aucune piste vidéo reçue")
            return
        evenement = Gst.Event.new_custom(
            Gst.EventType.CUSTOM_UPSTREAM, Gst.Structure.new_empty("GstForceKeyUnit")
        )
        if not pad.send_event(evenement):
            log.warning("request_keyframe: événement GstForceKeyUnit refusé par webrtcbin")

    # --- signaux GStreamer -------------------------------------------------
    def _on_negotiation_needed(self) -> None:
        # L'officiel n'offre que si le bus est initiateur (bus+0x38, §3.3) : c'est le
        # plan de contrôle qui appelle create_offer(). Ici on ne fait que tracer.
        log.debug("on-negotiation-needed")

    def _on_ice_candidate(self, mlineindex: int, candidate: str) -> None:
        self._runner.post(lambda: self._emit_local_candidate(mlineindex, candidate))

    def _emit_local_candidate(self, mlineindex: int, candidate: str) -> None:
        local_ip = os.environ.get("CAST_SERVER_IP") or os.environ.get("DSP_LOCAL_IP") or ""
        if not sdp_tools.is_useful_ice_candidate(candidate, local_ip):
            with self._state_lock:
                self._candidates_filtered += 1
            log.info("CANDIDATE local filtré (IPv4 LAN + srflx seulement): %s",
                     candidate or "<vide>")
            return
        mid = self._mid_for(mlineindex)
        with self._state_lock:
            self._candidates_sent += 1
        self._dispatch(self.on_local_candidate, IceCandidate(mid=mid, index=mlineindex, candidate=candidate))

    def _mid_for(self, mlineindex: int) -> str:
        if self._webrtc is None:
            return ""
        transceiver = self._webrtc.emit("get-transceiver", mlineindex)
        if transceiver is None:
            return ""
        return transceiver.get_property("mid") or ""

    def _on_pad_added(self, pad: Gst.Pad) -> None:
        # webrtcbin pousse des données juste après `pad-added` : la branche doit être
        # liée dans le signal, sinon le transport interne s'arrête sur « not-linked ».
        # Le callback est émis par un thread GStreamer, jamais par la boucle asyncio.
        self._attach_pad(pad)

    def _attach_pad(self, pad: Gst.Pad) -> None:
        if self._pipeline is None or pad.get_direction() != Gst.PadDirection.SRC:
            return
        caps = pad.get_current_caps() or pad.query_caps(None)
        codec = gst_pipeline.codec_from_caps(caps)
        if codec is None:
            log.warning("pad entrant ignoré: %s", caps.to_string() if caps else "sans caps")
            return
        if codec == "OPUS":
            branch = gst_pipeline.build_audio_branch(self._sink)
            gst_pipeline.attach(self._pipeline, pad, branch)
            self._audio_branch = branch
            with self._state_lock:
                self._codec = codec
            branch.decoder.get_static_pad("src").add_probe(
                Gst.PadProbeType.BUFFER, self._on_decoded_audio, None
            )
            return
        branch = gst_pipeline.build_video_branch(codec, self._sink)
        self._attach_mirror_window(branch.sink)
        gst_pipeline.attach(self._pipeline, pad, branch)
        self._video_branch = branch
        self._video_pad = pad
        decoder_pad = branch.decoder.get_static_pad("src")
        decoder_pad.add_probe(Gst.PadProbeType.BUFFER, self._on_decoded_buffer, None)
        with self._state_lock:
            self._codec = codec

    def desktop_window_state(self) -> str:
        window = self._mirror_window
        if window is None:
            return "waiting"
        return "visible" if window.xid is not None else "closed"

    def _attach_mirror_window(self, sink) -> None:
        if sink is None or GstVideo is None or not os.environ.get("DISPLAY"):
            return
        factory = sink.get_factory()
        if factory is None or factory.get_name() != "glimagesink":
            return
        if os.environ.get("GST_GL_WINDOW", "x11").strip().lower() != "x11":
            log.info("fenêtre miroir ignorée : GST_GL_WINDOW=%r (backend non X11)",
                     os.environ.get("GST_GL_WINDOW"))
            return
        width, height = self._window_size
        window = MirrorWindow(width, height, log=log.info)
        xid = window.start()
        if xid is None:
            log.warning("fenêtre miroir %r indisponible (%r) : fenêtre GStreamer autonome",
                        window.title, window.error)
            return
        try:
            GstVideo.VideoOverlay.set_window_handle(sink, xid)
            GstVideo.VideoOverlay.handle_events(sink, True)
        except Exception as exc:                       # noqa: BLE001
            window.close()
            log.warning("attache VideoOverlay de la fenêtre miroir échouée : %r", exc)
            return
        self._mirror_window = window
        log.info("fenêtre miroir %r xid=0x%x (%dx%d, ratio %.4f, redimensionnable)",
                 window.title, xid, width, height, width / float(height))

    def _on_decoded_buffer(self, pad: Gst.Pad, info, user_data=None) -> Gst.PadProbeReturn:
        with self._state_lock:
            self._frames += 1
            need_dims = self._width == 0
        if need_dims:
            caps = pad.get_current_caps()
            if caps is not None and caps.get_size() > 0:
                structure = caps.get_structure(0)
                if structure.has_field("width") and structure.has_field("height"):
                    _, width = structure.get_int("width")
                    _, height = structure.get_int("height")
                    with self._state_lock:
                        self._width = int(width)
                        self._height = int(height)
                    if self._mirror_window is not None:
                        self._mirror_window.set_video_size(int(width), int(height))
        return Gst.PadProbeReturn.OK

    def _on_decoded_audio(self, pad: Gst.Pad, info, user_data=None) -> Gst.PadProbeReturn:
        with self._state_lock:
            self._audio_frames += 1
            premiere = self._audio_frames == 1
        if premiere:
            log.info("première trame audio décodée (OPUS -> PCM)")
        return Gst.PadProbeReturn.OK

    def _on_connection_state(self, webrtc: Gst.Element, *args) -> None:
        etat = webrtc.get_property("connection-state")
        with self._state_lock:
            self._connection_changes += 1
            pending = self._failure_source is not None
            frames = self._frames
        log.info("connection-state: %s (changement #%d)", etat, self._connection_changes)
        if etat != GstWebRTC.WebRTCPeerConnectionState.FAILED:
            if pending:
                log.info("connection-state rétabli (%s) : contrôle d'échec annulé", etat)
                self._cancel_failure_check()
            return
        if pending:
            return
        self._frames_at_failure = frames
        self._failure_source = self._runner.add_timeout(
            int(FAILURE_CONFIRM_S * 1000), self._confirm_failure)
        log.warning("connection-state FAILED : contrôle dans %gs (frames=%d)",
                    FAILURE_CONFIRM_S, frames)

    def _cancel_failure_check(self) -> None:
        source, self._failure_source = self._failure_source, None
        if source is not None:
            source.destroy()

    def _confirm_failure(self) -> bool:
        self._failure_source = None
        if self._closing or self._pipeline is None:
            return False
        with self._state_lock:
            frames = self._frames
        if frames > self._frames_at_failure:
            log.warning("échec de connexion ignoré : %d trame(s) décodée(s) depuis FAILED",
                        frames - self._frames_at_failure)
            return False
        self._fail(f"connexion WebRTC en échec (aucune trame décodée pendant "
                   f"{FAILURE_CONFIRM_S:g} s)")
        return False

    def _on_ice_connection_state(self, webrtc: Gst.Element, *args) -> None:
        etat = webrtc.get_property("ice-connection-state")
        try:
            cle = int(etat)
        except (TypeError, ValueError):
            cle = str(etat)
        with self._state_lock:
            if cle != self._ice_current:
                self._ice_changes += 1
                self._ice_current = cle
                self._ice_states[cle] = self._ice_states.get(cle, 0) + 1
            changes = self._ice_changes
            states = dict(self._ice_states)
        log.info("ice-connection-state: %s (bascule #%d, états %s)", etat, changes, states)

    def _drain_bus(self) -> None:
        """Le bus est vidé par la minuterie : il vit sur le contexte GLib de la session."""
        if self._bus is None:
            return
        while True:
            message = self._bus.pop()
            if message is None:
                return
            self._on_bus_message(message)

    def _on_bus_message(self, message: Gst.Message) -> None:
        if message.type == Gst.MessageType.ERROR:
            erreur, debug = message.parse_error()
            details = f"{erreur.message} ({message.src.get_name()}: {debug})" if debug else erreur.message
            log.error("bus: %s", details)
            self._dispatch(self.on_error, details)
        elif message.type == Gst.MessageType.EOS:
            log.info("bus: EOS")
        elif message.type == Gst.MessageType.WARNING:
            avertissement, debug = message.parse_warning()
            log.warning("bus: %s (%s)", avertissement.message, debug)

    # --- statistiques ------------------------------------------------------
    def _tick(self) -> bool:
        now = time.monotonic()
        with self._state_lock:
            frames = self._frames
            previous_frames, previous_time = self._frame_window
            self._frame_window = (frames, now)
            snapshot = MediaStats(
                width=self._width,
                height=self._height,
                codec=self._codec,
                bitrate_kbps=self._bitrate_kbps,
                frames=frames,
                dropped=self._dropped,
                rtt_ms=self._rtt_ms,
            )
        ecoule = now - previous_time
        if previous_time and ecoule > 0:
            snapshot.fps = (frames - previous_frames) / ecoule
        with self._state_lock:
            self._stats = snapshot
        self._dispatch(self.on_stats, snapshot)
        self._drain_bus()
        if self._webrtc is not None:
            self._webrtc.emit(
                "get-stats",
                None,
                Gst.Promise.new_with_change_func(self._on_webrtc_stats, None, None),
            )
        return True

    def _on_webrtc_stats(self, promise: Gst.Promise, *args) -> None:
        reply = promise.get_reply()
        if reply is None:
            return
        maintenant = time.monotonic()
        self._runner.post(lambda: self._apply_webrtc_stats(reply, maintenant))

    def _apply_webrtc_stats(self, stats: Gst.Structure,
                            maintenant: float | None = None) -> None:
        maintenant = time.monotonic() if maintenant is None else maintenant
        received: list[int] = []
        lost = 0
        rtt_ms = 0.0
        for index in range(stats.n_fields()):
            try:
                value = stats.get_value(stats.nth_field_name(index))
            except TypeError:
                # champs GstValueList : sans intérêt pour les compteurs cherchés
                continue
            if not isinstance(value, Gst.Structure):
                continue
            if value.has_field("bytes-received"):
                received.append(int(value.get_value("bytes-received")))
                if value.has_field("packets-lost"):
                    lost = max(lost, int(value.get_value("packets-lost")))
            if value.has_field("round-trip-time"):
                rtt_ms = float(value.get_value("round-trip-time")) * 1000.0
        bytes_received = max(received) if received else None

        with self._state_lock:
            self._dropped = lost
            self._rtt_ms = rtt_ms
            if bytes_received is not None:
                if self._bytes_window is None:
                    self._bytes_window = (bytes_received, maintenant)
                else:
                    octets, instant = self._bytes_window
                    ecoule = maintenant - instant
                    if ecoule >= 0.25:
                        if bytes_received >= octets:
                            self._bitrate_kbps = ((bytes_received - octets) * 8
                                                  / 1000.0 / ecoule)
                        self._bytes_window = (bytes_received, maintenant)

    # --- plomberie ---------------------------------------------------------
    def _dispatch(self, callback: Callable, *args) -> None:
        loop = self._loop

        def invoquer() -> None:
            try:
                callback(*args)
            except Exception:  # noqa: BLE001 - le plan de contrôle ne doit pas casser la session
                log.exception("callback du plan de contrôle en échec")

        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(invoquer)
        else:
            invoquer()

    def _fail(self, message: str) -> None:
        log.error("%s", message)
        self._dispatch(self.on_error, message)


def _running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None
