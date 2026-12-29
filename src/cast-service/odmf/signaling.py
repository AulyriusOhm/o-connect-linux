"""Serveur de signalisation ODMF : appairage des 2 sockets d'un device, auth, commandes.

Sources (docs/ODMF-SINK-SPEC.md) :
  §1.3  1 socket TCP accepté par bus (vidéo, audio), préfixe 16 bits BE
  §1.2  le port vient de l'application, `odmf.dll` n'en a aucun par défaut
  §2     auth ECDH P-256 + AES-256-GCM ; `PairSuccess` ouvre le chiffrement des trames
  §3.3  `is_initiator` : le bus initiateur offre, l'autre répond (les deux diffèrent)
  §3.4  `send{type:offer|answer,sdp}` (JSON en chaîne) et
         `send{type:candidate,id,label,candidate}` ; aucun SDP avant `PairSuccess`
  §4.2  `interaction` -> `SET_PARAMETER` immédiat avec les valeurs courantes
  Annexes A : `OdmfAuthRequest`/`OdmfAuthResponse`/`PairSuccess`/`ping`/`pong`/
         `customBroadcast`/`TimeSyncResult`

Le plan de contrôle ne connaît ni GStreamer ni les codecs : il parle uniquement à
`media.base.MediaSession`, instancié par la fabrique injectée (config.make_media_session,
remplacée par media/fake.py dans les selftests).
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import socket
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from media.base import IceCandidate, MediaSession, MediaStats, SdpDescription
from media import quality

from . import commands, framing, timesync
from .auth import Identity, encrypt, make_odmf_key
from .timesync import TimeSyncServer

KEEPALIVE_SECS = 20.0          # §2 keepalive : `{"cmd":"ping"}` / fenêtre pong 20 000 ms
RETRY_SECS = 2.0               # `OnClose@180449ad0` : « retrying in 2 seconds »
READ_CHUNK = 65536
STATS_LOG_SECS = 5.0           # période du journal MEDIA STATS hors consult

PLAIN_CMDS = frozenset({"OdmfAuthRequest", "OdmfAuthResponse", "AuthSuccess", "AuthFail",
                        "PairRequest", "PairSuccess", "ping", "pong", "server_overload"})

# Plafond de largeur demandée au téléphone par `image_quality` (§4.4). `auto` et
# `720` restent sur le palier 720p- que la plage 500..2000 kbps tient en réel.
IMAGE_QUALITY_MAX_WIDTH = {"auto": 720, "720": 720, "1080": 1080, "1440": 1440}

AUTO_RESTART_DELAYS = (3.0, 10.0, 30.0)


def _restart_delays_from_env() -> tuple[float, ...]:
    flag = os.environ.get("CAST_AUTO_RESTART", "1").strip().lower()
    if flag in ("0", "false", "off", "no"):
        return ()
    raw = os.environ.get("CAST_RESTART_DELAYS")
    if raw is None:
        return AUTO_RESTART_DELAYS
    delays: list[float] = []
    for item in raw.split(","):
        try:
            delay = float(item.strip())
        except ValueError:
            continue
        if delay > 0:
            delays.append(delay)
    return tuple(delays)


def is_audio_bus(bus_id: str) -> bool:
    """Bus audio = `createTransportBus` (id `%013d`) ; le bus vidéo est
    `createTransportBus ONLY_VIDEO` (id non paddé, 8 chiffres) — odmf_server.py."""
    return len(bus_id) > 8


@dataclass
class ControlConfig:
    """Valeurs du plan de contrôle. Chaque valeur non prouvée porte sa référence."""

    port: int = 7236                       # non prouvé côté PC : §8.1 (reverse Android)
    host: str = "0.0.0.0"                  # §8.2 : adresse de connexion locale non résolue
    offer_bus: str = "video"               # §8.12 : quel bus offre n'est pas isolé
    platform: str = "windows"              # §2.3 verbatim (le pair attend cette chaîne)
    local_user_name: str = "win_client"    # §2.3 verbatim
    local_user_id: str = "1234"            # §2.3 verbatim
    x264: str = "1"                        # §2.3 verbatim (`x264:"1"` = capacité codec)
    application_id: str = "oplus-cast"     # valeur locale, non porteuse de protocole
    sink_model: str = ""                   # §8.7 : contenu des champs non prouvé
    sink_ota: str = ""
    sink_version: str = ""
    width: int = 0                         # cible de `SET_PARAMETER` (§4.2), issue de /start_mirror
    height: int = 0
    fallback_width: int = 720              # repli quand /start_mirror n'est pas arrivé
    fallback_height: int = 1568
    force_video_only: Optional[bool] = None
    fps: int = 30                          # §4.7 : plafond GetMaxCastFrameRate, repli 30
    rotates_with_content: bool = True      # §4.2 : clés prouvées, valeurs non prouvées
    fold_rotates_with_content: bool = False
    image_quality: str = "auto"            # §4.4 : "auto" | "720" | "1080" | "1440"
    audio_output_source: int = 0           # §4.3 : 0 = PC, 1 = téléphone
    theme: str = "LIGHT"                   # §4.3 (`LIGHT` par défaut)
    shortcut_keys: dict = field(default_factory=dict)
    # Clés de /start_mirror (NATIFS-CONTRATS §4.3) auparavant ignorées.
    component_name: str = ""               # app cast (sinon écran entier)
    application_name: str = ""
    cast_mode: int = 0                     # 0 commun, 1 esport, 3 Extended Display
    welt_auto_hide: bool = True
    show_front_windows: bool = False
    notify_key: str = ""
    mirage_from: int = 1                   # 1 panneau, 0 notification
    main_window_bounds: dict = field(default_factory=dict)
    current_language: str = ""
    is_same_account: bool = False
    version: str = ""
    hardware_acceleration: bool = False    # §4.7 : sonde matérielle hors périmètre
    hardware_info: dict = field(default_factory=dict)   # corps §4.6a
    timesync_port: int = 7238              # §5.9 : port de l'implémentation prouvée
    timesync_enabled: bool = True           # `OMDF_TIMESYNC=0` chez l'implémentation prouvée
    server_ip: str = ""                     # IP annoncée au téléphone ; vide = déduite du pair

    def target_resolution(self) -> tuple[int, int, bool]:
        """(largeur, hauteur, repli?) : cible de /start_mirror sinon résolution de repli.

        `image_quality` plafonne la largeur demandée au téléphone : `auto` et
        `720` -> 720 (palier 720p- que la plage 500..2000 kbps tient en réel :
        1272x2772@60 faisait encoder ~5,6 Mbps et figeait le miroir), `1080` ->
        1080, `1440` -> 1440. La hauteur suit le ratio de la cible.
        """
        if self.width > 0 and self.height > 0:
            width, height, fallback = self.width, self.height, False
        elif self.fallback_width > 0 and self.fallback_height > 0:
            width, height, fallback = self.fallback_width, self.fallback_height, True
        else:
            return self.width, self.height, False
        plafond = IMAGE_QUALITY_MAX_WIDTH.get(str(self.image_quality), 720)
        if plafond > 0:
            plafond = min(plafond, quality.window_width_cap(self.main_window_bounds))
        if plafond and width > plafond:
            height = max(2, (round(height * plafond / width)) & ~1)
            width = plafond
        return width, height, fallback

    def wants_video_only(self) -> bool:
        """Offre sans `m=audio` : défaut (tél 17.x refuse `m=audio`), Extended Display,
        sortie audio téléphone, ou forcé. `force_video_only=False` ne réactive l'audio
        que hors Extended Display et hors sortie téléphone (`CAST_VIDEO_ONLY=0`)."""
        if self.cast_mode == 3 or self.audio_output_source != 0:
            return True
        if self.force_video_only is None:
            return True
        return bool(self.force_video_only)

    def wants_audio(self) -> bool:
        """Bus audio séparé 17.x (`createTransportBusForAudioAndConnect`).

        Actif par défaut quand l'audio va vers le PC (`audio_output_source=0`) hors
        Extended Display. Coupé par `CAST_VIDEO_ONLY=1` ou sortie téléphone ; le bus
        vidéo reste toujours sans `m=audio` (le téléphone lui-même est `ONLY_VIDEO`).
        """
        if self.cast_mode == 3 or self.audio_output_source != 0:
            return False
        return self.force_video_only is not True


def _pick(params: dict, *names: str):
    """Première clé présente parmi `names` (formes snake_case et camelCase officielles)."""
    for name in names:
        if name in params:
            return params[name]
    return None


def _local_ip_towards(peer_ip: str) -> str:
    """L'IP locale de l'interface qui joint ce pair (aucun paquet émis)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((peer_ip, 9))
        return sock.getsockname()[0]
    except OSError:
        return "0.0.0.0"
    finally:
        sock.close()


class Link:
    """Un socket TCP de signalisation (un des deux bus d'un device)."""

    def __init__(self, server: "SignalingServer", reader: asyncio.StreamReader,
                 writer: asyncio.StreamWriter) -> None:
        self.server = server
        self.reader = reader
        self.writer = writer
        peer = writer.get_extra_info("peername")
        self.peer_ip = peer[0] if peer else ""
        self.peer_port = peer[1] if peer else 0
        self.tag = f"{self.peer_ip}:{self.peer_port}"
        self.log = server.log
        self.framer = framing.FrameReader(log=lambda m: self.log(f"{self.tag} {m}"))
        self.odmf_key: Optional[bytes] = None
        self.shared: Optional[bytes] = None
        self.info: dict = {}
        self.bus_id = ""
        self.application_id: Optional[str] = None
        self.peer_public_key: Optional[str] = None
        self.is_audio = False
        self.is_initiator: Optional[bool] = None
        self.authed = False
        self.paired = False
        self.can_send = False
        self.sent_auth_request = False
        self.pong_received = False
        self.beats = 0
        self.last_rx = time.monotonic()
        self.pending: list[bytes] = []
        self.closed = False
        self.session: Optional["CastSession"] = None

    def close(self) -> None:
        self.closed = True
        self.can_send = False
        try:
            self.writer.close()
        except (ConnectionError, RuntimeError):
            pass

    # --- envoi -------------------------------------------------------------
    def write(self, raw: bytes) -> None:
        if self.closed:
            return
        try:
            self.writer.write(raw)
        except (ConnectionError, RuntimeError) as exc:
            self.log(f"{self.tag} SEND ECHEC {exc!r} (session perdue)")
            self.close()

    def send(self, message) -> None:
        self._emit(framing.to_payload(message), allow_queue=True)

    def _emit(self, body: bytes, allow_queue: bool) -> None:
        try:
            cmd = json.loads(body).get("cmd")
        except ValueError:
            cmd = None
        if allow_queue and cmd == "send" and not self.can_send:
            self.pending.append(body)
            self.log(f"{self.tag} queuing SDP, still no make a pair "
                     f"({len(self.pending)} en file)")
            return
        if self.odmf_key is not None and cmd not in PLAIN_CMDS:
            body = framing.seal(self.odmf_key, body)
        self.write(framing.frame(body))

    def flush(self) -> int:
        if not self.pending:
            return 0
        if not self.can_send:
            self.log(f"{self.tag} SendMessageInQueue abort, still no make a pair "
                     f"({len(self.pending)} en file)")
            return 0
        pending, self.pending = self.pending, []
        for body in pending:
            self._emit(body, allow_queue=False)
        return len(pending)

    # --- boucle ------------------------------------------------------------
    async def run(self) -> None:
        heartbeat = asyncio.create_task(self._heartbeat())
        try:
            while not self.closed:
                chunk = await self.reader.read(READ_CHUNK)
                if not chunk:
                    break
                self.last_rx = time.monotonic()
                self.framer.feed(chunk)
                while True:
                    payload = self.framer.pop()
                    if payload is None:
                        break
                    self.server.on_frame(self, payload)
                    if self.closed:
                        break
                await self.writer.drain()
        except (ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            heartbeat.cancel()
            self.close()
            self.server.on_link_closed(self)

    async def _heartbeat(self) -> None:
        """Vivacité fondée sur les trames reçues, pas sur un pong.

        Le téléphone ping toutes les ~3 s mais ne répond pas au ping du serveur par
        un pong : exiger un pong tuait le cast à 20 s (`Has not received pong`, 20/11).
        On coupe seulement si plus aucune trame n'arrive pendant `KEEPALIVE_SECS`.
        """
        try:
            while not self.closed:
                await asyncio.sleep(5.0)
                if self.closed:
                    return
                silence = time.monotonic() - self.last_rx
                if silence > KEEPALIVE_SECS:
                    self.log(f"{self.tag} Has not received any frame for {silence:.0f} s, "
                             f"heartbeat check failed, signaling server disconnected")
                    self.close()
                    return
                self.send({"cmd": "ping"})
        except asyncio.CancelledError:
            raise


class CastSession:
    """Une session miroir = 2 sockets appairés + sessions média (vidéo / audio)."""

    def __init__(self, server: "SignalingServer", video: Link, audio: Link) -> None:
        self.server = server
        self.video = video
        self.audio = audio
        self.log = server.log
        self.peer_ip = video.peer_ip
        self.device_id = getattr(server, "device_id", None)
        self.rotation = 0
        self.fold: Optional[int] = None
        self.disconnected = False
        self.success = False
        self.last_stats: Optional[MediaStats] = None
        self.remote_description: Optional[SdpDescription] = None
        self.audio_remote_description: Optional[SdpDescription] = None
        target = (server.cfg.width, server.cfg.height)
        # Le téléphone 17.x PC_CAST ouvre deux NearTransportBus : le principal est
        # `ONLY_VIDEO` (il refuse m=audio) et le second `ONLY_AUDIO` attend sa propre
        # offre. `CAST_VIDEO_ONLY=0` conserve l'ancien mode combiné (opt-in).
        self.legacy_combined = (server.cfg.force_video_only is False
                                and server.cfg.cast_mode != 3
                                and server.cfg.audio_output_source == 0)
        self.control = (self.audio if self.legacy_combined
                        and server.cfg.offer_bus == "audio" else self.video)
        video_link = self.control if self.legacy_combined else self.video
        self.media: MediaSession = server.factory(
            on_local_description=lambda description: self._on_local_description(
                description, video_link),
            on_local_candidate=lambda candidate: self._on_local_candidate(
                candidate, video_link),
            on_stats=self._on_stats,
            on_error=self._on_error,
            video_only=(server.cfg.wants_video_only() if self.legacy_combined else True),
            window_size=target if target[0] > 0 and target[1] > 0 else None,
        )
        self.audio_media: Optional[MediaSession] = None
        if not self.legacy_combined and server.cfg.wants_audio():
            self.audio_media = server.factory(
                on_local_description=lambda description: self._on_local_description(
                    description, self.audio),
                on_local_candidate=lambda candidate: self._on_local_candidate(
                    candidate, self.audio),
                on_stats=None,
                on_error=self._on_audio_error,
                video_only=True,
                audio_only=True,
            )
        self._last_stats_log = 0.0

    def start(self) -> None:
        """§3.3 : le bus initiateur offre, l'autre répond (`is_initiator` différent)."""
        if self.legacy_combined:
            other = self.audio if self.control is self.video else self.video
            self.control.is_initiator = True
            other.is_initiator = False
            self.log(f"SESSION {self.peer_ip} bus vidéo={self.video.tag} "
                     f"bus audio={self.audio.tag} offre sur "
                     f"{'audio' if self.control is self.audio else 'vidéo'} "
                     f"(device {self.device_id})")
            self.control.send({"cmd": "start_play"})
            self.log(f"{self.control.tag} START_PLAY envoyé (arme le pipeline média du téléphone)")
            self.schedule_consult()
            self.apply_bitrate_range()
            self.media.create_offer()
        else:
            self.video.is_initiator = True
            self.audio.is_initiator = True
            self.log(f"SESSION {self.peer_ip} bus vidéo={self.video.tag} "
                     f"bus audio={self.audio.tag} offres vidéo"
                     f"{' + audio' if self.audio_media is not None else ' seule'} "
                     f"(device {self.device_id})")
            self.control.send({"cmd": "start_play"})
            self.log(f"{self.control.tag} START_PLAY envoyé (arme le pipeline média du téléphone)")
            self.schedule_consult()
            self.apply_bitrate_range()
            self.media.create_offer()
            if self.audio_media is not None:
                self.audio_media.create_offer()

    def schedule_consult(self) -> None:
        """`SET_PARAMETER` par customBroadcast, plusieurs fois (legacy `consult_schedule`).

        Le téléphone met les paramètres en cache (`OdmfManager.onCustomBroadcastReceived`,
        champ `f8303r`) puis, sur `MEDIA_CONNECTED`, si le cache est non nul il applique
        et crée le virtual display SANS interaction (`apply pre-cached sink consult
        params, skip sendInteraction`, C2215a.java:359). Le cache doit donc être posé
        APRÈS enregistrement du listener OdmfManager mais AVANT MEDIA_CONNECTED.
        webrtcbin connecte l'ICE en ~0,1 s (contre plusieurs s pour aiortc) : on tire
        dès 50 ms puis en rafale courte pour couvrir cette fenêtre, plus des rappels
        tardifs (legacy `consult_schedule` : 1,3,6,10 s) au cas où.
        """
        loop = self.server._loop
        if loop is None:
            return
        for delay in (0.05, 0.1, 0.2, 0.3, 0.5, 1.0, 3.0, 6.0, 10.0):
            loop.call_later(delay, self._consult_shot, delay)

    def _consult_shot(self, delay: float) -> None:
        if self.disconnected or self.control.closed:
            return
        self.send_set_parameter(f"consult t+{delay:g}s")
        self.log(f"MEDIA STATS (consult t+{delay:g}s) {self._stats_line()}")

    def _stats_line(self) -> str:
        try:
            stats = self.media.stats()
        except Exception:                                     # noqa: BLE001
            stats = self.last_stats
        if stats is None:
            return "aucune statistique"
        line = (f"frames={stats.frames} fps={stats.fps:.1f} "
                f"bitrate={stats.bitrate_kbps:.0f}kbps {stats.width}x{stats.height} "
                f"codec={stats.codec or '-'} dropped={stats.dropped} rtt={stats.rtt_ms:.0f}ms")
        ice_stats = getattr(self.media, "ice_stats", None)
        if callable(ice_stats):
            try:
                ice = ice_stats()
                line += f" ice_bascules={ice.get('changes', 0)} ice_etats={ice.get('states', {})}"
            except Exception:                                 # noqa: BLE001
                pass
        audio_frames = 0
        found_audio = False
        for media in (self.media, self.audio_media):
            if media is None:
                continue
            getter = getattr(media, "audio_frames", None)
            if not callable(getter):
                continue
            found_audio = True
            try:
                audio_frames += int(getter())
            except Exception:                                 # noqa: BLE001
                pass
        if found_audio:
            line += f" audio_frames={audio_frames}"
        return line

    def apply_bitrate_range(self) -> None:
        """`PeerConnectionClient::SetVideoResolutionAndBitrate` (spec §4.4).

        La plage doit figurer dans NOTRE description locale (attributs `b=AS` +
        `x-google-min/max-bitrate`), donc être posée avant `create_offer()` ou
        `create_answer()`. Sans elle, l'encodeur du téléphone choisit seul son débit
        — c'est exactement ce qui degradait le miroir (docs/DIAGNOSTIC-VIDEO.md).
        Sans `/start_mirror`, la résolution de repli (1272x2772) sert de cible :
        la 1re paire ODMF a ainsi un SDP complet au lieu d'une offre nue (B6).
        """
        width, height, _ = self.server.cfg.target_resolution()
        bounds = self.server.cfg.main_window_bounds or {}
        try:
            bw, bh = int(bounds.get("width") or 0), int(bounds.get("height") or 0)
        except (TypeError, ValueError):
            bw = bh = 0
        if width <= 0 or height <= 0:
            if bw > 0 and bh > 0:
                width, height = bw, bh
                origine = "fenêtre main_window_bounds"
            else:
                origine = ""
        elif bw > 0 and bh > 0:
            # La cible réelle est déjà plafonnée (image_quality + palier de la
            # fenêtre) : la plage suit le palier de cette largeur (16/9), pas la
            # fenêtre brute (un bureau 1920x1080 avec cible 720x1568 imposait
            # 10 000 kbps au flux 720p).
            origine = f"palier de la cible {width}x{height} (fenêtre main_window_bounds)"
            width, height = quality.tier_window_for_width(width)
        else:
            # Sans bounds connus : plafonner comme une fenêtre 1280x720 plutôt que
            # la cible native du téléphone (sinon 10 000 kbps).
            width, height = quality.FALLBACK_WINDOW
            origine = "repli 1280x720 (fenêtre inconnue)"
        if width <= 0 or height <= 0:
            self.log(f"SetVideoResolutionAndBitrate: résolution inconnue "
                     f"({width}x{height}), plage de débit non imposée — "
                     f"/start_mirror doit précéder la connexion du téléphone")
            return
        rng = quality.bitrate_range(width, height)
        self.log(f"SetVideoResolutionAndBitrate: {rng.tier} resolution "
                 f"({width}x{height}, {rng.pixels} pixels, {origine}), "
                 f"min={rng.min_kbps} kbps, max={rng.max_kbps} kbps")
        self.media.set_bitrate_range(rng.min_kbps, rng.max_kbps)


    # --- callbacks de la MediaSession (peuvent venir d'un autre thread) -----
    def _on_local_description(self, description: SdpDescription, link: Link) -> None:
        self.server.call_soon(self._send_description, link, description)

    def _on_local_candidate(self, candidate: IceCandidate, link: Link) -> None:
        self.server.call_soon(self._send_candidate, link, candidate)

    def _on_stats(self, stats: MediaStats) -> None:
        self.server.call_soon(self._handle_stats, stats)

    def _on_error(self, message: str) -> None:
        self.server.call_soon(self._handle_error, message)

    def _on_audio_error(self, message: str) -> None:
        self.server.call_soon(self._handle_audio_error, message)

    def _send_description(self, link: Link, description: SdpDescription) -> None:
        inner = json.dumps({"type": description.typ, "sdp": description.sdp},
                           separators=(",", ":"))
        link.send({"cmd": "send", "msg": inner})

    def _send_candidate(self, link: Link, candidate: IceCandidate) -> None:
        self.log(f"CANDIDATE local {link.tag} {candidate.mid}/{candidate.index} "
                 f"{candidate.candidate}")
        inner = json.dumps({"type": "candidate", "id": candidate.mid,
                            "label": candidate.index, "candidate": candidate.candidate},
                           separators=(",", ":"))
        link.send({"cmd": "send", "msg": inner})

    def _handle_stats(self, stats: MediaStats) -> None:
        self.last_stats = stats
        if not self.success and stats.frames > 0:
            self.success = True
            self.server.cancel_restart()
            self.log(f"SESSION {self.peer_ip} première trame décodée "
                     f"({stats.width}x{stats.height}) -> onCastSuccess")
            self.server.emit("onCastSuccess", {})
        now = time.monotonic()
        if now - self._last_stats_log >= STATS_LOG_SECS:
            self._last_stats_log = now
            self.log(f"MEDIA STATS {self._stats_line()}")

    def _handle_error(self, message: str) -> None:
        if self.disconnected:
            self.log(f"SESSION {self.peer_ip} erreur média ignorée (session déjà fermée) : "
                     f"{message}")
            return
        self.log(f"SESSION {self.peer_ip} erreur média: {message}")
        self.server.emit("onCastFailed", {"error": message})
        desktop = self is getattr(self.server, "_desktop_session", None)
        self.end(f"erreur média: {message}")
        if not desktop:
            self.server.schedule_restart(f"erreur média: {message}")

    def _handle_audio_error(self, message: str) -> None:
        self.log(f"SESSION {self.peer_ip} erreur média audio: {message}")
        media, self.audio_media = self.audio_media, None
        if media is None:
            return
        try:
            media.close()
        except Exception as exc:                              # noqa: BLE001
            self.log(f"media.close (audio): {exc!r}")

    # --- messages du téléphone --------------------------------------------
    def _media_for(self, link: Link) -> Optional[MediaSession]:
        if link is self.video:
            return self.media
        if link is self.audio:
            return self.audio_media
        return None

    def on_description(self, link: Link, body: dict) -> None:
        typ = body.get("type")
        sdp = body.get("sdp") or ""
        media = self._media_for(link)
        if media is None:
            self.log(f"{link.tag} SDP {typ} ignoré (pas de session média pour ce bus)")
            return
        description = SdpDescription(sdp=sdp, typ=typ)
        if media is self.media:
            self.remote_description = description
        else:
            self.audio_remote_description = description
        self.log(f"SDP {typ} reçu ({len(sdp)} o) sur {link.tag}")
        media.set_remote_description(description)
        if typ == "offer":
            if media is self.media:
                self.apply_bitrate_range()
            media.create_answer()

    def on_candidate(self, link: Link, body: dict) -> None:
        media = self._media_for(link)
        if media is None:
            self.log(f"{link.tag} CANDIDATE ignoré (pas de session média pour ce bus)")
            return
        candidate = IceCandidate(mid=str(body.get("id", "0")),
                                 index=int(body.get("label", 0) or 0),
                                 candidate=str(body.get("candidate", "")))
        self.log(f"{link.tag} CANDIDATE {candidate.mid}/{candidate.index} {candidate.candidate}")
        media.add_remote_candidate(candidate)

    def on_command(self, body: dict) -> None:
        name = commands.name(body)
        if name not in commands.COMMANDS:
            self.log(f"COMMAND hors table: {str(body)[:200]}")
            return
        self.log(f"COMMAND {name} {json.dumps(body, separators=(',', ':'))[:200]}")
        if name == "interaction":
            self.send_set_parameter("interaction")
        elif name == "ROTATION":
            degrees = (int(body.get("rotation", 0) or 0) & 3) * 90
            if degrees == self.rotation:
                self.log(f"OnSourceRotation skip, already notified, rotation: {degrees}")
                return
            self.rotation = degrees
            if self.last_stats is not None:
                self.send(commands.display_resolution(self.last_stats.width,
                                                      self.last_stats.height, degrees))
        elif name == "RECONFIG_ACK":
            self.log(f"OnSetParamsResult result={body.get('result')}")
        elif name == "SOURCE_STATUS":
            fold = int(body.get("fold", 0) or 0)
            if fold != self.fold:
                self.fold = fold
                self.log(f"OnPhoneFoldStatus fold={fold}")
        elif name == "REMOTE_DISCONNECT":
            self.server.cancel_restart()
            self.end(f"REMOTE_DISCONNECT: {body.get('error')}")
        else:
            self.log(f"COMMAND {name} reçu du téléphone (sans effet côté PC)")

    def send(self, body: dict) -> None:
        """Canal `customBroadcast` (Annexes A : `SET_PARAMETER`, `ROTATION`,
        `DISPLAY_RESOLUTION`, `REMOTE_DISCONNECT` passent par là faute de DataChannel)."""
        message = json.dumps(body, separators=(",", ":"))
        self.control.send({"cmd": "customBroadcast", "data": {"msg": message}})

    def send_set_parameter(self, why: str = "") -> None:
        target = self.server.cfg
        width, height, fallback = target.target_resolution()
        if width <= 0 or height <= 0:
            # Sans /start_mirror ni repli, ne pas envoyer SET_PARAMETER 0x0.
            if not getattr(self, "_set_parameter_skipped", False):
                self._set_parameter_skipped = True
                self.log(f"SET_PARAMETER non envoyé : résolution inconnue "
                         f"({width}x{height}) ({why}) — "
                         f"/start_mirror ou CAST_DEFAULT_WIDTH/HEIGHT")
            return
        self.send(commands.set_parameter(width, height, target.fps,
                                         target.rotates_with_content,
                                         target.fold_rotates_with_content))
        origine = "résolution de repli" if fallback else ""
        suffix = f", {origine}" if origine else ""
        self.log(f"SET_PARAMETER {width}x{height}@{target.fps} ({why}{suffix})")

    def end(self, reason: str, close_media: bool = True, notify: bool = True) -> None:
        """Fin de session, dédupliquée (§4.5 : `client+0x9c` évite le double
        `REMOTE_DISCONNECT`)."""
        if self.disconnected:
            return
        self.disconnected = True
        self.log(f"SESSION FIN {self.peer_ip} ({reason})")
        if close_media:
            for media in (self.media, self.audio_media):
                if media is None:
                    continue
                try:
                    media.close()
                except Exception as exc:                          # noqa: BLE001
                    self.log(f"media.close: {exc!r}")
        for link in (self.video, self.audio):
            link.can_send = False
            link.close()
        if notify:
            self.server.emit("onCastEnd", {})
            if not getattr(self.server, "desktop_target", None) or self is self.server._desktop_session:
                self.server.notify_cast_end()
        self.server.drop_session(self)


class SignalingServer:
    """Serveur TCP de signalisation ODMF (§1.3, §2, §3.3)."""

    def __init__(self, *, factory: Callable[..., MediaSession], cfg: Optional[ControlConfig] = None,
                 identity: Optional[Identity] = None, events=None,
                 log: Optional[Callable[[str], None]] = None,
                 on_restart: Optional[Callable[[dict], object]] = None,
                 on_cast_end: Optional[Callable[[dict], object]] = None,
                 restart_delays: Optional[tuple[float, ...]] = None) -> None:
        self.factory = factory
        self.cfg = cfg or ControlConfig()
        self.identity = identity or Identity.generate()
        self.events = events
        self.log = log or logging.getLogger("cast.signaling").info
        self.on_restart = on_restart
        self.on_cast_end = on_cast_end
        self.restart_delays = (_restart_delays_from_env() if restart_delays is None
                               else tuple(restart_delays))
        self.odmf_key = make_odmf_key()
        self.sessions: list[CastSession] = []
        self.last_start_mirror: dict = {}
        self.desktop_target = None
        self._desktop_session = None
        self._desktop_timeout = None
        self.device_id: Optional[str] = None
        self._authed: list[Link] = []
        self._links: set[Link] = set()
        self._server: Optional[asyncio.AbstractServer] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._bus_counter = 0
        self._timesync: Optional[TimeSyncServer] = None
        self._restart_attempts = 0
        self._restart_handle = None
        self._restart_reason = ""

    # --- cycle de vie ------------------------------------------------------
    async def start(self) -> int:
        self._loop = asyncio.get_running_loop()
        self._server = await asyncio.start_server(self._on_connect, self.cfg.host,
                                                  self.cfg.port)
        ports = sorted({sock.getsockname()[1] for sock in self._server.sockets})
        self.log(f"New connection listener ready, Server listening on port: "
                 f"{', '.join(str(p) for p in ports)}")
        return ports[-1]

    async def stop(self) -> None:
        self.cancel_restart()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        for session in list(self.sessions):
            session.end("arrêt du service")
        for link in list(self._links):
            link.close()
        self._links.clear()
        self._authed.clear()

    async def _on_connect(self, reader: asyncio.StreamReader,
                          writer: asyncio.StreamWriter) -> None:
        link = Link(self, reader, writer)
        self._links.add(link)
        self.log(f"New connection {link.tag}")
        # L'authentification part **immédiatement**, pas à la première trame : le
        # moteur du téléphone abandonne 3 s après `createTransportBus`
        # (`cast_time=3171`, `disconnect_type=media_failed`, mesuré le 2026-11-13).
        # Attendre une trame coûtait exactement ces 3 secondes.
        self._request_auth(link)
        await link.run()

    def call_soon(self, callback, *args) -> None:
        loop = self._loop
        if loop is None:
            callback(*args)
        else:
            loop.call_soon_threadsafe(callback, *args)

    def emit(self, event: str, body: Optional[dict] = None) -> None:
        if self.events is not None:
            self.events.emit(event, body)

    # --- réception ---------------------------------------------------------
    def on_frame(self, link: Link, payload: bytes) -> None:
        self._request_auth(link)
        try:
            plain = framing.open_frame([link.odmf_key, self.odmf_key], payload)
        except ValueError as exc:
            self.log(f"{link.tag} INDECHIFFRABLE {exc!r} {payload[:32].hex()}")
            return
        body = commands.parse(plain)
        if body is None:
            self.log(f"{link.tag} trame non JSON: {plain[:200]!r}")
            return
        self.dispatch(link, body)

    def dispatch(self, link: Link, body: dict) -> None:
        cmd = body.get("cmd")
        if cmd is None:
            if commands.name(body) in commands.COMMANDS:
                self._on_command(link, body)
                return
            if body.get("type"):
                self._on_send(link, body)
                return
            if body.get("iv") and (body.get("data") or body.get("encrypt_cipher")):
                self._on_client_identity(link, body)
                return
            self.log(f"{link.tag} message sans cmd: {str(body)[:200]}")
            return
        if not link.authed and cmd not in PLAIN_CMDS:
            self.log(f"{link.tag} admission refusée avant auth: {cmd!r}")
            return
        if cmd == "ping":
            link.send({"cmd": "pong"})
        elif cmd == "pong":
            link.pong_received = True
        elif cmd == "OdmfAuthRequest":
            link.peer_public_key = body.get("public_key") or link.peer_public_key
            link.send(self._auth_response(link))
        elif cmd == "OdmfAuthResponse":
            self._on_auth_response(link, body)
        elif cmd == "PairRequest":
            self._on_pair_request(link)
        elif cmd in ("AuthSuccess", "AuthFail"):
            self.log(f"{link.tag} {cmd}: {str(body)[:160]}")
            if cmd == "AuthFail":
                link.close()
        elif cmd in ("bye", "bye_ack"):
            link.close()
        elif cmd == "send":
            self._on_send(link, body)
        elif cmd == "customBroadcast":
            self._on_custom_broadcast(link, body)
        elif cmd == "TimeSyncResult":
            self.log(f"{link.tag} TimeSyncResult offset={body.get('TimeSyncOffset')} "
                     f"rtt={body.get('TimeSyncRtt')}")
        elif cmd == "start_play":
            self.log(f"{link.tag} start_play")
        else:
            self.log(f"{link.tag} cmd inconnu: {cmd!r}")

    def _request_auth(self, link: Link) -> None:
        """`OdmfAuthRequest` part après la première trame reçue : le client ignore
        l'auth tant que son état n'est pas CONNECTED (odmf_server.py, §2.3)."""
        if link.sent_auth_request or link.authed:
            return
        link.sent_auth_request = True
        link.send({"cmd": "OdmfAuthRequest", "msg": int(time.time() * 1000),
                   "auth_version": 1})
        self.log(f"{link.tag} OdmfAuthRequest envoyé (id={self.identity.id_b64})")

    def _auth_response(self, link: Link) -> dict:
        """§2.3 verbatim (le PC se présente à un téléphone qui demande l'auth)."""
        self._bus_counter += 1
        return {"cmd": "OdmfAuthResponse",
                "local_user_name": self.cfg.local_user_name,
                "local_user_id": self.cfg.local_user_id,
                "local_transportbus_id": f"{self._bus_counter:08d}",
                "local_application_id": self.cfg.application_id,
                "platform": self.cfg.platform,
                "high_performance": "1",
                "x264": self.cfg.x264,
                "is_local_client": False}

    def _on_auth_response(self, link: Link, body: dict) -> None:
        info = body.get("auth_info")
        if info is None:
            self.log(f"{link.tag} OdmfAuthResponse sans auth_info -> AuthFail")
            link.send({"cmd": "AuthFail"})
            return
        if isinstance(info, str):
            info = commands.parse(info) or {}
        self.log(f"{link.tag} auth_info recu: {json.dumps(info)[:400]}")
        try:
            shared = self.identity.verify_client_identity(
                info["public_key"], info["iv"], info["encrypt_cipher"],
                info.get("timestamp"))
        except (KeyError, ValueError, TypeError) as exc:
            self.log(f"{link.tag} AUTH ECHEC {exc!r} (cles={sorted(info)})")
            try:
                self.log(f"{link.tag} AUTH details shared={link.shared.hex() if link.shared else None}")
            except AttributeError:
                pass
            link.send({"cmd": "AuthFail"})
            return
        link.shared = shared
        link.odmf_key = self.odmf_key
        link.authed = True
        link.info = {key: body.get(key) for key in (
            "local_user_id", "local_user_name", "local_transportbus_id",
            "local_application_id", "remote_transportbus_id", "model_name",
            "ota_version", "odmf_version")}
        ts = framing.timestamp_meta()
        inner = framing.dumps({"id": self.identity.id_b64,
                               "key": base64.b64encode(self.odmf_key).decode("ascii")})
        iv, ciphertext = encrypt(shared, inner, ts)
        link.send({"timestamp": ts.decode("ascii"),
                   "iv": base64.b64encode(iv).decode("ascii"),
                   "cmd": "AuthSuccess",
                   "encrypt_cipher": base64.b64encode(ciphertext).decode("ascii"),
                   "auth_version": 1})
        self.log(f"{link.tag} AUTH SUCCESS bus={link.info.get('local_transportbus_id')}")
        self._register(link, str(link.info.get("local_transportbus_id") or ""),
                       link.info.get("local_application_id"))

    def _on_client_identity(self, link: Link, body: dict) -> None:
        """§2.3 étape 3 : le téléphone renvoie `{id, iv, data}` (3 chaînes base64)."""
        if not link.peer_public_key:
            self.log(f"{link.tag} identité sans clé publique connue -> AuthFail")
            link.send({"cmd": "AuthFail"})
            return
        try:
            link.shared = self.identity.verify_client_identity(
                link.peer_public_key, body.get("iv"), body.get("data") or body.get("encrypt_cipher"))
        except (ValueError, TypeError) as exc:
            self.log(f"{link.tag} AUTH ECHEC {exc!r}")
            link.send({"cmd": "AuthFail"})
            return
        link.odmf_key = self.odmf_key
        link.authed = True
        self.log(f"{link.tag} AUTH SUCCESS (VerifyClientIdentity)")
        self._register(link, str(body.get("local_transportbus_id") or ""),
                       body.get("local_application_id"))

    def _register(self, link: Link, bus_id: str, application_id) -> None:
        link.bus_id = bus_id
        link.is_audio = is_audio_bus(bus_id)
        link.application_id = application_id
        self.log(f"{link.tag} , pairing_is_audio: {int(link.is_audio)} "
                 f"(bus {bus_id or '-'}, application_id {application_id!r})")
        self._try_pair(link)

    def _try_pair(self, link: Link) -> None:
        for other in list(self._authed):
            if other.closed:
                self._authed.remove(other)
                continue
            if other is link:
                continue
            if other.peer_ip != link.peer_ip:
                continue
            if other.is_audio == link.is_audio:
                self.log(f" skip candidate : already_paired={int(bool(other.session))}, "
                         f"same_initiator={int(bool(link.is_initiator == other.is_initiator))} "
                         f"(is_audio identique)")
                continue
            self._authed.remove(other)
            video, audio = (other, link) if not other.is_audio else (link, other)
            self._start_session(video, audio)
            return
        self._authed.append(link)
        self.log(f" no matching socket, authed_sockets_.size(): {len(self._authed)}")

    def _start_session(self, video: Link, audio: Link) -> Optional[CastSession]:
        target = self.desktop_target
        if target and (self._desktop_session is not None or video.peer_ip != target["remote_device_ip"]
                       or audio.peer_ip != target["remote_device_ip"]):
            video.close()
            audio.close()
            return None
        try:
            session = CastSession(self, video, audio)
            if target:
                self._desktop_session = session
                session.device_id = target["deviceId"]
                if self._desktop_timeout:
                    self._desktop_timeout.cancel()
                    self._desktop_timeout = None
            session.start()
        except Exception as exc:                          # noqa: BLE001 — panne média
            self.log(f" PAIRED {video.tag} <-> {audio.tag} mais MediaSession impossible: {exc!r}")
            self.emit("onCastFailed", {"error": str(exc)})
            video.close()
            audio.close()
            if self.desktop_target and video.peer_ip == self.desktop_target["remote_device_ip"]:
                self.notify_cast_end()
                self.release_desktop(self.desktop_target)
            else:
                self.schedule_restart(f"MediaSession impossible: {exc}")
            return None
        video.session = session
        audio.session = session
        self.sessions.append(session)
        self.note_session_started()
        self.log(f" PAIRED {video.tag} <-> {audio.tag} (is_audio 0/1)")
        return session

    def _on_pair_request(self, link: Link) -> None:
        link.paired = True
        link.can_send = True
        session = link.session
        if session is not None:
            for other in (session.video, session.audio):
                other.can_send = True
        pair = {"cmd": "PairSuccess",
                "remote_user_id": link.info.get("local_user_id") or "",
                "remote_user_name": link.info.get("local_user_name") or "",
                "remote_transportbus_id": link.bus_id,
                "platform": self.cfg.platform,
                "high_performance": "1",
                "x264": self.cfg.x264,
                "model_name": self.cfg.sink_model,
                "ota_version": self.cfg.sink_ota,
                "odmf_version": self.cfg.sink_version}
        link.send(pair)
        sent = link.flush()
        self.log(f" PAIRED {link.tag} bus={link.bus_id} PairSuccess "
                 f"({sent} SDP en file vidés)")
        self._timesync_announce(link)
        if session is not None and link is session.control:
            session.send_set_parameter("PairSuccess")

    def _timesync_announce(self, link: Link) -> None:
        """§5.9 : après `PairSuccess`, le PC annonce son serveur de temps.

        L'implémentation prouvée démarre les écouteurs au premier appairage puis envoie
        `TimeSyncServer` 0,5 s plus tard sur le socket appairé."""
        if not self.cfg.timesync_enabled:
            return
        if self._timesync is None:
            self._timesync = TimeSyncServer(self.cfg.timesync_port,
                                            log=lambda m: self.log(m))
            self._timesync.start()
        ip = self.cfg.server_ip or _local_ip_towards(link.peer_ip)
        body = timesync.announce_body(ip, self.cfg.timesync_port)
        loop = asyncio.get_event_loop()
        loop.call_later(0.5, lambda: link.send(body) if not link.closed else None)

    def _on_send(self, link: Link, body: dict) -> None:
        session = link.session
        inner = body.get("msg")
        if isinstance(inner, str):
            body = commands.parse(inner) or {}
        if session is None:
            self.log(f"{link.tag} send sans session appairée: {str(body)[:160]}")
            return
        typ = body.get("type")
        if typ in ("offer", "answer"):
            session.on_description(link, body)
        elif typ == "candidate":
            session.on_candidate(link, body)
        elif typ == "remove_candidate":
            self.log(f"{link.tag} remove_candidate ignoré")
        elif typ == "pc_codec":
            self.log(f"{link.tag} pc_codec={body.get('codec')}")
        else:
            self.log(f"{link.tag} send type={typ!r} sans effet")

    def _on_custom_broadcast(self, link: Link, body: dict) -> None:
        data = body.get("data")
        message = data.get("msg") if isinstance(data, dict) else data
        inner = commands.parse(message) if message is not None else None
        if inner is None:
            self.log(f"{link.tag} customBroadcast non JSON: {str(message)[:160]}")
            return
        if link.session is None:
            self.log(f"{link.tag} customBroadcast sans session: {str(inner)[:160]}")
            return
        if commands.name(inner):
            link.session.on_command(inner)
        elif inner.get("type"):
            self._on_send(link, inner)
        else:
            self.log(f"{link.tag} customBroadcast {str(inner)[:160]}")

    def _on_command(self, link: Link, body: dict) -> None:
        if link.session is None:
            self.log(f"{link.tag} COMMAND sans session: {str(body)[:160]}")
            return
        link.session.on_command(body)

    # --- perte de socket ---------------------------------------------------
    def on_link_closed(self, link: Link) -> None:
        self._links.discard(link)
        if link in self._authed:
            self._authed.remove(link)
        session = link.session
        self.log(f" Connection closed {link.tag} (session={bool(session)})")
        if session is not None and not session.disconnected:
            self.log(f" Connection refused; retrying in {RETRY_SECS:g} seconds")
            if self._loop is not None:
                self._loop.call_later(RETRY_SECS, self._end_lost_session,
                                      session, f"socket {link.tag} perdu")

    def _end_lost_session(self, session: CastSession, reason: str) -> None:
        if session.disconnected:
            return
        autre = any(other is not session and not other.disconnected
                    for other in self.sessions)
        desktop = session is self._desktop_session
        session.end(reason, notify=not autre)
        if not autre and not desktop:
            self.schedule_restart(reason)

    def note_session_started(self) -> None:
        self.cancel_restart(reset=False)

    def notify_cast_end(self) -> None:
        """Fin de cast (arrêt UI, erreur, REMOTE_DISCONNECT) : dsp-service doit
        libérer le clavier/tactile du téléphone (liens KMS fermés)."""
        if self.on_cast_end is None:
            return
        try:
            self.on_cast_end(dict(self.last_start_mirror or {}))
        except Exception as exc:                              # noqa: BLE001
            self.log(f"on_cast_end en échec : {exc!r}")

    def cancel_restart(self, reset: bool = True) -> None:
        if self._restart_handle is not None:
            self._restart_handle.cancel()
            self._restart_handle = None
        if reset:
            self._restart_attempts = 0

    def schedule_restart(self, reason: str) -> None:
        if self.desktop_target or self._loop is None or self.on_restart is None or not self.restart_delays:
            return
        if self._restart_handle is not None or self.sessions:
            return
        if self._restart_attempts >= len(self.restart_delays):
            self.log(f"reprise auto abandonnée après {self._restart_attempts} "
                     f"tentative(s) ({reason})")
            return
        delay = self.restart_delays[self._restart_attempts]
        self._restart_attempts += 1
        self._restart_reason = reason
        attempt = self._restart_attempts
        self.log(f"reprise auto du miroir dans {delay:g}s "
                 f"(tentative {attempt}/{len(self.restart_delays)}, {reason})")
        self._restart_handle = self._loop.call_later(delay, self._fire_restart, attempt)

    def _fire_restart(self, attempt: int) -> None:
        self._restart_handle = None
        if self.sessions:
            self.log(f"reprise auto annulée : {len(self.sessions)} session(s) active(s)")
            return
        params = dict(self.last_start_mirror or {})
        try:
            envoye = bool(self.on_restart(params))
        except Exception as exc:                              # noqa: BLE001
            envoye = False
            self.log(f"reprise auto : échec de on_restart ({exc!r})")
        self.log(f"reprise auto : start_mirror redemandé (tentative {attempt}/"
                 f"{len(self.restart_delays)}) -> {'ok' if envoye else 'échec'}")
        self.schedule_restart(self._restart_reason or "reprise auto")

    def drop_session(self, session: CastSession) -> None:
        if session in self.sessions:
            self.sessions.remove(session)
        if session is self._desktop_session:
            self.release_desktop(self.desktop_target)
        for link in (session.video, session.audio):
            link.session = None
            if link in self._authed:
                self._authed.remove(link)

    # --- commandes IPC (ipc/routes.py) -------------------------------------
    def reserve_desktop(self, target: dict) -> bool:
        if self.desktop_target or self.sessions or self._links or self._restart_handle:
            return False
        self.desktop_target = target
        self.last_start_mirror = target
        if self._loop:
            self._desktop_timeout = self._loop.call_later(60, self._expire_desktop, target)
        return True

    def _expire_desktop(self, target: dict) -> None:
        if self.desktop_target == target and self._desktop_session is None:
            self.notify_cast_end()
            self.release_desktop(target)

    def release_desktop(self, target: dict) -> None:
        if not target or target != self.desktop_target:
            return
        if self._desktop_timeout:
            self._desktop_timeout.cancel()
            self._desktop_timeout = None
        session = self._desktop_session
        self._desktop_session = self.desktop_target = None
        self.last_start_mirror = {}
        if session and not session.disconnected:
            session.end("stop_mirror bureau", notify=False)

    def start_mirror(self, params: dict) -> dict:
        """`/start_mirror` (§4.3) : mémorise la cible et les 24 clés, `SET_PARAMETER` (§4.2)."""
        self.cancel_restart()
        params = dict(params or {})
        self.last_start_mirror = params
        self.device_id = params.get("deviceId") or self.device_id
        width = int(params.get("phone_width") or 0)
        height = int(params.get("phone_height") or 0)
        if width > 0 and height > 0:
            self.cfg.width, self.cfg.height = width, height
        if params.get("image_quality"):
            self.cfg.image_quality = str(params["image_quality"])
        if params.get("audio_output_source") is not None:
            self.cfg.audio_output_source = int(params["audio_output_source"])
        if params.get("theme"):
            self.cfg.theme = str(params["theme"])
        self.cfg.component_name = str(_pick(params, "component_name", "componentName") or "")
        self.cfg.application_name = str(_pick(params, "application_name", "applicationName") or "")
        if _pick(params, "cast_mode", "castMode") is not None:
            self.cfg.cast_mode = int(_pick(params, "cast_mode", "castMode") or 0)
        if _pick(params, "welt_auto_hide", "weltAutoHide") is not None:
            self.cfg.welt_auto_hide = bool(_pick(params, "welt_auto_hide", "weltAutoHide"))
        if _pick(params, "show_front_windows", "showFrontWindows") is not None:
            self.cfg.show_front_windows = bool(
                _pick(params, "show_front_windows", "showFrontWindows"))
        shortcut_key = _pick(params, "shortcut_key", "shortcutKey")
        if isinstance(shortcut_key, dict):
            self.cfg.shortcut_keys.update({str(k): str(v) for k, v in shortcut_key.items()})
        notify_key = _pick(params, "notify_key", "notifyKey")
        if notify_key is not None:
            self.cfg.notify_key = str(notify_key)
        if _pick(params, "mirage_from", "mirageFrom") is not None:
            self.cfg.mirage_from = int(_pick(params, "mirage_from", "mirageFrom") or 0)
        bounds = _pick(params, "main_window_bounds", "mainWindowBounds")
        if isinstance(bounds, dict):
            self.cfg.main_window_bounds = dict(bounds)
        language = _pick(params, "current_language", "currentLanguage")
        if language is not None:
            self.cfg.current_language = str(language)
        same_account = _pick(params, "is_same_account", "isSameAccount")
        if same_account is not None:
            self.cfg.is_same_account = bool(same_account)
        if params.get("version") is not None:
            self.cfg.version = str(params["version"])
        for session in self.sessions:
            session.device_id = self.device_id
            session.send_set_parameter("start_mirror")
        self.log(f"/start_mirror device={self.device_id} "
                 f"target={self.cfg.width}x{self.cfg.height}@{self.cfg.fps} "
                 f"image_quality={self.cfg.image_quality} "
                 f"audio_output_source={self.cfg.audio_output_source} "
                 f"cast_mode={self.cfg.cast_mode} component={self.cfg.component_name!r} "
                 f"application={self.cfg.application_name!r} "
                 f"welt_auto_hide={self.cfg.welt_auto_hide} "
                 f"show_front_windows={self.cfg.show_front_windows} "
                 f"language={self.cfg.current_language!r} "
                 f"video_only={self.cfg.wants_video_only()} "
                 f"audio_bus={self.cfg.wants_audio()} sessions={len(self.sessions)}")
        return {"device_id": self.device_id, "image_quality": self.cfg.image_quality,
                "width": self.cfg.width, "height": self.cfg.height, "fps": self.cfg.fps,
                "audio_output_source": self.cfg.audio_output_source,
                "component_name": self.cfg.component_name,
                "application_name": self.cfg.application_name,
                "cast_mode": self.cfg.cast_mode,
                "welt_auto_hide": self.cfg.welt_auto_hide,
                "show_front_windows": self.cfg.show_front_windows}

    def stop_mirror(self, component_name: str = "", device_id=None) -> dict:
        closed = 0
        for session in list(self.sessions):
            if device_id and session.device_id and session.device_id != device_id:
                continue
            session.end(f"stop_mirror {component_name}".strip())
            closed += 1
        if not device_id or not self.device_id or str(device_id) == str(self.device_id):
            self.cancel_restart()
        self.log(f"/stop_mirror component={component_name!r} device={device_id} "
                 f"-> {closed} session(s)")
        return {"closed": closed}

    def stop_all_cast(self) -> dict:
        self.cancel_restart()
        closed = len(self.sessions)
        for session in list(self.sessions):
            session.end("stop_all_cast")
        self.log(f"/stop_all_cast -> {closed} session(s)")
        return {"closed": closed}

    def change_image_quality(self, image_quality: str) -> dict:
        """§4.4 : seule clé de qualité connue de l'UI. L'effet sur l'encodeur
        (plage de débit, résolution) appartient à media/quality.py."""
        self.cfg.image_quality = str(image_quality)
        self.log(f"/change_image_quality image_quality={self.cfg.image_quality}")
        return {"image_quality": self.cfg.image_quality}

    def change_audio_output(self, source: int) -> dict:
        """§4.3 : `audio_output_source` 0 = PC, 1 = téléphone.

        La valeur s'applique aux sessions suivantes (le transceiver audio est
        négocié à l'ouverture) ; les sessions vivantes reçoivent l'événement UI.
        """
        self.cfg.audio_output_source = int(source)
        self.emit("onAudioOutputChanged",
                  {"audio_output_source": self.cfg.audio_output_source})
        self.log(f"/change_audio_output audio_output_source={self.cfg.audio_output_source} "
                 f"(sessions actives={len(self.sessions)})")
        return {"audio_output_source": self.cfg.audio_output_source}

    def change_welt_auto_hide(self, welt_auto_hide: bool) -> dict:
        """`/change_welt_auto_hide {weltAutoHide}` (background.js@603583)."""
        self.cfg.welt_auto_hide = bool(welt_auto_hide)
        self.log(f"/change_welt_auto_hide weltAutoHide={self.cfg.welt_auto_hide}")
        return {"weltAutoHide": self.cfg.welt_auto_hide}

    def change_show_front_windows(self, show_front_windows: bool) -> dict:
        """`/change_show_front_windows {showFrontWindows}` (background.js@604559)."""
        self.cfg.show_front_windows = bool(show_front_windows)
        self.emit("onShowFrontWindows", {"showFrontWindows": self.cfg.show_front_windows})
        self.log(f"/change_show_front_windows showFrontWindows={self.cfg.show_front_windows}")
        return {"showFrontWindows": self.cfg.show_front_windows}

    def change_theme(self, theme: str) -> dict:
        self.cfg.theme = str(theme)
        self.log(f"/change_theme theme={self.cfg.theme}")
        return {"theme": self.cfg.theme}

    def set_shortcut_keys(self, keys: dict) -> dict:
        self.cfg.shortcut_keys.update(keys or {})
        self.log(f"/change_set_short_cut_key {len(self.cfg.shortcut_keys)} touche(s)")
        return {"shortcut_key": dict(self.cfg.shortcut_keys)}

    def change_hardware_acceleration(self, is_first_launch: bool, switch: bool) -> dict:
        """§4.3 : le natif répond `{supported, switch, isFirstLaunch}`."""
        self.cfg.hardware_acceleration = bool(switch)
        reply = {"supported": self.cfg.hardware_acceleration,
                 "switch": bool(switch),
                 "isFirstLaunch": bool(is_first_launch)}
        self.log(f"/change_hardware_acceleration switch={switch} "
                 f"isFirstLaunch={is_first_launch} -> {reply}")
        return reply

    def start_gamecast_setting(self) -> dict:
        """`show_esports_setting_dialog` : l'officiel relance `phoneCast.exe` en mode
        réglages (`argv=["1","1",PhoneModel]`, NATIFS-CONTRATS §1.3). Aucune fenêtre
        Qt dans ce service : la demande est seulement journalisée."""
        self.log("/start_gamecast_setting (mode réglages esport : sans effet ici)")
        return {"component_name": ""}
