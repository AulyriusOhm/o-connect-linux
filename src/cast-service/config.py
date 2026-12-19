"""Configuration de cast-service : chemins IPC, port de signalisation, fabrique média.

Chaque valeur non prouvée par docs/ porte sa référence (`ODMF-SINK-SPEC.md §8` pour
les inconnues du protocole, `NATIFS-CONTRATS.md §7` pour celles du portage).
"""

from __future__ import annotations

import importlib
import os
from typing import Callable, Optional

from media.base import IceCandidate, MediaSession, MediaStats, SdpDescription

from odmf.signaling import ControlConfig

SERVICE_NAME = "cast-service"

# --- transports locaux (NATIFS-CONTRATS §2.1 et §2.3) -----------------------
# Officiel : `\\.\pipe\castipc` (Windows) / `/tmp/oplus-cast-ipc` (macOS).
# Le portage Linux reprend exactement le chemin macOS.
IPC_SOCKET = os.environ.get("CAST_IPC_SOCKET", "/tmp/oplus-cast-ipc")
# Équivalent de `\\.\pipe\castevent` : le pipe des événements `cast_callback`.
EVENT_SOCKET = os.environ.get("CAST_EVENT_SOCKET", "/tmp/oplus-cast-event")

# --- signalisation ODMF -----------------------------------------------------
# 7236 : valeur du reverse côté téléphone (odmf_server.py). `odmf.dll` n'a AUCUN port
# par défaut (ODMF-SINK-SPEC §8.1) : c'est l'application qui le choisit et le publie
# avec l'auth info. Non prouvé côté PC, donc configurable.
SIGNALING_PORT = int(os.environ.get("CAST_SIGNALING_PORT", "7236"))
# Le téléphone se connecte par le réseau local ; l'adresse par laquelle le PC se joint
# lui-même n'est pas résolue (§8.2). On écoute sur toutes les interfaces.
SIGNALING_HOST = os.environ.get("CAST_SIGNALING_HOST", "0.0.0.0")

# Identité ODMF persistante : l'id et la clé publique sont publiés hors bande, ils
# doivent survivre au redémarrage (`GetAuthInfo`, §2.2).
IDENTITY_KEY_PATH = os.environ.get("CAST_IDENTITY_KEY", "/tmp/oplus-cast-identity.pem")
IDENTITY_ID_PATH = os.environ.get("CAST_IDENTITY_ID", "/tmp/oplus-cast-identity.id")
# Identité publiée pour l'orchestrateur : c'est elle que `rsp_odmf_key` transmet au
# téléphone dans `odmf_auth_info`. Le service qui signe doit être celui qui déchiffre
# (l'officiel : `odmf.dll`, cf. docs/ETAT-CAST.md). Depuis le 2026-11-13.
IDENTITY_PUBLISH_PATH = os.environ.get("CAST_IDENTITY_PUBLISH",
                                       "/tmp/oplus-cast-identity.json")

LOG_LEVEL = os.environ.get("CAST_LOG_LEVEL", "INFO")
# Port du serveur de temps (§5.9) ; surchargeable pour des tests isolés.
TIMESYNC_PORT = int(os.environ.get("CAST_TIMESYNC_PORT", "7238"))
# Sink vidéo : `auto` (GL puis Wayland puis fakesink), `gl`, `wayland` ou `fake`.
MEDIA_SINK = os.environ.get("CAST_MEDIA_SINK", "auto")

# --- plan de contrôle -------------------------------------------------------
# Le fps transmis à StartClient est plafonné par l'UI via GetMaxCastFrameRate
# (§4.7 : 60/90/120). Le plan de contrôle n'a pas cette sonde : 30 est la valeur
# mesurée en réel (CPH2791, 19/12) qui tient sur Wi-Fi LAN avec la plage
# 500..2000 kbps (à 60 i/s sur la résolution native le téléphone émettait
# ~5,6 Mbps, le socket du PC saturait et la vidéo se figeait).
DEFAULT_FPS = int(os.environ.get("CAST_DEFAULT_FPS", "30"))
# Cible de `SET_PARAMETER` et de la plage de débit quand `/start_mirror` n'a pas été
# appelé avant la connexion du téléphone (cast-service permanent + téléphone qui se
# connecte directement après `rsp_odmf_key`). 0 = comportement historique (aucune
# cible : `SET_PARAMETER` n'est pas émis).
DEFAULT_WIDTH = int(os.environ.get("CAST_DEFAULT_WIDTH", "0"))
DEFAULT_HEIGHT = int(os.environ.get("CAST_DEFAULT_HEIGHT", "0"))
# Résolution de repli quand `/start_mirror` n'a pas encore été appelé : le SDP et
# `SET_PARAMETER` reçoivent une cible valide au lieu de 0x0. 720x1568 = 720p-
# portrait, même ratio que le téléphone 1272x2772 : mesuré à ~1,5 Mbps / 30 i/s
# sur CPH2791 (19/12), plus aucun drop et flux stable. `0x0` désactive le repli.
FALLBACK_WIDTH = int(os.environ.get("CAST_FALLBACK_WIDTH", "720"))
FALLBACK_HEIGHT = int(os.environ.get("CAST_FALLBACK_HEIGHT", "1568"))
# Transceiver audio : le téléphone 17.x refuse `m=audio` sur le chemin PC_CAST
# (`Source Release` ~100 ms après ON_ALLOW ; 20/11 et 18/12 19:21) → offre vidéo
# seule par défaut (`auto`). `CAST_VIDEO_ONLY=0` réactive `m=audio` hors Extended
# Display et hors sortie téléphone, pour un futur téléphone qui l'accepterait.
VIDEO_ONLY = os.environ.get("CAST_VIDEO_ONLY", "auto").strip().lower()
# §4.2 : les clés sont prouvées, les valeurs par défaut ne le sont pas.
ROTATES_WITH_CONTENT = os.environ.get("CAST_ROTATES_WITH_CONTENT", "1") != "0"
FOLD_ROTATES_WITH_CONTENT = os.environ.get("CAST_FOLD_ROTATES_WITH_CONTENT", "0") != "0"
# §8.12 : le bus qui offre n'est pas isolé dans le binaire ; le bus vidéo est le choix
# naturel (c'est lui qui porte le SDP BUNDLE) mais ce n'est pas une preuve.
OFFER_BUS = os.environ.get("CAST_OFFER_BUS", "video")
# §4.7 : `IsHardwareAccelerationSupported` = sonde du décodeur HEVC matériel système
# (`hevc_nvenc`/`hevc_amf`/`hevc_qsv`) — hors périmètre de ce service sous Linux.
HARDWARE_ACCELERATION = os.environ.get("CAST_HARDWARE_ACCELERATION", "0") != "0"
# §8.7 : les clés de PC_HARDWARE_INFO sont prouvées, les valeurs textuelles non.
SINK_MODEL = os.environ.get("CAST_SINK_MODEL", "OplusConnect Linux")
SINK_OTA = os.environ.get("CAST_SINK_OTA", "")
SINK_VERSION = os.environ.get("CAST_SINK_VERSION", "")
APPLICATION_ID = os.environ.get("CAST_APPLICATION_ID", "oplus-cast")
X264 = os.environ.get("CAST_X264", "1")        # §2.3 verbatim : `"x264":"1"`
GPU = os.environ.get("CAST_GPU", "unknown")
REFRESH_HZ = os.environ.get("CAST_REFRESH_HZ", "60")

# Nom du service média concret. `media/session.py` est écrit par l'agent média ; la
# fabrique accepte donc `module:Classe` ou, à défaut, la seule sous-classe de
# MediaSession du module.
MEDIA_SESSION_TARGET = os.environ.get("CAST_MEDIA_SESSION", "media.session:MediaSession")


def build_config() -> ControlConfig:
    """`ControlConfig` du plan de contrôle, rempli depuis l'environnement."""
    return ControlConfig(
        port=SIGNALING_PORT,
        host=SIGNALING_HOST,
        offer_bus=OFFER_BUS,
        application_id=APPLICATION_ID,
        x264=X264,
        sink_model=SINK_MODEL,
        sink_ota=SINK_OTA,
        sink_version=SINK_VERSION,
        fps=DEFAULT_FPS,
        width=DEFAULT_WIDTH,
        height=DEFAULT_HEIGHT,
        fallback_width=FALLBACK_WIDTH,
        fallback_height=FALLBACK_HEIGHT,
        force_video_only=_forced_video_only(),
        rotates_with_content=ROTATES_WITH_CONTENT,
        fold_rotates_with_content=FOLD_ROTATES_WITH_CONTENT,
        hardware_acceleration=HARDWARE_ACCELERATION,
        hardware_info=hardware_info(),
        timesync_port=TIMESYNC_PORT,
    )


def _forced_video_only() -> Optional[bool]:
    if VIDEO_ONLY in ("1", "true", "yes", "on"):
        return True
    if VIDEO_ONLY in ("0", "false", "no", "off"):
        return False
    return None


def _resolve_session_class() -> type:
    """`module:Classe` si le nom est explicite, sinon l'unique sous-classe de
    `media.base.MediaSession` du module (le module ré-exporte souvent l'interface)."""
    module_name, _, attribute = MEDIA_SESSION_TARGET.partition(":")
    module = importlib.import_module(module_name)
    candidate = getattr(module, attribute, None) if attribute else None
    if isinstance(candidate, type) and candidate is not MediaSession \
            and issubclass(candidate, MediaSession):
        return candidate
    for value in vars(module).values():
        if isinstance(value, type) and value is not MediaSession \
                and issubclass(value, MediaSession):
            return value
    raise ImportError(f"{MEDIA_SESSION_TARGET}: aucune sous-classe de "
                      f"media.base.MediaSession dans {module_name}")


def make_media_session(
    *,
    on_local_description: Callable[[SdpDescription], None],
    on_local_candidate: Callable[[IceCandidate], None],
    on_stats: Optional[Callable[[MediaStats], None]] = None,
    on_error: Optional[Callable[[str], None]] = None,
    video_only: bool = True,
    audio_only: bool = False,
    window_size: Optional[tuple[int, int]] | None = None,
) -> MediaSession:
    """Fabrique injectée dans `odmf/signaling.py` (contrat : media/base.py).

    `odmf/signaling.py` l'appelle par session média (bus vidéo et bus audio séparés
    du téléphone 17.x PC_CAST, ou une seule en mode combiné), avec exactement ces
    callbacks nommés ; les tests injectent `media.fake.FakeMediaSession`.

    `video_only=True` (défaut) : pas de transceiver audio dans l'offre vidéo.
    `audio_only=True` : offre audio seule (OPUS `recvonly`), pour le bus audio.
    `CAST_VIDEO_ONLY=0` (`video_only=False`) ajoute `m=audio` puis `m=video` dans une
    même offre (mode combiné historique, hors téléphone 17.x PC_CAST).
    """
    factory = _resolve_session_class()
    return factory(on_local_description=on_local_description,
                   on_local_candidate=on_local_candidate,
                   on_stats=on_stats,
                   on_error=on_error,
                   video_only=bool(video_only),
                   audio_only=bool(audio_only),
                   sink=MEDIA_SINK,
                   window_size=window_size)


def hardware_info() -> dict:
    """Corps de `PC_HARDWARE_INFO` (§4.6a) : clés prouvées, valeurs §8.7 non prouvées."""
    return {
        "pc_memory": _mem_total_gb(),
        "pc_graphics_card": GPU,
        "pc_cpu": _cpu_model(),
        "pc_screen_max_refresh_rate": REFRESH_HZ,
        "mac_system_version": "",
        "mac_chip": "",
        "pc_sdk_version": SINK_VERSION,
        "windows_os_version": SINK_OTA,
        "windows_version_number": _kernel_release(),
        "connection_type": "1",
        "hardware_acceleration": 1 if HARDWARE_ACCELERATION else 0,
    }


def _cpu_model() -> str:
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return ""


def _mem_total_gb() -> str:
    try:
        with open("/proc/meminfo", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MemTotal:"):
                    return f"{round(int(line.split()[1]) / 1048576)} GB"
    except OSError:
        pass
    return ""


def _kernel_release() -> str:
    try:
        return os.uname().release
    except OSError:
        return ""
