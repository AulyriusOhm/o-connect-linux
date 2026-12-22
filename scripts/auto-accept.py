#!/usr/bin/env python3
"""Auto-accept des demandes de connexion 17.x (brique 1 du lot F).

Abonné au flux d'événements dsp (`DSP_EVENT_SOCKET`, défaut /tmp/oplus-dsp-event) :
à chaque `connect_callback` portant `onConnectRequested`, poste `/accept_connection`
sur l'IPC dsp (`DSP_IPC_SOCKET`, défaut /tmp/oplus-dsp-ipc).
"""
from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import subprocess
import time

EVENT = os.environ.get("DSP_EVENT_SOCKET", "/tmp/oplus-dsp-event")
IPC = os.environ.get("DSP_IPC_SOCKET", "/tmp/oplus-dsp-ipc")


class UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path: str) -> None:
        super().__init__("localhost")
        self.unix_path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(self.unix_path)


def accept() -> str:
    conn = UnixHTTP(IPC)
    conn.request("POST", "/accept_connection", body=b"{}",
                 headers={"Content-Type": "application/json"})
    resp = conn.getresponse()
    body = resp.read().decode("utf-8", "replace")
    conn.close()
    return f"{resp.status} {body[:160]}"


def on_line(line: str) -> None:
    try:
        ev = json.loads(line)
    except ValueError:
        return
    if ev.get("event") not in ("connect_callback", "replayed"):
        return
    payload = ev.get("msg")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return
    if not isinstance(payload, dict):
        return
    inner = payload.get("event") or payload.get("msg_cmd")
    if inner != "onConnectRequested":
        return
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    device = str(data.get("device_name") or data.get("device_id") or "appareil")
    address = str(data.get("device_address") or data.get("lan_ip") or "?")
    print(f"{time.strftime('%T')} onConnectRequested {device} ({address}) "
          f"-> /accept_connection", flush=True)
    notify_accept(device, address)
    try:
        print(f"{time.strftime('%T')}   {accept()}", flush=True)
    except OSError as exc:
        print(f"{time.strftime('%T')}   accept échoué : {exc}", flush=True)


def notify_accept(device: str, address: str) -> None:
    """M6 : l'auto-accept reste actif par défaut mais n'est plus silencieux."""
    if os.environ.get("OC_AUTO_ACCEPT_NOTIFY", "1").strip().lower() in (
            "0", "false", "off", "no"):
        return
    exe = shutil.which("notify-send")
    if not exe:
        return
    try:
        subprocess.run(
            [exe, "O+ Connect",
             f"Connexion de {device} ({address}) acceptée automatiquement"],
            timeout=2, check=False, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass


def main() -> None:
    print(f"auto-accept : événements {EVENT}, IPC {IPC}", flush=True)
    while True:
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.connect(EVENT)
            print(f"{time.strftime('%T')} abonné aux événements", flush=True)
            with sock.makefile("r", encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    line = line.strip()
                    if line:
                        on_line(line)
            sock.close()
        except OSError as exc:
            time.sleep(1)
            if exc.errno in (2, 111):
                time.sleep(1)
            continue
        print(f"{time.strftime('%T')} flux d'événements fermé, reprise", flush=True)
        time.sleep(1)


if __name__ == "__main__":
    main()
