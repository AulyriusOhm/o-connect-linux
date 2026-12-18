"""Table des routes `dsprc-ipc` / `dsprcui-ipc` et traduction en appels `RcService`.

Relevé matrice §3.3 (27 routes UI 16.0.33 sur `getRcUrl()` + 1 sur `getRcUiUrl()`)
complété par la liste NATIFS-CONTRATS §2.2 (`unlock_screen`, `query_lock_status`,
`update_history_device_name`, `get_remote_control_active_state`) et les stubs
typés `UPDATE_DEVICE` / `WS_STATE` / `CONTROL_STATE`.
"""

from __future__ import annotations

import logging
from typing import Callable, Optional

from ipc.http_server import HttpError, Request

RC_ROUTES = (
    "ping",
    "init",
    "lock_screen",
    "unlock_screen",
    "query_lock_status",
    "rc_and_rf_event",
    "data_trans_session",
    "data_trans_session_encode",
    "clear_state",
    "silent_clear_state",
    "restart_session_opt",
    "accept_oppo_addr_session",
    "prevent_sleep_event",
    "client_set_mute",
    "set_audio",
    "set_audio_by_type",
    "get_system_version",
    "get_screen_capture_permission",
    "get_auxiliary_permission",
    "apply_auxiliary_permission",
    "set_privacy_screen",
    "get_history_list",
    "delete_history_list",
    "update_history_device_name",
    "send_file",
    "retry_send_file",
    "cancel_file_task",
    "check_file_task_status",
    "get_file_task_info",
    "ping_file_task",
    "set_file_path",
    "get_remote_control_active_state",
    "UPDATE_DEVICE",
    "WS_STATE",
    "CONTROL_STATE",
)

RCUI_ROUTES = ("ping", "set_privacy_screen_user")


class _BaseRoutes:
    ROUTES: tuple[str, ...] = ()
    NAME = "rc"

    def __init__(self, service, log: Optional[Callable[[str], None]] = None) -> None:
        self.service = service
        self.log = log or logging.getLogger(f"{self.NAME}.ipc").info

    def __call__(self, request: Request) -> dict:
        if request.method not in ("GET", "POST"):
            return {"status": 405, "data": {}, "msg": f"méthode {request.method} refusée",
                    "http_status": 405}
        handler = getattr(self, f"route_{request.name}", None)
        if request.name not in self.ROUTES or handler is None:
            return {"status": 404, "data": {}, "msg": f"endpoint inconnu: /{request.name}",
                    "http_status": 404}
        try:
            return handler(request.params)
        except HttpError as exc:
            return {"status": exc.status, "data": {}, "msg": exc.message,
                    "http_status": exc.status}
        except Exception as exc:                              # noqa: BLE001
            self.log(f"route /{request.name} en erreur: {exc!r}")
            return {"status": 500, "data": {}, "msg": repr(exc), "http_status": 500}


class RcRoutes(_BaseRoutes):
    ROUTES = RC_ROUTES
    NAME = "rc"

    def route_ping(self, params) -> dict:
        return {"status": 200, "data": {"service": "rc-service"}, "msg": ""}

    def route_init(self, params) -> dict:
        return self.service.init_rc(params)

    def route_lock_screen(self, params) -> dict:
        return self.service.lock_screen()

    def route_unlock_screen(self, params) -> dict:
        return self.service.unlock_screen()

    def route_query_lock_status(self, params) -> dict:
        return self.service.query_lock_status()

    def route_rc_and_rf_event(self, params) -> dict:
        return self.service.rc_and_rf_event(params)

    def route_data_trans_session(self, params) -> dict:
        return self.service.data_trans_session(params, encoded=False)

    def route_data_trans_session_encode(self, params) -> dict:
        return self.service.data_trans_session(params, encoded=True)

    def route_clear_state(self, params) -> dict:
        return self.service.clear_state(silent=False)

    def route_silent_clear_state(self, params) -> dict:
        return self.service.clear_state(silent=True)

    def route_restart_session_opt(self, params) -> dict:
        return self.service.restart_session_opt(params)

    def route_accept_oppo_addr_session(self, params) -> dict:
        return self.service.accept_oppo_addr_session(params)

    def route_prevent_sleep_event(self, params) -> dict:
        return self.service.prevent_sleep_event(params)

    def route_client_set_mute(self, params) -> dict:
        return self.service.client_set_mute(params)

    def route_set_audio(self, params) -> dict:
        return self.service.set_audio(params)

    def route_set_audio_by_type(self, params) -> dict:
        return self.service.set_audio_by_type(params)

    def route_get_system_version(self, params) -> dict:
        return self.service.get_system_version()

    def route_get_screen_capture_permission(self, params) -> dict:
        return self.service.get_screen_capture_permission()

    def route_get_auxiliary_permission(self, params) -> dict:
        return self.service.get_auxiliary_permission()

    def route_apply_auxiliary_permission(self, params) -> dict:
        return self.service.apply_auxiliary_permission()

    def route_set_privacy_screen(self, params) -> dict:
        return self.service.set_privacy_screen(params, ui=False)

    def route_get_history_list(self, params) -> dict:
        return self.service.get_history_list()

    def route_delete_history_list(self, params) -> dict:
        return self.service.delete_history_list(params)

    def route_update_history_device_name(self, params) -> dict:
        return self.service.update_history_device_name(params)

    def route_send_file(self, params) -> dict:
        return self.service.send_file(params)

    def route_retry_send_file(self, params) -> dict:
        return self.service.retry_send_file(params)

    def route_cancel_file_task(self, params) -> dict:
        return self.service.cancel_file_task(params)

    def route_check_file_task_status(self, params) -> dict:
        return self.service.check_file_task_status(params)

    def route_get_file_task_info(self, params) -> dict:
        return self.service.get_file_task_info(params)

    def route_ping_file_task(self, params) -> dict:
        return self.service.ping_file_task(params)

    def route_set_file_path(self, params) -> dict:
        return self.service.set_file_path(params)

    def route_get_remote_control_active_state(self, params) -> dict:
        return self.service.get_remote_control_active_state()

    def route_UPDATE_DEVICE(self, params) -> dict:
        return self.service.update_device(params)

    def route_WS_STATE(self, params) -> dict:
        return self.service.ws_state(params)

    def route_CONTROL_STATE(self, params) -> dict:
        return self.service.control_state(params)


class RcUiRoutes(_BaseRoutes):
    ROUTES = RCUI_ROUTES
    NAME = "rcui"

    def route_ping(self, params) -> dict:
        return {"status": 200, "data": {"service": "rc-service-ui"}, "msg": ""}

    def route_set_privacy_screen_user(self, params) -> dict:
        return self.service.set_privacy_screen(params, ui=True)
