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
import time
from typing import Callable, Optional

DBS_STATUS_OK = 2

TOPIC_MAC = "Oplus_MacConnect"
TOPIC_PC = "Oplus_PcConnect"
TOPIC_NOTIFY = "Oplus_HeySynergy_PcConnect_SyncNotification"
TOPIC_NOTIFY_PUBLISHER = TOPIC_NOTIFY + "_Publisher"
TOPIC_NOTIFY_SUBSCRIBER = TOPIC_NOTIFY + "_Subscriber"
NOTIFICATION_TOPICS = frozenset({
    TOPIC_NOTIFY, TOPIC_NOTIFY_PUBLISHER, TOPIC_NOTIFY_SUBSCRIBER,
})
REMOTE_TOPIC_TARGETS = {
    TOPIC_PC: (TOPIC_PC, TOPIC_MAC),
    TOPIC_MAC: (TOPIC_MAC,),
    TOPIC_NOTIFY: (TOPIC_NOTIFY, TOPIC_NOTIFY_PUBLISHER,
                   TOPIC_NOTIFY_SUBSCRIBER),
    TOPIC_NOTIFY_PUBLISHER: (TOPIC_NOTIFY_PUBLISHER, TOPIC_NOTIFY,
                             TOPIC_NOTIFY_SUBSCRIBER),
    TOPIC_NOTIFY_SUBSCRIBER: (TOPIC_NOTIFY_SUBSCRIBER, TOPIC_NOTIFY,
                              TOPIC_NOTIFY_PUBLISHER),
}
REMOTE_DUP_WINDOW = 2.0
STRING_VALUE_KEYS = frozenset({
    "VerificationCode", "DeleteVerificationCode", "PcClickVerificationCode",
    "clipboard_data", "clipboard_data_state", "clipboard_state_first_time",
    "clipboard_state_active", "incallui_info",
    "SYNERGY_NOTIFICATION_ADD", "SYNERGY_NOTIFICATION_DELETE",
    "SYNERGY_NOTIFICATION_ERROR", "SYNERGY_NOTIFICATION_UPDATE_RANKING",
    "SYNERGY_NOTIFICATION_USER_CHANGED",
    "HEYSYNERGY_NOTIFICATION_CURRENT_USERID",
    "SYNERGY_NOTIFICATION_ACTION_CLICKED", "SYNERGY_NOTIFICATION_CLICKED",
    "SYNERGY_NOTIFICATION_CONSUMER_DELETE",
    "SYNERGY_NOTIFICATION_CONSUMER_DELETE_ALL",
    "SYNERGY_NOTIFICATION_REPLAY_MESSAGE",
})


def local_target_topics(topic_name: str) -> tuple[str, ...]:
    """Topics locaux servis par le main 16.0.33 pour un topic reçu du tél 17.x.

    Le main officiel ne s'abonne qu'à `Oplus_MacConnect` et à
    `...SyncNotification_Publisher`, alors que le tél 17.x publie
    `VerificationCode` / `clipboard_data` / états sur `Oplus_PcConnect` et les
    notifications sous le topic de base. On aliase sans changer le topic
    exposé à l'abonné (son handler `handleTopicReceived` filtre sur ce nom).
    """
    topic = str(topic_name or "")
    return REMOTE_TOPIC_TARGETS.get(topic, (topic,))


def normalize_remote_message(msg: str) -> str:
    """Normalise un `topic_message` reçu du téléphone pour le main 16.0.33.

    `DataBusMessage.value` est une chaîne JSON dans le protocole officiel ; si
    le tél envoie un objet JSON (ou un `ClipboardBean`/`VerificationCode` objet),
    on le sérialise en chaîne compacte. `VerificationCode` reçoit les deux
    orthographes `app_name` (APK 17.x) et `appName` (doc/livrables).
    """
    if not isinstance(msg, str):
        return msg
    try:
        obj = json.loads(msg)
    except (TypeError, ValueError):
        return msg
    if not isinstance(obj, dict):
        return msg
    changed = False
    value = obj.get("value")
    value_text = value if isinstance(value, str) else None
    key = obj.get("key")
    if key in STRING_VALUE_KEYS and isinstance(value, (dict, list)):
        value_text = json.dumps(value, separators=(",", ":"))
        obj["value"] = value_text
        changed = True
    if key == "VerificationCode" and isinstance(value_text, str):
        try:
            inner = json.loads(value_text)
        except (TypeError, ValueError):
            inner = None
        if isinstance(inner, dict):
            if "app_name" in inner and "appName" not in inner:
                inner["appName"] = inner["app_name"]
            elif "appName" in inner and "app_name" not in inner:
                inner["app_name"] = inner["appName"]
            else:
                inner = None
            if inner is not None:
                new_text = json.dumps(inner, separators=(",", ":"))
                if new_text != value_text:
                    obj["value"] = new_text
                    changed = True
    if changed:
        return json.dumps(obj, separators=(",", ":"))
    return msg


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
        self._recent_remote: dict[tuple[str, str], tuple[str, float]] = {}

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
        """Message reçu d'un téléphone (`on_event("databus", …)` du moteur).

        Alias 17.x → main 16.0.33 (`Oplus_PcConnect` → `Oplus_MacConnect`,
        topics SyncNotification) et normalisation du `value` ; un doublon
        reçu sur un autre topic alias pour le même device sous 2 s est ignoré.
        """
        if not isinstance(msg, str):
            msg = json.dumps(msg, separators=(",", ":")) if msg is not None else ""
        topic = str(topic_name or "")
        msg = normalize_remote_message(msg)
        now = time.monotonic()
        sig = (str(device_id or "").upper(), msg)
        previous = self._recent_remote.get(sig)
        if previous and previous[0] != topic and now - previous[1] < REMOTE_DUP_WINDOW:
            self.log(f"databus <- {device_id or '?'} topic={topic} "
                     f"doublon de {previous[0]} ignoré")
            return 0
        self._recent_remote[sig] = (topic, now)
        if len(self._recent_remote) > 256:
            cutoff = now - REMOTE_DUP_WINDOW
            self._recent_remote = {
                key: seen for key, seen in self._recent_remote.items()
                if seen[1] >= cutoff}
        targets: list[tuple[str, dict]] = []
        seen_apps: set[int] = set()
        with self._lock:
            for target_topic in local_target_topics(topic):
                for sub in self.subscribers.values():
                    if sub["topic_name"] != target_topic or sub["topic_tag"] != 0:
                        continue
                    if sub["app_id"] in seen_apps:
                        continue
                    seen_apps.add(sub["app_id"])
                    targets.append((target_topic, dict(sub)))
        for target_topic, sub in targets:
            self.delivered += 1
            self.emit({
                "event": "on_topic_received",
                "app_id": sub["app_id"],
                "topic_name": target_topic,
                "topic_tag": 0,
                "topic_message": msg,
            })
        self.log(f"databus <- {device_id or '?'} topic={topic} -> "
                 f"{len(targets)} abonné(s) local(aux) ({len(msg)} o)")
        return len(targets)
