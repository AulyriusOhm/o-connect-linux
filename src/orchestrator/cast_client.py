r"""Client du cast-service : la logique d'orchestration officielle.

Reproduit le comportement du main process Electron officiel (module webpack 68,
`CastManager`), décrit dans `docs/NATIFS-CONTRATS.md` §4 :

  1. lancer le service de cast (`app_process/phoneCast.exe` chez l'officiel,
     `src/cast-service/main.py` ici) avec argv `["1","0"]` ;
  2. s'abonner au flux d'événements (`\\.\pipe\castevent` officiel,
     `/tmp/oplus-cast-event` ici) et attendre `cast_service_enable`
     (20 tentatives × 500 ms si `cast_service_unable`, §4.2) ;
  3. au premier cast de la session, synchroniser l'accélération matérielle via
     `GET /change_hardware_acceleration` (§4.3) ;
  4. émettre `GET /start_mirror?scope=1&params=<base64(JSON)>` avec les 24 clés
     officielles (§4.3) ;
  5. router les événements `cast_callback` (§4.5) vers l'appelant.

Aucune valeur de ce module n'est inventée : chaque clé et chaque valeur par défaut
renvoie à une section de `docs/NATIFS-CONTRATS.md`.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional

IPC_PATH = os.environ.get("CAST_IPC_PATH", "/tmp/oplus-cast-ipc")
EVENT_PATH = os.environ.get("CAST_EVENT_PATH", "/tmp/oplus-cast-event")

SERVICE_ROOT = Path(__file__).resolve().parent.parent / "cast-service"

# §4.2 : 20 tentatives × 500 ms quand le service répond cast_service_unable.
SERVICE_RETRIES = 20
RETRY_DELAY = 0.5

# §4.3 : version annoncée dans /start_mirror (verbatim du main process).
APP_VERSION = os.environ.get("CAST_APP_VERSION", "17.100.10")

VB = {"LIGHT": "LIGHT", "DARK": "DARK"}


def _b64(obj) -> str:
    """`btoa(unescape(encodeURIComponent(JSON.stringify(obj))))` du JS officiel."""
    raw = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


def local_ip_towards(host: str) -> str:
    """`get_channel_local_ip_with_device_id` : l'IP locale de l'interface qui joint le
    téléphone. On la déduit par une route UDP (aucun paquet n'est émis)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((host, 9))
        return sock.getsockname()[0]
    except OSError:
        return "0.0.0.0"
    finally:
        sock.close()


def main_window_bounds(width: int, height: int, x: int = 0, y: int = 0) -> dict:
    """§4.3 : `{...win.getBounds(), x, y, is_focus}` multiplié par le `scaleFactor`
    de l'écran principal — donc en pixels **physiques**."""
    scale = float(os.environ.get("CAST_SCALE_FACTOR", "0") or 0)
    if scale <= 0:
        scale = _wayland_scale()
    return {
        "x": int(x),
        "y": int(y),
        "width": int(round(width * scale)),
        "height": int(round(height * scale)),
        "is_focus": True,
    }


def _wayland_scale() -> float:
    """Le `scaleFactor` de l'écran principal. Sous Wayland on lit le facteur de
    l'outil Qt/GTK ; à défaut 1.0."""
    for var in ("QT_SCALE_FACTOR", "GDK_SCALE", "GDK_DPI_SCALE"):
        try:
            value = float(os.environ.get(var, "") or 0)
        except ValueError:
            value = 0
        if value > 0:
            return value
    return 1.0


class CastClient:
    """Pilote d'une instance de cast-service.

    `on_event(event, body)` reçoit les événements `cast_callback` officiels
    (`onCastSuccess`, `onCastEnd`, `onCastFailed`, `onImageQualityChanged`, …).
    """

    def __init__(
        self,
        *,
        on_event: Optional[Callable[[str, dict], None]] = None,
        log: Optional[Callable[[str], None]] = None,
        python: Optional[str] = None,
        service_log: Optional[str] = os.environ.get("CAST_SERVICE_LOG", "/tmp/cast-service.log"),
    ) -> None:
        self.on_event = on_event or (lambda event, body: None)
        self.log = log or (lambda line: print(f"[cast-client] {line}", flush=True))
        self.python = python or sys.executable
        # Le stdout du service part dans un FICHIER (jamais un PIPE non lu : le service
        # se bloquerait une fois le tampon plein, et ses journaux sont indispensables).
        self.service_log = service_log
        self.proc: Optional[subprocess.Popen] = None
        self.service_ready = False
        self.hardware_synced = False
        self._task: Optional[asyncio.Task] = None
        self._read_task: Optional[asyncio.Task] = None

    # --- cycle de vie ------------------------------------------------------
    async def start(self, argv: tuple[str, ...] = ("1", "0"), timeout: float = 20.0) -> bool:
        self._spawn(argv)
        self._task = asyncio.create_task(self._read_events())
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.service_ready:
                return True
            if self.proc and self.proc.poll() is not None:
                self.log(f"service de cast terminé (code {self.proc.returncode})")
                return False
            await asyncio.sleep(0.1)
        self.log("cast_service_enable non reçu dans le délai imparti")
        return False

    def _spawn(self, argv: tuple[str, ...]) -> None:
        env = dict(os.environ)
        env.setdefault("PYTHONPATH", str(SERVICE_ROOT))
        sink = subprocess.DEVNULL
        if self.service_log:
            sink = open(self.service_log, "a", buffering=1, encoding="utf-8")
            sink.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} "
                       f"argv={list(argv)} =====\n")
        self.proc = subprocess.Popen(
            [self.python, "-m", "main", *argv],
            cwd=str(SERVICE_ROOT),
            env=env,
            stdout=sink,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.log(f"cast-service lancé (pid {self.proc.pid}, argv {list(argv)}, "
                 f"journal {self.service_log or 'ignoré'})")

    async def stop(self) -> None:
        for task in (self._read_task, self._task):
            if task:
                task.cancel()
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                await asyncio.get_running_loop().run_in_executor(None, self.proc.wait, 5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.log("cast-service arrêté")

    # --- flux d'événements -------------------------------------------------
    async def _read_events(self) -> None:
        while True:
            try:
                reader, _ = await asyncio.open_unix_connection(EVENT_PATH)
            except (FileNotFoundError, ConnectionRefusedError):
                await asyncio.sleep(RETRY_DELAY)
                continue
            try:
                async for line in reader:
                    line = line.strip()
                    if line:
                        self._dispatch(line)
            except (ConnectionError, OSError):
                pass
            await asyncio.sleep(RETRY_DELAY)

    def _dispatch(self, line: str) -> None:
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            return
        event = message.get("event", "")
        body_raw = message.get("msg", "")
        try:
            body = json.loads(body_raw) if body_raw else {}
        except (json.JSONDecodeError, TypeError):
            body = {"raw": body_raw}
        if event == "cast_service_enable":
            self.service_ready = True
        self.log(f"événement {event}")
        self.on_event(event, body)

    # --- contrat HTTP sur socket Unix --------------------------------------
    async def get(self, endpoint: str, params: Optional[dict] = None) -> dict:
        """Équivalent de `http.request({socketPath})` du main process."""
        query = ""
        if params is not None:
            query = f"?scope=1&params={_b64(params)}}}"
        request = (
            f"GET {endpoint}{query} HTTP/1.1\r\n"
            f"Host: localhost\r\n"
            f"Connection: close\r\n\r\n"
        )
        reader, writer = await asyncio.open_unix_connection(IPC_PATH)
        try:
            writer.write(request.encode("ascii"))
            await writer.drain()
            raw = await reader.read(-1)
        finally:
            writer.close()
        head, _, body = raw.partition(b"\r\n\r\n")
        status_line = head.split(b"\r\n", 1)[0].decode("latin-1")
        if " 200 " not in status_line:
            raise RuntimeError(f"{endpoint} -> {status_line} ({body[:200]!r})")
        try:
            return json.loads(body or b"{}")
        except json.JSONDecodeError:
            return {"raw": body.decode("utf-8", "replace")}

    async def sync_hardware_acceleration(self) -> dict:
        """§4.3 : au premier cast de la session."""
        state = {"isFirstLaunch": not self.hardware_synced, "switch": True}
        answer = await self.get("/change_hardware_acceleration", state)
        self.hardware_synced = True
        self.log(f"accélération matérielle : {answer}")
        return answer

    async def start_mirror(
        self,
        *,
        device_id: str,
        device_name: str,
        device_type: int,
        device_ip: str,
        is_same_account: bool = True,
        phone_resolution: str = "",
        phone_model: str = "",
        image_quality: str = "auto",
        window_width: int = 1272,
        window_height: int = 2772,
        cast_mode: int = 0,
        mirage_from: int = 1,
        audio_output_source: int = 0,
        theme: str = "LIGHT",
        component_name: str = "",
        application_name: str = "",
        cast_source: str = "",
    ) -> dict:
        """Émet `/start_mirror` avec les 24 clés officielles (§4.3), ni plus ni moins."""
        width, height = _parse_resolution(phone_resolution)
        params = {
            "remote_device_type": device_type,
            "local_device_type": 1,          # 1 = Windows, 0 = macOS (§4.3)
            "component_name": component_name,
            "remote_device_ip": device_ip,
            "is_same_account": bool(is_same_account),
            "version": APP_VERSION,
            "deviceId": device_id,
            "phone_name": device_name,
            "local_ip": local_ip_towards(device_ip),
            "image_quality": image_quality,
            "welt_auto_hide": True,
            "show_front_windows": False,
            "current_language": os.environ.get("LOCALE", "fr_FR"),
            "audio_output_source": audio_output_source,
            "main_window_bounds": main_window_bounds(window_width, window_height),
            "application_name": application_name,
            "cast_mode": cast_mode,
            "mirage_from": mirage_from,
            "shortcut_key": _shortcut_map(),
            "phone_width": width,
            "phone_height": height,
            "phone_model": phone_model,
            "theme": VB.get(theme.upper(), "LIGHT"),
            "cast_source": cast_source,
        }
        answer = await self.get("/start_mirror", params)
        self.log(f"/start_mirror -> {answer}")
        return answer

    async def change_image_quality(self, quality: str) -> dict:
        """§4.4 : `auto` | `720` | `1080` | `1440`, ignoré si le cast ne tourne pas."""
        return await self.get("/change_image_quality", {"image_quality": quality})

    async def stop_mirror(self, component_name: str = "", device_id: str = "") -> dict:
        return await self.get(
            "/stop_mirror", {"component_name": component_name, "device_id": device_id}
        )

    async def stop_all(self) -> dict:
        return await self.get("/stop_all_cast", None)


def _parse_resolution(value: str) -> tuple[int, int]:
    try:
        width, height = value.split("*")
        return int(width), int(height)
    except (ValueError, AttributeError):
        return 0, 0


def _shortcut_map() -> dict:
    """§4.3 : `shortcut_key` transmis sous forme de map enrichie."""
    return {
        "screenshot": "Alt+Shift+S",
        "screen_lock": "Alt+L",
        "back": "Alt+Left",
        "home": "Alt+H",
    }


def which_service() -> Optional[str]:
    return shutil.which("cast-service")
