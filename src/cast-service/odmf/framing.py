"""Encadrement et chiffrement des trames ODMF.

Sources (docs/ODMF-SINK-SPEC.md) :
  §1.3  « préfixe 16 bits big-endian, puis payload ; 1er octet du payload = `{`
        (JSON clair) ou 0x01 (JSON chiffré), sinon TryResync »
  §2.4  layout du payload chiffré : 0x01 | 13 octets | IV 12 | ciphertext||tag GCM

Les vecteurs de contrôle sont ceux de `oconnect/protocol/odmf_proto.py`
(implémentation prouvée contre le téléphone) : préfixe de `{"cmd":"ping"}` = 00 0e,
rejet d'un discriminant invalide suivi de resynchronisation, aller-retour
`0x01 || 13 || IV(12) || CT+tag(16)`.
"""

from __future__ import annotations

import json
import os
import struct
import time
from typing import Callable, Iterable, Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

FRAME_PREFIX = struct.Struct(">H")
MAX_PAYLOAD = 0xFFFF

PLAIN_START = 0x7B
CRYPT_START = 0x01
PAYLOAD_STARTS = (PLAIN_START, CRYPT_START)

META_OFF, META_LEN = 1, 13
IV_OFF, IV_LEN = 14, 12
CT_OFF = 26
TAG_LEN = 16
MIN_CRYPT_LEN = CT_OFF + TAG_LEN


def dumps(obj) -> bytes:
    """JSON compact (le natif officiel n'émet aucun espace : `json.dumps` sans indent)."""
    return json.dumps(obj, separators=(",", ":")).encode("utf-8")


def to_payload(payload) -> bytes:
    if isinstance(payload, (bytes, bytearray, memoryview)):
        return bytes(payload)
    if isinstance(payload, str):
        return payload.encode("utf-8")
    return dumps(payload)


def frame(payload) -> bytes:
    """`u16 BE` (longueur hors préfixe) puis payload."""
    body = to_payload(payload)
    if len(body) > MAX_PAYLOAD:
        raise ValueError(f"trame de {len(body)} o > {MAX_PAYLOAD} (préfixe u16)")
    return FRAME_PREFIX.pack(len(body)) + body


def timestamp_meta(now: Optional[float] = None) -> bytes:
    """13 octets ASCII = horodatage ms (ODMF-SINK-SPEC §2.4, zone « 13 octets inutilisés
    au déchiffrement ») : ils servent d'AAD GCM côté client du téléphone."""
    return str(int((now if now is not None else time.time()) * 1000)).encode("ascii")


def seal(key: bytes, payload, meta: Optional[bytes] = None,
         iv: Optional[bytes] = None) -> bytes:
    """Chiffre `payload` en `0x01 || meta(13) || IV(12) || CT||tag` (AES-256-GCM).

    `iv` n'est là que pour les vecteurs de contrôle (selftest) ; en production l'IV
    est tiré au hasard à chaque message (§2.4).
    """
    body = to_payload(payload)
    if meta is None:
        meta = timestamp_meta()
    if len(meta) != META_LEN:
        raise ValueError(f"meta doit faire {META_LEN} octets, reçu {len(meta)}")
    if iv is None:
        iv = os.urandom(IV_LEN)
    if len(iv) != IV_LEN:
        raise ValueError(f"IV de {len(iv)} octets, attendu {IV_LEN}")
    return bytes([CRYPT_START]) + meta + iv + AESGCM(key).encrypt(iv, body, meta)


def is_encrypted(payload: bytes) -> bool:
    return payload[:1] == bytes([CRYPT_START])


def unseal(keys: Iterable[bytes], payload: bytes) -> tuple[bytes, bytes]:
    """Déchiffre une trame `0x01||meta||IV||CT` ; rend `(clair, clé)` de la 1re clé qui
    authentifie le tag (AAD = les 13 octets de meta)."""
    payload = bytes(payload)
    if not is_encrypted(payload) or len(payload) < MIN_CRYPT_LEN:
        raise ValueError("pas une trame chiffrée ODMF")
    meta = payload[META_OFF:META_OFF + META_LEN]
    iv = payload[IV_OFF:IV_OFF + IV_LEN]
    ct = payload[CT_OFF:]
    for key in keys:
        if not key:
            continue
        try:
            return AESGCM(key).decrypt(iv, ct, meta), key
        except Exception:                                    # noqa: BLE001 — InvalidTag
            continue
    raise ValueError("InvalidTag sur toutes les clés connues")


def open_frame(keys: Iterable[bytes], payload: bytes) -> bytes:
    """Payload -> JSON clair (déchiffré si 0x01, tel quel sinon)."""
    return unseal(keys, payload)[0] if is_encrypted(payload) else bytes(payload)


class FrameReader:
    """Réassemblage de `ReadMessage` : flux partiel, discriminant, resynchronisation.

    Le téléphone peut couper une trame en deux et peut émettre des octets qui ne sont
    pas un début de trame valide ; `TryResync` avance alors jusqu'au prochain préfixe
    dont le payload commence par `{` ou 0x01 au lieu de jeter tout le tampon.
    """

    def __init__(self, log: Optional[Callable[[str], None]] = None) -> None:
        self.buf = b""
        self.log = log or (lambda message: None)
        self.frames = 0
        self.invalid = 0
        self.resyncs = 0

    def feed(self, chunk: bytes) -> None:
        self.buf += chunk

    def _resync(self) -> bool:
        i = 1
        while i + 2 < len(self.buf):
            if self.buf[i + 2] in PAYLOAD_STARTS:
                self.resyncs += 1
                self.log(f"TryResync: {i} octet(s) jetés")
                self.buf = self.buf[i:]
                return True
            i += 1
        self.buf = self.buf[-2:] if len(self.buf) > 2 else self.buf
        return False

    def pop(self) -> Optional[bytes]:
        """Prochaine trame complète et valide, ou None s'il faut lire le socket."""
        while True:
            if len(self.buf) < 2:
                return None
            length = FRAME_PREFIX.unpack_from(self.buf)[0]
            if length == 0:
                self.invalid += 1
                self.buf = self.buf[2:]
                continue
            if len(self.buf) < 2 + length:
                return None
            payload = self.buf[2:2 + length]
            if payload[0] in PAYLOAD_STARTS:
                self.buf = self.buf[2 + length:]
                self.frames += 1
                return payload
            self.invalid += 1
            self.log(f"invalid message start value: 0x{payload[0]:02x}")
            self._resync()
