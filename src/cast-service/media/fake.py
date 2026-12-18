"""`MediaSession` factice : preuve du plan de contrôle sans GStreamer ni aiortc.

SDP volontairement bidon (aucune valeur de protocole média revendiquée ici : le SDP
réel appartient à media/sdp.py) ; stats fixes ; tous les appels sont enregistrés dans
`self.calls` pour que les selftests vérifient l'enchaînement du contrat de
`media/base.py`. Aucun import de `aiortc` ni de `av` (interdits dans ce service).
"""

from __future__ import annotations

from typing import Optional

from .base import IceCandidate, MediaSession, MediaStats, SdpDescription

FAKE_OFFER_SDP = "\r\n".join([
    "v=0",
    "o=- 4611731400430051336 2 IN IP4 127.0.0.1",
    "s=fake-cast-service-offer",
    "t=0 0",
    "a=group:BUNDLE 0",
    "m=video 9 UDP/TLS/RTP/SAVPF 96",
    "a=mid:0",
    "a=recvonly",
    "a=rtpmap:96 H264/90000",
    "",
])

FAKE_ANSWER_SDP = "\r\n".join([
    "v=0",
    "o=- 4611731400430051337 2 IN IP4 127.0.0.1",
    "s=fake-cast-service-answer",
    "t=0 0",
    "a=group:BUNDLE 0",
    "m=video 9 UDP/TLS/RTP/SAVPF 96",
    "a=mid:0",
    "a=sendonly",
    "a=rtpmap:96 H264/90000",
    "",
])

FAKE_AUDIO_OFFER_SDP = "\r\n".join([
    "v=0",
    "o=- 4611731400430051336 2 IN IP4 127.0.0.1",
    "s=fake-cast-service-audio-offer",
    "t=0 0",
    "a=group:BUNDLE audio0",
    "m=audio 9 UDP/TLS/RTP/SAVPF 111",
    "a=mid:audio0",
    "a=recvonly",
    "a=rtpmap:111 opus/48000/2",
    "",
])

FAKE_AUDIO_ANSWER_SDP = "\r\n".join([
    "v=0",
    "o=- 4611731400430051337 2 IN IP4 127.0.0.1",
    "s=fake-cast-service-audio-answer",
    "t=0 0",
    "a=group:BUNDLE audio0",
    "m=audio 9 UDP/TLS/RTP/SAVPF 111",
    "a=mid:audio0",
    "a=sendonly",
    "a=rtpmap:111 opus/48000/2",
    "",
])

FAKE_STATS = MediaStats(width=1272, height=2772, codec="H264", fps=30.0,
                        bitrate_kbps=10000.0, frames=0, dropped=0, rtt_ms=12.0)


class FakeMediaSession(MediaSession):
    """Une `MediaSession` qui n'envoie ni ne reçoit aucun média."""

    sdp = FAKE_OFFER_SDP

    def __init__(self, *args, **kwargs) -> None:
        for option in ("loop", "stun_server", "sink", "name"):
            kwargs.pop(option, None)
        self.window_size = kwargs.pop("window_size", None)
        self.video_only = bool(kwargs.pop("video_only", False))
        self.audio_only = bool(kwargs.pop("audio_only", False))
        super().__init__(*args, **kwargs)
        self.calls: list[tuple] = []
        self.closed = False
        self.keyframe_requests = 0
        self.bitrate_range: Optional[tuple[int, int]] = None
        self.fixed_stats = MediaStats(**vars(FAKE_STATS))
        self._audio_frames = 0

    def _record(self, name: str, *payload) -> None:
        self.calls.append((name, *payload))

    def create_offer(self) -> None:
        self._record("create_offer")
        sdp = FAKE_AUDIO_OFFER_SDP if self.audio_only else FAKE_OFFER_SDP
        mid = "audio0" if self.audio_only else "0"
        self.on_local_description(SdpDescription(sdp=sdp, typ="offer"))
        self.on_local_candidate(IceCandidate(mid=mid, index=0,
                                             candidate="candidate:1 1 udp 2130706431 "
                                                       "127.0.0.1 50000 typ host"))

    def create_answer(self) -> None:
        self._record("create_answer")
        sdp = FAKE_AUDIO_ANSWER_SDP if self.audio_only else FAKE_ANSWER_SDP
        self.on_local_description(SdpDescription(sdp=sdp, typ="answer"))

    def set_remote_description(self, description: SdpDescription) -> None:
        self._record("set_remote_description", description.typ, description.sdp)

    def add_remote_candidate(self, candidate: IceCandidate) -> None:
        self._record("add_remote_candidate", candidate.mid, candidate.index,
                     candidate.candidate)

    def set_bitrate_range(self, min_kbps: int, max_kbps: int) -> None:
        self.bitrate_range = (int(min_kbps), int(max_kbps))
        self._record("set_bitrate_range", min_kbps, max_kbps)

    def request_keyframe(self) -> None:
        self.keyframe_requests += 1
        self._record("request_keyframe")

    def stats(self) -> MediaStats:
        return self.fixed_stats

    def audio_frames(self) -> int:
        return self._audio_frames

    def close(self) -> None:
        self.closed = True
        self._record("close")

    # --- pilotage des tests -----------------------------------------------
    def push_stats(self, frames: int = 0, **overrides) -> MediaStats:
        stats = MediaStats(**{**vars(self.fixed_stats), "frames": frames, **overrides})
        self.fixed_stats = stats
        self.on_stats(stats)
        return stats

    def push_audio_frames(self, count: int = 1) -> None:
        self._audio_frames += int(count)

    def fail(self, message: str = "fake media failure") -> None:
        self.on_error(message)


class FakeMediaFactory:
    """Fabrique injectée dans `SignalingServer` : garde trace des sessions créées."""

    def __init__(self) -> None:
        self.sessions: list[FakeMediaSession] = []

    def __call__(self, **kwargs) -> FakeMediaSession:
        session = FakeMediaSession(**kwargs)
        self.sessions.append(session)
        return session

    def last(self) -> FakeMediaSession:
        if not self.sessions:
            raise AssertionError("aucune MediaSession créée")
        return self.sessions[-1]
