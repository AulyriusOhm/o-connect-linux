"""Trigger `start_mirror` déposé par cast-service sur `/start_mirror`.

La route IPC `/start_mirror` de cast-service correspond au clic « Screencast » de
l'UI 16.0.33. dsp-service consomme ce fichier JSON pour : (a) émettre `SynergyCmd
start_mirror` sur le canal B wss 8080 si un téléphone y est connecté, et (b)
relancer la séquence databus `Oplus_Cast` (`rsp_odmf_key` + extras) sur la session
TL du téléphone (chemin téléphone 17.x même sans client WebSocket, switch
`DSP_PC_START_MIRROR`). Le déclencheur 14.x (adb, `emulator_trigger`) reste
inchangé et indépendant.

Chemin : `SYNERGY_TRIGGER_FILE` (défaut `/tmp/oplus-synergy-start-mirror`).
"""

from __future__ import annotations

import json
import os
import time
from typing import Callable, Optional

DEFAULT_TRIGGER_FILE = "/tmp/oplus-synergy-start-mirror"


def trigger_path() -> str:
    return os.environ.get("SYNERGY_TRIGGER_FILE", DEFAULT_TRIGGER_FILE)


def _write_trigger(payload: dict, log: Optional[Callable[[str], None]] = None) -> bool:
    path = trigger_path()
    if "desktop_session" in payload.get("params", {}):
        # Un DSP ancien diffuserait toute demande lue sur le canal historique.
        path += ".desktop"
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, separators=(",", ":"), default=str)
        os.replace(tmp, path)
        return True
    except OSError as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        if log is not None:
            log(f"trigger {payload.get('event')} non écrit ({path}) : {exc}")
        return False


def notify_start_mirror(params: Optional[dict] = None,
                        log: Optional[Callable[[str], None]] = None) -> bool:
    """Écrit (atomiquement) la demande `start_mirror` pour dsp-service ; ne lève jamais."""
    payload = {
        "event": "start_mirror",
        "source": "cast-service",
        "ts": int(time.time() * 1000),
        "params": dict(params or {}),
    }
    return _write_trigger(payload, log)


def notify_stop_mirror(params: Optional[dict] = None,
                       log: Optional[Callable[[str], None]] = None) -> bool:
    """`/stop_mirror` : dsp-service ferme les liens KMS et rend le clavier au
    téléphone (sans cast actif, le mode « saisie PC » ne doit pas rester)."""
    payload = {
        "event": "stop_mirror",
        "source": "cast-service",
        "ts": int(time.time() * 1000),
        "params": dict(params or {}),
    }
    return _write_trigger(payload, log)
