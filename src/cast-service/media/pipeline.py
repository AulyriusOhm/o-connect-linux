"""Pipeline GStreamer de réception (`docs/ARCHITECTURE.md` §Plan média Linux).

Un seul `webrtcbin` (ICE via libnice + DTLS-SRTP, un seul serveur ICE : le STUN
Google officiel, aucun TURN — cf. `docs/ODMF-SINK-SPEC.md` §3.1), deux branches
montées dynamiquement sur les pads entrants :

    video: rtph26{4,5}depay | rtpvp{8,9}depay -> parse -> décodeur
           -> glupload -> glcolorconvert -> glimagesink (sync=false)
    audio: rtpopusdepay -> opusdec -> audioconvert -> audioresample -> autoaudiosink

Choix des décodeurs par `gst_element_factory_find` : les décodeurs VA-API
(`vah264dec`/`vah265dec`) sont préférés s'ils existent, sauf si
`CAST_SOFTWARE_DECODE=1` impose les seuls décodeurs logiciels.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Callable

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

log = logging.getLogger(__name__)

# Vide = pas de STUN (défaut : application LAN-only ; sans Internet, la résolution du
# serveur STUN attend un délai d'E/S à chaque session et ne donne aucun candidat).
STUN_SERVER = os.environ.get("CAST_STUN_SERVER", "")

VIDEO_CHAINS: dict[str, dict] = {
    "H265": {
        "depay": "rtph265depay",
        "parse": "h265parse",
        "hardware": ("vah265dec", "nvh265dec", "vaapih265dec"),
        "decoders": ("libde265dec", "avdec_h265"),
    },
    "H264": {
        "depay": "rtph264depay",
        "parse": "h264parse",
        "hardware": ("vah264dec", "nvh264dec", "vaapih264dec"),
        "decoders": ("openh264dec", "avdec_h264"),
    },
    "VP8": {
        "depay": "rtpvp8depay",
        "parse": None,
        "decoders": ("vp8dec", "avdec_vp8"),
    },
    "VP9": {
        "depay": "rtpvp9depay",
        "parse": None,
        "decoders": ("vp9dec", "avdec_vp9"),
    },
}

AUDIO_CHAIN = {
    "depay": "rtpopusdepay",
    "decoder": "opusdec",
    "converters": ("audioconvert", "audioresample"),
    "sink": "autoaudiosink",
}

SINK_GL: tuple[tuple[str, dict], ...] = (
    ("glupload", {}),
    ("glcolorconvert", {}),
    ("glimagesink", {"sync": False, "force-aspect-ratio": True}),
)
SINK_WAYLAND: tuple[tuple[str, dict], ...] = (
    ("videoconvert", {}),
    ("waylandsink", {"sync": False, "force-aspect-ratio": True}),
)
SINK_FAKE: tuple[tuple[str, dict], ...] = (("fakesink", {"sync": False}),)


@dataclass
class Branch:
    """Branche montée dans le pipeline ; `decoder` sert de point de mesure."""

    element: Gst.Element
    decoder: Gst.Element | None
    codec: str
    sink: Gst.Element | None = None


def has_element(name: str) -> bool:
    return Gst.ElementFactory.find(name) is not None


def pick_decoder(spec: dict) -> str:
    candidates = spec["decoders"]
    if os.environ.get("CAST_SOFTWARE_DECODE") != "1":
        candidates = spec.get("hardware", ()) + candidates
    for name in candidates:
        if has_element(name):
            return name
    raise RuntimeError(
        "aucun décodeur disponible parmi %s (vérifier gst-inspect-1.0)" % (candidates,)
    )


def create_pipeline(name: str = "odmf-cast", stun_server: str = STUN_SERVER) -> tuple[Gst.Pipeline, Gst.Element]:
    """`webrtcbin name=pc` + le seul serveur ICE de l'officiel."""
    webrtc = Gst.ElementFactory.make("webrtcbin", "pc")
    if webrtc is None:
        raise RuntimeError("webrtcbin indisponible (paquet gstreamer1-plugins-bad)")
    webrtc.set_property("stun-server", stun_server)
    # L'officiel groupe les deux pistes : le bus vidéo porte le BUNDLE
    # (`is_initiator` sur `bus+0x38`, docs/ODMF-SINK-SPEC.md §3.3). webrtcbin vaut
    # `bundle-policy=none` par défaut, ce qui produit une offre SANS
    # `a=group:BUNDLE` : le moteur du téléphone la refuse et relâche la capture
    # (« Source Release » 50 ms après PairSuccess). Mesuré le 2026-11-13.
    webrtc.set_property("bundle-policy", "max-bundle")
    pipeline = Gst.Pipeline.new(name)
    pipeline.add(webrtc)
    return pipeline, webrtc


def codec_from_caps(caps: Gst.Caps | None) -> str | None:
    """Nom de codec d'un pad entrant, ou None si le média n'est pas géré."""
    if caps is None or caps.get_size() == 0:
        return None
    structure = caps.get_structure(0)
    if not structure.has_name("application/x-rtp"):
        return None
    encoding = structure.get_string("encoding-name")
    media = structure.get_string("media")
    if media == "video" and encoding in VIDEO_CHAINS:
        return encoding
    if media == "audio" and encoding == "OPUS":
        return "OPUS"
    return None


def wire_signals(
    webrtc: Gst.Element,
    *,
    on_negotiation_needed: Callable[[], None],
    on_ice_candidate: Callable[[int, str], None],
    on_pad_added: Callable[[Gst.Pad], None],
) -> None:
    """Câble les trois signaux du plan média ; les signatures GStreamer restent ici."""
    webrtc.connect("on-negotiation-needed", lambda *_: on_negotiation_needed())
    webrtc.connect("on-ice-candidate", lambda _w, mline, cand: on_ice_candidate(int(mline), cand))
    webrtc.connect("pad-added", lambda _w, pad: on_pad_added(pad))


def build_video_branch(codec: str, sink: str = "auto") -> Branch:
    spec = VIDEO_CHAINS.get(codec)
    if spec is None:
        raise ValueError(f"codec vidéo non géré: {codec}")

    elements = [_element(spec["depay"])]
    if spec["parse"]:
        elements.append(_element(spec["parse"]))
    decoder_factory = pick_decoder(spec)
    decoder = _element(decoder_factory)
    decoder.set_name("dec")
    elements.append(decoder)
    sink_chain_elements = _sink_elements(sink)
    elements.extend(_element(factory, props) for factory, props in sink_chain_elements)
    sink_element = elements[-1]
    sink_element.set_name("videosink")
    factories = ([spec["depay"]] + ([spec["parse"]] if spec["parse"] else [])
                 + [decoder_factory] + [factory for factory, _ in sink_chain_elements])
    log.info("branche vidéo %s: %s", codec, " ! ".join(factories))
    return Branch(element=_pack(f"video-{codec.lower()}", elements), decoder=decoder,
                  codec=codec, sink=sink_element)


def build_audio_branch(sink: str = "auto") -> Branch:
    elements = [_element(AUDIO_CHAIN["depay"])]
    decoder = _element(AUDIO_CHAIN["decoder"])
    decoder.set_name("dec")
    elements.append(decoder)
    if sink == "fake":
        elements.append(_element("fakesink", {"sync": False}))
        factories = [AUDIO_CHAIN["depay"], AUDIO_CHAIN["decoder"], "fakesink"]
    else:
        elements.extend(_element(name) for name in AUDIO_CHAIN["converters"])
        elements.append(_element(AUDIO_CHAIN["sink"]))
        factories = [AUDIO_CHAIN["depay"], AUDIO_CHAIN["decoder"],
                     *AUDIO_CHAIN["converters"], AUDIO_CHAIN["sink"]]
    log.info("branche audio: %s", " ! ".join(factories))
    return Branch(element=_pack("audio-opus", elements), decoder=decoder, codec="OPUS")


def sink_chain(kind: str = "auto") -> tuple[tuple[str, dict], ...]:
    """Chaîne de rendu vidéo (`auto` : GL si affichage joignable, sinon fakesink)."""
    return _sink_elements(kind)


def build_elementary_branch(codec: str, sink: str = "auto") -> Branch:
    """Branche de décodage d'un flux élémentaire (sortie de `tsdemux` WFD/HeyCast).

    Même choix de décodeur et de rendu que la branche WebRTC
    (`build_video_branch`), sans dépayloadeur RTP : `parse -> décodeur -> sink`.
    """
    spec = VIDEO_CHAINS.get(codec)
    if spec is None:
        raise ValueError(f"codec vidéo non géré: {codec}")
    elements = [_element(spec["parse"])] if spec["parse"] else []
    decoder = _element(pick_decoder(spec))
    decoder.set_name("dec")
    elements.append(decoder)
    elements.extend(_element(factory, props) for factory, props in _sink_elements(sink))
    sink_element = elements[-1]
    sink_element.set_name("videosink")
    # Branche ajoutée dynamiquement (pad-added) dans un pipeline déjà PLAYING :
    # un sink async=true attendrait un preroll que le flux de muxage bloque.
    if sink_element.find_property("async") is not None:
        sink_element.set_property("async", False)
    log.info(
        "branche élémentaire %s: %s", codec, " ! ".join(e.get_name() for e in elements)
    )
    return Branch(element=_pack(f"es-{codec.lower()}", elements), decoder=decoder,
                  codec=codec, sink=sink_element)


def attach(pipeline: Gst.Pipeline, pad: Gst.Pad, branch: Branch) -> None:
    """Monte la branche sur le pad entrant et la met à l'état du pipeline."""
    pipeline.add(branch.element)
    branch.element.sync_state_with_parent()
    resultat = pad.link(branch.element.get_static_pad("sink"))
    if resultat != Gst.PadLinkReturn.OK:
        branch.element.set_state(Gst.State.NULL)
        raise RuntimeError(
            f"liaison {pad.get_name()} -> {branch.element.get_name()} refusée: {resultat}"
        )


def _sink_elements(kind: str) -> tuple[tuple[str, dict], ...]:
    choix = {
        "gl": (SINK_GL,),
        "wayland": (SINK_WAYLAND,),
        "fake": (SINK_FAKE,),
        "auto": (SINK_GL, SINK_WAYLAND, SINK_FAKE) if _display_available() else (SINK_FAKE,),
    }
    if kind not in choix:
        raise ValueError(f"sink inconnu: {kind} (attendu: auto, gl, wayland, fake)")
    for chain in choix[kind]:
        if all(has_element(factory) for factory, _ in chain):
            return chain
    raise RuntimeError(f"aucune chaîne de rendu disponible pour sink={kind}")


def _display_available() -> bool:
    """Vrai si un serveur d'affichage joignable existe (socket Unix X11/Wayland).

    Un `DISPLAY`/`WAYLAND_DISPLAY` posé sans serveur derrière (session fermée) fait
    échouer `glimagesink` au changement d'état et tue la session média ; on retombe
    alors sur `fakesink` plutôt que de perdre le miroir.
    """
    wayland = os.environ.get("WAYLAND_DISPLAY", "")
    if wayland:
        base = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        path = wayland if os.path.isabs(wayland) else os.path.join(base, wayland)
        if os.path.exists(path):
            return True
    host, sep, rest = os.environ.get("DISPLAY", "").rpartition(":")
    if not sep:
        return False
    number = rest.split(".")[0]
    if not number.isdigit():
        return False
    if host and host != "unix":
        return True
    return os.path.exists(f"/tmp/.X11-unix/X{number}")


def _element(factory: str, properties: dict | None = None) -> Gst.Element:
    element = Gst.ElementFactory.make(factory, None)
    if element is None:
        raise RuntimeError(f"élément GStreamer introuvable: {factory}")
    for name, value in (properties or {}).items():
        element.set_property(name, value)
    return element


def _pack(name: str, elements: list[Gst.Element]) -> Gst.Element:
    bin_media = Gst.Bin.new(name)
    for element in elements:
        bin_media.add(element)
    for amont, aval in zip(elements, elements[1:]):
        if not amont.link(aval):
            raise RuntimeError(
                f"{bin_media.get_name()}: {amont.get_name()} ne se lie pas à {aval.get_name()}"
            )
    bin_media.add_pad(Gst.GhostPad.new("sink", elements[0].get_static_pad("sink")))
    return bin_media
