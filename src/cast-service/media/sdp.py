"""Construction et retouche du SDP local.

Répartition officielle reproduite ici (`docs/ODMF-SINK-SPEC.md` §3.2 et §4.4) :

* l'officiel ajoute un transceiver **audio** puis un transceiver **vidéo**, tous deux
  `kRecvOnly` (`PCC/FUN_18044ebb0`) : quand l'audio est activé (`video_only=False`),
  le SDP local porte `m=audio` puis `m=video`, chacun `a=recvonly` ; par défaut
  (`video_only=True`, `CAST_VIDEO_ONLY=auto`) l'offre est **vidéo seule** car le
  téléphone 17.x refuse `m=audio` sur le chemin PC_CAST (`Source Release` ~100 ms
  après ON_ALLOW) ;
* les codecs proposés sont ceux que le téléphone encode réellement (captures :
  H265 puis H264 en tête, VP8/VP9 en secours — cf. `odmf_sdp_answer_10nov_*.txt`) ;
* le levier de qualité n°1 (`SetVideoResolutionAndBitrate`) est traduit en
  attributs SDP sur la section `m=video` : `b=AS:` et
  `a=x-google-min-bitrate` / `a=x-google-max-bitrate`, calculés par `quality.py`.

Les `a=rtpmap` / `a=fmtp` de GStreamer ne sont jamais réécrits : on ne réinvente
ni les numéros de payload ni les paramètres de codec.
"""

from __future__ import annotations

import logging
from typing import Iterable, Sequence

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

log = logging.getLogger(__name__)

AUDIO_CODEC = "OPUS"
AUDIO_CLOCK_RATE = 48000
AUDIO_PAYLOAD = 111

VIDEO_CODECS: tuple[str, ...] = ("H265", "H264", "VP8", "VP9")
VIDEO_CLOCK_RATE = 90000
VIDEO_PAYLOADS: dict[str, int] = {"H265": 96, "H264": 97, "VP8": 98, "VP9": 99}

# Paramètres `fmtp` par codec, repris de l'answer officielle capturée le 12/11
# (`captures/odmf_sdp_answer_10nov_1206_h265.txt` : H264 `profile-level-id=42e01f`,
# H265 `level-id=93`). Sans eux le téléphone ne reconnaît pas H264_BASELINE
# (`No payload types with name H264`, 20/11) et l'encodeur ne démarre pas.
VIDEO_FMTP: dict[str, str] = {
    "H265": "level-id=(string)93",
    "H264": ("profile-level-id=(string)42e01f,packetization-mode=(string)1,"
             "level-asymmetry-allowed=(string)1"),
}

RECVONLY = "recvonly"


def audio_codec_preferences() -> Gst.Caps:
    """Caps `recvonly` du transceiver audio (OPUS, seul codec audio du téléphone)."""
    return Gst.Caps.from_string(
        "application/x-rtp,media=audio,encoding-name=%s,clock-rate=%d,payload=%d,"
        "encoding-params=(string)2"
        % (AUDIO_CODEC, AUDIO_CLOCK_RATE, AUDIO_PAYLOAD)
    )


def video_codec_preferences(codecs: Sequence[str] = VIDEO_CODECS) -> Gst.Caps:
    """Caps `recvonly` du transceiver vidéo, H265 puis H264 en tête."""
    inconnus = [codec for codec in codecs if codec not in VIDEO_PAYLOADS]
    if inconnus:
        raise ValueError(f"codecs vidéo non gérés: {inconnus}")
    return Gst.Caps.from_string(
        ";".join(
            "application/x-rtp,media=video,encoding-name=%s,clock-rate=%d,payload=%d%s"
            % (codec, VIDEO_CLOCK_RATE, VIDEO_PAYLOADS[codec],
               "," + VIDEO_FMTP[codec] if codec in VIDEO_FMTP else "")
            for codec in codecs
        )
    )


def inject_bitrate(sdp: str, min_kbps: int, max_kbps: int) -> str:
    """Impose la plage de débit du téléphone sur la section `m=video`.

    `b=AS:` porte la borne haute (bande passante maximale de la session, en kbps) ;
    les deux `x-google-*` portent la plage exacte attendue par l'encodeur distant.
    Idempotent : les lignes déjà présentes sont remplacées.
    """
    if min_kbps < 1 or max_kbps < 1:
        raise ValueError(f"plage de débit invalide: {min_kbps}..{max_kbps} kbps")
    if min_kbps > max_kbps:
        raise ValueError(f"plage de débit incohérente: min={min_kbps} > max={max_kbps}")

    lines, separator, trailing = _lines_and_trailing(sdp)
    start, end = _video_section(lines)

    section = [
        line
        for line in lines[start:end]
        if not line.startswith(("b=AS:", "a=x-google-min-bitrate:", "a=x-google-max-bitrate:"))
    ]
    while section and not section[-1].strip():
        section.pop()

    insertion = 1
    for index, line in enumerate(section):
        if line.startswith("c="):
            insertion = index + 1
            break
    section.insert(insertion, "b=AS:%d" % max_kbps)
    section.append("a=x-google-min-bitrate:%d" % min_kbps)
    section.append("a=x-google-max-bitrate:%d" % max_kbps)

    log.info(
        "SDP: m=video contrainte à %d..%d kbps (b=AS:%d)", min_kbps, max_kbps, max_kbps
    )
    return _join_lines(lines[:start] + section + lines[end:], separator, trailing)


def strip_rtcp_mux_only(sdp: str) -> str:
    """Retire `a=rtcp-mux-only` (RFC 8858), absent du SDP officiel.

    webrtcbin l'ajoute par défaut ; le téléphone (libortc) le refuse :
    `Invalid state for RTCP mux answer` -> `Failed to setup RTCP mux` ->
    `MEDIA_FAILED` (capture du 20/11). `a=rtcp-mux` seul suffit et est officiel.

    Le séparateur final est préservé à l'identique (un seul) : doublé, il produisait
    une ligne vide en fin de corps que `validate_local_description` refuse — c'était
    l'échec de la 1re paire ODMF quand aucune plage de débit n'était imposée.
    """
    lines, separator, trailing = _lines_and_trailing(sdp)
    epure = [line for line in lines if line.strip() != "a=rtcp-mux-only"]
    return _join_lines(epure, separator, trailing)


def is_useful_ice_candidate(candidate: str, local_ip: str | None = None) -> bool:
    """Candidat ICE local à annoncer au téléphone (B7 : IPv4 LAN + srflx seulement).

    Les candidats IPv6 (host/srflx), TCP (actif/passif) et loopback ne servent pas
    au lien LAN PC <-> téléphone : 12 des 21 candidats du run réel 2026-12-18
    étaient de ce bruit. On garde les `typ host` IPv4 non loopback et les
    `typ srflx` IPv4, transport UDP uniquement, et avec `local_ip` on écarte le
    srflx en LAN (le téléphone 17.x envoie alors par l'IP publique du routeur).
    """
    if not isinstance(candidate, str) or not candidate.strip():
        return False
    fields = candidate.split()
    if fields and fields[0].lower().startswith("a="):
        fields[0] = fields[0][2:]
    if len(fields) < 8 or fields[0].split(":", 1)[0].lower() != "candidate":
        return False
    transport = fields[2].lower()
    address = fields[4]
    if transport != "udp":
        return False
    if "." not in address or address.startswith("127.") or address == "0.0.0.0":
        return False
    if "typ" not in fields:
        return False
    typ_index = fields.index("typ")
    if typ_index + 1 >= len(fields):
        return False
    typ = fields[typ_index + 1].lower()
    if typ not in ("host", "srflx"):
        return False
    if local_ip and typ == "srflx" and "." in local_ip:
        return False
    return True


def _same_ipv4_subnet(address: str, local_ip: str) -> bool:
    if "." not in local_ip:
        return True
    return address.rsplit(".", 1)[0] == local_ip.rsplit(".", 1)[0]


def is_useful_remote_candidate(candidate: str, local_ip: str | None = None) -> bool:
    """Candidat ICE distant à retenir pour le lien LAN PC <-> téléphone.

    Le téléphone 17.x annonce aussi ses interfaces virtuelles (172.30.x, 172.18.x),
    son loopback et ses adresses IPv6 : autant de paires ICE que le PC (controlling)
    teste en vain (timeouts) -> bascules `connected <-> completed/failed`. On ne
    garde que l'IPv4 UDP host/srflx, et le même /24 que l'IP LAN du PC si connue.
    """
    if not isinstance(candidate, str) or not candidate.strip():
        return False
    fields = candidate.split()
    if fields and fields[0].lower().startswith("a="):
        fields[0] = fields[0][2:]
    if len(fields) < 8 or fields[0].split(":", 1)[0].lower() != "candidate":
        return False
    if fields[2].lower() != "udp":
        return False
    address = fields[4]
    if ":" in address or "." not in address:
        return False
    if address.startswith(("127.", "169.254.", "0.0.0.")):
        return False
    if "typ" not in fields:
        return False
    typ_index = fields.index("typ")
    if typ_index + 1 >= len(fields) or fields[typ_index + 1].lower() not in ("host", "srflx"):
        return False
    if local_ip and not _same_ipv4_subnet(address, local_ip):
        return False
    return True


def media_kinds(sdp: str) -> list[str]:
    """Types de média dans l'ordre des sections (`audio`, `video`, `application`…)."""
    return [line.split(" ", 1)[0][2:] for line in _split_lines(sdp)[0] if line.startswith("m=")]


def directions(sdp: str) -> dict[str, str]:
    """Direction négociée de chaque section (`sendonly`, `recvonly`, `sendrecv`…)."""
    resultat: dict[str, str] = {}
    kind: str | None = None
    for line in _split_lines(sdp)[0]:
        if line.startswith("m="):
            kind = line.split(" ", 1)[0][2:]
            resultat[kind] = "sendrecv"
        elif kind is not None and line.startswith("a="):
            attribut = line[2:]
            if attribut in ("sendonly", "recvonly", "sendrecv", "inactive"):
                resultat[kind] = attribut
    return resultat


def validate_local_description(sdp: str) -> None:
    """Échoue si le SDP local ne suit pas la forme officielle.

    Trois formes sont valides : vidéo seule (bus vidéo 17.x), audio seul (bus audio
    17.x) et audio puis vidéo (SDP officiel / mode combiné). Tous les médias sont
    `recvonly` ou `inactive` ; toute autre forme signale une régression du plan média.
    """
    kinds = media_kinds(sdp)
    if not any(kind in kinds for kind in ("audio", "video")):
        raise RuntimeError(f"SDP local sans m=audio ni m=video: {kinds}")
    if "audio" in kinds and "video" in kinds and kinds.index("audio") > kinds.index("video"):
        raise RuntimeError(f"SDP local: m=audio doit précéder m=video: {kinds}")
    sens = directions(sdp)
    for kind in ("audio", "video"):
        if kind in sens and sens[kind] not in (RECVONLY, "inactive"):
            raise RuntimeError(f"SDP local: {kind} doit être recvonly, reçu {sens[kind]}")
    lignes, _ = _split_lines(sdp)
    if any(not ligne.strip() for ligne in lignes[:-1]):
        raise RuntimeError("SDP local: ligne vide dans le corps (attribut hors section)")


def _split_lines(sdp: str) -> tuple[list[str], str]:
    separator = "\r\n" if "\r\n" in sdp else "\n"
    return sdp.split(separator), separator


def _lines_and_trailing(sdp: str) -> tuple[list[str], str, bool]:
    lines, separator = _split_lines(sdp)
    trailing = sdp.endswith(separator)
    if trailing and lines and lines[-1] == "":
        lines = lines[:-1]
    return lines, separator, trailing


def _join_lines(lines: list[str], separator: str, trailing: bool) -> str:
    text = separator.join(lines)
    return text + separator if trailing else text


def _video_section(lines: Iterable[str]) -> tuple[int, int]:
    lines = list(lines)
    start = None
    for index, line in enumerate(lines):
        if line.startswith("m=video "):
            start = index
            break
    if start is None:
        raise RuntimeError("SDP sans section m=video")
    end = start + 1
    while end < len(lines) and not lines[end].startswith("m="):
        end += 1
    return start, end
