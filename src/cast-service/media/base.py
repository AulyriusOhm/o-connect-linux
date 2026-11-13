"""Frontière plan de contrôle <-> plan média.

Le plan de contrôle (odmf/) ne connaît ni GStreamer ni les codecs : il ne manipule
que des chaînes SDP et des candidats ICE. Le plan média (media/) ne connaît ni ODMF
ni le transport de signalisation : il expose exactement cette interface.

Toute évolution de cette interface doit rester symétrique : ajouter une méthode ici
sans l'implémenter des deux côtés est une erreur.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional


@dataclass
class SdpDescription:
    sdp: str
    typ: str  # "offer" | "answer"


@dataclass
class IceCandidate:
    mid: str
    index: int
    candidate: str


@dataclass
class MediaStats:
    """Compteurs remontés au plan de contrôle et présentés à l'UI.

    `bitrate_kbps` et `fps` sont mesurés sur le flux effectivement reçu, pas
    déduits du SDP.
    """

    width: int = 0
    height: int = 0
    codec: str = ""
    fps: float = 0.0
    bitrate_kbps: float = 0.0
    frames: int = 0
    dropped: int = 0
    rtt_ms: float = 0.0

    def as_dict(self) -> dict:
        return {
            "width": self.width,
            "height": self.height,
            "codec": self.codec,
            "fps": round(self.fps, 2),
            "bitrate_kbps": round(self.bitrate_kbps, 1),
            "frames": self.frames,
            "dropped": self.dropped,
            "rtt_ms": round(self.rtt_ms, 1),
        }


class MediaSession:
    """Une session média = une paire de sockets ODMF (bus vidéo + bus audio).

    Callbacks injectés à la construction :
      on_local_description(SdpDescription) -> None      SDP local prêt à envoyer
      on_local_candidate(IceCandidate) -> None          candidat local à envoyer
      on_stats(MediaStats) -> None                      périodique
      on_error(str) -> None                             erreur fatale de session
    """

    def __init__(
        self,
        on_local_description: Callable[[SdpDescription], None],
        on_local_candidate: Callable[[IceCandidate], None],
        on_stats: Optional[Callable[[MediaStats], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.on_local_description = on_local_description
        self.on_local_candidate = on_local_candidate
        self.on_stats = on_stats or (lambda stats: None)
        self.on_error = on_error or (lambda message: None)

    # --- négociation -------------------------------------------------------
    def create_offer(self) -> None:
        """Déclenche la création d'une offre ; le résultat arrive par
        `on_local_description`."""
        raise NotImplementedError

    def create_answer(self) -> None:
        raise NotImplementedError

    def set_remote_description(self, description: SdpDescription) -> None:
        raise NotImplementedError

    def add_remote_candidate(self, candidate: IceCandidate) -> None:
        raise NotImplementedError

    # --- pilotage ----------------------------------------------------------
    def set_bitrate_range(self, min_kbps: int, max_kbps: int) -> None:
        """Impose la plage de débit de l'encodeur distant (voir media/quality.py)."""
        raise NotImplementedError

    def request_keyframe(self) -> None:
        raise NotImplementedError

    def stats(self) -> MediaStats:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError
