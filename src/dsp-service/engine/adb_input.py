"""Repli souris/tactile via `adb shell input` quand le pointeur KMS n'est pas disponible.

Le canal pointeur KMS (socket 36932) est refusé par OPSynergy sur certains
téléphones (garde `isLocalDeviceSupportKMShare`, ex. CPH2791 non pliant). Quand
le téléphone est branché en USB avec débogage activé, les événements pointeur
de la fenêtre miroir sont rejoués par `adb shell input tap/swipe`.
"""

import asyncio
import os
import re
import shutil
import time


class AdbTouch:
    def __init__(self, width: int, height: int, log, *,
                 adb: str = "", serial: str = "", enabled: bool = None,
                 timeout: float = 3.0, size_fn=None, peer_fn=None) -> None:
        self._peer_fn = peer_fn
        self.width = int(width)
        self.height = int(height)
        self._size_fn = size_fn
        self.log = log
        if enabled is None:
            enabled = os.environ.get("DSP_ADB_INPUT", "1").strip() != "0"
        self.enabled = bool(enabled)
        self.bin = adb or os.environ.get("DSP_ADB_BIN") or self._find_adb()
        self.serial = (serial or os.environ.get("DSP_ADB_SERIAL", "")).strip()
        self.timeout = float(timeout)
        self._press = None
        self._button = 0
        self._last = None
        self._fail_until = 0.0
        self._warned = False
        if self.enabled:
            self.log(f"[adb-input] repli pointeur adb actif (bin={self.bin or 'absent'}"
                     f"{' serial=' + self.serial if self.serial else ''})")

    @staticmethod
    def _find_adb() -> str:
        found = shutil.which("adb")
        if found:
            return found
        candidates = [
            os.path.expanduser("~/Android/Sdk/platform-tools/adb"),
            os.path.expanduser("~/Android/Sdk/platform-tools/adb.exe"),
            os.path.join(os.environ.get("ANDROID_HOME", ""),
                         "platform-tools", "adb"),
            "/usr/bin/adb", "/usr/local/bin/adb",
        ]
        for path in candidates:
            if path and os.path.isfile(path) and os.access(path, os.X_OK):
                return path
        return ""

    async def _read(self, *args: str) -> str:
        proc = await asyncio.create_subprocess_exec(
            self.bin, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            output, _ = await asyncio.wait_for(proc.communicate(), self.timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return ""
        return output.decode("utf-8", "replace") if not proc.returncode else ""

    async def _target(self) -> list[str] | None:
        if self.serial:
            return ["-s", self.serial]
        if not self._peer_fn:
            return []
        peer = self._peer_fn()
        if not peer:
            return None
        devices = await self._read("devices", "-l")
        # ADB peut exposer le même téléphone à la fois par câble et par TLS.
        for line in devices.splitlines():
            fields = line.split()
            if len(fields) < 3 or fields[1] != "device":
                continue
            if not (fields[0].startswith(peer + ":") or any(f.startswith("usb:") for f in fields)):
                continue
            transport = next((f[13:] for f in fields if f.startswith("transport_id:")), "")
            if not transport.isdigit():
                continue
            target = ["-t", transport]
            addresses = await self._read(*target, "shell", "ip", "-4", "-o", "addr", "show", "wlan0")
            if peer in re.findall(r"\binet ([0-9.]+)/", addresses) and self._peer_fn() == peer:
                return target
        return None

    async def _run(self, args: list[str]) -> bool:
        if not self.enabled or not self.bin:
            return False
        now = time.monotonic()
        if now < self._fail_until:
            return False
        target = await self._target()
        if target is None:
            return False
        proc = await asyncio.create_subprocess_exec(
            self.bin, *target, "shell", "input", *args,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE)
        try:
            _, err = await asyncio.wait_for(proc.communicate(), self.timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            err = b"timeout"
        if proc.returncode == 0:
            return True
        if now + self.timeout >= self._fail_until:
            self.log(f"[adb-input] adb échoue ({err[:80]!r}) — inhibé 10 s")
        self._fail_until = time.monotonic() + 10.0
        return False

    def _size(self) -> tuple[int, int]:
        if self._size_fn is not None:
            try:
                w, h = self._size_fn()
                if int(w) > 0 and int(h) > 0:
                    return int(w), int(h)
            except Exception:  # noqa: BLE001
                pass
        return self.width, self.height

    def _px(self, fx, fy) -> tuple[int, int]:
        w, h = self._size()
        fx = min(max(float(fx), 0.0), 1.0)
        fy = min(max(float(fy), 0.0), 1.0)
        return int(round(fx * w)), int(round(fy * h))

    async def handle(self, event: dict) -> None:
        kind = event.get("kind")
        if kind == "move":
            if event.get("fx") is not None and event.get("fy") is not None:
                self._last = self._px(event["fx"], event["fy"])
            return
        if kind == "press":
            button = int(event.get("button", 0))
            if button > 2:
                return
            if event.get("fx") is not None and event.get("fy") is not None:
                self._last = self._px(event["fx"], event["fy"])
            self._press = self._last or (self._size()[0] // 2, self._size()[1] // 2)
            self._button = button
            return
        if kind == "release":
            button = int(event.get("button", 0))
            if button != self._button or self._press is None:
                return
            x0, y0 = self._press
            x1, y1 = self._last or (x0, y0)
            self._press = None
            self._button = 0
            if button == 2:
                await self._run(["swipe", str(x0), str(y0), str(x0), str(y0), "600"])
            elif abs(x1 - x0) + abs(y1 - y0) >= 24:
                await self._run(["swipe", str(x0), str(y0), str(x1), str(y1), "200"])
            elif button == 0:
                await self._run(["tap", str(x0), str(y0)])
            return
        if kind == "scroll":
            if event.get("fx") is None or event.get("fy") is None:
                return
            w, h = self._size()
            x, y = self._px(event["fx"], event["fy"])
            dx, dy = int(event.get("dx", 0)), int(event.get("dy", 0))
            if dy:
                step = 220 if dy > 0 else -220
                y_end = max(1, min(h - 1, y + step))
                await self._run(["swipe", str(x), str(y), str(x), str(y_end), "150"])
            elif dx:
                step = 220 if dx > 0 else -220
                x_end = max(1, min(w - 1, x - step))
                await self._run(["swipe", str(x), str(y), str(x_end), str(y), "150"])
