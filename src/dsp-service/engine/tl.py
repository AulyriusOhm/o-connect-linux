"""Canal datatrans/TL : chiffrement HMAC-SHA512 + AES-128-GCM, trames DBR, HELLO.

Porté de `oconnect/protocol/epi_tl.py` legacy (`derive`, `tl_decrypt`, `tl_encrypt`,
`dbr_build`, `dbr_parse`, `hello_payload`). Aucun état de module : le compteur `t`
(nonce GCM) et `qcqs` vivent dans la session EPI.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import struct
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

TL_HDR = bytes.fromhex("20040001")
MSG_HELLO = 3
MSG_DATA = 81
MSG_DBR_BROADCAST = 42

# Trame EPI de type 0 (QUERY) : `u16be(len) | u8 type | corps`. Le corps TL
# commence par `20 04 00 01` (TL_HDR).
EPI_FRAME_QUERY = 0


def epi_frame(msg_type: int, body: bytes) -> bytes:
    return struct.pack(">H", 1 + len(body)) + bytes([msg_type]) + body


def dev6(device_id: str) -> bytes:
    """Identifiant d'appareil 6 o. = 12 caractères hexadécimaux."""
    text = (device_id or "").strip()
    if len(text) != 12:
        raise ValueError(f"device id attendu 12 hex, reçu {device_id!r}")
    try:
        return bytes.fromhex(text)
    except ValueError:
        raise ValueError(f"device id non hexadécimal : {device_id!r}") from None


def derive(ksc: bytes, qcqs: bytes, t: int):
    h = hmac.new(ksc, qcqs + t.to_bytes(8, "big"), hashlib.sha512).digest()
    return h[0:16], h[16:28], h[28:48]


def tl_decrypt(ksc: bytes, qcqs: bytes, frame: bytes):
    if len(frame) < 12 + 16:
        raise ValueError(f"trame TL trop courte ({len(frame)} o.)")
    t = int.from_bytes(frame[4:12], "big")
    k, iv, aad = derive(ksc, qcqs, t)
    return frame[:4], t, AESGCM(k).decrypt(iv, frame[12:], aad)


def tl_encrypt(ksc: bytes, qcqs: bytes, hdr: bytes, t: int, plain: bytes) -> bytes:
    k, iv, aad = derive(ksc, qcqs, t)
    return hdr + t.to_bytes(8, "big") + AESGCM(k).encrypt(iv, plain, aad)


def dbr_build(msg_type: int, src: str, dst: str, payload: bytes,
              seq: int | None = None, ids: list[str] | None = None) -> bytes:
    """`DbrMsg` (com/oplus/pantaconnect/datatrans/dbr) — sérialisation verbatim.

    `ids=None` ⇒ destinataire unique `dst` (défaut legacy) ; `ids=[]` ⇒ diffusion.
    """
    seq = int(time.time() * 1000) if seq is None else seq
    ids = [dst] if ids is None else ids
    src_b = dev6(src)
    b = src_b + struct.pack(">Q", seq) + src_b + dev6(dst)
    b += bytes([msg_type, 7]) + struct.pack("<H", 1) + b"\x00"
    b += struct.pack(">I", 255) * 3 + b"\x01" + struct.pack(">I", len(ids))
    for item in ids:
        b += dev6(item)
    return b + struct.pack(">I", 0) + payload


def dbr_parse(b: bytes) -> dict:
    if len(b) < 48:
        raise ValueError(f"DbrMsg trop court ({len(b)} o.)")
    n = int.from_bytes(b[44:48], "big")
    off = 48 + 6 * n
    if n > 8 or len(b) < off + 4:
        raise ValueError(f"DbrMsg incohérent (desSize={n}, len={len(b)})")
    ids = [b[48 + 6 * i:54 + 6 * i].hex() for i in range(n)]
    xlen = int.from_bytes(b[off:off + 4], "big")
    return {
        "src": b[0:6].hex(), "seq": int.from_bytes(b[6:14], "big"),
        "localSrc": b[14:20].hex(), "localDes": b[20:26].hex(),
        "msgType": b[26], "version": b[27],
        "reserved": int.from_bytes(b[28:30], "little"), "h": b[30],
        "filters": [int.from_bytes(b[31 + 4 * i:35 + 4 * i], "big") for i in range(3)],
        "idType": b[43], "desSize": n, "ids": ids, "extraLen": xlen,
        "payload": b[off + 4 + xlen:],
    }


def hello_payload(device_id: str, device_name: str) -> bytes:
    """`HelloMsgPayload` du HELLO DBR (`mPayLoad` = DbrDevice)."""
    dev = {
        "mDeviceIdBondMap": {"1": device_id.upper()},
        "mMprMode": 0,
        "mOnetId": device_id.upper(),
        "mDeviceName": device_name,
        "mLinkType": 16,
        "mLinkCost": 2,
        "mProtocol": 1,
    }
    return json.dumps({"mPayLoad": dev, "mPayLoadType": 1}, separators=(",", ":")).encode()
