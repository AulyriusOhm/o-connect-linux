"""Databus local du dsp-service (CONTRATS-DSP §2.1/§2.2, NATIFS-CONTRATS §2.2).

Topics identifiés par `(app_id, topic_name, topic_tag)` ; `publish_message` porte
`msg` = chaîne JSON (`JSON.stringify({key, value})` côté JS).

Routage local → `databus_callback` avec le corps attendu par
`handleDataBusCallback` (official/asar/background.js@639902) :

    {"event": "on_topic_received", "app_id": <app>, "topic_name": <topic>,
     "topic_tag": 0, "topic_message": <msg verbatim>}

Accusés du même canal : `on_register_app_result` (`{app_id}`),
`on_dbs_status_result` (`{dbs_status: 2}` = OK, cf. log officiel « dbs_status = 2 »),
`databus_callback_enable`.
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Callable, Optional

DBS_STATUS_OK = 2


class DataBus:
    def __init__(self, emit: Callable[[dict], None],
                 log: Optional[Callable[[str], None]] = None) -> None:
        self.emit = emit
        self.log = log or logging.getLogger("dsp.databus").info
        self._lock = threading.RLock()
        self.publishers: dict[tuple, dict] = {}
        self.subscribers: dict[tuple, dict] = {}
        self.apps: dict[str, int] = {}
        self._next_app_id = 1001
        self.published = 0
        self.delivered = 0

    # --- applications -----------------------------------------------------
    def register_app(self, app_name: str = "") -> int:
        with self._lock:
            app_id = self.apps.get(app_name)
            if app_id is None:
                app_id = self._next_app_id
                self._next_app_id += 1
                self.apps[app_name] = app_id
            self.log(f"register_app {app_name!r} -> app_id={app_id}")
            return app_id

    # --- accusés databus_callback ----------------------------------------
    def notify_register_app(self, app_id: int) -> None:
        self.emit({"event": "on_register_app_result", "app_id": app_id})

    def notify_dbs_status(self, status: int = DBS_STATUS_OK) -> None:
        self.emit({"event": "on_dbs_status_result", "dbs_status": status})

    def notify_databus_enabled(self) -> None:
        self.emit({"event": "databus_callback_enable"})

    # --- abonnements ------------------------------------------------------
    def create_publisher(self, app_id: int, topic_name: str,
                         topic_tag: int = 0) -> dict:
        entry = {"app_id": app_id, "topic_name": topic_name, "topic_tag": topic_tag}
        with self._lock:
            self.publishers[(app_id, topic_name, topic_tag)] = entry
            self.log(f"create_publisher app={app_id} topic={topic_name} "
                     f"tag={topic_tag}")
        return dict(entry)

    def create_subscribe(self, app_id: int, topic_name: str,
                         topic_tag: int = 0) -> dict:
        entry = {"app_id": app_id, "topic_name": topic_name, "topic_tag": topic_tag}
        with self._lock:
            self.subscribers[(app_id, topic_name, topic_tag)] = entry
            self.log(f"create_subscribe app={app_id} topic={topic_name} "
                     f"tag={topic_tag}")
        return dict(entry)

    def subscriber_count(self, topic_name: str, topic_tag: int = 0) -> int:
        with self._lock:
            return sum(1 for sub in self.subscribers.values()
                       if sub["topic_name"] == topic_name
                       and sub["topic_tag"] == topic_tag)

    def subscriber_app_id(self, topic_name: str, topic_tag: int = 0) -> int:
        """`app_id` d'un abonné local au topic (0 si personne n'écoute)."""
        with self._lock:
            for sub in self.subscribers.values():
                if (sub["topic_name"] == topic_name
                        and sub["topic_tag"] == topic_tag):
                    return int(sub["app_id"])
        return 0

    # --- publication ------------------------------------------------------
    def deliver_local(self, topic_name: str, topic_tag: int, msg: str) -> int:
        with self._lock:
            targets = [dict(sub) for sub in self.subscribers.values()
                       if sub["topic_name"] == topic_name
                       and sub["topic_tag"] == topic_tag]
        for sub in targets:
            self.delivered += 1
            self.emit({
                "event": "on_topic_received",
                "app_id": sub["app_id"],
                "topic_name": topic_name,
                "topic_tag": topic_tag,
                "topic_message": msg,
            })
        return len(targets)

    def on_remote_databus(self, topic_name: str, msg, device_id: str = "") -> int:
        """Message reçu d'un téléphone (`on_event("databus", …)` du moteur)."""
        if not isinstance(msg, str):
            msg = json.dumps(msg, separators=(",", ":")) if msg is not None else ""
        delivered = self.deliver_local(str(topic_name), 0, msg)
        self.log(f"databus <- {device_id or '?'} topic={topic_name} "
                 f"({len(msg)} o, {delivered} abonné(s))")
        return delivered
