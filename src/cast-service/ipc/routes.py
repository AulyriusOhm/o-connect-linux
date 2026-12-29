r"""Endpoints HTTP du sous-système cast (sous-ensemble `castipc` de NATIFS-CONTRATS §2.2).

Relevé exhaustif du pipe `\\.\pipe\castipc` (§2.2) : 9 endpoints, tous implémentés ici.

  /start_mirror                  §4.3 — ≈ 24 clés, `?scope=1&params=<base64>}}`
  /stop_mirror                   §4.4 — `{component_name, device_id?}`
  /stop_all_cast                 §4.4 — corps vide
  /change_image_quality          §4.4 — `{image_quality}`, valeurs `auto|720|1080|1440`
  /change_welt_auto_hide         UI 16.0.33 (`background.js@603583`) — `{weltAutoHide}`
  /change_audio_output           §2.2 — `{audio_output_source}` 0 = PC, 1 = téléphone
  /change_show_front_windows     UI 16.0.33 (`background.js@604559`) — `{showFrontWindows}`
  /change_set_short_cut_key      §2.2 — `{<action>: "<Alt+…>", …}`
  /change_theme                  §2.2 — `{theme: "LIGHT"|"DARK"}`
  /change_hardware_acceleration  §4.3 — `{isFirstLaunch, switch}` -> `{supported, switch,
                                        isFirstLaunch}`
  /start_gamecast_setting        §3.5 — `show_esports_setting_dialog`

Réponse : `{status, data, msg}`, `status` 200 attendu (§2.1).
"""

from __future__ import annotations

import ipaddress
import logging
import re
from typing import Callable, Optional

import emulator_trigger
import synergy_trigger

from .http_server import HttpError, Request

ROUTES = {
    "start_mirror": "GET",
    "stop_mirror": "GET",
    "stop_all_cast": "GET",
    "change_image_quality": "GET",
    "change_welt_auto_hide": "GET",
    "change_audio_output": "GET",
    "change_show_front_windows": "GET",
    "change_set_short_cut_key": "GET",
    "change_theme": "GET",
    "change_hardware_acceleration": "GET",
    "start_gamecast_setting": "GET",
}

IMAGE_QUALITIES = ("auto", "720", "1080", "1440")      # §4.4 (valeurs de l'UI)
THEMES = ("LIGHT", "DARK")                             # §2.2
AUDIO_SOURCES = (0, 1)                                 # §4.3
ALLOWED_METHODS = ("GET", "POST")


def _first_param(params: dict, *names: str):
    for name in names:
        if name in params:
            return params[name]
    return None


class CastRoutes:
    """Routeur : traduit une `Request` en appel sur le serveur de signalisation."""

    def __init__(self, service, log: Optional[Callable[[str], None]] = None,
                 trigger: Optional[Callable[[], object]] = None) -> None:
        self.service = service
        self.log = log or logging.getLogger("cast.ipc").info
        self.trigger = trigger or emulator_trigger.trigger

    def __call__(self, request: Request) -> dict:
        status, data, message = self.dispatch(request)
        return {"status": status, "data": data, "msg": message}

    def dispatch(self, request: Request) -> tuple[int, dict, str]:
        if request.method not in ALLOWED_METHODS:
            return 405, {}, f"méthode {request.method} refusée"
        if request.name in ("desktop/start_mirror", "desktop/stop_mirror", "desktop/mirror_status"):
            try:
                return 200, self.desktop_mirror(request.name, request.params), ""
            except HttpError as exc:
                return exc.status, {}, exc.message
        handler = getattr(self, f"route_{request.name}", None)
        if request.name not in ROUTES or handler is None:
            return 404, {}, f"endpoint inconnu: /{request.name}"
        try:
            return 200, handler(request.params), ""
        except HttpError as exc:
            return exc.status, {}, exc.message

    def desktop_mirror(self, name: str, params: dict) -> dict:
        owner = params.get("desktop_owner")
        if (not isinstance(owner, str) or not re.fullmatch(r"[a-f0-9-]{36}", owner)
                or not re.fullmatch(r"[a-f0-9]{32}", str(params.get("desktop_session")))
                or not isinstance(params.get("deviceId"), str) or not params["deviceId"].strip()):
            raise HttpError(400, "cible manquante")
        try:
            ipaddress.IPv4Address(str(params.get("remote_device_ip")))
        except ValueError:
            raise HttpError(400, "adresse manquante") from None
        target = {key: params[key] for key in ("desktop_owner", "desktop_session", "deviceId", "remote_device_ip")}
        if name == "desktop/mirror_status":
            state = "ended"
            if self.service.desktop_target == target:
                session = self.service._desktop_session
                state = getattr(session.media, "desktop_window_state", lambda: "waiting")() if session else "waiting"
            return {"desktop_owner": owner, "state": state}
        if name == "desktop/start_mirror":
            if not self.service.reserve_desktop(target):
                raise HttpError(503, "miroir occupé")
            if not synergy_trigger.notify_start_mirror(target):
                self.service.release_desktop(target)
                raise HttpError(503, "demande non transmise")
        elif self.service.desktop_target == target:
            if not synergy_trigger.notify_stop_mirror(target):
                raise HttpError(503, "arrêt non transmis")
            self.service.release_desktop(target)
        return {"desktop_owner": owner}

    # --- endpoints ---------------------------------------------------------
    def route_start_mirror(self, params: dict) -> dict:
        if getattr(self.service, "desktop_target", None):
            raise HttpError(503, "miroir occupé")
        result = self.service.start_mirror(params)
        try:
            if synergy_trigger.notify_start_mirror(params):
                self.log("/start_mirror : trigger start_mirror (canal B + databus "
                         "Oplus_Cast) déposé pour dsp-service")
        except Exception as exc:                              # noqa: BLE001
            self.log(f"/start_mirror : trigger start_mirror échoué: {exc!r}")
        try:
            self.trigger()
        except Exception as exc:                              # noqa: BLE001
            self.log(f"/start_mirror : trigger cast émulateur échoué: {exc!r}")
        return result

    def route_stop_mirror(self, params: dict) -> dict:
        return self.service.stop_mirror(str(params.get("component_name") or ""),
                                       params.get("device_id"))

    def route_stop_all_cast(self, params: dict) -> dict:
        return self.service.stop_all_cast()

    def route_change_image_quality(self, params: dict) -> dict:
        quality = str(params.get("image_quality") or "")
        if quality not in IMAGE_QUALITIES:
            raise HttpError(400, f"image_quality hors {IMAGE_QUALITIES}: {quality!r}")
        return self.service.change_image_quality(quality)

    def route_change_welt_auto_hide(self, params: dict) -> dict:
        value = _first_param(params, "weltAutoHide", "welt_auto_hide")
        if not isinstance(value, bool) and value not in (0, 1):
            raise HttpError(400, f"weltAutoHide booléen attendu: {value!r}")
        return self.service.change_welt_auto_hide(bool(value))

    def route_change_audio_output(self, params: dict) -> dict:
        source = params.get("audio_output_source")
        if not isinstance(source, int) or source not in AUDIO_SOURCES:
            raise HttpError(400, f"audio_output_source hors {AUDIO_SOURCES}: {source!r}")
        return self.service.change_audio_output(source)

    def route_change_show_front_windows(self, params: dict) -> dict:
        value = _first_param(params, "showFrontWindows", "show_front_windows")
        if not isinstance(value, bool) and value not in (0, 1):
            raise HttpError(400, f"showFrontWindows booléen attendu: {value!r}")
        return self.service.change_show_front_windows(bool(value))

    def route_change_set_short_cut_key(self, params: dict) -> dict:
        if not isinstance(params, dict) or not params:
            raise HttpError(400, "change_set_short_cut_key attend {<action>: <touche>}")
        keys = {str(action): str(value) for action, value in params.items()}
        return self.service.set_shortcut_keys(keys)

    def route_change_theme(self, params: dict) -> dict:
        theme = str(params.get("theme") or "")
        if theme not in THEMES:
            raise HttpError(400, f"theme hors {THEMES}: {theme!r}")
        return self.service.change_theme(theme)

    def route_change_hardware_acceleration(self, params: dict) -> dict:
        return self.service.change_hardware_acceleration(
            bool(params.get("isFirstLaunch", False)), bool(params.get("switch", False)))

    def route_start_gamecast_setting(self, params: dict) -> dict:
        return self.service.start_gamecast_setting()
