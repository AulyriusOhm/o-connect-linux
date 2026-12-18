"""Objet device (CONTRATS-DSP §2.3) : modèle local + distants.

Le socle ne parle aucun protocole : il tient le modèle à jour depuis les callbacks
`on_event` du moteur (`agent_found` / `agent_lost` / `peer_info`) et depuis
`engine.local_device()` / `engine.remote_devices()`.
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Callable, Optional


def _first(raw: dict, *keys, default=None):
    for key in keys:
        value = raw.get(key)
        if value is not None and value != "":
            return value
    return default


def normalize_device(raw: Optional[dict], *, online: Optional[bool] = None,
                     connected: Optional[bool] = None) -> dict:
    """Normalise un device (camelCase §2.3 + alias snake_case de l'officiel)."""
    raw = dict(raw or {})
    device_id = _first(raw, "deviceId", "device_id", "deviceID", "id", default="")
    device_name = _first(raw, "deviceName", "device_name", "name", default="")
    device_type = _first(raw, "deviceType", "device_type", default=0)
    ip = _first(raw, "ip", "deviceIp", "device_ip", "lan_ip",
                "device_address", "address", default="")
    same_account = _first(raw, "isSameAccount", "is_same_account", default=False)
    ability = _first(raw, "abilityInfo", "ability_info", "ability", default={})
    if not isinstance(ability, dict):
        ability = {}
    ability = {**ability,
               "Resolution": ability.get("Resolution", ""),
               "PhoneModel": ability.get("PhoneModel", "")}
    if online is None:
        online = raw.get("online")
    if online is None:
        online = True
    if connected is None:
        connected = _first(raw, "connected", "isConnected", "is_connected",
                           default=False)
    device = raw
    device.update({
        "deviceId": device_id,
        "device_id": device_id,
        "deviceName": device_name,
        "device_name": device_name,
        "deviceType": device_type,
        "device_type": device_type,
        "ip": ip,
        "deviceIp": ip,
        "lan_ip": raw.get("lan_ip") or ip,
        "isSameAccount": bool(same_account),
        "is_same_account": bool(same_account),
        "abilityInfo": ability,
        "online": bool(online),
        "connected": bool(connected),
    })
    return device


def peer_event_body(device: dict) -> dict:
    """Corps de `onPeerDeviceInfoChanged` : `batteryInfo` en chaîne JSON.

    L'officiel fait `const t=JSON.parse(e), n=JSON.parse(t.batteryInfo)`
    (background.js@181705) : `batteryInfo` doit être du JSON sérialisé.
    """
    body = dict(device)
    battery = body.get("batteryInfo")
    if isinstance(battery, str):
        return body
    if not isinstance(battery, dict):
        battery = None
    if battery is None and ("batteryLevel" in body or "batteryCharging" in body):
        battery = {"batteryLevel": body.get("batteryLevel", 0),
                   "batteryCharging": body.get("batteryCharging", False)}
    if battery is None:
        battery = {"batteryLevel": 0, "batteryCharging": False}
    body["batteryInfo"] = json.dumps(battery, separators=(",", ":"))
    return body


class DeviceModel:
    """Registre des devices : le PC local + les téléphones distants."""

    def __init__(self, local: dict,
                 log: Optional[Callable[[str], None]] = None) -> None:
        self.log = log or logging.getLogger("dsp.device").info
        self._lock = threading.RLock()
        self._local = normalize_device(local, online=True, connected=True)
        self._remotes: dict[str, dict] = {}

    # --- local ------------------------------------------------------------
    def set_local(self, raw: Optional[dict]) -> dict:
        with self._lock:
            merged = {**self._local, **dict(raw or {})}
            self._local = normalize_device(merged, online=True, connected=True)
            return dict(self._local)

    def local_device(self) -> dict:
        with self._lock:
            return dict(self._local)

    # --- distants ---------------------------------------------------------
    def remote_devices(self) -> list[dict]:
        with self._lock:
            return [dict(device) for device in self._remotes.values()]

    def get(self, device_id: str) -> Optional[dict]:
        with self._lock:
            device = self._remotes.get(str(device_id))
            return dict(device) if device is not None else None

    def connected_device(self) -> Optional[dict]:
        with self._lock:
            remotes = list(self._remotes.values())
        for device in remotes:
            if device.get("connected"):
                return dict(device)
        for device in remotes:
            if device.get("online"):
                return dict(device)
        return None

    def upsert(self, raw: Optional[dict], *, online: Optional[bool] = None,
               connected: Optional[bool] = None) -> dict:
        raw = dict(raw or {})
        device_id = str(_first(raw, "deviceId", "device_id", "id", default=""))
        with self._lock:
            merged = {**self._remotes.get(device_id, {}), **raw}
            if online is not None:
                merged["online"] = online
            if connected is not None:
                merged["connected"] = connected
            device = normalize_device(merged)
            if device_id:
                self._remotes[device_id] = device
            else:
                self.log("device sans deviceId ignoré dans le modèle")
            return dict(device)

    def mark_lost(self, device_id: str) -> dict:
        device_id = str(device_id or "")
        with self._lock:
            previous = self._remotes.get(device_id)
            if previous is None:
                previous = {"deviceId": device_id}
            device = normalize_device(previous, online=False, connected=False)
            if device_id:
                self._remotes[device_id] = device
            return dict(device)

    def update_peer(self, raw: Optional[dict]) -> dict:
        return self.upsert(raw)
