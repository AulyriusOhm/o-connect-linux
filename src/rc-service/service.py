"""État et logique du service RC (remote control) — réponses typées pour l'UI 16.0.33.

Aucune dépendance au cloud OPPO : le WebSocket `remotedesktop-api-gl.allawntech.com`
n'est pas joignable sans compte O+. Le service tient donc les contrats locaux
appelés par l'UI (`getRcUrl()` / `getRcUiUrl()`) :

* actions hôte réellement déléguées : verrouillage (`loginctl`/`xdg-screensaver`),
  inhibition de veille (`systemd-inhibit`), mute audio (`wpctl`/`pactl`),
  version système (`/etc/os-release`) ;
* état local persisté : historique des sessions RC, file d'attente des transferts
  de fichiers (`/send_file`, `/retry_send_file`, `/cancel_file_task`, ...),
  dernier `data_trans_session`, permissions, réglages ;
* stubs typés pour le reste (`rc_and_rf_event`, `UPDATE_DEVICE`, `WS_STATE`,
  `CONTROL_STATE`, ...).
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Optional

from host import HostActions

MAX_TASKS = 50
MAX_DATA_TRANS = 20

START_EVENTS = (1, 2, 3)       # rc_and_rf_event : démarrage (1/2/3 selon source)
STOP_EVENTS = (4, 5, 6)        # arrêt


def _ok(data: Any = None, **extra) -> dict:
    reply = {"status": 200, "data": {} if data is None else data, "msg": ""}
    reply.update(extra)
    return reply


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _flag(params: dict, *names: str) -> bool:
    for name in names:
        if name in params:
            return _as_bool(params[name])
    return False


class RcService:
    def __init__(self, *, host: Optional[HostActions] = None,
                 events=None, events_ui=None,
                 history_path: Optional[str] = None,
                 queue_path: Optional[str] = None,
                 log: Optional[Callable[[str], None]] = None) -> None:
        self.host = host or HostActions()
        self.events = events
        self.events_ui = events_ui
        self.log = log or logging.getLogger("rc").info
        self.history_path = Path(history_path) if history_path else None
        self.queue_path = Path(queue_path) if queue_path else None

        self.history: list[dict] = self._load_list(self.history_path)
        self.tasks: list[dict] = self._load_list(self.queue_path)
        self.session: Optional[dict] = None
        self.last_data_trans: Optional[dict] = None
        self.data_trans_events: list[dict] = []
        self.state: dict = {
            "initialized": False,
            "user_path": "",
            "start_time": int(time.time()),
            "privacy_status": False,
            "privacy_user_status": False,
            "audio_id": "",
            "audio_type": {},
            "muted": False,
            "prevent_sleep": False,
            "file_path": "",
            "auxiliary_applied": False,
            "last_rc_event": {},
            "last_control": {},
            "last_ws_state": {},
            "last_update_device": {},
            "restart_session": {},
            "accept_oppo_addr": {},
        }
        self._task_counter = 0

    # --- persistance ---------------------------------------------------------
    @staticmethod
    def _load_list(path: Optional[Path]) -> list:
        if path is None:
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return data if isinstance(data, list) else []

    @staticmethod
    def _save_list(path: Optional[Path], data: list, log: Callable[[str], None]) -> None:
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:
            log(f"persistance {path} impossible: {exc!r}")

    def _save_history(self) -> None:
        self._save_list(self.history_path, self.history, self.log)

    def _save_tasks(self) -> None:
        if len(self.tasks) > MAX_TASKS:
            self.tasks = self.tasks[-MAX_TASKS:]
        self._save_list(self.queue_path, self.tasks, self.log)

    # --- helpers -------------------------------------------------------------
    @staticmethod
    def _params_dict(params: Any) -> dict:
        if isinstance(params, dict):
            return params
        if isinstance(params, str) and params.strip():
            try:
                parsed = json.loads(params)
            except ValueError:
                return {"value": params}
            return parsed if isinstance(parsed, dict) else {"value": parsed}
        return {}

    def _inner_data(self, params: Any) -> dict:
        """`{data_string: "<JSON>"}` (data_trans_session) -> objet interne."""
        outer = self._params_dict(params)
        inner = outer.get("data_string")
        if isinstance(inner, str):
            try:
                parsed = json.loads(inner)
            except ValueError:
                return {"raw": inner}
            return parsed if isinstance(parsed, dict) else {"value": parsed}
        if isinstance(inner, dict):
            return inner
        return outer

    def _active_task(self) -> Optional[dict]:
        for task in self.tasks:
            if task.get("status") in ("queued", "running"):
                return task
        return None

    # --- /init & cycle de vie ------------------------------------------------
    def init_rc(self, params: Any) -> dict:
        data = self._params_dict(params)
        self.state["initialized"] = True
        self.state["user_path"] = str(data.get("user_path") or self.state["user_path"])
        self.log(f"/init user_path={self.state['user_path']!r}")
        return _ok({"initialized": True})

    def clear_state(self, silent: bool = False) -> dict:
        self.session = None
        self.log("/silent_clear_state" if silent else "/clear_state")
        return _ok({"cleared": True, "silent": silent})

    def restart_session_opt(self, params: Any) -> dict:
        self.state["restart_session"] = self._params_dict(params)
        self.log("/restart_session_opt (stub local typé : pas de session cloud)")
        return _ok({"restarted": True})

    def accept_oppo_addr_session(self, params: Any) -> dict:
        self.state["accept_oppo_addr"] = self._params_dict(params)
        return _ok({"accepted": True})

    # --- verrouillage / veille ----------------------------------------------
    def lock_screen(self) -> dict:
        result = self.host.lock_screen()
        return _ok(result)

    def unlock_screen(self) -> dict:
        return _ok(self.host.unlock_screen())

    def query_lock_status(self) -> dict:
        return _ok({"locked": False})

    def prevent_sleep_event(self, params: Any) -> dict:
        data = self._params_dict(params)
        prevent = _flag(data, "prevent_flag", "prevent")
        result = self.host.prevent_sleep(prevent)
        self.state["prevent_sleep"] = bool(prevent)
        self.log(f"/prevent_sleep_event prevent_flag={prevent} -> ok={result.get('ok')}")
        return _ok(result)

    # --- audio ---------------------------------------------------------------
    def client_set_mute(self, params: Any) -> dict:
        data = self._params_dict(params)
        muted = _flag(data, "set_mute", "mute")
        result = self.host.set_mute(muted)
        self.state["muted"] = muted
        return _ok(result)

    def set_audio(self, params: Any) -> dict:
        data = self._params_dict(params)
        sink_id = str(data.get("id") if data.get("id") is not None else data.get("sink") or "")
        self.state["audio_id"] = sink_id
        result = self.host.set_audio(sink_id)
        return _ok(result)

    def set_audio_by_type(self, params: Any) -> dict:
        data = self._params_dict(params)
        self.state["audio_type"] = {"device_type": data.get("device_type", ""),
                                    "type_uid": data.get("type_uid", "")}
        self.log(f"/set_audio_by_type {self.state['audio_type']}")
        return _ok({"selected": self.state["audio_type"]})

    # --- version / permissions -----------------------------------------------
    def get_system_version(self) -> dict:
        return _ok(self.host.system_version())

    def get_screen_capture_permission(self) -> dict:
        allowed = self.host.screen_capture_available()
        return _ok("true" if allowed else "false")

    def apply_auxiliary_permission(self) -> dict:
        self.state["auxiliary_applied"] = True
        return _ok("true")

    def get_auxiliary_permission(self) -> dict:
        return _ok(self.host.auxiliary_permission())

    def set_privacy_screen(self, params: Any, ui: bool = False) -> dict:
        data = self._params_dict(params)
        status = _flag(data, "status", "isOpen")
        if ui:
            self.state["privacy_user_status"] = status
        else:
            self.state["privacy_status"] = status
        self.log(f"/set_privacy_screen{' (ui)' if ui else ''} status={status}")
        return _ok({"status": status})

    # --- statut RC -----------------------------------------------------------
    def rc_and_rf_event(self, params: Any) -> dict:
        data = self._params_dict(params)
        event_num = _as_int(data.get("event_num"), 0)
        now = int(time.time())
        device_id = str(data.get("device_id") or "")
        device_name = str(data.get("device_name") or "")
        connect_method = str(data.get("connect_method") or "")
        message_id = str(data.get("message_id") or "")
        self.state["last_rc_event"] = {
            "event_num": event_num, "device_id": device_id,
            "device_name": device_name, "message_id": message_id,
            "timestamp": now,
        }
        state = "unknown"
        if event_num in START_EVENTS:
            self.session = {"device_id": device_id, "device_name": device_name,
                            "connect_method": connect_method, "start_time": now,
                            "message_id": message_id}
            state = "started"
            self.log(f"/rc_and_rf_event start event_num={event_num} device={device_id!r}")
        elif event_num in STOP_EVENTS or event_num >= 4:
            state = "stopped"
            session = self.session or {"device_id": device_id, "device_name": device_name,
                                       "connect_method": connect_method,
                                       "start_time": now, "message_id": message_id}
            self.session = None
            start_time = int(session.get("start_time") or now)
            if session.get("device_id") or device_id:
                record = {
                    "id": f"{session.get('device_id') or device_id}-{start_time}",
                    "device_id": session.get("device_id") or device_id,
                    "device_name": session.get("device_name") or device_name,
                    "device_type": _as_int(data.get("device_type"), 8),
                    "connect_type": _as_int(session.get("connect_method"), 8)
                    if str(session.get("connect_method") or "").isdigit() else 8,
                    "connect_method": session.get("connect_method") or connect_method,
                    "start_time": start_time,
                    "end_time": now,
                    "duration": max(0, now - start_time),
                    "message_id": message_id or session.get("message_id", ""),
                }
                self.history.append(record)
                self._save_history()
            self.log(f"/rc_and_rf_event stop event_num={event_num} -> historique "
                     f"{len(self.history)} entrée(s)")
        return _ok({"event_num": event_num, "state": state})

    def get_remote_control_active_state(self) -> dict:
        return _ok({"active": self.session is not None,
                    "device_id": (self.session or {}).get("device_id", "")})

    def update_device(self, params: Any) -> dict:
        self.state["last_update_device"] = self._params_dict(params)
        return _ok({"updated": True})

    def ws_state(self, params: Any) -> dict:
        self.state["last_ws_state"] = self._params_dict(params)
        return _ok({"ws_state": "local", "cloud": False})

    def control_state(self, params: Any) -> dict:
        self.state["last_control"] = self._params_dict(params)
        return _ok({"state": 0, "active": self.session is not None})

    # --- data_trans_session --------------------------------------------------
    def data_trans_session(self, params: Any, encoded: bool = False) -> dict:
        inner = self._inner_data(params)
        event = str(inner.get("dateTransEvent") or "")
        kind = str(inner.get("dateTransType") or "")
        body = inner.get("dateTransMsgBody")
        record = {"timestamp": int(time.time()), "event": event,
                  "type": kind, "body": body if isinstance(body, (dict, list)) else {}}
        self.last_data_trans = record
        self.data_trans_events.append(record)
        if len(self.data_trans_events) > MAX_DATA_TRANS:
            self.data_trans_events = self.data_trans_events[-MAX_DATA_TRANS:]
        self.log(f"/data_trans_session{'_encode' if encoded else ''} "
                 f"event={event!r} type={kind!r}")
        return _ok({"accepted": True, "event": event, "type": kind})

    # --- historique ----------------------------------------------------------
    def get_history_list(self) -> dict:
        return _ok(json.dumps(self.history, separators=(",", ":")))

    def delete_history_list(self, params: Any) -> dict:
        data = self._params_dict(params)
        device_id = str(data.get("device_id") or "")
        if device_id:
            remaining = [r for r in self.history if str(r.get("device_id")) != device_id]
        else:
            remaining = []
        removed = len(self.history) - len(remaining)
        self.history = remaining
        self._save_history()
        self.log(f"/delete_history_list device={device_id!r} -> {removed} supprimée(s)")
        return _ok(json.dumps(self.history, separators=(",", ":")))

    def update_history_device_name(self, params: Any) -> dict:
        data = self._params_dict(params)
        device_id = str(data.get("device_id") or "")
        name = str(data.get("device_name") or "")
        for record in self.history:
            if str(record.get("device_id")) == device_id and name:
                record["device_name"] = name
        self._save_history()
        return _ok(json.dumps(self.history, separators=(",", ":")))

    # --- transferts de fichiers (chemin RC) ----------------------------------
    def _enqueue(self, params: Any, *, retry: bool) -> dict:
        data = self._params_dict(params)
        raw_path = str(data.get("filepath") or data.get("file_path") or "")
        path = urllib.parse.unquote(raw_path)
        if not path:
            return {"status": 400, "data": {}, "msg": "filepath manquant", "http_status": 400}
        for task in self.tasks:
            if task.get("file_path") == path and task.get("status") in ("queued", "running"):
                task["resume"] = _as_bool(data.get("resume", task.get("resume", False)))
                if retry:
                    task["retry"] = True
                    task["retry_timestamp"] = data.get("retryTimestamp")
                self._save_tasks()
                return _ok({**task, "accepted": True, "duplicate": True})
        self._task_counter += 1
        task = {
            "task_id": f"rc-{int(time.time())}-{self._task_counter}",
            "file_path": path,
            "exists": os.path.exists(path),
            "resume": _as_bool(data.get("resume", False)),
            "retry": bool(retry),
            "status": "queued",
            "progress": 0,
            "created_at": int(time.time()),
        }
        if data.get("retryTimestamp") is not None:
            task["retry_timestamp"] = data.get("retryTimestamp")
        self.tasks.append(task)
        self._save_tasks()
        self.log(f"/{'retry_send_file' if retry else 'send_file'} "
                 f"file={path!r} -> {task['task_id']} (existe={task['exists']})")
        return _ok({**task, "accepted": True})

    def send_file(self, params: Any) -> dict:
        return self._enqueue(params, retry=False)

    def retry_send_file(self, params: Any) -> dict:
        return self._enqueue(params, retry=True)

    def cancel_file_task(self, params: Any = None) -> dict:
        cancelled = 0
        for task in self.tasks:
            if task.get("status") in ("queued", "running"):
                task["status"] = "cancelled"
                cancelled += 1
        if cancelled:
            self._save_tasks()
        self.log(f"/cancel_file_task -> {cancelled} tâche(s) annulée(s)")
        return _ok({"cancelled": cancelled})

    def check_file_task_status(self, params: Any = None) -> dict:
        active = self._active_task()
        state = "active" if active else "inactive"
        return _ok({"active": active is not None, "state": state,
                    "tasks": len(self.tasks)}, state=state)

    def get_file_task_info(self, params: Any = None) -> dict:
        active = self._active_task()
        info = active or {"task_id": "", "file_path": "", "status": "idle", "progress": 0}
        return _ok({"active": active is not None, "tasks": len(self.tasks)},
                   active_task=dict(info))

    def ping_file_task(self, params: Any = None) -> dict:
        active = self._active_task()
        return _ok({"alive": True, "active": active is not None,
                    "task_id": (active or {}).get("task_id", "")})

    def set_file_path(self, params: Any) -> dict:
        data = self._params_dict(params)
        path = str(data.get("p_opt_val") or data.get("path") or "")
        self.state["file_path"] = urllib.parse.unquote(path)
        self.log(f"/set_file_path -> {self.state['file_path']!r}")
        return _ok({"file_path": self.state["file_path"]})
