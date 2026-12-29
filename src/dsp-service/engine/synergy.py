"""Serveur wss Synergy du PC (port 8080) et canal B `SynergyCmd` JSON.

Le plugin `opsynergy_plugin_pcconnection` du téléphone (`PcCastEngineService` →
`WebSocketScene` / `PCSynergyConnection`) ouvre `wss://<IP PC>:<port>` après avoir lu
le port Synergy dans la découverte/SYNC SCP (`SYNERGY_WSS_PORT`, défaut 8080). Le TLS
est validé contre le certificat patché côté téléphone (`SYNERGY_CERT` /
`SYNERGY_KEY`, défaut `${XDG_STATE_HOME:-~/.local/state}/oconnect/synergy_cert.pem` +
`synergy_key.pem`, paire auto-signée générée si absente ; l'ancien
`/tmp/synergy_cert.pem` reste utilisé s'il est présent).

Enveloppe des messages (JSON texte, `SynergyMessage` + `SynergyCmd`/`SynergyInfo`) :
    {"category":"synergy","msg_type":"cmd"|"info",
     "msg_body":{"cmd_type":...,"cmd_body":...,"cmd_value":-1}  (ou info_type/...)
     "noncestr":..., "signature":268435455, "src_role":"synergy", "timestamp":ms}
Le téléphone envoie `reqksc` puis ses commandes/infos ; on répond `rspksc` à
`reqksc`. Les commandes PC→tél du canal B (sens 17.x) sont émises par l'API
`SynergyServer.send_*` : `start_mirror`, `screen_status` (stop/pause), `file_transfer`
(`FileTransferCmdBody`), `key_events` (`KeyEventCmdBody`) et commandes d'appel
(`synergy_accept_phone`/`synergy_end_phone`/`synergy_ignore_phone`/
`synergy_respond_via_message`), `vdc_audio_enable`/`disable`, `clipboardstatus`,
`synergy_disconnect`.

Les réponses et infos reçues sont routées vers `on_cmd`/`on_info` (callbacks du
socle) ; `on_start_mirror` reste le déclencheur 14.x (info `start_mirror` du téléphone).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import ssl
import struct
import subprocess
import time
from typing import Callable, Optional

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
# Emplacement persistant (un /tmp, volatile, perdait le certificat à chaque redémarrage
# et le serveur ne démarrait plus) ; l'ancien /tmp reste utilisé s'il est présent.
_STATE_HOME = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
DEFAULT_CERT = os.path.join(_STATE_HOME, "oconnect", "synergy_cert.pem")
DEFAULT_KEY = os.path.join(_STATE_HOME, "oconnect", "synergy_key.pem")
LEGACY_CERT = "/tmp/synergy_cert.pem"
LEGACY_KEY = "/tmp/synergy_key.pem"
RSPKSC_BODY = "0" * 32
LOG_BODY_MAX = 120

CATEGORY = "synergy"
SRC_ROLE = "synergy"
SIGNATURE = 268435455

# SynergyCmd (com.oplus.linker.synergy.protocol.SynergyCmd, APK 17.20.11)
CMD_REQUEST_KSC = "reqksc"
CMD_RESPONSE_KSC = "rspksc"
CMD_START_MIRROR = "start_mirror"
CMD_START_MIRROR_RESULT = "start_mirror_result"
CMD_SCREEN_STATUS = "screen_status"
CMD_CLIPBOARD_STATUS = "clipboardstatus"
CMD_KEY_EVENTS = "key_events"
CMD_FILE_TRANSFER = "file_transfer"
CMD_VDC_AUDIO_ENABLE = "vdc_audio_enable"
CMD_VDC_AUDIO_DISABLE = "vdc_audio_disable"
CMD_DISCONNECT = "synergy_disconnect"
CMD_CLOSE_MIRAGE_WINDOW = "close_mirage_window"
CMD_OPEN_MIRAGE_WINDOW = "open_mirage_window"
CMD_MIRAGE_WINDOW = "mirageWindow"
CMD_WINDOW_STATE_CHANGED = "window_state_changed"
CMD_MINIMIZE_WINDOW = "minimize_window"
CMD_FILE_TRANSFER_MODE = "file_transfer_mode"
CMD_FILE_OPEN = "file_open"
CMD_SEND_FILE_TO_PC_RESULT = "sendfiletopcresult"
CMD_ENABLE_KEY_EVENT = "enable_key_event"

# KEY_CMD_* (traités par PCSynergyReceive comme `mCmdType` direct)
KEY_ACCEPT_PHONE = "synergy_accept_phone"
KEY_END_PHONE = "synergy_end_phone"
KEY_IGNORE_PHONE = "synergy_ignore_phone"
KEY_SMS_RESPOND = "synergy_respond_via_message"
KEY_NEED_PRIVACY_TOAST = "synergy_need_privacy_toast"
KEY_PRIVACY_TOAST_RESULT = "synergy_show_privacy_toast"
KEY_END_PHONE_RESULT = "synergy_end_phone_result"

# TYPE_INFO_* reçus du téléphone
INFO_START_MIRROR = "start_mirror"
INFO_VDC_AUDIO_ENABLE_RESULT = "vdc_audio_enable_result"
INFO_VDC_AUDIO_DISABLE_RESULT = "vdc_audio_disable_result"
INFO_VDC_AUDIO_ENABLE_RESULT_NOTIFICATION = "vdc_audio_enable_result_notification"
INFO_VDC_AUDIO_DISABLE_RESULT_NOTIFICATION = "vdc_audio_disable_result_notification"
INFO_VDC_AUDIO_DEVICE_INFO = "vdc_audio_device_info"
INFO_VDC_AUDIO_DEVICE_INFO_INCALLUI = "vdc_audio_device_info_incallui"
INFO_VDC_PHONE_INIT = "vdc_phone_init"

# FileTransferCmdBody.mCmd (wisetransfer.fileservice.protocol.filetransfer)
FT_SEND_FILE_PREVIEW_TO_PC = 1001       # PC→tél : liste fichiers au point (x,y)
FT_SEND_FILE_PREVIEW_TO_PC_DONE = 1002  # tél→PC : réponse liste
FT_SEND_FILE_PREVIEW_TO_PC_FAIL = 1003
FT_SEND_FILE_TO_PC = 1004               # tél→PC : envoi fichier
FT_SEND_FILE_TO_PC_CANCEL = 1005
FT_SEND_FILE_TO_PC_DONE = 1006
FT_SEND_FILE_TO_PHONE = 2001            # PC→tél : push fichier (ip:port)
FT_SEND_FILE_TO_PHONE_CANCEL = 2002
FT_SEND_FILE_TO_PHONE_DONE = 2003
FT_PLAY_FILE_ON_PC = 3001
FT_PLAY_FILE_ON_PC_CANCEL = 3002
FT_PLAY_FILE_ON_PC_DONE = 3003

# screen_status (PCSynergyReceive : castStreamControl/updateCastState)
SCREEN_STATUS_STOP = 0
SCREEN_STATUS_START = 1


def accept_key(key: str) -> str:
    return base64.b64encode(
        hashlib.sha1((key.strip() + WS_GUID).encode()).digest()).decode()


def encode_frame(opcode: int, payload: bytes = b"") -> bytes:
    """Trame serveur → client (non masquée)."""
    if isinstance(payload, str):
        payload = payload.encode()
    head = bytes([0x80 | (opcode & 0x0F)])
    n = len(payload)
    if n < 126:
        head += bytes([n])
    elif n < 65536:
        head += bytes([126]) + struct.pack(">H", n)
    else:
        head += bytes([127]) + struct.pack(">Q", n)
    return head + payload


async def read_frame(reader: asyncio.StreamReader) -> Optional[tuple[bool, int, bytes]]:
    """(fin, opcode, charge utile) ; None si le pair a fermé."""
    try:
        head = await reader.readexactly(2)
    except (asyncio.IncompleteReadError, ConnectionError):
        return None
    b1, b2 = head[0], head[1]
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    n = b2 & 0x7F
    if n == 126:
        n = struct.unpack(">H", await reader.readexactly(2))[0]
    elif n == 127:
        n = struct.unpack(">Q", await reader.readexactly(8))[0]
    mask = await reader.readexactly(4) if masked else b""
    data = await reader.readexactly(n) if n else b""
    if masked:
        data = bytes(c ^ mask[i % 4] for i, c in enumerate(data))
    return fin, opcode, data


def _next_timestamp() -> int:
    return int(time.time() * 1000)


def make_cmd(cmd_type: str, body=None, value: int = -1, reason: Optional[str] = None) -> dict:
    """Objet `SynergyCmd` (champs sérialisés `cmd_type`, `cmd_body`, `cmd_value`, `reason`)."""
    cmd = {"cmd_type": str(cmd_type),
           "cmd_body": "" if body is None else body,
           "cmd_value": int(value)}
    if reason:
        cmd["reason"] = str(reason)
    return cmd


def make_info(info_type: str, body=None, value: int = 0) -> dict:
    """Objet `SynergyInfo` (champs `info_type`, `info_body`, `info_value`)."""
    return {"info_type": str(info_type),
            "info_body": "" if body is None else body,
            "info_value": int(value)}


def envelope(msg_type: str, payload: dict) -> dict:
    """Objet `SynergyMessage` qui enveloppe un `SynergyCmd` ou `SynergyInfo`."""
    return {"category": CATEGORY, "msg_body": payload, "msg_type": msg_type,
            "noncestr": _next_timestamp(), "signature": SIGNATURE,
            "src_role": SRC_ROLE, "timestamp": _next_timestamp()}


def cmd_message(cmd_type: str, body="", value: int = -1,
                reason: Optional[str] = None) -> str:
    return json.dumps(envelope("cmd", make_cmd(cmd_type, body, value, reason)),
                      separators=(",", ":"))


def info_message(info_type: str, body="", value: int = 0) -> str:
    return json.dumps(envelope("info", make_info(info_type, body, value)),
                      separators=(",", ":"))


def key_event_body(key_name: str, event_type: int = 0,
                   display_id: int = 0) -> dict:
    """`KeyEventCmdBody` (Gson : `type`, `keyname`, `displayid`)."""
    return {"displayid": int(display_id), "keyname": str(key_name),
            "type": int(event_type)}


def transfer_file_info(name: str = "", size: int = 0, md5: str = "",
                       uri: str = "", image_base64: str = "") -> dict:
    """`TransferFileInfo` (Gson : fileName, fileSize, file_md5, fileUri, img_base64)."""
    return {"fileName": str(name), "fileSize": int(size), "file_md5": str(md5),
            "fileUri": str(uri), "img_base64": str(image_base64)}


def file_transfer_body(cmd: int, *, files: Optional[list] = None,
                       file_type: str = "", file_num: Optional[int] = None,
                       left_num: int = 0, x: int = 0, y: int = 0,
                       cast_width: int = 0, cast_height: int = 0,
                       file_server_ip: str = "", file_server_port: int = 0,
                       session_code: str = "", reason: str = "",
                       position=None) -> dict:
    """`FileTransferCmdBody` (Gson `@SerializedName` exacts du téléphone 17.x)."""
    entries = [dict(entry) if isinstance(entry, dict) else entry
               for entry in (files or [])]
    num = len(entries) if file_num is None else int(file_num)
    body = {
        "cmd": int(cmd),
        "fileType": str(file_type),
        "fileNum": num,
        "leftnum": int(left_num),
        "point_x": int(x),
        "point_y": int(y),
        "castwidth": int(cast_width),
        "castheight": int(cast_height),
        "fileServerIp": str(file_server_ip),
        "fileServerPort": int(file_server_port),
        "sessionCode": str(session_code),
        "reason": str(reason),
        "files": entries,
    }
    if position is not None:
        body["filePosition"] = position
    return body


def parse_inner_json(body):
    """`mCmdBody` peut être une chaîne JSON (`file_transfer`, `key_events`) ou un objet."""
    if isinstance(body, (dict, list)):
        return body
    if isinstance(body, str):
        text = body.strip()
        if text[:1] in ("{", "["):
            try:
                return json.loads(text)
            except ValueError:
                return body
    return body


def summarize(obj: dict) -> str:
    body = obj.get("msg_body")
    if not isinstance(body, dict):
        return f"msg_type={obj.get('msg_type')} body={body!r}"
    is_cmd = "cmd_body" in body or "cmd_type" in body
    kfield = "cmd_type" if is_cmd else "info_type"
    bfield = "cmd_body" if is_cmd else "info_body"
    kind = body.get(kfield) or "?"
    val = body.get(bfield)
    if isinstance(val, str) and len(val) > LOG_BODY_MAX:
        val = f"<{len(val)} o.>"
    extra = {k: v for k, v in body.items() if k not in (kfield, bfield)}
    text = f"msg_type={obj.get('msg_type')} {kind} {bfield}={val!r}"
    return text + (f" {json.dumps(extra, ensure_ascii=False)}" if extra else "")


def generate_self_signed(cert: str, key: str) -> bool:
    """Paire auto-signée (EC P-256, 10 ans) aux emplacements donnés.

    Un téléphone stock refuse ce TLS (il faut la clé d'OPPO) : le certificat sert
    aux téléphones patchés, auxquel il faut l'installer (tools/phone-usb).
    """
    try:
        os.makedirs(os.path.dirname(cert) or ".", exist_ok=True)
        os.makedirs(os.path.dirname(key) or ".", exist_ok=True)
        try:
            import datetime

            from cryptography import x509
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import ec
            pkey = ec.generate_private_key(ec.SECP256R1())
            subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "oconnect")])
            now = datetime.datetime.now(datetime.timezone.utc)
            cert_obj = (
                x509.CertificateBuilder()
                .subject_name(subject).issuer_name(subject)
                .public_key(pkey.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(days=1))
                .not_valid_after(now + datetime.timedelta(days=3650))
                .sign(pkey, hashes.SHA256())
            )
            with open(cert, "wb") as handle:
                handle.write(cert_obj.public_bytes(serialization.Encoding.PEM))
            os.chmod(cert, 0o644)
            with open(key, "wb") as handle:
                handle.write(pkey.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption()))
            os.chmod(key, 0o600)
            return True
        except ImportError:
            made = subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                 "-nodes", "-keyout", key, "-out", cert, "-days", "3650", "-subj", "/CN=oconnect"],
                capture_output=True, timeout=30)
            if made.returncode != 0 or not os.path.exists(cert) or not os.path.exists(key):
                return False
            os.chmod(key, 0o600)
            return True
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


class SynergyServer:
    def __init__(self, *, host: str, port: int, cert: str, key: str,
                 log: Callable[[str], None],
                 on_start_mirror: Optional[Callable[[], None]] = None,
                 on_cmd: Optional[Callable[[dict], None]] = None,
                 on_info: Optional[Callable[[dict], None]] = None,
                 on_client: Optional[Callable[[str, str], None]] = None) -> None:
        self.host = host
        self.port = int(port)
        self.cert = cert
        self.key = key
        self.log = log
        self.on_start_mirror = on_start_mirror
        self.on_cmd = on_cmd
        self.on_info = on_info
        self.on_client = on_client
        self._server: Optional[asyncio.AbstractServer] = None
        self._clients: dict[int, dict] = {}
        self._next_client_id = 0
        self.connections = 0

    @property
    def client_count(self) -> int:
        return len(self._clients)

    @property
    def client_tags(self) -> list[str]:
        return [client["tag"] for client in self._clients.values()]

    async def start(self) -> Optional[int]:
        if (self.cert, self.key) == (DEFAULT_CERT, DEFAULT_KEY) and (
                os.path.exists(LEGACY_CERT) and os.path.exists(LEGACY_KEY)):
            self.cert, self.key = LEGACY_CERT, LEGACY_KEY
            self.log(f"wss Synergy : certificat legacy {LEGACY_CERT} utilisé")
        if not self.cert or not self.key:
            self.log("wss Synergy non démarré : certificat non configuré")
            return None
        if not (os.path.exists(self.cert) and os.path.exists(self.key)):
            self.log(f"wss Synergy : certificat absent ({self.cert}) -> "
                     f"génération d'une paire auto-signée")
            if not generate_self_signed(self.cert, self.key):
                self.log("wss Synergy non démarré : certificat absent et génération "
                         f"impossible ({self.cert} / {self.key})")
                return None
            self.log(f"wss Synergy : paire auto-signée créée ({self.cert}) — un tél stock "
                     f"refuse ce TLS ; tél patché : installer ce certificat")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(self.cert, self.key)
        try:
            self._server = await asyncio.start_server(
                self._handle, self.host, self.port, ssl=ctx)
        except OSError as exc:
            self.log(f"wss Synergy impossible sur {self.host}:{self.port} : {exc!r}")
            return None
        sockets = self._server.sockets or []
        if sockets:
            self.port = sockets[0].getsockname()[1]
        self.log(f"wss Synergy à l'écoute : {self.host}:{self.port} "
                 f"(cert {self.cert})")
        return self.port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:  # noqa: BLE001
                pass
            self._server = None
        for client in list(self._clients.values()):
            try:
                client["writer"].close()
            except Exception:  # noqa: BLE001
                pass
        self._clients.clear()

    async def _handle(self, reader: asyncio.StreamReader,
                      writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername") or ("?", 0)
        tag = f"{peer[0]}:{peer[1]}"
        self.connections += 1
        client_id: Optional[int] = None
        try:
            if not await self._handshake(reader, writer):
                return
            self.log(f"WS 101 OK {tag}")
            client_id = self._register_client(peer, tag, writer)
            await self._loop(reader, writer, tag)
        except (ConnectionError, asyncio.IncompleteReadError,
                ssl.SSLError, OSError) as exc:
            self.log(f"{tag} : erreur {exc!r}")
        finally:
            if client_id is not None:
                self._unregister_client(client_id)
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

    def _register_client(self, peer, tag: str, writer: asyncio.StreamWriter) -> int:
        self._next_client_id += 1
        client_id = self._next_client_id
        self._clients[client_id] = {"writer": writer, "tag": tag,
                                    "peer_ip": peer[0] if peer else ""}
        self.log(f"wss client connecté {tag} ({len(self._clients)} client(s))")
        self._notify_client("connected", tag)
        return client_id

    def _unregister_client(self, client_id: int) -> None:
        client = self._clients.pop(client_id, None)
        if client is None:
            return
        self.log(f"wss client déconnecté {client['tag']} "
                 f"({len(self._clients)} client(s))")
        self._notify_client("closed", client["tag"])

    def _notify_client(self, event: str, tag: str) -> None:
        if self.on_client is None:
            return
        try:
            self.on_client(event, tag)
        except Exception as exc:  # noqa: BLE001
            self.log(f"on_client({event}) en échec : {exc!r}")

    async def _handshake(self, reader: asyncio.StreamReader,
                         writer: asyncio.StreamWriter) -> bool:
        raw = await reader.readuntil(b"\r\n\r\n")
        head = raw.decode("latin1", "replace")
        key = None
        for line in head.split("\r\n"):
            name, _, value = line.partition(":")
            if name.strip().lower() == "sec-websocket-key":
                key = value.strip()
        if not key:
            writer.write(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
            await writer.drain()
            return False
        writer.write((
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept_key(key)}\r\n\r\n").encode())
        await writer.drain()
        return True

    async def _loop(self, reader: asyncio.StreamReader,
                    writer: asyncio.StreamWriter, tag: str) -> None:
        pending = b""
        pending_op = 0
        while True:
            frame = await read_frame(reader)
            if frame is None:
                self.log(f"{tag} : fermé")
                return
            fin, opcode, data = frame
            if opcode == 0x9:
                writer.write(encode_frame(0xA, data))
                await writer.drain()
                continue
            if opcode == 0xA:
                continue
            if opcode == 0x8:
                writer.write(encode_frame(0x8, b""))
                await writer.drain()
                return
            if opcode in (0x1, 0x2):
                pending, pending_op = data, opcode
            elif opcode == 0x0:
                pending += data
            else:
                continue
            if not fin:
                continue
            payload, opcode = pending, pending_op
            pending, pending_op = b"", 0
            if opcode != 0x1:
                self.log(f"{tag} : trame binaire {len(payload)} o. ignorée")
                continue
            await self._on_text(writer, tag, payload)

    async def _on_text(self, writer: asyncio.StreamWriter, tag: str,
                       payload: bytes) -> None:
        try:
            obj = json.loads(payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self.log(f"{tag} : texte non JSON {payload[:80]!r}")
            return
        if not isinstance(obj, dict):
            return
        self.log(f"{tag} << {summarize(obj)}")
        body = obj.get("msg_body")
        if not isinstance(body, dict):
            return
        msg_type = str(obj.get("msg_type") or "")
        cmd_type = body.get("cmd_type")
        info_type = body.get("info_type")
        if (msg_type == "cmd" or cmd_type is not None) \
                and cmd_type == CMD_REQUEST_KSC:
            msg = cmd_message(CMD_RESPONSE_KSC, RSPKSC_BODY)
            writer.write(encode_frame(0x1, msg))
            await writer.drain()
            self.log(f"{tag} >> rspksc")
            return
        if (msg_type == "info" or info_type is not None) \
                and info_type == INFO_START_MIRROR:
            if self.on_start_mirror is not None:
                try:
                    self.on_start_mirror()
                except Exception as exc:  # noqa: BLE001
                    self.log(f"on_start_mirror en échec : {exc!r}")
        if cmd_type is not None or msg_type == "cmd":
            entry = {"msg_type": "cmd", "cmd_type": str(cmd_type or ""),
                     "cmd_body": body.get("cmd_body"),
                     "cmd_value": body.get("cmd_value", -1),
                     "reason": body.get("reason"), "peer": tag}
            if self.on_cmd is not None:
                try:
                    self.on_cmd(entry)
                except Exception as exc:  # noqa: BLE001
                    self.log(f"on_cmd({cmd_type!r}) en échec : {exc!r}")
        elif info_type is not None or msg_type == "info":
            entry = {"msg_type": "info", "info_type": str(info_type or ""),
                     "info_body": body.get("info_body"),
                     "info_value": body.get("info_value", 0), "peer": tag}
            if self.on_info is not None:
                try:
                    self.on_info(entry)
                except Exception as exc:  # noqa: BLE001
                    self.log(f"on_info({info_type!r}) en échec : {exc!r}")

    # --- émission canal B (PC → téléphone) ---------------------------------
    def _send_to(self, payload: str, target: Optional[str] = None) -> int:
        data = encode_frame(0x1, payload)
        sent = 0
        for client_id, client in list(self._clients.items()):
            if target and client["tag"] != target:
                continue
            try:
                if client["writer"].is_closing():
                    self._unregister_client(client_id)
                    continue
                client["writer"].write(data)
                sent += 1
            except (ConnectionError, RuntimeError, OSError) as exc:
                self.log(f"{client['tag']} écriture impossible : {exc!r}")
                self._unregister_client(client_id)
        return sent

    @property
    def single_peer_ip(self) -> str:
        if len(self._clients) != 1:
            return ""
        return next(iter(self._clients.values()))["peer_ip"]

    def file_recipient_count(self, target: Optional[str] = None) -> int:
        return sum(1 for client in self._clients.values()
                   if not target or client["tag"] == target)

    def send_cmd(self, cmd_type: str, body=None, value: int = -1,
                 reason: Optional[str] = None, target: Optional[str] = None) -> int:
        """Émet un `SynergyCmd` (`msg_type=cmd`) vers les clients WS connectés."""
        if cmd_type == CMD_FILE_TRANSFER and self.file_recipient_count(target) != 1:
            return 0
        payload = cmd_message(cmd_type, body, value, reason)
        sent = self._send_to(payload, target)
        if sent:
            self.log(f">> cmd {cmd_type} ({sent} client(s))")
        return sent

    def send_info(self, info_type: str, body=None, value: int = 0,
                  target: Optional[str] = None) -> int:
        payload = info_message(info_type, body, value)
        sent = self._send_to(payload, target)
        if sent:
            self.log(f">> info {info_type} ({sent} client(s))")
        return sent

    def send_start_mirror(self, body="", target: Optional[str] = None) -> int:
        """`TYPE_CMD_START_MIRROR` : le téléphone dispatch 42 (RE_CAST) puis répond
        `start_mirror_result` (body 1) et démarre HeyCast/ODMF."""
        return self.send_cmd(CMD_START_MIRROR, body, target=target)

    def send_stop_mirror(self, target: Optional[str] = None) -> int:
        """Arrêt du miroir côté téléphone : `screen_status` 0 (pause/stop cast)."""
        return self.send_screen_status(SCREEN_STATUS_STOP, target=target)

    def send_screen_status(self, state: int, target: Optional[str] = None) -> int:
        return self.send_cmd(CMD_SCREEN_STATUS, int(state), target=target)

    def send_clipboard_status(self, status="", target: Optional[str] = None) -> int:
        return self.send_cmd(CMD_CLIPBOARD_STATUS, str(status), target=target)

    def send_disconnect(self, body="0", target: Optional[str] = None) -> int:
        return self.send_cmd(CMD_DISCONNECT, body, target=target)

    def send_vdc_audio_enable(self, target: Optional[str] = None) -> int:
        return self.send_cmd(CMD_VDC_AUDIO_ENABLE, "", target=target)

    def send_vdc_audio_disable(self, target: Optional[str] = None) -> int:
        return self.send_cmd(CMD_VDC_AUDIO_DISABLE, "", target=target)

    def send_key_events(self, key_name: str, event_type: int = 0,
                        display_id: int = 0,
                        target: Optional[str] = None) -> int:
        """`key_events` + `KeyEventCmdBody` (corps en chaîne JSON comme Gson)."""
        body = json.dumps(key_event_body(key_name, event_type, display_id),
                          separators=(",", ":"))
        return self.send_cmd(CMD_KEY_EVENTS, body, target=target)

    def send_key_command(self, key_name: str, body="0", value: int = -1,
                         target: Optional[str] = None) -> int:
        """`KEY_CMD_*` direct (`mCmdType = synergy_accept_phone/...`, cf.
        PCSynergyReceive 17.x) ; `body` non nul car le téléphone fait `.toString()`."""
        return self.send_cmd(key_name, body, value, target=target)

    def accept_phone(self, body="0", value: int = -1,
                     target: Optional[str] = None) -> int:
        return self.send_key_command(KEY_ACCEPT_PHONE, body, value, target)

    def end_phone(self, target: Optional[str] = None) -> int:
        return self.send_key_command(KEY_END_PHONE, "", -1, target)

    def ignore_phone(self, target: Optional[str] = None) -> int:
        return self.send_key_command(KEY_IGNORE_PHONE, "", -1, target)

    def respond_via_message(self, target: Optional[str] = None) -> int:
        return self.send_key_command(KEY_SMS_RESPOND, "", -1, target)

    def send_file_transfer(self, body, target: Optional[str] = None) -> int:
        """`file_transfer` + `FileTransferCmdBody` (chaîne JSON dans `cmd_body`)."""
        if isinstance(body, int):
            body = file_transfer_body(body)
        if isinstance(body, dict):
            body = json.dumps(body, separators=(",", ":"))
        return self.send_cmd(CMD_FILE_TRANSFER, body, target=target)


def synergy_from_env(log: Callable[[str], None], host: str = "0.0.0.0",
                     on_start_mirror: Optional[Callable[[], None]] = None,
                     on_cmd: Optional[Callable[[dict], None]] = None,
                     on_info: Optional[Callable[[dict], None]] = None,
                     on_client: Optional[Callable[[str, str], None]] = None
                     ) -> SynergyServer:
    port = int(os.environ.get("SYNERGY_WSS_PORT", "8080"))
    cert = os.environ.get("SYNERGY_CERT", DEFAULT_CERT)
    key = os.environ.get("SYNERGY_KEY", DEFAULT_KEY)
    return SynergyServer(host=host, port=port, cert=cert, key=key, log=log,
                         on_start_mirror=on_start_mirror, on_cmd=on_cmd,
                         on_info=on_info, on_client=on_client)
