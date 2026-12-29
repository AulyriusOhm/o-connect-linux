#!/usr/bin/env python3
"""Consentement 17.x : refus par défaut ; OC_LAN_AUTO_ACCEPT=1 pour automatiser."""
from __future__ import annotations

import html
import http.client
import json
import os
import shutil
import socket
import subprocess
import time

EVENT = os.environ.get("DSP_EVENT_SOCKET", "/tmp/oplus-dsp-event")
IPC = os.environ.get("DSP_IPC_SOCKET", "/tmp/oplus-dsp-ipc")
TIMEOUT = 20


class UnixHTTP(http.client.HTTPConnection):
    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(IPC)


def decide(request_id: str, allow: bool) -> int:
    conn = UnixHTTP("localhost", timeout=3)
    try:
        conn.request("POST", "/accept_connection" if allow else "/reject_connection",
                     body=json.dumps({"request_id": request_id, "lan_consent": True}),
                     headers={"Content-Type": "application/json"})
        with conn.getresponse() as response:
            return response.status
    finally:
        conn.close()


def label(value: object) -> str:
    return "".join(c if c.isprintable() else " " for c in str(value)[:80])


def confirm(device: str, address: str) -> bool:
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    exe = shutil.which("zenity")
    if not exe:
        return False
    try:
        result = subprocess.run(
            [exe, "--question", "--title=O+ Connect", "--no-markup", "--default-cancel",
             "--ok-label=Accepter", "--cancel-label=Refuser", f"--timeout={TIMEOUT}",
             f"--text=Autoriser la connexion ?\nAdresse : {address}\nNom annoncé : {device}"],
            timeout=TIMEOUT, check=False, stdin=subprocess.DEVNULL)
        return result.returncode == 0
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def notify_accept(device: str, address: str) -> None:
    if os.environ.get("OC_AUTO_ACCEPT_NOTIFY", "1").strip().lower() in (
            "0", "false", "off", "no"):
        return
    exe = shutil.which("notify-send")
    if exe:
        try:
            subprocess.run([exe, "O+ Connect", html.escape(
                f"Connexion de {device} ({address}) : acceptation automatique demandée")],
                timeout=2, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            pass


def on_line(line: str) -> None:
    try:
        ev = json.loads(line)
        if not isinstance(ev, dict) or ev.get("event") != "connect_callback":
            return
        payload = ev.get("msg")
        if isinstance(payload, str):
            payload = json.loads(payload)
    except (ValueError, RecursionError):
        return
    if not isinstance(payload, dict) or (payload.get("event") or payload.get("msg_cmd")) != "onConnectRequested":
        return
    data = payload.get("data")
    if not isinstance(data, dict):
        return
    token = data.get("request_id")
    if not isinstance(token, str) or not token.strip():
        print("Demande sans request_id : ignorée", flush=True)
        return
    device = label(data.get("device_name") or data.get("device_id") or "appareil")
    address = label(data.get("device_address") or data.get("lan_ip") or "?")
    auto = os.environ.get("OC_LAN_AUTO_ACCEPT") == "1"
    allow = auto or confirm(device, address)
    print(f"{time.strftime('%T')} {device} ({address}) : "
          f"{'acceptation automatique' if auto else 'acceptation' if allow else 'refus'}", flush=True)
    try:
        status = decide(token, allow)
        print(f"IPC HTTP {status}", flush=True)
        if auto and 200 <= status < 300:
            notify_accept(device, address)
    except (OSError, http.client.HTTPException) as exc:
        print(f"Échec IPC : {exc}", flush=True)


def main() -> None:
    print(f"Consentement : événements {EVENT}, IPC {IPC}", flush=True)
    while True:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.connect(EVENT)
                with sock.makefile("r", encoding="utf-8", errors="replace") as stream:
                    for line in stream:
                        on_line(line)
        except OSError as exc:
            print(f"Flux d'événements : {exc}", flush=True)
        time.sleep(1)


if __name__ == "__main__":
    main()
