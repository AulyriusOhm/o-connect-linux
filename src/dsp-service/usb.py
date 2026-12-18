"""Lecture non bloquante des appareils ADB USB (`/get_usb_device_list`)."""

from __future__ import annotations

import asyncio
import os
import shutil
import signal


def adb_bin() -> str:
    override = os.environ.get("DSP_ADB_BIN") or os.environ.get("ADB")
    if override:
        return override
    found = shutil.which("adb")
    if found:
        return found
    for candidate in (
            os.path.expanduser("~/Android/Sdk/platform-tools/adb"),
            os.path.expanduser("~/platform-tools/adb"),
            "/usr/bin/adb", "/usr/local/bin/adb",
            "/opt/android-sdk/platform-tools/adb"):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return "adb"


def adb_timeout() -> float:
    try:
        return max(0.05, float(os.environ.get("DSP_ADB_TIMEOUT", "1.5")))
    except ValueError:
        return 1.5


def parse_adb_devices(text: str) -> list[dict]:
    devices = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        serial = parts[0]
        state = parts[1] if len(parts) > 1 else "unknown"
        extras = {}
        for token in parts[2:]:
            key, sep, value = token.partition(":")
            if sep:
                extras[key] = value
        known_states = {"device", "offline", "unauthorized", "authorizing",
                        "recovery", "sideload", "bootloader", "host"}
        if state not in known_states and "no permissions" not in line:
            continue
        model = extras.get("model", "").replace("_", " ").strip()
        name = model or extras.get("product", "") or serial
        devices.append({
            "device_id": extras.get("device_id") or serial,
            "usb_serial": serial,
            "device_name": name,
            "device_type": 8,
            "connect_type": 128,
            "usb_link_state": "LogicConnected" if state == "device" else "RawConnected",
            "state": state,
            "product": extras.get("product", ""),
            "model": extras.get("model", ""),
            "transport_id": extras.get("transport_id", ""),
        })
    return devices


async def list_usb_devices() -> list[dict]:
    try:
        proc = await asyncio.create_subprocess_exec(
            adb_bin(), "devices", "-l",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True)
    except (OSError, ValueError):
        return []
    read_task = asyncio.ensure_future(proc.stdout.read())
    try:
        _code, stdout = await asyncio.wait_for(
            asyncio.gather(proc.wait(), read_task), adb_timeout())
    except asyncio.TimeoutError:
        read_task.cancel()
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        try:
            await asyncio.wait_for(proc.wait(), 0.5)
        except Exception:  # noqa: BLE001
            pass
        return []
    if proc.returncode != 0:
        return []
    return parse_adb_devices(stdout.decode("utf-8", "replace"))
