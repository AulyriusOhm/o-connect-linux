"""Serveur UKEY2 (Google securegcm, D2D) pour le handshake SCP du téléphone.

Reversé depuis AccessoryFramework 16.12.30 : `s2/e.java` (Ukey2Handshake),
`s2/c.java` (ECDH + SHA-256), `t2/a.java` (HKDF HMAC-SHA256), `t2/b.java`
(GenericPublicKey), `ew/d.java` (rôle serveur). Le téléphone est l'initiateur :
SCP type 3 (UKEY2_INIT) porte `Ukey2Message{CLIENT_INIT, Ukey2ClientInit}`, le
PC répond SCP type 3 avec `Ukey2Message{SERVER_INIT, Ukey2ServerInit}`, le
téléphone envoie SCP type 4 `Ukey2Message{CLIENT_FINISHED, Ukey2ClientFinished}`
et le PC répond SCP type 4 vide. Clé de canal = HKDF(..., "client") 32 o.,
nonce = 12 premiers octets de l'`iv_spec` client.
"""

from __future__ import annotations

import hashlib
import os
from typing import Optional

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

CURVE = ec.SECP256R1()

MSG_ALERT, MSG_CLIENT_INIT, MSG_SERVER_INIT, MSG_CLIENT_FINISHED = 1, 2, 3, 4
CIPHER_P256_SHA512 = 100
NEXT_PROTOCOL = "AES_256_CBC-HMAC_SHA256"

VERIFY_SALT = b"UKEY2 v1 auth"
NEXT_SALT = b"UKEY2 v1 next"
# s2/b.java : f25471a (32 octets, dernier octet = FLAG_DEVICE_BATTERY = 0x10)
KEY_SALT = bytes.fromhex(
    "82aa55a0d397f88346ca1cee8d3909b95f13fa7deb1d4ab38376b8256da85510")


def _varint(n: int) -> bytes:
    n &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _read_varint(b: bytes, i: int):
    v, shift = 0, 0
    while i < len(b):
        c = b[i]
        i += 1
        v |= (c & 0x7F) << shift
        shift += 7
        if not (c & 0x80):
            return v, i
    raise ValueError("varint tronqué")


def _pb_int(field: int, n: int) -> bytes:
    return bytes([field << 3 | 0]) + _varint(n)


def _pb_bytes(field: int, data: bytes) -> bytes:
    return bytes([field << 3 | 2]) + _varint(len(data)) + data


def _pb_fields(b: bytes) -> dict:
    out, i = {}, 0
    while i < len(b):
        key, i = _read_varint(b, i)
        f, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _read_varint(b, i)
        elif wt == 2:
            ln, i = _read_varint(b, i)
            v, i = b[i:i + ln], i + ln
        elif wt == 5:
            v, i = b[i:i + 4], i + 4
        elif wt == 1:
            v, i = b[i:i + 8], i + 8
        else:
            raise ValueError(f"wire type {wt}")
        if f in out:
            prev = out[f]
            out[f] = (prev if isinstance(prev, list) else [prev]) + [v]
        else:
            out[f] = v
    return out


def _java_bigint_bytes(v: int) -> bytes:
    """Décodage de `BigInteger.toByteArray()` (complément à 2, big-endian)."""
    if v == 0:
        return b"\x00"
    raw = v.to_bytes((v.bit_length() + 7) // 8, "big")
    if raw[0] & 0x80:
        raw = b"\x00" + raw
    return raw


def _encode_ec_public_key(pub: ec.EllipticCurvePublicKey) -> bytes:
    nums = pub.public_numbers()
    ec_p256 = (_pb_bytes(1, _java_bigint_bytes(nums.x))
               + _pb_bytes(2, _java_bigint_bytes(nums.y)))
    return _pb_int(1, 1) + _pb_bytes(2, ec_p256)   # GenericPublicKey, type EC_P256=1


def _decode_ec_public_key(raw: bytes) -> ec.EllipticCurvePublicKey:
    top = _pb_fields(raw)
    if top.get(1) != 1:
        raise ValueError("GenericPublicKey type != EC_P256")
    ec_p256 = _pb_fields(top.get(2, b"") or b"")
    x = int.from_bytes(ec_p256[1], "big", signed=False)
    y = int.from_bytes(ec_p256[2], "big", signed=False)
    return ec.EllipticCurvePublicNumbers(x, y, CURVE).public_key()


def _hkdf(ikm: bytes, salt: bytes, info: bytes, length: int = 32) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt,
                info=info).derive(ikm)


class Ukey2Responder:
    """Rôle serveur (PC) du handshake UKEY2 du téléphone."""

    def __init__(self) -> None:
        self._private = ec.generate_private_key(CURVE)
        self._random = os.urandom(32)
        self._client_init_raw: Optional[bytes] = None
        self._server_init_raw: Optional[bytes] = None
        self._commitment: Optional[bytes] = None
        self._finished = False
        self.channel_key: Optional[bytes] = None
        self.channel_nonce: Optional[bytes] = None
        self.verification: Optional[bytes] = None

    def process_client_init(self, raw: bytes) -> bytes:
        msg = _pb_fields(raw)
        if msg.get(1) != MSG_CLIENT_INIT:
            raise ValueError(f"Ukey2Message type {msg.get(1)} != CLIENT_INIT")
        init = _pb_fields(msg.get(2, b"") or b"")
        if init.get(1) != 1:
            raise ValueError("Ukey2ClientInit version != 1")
        if len(init.get(2, b"") or b"") != 32:
            raise ValueError("Ukey2ClientInit random != 32 o.")
        if init.get(4) != NEXT_PROTOCOL.encode():
            raise ValueError(f"next_protocol inattendu: {init.get(4)!r}")
        commitments = init.get(3)
        if not isinstance(commitments, list):
            commitments = [commitments] if commitments is not None else []
        commitment = None
        for item in commitments:
            c = _pb_fields(item)
            if c.get(1) == CIPHER_P256_SHA512 and isinstance(c.get(2), bytes):
                commitment = c[2]
        if commitment is None or len(commitment) != 64:
            raise ValueError("pas de commitment P256_SHA512 exploitable")
        self._client_init_raw = raw
        self._commitment = commitment

        server_init = (_pb_int(1, 1) + _pb_bytes(2, self._random)
                       + _pb_int(3, CIPHER_P256_SHA512)
                       + _pb_bytes(4, _encode_ec_public_key(self._private.public_key())))
        raw_reply = _pb_int(1, MSG_SERVER_INIT) + _pb_bytes(2, server_init)
        self._server_init_raw = raw_reply
        return raw_reply

    def process_client_finished(self, raw: bytes) -> bytes:
        if self._commitment is None or self._server_init_raw is None:
            raise ValueError("UKEY2_FINISHED avant CLIENT_INIT")
        if hashlib.sha512(raw).digest() != self._commitment:
            raise ValueError("commitment UKEY2 ne correspond pas")
        msg = _pb_fields(raw)
        if msg.get(1) != MSG_CLIENT_FINISHED:
            raise ValueError(f"Ukey2Message type {msg.get(1)} != CLIENT_FINISHED")
        finished = _pb_fields(msg.get(2, b"") or b"")
        peer_pub = _decode_ec_public_key(finished.get(1, b"") or b"")
        iv_spec = finished.get(2, b"") or b""
        if len(iv_spec) < 12:
            raise ValueError("iv_spec UKEY2 trop court")

        secret = hashlib.sha256(self._private.exchange(ec.ECDH(), peer_pub)).digest()
        transcript = self._client_init_raw + self._server_init_raw
        self.verification = _hkdf(secret, VERIFY_SALT, transcript)
        self.next_key = _hkdf(secret, NEXT_SALT, transcript)
        self.client_key = _hkdf(self.next_key, KEY_SALT, b"client")
        self.server_key = _hkdf(self.next_key, KEY_SALT, b"server")
        self.secret = secret
        self.iv_spec = iv_spec
        self.peer_public = peer_pub
        self.channel_key = self.client_key
        self.channel_nonce = iv_spec[:12]
        self._finished = True
        return self.client_key

    @property
    def finished(self) -> bool:
        return self._finished
