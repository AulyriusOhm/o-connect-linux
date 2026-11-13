"""COMMAND ODMF du plan de contrôle (corps JSON exacts de la spec).

Sources (docs/ODMF-SINK-SPEC.md) :
  §4.2  `SET_PARAMETER`  `SM/SendExpectedMediaParams@1800087d0` — 5 champs
  §4.3  `RECONFIG`       `SM/FUN_180010600`  (`max(x,0)` sur width/height, 0 si fps ≤ 0)
        `RECONFIG_ACK`   `SM/ParseReceivedData@180013df0` → `OnSetParamsResult(id, true)`
  §4.5  `DISPLAY_RESOLUTION`, `ROTATION`, `SUB_MODE`, `SOURCE_STATUS`,
        `REMOTE_DISCONNECT` (`SM/NotifyDisplayResolution@180006980`,
        `SM/NotifySubModeChanged@180006320`, `SM/FUN_180013df0`)
  §4.6  `PC_HARDWARE_INFO` (`ENGX/FUN_18024f990`), `EXTENDED_VIDEO_CONFIG`
        (`ENGX/FUN_180250320`), `VIDEO_BITRATE_ANALYTICS` (`ENGX/FUN_1802508d0`)
Le discriminant est **la clé `COMMAND`**, jamais `type` (odmf_proto §8).
`interaction` est la sonde d'état du téléphone : elle exige un `SET_PARAMETER`
immédiat avec les valeurs courantes (§4.2).
"""

from __future__ import annotations

import json
from typing import Optional, Union

COMMANDS = {
    "interaction": ("téléphone -> PC", ()),
    "SET_PARAMETER": ("PC -> téléphone",
                      ("width", "height", "fps", "rotatesWithContent",
                       "foldRotatesWithContent")),
    "RECONFIG": ("PC -> téléphone", ("width", "height", "fps")),
    "RECONFIG_ACK": ("téléphone -> PC", ("result",)),
    "DISPLAY_RESOLUTION": ("PC -> téléphone", ("width", "height", "rotation")),
    "ROTATION": ("téléphone -> PC", ("rotation",)),
    "SUB_MODE": ("les deux", ("subMode", "force")),
    "REMOTE_DISCONNECT": ("les deux", ("error",)),
    "SOURCE_STATUS": ("téléphone -> PC", ("fold",)),
    "PC_HARDWARE_INFO": ("PC -> téléphone", ("data",)),
    "EXTENDED_VIDEO_CONFIG": ("PC -> téléphone", ("data",)),
    "VIDEO_BITRATE_ANALYTICS": ("PC -> téléphone", ("data",)),
}

HARDWARE_INFO_KEYS = (
    "pc_memory", "pc_graphics_card", "pc_cpu", "pc_screen_max_refresh_rate",
    "mac_system_version", "mac_chip", "pc_sdk_version", "windows_os_version",
    "windows_version_number", "connection_type", "hardware_acceleration",
)
EXTENDED_VIDEO_CONFIG_KEYS = ("video_width", "video_height", "video_framerate",
                              "video_codec")
VIDEO_BITRATE_ANALYTICS_KEYS = ("min_video_bitrate", "max_video_bitrate")

Payload = Union[str, bytes, dict]


def command(name: str, **fields) -> dict:
    if name not in COMMANDS:
        raise ValueError(f"COMMAND hors table: {name!r}")
    return {"COMMAND": name, **fields}


def data_command(name: str, keys: tuple, data: dict) -> dict:
    unknown = set(data) - set(keys)
    if unknown:
        raise ValueError(f"{name}: clés non prouvées {sorted(unknown)}")
    missing = [key for key in keys if key not in data]
    if missing:
        raise ValueError(f"{name}: clés manquantes {missing}")
    return command(name, data={key: data[key] for key in keys})


def set_parameter(width: int, height: int, fps: int, rotates_with_content: bool,
                  fold_rotates_with_content: bool) -> dict:
    return command("SET_PARAMETER", width=int(width), height=int(height), fps=int(fps),
                   rotatesWithContent=bool(rotates_with_content),
                   foldRotatesWithContent=bool(fold_rotates_with_content))


def reconfig(width: int, height: int, fps: int) -> dict:
    """§4.3 : `width = max(w,0)`, `height = max(h,0)`, `fps = fps si fps > 0 sinon 0`."""
    return command("RECONFIG", width=max(int(width), 0), height=max(int(height), 0),
                   fps=int(fps) if int(fps) > 0 else 0)


def display_resolution(width: int, height: int, rotation: int) -> dict:
    return command("DISPLAY_RESOLUTION", width=int(width), height=int(height),
                   rotation=int(rotation))


def sub_mode(sub_mode: int, force: bool) -> dict:
    return command("SUB_MODE", subMode=int(sub_mode), force=bool(force))


def remote_disconnect(error: str) -> dict:
    return command("REMOTE_DISCONNECT", error=str(error))


def pc_hardware_info(data: dict) -> dict:
    return data_command("PC_HARDWARE_INFO", HARDWARE_INFO_KEYS, data)


def extended_video_config(width: int, height: int, framerate: int, codec: str) -> dict:
    return data_command("EXTENDED_VIDEO_CONFIG", EXTENDED_VIDEO_CONFIG_KEYS, {
        "video_width": int(width), "video_height": int(height),
        "video_framerate": int(framerate), "video_codec": str(codec)})


def video_bitrate_analytics(min_kbps: int, max_kbps: int) -> dict:
    """Entiers **kbps** ; `max <= 0` signifie « pas de débit dans les params »
    (l'officiel n'émet alors rien, §4.6c)."""
    return data_command("VIDEO_BITRATE_ANALYTICS", VIDEO_BITRATE_ANALYTICS_KEYS,
                        {"min_video_bitrate": int(min_kbps),
                         "max_video_bitrate": int(max_kbps)})


def rotation_of_degrees(degrees: int) -> int:
    """`ROTATION` reçu = quarts de tour 0..3 ; le PC mémorise `rotation * 0x5a` (§4.5)."""
    return (int(degrees) // 90) & 3


def parse(payload: Payload) -> Optional[dict]:
    """Payload (dict, JSON str/bytes, avec ou sans double encodage) -> corps, ou None."""
    if isinstance(payload, dict):
        return payload
    text = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else str(payload)
    try:
        body = json.loads(text)
    except ValueError:
        return None
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except ValueError:
            return None
    return body if isinstance(body, dict) else None


def name(body: Optional[dict]) -> Optional[str]:
    return body.get("COMMAND") if isinstance(body, dict) else None
