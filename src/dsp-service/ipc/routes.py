"""Endpoints HTTP du socle dsp-service (les 28 endpoints de `dspipc`, CONTRATS-DSP §2.1).

Relevé exhaustif : NATIFS-CONTRATS §2.2. Réponse `{status, data, msg}` : `status`
200 attendu ; les endpoints sans effet sous Linux répondent `{status:200, data:{},
msg:""}` et sont journalisés (CONTRATS-DSP §2.1).

Alias : `GET /get_channel_local_ip` (officiel 16.0.33, background.js@138585) est
accepté en plus du nom contractuel `/get_channel_local_ip_with_device_id`.
"""

from __future__ import annotations

import inspect
import logging
from typing import Any, Callable, Optional

from .http_server import HttpError, Request

ENDPOINTS = (
    "init",
    "ping",
    "get_local_device",
    "get_remote_device",
    "register_app",
    "create_publisher",
    "create_subscribe",
    "publish_message",
    "publish_message_to_device",
    "get_channel_local_ip_with_device_id",
    "get_feature_enable",
    "update_device_status",
    "cancel_all_connection",
    "reject_connection",
    "start_child_process",
    "kill_child_process",
    "notify_process_restart",
    "ui_process_exit",
    "set_log_mode",
    "set_file_path",
    "auto_upload_log_feedback",
    "statistics_setting",
    "statistics_record",
    "file_transfer_status",
    "set_websocket_status",
    "cleanup_committed_backup",
    "prepare_app_update",
    "commit_app_update",
)

ALIASES = {"get_channel_local_ip": "get_channel_local_ip_with_device_id"}
ROUTES = {name: "ANY" for name in ENDPOINTS}
ALLOWED_METHODS = ("GET", "POST")


def _dict(params: Any) -> dict:
    return params if isinstance(params, dict) else {}


class DspRoutes:
    """Routeur : traduit une `Request` en appel sur le `DspService`."""

    def __init__(self, service, log: Optional[Callable[[str], None]] = None) -> None:
        self.service = service
        self.log = log or logging.getLogger("dsp.ipc").info

    async def __call__(self, request: Request) -> dict:
        status, data, message = await self.dispatch(request)
        return {"status": status, "data": data, "msg": message}

    async def dispatch(self, request: Request) -> tuple[int, Any, str]:
        if request.method not in ALLOWED_METHODS:
            return 405, {}, f"méthode {request.method} refusée"
        name = ALIASES.get(request.name, request.name)
        handler = getattr(self, f"route_{name}", None)
        if name not in ROUTES or handler is None:
            return 404, {}, f"endpoint inconnu: /{request.name}"
        try:
            result = handler(request.params)
            if inspect.isawaitable(result):
                result = await result
        except HttpError as exc:
            return exc.status, {}, exc.message
        return 200, ({} if result is None else result), ""

    # --- socle / device ----------------------------------------------------
    def route_init(self, params):
        return self.service.init(_dict(params))

    def route_ping(self, params=None):
        return self.service.ping_data()

    def route_get_local_device(self, params=None):
        return self.service.local_device_data()

    def route_get_remote_device(self, params=None):
        return self.service.remote_device_data()

    def route_register_app(self, params):
        return self.service.register_app(_dict(params))

    # --- databus -----------------------------------------------------------
    def route_create_publisher(self, params):
        return self.service.create_publisher(_dict(params))

    def route_create_subscribe(self, params):
        return self.service.create_subscribe(_dict(params))

    def route_publish_message(self, params):
        return self.service.publish_message(_dict(params))

    def route_publish_message_to_device(self, params):
        return self.service.publish_message_to_device(_dict(params))

    # --- divers ------------------------------------------------------------
    def route_get_channel_local_ip_with_device_id(self, params):
        return self.service.channel_local_ip_data(_dict(params))

    def route_get_feature_enable(self, params):
        return self.service.feature_enable_data(_dict(params))

    def route_update_device_status(self, params):
        return self.service.update_device_status(_dict(params))

    def route_cancel_all_connection(self, params):
        return self.service.cancel_all_connection(_dict(params))

    def route_reject_connection(self, params):
        return self.service.reject_connection(_dict(params))

    def route_start_child_process(self, params):
        return self.service.start_child_process(_dict(params))

    def route_kill_child_process(self, params):
        return self.service.kill_child_process(_dict(params))

    def route_notify_process_restart(self, params=None):
        return self.service.record_noop("notify_process_restart", params)

    def route_ui_process_exit(self, params=None):
        return self.service.record_noop("ui_process_exit", params)

    def route_set_log_mode(self, params):
        return self.service.set_log_mode(_dict(params))

    def route_set_file_path(self, params):
        return self.service.set_file_path(_dict(params))

    def route_auto_upload_log_feedback(self, params):
        return self.service.auto_upload_log_feedback(_dict(params))

    def route_statistics_setting(self, params):
        return self.service.statistics_setting(_dict(params))

    def route_statistics_record(self, params):
        return self.service.statistics_record(_dict(params))

    def route_file_transfer_status(self, params):
        return self.service.file_transfer_status(_dict(params))

    def route_set_websocket_status(self, params):
        return self.service.set_websocket_status(params)

    def route_cleanup_committed_backup(self, params=None):
        return self.service.record_noop("cleanup_committed_backup", params)

    def route_prepare_app_update(self, params=None):
        return self.service.record_noop("prepare_app_update", params)

    def route_commit_app_update(self, params=None):
        return self.service.record_noop("commit_app_update", params)
