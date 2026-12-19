"""Tables de qualité officielles (débit et plafond de fps).

Reproduit, valeur pour valeur :

* `PeerConnectionClient::SetVideoResolutionAndBitrate` (`PCC/FUN_18044fd50`,
  `docs/ODMF-SINK-SPEC.md` §4.4) ;
* le calcul de `SinkManager::GetMaxCastFrameRate` (export #15,
  `hardware_capability_helper.cc` `FUN_180261790`) et son décodage par
  l'appelant (`PCX/FUN_1400c5470`, §4.7).

Les seuils sont **stricts** comme dans le binaire officiel (comparaisons `>` sur
le nombre de pixels) : 1280x720 pile tombe dans `720p-`, 1920x1080 /
2560x1440 / 3840x2160 piles tombent dans 10 000/10 000 kbps.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

log = logging.getLogger(__name__)

PIXELS_720P = 921_600  # 1280 * 720
PIXELS_1080P = 2_073_600  # 1920 * 1080
PIXELS_4K = 8_294_400  # 3840 * 2160

TIER_720P_MINUS = "720p-"
TIER_1080P = "1080p"
TIER_2K = "2K"
TIER_4K_PLUS = "4K+"

# Décodage du code renvoyé par GetMaxCastFrameRate : (limite matérielle, limite source).
# Table prouvée par PCX/FUN_1400c5470 (docs/ODMF-SINK-SPEC.md §4.7).
FRAME_RATE_CODE_LIMITS: dict[int, tuple[int, int]] = {
    0: (120, 120),
    1: (90, 120),
    2: (120, 90),
    3: (60, 120),
    4: (120, 60),
}

HEVC_DECODER_PROBE_WIDTH = 3120  # 0xc30
HEVC_DECODER_PROBE_HEIGHT = 1440  # 0x5a0

TIER_WIDTH_CAPS = {
    TIER_720P_MINUS: 720,
    TIER_1080P: 1080,
    TIER_2K: 1440,
    TIER_4K_PLUS: 1440,
}
FALLBACK_WINDOW = (1280, 720)

BITRATE_RANGES = {
    TIER_4K_PLUS: (3000, 10000),
    TIER_2K: (10000, 10000),
    TIER_1080P: (10000, 10000),
    TIER_720P_MINUS: (500, 2000),
}


@dataclass(frozen=True)
class BitrateRange:
    """Plage de débit imposée à l'encodeur du téléphone, en kbps."""

    width: int
    height: int
    pixels: int
    tier: str
    min_kbps: int
    max_kbps: int

    def as_dict(self) -> dict:
        return {
            "width": self.width,
            "height": self.height,
            "pixels": self.pixels,
            "tier": self.tier,
            "min_kbps": self.min_kbps,
            "max_kbps": self.max_kbps,
        }


def tier_for(width: int, height: int) -> str:
    """Palier officiel d'une résolution, seuils stricts (aucun log)."""
    if width < 1 or height < 1:
        raise ValueError(f"[SCK] SetVideoResolutionAndBitrate failed: invalid resolution {width}x{height}")
    pixels = width * height
    if pixels > PIXELS_4K:
        return TIER_4K_PLUS
    if pixels > PIXELS_1080P:
        return TIER_2K
    if pixels > PIXELS_720P:
        return TIER_1080P
    return TIER_720P_MINUS


def bitrate_range(width: int, height: int) -> BitrateRange:
    """`SetVideoResolutionAndBitrate(w, h)` — paliers officiels, seuils stricts."""
    tier = tier_for(width, height)
    pixels = width * height
    min_kbps, max_kbps = BITRATE_RANGES[tier]
    log.info(
        "[SCK] SetVideoResolutionAndBitrate: %s resolution (%dx%d, %d pixels), "
        "min=%d kbps, max=%d kbps",
        tier,
        width,
        height,
        pixels,
        min_kbps,
        max_kbps,
    )
    log.info(
        "[SCK] SetVideoResolutionAndBitrate: Calculated bitrate range: min=%d kbps, max=%d kbps",
        min_kbps,
        max_kbps,
    )
    return BitrateRange(
        width=width,
        height=height,
        pixels=pixels,
        tier=tier,
        min_kbps=min_kbps,
        max_kbps=max_kbps,
    )


def window_width_cap(bounds) -> int:
    """Largeur maximale du palier de la fenêtre UI (repli 1280x720 si inconnue)."""
    bounds = bounds or {}
    try:
        bw = int(bounds.get("width") or 0)
        bh = int(bounds.get("height") or 0)
    except (TypeError, ValueError):
        bw = bh = 0
    if bw <= 0 or bh <= 0:
        bw, bh = FALLBACK_WINDOW
    return TIER_WIDTH_CAPS[tier_for(bw, bh)]


def tier_window_for_width(width: int) -> tuple[int, int]:
    """Fenêtre 16/9 paysage du palier correspondant à une largeur portrait."""
    return max(1, round(width * 16 / 9)), max(1, int(width))


def max_cast_frame_rate_code(
    phone_max_fps: int,
    hardware_acceleration: bool,
    hevc_decoder_max_fps: int | None = None,
    screen_refresh_hz: int | None = None,
) -> int:
    """`FUN_180261790` : renvoie le code de palier 0..4, pas un fps.

    `phone_max_fps` = « The opposite device max supports » (60/90/120),
    `hevc_decoder_max_fps` = capacité du décodeur HEVC matériel à 3120x1440,
    `screen_refresh_hz` = taux de rafraîchissement max de l'écran (None = inconnu).
    """
    log.info(
        "GetMaxCastFrameRate, hardware_acceleration: %d, opposite max fps: %d",
        int(hardware_acceleration),
        phone_max_fps,
    )
    log.info("The opposite device max supports: %d", phone_max_fps)

    if not hardware_acceleration or phone_max_fps == 60:
        code = 3 if phone_max_fps == 60 else 4
        log.info("GetMaxCastFrameRate, return %d", code)
        return code

    if hevc_decoder_max_fps is None:
        log.info("Hardware decoder query not available or H265 not supported, using default frame rate: 60")
        decoder_fps = 60
    elif hevc_decoder_max_fps <= 0:
        log.info("hardware decoder GetH265MaxFrameRate failed, max supported frame rate default to 60")
        decoder_fps = 60
    else:
        decoder_fps = hevc_decoder_max_fps
        log.info("hardware decoder maxSupportedFrameRate: %d", decoder_fps)

    if screen_refresh_hz is None or screen_refresh_hz < 0:
        log.info("Failed to get screen refresh rate, default to 60")
        log.info("GetMaxCastFrameRate, return 4")
        return 4

    log.info("The screen max refresh rates: %d", screen_refresh_hz)

    code = 4
    if decoder_fps > 89 and screen_refresh_hz > 89:
        if phone_max_fps == 90:
            code = 1
        elif phone_max_fps == 120:
            code = 2 if (decoder_fps < 120 or screen_refresh_hz < 120) else 0
    log.info("GetMaxCastFrameRate, return %d", code)
    return code


def decode_max_cast_frame_rate(code: int) -> tuple[int, int]:
    """Décodage officiel du code : (limite matérielle, limite source)."""
    if code not in FRAME_RATE_CODE_LIMITS:
        raise ValueError(f"GetMaxCastFrameRate: code inconnu {code}")
    return FRAME_RATE_CODE_LIMITS[code]


def max_cast_frame_rate(
    phone_max_fps: int,
    hardware_acceleration: bool,
    hevc_decoder_max_fps: int | None = None,
    screen_refresh_hz: int | None = None,
) -> int:
    """fps effectivement transmissible à `SET_PARAMETER`/`RECONFIG` : min des deux limites."""
    code = max_cast_frame_rate_code(
        phone_max_fps,
        hardware_acceleration,
        hevc_decoder_max_fps,
        screen_refresh_hz,
    )
    hardware_limit, source_limit = decode_max_cast_frame_rate(code)
    fps = min(hardware_limit, source_limit)
    log.info("GetMaxCastFrameRate: code %d -> max fps %d", code, fps)
    return fps
