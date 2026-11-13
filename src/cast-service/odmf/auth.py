"""Appairage / authentification ODMF : ECDH P-256, AES-256-GCM, JSON d'identité.

Sources (docs/ODMF-SINK-SPEC.md) :
  §2.1  `GenerateEcdhKeypair` : `EC_GROUP_new_by_curve_name(0x19f)` = P-256 (415) ;
        `AuthUtil+0x20` = clé de message 32 o (`GetOdmfKey`), `+0x48` = secret ECDH 32 o.
  §2.2  JSON publié hors bande : `{"id","public_key","timestamp","auth_version"}` avec
        `id` = base64(odmf_id), `public_key` = base64(DER SubjectPublicKeyInfo P-256),
        `auth_version` = 1.
  §2.3  `VerifyClientIdentity` : ECDH brut (aucune KDF), puis AES-256-GCM du
        ciphertext avec l'IV fourni ; le clair doit être exactement l'`odmf_id`.
  §2.4  clé des trames chiffrées = `odmf_key` (32 o), IV 12 o aléatoire par message.

`odmf_id` = 8 octets : `AuthUtils.generateNearFieldAuthInfo` / `ODMF_ID_SIZE = 8`
(odmf_server.load_id). L'origine d'`odmf_key` n'est pas tranchée par le décompilé
(§8.3) : elle est ici tirée au hasard par session puis remise au téléphone chiffrée
par le secret ECDH (`AuthSuccess`), ce que l'implémentation prouvée fait déjà.
"""

from __future__ import annotations

import base64
import json
import os
import time
from dataclasses import dataclass
from typing import Optional

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

CURVE = ec.SECP256R1()
CURVE_NID = 415
AUTH_VERSION = 1
ID_BYTES = 8
KEY_BYTES = 32
IV_BYTES = 12


def timestamp_ms(now: Optional[float] = None) -> int:
    return int((now if now is not None else time.time()) * 1000)


@dataclass
class Identity:
    """Identité ODMF du PC : `odmf_id` + paire de clés P-256 (AuthUtil §2.1)."""

    odmf_id: bytes
    private_key: ec.EllipticCurvePrivateKey

    @classmethod
    def generate(cls, odmf_id: Optional[bytes] = None) -> "Identity":
        ident = odmf_id if odmf_id is not None else os.urandom(ID_BYTES)
        if len(ident) != ID_BYTES:
            raise ValueError(f"odmf_id doit faire {ID_BYTES} octets, reçu {len(ident)}")
        return cls(ident, ec.generate_private_key(CURVE))

    @classmethod
    def load_or_create(cls, key_path: str, id_path: str) -> "Identity":
        """Réutilise la paire et l'id sur disque (l'id est publié hors bande : il doit
        survivre au redémarrage, sinon tout appairage déjà distribué est invalide)."""
        odmf_id = _read_or_create_bytes(id_path, ID_BYTES)
        if os.path.exists(key_path):
            with open(key_path, "rb") as handle:
                key = serialization.load_pem_private_key(handle.read(), None)
        else:
            key = ec.generate_private_key(CURVE)
            pem = key.private_bytes(serialization.Encoding.PEM,
                                    serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption())
            _write_private(key_path, pem)
        return cls(odmf_id, key)

    @property
    def id_b64(self) -> str:
        return base64.b64encode(self.odmf_id).decode("ascii")

    @property
    def public_der(self) -> bytes:
        return self.private_key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)

    @property
    def public_b64(self) -> str:
        return base64.b64encode(self.public_der).decode("ascii")

    def auth_info(self, now: Optional[float] = None) -> dict:
        """JSON d'identité de `ConvertAuthInfoToJson` (§2.2), ordre des clés conservé."""
        return {
            "id": self.id_b64,
            "public_key": self.public_b64,
            "timestamp": timestamp_ms(now),
            "auth_version": AUTH_VERSION,
        }

    def auth_info_json(self, now: Optional[float] = None) -> str:
        return json.dumps(self.auth_info(now), separators=(",", ":"))

    def shared_secret(self, peer_public_b64: str) -> bytes:
        """`ECDH_compute_key(..., (bits+7)>>3 = 32, ...)` — secret brut, aucune KDF."""
        peer = serialization.load_der_public_key(base64.b64decode(peer_public_b64))
        if not isinstance(peer, ec.EllipticCurvePublicKey):
            raise ValueError("clé publique du pair : pas une clé EC")
        secret = self.private_key.exchange(ec.ECDH(), peer)
        if len(secret) != KEY_BYTES:
            raise ValueError(f"secret ECDH de {len(secret)} o, attendu {KEY_BYTES} (§2.1)")
        return secret

    def verify_client_identity(self, peer_public_b64: str, iv_b64: str,
                               ciphertext_b64: str, aad_ts: Optional[str] = None) -> bytes:
        """`VerifyClientIdentity` (§2.3) : le clair doit être l'`odmf_id`.

        Rend le secret ECDH (utilisé ensuite pour chiffrer `AuthSuccess`).
        L'AAD n'apparaît pas dans le décompilé (`EVP_DecryptUpdate(ct)` sans AAD) mais
        l'implémentation prouvée côté téléphone passe l'horodatage en AAD : on essaie
        les deux, sans jamais accepter un clair différent de l'`odmf_id`.
        """
        shared = self.shared_secret(peer_public_b64)
        iv = base64.b64decode(iv_b64)
        ciphertext = base64.b64decode(ciphertext_b64)
        candidates = []
        if aad_ts is not None:
            candidates.append(str(aad_ts).encode("ascii"))
        candidates.append(b"")
        for aad in candidates:
            try:
                plain = AESGCM(shared).decrypt(iv, ciphertext, aad)
            except Exception:                                 # noqa: BLE001 — InvalidTag
                continue
            if plain != self.odmf_id:
                raise ValueError(f"VerifyClientIdentity failed, odmf_id: {plain!r}")
            return shared
        raise ValueError(f"VerifyClientIdentity decrypt cipher failed "
                         f"(shared={shared.hex()} iv={iv.hex()} ct={len(ciphertext)}o "
                         f"aad={[c for c in candidates]})")


def encrypt(key: bytes, plaintext: bytes, aad: bytes = b"") -> tuple[bytes, bytes]:
    iv = os.urandom(IV_BYTES)
    return iv, AESGCM(key).encrypt(iv, plaintext, aad)


def decrypt(key: bytes, iv: bytes, ciphertext: bytes, aad: bytes = b"") -> bytes:
    return AESGCM(key).decrypt(iv, ciphertext, aad)


def make_odmf_key() -> bytes:
    """`odmf_key` (§2.4) : 32 octets, une par session. Origine non prouvée (§8.3)."""
    return os.urandom(KEY_BYTES)


def _read_or_create_bytes(path: str, length: int) -> bytes:
    if os.path.exists(path):
        with open(path, "rb") as handle:
            data = handle.read()
        if len(data) != length:
            raise ValueError(f"{path}: {len(data)} o, attendu {length}")
        return data
    data = os.urandom(length)
    _write_private(path, data)
    return data


def _write_private(path: str, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
