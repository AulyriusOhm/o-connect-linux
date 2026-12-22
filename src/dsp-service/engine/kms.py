"""Contrôle PC -> téléphone 17.x : socket KMS (`MessageProtocol` 0xAB12) et armement databus.

Deux sockets TCP distincts portent la même trame `0xAB12` (24 octets, gros-boutiste) :

  * canal **cast** (clavier, `CastSocketInputHost`) — armé par `input_service`
    sur `Oplus_Cast` (dispatch 61) ; le téléphone s'y connecte en client et
    n'accepte que les corps `INJECT type` 3 / 7 / 8 (`CastHandlePcInject`) ;
  * canal **pointeur KMS** (`KmsInputManager`) — armé par `kms_ability_sync` sur
    `Oplus_KeyMouseLink` ; le téléphone s'y connecte en client et accepte
    `MOVE_IN` (event 2) et `INJECT type` 0 / 1 / 2 / 3 / 4 / 5 / 7 / 8 / 9
    (`KmsHandlePcInject`). C'est le seul canal tactile (voir docs/KMS-PROTO.md).

Le module est autonome (aucune dépendance à `engine/__init__.py`) : le moteur
lui fournit `log`/`on_event`, et publie les messages d'armement sur le databus
de la session TL à l'ouverture (`_arm_kms` dans `engine/__init__.py`).

Revérifié sur l'APK réel OPSynergy 17.20.11 (docs/KMS-PROTO.md §3/§7) :
`com.oplus.linker.pc.cast.socket.MessageCrypto` et
`com.oplus.linker.keymouselink.socket.MessageCrypto` : clé = SHA-256(mot de
passe UTF-8)[:16], corps = IV(12) || AES-128-GCM (tag 16, `GCMParameterSpec(128,
iv)`, pas d'AAD), validation `testData` = base64(AES-GCM("1234abcd")), flag 0x1.
Chiffrés en session validée : `INJECT` (3), `MOVE_IN` (2), `CAST_APP_MESSAGE`
(7) ; heartbeat (4/5), `SYN_INFO` (1), `DEVICE_ID_SYNC` (6) et `KEEP_ALIVE`
(100) restent en clair. `AesGcmCodec` n'est plus une hypothèse.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import struct
import time
from typing import Any, Callable, Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = 0xAB12
VERSION = 1
HEADER_SIZE = 24
MAX_BODY = 1048576
DEFAULT_PORT = 36931
DEFAULT_POINTER_PORT = 36932
SESSION_TEST_DATA = "1234abcd"

FLAG_ENCRYPTED = 1

EV_SYN_INFO = 1
EV_MOVE_IN = 2
EV_INJECT = 3
EV_HEARTBEAT_REQ = 4
EV_HEARTBEAT_RESP = 5
EV_DEVICE_ID_SYNC = 6
EV_CAST_APP_MESSAGE = 7
EV_KEEP_ALIVE = 100

EVENT_NAMES = {
    EV_SYN_INFO: "SYN_INFO",
    EV_MOVE_IN: "MOVE_IN_REQ",
    EV_INJECT: "INJECT_REQ",
    EV_HEARTBEAT_REQ: "HEARTBEAT_REQ",
    EV_HEARTBEAT_RESP: "HEARTBEAT_RESP",
    EV_DEVICE_ID_SYNC: "DEVICE_ID_SYNC",
    EV_CAST_APP_MESSAGE: "CAST_APP_MESSAGE",
    EV_KEEP_ALIVE: "KEEP_ALIVE",
}

PLATFORM_MAC = 1
PLATFORM_WINDOWS = 2

# Événements chiffrés (flags & 1) quand le codec a validé `testData` :
# KmsInputManager.sendMsgToPeer(msg, true) pour INJECT/MOVE_IN, et
# CastSocketInputHost.sendInputServiceJson pour CAST_APP_MESSAGE (event 7).
ENCRYPTED_EVENTS = (EV_INJECT, EV_MOVE_IN, EV_CAST_APP_MESSAGE)

# Dialecte cast (`CastHandlePcInject.handlePcInputMessage`)
CAST_KEY = 3
CAST_MAC_MODIFIER = 7
CAST_MAC_CAPS = 8

# Dialecte pointeur KMS (`KmsHandlePcInject.handlePcInputMessage`)
MOUSE_MOVE = 0
MOUSE_CLICK = 1
MOUSE_DRAG = 2
KEY_EVENT = 3
MOUSE_ZOOM = 4
MOUSE_SCROLL = 5
MAC_MODIFIER = 7
MAC_CAPS = 8
MULTI_GESTURE = 9

ZOOM_PHASE_DOWN = 1
ZOOM_PHASE_MOVE = 4
ZOOM_PHASE_UP = 8

SCROLL_PHASE_MOVE = 2

INPUT_TYPE_MOTION_ABS = 1
INPUT_TYPE_MOTION_REL = 2
INPUT_TYPE_KEY = 3

ACT_DOWN = 0
ACT_UP = 1
ACT_MOVE = 2

EDGE_MARGIN = 13
MIN_MOVE_INTERVAL_MS = 8

WINDOWS_VK = {
    "back": 27, "escape": 27, "enter": 13, "return": 13, "tab": 9,
    "space": 32, "del": 8, "backspace": 8, "delete": 46, "insert": 45,
    "home": 36, "end": 35, "pageup": 33, "pagedown": 34,
    "up": 38, "down": 40, "left": 37, "right": 39,
    "shift": 160, "ctrl": 162, "control": 162, "alt": 164, "meta": 91,
    "caps": 20, "capslock": 20,
}
ANDROID_ONLY_KEYS = ("home", "recents", "app_switch", "menu", "volume_up",
                     "volume_down", "power", "wakeup", "sleep", "notification",
                     "search")

_VK_TEXT = {chr(c): c for c in range(0x30, 0x3A)}
_VK_TEXT.update({chr(c): c for c in range(0x41, 0x5B)})
_VK_TEXT.update({" ": 0x20, ".": 0xBE, ",": 0xBC, "-": 0xBD, "=": 0xBB,
                 "/": 0xBF, ";": 0xBA, "'": 0xDE, "[": 0xDB, "]": 0xDD,
                 "\\": 0xDC, "`": 0xC0, "\n": 0x0D, "\t": 0x09})

# Disposition AZERTY (fr) : caractère -> (code VK de la touche *physique*
# QWERTY du téléphone, majuscule requise). Le tél applique sa carte clavier
# au code Linux injecté ; `VK_Q` produit 'a', `VK_A` produit 'q', etc.
_VK_FR = {
    "a": 81, "z": 87, "e": 69, "r": 82, "t": 84, "y": 89, "u": 85,
    "i": 73, "o": 79, "p": 80, "q": 65, "s": 83, "d": 68, "f": 70,
    "g": 71, "h": 72, "j": 74, "k": 75, "l": 76, "m": 186,
    "w": 90, "x": 88, "c": 67, "v": 86, "b": 66, "n": 78,
    "&": 49, "é": 50, "è": 55, "ç": 57, "à": 48, "ù": 222,
    " ": 32, ",": 77, ";": 188, ":": 190, "!": 191, ")": 189,
    "(": 53, '"': 51, "'": 52, "_": 56, "-": 54, "=": 187,
    "\n": 13, "\t": 9,
}
_VK_FR_SHIFT = {
    "1": 49, "2": 50, "3": 51, "4": 52, "5": 53, "6": 54, "7": 55,
    "8": 56, "9": 57, "0": 48, ".": 188, "/": 190, "?": 77, "+": 187,
    "°": 189,
}


class KmsError(ValueError):
    pass


class KmsProtocolError(KmsError):
    pass


class KmsCryptoError(KmsError):
    pass


class KmsDialectError(KmsError):
    pass


class KmsNotConnected(KmsError):
    pass


# --------------------------------------------------------------------- codec
def _body_bytes(body: Any) -> bytes:
    if body is None:
        return b""
    if isinstance(body, (bytes, bytearray, memoryview)):
        return bytes(body)
    if isinstance(body, str):
        return body.encode("utf-8")
    return json.dumps(body, separators=(",", ":")).encode("utf-8")


def frame(event_type: int, body: Any = b"", *, sequence: int = 0,
          flags: int = 0, timestamp: Optional[int] = None) -> bytes:
    """Trame `MessageProtocol.Message.toBytes()` (en-tête 24 o. BE + corps)."""
    payload = _body_bytes(body)
    if len(payload) > MAX_BODY:
        raise KmsProtocolError(f"corps trop long ({len(payload)} > {MAX_BODY})")
    stamp = int(time.time() * 1000) if timestamp is None else int(timestamp)
    return (struct.pack(">HBBHI", MAGIC, VERSION, int(event_type) & 0xFF,
                        int(flags) & 0xFFFF, len(payload))
            + struct.pack(">HIQ", 0, int(sequence) & 0xFFFFFFFF, stamp)
            + payload)


def parse_header(raw: bytes) -> dict:
    if len(raw) != HEADER_SIZE:
        raise KmsProtocolError(f"en-tête de {len(raw)} octets (attendu {HEADER_SIZE})")
    (magic, version, event_type, flags, length, reserved, sequence,
     stamp) = struct.unpack(">HBBHIHIQ", raw)
    if magic != MAGIC:
        raise KmsProtocolError(f"magic 0x{magic:04X} (attendu 0x{MAGIC:04X})")
    if length > MAX_BODY:
        raise KmsProtocolError(f"length {length} > MAX_MESSAGE_LENGTH {MAX_BODY}")
    return {"magic": magic, "version": version, "event_type": event_type,
            "flags": flags, "length": length, "reserved": reserved,
            "sequence": sequence, "timestamp": stamp}


def parse_frame(raw: bytes) -> dict:
    """Décode une trame complète (en-tête + corps) ; `json` si corps JSON."""
    if len(raw) < HEADER_SIZE:
        raise KmsProtocolError(f"trame trop courte ({len(raw)} o.)")
    head = parse_header(raw[:HEADER_SIZE])
    body = raw[HEADER_SIZE:]
    if len(body) != head["length"]:
        raise KmsProtocolError(
            f"corps de {len(body)} o. (length annoncé {head['length']})")
    parsed = None
    if body:
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            parsed = None
    return {**head, "body": body, "json": parsed}


async def read_frame(reader: asyncio.StreamReader) -> tuple[dict, bytes]:
    raw = await reader.readexactly(HEADER_SIZE)
    head = parse_header(raw)
    body = (await reader.readexactly(head["length"])) if head["length"] else b""
    return head, body


# ---------------------------------------------------------- crypto (MessageCrypto)
class PlaintextCodec:
    """Session sans mot de passe : `run plaintext` (chemin établi 17.x)."""

    name = "plaintext"
    supports_encryption = False
    encryption_ready = False

    def encode(self, body: bytes, *, encrypt: bool = False) -> tuple[bytes, int]:
        if encrypt:
            raise KmsCryptoError("chiffrement demandé sans clé de session")
        return body, 0

    def decode(self, body: bytes, flags: int) -> bytes:
        if flags & FLAG_ENCRYPTED:
            raise KmsCryptoError(
                "corps chiffré reçu (flags&1) sans clé de session validée")
        return body


def key_from_password(password: str) -> bytes:
    """`MessageCrypto.generateKeyFromPassword` : SHA-256(UTF-8)[:16]."""
    if not password:
        raise KmsCryptoError("mot de passe vide : pas de clé de session")
    return hashlib.sha256(password.encode("utf-8")).digest()[:16]


_key_from_password_sha256 = key_from_password


class AesGcmCodec:
    """`MessageCrypto` exact de l'APK 17.20.11 (`pc.cast.socket` + `keymouselink.socket`).

    Preuves (`MessageCrypto.java`, classes6 / classes2) :
      * `generateKeyFromPassword` = `Arrays.copyOf(SHA-256(pwd UTF-8), 16)` ;
      * `encryptBody` = IV 12 o. aléatoire || `AES/GCM/NoPadding` (tag 128 bits,
        `GCMParameterSpec(128, iv)`, aucune AAD) ; sortie > 28 octets exigée ;
      * `decryptBody` : IV = 12 premiers octets, corps >= 28 o. ; résultat vide
        refusé (retourne l'original) ;
      * `validatePeerEncryption(data, key, "1234abcd")` : succès si
        `encryptionMatch` (rechiffrement du clair avec l'IV extrait == data) ET
        `decryptionMatch` (déchiffrement == clair) ;
      * `setSessionEncryptionParams(randomPwd, testData)` (cast) et
        `extractPeerEncryptInfo` (pointeur) n'activent le chiffrement que si
        `randomPwd` ET `testData` sont non vides et valides, sinon clair.
    """

    name = "aes-gcm"
    supports_encryption = True

    def __init__(self, password: str, *, test_data: str = "",
                 key_derivation: Optional[Callable[[str], bytes]] = None) -> None:
        if not password:
            raise KmsCryptoError("mot de passe vide : pas de clé de session")
        derive = key_derivation or key_from_password
        key = bytes(derive(password))
        if len(key) != 16:
            raise KmsCryptoError(f"clé dérivée de {len(key)} o. (16 attendus)")
        self.password = password
        self.key = key
        self.validated = bool(test_data) and self.validate_peer_encryption(test_data)

    @property
    def encryption_ready(self) -> bool:
        return self.validated

    def encrypt_body_with_iv(self, body: bytes, iv: bytes) -> bytes:
        """`MessageCrypto.encryptBodyWithIV` : `iv(12) || AES-GCM(body)`."""
        if len(iv) != 12:
            raise KmsCryptoError(f"IV de {len(iv)} o. (12 attendus)")
        if not body:
            raise KmsCryptoError("corps vide : MessageCrypto ne chiffre pas 0 o.")
        return bytes(iv) + AESGCM(self.key).encrypt(bytes(iv), body, None)

    def encrypt_body(self, body: bytes) -> bytes:
        return self.encrypt_body_with_iv(body, os.urandom(12))

    def decrypt_body(self, body: bytes) -> bytes:
        if len(body) < 12 + 16:
            raise KmsCryptoError(f"corps chiffré trop court ({len(body)} o.)")
        plain = AESGCM(self.key).decrypt(body[:12], body[12:], None)
        if not plain:
            raise KmsCryptoError("déchiffrement vide")
        return plain

    def encode(self, body: bytes, *, encrypt: bool = False) -> tuple[bytes, int]:
        if not encrypt:
            return body, 0
        if not self.validated:
            raise KmsCryptoError("chiffrement non validé (testData absent/invalide)")
        return self.encrypt_body(body), FLAG_ENCRYPTED

    def decode(self, body: bytes, flags: int) -> bytes:
        if not (flags & FLAG_ENCRYPTED):
            return body
        if not self.validated:
            raise KmsCryptoError("corps chiffré mais chiffrement non validé")
        try:
            return self.decrypt_body(body)
        except Exception as exc:  # noqa: BLE001 — tag GCM invalide
            raise KmsCryptoError(f"déchiffrement échoué : {exc!r}") from None

    def make_test_data(self) -> str:
        return base64.b64encode(
            self.encrypt_body(SESSION_TEST_DATA.encode("utf-8"))).decode("ascii")

    def validate_peer_encryption(self, test_data_b64: str) -> bool:
        """`MessageCrypto.validatePeerEncryption(data, key, "1234abcd")`."""
        try:
            raw = base64.b64decode(test_data_b64, validate=True)
        except Exception:  # noqa: BLE001
            return False
        if len(raw) < 28:
            return False
        iv, ciphertext = raw[:12], raw[12:]
        try:
            plain = AESGCM(self.key).decrypt(iv, ciphertext, None)
            if plain != SESSION_TEST_DATA.encode("utf-8"):
                return False
            return self.encrypt_body_with_iv(plain, iv) == raw
        except Exception:  # noqa: BLE001
            return False


def codec_from_env(environ: Optional[dict] = None):
    env = os.environ if environ is None else environ
    mode = (env.get("DSP_KMS_CRYPTO") or "plaintext").strip().lower()
    if mode in ("aes-gcm", "aes-gcm-candidate", "candidate", "verified"):
        password = env.get("DSP_KMS_PASSWORD") or ""
        test_data = env.get("DSP_KMS_TEST_DATA") or ""
        if not password:
            raise KmsCryptoError("DSP_KMS_CRYPTO demandé sans DSP_KMS_PASSWORD")
        codec = AesGcmCodec(password, test_data=test_data)
        if not codec.validated:
            raise KmsCryptoError(
                "DSP_KMS_TEST_DATA absent ou invalide : attendu "
                "base64(AES-GCM('1234abcd')) chiffré avec DSP_KMS_PASSWORD "
                "(le téléphone exige randomPwd + testData valides)")
        return codec
    return PlaintextCodec()


# ------------------------------------------------------------- corps JSON
def body_device_id(device_id: str = "oconnect_linux",
                   support_encrypt: int = 0) -> dict:
    return {"deviceid": str(device_id), "supportEncrypt": int(support_encrypt)}


def body_resolution(width: int = 1272, height: int = 2772,
                    density: float = 0.0) -> dict:
    return {"sync_t": "resolution", "width": int(width), "height": int(height),
            "density": float(density)}


def body_arrange(direction: int = 3, count: int = 1) -> dict:
    return {"sync_t": "arrange", "count": int(count), "direction": int(direction)}


def body_heartbeat(heartbeat_id: Optional[int] = None) -> dict:
    return {"heartbeat_id": int(time.time() * 1000) if heartbeat_id is None
            else int(heartbeat_id)}


def vk_code(keycode) -> int:
    if isinstance(keycode, bool):
        raise KmsDialectError(f"touche invalide : {keycode!r}")
    if isinstance(keycode, int):
        return keycode
    name = str(keycode).strip().lower()
    if name in WINDOWS_VK:
        return WINDOWS_VK[name]
    raise KmsDialectError(
        f"touche {keycode!r} sans code Windows VK (touches Android pures : "
        f"{', '.join(ANDROID_ONLY_KEYS)} ; utiliser three_finger pour HOME/BACK)")


def kms_layout(layout: Optional[str] = None) -> str:
    name = str(layout or os.environ.get("DSP_KMS_LAYOUT") or "us").strip().lower()
    if name in ("us", "qwerty", "en", "en-us"):
        return "us"
    if name in ("fr", "azerty", "fr-fr", "fr_fr", "french", "français",
                "francais"):
        return "fr"
    raise KmsDialectError(
        f"disposition clavier KMS inconnue : {name!r} (us, fr)")


def text_vk_events(text: str,
                   layout: Optional[str] = None) -> list[tuple[int, bool]]:
    """Caractères -> suites (code VK, majuscule) selon la disposition du tél."""
    name = kms_layout(layout)
    events: list[tuple[int, bool]] = []
    for char in str(text):
        if name == "fr":
            if "A" <= char <= "Z":
                code = _VK_FR.get(char.lower())
                if code is not None:
                    events.append((code, True))
                    continue
            elif char in _VK_FR:
                events.append((_VK_FR[char], False))
                continue
            elif char in _VK_FR_SHIFT:
                events.append((_VK_FR_SHIFT[char], True))
                continue
        else:
            if "A" <= char <= "Z":
                events.append((ord(char), True))
                continue
            code = _VK_TEXT.get(char)
            if code is None and char.isalpha():
                code = _VK_TEXT.get(char.upper())
            if code is not None:
                events.append((code, False))
                continue
        raise KmsDialectError(
            f"caractère non supporté par le clavier VK ({name}) : {char!r}")
    return events


def text_vk(text: str, layout: Optional[str] = None) -> list[int]:
    return [code for code, _shift in text_vk_events(text, layout)]


def cast_body_key(keycode, pressed: bool = True, platform: int = PLATFORM_WINDOWS,
                  modifier: int = 0, display_id: Optional[int] = None) -> dict:
    body = {"type": CAST_KEY, "pressed": bool(pressed),
            "keyCode": vk_code(keycode), "platform": int(platform),
            "modifier": int(modifier)}
    if display_id is not None:
        body["displayId"] = int(display_id)
    return body


def body_key(keycode, platform: int = PLATFORM_WINDOWS, pressed: bool = True,
             modifier: int = 0) -> dict:
    return {"type": KEY_EVENT, "keyCode": vk_code(keycode),
            "platform": int(platform), "pressed": bool(pressed),
            "modifier": int(modifier)}


def cast_body_mac_modifier(flags: int) -> dict:
    return {"type": CAST_MAC_MODIFIER, "flags": int(flags)}


def cast_body_mac_caps() -> dict:
    return {"type": CAST_MAC_CAPS}


def body_move_in(pct_x: float, pct_y: float) -> dict:
    return {"pctX": float(pct_x), "pctY": float(pct_y)}


def body_click(button_type: int = 0, pressed: bool = True) -> dict:
    return {"type": MOUSE_CLICK, "buttonType": int(button_type),
            "pressed": bool(pressed)}


def body_mouse_move(delta_x: int, delta_y: int) -> dict:
    return {"type": MOUSE_MOVE, "deltaX": int(delta_x), "deltaY": int(delta_y)}


def body_mouse_drag(delta_x: int, delta_y: int) -> dict:
    return {"type": MOUSE_DRAG, "deltaX": int(delta_x), "deltaY": int(delta_y)}


def body_scroll(delta_x: int = 0, delta_y: int = 0, *,
                platform: int = PLATFORM_WINDOWS, continuous: bool = False,
                scroll_phase: int = SCROLL_PHASE_MOVE,
                momentum_phase: int = 0) -> dict:
    return {"type": MOUSE_SCROLL, "deltaX": int(delta_x),
            "deltaY": int(delta_y), "platform": int(platform),
            "isContinuous": bool(continuous), "scrollPhase": int(scroll_phase),
            "momentumPhase": int(momentum_phase)}


def body_zoom(magnification: float, phase: int) -> dict:
    return {"type": MOUSE_ZOOM, "magnification": float(magnification),
            "phase": int(phase)}


def body_multi_touch(touches) -> dict:
    return {"type": MULTI_GESTURE,
            "touches": [{"x": float(t[0]), "y": float(t[1]),
                         "phase": int(t[2]) if len(t) > 2 else 0}
                        for t in touches]}


def decode_inject(body: dict) -> dict:
    """Classe un corps `INJECT` reçu **du** téléphone (motion / clé)."""
    if not isinstance(body, dict):
        return {"kind": "unknown", "body": body}
    kind = int(body.get("type", 0))
    if kind == INPUT_TYPE_MOTION_ABS or kind == INPUT_TYPE_MOTION_REL:
        pts = body.get("pts")
        if not isinstance(pts, list):
            raise KmsDialectError("motion sans `pts`")
        return {"kind": "motion", "input_type": kind,
                "action": int(body.get("act", 0)),
                "points": [{"pt_id": int(p.get("pt_id", 0)),
                            "tool_t": int(p.get("tool_t", 0)),
                            "x": float(p.get("x", 0.0)),
                            "y": float(p.get("y", 0.0))} for p in pts]}
    if kind == INPUT_TYPE_KEY and "key_c" in body:
        return {"kind": "key", "key_code": int(body["key_c"]),
                "action": int(body.get("act", 0)),
                "meta_state": int(body.get("meta_s", 0))}
    return {"kind": "unknown", "body": body}


# ------------------------------------------------------------ databus armement
def input_service_body(port: int, local_ip: str, display_id: int = -1,
                       event_type: str = "connect", random_pwd: str = "",
                       test_data: str = "") -> dict:
    body = {"kms_socket_port": int(port), "local_ip": str(local_ip),
            "display_id": int(display_id), "event_type": str(event_type)}
    if random_pwd:
        body["randomPwd"] = str(random_pwd)
    if test_data:
        body["testData"] = str(test_data)
    return body


def cast_message(msg_cmd: str, msg_body: Any = "", msg_type: int = 0,
                 msg_value: int = 0, client_id: int = 0,
                 msg_desc: Any = None) -> dict:
    return {"msg_type": int(msg_type), "msg_desc": msg_desc,
            "msg_body": (msg_body if isinstance(msg_body, str)
                         else json.dumps(msg_body, separators=(",", ":"))),
            "msg_value": int(msg_value), "client_id": int(client_id),
            "msg_cmd": str(msg_cmd)}


def input_service_message(local_ip: str, port: int, display_id: int = -1,
                          event_type: str = "connect", random_pwd: str = "",
                          test_data: str = "") -> dict:
    """`CastMessage` (msg_type 61) dont `msg_body` porte le JSON `kms_socket_port`."""
    body = input_service_body(port, local_ip, display_id, event_type,
                              random_pwd, test_data)
    return cast_message("input_service", body, msg_type=61)


def input_service_payload(local_ip: str, port: int, display_id: int = -1,
                          event_type: str = "connect", random_pwd: str = "",
                          test_data: str = "") -> dict:
    msg = input_service_message(local_ip, port, display_id, event_type,
                                random_pwd, test_data)
    return {"key": "input_service",
            "value": json.dumps(msg, separators=(",", ":"))}


def kms_link_sync(local_ip: str, socket_port: int, local_device_id: str,
                  remote_device_id: str, *, phone_ip: str = "",
                  local_device_name: str = "oconnect_linux",
                  remote_device_name: str = "phone",
                  random_pwd: str = "", test_data: str = "",
                  pc_device_type: int = 1,
                  phone_device_type: int = 8) -> dict:
    """`KmsMsgSyncImpl.KmsLinkSync` (snake_case, `version` en chaîne).

    Côté téléphone (`KmsInputManager.onKmsConnected` + `convertToKmsDeviceType`) :
    `remote_*` = le téléphone lui-même (type 8 → PHONE 1 ; son IP, son id),
    `local_*` = le PC (type 1 = Windows/Linux → PC_WIN 10 ; 0 = Mac → PC_MAC 11 ;
    IP/id du PC). `local_ip` doit être une IP numérique et `remote_device_id`
    non nul, sinon `onKmsConnected` échoue. PC type 10/11 ⇒
    `shouldBeSocketServer(peer PC) == false` ⇒ le téléphone est client TCP vers
    `local_ip:socket_port`.
    """
    return {
        "remote_device_type": int(phone_device_type),
        "local_device_type": int(pc_device_type),
        "remote_device_ip": str(phone_ip),
        "local_ip": str(local_ip),
        "version": "1",
        "mode": 0,
        "local_device_id": str(local_device_id).lower(),
        "remote_device_id": str(remote_device_id).lower(),
        "local_device_name": str(local_device_name),
        "remote_device_name": str(remote_device_name),
        "connection_type": 0,
        "socket_port": int(socket_port),
        "randomPwd": str(random_pwd),
        "testData": str(test_data),
    }


def kms_message(msg_cmd: str = "pc_device_info", msg_body: Any = None,
                *, msg_type: int = 0, msg_value: int = 0,
                client_id: int = 0) -> dict:
    return {"client_id": int(client_id),
            "msg_body": (msg_body if isinstance(msg_body, str)
                         else json.dumps(msg_body, separators=(",", ":"))),
            "msg_cmd": str(msg_cmd), "msg_type": int(msg_type),
            "msg_value": int(msg_value)}


def kms_ability_payload(local_ip: str, socket_port: int, local_device_id: str,
                        remote_device_id: str, *, phone_ip: str = "",
                        local_device_name: str = "oconnect_linux",
                        remote_device_name: str = "phone",
                        random_pwd: str = "", test_data: str = "",
                        pc_device_type: int = 1,
                        phone_device_type: int = 8) -> dict:
    link = kms_link_sync(local_ip, socket_port, local_device_id, remote_device_id,
                         phone_ip=phone_ip, local_device_name=local_device_name,
                         remote_device_name=remote_device_name,
                         random_pwd=random_pwd, test_data=test_data,
                         pc_device_type=pc_device_type,
                         phone_device_type=phone_device_type)
    return {"key": "kms_ability_sync",
            "value": json.dumps(kms_message("pc_device_info", link),
                                separators=(",", ":"))}


def key_events_payload(text: str) -> dict:
    """Texte IME 17.x : `Oplus_Cast` clé `key_events` (dispatch 23, TYPE_COMMIT_TEXT).

    `CastDbsReceiver` route par la clé databus (`CastDispatchMessage`
    `key_events` → 23), `InputServiceManager.execute(23)` poste
    `CastMessage(23, null, msg_body, 0, 0)` sur l'EventBus ; `CastInputService`
    `onReceiveMsg(msg_type=23)` fait `commitText(msg_body)`.
    """
    msg = {"msg_type": 23, "msg_desc": None, "msg_body": str(text),
           "msg_value": 0, "client_id": 0, "msg_cmd": ""}
    return {"key": "key_events", "value": json.dumps(msg, separators=(",", ":"))}


def decode_cast_app_message(payload: Any) -> dict:
    """`CastMessage` reçu en `CAST_APP_MESSAGE` (event 7, tél→PC).

    `CastInputService.sendInputCmdToPC` (17.20.11) émet sur ce canal
    `CastMessage{msg_type:0, msg_cmd:<cmd>, msg_body:"<int en chaîne>",
    msg_value:<displayId>, client_id:<InputServiceUtil.getClientId(displayId)>}`
    avec `msg_cmd` ∈ `enable_key_event` (body `1`), `synergy_pc_update_cursor_
    position` (body = position encodée), `synergy_pc_input_mode_start|stop`
    (body `3168`).
    """
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return {"raw": payload}
    if not isinstance(payload, dict):
        return {"raw": payload}
    return {
        "msg_cmd": str(payload.get("msg_cmd") or ""),
        "msg_body": payload.get("msg_body"),
        "msg_value": payload.get("msg_value", 0),
        "client_id": payload.get("client_id", 0),
        "msg_type": payload.get("msg_type", 0),
    }


# ----------------------------------------------------------------- serveur TCP
class _KmsPeer:
    def __init__(self, server: "KmsInputServer", channel: str,
                 reader: asyncio.StreamReader,
                 writer: asyncio.StreamWriter) -> None:
        self.server = server
        self.channel = channel
        self.reader = reader
        self.writer = writer
        peer = writer.get_extra_info("peername") or ("?", 0)
        self.peer = f"{peer[0]}:{peer[1]}"
        self.connected_at = time.time()
        self.sequence = 0
        self.tx = 0
        self.rx = 0
        self.rx_types: list[int] = []
        self.device_id = ""
        self.support_encrypt = 0
        self.syn_info: list[dict] = []
        self.cast_app_messages: list[Any] = []
        self.hello_sent = False
        self.closed = False
        self._hellos: list[tuple[int, Any]] = []

    async def send(self, event_type: int, body: Any = b"", *,
                   encrypt: Optional[bool] = None) -> int:
        if self.closed:
            raise KmsNotConnected(f"lien KMS {self.channel} fermé")
        payload = _body_bytes(body)
        codec = self.server.codec
        if encrypt is None:
            encrypt = bool(codec.encryption_ready
                           and event_type in ENCRYPTED_EVENTS)
        try:
            payload, flags = codec.encode(payload, encrypt=encrypt)
        except KmsCryptoError:
            if encrypt:
                raise
            payload, flags = payload, 0
        self.sequence += 1
        raw = frame(event_type, payload, sequence=self.sequence, flags=flags)
        self.writer.write(raw)
        await self.writer.drain()
        self.tx += 1
        return self.sequence

    async def send_hellos(self) -> None:
        if self.hello_sent:
            return
        self.hello_sent = True
        support = 1 if self.server.codec.encryption_ready else 0
        hellos = [(EV_SYN_INFO, body_resolution(self.server.width,
                                                self.server.height,
                                                self.server.density))]
        if self.channel == "pointer":
            # KmsInputManager.onMessageReceived ne traite que les events 1..5 :
            # pas de DEVICE_ID_SYNC (6) ici (le tél logue « message type error »).
            hellos.append((EV_SYN_INFO, body_arrange(3, 1)))
        else:
            # CastSocketInputHost : le PC répond DEVICE_ID_SYNC (6) ; l'event 1
            # est ignoré par le host cast du tél (capture live 17.7.30).
            hellos.append((EV_DEVICE_ID_SYNC, body_device_id(self.server.device_id_name,
                                                             support)))
        for event_type, body in hellos:
            await self.send(event_type, body, encrypt=False)
        self.server.log(f"hello KMS {self.channel} -> {self.peer} "
                        f"({', '.join(EVENT_NAMES.get(e, str(e)) for e, _ in hellos)})")
        self.server._event("hello", {
            "channel": self.channel, "peer": self.peer,
            "frames": [EVENT_NAMES.get(e, str(e)) for e, _ in hellos]})

    async def run(self) -> None:
        self.server.log(f"téléphone connecté KMS {self.channel} depuis {self.peer}")
        self.server._event("connected", {"channel": self.channel,
                                         "peer": self.peer})
        try:
            while True:
                head, raw_body = await read_frame(self.reader)
                self.rx += 1
                self.rx_types = (self.rx_types + [head["event_type"]])[-40:]
                try:
                    body = self.server.codec.decode(raw_body, head["flags"])
                except KmsCryptoError as exc:
                    self.server.log(f"KMS {self.channel} {self.peer} : trame "
                                    f"chiffrée ignorée ({exc})")
                    self.server._event("drop_encrypted", {
                        "channel": self.channel, "peer": self.peer,
                        "type": head["event_type"]})
                    continue
                payload: Any = body
                if body:
                    try:
                        payload = json.loads(body.decode("utf-8"))
                    except (ValueError, UnicodeDecodeError):
                        payload = body.decode("utf-8", "replace")
                if not self.hello_sent:
                    await self.send_hellos()
                await self.server.dispatch(self, head, payload, body)
        except (asyncio.IncompleteReadError, ConnectionError, OSError) as exc:
            self.server.log(f"lien KMS {self.channel} {self.peer} rompu ({exc!r})")
        except KmsProtocolError as exc:
            self.server.log(f"trame KMS {self.channel} illisible ({exc}) — fermeture")
            self.server._event("protocol_error", {"channel": self.channel,
                                                  "peer": self.peer,
                                                  "error": str(exc)})
        finally:
            self.close()
            self.server._peer_closed(self)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self.writer.close()
        except Exception:  # noqa: BLE001
            pass


class KmsInputServer:
    """Deux sockets TCP KMS (cast + pointeur) et API de contrôle PC -> tél."""

    def __init__(self, *, host: str = "0.0.0.0", port: int = DEFAULT_PORT,
                 pointer_port: int = DEFAULT_POINTER_PORT,
                 local_ip: str = "", device_id: str = "oconnect_linux",
                 device_id_name: str = "oconnect_linux",
                 width: int = 1272, height: int = 2772,
                 density: float = 3.5,
                 codec: Optional[Any] = None,
                 log: Optional[Callable[[str], None]] = None,
                 on_event: Optional[Callable[[str, dict], None]] = None,
                 enabled: bool = True) -> None:
        self.host = host
        self.port = int(port)
        self.pointer_port = int(pointer_port)
        self._requested_port = int(port)
        self._requested_pointer_port = int(pointer_port)
        self.local_ip = local_ip
        self.device_id = device_id
        self.device_id_name = device_id_name
        self.width = int(width)
        self.height = int(height)
        self.density = float(density)
        self.codec = codec or PlaintextCodec()
        self.log = log or (lambda _msg: None)
        self.on_event = on_event
        self.enabled = bool(enabled)
        self.events: list[dict] = []
        self._servers: list[asyncio.AbstractServer] = []
        self._peers: set[_KmsPeer] = set()
        self._current: dict[str, Optional[_KmsPeer]] = {"cast": None,
                                                        "pointer": None}
        self._cursor: Optional[tuple[float, float]] = None
        self._last_move = 0.0
        try:
            self.gain = float(os.environ.get("DSP_KMS_MOUSE_GAIN",
                                             os.environ.get("OCONNECT_INPUT_MOUSE_GAIN",
                                                            "2.0")))
        except ValueError:
            self.gain = 2.0
        self.display_id = -1

    # ------------------------------------------------------------- cycle de vie
    async def start(self) -> dict:
        if not self.enabled:
            self.log("KMS désactivé (DSP_KMS_ENABLE=0)")
            return {"cast": None, "pointer": None}
        bound: dict = {"cast": None, "pointer": None}
        for channel, req in (("cast", self._requested_port),
                             ("pointer", self._requested_pointer_port)):
            handler = (self._on_cast_conn if channel == "cast"
                       else self._on_pointer_conn)
            try:
                srv = await asyncio.start_server(handler, self.host, req)
            except OSError as exc:
                self.log(f"écoute KMS {channel} impossible sur "
                         f"{self.host}:{req} : {exc!r}")
                continue
            self._servers.append(srv)
            sockets = srv.sockets or []
            actual = sockets[0].getsockname()[1] if sockets else req
            if channel == "cast":
                self.port = actual
            else:
                self.pointer_port = actual
            bound[channel] = actual
            self.log(f"écoute KMS {channel} sur {self.host}:{actual} "
                     f"(codec={self.codec.name}, trame 0xAB12)")
        return bound

    async def stop(self) -> None:
        for peer in list(self._peers):
            peer.close()
        for srv in self._servers:
            srv.close()
            try:
                await srv.wait_closed()
            except Exception:  # noqa: BLE001
                pass
        self._servers.clear()
        self._peers.clear()
        self._current = {"cast": None, "pointer": None}

    # ------------------------------------------------------------- événements
    def _event(self, kind: str, body: dict) -> None:
        entry = {"event": kind, **body}
        self.events.append(entry)
        if len(self.events) > 256:
            del self.events[:128]
        if self.on_event is not None:
            try:
                self.on_event("kms", entry)
            except Exception:  # noqa: BLE001
                pass

    async def _on_cast_conn(self, reader: asyncio.StreamReader,
                            writer: asyncio.StreamWriter) -> None:
        await self._accept("cast", reader, writer)

    async def _on_pointer_conn(self, reader: asyncio.StreamReader,
                               writer: asyncio.StreamWriter) -> None:
        await self._accept("pointer", reader, writer)

    async def _accept(self, channel: str, reader: asyncio.StreamReader,
                      writer: asyncio.StreamWriter) -> None:
        peer = _KmsPeer(self, channel, reader, writer)
        self._peers.add(peer)
        self._current[channel] = peer
        await peer.run()

    def _peer_closed(self, peer: _KmsPeer) -> None:
        self._peers.discard(peer)
        if self._current.get(peer.channel) is peer:
            self._current[peer.channel] = None
            if peer.channel == "pointer":
                self._cursor = None
                self._last_move = 0.0
        self.log(f"lien KMS {peer.channel} fermé avec {peer.peer}")
        self._event("disconnected", {"channel": peer.channel,
                                     "peer": peer.peer,
                                     "rx": peer.rx, "tx": peer.tx})

    def peer(self, channel: str) -> Optional[_KmsPeer]:
        return self._current.get(channel)

    def close_links(self) -> int:
        """Ferme les liens KMS en cours (clavier/pointeur) et oublie l'état.

        Appelé à l'arrêt du cast : sans cast actif, le téléphone ne doit plus
        garder le mode « saisie PC » (clavier capturé par le PC).
        """
        peers = [peer for peer in self._peers if not peer.closed]
        for peer in peers:
            try:
                peer.close()
            except Exception:  # noqa: BLE001
                pass
        self._current = {"cast": None, "pointer": None}
        self._cursor = None
        self._last_move = 0.0
        return len(peers)

    def connected(self, channel: str) -> bool:
        peer = self._current.get(channel)
        return peer is not None and not peer.closed

    def _require(self, channel: str) -> _KmsPeer:
        peer = self.peer(channel)
        if peer is None or peer.closed:
            raise KmsNotConnected(
                f"canal KMS {channel} non connecté (armer avec input_service / "
                "kms_ability_sync et attendre la connexion du téléphone)")
        return peer

    # --------------------------------------------------- trames entrantes
    async def dispatch(self, peer: _KmsPeer, head: dict, payload: Any,
                       raw: bytes) -> None:
        event_type = head["event_type"]
        if event_type == EV_HEARTBEAT_REQ:
            hb = payload.get("heartbeat_id") if isinstance(payload, dict) else None
            await peer.send(EV_HEARTBEAT_RESP, body_heartbeat(hb), encrypt=False)
            self._event("heartbeat", {"channel": peer.channel,
                                      "peer": peer.peer,
                                      "heartbeat_id": hb})
            return
        if event_type == EV_DEVICE_ID_SYNC:
            if isinstance(payload, dict):
                peer.device_id = str(payload.get("deviceid") or "")
                try:
                    peer.support_encrypt = int(payload.get("supportEncrypt") or 0)
                except (TypeError, ValueError):
                    peer.support_encrypt = 0
            self._event("device_id_sync", {
                "channel": peer.channel, "peer": peer.peer,
                "deviceid": peer.device_id,
                "supportEncrypt": peer.support_encrypt})
            return
        if event_type == EV_MOVE_IN:
            self._event("move_in", {
                "channel": peer.channel, "peer": peer.peer,
                "pctX": payload.get("pctX") if isinstance(payload, dict) else None,
                "pctY": payload.get("pctY") if isinstance(payload, dict) else None,
                "body": payload})
            return
        if event_type == EV_SYN_INFO:
            if isinstance(payload, dict):
                peer.syn_info = (peer.syn_info + [payload])[-8:]
            self._event("syn_info", {"channel": peer.channel,
                                     "peer": peer.peer, "body": payload})
            return
        if event_type == EV_CAST_APP_MESSAGE:
            message = payload
            if isinstance(payload, str):
                try:
                    message = json.loads(payload)
                except ValueError:
                    message = payload
            decoded = decode_cast_app_message(message)
            peer.cast_app_messages = (peer.cast_app_messages + [message])[-32:]
            self.log(f"KMS CAST_APP_MESSAGE {peer.channel} {peer.peer} : {message}")
            self._event("cast_app_message", {"channel": peer.channel,
                                             "peer": peer.peer,
                                             "message": message,
                                             "decoded": decoded})
            return
        if event_type == EV_INJECT:
            decoded = payload
            if isinstance(payload, dict):
                try:
                    decoded = decode_inject(payload)
                except (KmsDialectError, ValueError, TypeError):
                    decoded = {"kind": "unknown", "body": payload}
            self._event("inject", {"channel": peer.channel, "peer": peer.peer,
                                   "message": decoded})
            return
        if event_type == EV_KEEP_ALIVE:
            self._event("keep_alive", {"channel": peer.channel,
                                       "peer": peer.peer})
            return
        self._event("message", {"channel": peer.channel, "peer": peer.peer,
                                "type": event_type, "body": payload})

    # -------------------------------------------------------------- état
    def state(self) -> dict:
        out = {}
        for channel in ("cast", "pointer"):
            peer = self.peer(channel)
            out[channel] = {
                "connected": bool(peer is not None and not peer.closed),
                "peer": peer.peer if peer else None,
                "rx": peer.rx if peer else 0,
                "tx": peer.tx if peer else 0,
                "rx_types": list(peer.rx_types) if peer else [],
                "device_id": peer.device_id if peer else "",
                "support_encrypt": peer.support_encrypt if peer else 0,
            }
        out.update({"port": self.port, "pointer_port": self.pointer_port,
                    "codec": self.codec.name,
                    "cursor": list(self._cursor) if self._cursor else None,
                    "gain": self.gain, "display_id": self.display_id,
                    "events": len(self.events)})
        return out

    # ----------------------------------------------------------- clavier
    async def send_key(self, keycode, pressed: bool = True, *,
                       modifier: int = 0, platform: int = PLATFORM_WINDOWS,
                       display_id: Optional[int] = None,
                       channel: Optional[str] = None) -> int:
        code = vk_code(keycode)
        if channel is None:
            channel = "cast" if self.connected("cast") else "pointer"
        if channel == "cast":
            body = cast_body_key(code, pressed, platform, modifier, display_id)
        else:
            body = body_key(code, platform, pressed, modifier)
        await self._require(channel).send(EV_INJECT, body)
        return code

    async def key(self, keycode, *, display_id: Optional[int] = None,
                  modifier: int = 0, pressed: Optional[bool] = None,
                  platform: int = PLATFORM_WINDOWS) -> int:
        """Touche (appui + relâchement si `pressed` est absent)."""
        code = vk_code(keycode)
        if pressed is None:
            await self.send_key(code, True, display_id=display_id,
                                modifier=modifier, platform=platform)
            await self.send_key(code, False, display_id=display_id,
                                modifier=modifier, platform=platform)
        else:
            await self.send_key(code, bool(pressed), display_id=display_id,
                                modifier=modifier, platform=platform)
        return code

    async def text(self, text: str, gap: float = 0.0, *,
                   display_id: Optional[int] = None,
                   layout: Optional[str] = None) -> list[int]:
        """Texte par touches VK (`INJECT type 3`) sur le canal cast sinon pointeur.

        La disposition (`DSP_KMS_LAYOUT`, `us` par défaut ou `fr` AZERTY)
        traduit chaque caractère en touche physique + Maj (VK 160) autour des
        caractères majuscules/ponctuations qui l'exigent.
        """
        name = kms_layout(layout)
        events = text_vk_events(text, layout=name)
        shift_code = WINDOWS_VK["shift"]
        for i, (code, shift) in enumerate(events):
            if shift:
                await self.send_key(shift_code, True, display_id=display_id)
            try:
                await self.send_key(code, True, display_id=display_id)
                await self.send_key(code, False, display_id=display_id)
            finally:
                if shift:
                    await self.send_key(shift_code, False, display_id=display_id)
            if gap and i + 1 < len(events):
                await asyncio.sleep(gap)
        self.log(f"texte KMS ({len(events)} touches VK, disposition {name})")
        return [code for code, _shift in events]

    # ----------------------------------------------------------- pointeur
    def _clamp_x(self, x: float) -> float:
        return min(max(float(x), EDGE_MARGIN), self.width - EDGE_MARGIN)

    def _clamp_y(self, y: float) -> float:
        return min(max(float(y), EDGE_MARGIN), self.height - EDGE_MARGIN)

    def point_px(self, *, x=None, y=None, fx=None, fy=None) -> tuple[float, float]:
        """Point en pixels du repère téléphone (`fx`/`fy` normalisés 0..1 ou `x`/`y`)."""
        if fx is not None or fy is not None:
            if fx is None or fy is None:
                raise KmsDialectError("fx et fy doivent être fournis ensemble")
            try:
                px, py = float(fx) * self.width, float(fy) * self.height
            except (TypeError, ValueError):
                raise KmsDialectError(f"fractions invalides: fx={fx!r} fy={fy!r}") from None
        else:
            if x is None or y is None:
                raise KmsDialectError("coordonnées requises : x/y ou fx/fy")
            try:
                px, py = float(x), float(y)
            except (TypeError, ValueError):
                raise KmsDialectError(f"pixels invalides: x={x!r} y={y!r}") from None
        return self._clamp_x(px), self._clamp_y(py)

    def cursor(self) -> Optional[tuple[float, float]]:
        return self._cursor

    async def move_in(self, x: float, y: float) -> tuple[float, float]:
        fx = min(max(float(x) / self.width, 0.0), 1.0)
        fy = min(max(float(y) / self.height, 0.0), 1.0)
        await self._require("pointer").send(
            EV_MOVE_IN, body_move_in(round(fx, 6), round(fy, 6)))
        self._cursor = (self._clamp_x(x), float(EDGE_MARGIN))
        return self._cursor

    async def _pace(self) -> None:
        wait = MIN_MOVE_INTERVAL_MS / 1000.0 - (time.monotonic() - self._last_move)
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_move = time.monotonic()

    async def move_by(self, dx: float, dy: float, *,
                      drag: bool = False) -> Optional[dict]:
        ddx = int(round(float(dx) / self.gain))
        ddy = int(round(float(dy) / self.gain))
        if not ddx and not ddy:
            return None
        await self._pace()
        body = (body_mouse_drag(ddx, ddy) if drag
                else body_mouse_move(ddx, ddy))
        await self._require("pointer").send(EV_INJECT, body)
        return body

    async def move_to(self, x: float, y: float, *,
                      drag: bool = False) -> tuple[float, float]:
        x, y = self._clamp_x(x), self._clamp_y(y)
        if self._cursor is None:
            await self.move_in(x, y)
        dx, dy = x - self._cursor[0], y - self._cursor[1]
        if dx or dy:
            await self.move_by(dx, dy, drag=drag)
            self._cursor = (x, y)
        return self._cursor

    async def move(self, x: float, y: float) -> tuple[float, float]:
        return await self.move_to(x, y)

    async def tap(self, x: float, y: float, display_id: Optional[int] = None) -> dict:
        """Tap : `MOVE_IN` + `INJECT type 0` (relatif) + clic gauche `type 1`."""
        if display_id is not None:
            self.display_id = int(display_id)
        cursor = await self.move_to(x, y)
        peer = self._require("pointer")
        await peer.send(EV_INJECT, body_click(0, True))
        await peer.send(EV_INJECT, body_click(0, False))
        return {"x": cursor[0], "y": cursor[1], "display_id": self.display_id}

    async def button(self, button_type: int = 0, pressed: bool = True) -> dict:
        """Bouton de souris tenu/relâché (`INJECT type 1`, 0=gauche 1=droit 2=milieu)."""
        button_type = int(button_type)
        if button_type not in (0, 1, 2):
            raise KmsDialectError(f"bouton souris invalide: {button_type}")
        body = body_click(button_type, bool(pressed))
        await self._require("pointer").send(EV_INJECT, body)
        return body

    async def click(self, *, x=None, y=None, fx=None, fy=None,
                    button_type: int = 0, pressed: Optional[bool] = None) -> dict:
        """Clic (appui+relâchement) ou appui/relâchement tenu, avec curseur placé si point fourni."""
        cursor = self.cursor()
        if any(value is not None for value in (x, y, fx, fy)):
            px, py = self.point_px(x=x, y=y, fx=fx, fy=fy)
            cursor = await self.move_to(px, py)
        if pressed is None:
            await self.button(button_type, True)
            await self.button(button_type, False)
            state = "click"
        else:
            await self.button(button_type, bool(pressed))
            state = "down" if pressed else "up"
        return {"x": cursor[0] if cursor else None,
                "y": cursor[1] if cursor else None,
                "button": int(button_type), "action": state}

    async def long_press(self, *, x=None, y=None, fx=None, fy=None,
                         duration_ms: int = 800, button_type: int = 0) -> dict:
        """Appui long : curseur placé, bouton tenu `duration_ms`, relâchement."""
        px, py = self.point_px(x=x, y=y, fx=fx, fy=fy)
        cursor = await self.move_to(px, py)
        await self.button(button_type, True)
        try:
            await asyncio.sleep(max(0, int(duration_ms)) / 1000.0)
        finally:
            await self.button(button_type, False)
        return {"x": cursor[0], "y": cursor[1], "ms": int(duration_ms)}

    async def drag(self, x1=None, y1=None, x2=None, y2=None, *,
                   fx1=None, fy1=None, fx2=None, fy2=None,
                   duration_ms: int = 600, hold_ms: int = 0,
                   button_type: int = 0, steps: Optional[int] = None) -> dict:
        """Glisser bouton tenu entre deux points (pixels ou fractions)."""
        px1, py1 = self.point_px(x=x1, y=y1, fx=fx1, fy=fy1)
        px2, py2 = self.point_px(x=x2, y=y2, fx=fx2, fy=fy2)
        steps = int(steps) if steps else max(1, int(duration_ms / 16))
        await self.move_to(px1, py1)
        await self.button(button_type, True)
        try:
            if hold_ms:
                await asyncio.sleep(max(0, int(hold_ms)) / 1000.0)
            await self._drag_path(px1, py1, px2, py2, duration_ms, steps)
        finally:
            await self.button(button_type, False)
        return {"from": [px1, py1], "to": [px2, py2],
                "ms": int(duration_ms), "hold_ms": int(hold_ms)}

    async def _drag_path(self, x1: float, y1: float, x2: float, y2: float,
                         duration_ms: int, steps: int) -> None:
        step_sleep = max(0, int(duration_ms)) / 1000.0 / max(1, steps)
        prev_x, prev_y = x1, y1
        for step in range(1, steps + 1):
            x = x1 + (x2 - x1) * step / steps
            y = y1 + (y2 - y1) * step / steps
            ddx = int(round((x - prev_x) / self.gain))
            ddy = int(round((y - prev_y) / self.gain))
            if ddx or ddy:
                await self._pace()
                await self._require("pointer").send(
                    EV_INJECT, body_mouse_drag(ddx, ddy))
            prev_x, prev_y = x, y
            if step_sleep:
                await asyncio.sleep(step_sleep)
        self._cursor = (x2, y2)

    async def swipe(self, x1: float, y1: float, x2: float, y2: float,
                    duration_ms: int = 300, steps: Optional[int] = None) -> dict:
        x1, y1 = self._clamp_x(x1), self._clamp_y(y1)
        x2, y2 = self._clamp_x(x2), self._clamp_y(y2)
        steps = steps or max(2, int(duration_ms / 16))
        await self.move_to(x1, y1)
        peer = self._require("pointer")
        await peer.send(EV_INJECT, body_click(0, True))
        await self._drag_path(x1, y1, x2, y2, duration_ms, steps)
        await peer.send(EV_INJECT, body_click(0, False))
        return {"from": [x1, y1], "to": [x2, y2], "ms": int(duration_ms)}

    async def scroll(self, delta_x: int = 0, delta_y: int = 0, *,
                     platform: int = PLATFORM_WINDOWS, continuous: bool = False,
                     scroll_phase: int = SCROLL_PHASE_MOVE,
                     momentum_phase: int = 0) -> dict:
        body = body_scroll(delta_x, delta_y, platform=platform,
                           continuous=continuous, scroll_phase=scroll_phase,
                           momentum_phase=momentum_phase)
        await self._require("pointer").send(EV_INJECT, body)
        return body

    async def zoom(self, magnification: float, phase: int) -> dict:
        body = body_zoom(magnification, phase)
        await self._require("pointer").send(EV_INJECT, body)
        return body

    async def pinch(self, magnification: float = 0.6, steps: int = 4,
                    gap_ms: int = 80) -> dict:
        per_step = float(magnification) / max(1, int(steps))
        await self.zoom(0.0, ZOOM_PHASE_DOWN)
        for _ in range(int(steps)):
            await asyncio.sleep(gap_ms / 1000.0)
            await self.zoom(per_step, ZOOM_PHASE_MOVE)
        await asyncio.sleep(gap_ms / 1000.0)
        await self.zoom(0.0, ZOOM_PHASE_UP)
        return {"magnification": float(magnification), "steps": int(steps)}

    async def three_finger(self, action: str = "home", duration_ms: int = 200,
                           steps: int = 11) -> dict:
        """Geste 3 doigts (`type 9`) : `home` / `recents` / `back` (Android)."""
        if action == "back":
            await self._require("pointer").send(EV_INJECT, body_multi_touch(
                [(0.4, 0.5, 1), (0.5, 0.5, 1), (0.6, 0.5, 1)]))
            await self._require("pointer").send(EV_INJECT, body_multi_touch([]))
            return {"action": action}
        if action not in ("home", "recents"):
            raise KmsDialectError(f"geste 3 doigts inconnu : {action!r}")
        travel, y0 = 0.55, 0.30
        start = time.monotonic()
        await self._require("pointer").send(EV_INJECT, body_multi_touch(
            [(0.4, y0, 1), (0.5, y0, 1), (0.6, y0, 1)]))
        for step in range(1, max(11, int(steps)) + 1):
            y = y0 + travel * step / float(max(11, int(steps)))
            await self._require("pointer").send(EV_INJECT, body_multi_touch(
                [(0.4, y, 0), (0.5, y, 0), (0.6, y, 0)]))
        remaining = duration_ms / 1000.0 - (time.monotonic() - start)
        if remaining > 0:
            await asyncio.sleep(remaining)
        await self._require("pointer").send(EV_INJECT, body_multi_touch([]))
        return {"action": action}


# ------------------------------------------------------- helpers d'armement
def env_port(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return int(raw.strip())
