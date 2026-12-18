"""Délégation des actions RC à l'hôte Linux (verrouillage, inhibition, audio, version).

Chaque action est une commande système choisie selon les binaires disponibles
(`loginctl`, `systemd-inhibit`, `wpctl`, `pactl`). `dry_run=True` (ou un `runner`
injecté) permet aux selftests de vérifier les commandes exactes sans toucher à la
session de l'hôte.
"""

from __future__ import annotations

import logging
import os
import platform
import shutil
import subprocess
from typing import Callable, Optional

INHIBIT_CMD = ["systemd-inhibit", "--what=idle:sleep", "--who=O+ Connect",
               "--why=Remote control session", "sleep", "infinity"]

OS_RELEASE = "/etc/os-release"


class HostActions:
    def __init__(self, *, dry_run: bool = False,
                 log: Optional[Callable[[str], None]] = None,
                 run: Optional[Callable[[list], dict]] = None,
                 popen: Optional[Callable[[list], object]] = None,
                 which: Callable[[str], Optional[str]] = shutil.which) -> None:
        self.dry_run = dry_run
        self.log = log or logging.getLogger("rc.host").info
        self._run_hook = run
        self._popen_hook = popen
        self.which = which
        self.commands: list[list[str]] = []
        self._inhibit = None

    # --- exécution -----------------------------------------------------------
    def _run(self, cmd: list[str], timeout: float = 3.0) -> dict:
        self.commands.append(list(cmd))
        if self.dry_run:
            self.log("dry-run hôte : " + " ".join(cmd))
            return {"ok": True, "dry_run": True, "cmd": list(cmd)}
        if self._run_hook is not None:
            return self._run_hook(list(cmd))
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            return {"ok": proc.returncode == 0, "cmd": list(cmd),
                    "returncode": proc.returncode,
                    "stdout": proc.stdout.strip()[:400],
                    "stderr": proc.stderr.strip()[:400]}
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.log(f"hôte : {' '.join(cmd)} -> {exc!r}")
            return {"ok": False, "cmd": list(cmd), "error": repr(exc)}

    def _pick(self, *candidates: tuple[str, list[str]]) -> Optional[list[str]]:
        for binary, cmd in candidates:
            if self.dry_run or self.which(binary):
                return list(cmd)
        return None

    # --- contrôle de session -------------------------------------------------
    def lock_screen(self) -> dict:
        cmd = self._pick(("loginctl", ["loginctl", "lock-session"]),
                         ("xdg-screensaver", ["xdg-screensaver", "lock"]),
                         ("gnome-screensaver-command", ["gnome-screensaver-command", "-l"]))
        if cmd is None:
            return {"ok": False, "error": "aucun outil de verrouillage (loginctl/xdg-screensaver)"}
        result = self._run(cmd)
        self.log(f"lock_screen -> ok={result.get('ok')} ({' '.join(cmd)})")
        return result

    def unlock_screen(self) -> dict:
        cmd = self._pick(("loginctl", ["loginctl", "unlock-session"]),
                         ("xdg-screensaver", ["xdg-screensaver", "reset"]))
        if cmd is None:
            return {"ok": False, "error": "aucun outil de déverrouillage"}
        return self._run(cmd)

    def prevent_sleep(self, prevent: bool) -> dict:
        if prevent:
            if self._inhibit is not None:
                return {"ok": True, "active": True, "cmd": list(INHIBIT_CMD)}
            self.commands.append(list(INHIBIT_CMD))
            if self.dry_run:
                self.log("dry-run hôte : " + " ".join(INHIBIT_CMD) + " (maintenu)")
                return {"ok": True, "dry_run": True, "active": True, "cmd": list(INHIBIT_CMD)}
            if self._popen_hook is not None:
                self._inhibit = self._popen_hook(list(INHIBIT_CMD))
                return {"ok": True, "active": True, "cmd": list(INHIBIT_CMD)}
            if not self.which("systemd-inhibit"):
                return {"ok": False, "error": "systemd-inhibit introuvable"}
            try:
                self._inhibit = subprocess.Popen(INHIBIT_CMD,
                                                 stdout=subprocess.DEVNULL,
                                                 stderr=subprocess.DEVNULL)
                return {"ok": True, "active": True, "pid": getattr(self._inhibit, "pid", None),
                        "cmd": list(INHIBIT_CMD)}
            except OSError as exc:
                return {"ok": False, "error": repr(exc)}
        if self._inhibit is None:
            return {"ok": True, "active": False}
        proc, self._inhibit = self._inhibit, None
        try:
            proc.terminate()
        except (OSError, AttributeError):
            pass
        return {"ok": True, "active": False}

    # --- audio ---------------------------------------------------------------
    def set_mute(self, muted: bool) -> dict:
        flag = "1" if muted else "0"
        cmd = self._pick(("wpctl", ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", flag]),
                         ("pactl", ["pactl", "set-sink-mute", "@DEFAULT_SINK@", flag]))
        if cmd is None:
            return {"ok": False, "error": "ni wpctl ni pactl disponible"}
        result = self._run(cmd)
        result["muted"] = bool(muted)
        return result

    def set_audio(self, sink_id: str) -> dict:
        if not sink_id:
            return {"ok": True, "sink": ""}
        if self.which("pactl") or self.dry_run:
            return self._run(["pactl", "set-default-sink", str(sink_id)])
        return {"ok": False, "error": "pactl introuvable", "sink": str(sink_id)}

    # --- informations système ------------------------------------------------
    def system_version(self) -> str:
        try:
            with open(OS_RELEASE, encoding="utf-8") as handle:
                values = {}
                for line in handle:
                    key, sep, value = line.strip().partition("=")
                    if sep:
                        values[key] = value.strip().strip('"')
            for key in ("PRETTY_NAME", "NAME"):
                if values.get(key):
                    return values[key]
        except OSError:
            pass
        try:
            return platform.platform()
        except Exception:                                     # noqa: BLE001
            return "Linux"

    def screen_capture_available(self) -> bool:
        return bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"))

    def microphone_available(self) -> bool:
        return bool(self.which("arecord") or self.which("parecord") or os.path.exists("/dev/snd"))

    def auxiliary_permission(self) -> dict:
        return {
            "microphone": self.microphone_available(),
            "screen_capture": self.screen_capture_available(),
            "full_disk_access": True,
        }
