"""Configuration de rc-service : sockets locaux, état persisté, délégation hôte.

Chemins officiels (NATIFS-CONTRATS §2.1, `getRcUrl()`/`getRcUiUrl()` macOS) :
  `/tmp/dsprc-ipc`      HTTP /tmp/dsprc-ipc   (27 routes UI 16.0.33, scope=5)
  `/tmp/dsprcui-ipc`    HTTP /tmp/dsprcui-ipc (`/set_privacy_screen_user`)
  `/tmp/dsprc-event`    événements rc  (neon-bridge subscribeRc)
  `/tmp/dsprcui-event`  événements rcui (neon-bridge subscribeRcUi)

Chaque chemin est surchargeable par variable d'environnement pour les runs isolés
(le harnais T26 surcharge déjà `RC_IPC_SOCKET` / `RC_EVENT_SOCKET` / ...).
"""

from __future__ import annotations

import os
from pathlib import Path

SERVICE_NAME = "rc-service"


def _env(name: str, default: str) -> str:
    value = os.environ.get(name)
    return value if value else default


IPC_SOCKET = _env("RC_IPC_SOCKET", "/tmp/dsprc-ipc")
RCUI_IPC_SOCKET = _env("RCUI_IPC_SOCKET", "/tmp/dsprcui-ipc")
EVENT_SOCKET = _env("RC_EVENT_SOCKET", "/tmp/dsprc-event")
RCUI_EVENT_SOCKET = _env("RCUI_EVENT_SOCKET", "/tmp/dsprcui-event")


def _state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME")
    if base:
        return Path(base) / "oplus-connect"
    return Path.home() / ".local" / "state" / "oplus-connect"


HISTORY_PATH = _env("RC_HISTORY_PATH", str(_state_dir() / "rc-history.json"))
QUEUE_PATH = _env("RC_FILE_QUEUE_PATH", str(_state_dir() / "rc-file-queue.json"))

LOG_LEVEL = _env("RC_LOG_LEVEL", "INFO")
DRY_RUN = _env("RC_DRY_RUN", "0").strip().lower() in ("1", "true", "yes", "on")
