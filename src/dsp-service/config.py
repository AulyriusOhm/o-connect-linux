"""Configuration de dsp-service : chemins IPC, identité ODMF, device local.

Transports locaux : CONTRATS-DSP §1. Identité ODMF : CONTRATS-DSP §2.4 (publiée par
cast-service). Device local : CONTRATS-DSP §2.3 (nom d’hôte par défaut).
"""

from __future__ import annotations

import os
import socket

SERVICE_NAME = "dsp-service"

# --- transports locaux (CONTRATS-DSP §1) ------------------------------------
IPC_SOCKET = os.environ.get("DSP_IPC_SOCKET", "/tmp/oplus-dsp-ipc")
EVENT_SOCKET = os.environ.get("DSP_EVENT_SOCKET", "/tmp/oplus-dsp-event")

# --- moteur / identité (CONTRATS-DSP §2.4) ----------------------------------
IDENTITY_PATH = (os.environ.get("DSP_IDENTITY_PATH")
                 or os.environ.get("CAST_IDENTITY_PUBLISH")
                 or "/tmp/oplus-cast-identity.json")

# --- device local (CONTRATS-DSP §2.3) ---------------------------------------
def device_name() -> str:
    for value in (os.getenv("DSP_DEVICE_NAME"), os.getenv("OCONNECT_DEVICE_NAME"),
                  socket.gethostname()):
        name = (value or "").strip()
        if name and name.isprintable():
            return name
    return "O+ Connect"


DEVICE_NAME = device_name()
# Identifiant 12 hex du PC éprouvé avec l'émulateur (legacy epi_tl.OUR_ID).
DEVICE_ID = os.environ.get("DSP_DEVICE_ID", "9f0928687f48")
DEVICE_TYPE = int(os.environ.get("DSP_DEVICE_TYPE", "1"))
DEVICE_MODEL = os.environ.get("DSP_DEVICE_MODEL", "")
# Version renvoyée par /ping (`versioncode`, officiel background.js@891155).
VERSIONCODE = int(os.environ.get("DSP_VERSIONCODE", "1710010"))

# Autorisation de connexion 17.x : le PC ne poursuit le handshake SCP (SYNC)
# qu'après `/accept_connection` (`onConnectRequested`, T41).
CONNECT_AUTH = os.environ.get("DSP_CONNECT_AUTH", "1") != "0"

LOG_LEVEL = os.environ.get("DSP_LOG_LEVEL", "INFO")


def detect_local_ip() -> str:
    """IP locale du PC (celle que le téléphone joint, CONTRATS-DSP §2.3)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        return sock.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return "127.0.0.1"
    finally:
        sock.close()


LOCAL_IP = os.environ.get("DSP_LOCAL_IP") or detect_local_ip()


def local_device() -> dict:
    """Device local par défaut (CONTRATS-DSP §2.3)."""
    return {
        "deviceId": DEVICE_ID,
        "deviceName": DEVICE_NAME,
        "deviceType": DEVICE_TYPE,
        "ip": LOCAL_IP,
        "isSameAccount": False,
        "abilityInfo": {
            "Resolution": os.environ.get("DSP_SCREEN_RESOLUTION", ""),
            "PhoneModel": DEVICE_MODEL,
        },
        "online": True,
        "connected": True,
    }


# `/get_feature_enable` : 1 = P2P (LAN), 2 = USB (absent sous Linux).
FEATURE_ENABLE_DEFAULT = {1: True, 2: False}


def feature_enable(feature_id: int) -> bool:
    override = os.environ.get(f"DSP_FEATURE_{feature_id}")
    if override is not None:
        return override != "0"
    return FEATURE_ENABLE_DEFAULT.get(feature_id, False)
