"""Déclenchement du cast côté téléphone émulé (génération 14.x) au clic UI.

Quand l'UI 16.0.33 lance le cast, elle appelle `GET /start_mirror` sur la socket
`/tmp/oplus-cast-ipc` (src/cast-service). Pour un téléphone 14.x, le flux miroir
(serveur RTSP/WFD du téléphone + `wfd_sink.py` lancé par dsp-service) démarre
quand le PC envoie au téléphone le service intent `PcCastEngineService`
(`dev.trigger.near`, cf. `docs/HEYCAST-WFD-14.md`,
`docs/CAST-E2E.md` §6 ; le script `scripts/oc-emulator-up.sh` a été retiré du dépôt le 19/12).

Ce module exécute ce trigger `adb` en sous-processus **non bloquant** (timeout
court, stderr capturé pour remonter la cause en cas d'échec) : il ne doit jamais
ralentir ni casser la réponse `/start_mirror` attendue par le main Electron.

Env :
  * `OC_EMULATOR_CAST_TRIGGER` : `1` (défaut) active, `0` désactive ;
  * `OC_EMULATOR_SERIAL`        : série adb (défaut `192.168.42.10:5555`) ;
  * `ADB`                       : binaire adb (défaut `~/Android/Sdk/platform-tools/adb`) ;
  * `OC_EMULATOR_TRIGGER_TIMEOUT` : délai max du sous-processus, secondes (défaut `5`) ;
  * extras du trigger (identiques au script historique `scripts/oc-emulator-up.sh`, retiré
    du dépôt le 19/12) :
    `OC_LAN_HOST_IP` (`192.168.42.1`), `OC_CAST_MAC` (`AABBCCDDEEFF`),
    `OC_CAST_DEV_ID` (`9F0928687F48`), `OC_CAST_DEV_TYPE` (`6`),
    `OC_CAST_DEV_NAME` (sinon nom du PC annoncé par DSP).
"""

from __future__ import annotations

import logging
import os
import shlex
import socket
import subprocess
import threading
from typing import Callable, Optional

LOG = logging.getLogger("cast.emulator")

DEFAULT_SERIAL = "192.168.42.10:5555"
DEFAULT_ADB = "~/Android/Sdk/platform-tools/adb"
DEFAULT_TIMEOUT = 5.0
DEFAULT_CAST_IP = "192.168.42.1"
DEFAULT_CAST_MAC = "AABBCCDDEEFF"
DEFAULT_CAST_DEV_ID = "9F0928687F48"
DEFAULT_CAST_DEV_TYPE = "6"

SERVICE = "com.oplus.linker/.synergy.castengine.engine.pc.PcCastEngineService"
ACTION = "dev.trigger.near"


def enabled() -> bool:
    return os.environ.get("OC_EMULATOR_CAST_TRIGGER", "1").strip() != "0"


def serial() -> str:
    return os.environ.get("OC_EMULATOR_SERIAL") or DEFAULT_SERIAL


def adb_path() -> str:
    return os.path.expanduser(os.environ.get("ADB") or DEFAULT_ADB)


def timeout_seconds() -> float:
    try:
        value = float(os.environ.get("OC_EMULATOR_TRIGGER_TIMEOUT", DEFAULT_TIMEOUT))
    except ValueError:
        return DEFAULT_TIMEOUT
    return value if value > 0 else DEFAULT_TIMEOUT


def device_name() -> str:
    for value in (os.getenv("OC_CAST_DEV_NAME"), os.getenv("DSP_DEVICE_NAME"),
                  os.getenv("OCONNECT_DEVICE_NAME"), socket.gethostname()):
        name = (value or "").strip()
        if name and name.isprintable():
            return name
    return "O+ Connect"


def command() -> list[str]:
    """Arguments adb du trigger (extras identiques au script historique scripts/oc-emulator-up.sh, retiré du dépôt le 19/12)."""
    return [
        adb_path(), "-s", serial(), "shell",
        "am", "startservice",
        "-n", SERVICE,
        "-a", ACTION,
        "--es", "OAFBackGroundScanRemoteIP",
        os.environ.get("OC_LAN_HOST_IP") or DEFAULT_CAST_IP,
        "--es", "OAFBackGroundScanRemoteMAC",
        os.environ.get("OC_CAST_MAC") or DEFAULT_CAST_MAC,
        "--es", "OAFBackGroundScanDeviceID",
        os.environ.get("OC_CAST_DEV_ID") or DEFAULT_CAST_DEV_ID,
        "--ei", "OAFBackGroundScanDeviceType",
        str(os.environ.get("OC_CAST_DEV_TYPE") or DEFAULT_CAST_DEV_TYPE),
        "--es", "OAFBackGroundScanKSCDeviceName",
        shlex.quote(device_name()),
    ]


def trigger(log: Optional[Callable[[str], None]] = None) -> Optional[subprocess.Popen]:
    """Lance le trigger adb sans attendre sa fin ; ne lève jamais.

    Le `Popen` renvoyé voit ses pipes stdout/stderr drainés par le thread de
    surveillance (`communicate`) : ne pas appeler `wait()`/`communicate()`/
    `stdout.read()` dessus depuis l'appelant.
    """
    log = log or LOG.info
    if not enabled():
        log("trigger cast émulateur désactivé (OC_EMULATOR_CAST_TRIGGER=0)")
        return None
    argv = command()
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except (OSError, ValueError) as exc:
        log(f"trigger cast émulateur non lancé ({argv[0]}): {exc}")
        return None
    timeout = timeout_seconds()
    log(f"trigger cast émulateur lancé (serial={serial()}, pid={proc.pid}, "
        f"timeout={timeout:g}s)")
    threading.Thread(target=_reap, args=(proc, timeout, log), daemon=True,
                     name="cast-emulator-trigger").start()
    return proc


def _reap(proc: subprocess.Popen, timeout: float,
          log: Callable[[str], None]) -> None:
    try:
        _out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.communicate(timeout=1.0)
        except (OSError, subprocess.TimeoutExpired):
            pass
        log(f"trigger cast émulateur : timeout {timeout:g}s, adb tué (pid={proc.pid})")
        return
    except OSError as exc:
        log(f"trigger cast émulateur : attente adb échouée ({exc})")
        return
    code = proc.returncode
    if code != 0:
        line = f"trigger cast émulateur : adb code {code}"
        text = (err or b"").decode("utf-8", "replace")
        detail = next((part.strip() for part in reversed(text.splitlines())
                       if part.strip()), "")
        if detail:
            line += f" — {detail[:200]}"
        log(line)
    else:
        log("trigger cast émulateur : adb OK")
