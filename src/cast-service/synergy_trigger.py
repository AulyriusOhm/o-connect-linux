"""Signal canal B (téléphone 17.x) déposé par cast-service sur `/start_mirror`.

La route IPC `/start_mirror` de cast-service correspond au clic « Screencast » de
l'UI 16.0.33. Le canal B `SynergyCmd` (WebSocket wss 8080) appartient à dsp-service :
on dépose donc atomiquement un petit fichier JSON que `DspEngine` consomme pour
émettre `SynergyCmd start_mirror` vers le téléphone connecté. Le déclencheur 14.x
(adb, `emulator_trigger`) reste inchangé et indépendant.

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


def notify_start_mirror(params: Optional[dict] = None,
                        log: Optional[Callable[[str], None]] = None) -> bool:
    """Écrit (atomiquement) la demande `start_mirror` pour dsp-service ; ne lève jamais."""
    path = trigger_path()
    payload = {
        "event": "start_mirror",
        "source": "cast-service",
        "ts": int(time.time() * 1000),
        "params": dict(params or {}),
    }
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
            log(f"signal canal B start_mirror non écrit ({path}) : {exc}")
        return False
