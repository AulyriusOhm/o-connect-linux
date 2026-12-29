"""Protocole JSON `file_transfer` du canal B (SynergyCmd 17.x) côté PC.

Le téléphone traite `SynergyCmd cmd_type="file_transfer"` dans
`PCSynergyReceive.handleSynergyCmd` : `cmd_body` est un `FileTransferCmdBody`
(Gson) sérialisé en JSON. Les codes `cmd` et les champs `@SerializedName` sont
ceux du bytecode 17.20.11 (`/tmp/opsyn17_jadx/.../filetransfer/`).

Ce module est autonome : l'envoi réel est injecté par `send(texte_json)` (le
lead le branche sur `DspEngine.send_file_transfer` / T25) et les messages
entrants sont passés à `handle_synergy_message` / `handle_cmd_body` depuis le
callback `on_cmd` du canal B. Aucun accès réseau direct ici.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from typing import Any, Callable, Optional

from .filehttp import FileHttpError

# FileTransferCmdBody constants (wisetransfer.fileservice.protocol.filetransfer)
FT_SEND_FILE_PREVIEW_TO_PC = 1001
FT_SEND_FILE_PREVIEW_TO_PC_DONE = 1002
FT_SEND_FILE_PREVIEW_TO_PC_FAIL = 1003
FT_SEND_FILE_TO_PC = 1004
FT_SEND_FILE_TO_PC_CANCEL = 1005
FT_SEND_FILE_TO_PC_DONE = 1006
FT_SEND_FILE_TO_PHONE = 2001
FT_SEND_FILE_TO_PHONE_CANCEL = 2002
FT_SEND_FILE_TO_PHONE_DONE = 2003
FT_PLAY_FILE_ON_PC = 3001
FT_PLAY_FILE_ON_PC_CANCEL = 3002
FT_PLAY_FILE_ON_PC_DONE = 3003

CMD_NAMES = {
    FT_SEND_FILE_PREVIEW_TO_PC: "SEND_FILE_PREVIEW_TO_PC",
    FT_SEND_FILE_PREVIEW_TO_PC_DONE: "SEND_FILE_PREVIEW_TO_PC_DONE",
    FT_SEND_FILE_PREVIEW_TO_PC_FAIL: "SEND_FILE_PREVIEW_TO_PC_FAIL",
    FT_SEND_FILE_TO_PC: "SEND_FILE_TO_PC",
    FT_SEND_FILE_TO_PC_CANCEL: "SEND_FILE_TO_PC_CANCEL",
    FT_SEND_FILE_TO_PC_DONE: "SEND_FILE_TO_PC_DONE",
    FT_SEND_FILE_TO_PHONE: "SEND_FILE_TO_PHONE",
    FT_SEND_FILE_TO_PHONE_CANCEL: "SEND_FILE_TO_PHONE_CANCEL",
    FT_SEND_FILE_TO_PHONE_DONE: "SEND_FILE_TO_PHONE_DONE",
    FT_PLAY_FILE_ON_PC: "PLAY_FILE_ON_PC",
    FT_PLAY_FILE_ON_PC_CANCEL: "PLAY_FILE_ON_PC_CANCEL",
    FT_PLAY_FILE_ON_PC_DONE: "PLAY_FILE_ON_PC_DONE",
}

FILE_INFO_KEYS = ("fileName", "fileSize", "file_md5", "fileUri", "img_base64")


class FileTransferError(ValueError):
    """Corps `file_transfer` illisible, code invalide ou canal B non câblé."""


def _as_int(value, field: str) -> int:
    if isinstance(value, bool):
        raise FileTransferError(f"{field}: entier attendu, reçu {value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if text:
            try:
                return int(text, 10)
            except ValueError:
                pass
    raise FileTransferError(f"{field}: entier attendu, reçu {value!r}")


def _as_str(value, field: str = "") -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    raise FileTransferError(f"{field}: chaîne attendue, reçu {value!r}")


def transfer_file_info(name: str = "", size: int = 0, md5: str = "",
                       uri: str = "", image_base64: str = "") -> dict:
    """`TransferFileInfo` (`fileName`, `fileSize`, `file_md5`, `fileUri`, `img_base64`)."""
    return {
        "fileName": str(name),
        "fileSize": _as_int(size, "fileSize"),
        "file_md5": str(md5),
        "fileUri": str(uri),
        "img_base64": str(image_base64),
    }


def normalize_file_info(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise FileTransferError(f"TransferFileInfo doit être un objet: {raw!r}")
    out = {
        "fileName": _as_str(raw.get("fileName", ""), "fileName"),
        "fileSize": _as_int(raw.get("fileSize", 0), "fileSize"),
        "file_md5": _as_str(raw.get("file_md5", ""), "file_md5"),
        "fileUri": _as_str(raw.get("fileUri", ""), "fileUri"),
        "img_base64": _as_str(raw.get("img_base64", ""), "img_base64"),
    }
    for key, value in raw.items():
        if key not in out:
            out[key] = value
    return out


def file_transfer_body(cmd: int, *, files: Optional[list] = None,
                       file_type: str = "", file_num: Optional[int] = None,
                       left_num: int = 0, x: int = 0, y: int = 0,
                       cast_width: int = 0, cast_height: int = 0,
                       file_server_ip: str = "", file_server_port: int = 0,
                       session_code: str = "", reason: str = "",
                       position: Optional[dict] = None) -> dict:
    """Construit un `FileTransferCmdBody` (clés exactes attendues par le tél)."""
    code = _as_int(cmd, "cmd")
    entries = [normalize_file_info(entry) for entry in (files or [])]
    body = {
        "cmd": code,
        "fileType": _as_str(file_type, "fileType"),
        "fileNum": len(entries) if file_num is None else _as_int(file_num, "fileNum"),
        "leftnum": _as_int(left_num, "leftnum"),
        "point_x": _as_int(x, "point_x"),
        "point_y": _as_int(y, "point_y"),
        "castwidth": _as_int(cast_width, "castwidth"),
        "castheight": _as_int(cast_height, "castheight"),
        "fileServerIp": _as_str(file_server_ip, "fileServerIp"),
        "fileServerPort": _as_int(file_server_port, "fileServerPort"),
        "sessionCode": _as_str(session_code, "sessionCode"),
        "reason": _as_str(reason, "reason"),
        "files": entries,
    }
    if position is not None:
        if not isinstance(position, dict):
            raise FileTransferError(f"filePosition doit être un objet: {position!r}")
        body["filePosition"] = dict(position)
    return body


def parse_file_transfer_body(raw: Any) -> dict:
    """Parse un `cmd_body` (chaîne JSON ou objet) et normalise tous les champs."""
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise FileTransferError("cmd_body vide")
        try:
            raw = json.loads(text)
        except ValueError as exc:
            raise FileTransferError(f"cmd_body JSON invalide: {exc}") from None
    if not isinstance(raw, dict):
        raise FileTransferError(f"FileTransferCmdBody doit être un objet: {raw!r}")
    if "cmd" not in raw:
        raise FileTransferError("FileTransferCmdBody sans champ cmd")
    code = _as_int(raw.get("cmd"), "cmd")
    raw_files = raw.get("files")
    if raw_files is None:
        raw_files = []
    if not isinstance(raw_files, list):
        raise FileTransferError(f"files doit être une liste: {raw_files!r}")
    files = [normalize_file_info(entry) for entry in raw_files]
    file_num = raw.get("fileNum", len(files))
    body = {
        "cmd": code,
        "cmd_name": CMD_NAMES.get(code, f"UNKNOWN_{code}"),
        "fileType": _as_str(raw.get("fileType", ""), "fileType"),
        "fileNum": _as_int(file_num, "fileNum"),
        "leftnum": _as_int(raw.get("leftnum", 0), "leftnum"),
        "point_x": _as_int(raw.get("point_x", 0), "point_x"),
        "point_y": _as_int(raw.get("point_y", 0), "point_y"),
        "castwidth": _as_int(raw.get("castwidth", 0), "castwidth"),
        "castheight": _as_int(raw.get("castheight", 0), "castheight"),
        "fileServerIp": _as_str(raw.get("fileServerIp", ""), "fileServerIp"),
        "fileServerPort": _as_int(raw.get("fileServerPort", 0), "fileServerPort"),
        "sessionCode": _as_str(raw.get("sessionCode", ""), "sessionCode"),
        "reason": _as_str(raw.get("reason", ""), "reason"),
        "files": files,
    }
    position = raw.get("filePosition")
    if position is not None:
        if not isinstance(position, dict):
            raise FileTransferError(
                f"filePosition doit être un objet: {position!r}")
        body["filePosition"] = dict(position)
    return body


class FileTransferService:
    """État + API du protocole JSON `file_transfer` (canal B, PC ↔ tél 17.x).

    `send(texte_json)` : callback injecté, reçoit le `cmd_body` compact à placer
    dans `SynergyCmd {"cmd_type":"file_transfer","cmd_body":...}`. `None` tant
    que le canal B n'est pas câblé : l'envoi lève `FileTransferError`.
    `handle_synergy_message(payload)` accepte le message Synergy complet ou
    directement `{"cmd_type":"file_transfer","cmd_body":...}`.
    """

    def __init__(self, send: Optional[Callable[[str], Any]] = None, *,
                 log: Optional[Callable[[str], None]] = None,
                 on_event: Optional[Callable[[str, dict], None]] = None,
                 recipient_count: Optional[Callable[[], int]] = None,
                 max_history: int = 128,
                 file_http: Optional[Any] = None) -> None:
        self.send = send
        self.recipient_count = recipient_count
        self.log = log or (lambda _msg: None)
        self.on_event = on_event
        self.max_history = max(1, int(max_history))
        self.file_http = file_http

        self.files: list[dict] = []
        self.file_type = ""
        self.last_list: Optional[dict] = None
        self.last_position: dict = {}
        self.last_failed: Optional[dict] = None
        self.last_cancel: Optional[dict] = None
        self.last_done: Optional[dict] = None
        self.incoming_files: list[dict] = []
        self.outgoing_pushes: list[dict] = []
        self.play_requests: list[dict] = []
        self.history: list[dict] = []
        self._pending_lists: deque[asyncio.Future] = deque()
        self._unsolicited_lists: list[dict] = []

    # ------------------------------------------------------------ émissions
    def _emit(self, event: str, payload: dict) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(event, payload)
        except Exception as exc:  # noqa: BLE001 — un abonné ne casse pas le service
            self.log(f"on_event({event}) en échec : {exc!r}")

    def _record(self, direction: str, body: dict) -> dict:
        entry = {
            "direction": direction,
            "cmd": body["cmd"],
            "cmd_name": body.get("cmd_name")
            or CMD_NAMES.get(body["cmd"], f"UNKNOWN_{body['cmd']}"),
            "body": body,
            "files": body.get("files", []),
            "ts": int(time.time() * 1000),
        }
        self.history.append(entry)
        if len(self.history) > self.max_history:
            del self.history[:-self.max_history]
        self._emit("filetransfer", entry)
        return entry

    def _require_recipient(self) -> None:
        if self.send is None:
            raise FileTransferError(
                "canal B non câblé : FileTransferService(send=...) requis")
        if self.recipient_count is not None:
            count = self.recipient_count()
            if count != 1:
                raise FileTransferError(
                    f"WSS : un seul téléphone connecté requis ({count} clients)")

    def _send_body(self, body: dict) -> None:
        self._require_recipient()
        body["cmd_name"] = CMD_NAMES.get(body["cmd"], f"UNKNOWN_{body['cmd']}")
        text = json.dumps(body, separators=(",", ":"))
        if self.send(text) != 1:
            raise FileTransferError(f"WSS : commande {body['cmd']} non transmise")
        self._record("out", body)
        self.log(f"file_transfer SEND {body['cmd']} {body['cmd_name']} "
                 f"files={len(body.get('files') or [])} "
                 f"session={body.get('sessionCode')!r}")

    def send_cmd(self, cmd: int, **kwargs) -> dict:
        """Construit et émet un `FileTransferCmdBody` générique."""
        body = file_transfer_body(cmd, **kwargs)
        body["cmd_name"] = CMD_NAMES.get(body["cmd"], f"UNKNOWN_{body['cmd']}")
        self._send_body(body)
        return body

    # -------------------------------------------------- requête liste 1001
    def send_list_request(self, *, x: int = 0, y: int = 0,
                          cast_width: int = 0, cast_height: int = 0,
                          file_type: str = "", session_code: str = "",
                          left_num: int = 0) -> dict:
        """Émet 1001 (`SEND_FILE_PREVIEW_TO_PC`) avec le point écran cliqué."""
        body = file_transfer_body(
            FT_SEND_FILE_PREVIEW_TO_PC, x=x, y=y, cast_width=cast_width,
            cast_height=cast_height, file_type=file_type,
            session_code=session_code, left_num=left_num)
        self.last_position = {
            "point_x": body["point_x"], "point_y": body["point_y"],
            "castwidth": body["castwidth"],
            "castheight": body["castheight"],
        }
        self._send_body(body)
        return body

    async def request_list(self, *, x: int = 0, y: int = 0,
                           cast_width: int = 0, cast_height: int = 0,
                           file_type: str = "", session_code: str = "",
                           left_num: int = 0,
                           timeout: Optional[float] = 5.0) -> dict:
        """1001 puis attente de la réponse 1002 (ou 1003 en erreur)."""
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending_lists.append(fut)
        try:
            self.send_list_request(
                x=x, y=y, cast_width=cast_width, cast_height=cast_height,
                file_type=file_type, session_code=session_code, left_num=left_num)
            if timeout is None:
                return await fut
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self._drop_pending(fut)
            raise FileTransferError(
                f"file_transfer 1002 non reçu en {timeout}s") from None
        except asyncio.CancelledError:
            self._drop_pending(fut)
            raise
        except Exception:
            self._drop_pending(fut)
            raise

    def _drop_pending(self, fut: asyncio.Future) -> None:
        if fut in self._pending_lists:
            self._pending_lists.remove(fut)
        if not fut.done():
            fut.cancel()

    def _next_pending_list(self) -> Optional[asyncio.Future]:
        while self._pending_lists and self._pending_lists[0].done():
            self._pending_lists.popleft()
        return self._pending_lists.popleft() if self._pending_lists else None

    # -------------------------------------------------------- envois 2001+
    def _register_download(self, path: str, entry: dict,
                           session_code: str, desktop_peer: str = '',
                           desktop_identity: Optional[list[str]] = None) -> dict:
        if self.file_http is None or not getattr(self.file_http, "port", 0):
            raise FileTransferError(
                "fichier local à servir sans serveur HTTP de fichiers")
        try:
            return self.file_http.register_download(
                path, name=str(entry.get("fileName") or ""),
                md5=str(entry.get("file_md5") or ""),
                session_code=session_code, desktop_peer=desktop_peer,
                desktop_identity=desktop_identity)
        except FileHttpError as exc:
            if desktop_peer:
                raise FileTransferError('Source du transfert indisponible') from None
            raise FileTransferError(f"download {path!r} : {exc}") from None

    def send_file_to_phone(self, files: Any, *, file_server_ip: str = "",
                           file_server_port: int = 0, file_type: str = "",
                           left_num: int = 0, x: int = 0, y: int = 0,
                           cast_width: int = 0, cast_height: int = 0,
                           session_code: str = "", file_num: Optional[int] = None,
                           reason: str = "", desktop_peer: str = "",
                           desktop_identity: Optional[list[str]] = None) -> dict:
        """2001 (`SEND_FILE_TO_PHONE`) : le tél se connecte à `ip:port`.

        `file_server_ip`/`file_server_port` absents (ou 0) : IP/port réels du
        serveur HTTP de fichiers (`file_http`). Une entrée `files[]` portant
        `path` (chemin local) est servie en HTTP : `fileName`/`fileSize`/
        `file_md5` manquants sont dérivés du fichier et `fileUri` reçoit l'URL
        `http://<ip>:<port>/file/<token>/<nom>` ; `path` est retiré
        du corps émis.
        """
        if isinstance(files, dict):
            files = [files]
        if not isinstance(files, (list, tuple)):
            raise FileTransferError(f"files doit être une liste: {files!r}")
        self._require_recipient()
        entries = [dict(entry) if isinstance(entry, dict) else entry
                   for entry in files]
        if ((not str(file_server_ip or "").strip()
             or int(file_server_port or 0) <= 0)
                and self.file_http is not None
                and getattr(self.file_http, "port", 0)):
            http_ip, http_port = self.file_http.endpoint()
            if not str(file_server_ip or "").strip():
                file_server_ip = http_ip
            if int(file_server_port or 0) <= 0:
                file_server_port = http_port
        if (not str(file_server_ip or "").strip()
                or int(file_server_port or 0) <= 0):
            raise FileTransferError(
                "file_server_ip/file_server_port requis (serveur HTTP de "
                "fichiers non démarré)")
        tokens = []
        try:
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                path = entry.pop("path", "")
                if not path:
                    continue
                registration = self._register_download(
                    path, entry, session_code, desktop_peer, desktop_identity)
                tokens.append(registration["token"])
                entry["fileUri"] = registration["url"]
                if not entry.get("fileName"):
                    entry["fileName"] = registration["name"]
                if not entry.get("fileSize"):
                    entry["fileSize"] = registration["size"]
                if not entry.get("file_md5"):
                    entry["file_md5"] = registration["md5"]
            body = file_transfer_body(
                FT_SEND_FILE_TO_PHONE, files=entries, file_type=file_type,
                file_num=file_num, left_num=left_num, x=x, y=y,
                cast_width=cast_width, cast_height=cast_height,
                file_server_ip=file_server_ip, file_server_port=file_server_port,
                session_code=session_code, reason=reason)
            self._send_body(body)
        except Exception:
            for token in tokens:
                self.file_http.revoke_download(token)
            raise
        self.outgoing_pushes.append(body)
        return body

    def push_file_to_phone(self, file: dict, *, file_server_ip: str = "",
                           file_server_port: int = 0, **kwargs) -> dict:
        """Convenience : pousse un unique fichier (2001, `files[0]`)."""
        return self.send_file_to_phone(
            [file], file_server_ip=file_server_ip,
            file_server_port=file_server_port, **kwargs)

    def send_file_to_phone_cancel(self, *, session_code: str = "",
                                  reason: str = "") -> dict:
        body = self.send_cmd(FT_SEND_FILE_TO_PHONE_CANCEL,
                             session_code=session_code, reason=reason)
        self._mark_push_status(body)
        if self.file_http is not None and session_code:
            self.file_http.cancel_session(session_code, reason,
                                          kind="download")
        return body

    def send_file_to_phone_done(self, *, session_code: str = "",
                                reason: str = "") -> dict:
        body = self.send_cmd(FT_SEND_FILE_TO_PHONE_DONE,
                             session_code=session_code, reason=reason)
        self._mark_push_status(body)
        return body

    # -------------------------------------------------- réponses côté PC
    def send_file_to_pc_cancel(self, *, session_code: str = "",
                               reason: str = "") -> dict:
        return self.send_cmd(FT_SEND_FILE_TO_PC_CANCEL,
                             session_code=session_code, reason=reason)

    def send_file_to_pc_done(self, *, session_code: str = "",
                             reason: str = "") -> dict:
        return self.send_cmd(FT_SEND_FILE_TO_PC_DONE,
                             session_code=session_code, reason=reason)

    def send_list_failed(self, *, session_code: str = "",
                         reason: str = "") -> dict:
        return self.send_cmd(FT_SEND_FILE_PREVIEW_TO_PC_FAIL,
                             session_code=session_code, reason=reason)

    def send_play_file_on_pc_cancel(self, *, session_code: str = "",
                                    reason: str = "") -> dict:
        return self.send_cmd(FT_PLAY_FILE_ON_PC_CANCEL,
                             session_code=session_code, reason=reason)

    def send_play_file_on_pc_done(self, *, session_code: str = "",
                                  reason: str = "") -> dict:
        return self.send_cmd(FT_PLAY_FILE_ON_PC_DONE,
                             session_code=session_code, reason=reason)

    # ------------------------------------------------------------- réception
    def handle_synergy_message(self, payload: Any) -> Optional[dict]:
        """Route un `SynergyMessage` (ou `SynergyCmd`) canal B vers `handle_cmd_body`.

        Rend le corps normalisé si c'est un `file_transfer`, sinon `None`.
        """
        if not isinstance(payload, dict):
            raise FileTransferError(f"message Synergy invalide: {payload!r}")
        msg_body = payload.get("msg_body")
        if isinstance(msg_body, dict):
            if msg_body.get("cmd_type") != "file_transfer":
                return None
            return self.handle_cmd_body(msg_body.get("cmd_body"))
        if payload.get("cmd_type") == "file_transfer":
            return self.handle_cmd_body(payload.get("cmd_body"))
        return None

    def handle_cmd_body(self, raw: Any) -> dict:
        """Traite un `FileTransferCmdBody` entrant, met à jour l'état et résout 1001/1003."""
        body = parse_file_transfer_body(raw)
        cmd = body["cmd"]
        if cmd == FT_SEND_FILE_PREVIEW_TO_PC_DONE:
            self._on_list_done(body)
        elif cmd == FT_SEND_FILE_PREVIEW_TO_PC_FAIL:
            self._on_list_failed(body)
        elif cmd == FT_SEND_FILE_TO_PC:
            for raw in body["files"]:
                entry = dict(raw)
                if (self.file_http is not None
                        and getattr(self.file_http, "port", 0)):
                    entry["received"] = False
                    entry["sessionCode"] = body["sessionCode"]
                    self._attach_upload(entry, body["sessionCode"])
                self.incoming_files.append(entry)
        elif cmd == FT_SEND_FILE_TO_PC_CANCEL:
            self.last_cancel = body
            if self.file_http is not None:
                self.file_http.cancel_session(body["sessionCode"],
                                              body["reason"] or "1005",
                                              kind="upload")
        elif cmd == FT_SEND_FILE_TO_PC_DONE:
            self.last_done = body
        elif cmd in (FT_SEND_FILE_TO_PHONE_CANCEL, FT_SEND_FILE_TO_PHONE_DONE):
            self._mark_push_status(body)
            if (cmd == FT_SEND_FILE_TO_PHONE_CANCEL
                    and self.file_http is not None):
                self.file_http.cancel_session(body["sessionCode"],
                                              body["reason"] or "2002",
                                              kind="download")
        elif cmd == FT_PLAY_FILE_ON_PC:
            self.play_requests.append(body)
        elif cmd in (FT_PLAY_FILE_ON_PC_CANCEL, FT_PLAY_FILE_ON_PC_DONE):
            self.last_done = body
        self.log(f"file_transfer RECV {cmd} {body['cmd_name']} "
                 f"files={len(body['files'])} session={body['sessionCode']!r}")
        self._record("in", body)
        return body

    def _on_list_done(self, body: dict) -> None:
        self.files = [dict(entry) for entry in body["files"]]
        self.file_type = body["fileType"]
        self.last_list = body
        if any((body["point_x"], body["point_y"], body["castwidth"],
                body["castheight"])):
            self.last_position = {
                "point_x": body["point_x"], "point_y": body["point_y"],
                "castwidth": body["castwidth"],
                "castheight": body["castheight"],
            }
        fut = self._next_pending_list()
        if fut is not None:
            fut.set_result(body)
        else:
            self._unsolicited_lists.append(body)
            if len(self._unsolicited_lists) > 32:
                del self._unsolicited_lists[:-32]

    def _on_list_failed(self, body: dict) -> None:
        self.last_failed = body
        fut = self._next_pending_list()
        if fut is not None:
            fut.set_exception(FileTransferError(
                f"1003 SEND_FILE_PREVIEW_TO_PC_FAIL: "
                f"{body['reason'] or 'sans raison'}"))
        else:
            self._unsolicited_lists.append(body)

    def _attach_upload(self, entry: dict, session_code: str) -> None:
        try:
            slot = self.file_http.register_upload(
                name=str(entry.get("fileName") or ""),
                size=int(entry.get("fileSize") or 0),
                md5=str(entry.get("file_md5") or ""),
                session_code=session_code)
        except FileHttpError as exc:
            self.log(f"1004 {entry.get('fileName')!r} : upload HTTP non "
                     f"réservé ({exc})")
            return
        entry["uploadId"] = slot["uploadId"]
        entry["uploadUrl"] = slot["url"]

    def _match_incoming_upload(self, upload: dict) -> Optional[dict]:
        upload_id = upload.get("uploadId") or ""
        if upload_id:
            for entry in reversed(self.incoming_files):
                if entry.get("uploadId") == upload_id:
                    return entry
        session = upload.get("sessionCode") or ""
        name = upload.get("name") or ""
        for entry in reversed(self.incoming_files):
            if entry.get("fileName") == name and (
                    not session or entry.get("sessionCode") == session):
                return entry
        return None

    def mark_upload_received(self, upload: dict) -> Optional[dict]:
        """Upload tél→PC terminé (HTTP) : met à jour `incoming_files`."""
        target = self._match_incoming_upload(upload)
        if target is None:
            return None
        target["received"] = True
        target["status"] = "done"
        target["savedPath"] = upload.get("savedPath", "")
        if upload.get("size") is not None:
            target["fileSize"] = upload["size"]
        if upload.get("md5"):
            target["file_md5"] = upload["md5"]
        return target

    def mark_upload_failed(self, upload: dict) -> Optional[dict]:
        """Upload tél→PC échoué/annulé : met à jour `incoming_files`."""
        target = self._match_incoming_upload(upload)
        if target is None:
            return None
        target["received"] = False
        target["status"] = "failed"
        target["error"] = upload.get("error") or ""
        target["uploadState"] = upload.get("state") or "failed"
        return target

    def _mark_push_status(self, body: dict) -> None:
        session = body["sessionCode"]
        for push in reversed(self.outgoing_pushes):
            if session and push.get("sessionCode") != session:
                continue
            push["status"] = "done" if body["cmd"] == FT_SEND_FILE_TO_PHONE_DONE \
                else "cancelled"
            push["status_reason"] = body["reason"]
            break

    # ---------------------------------------------------------------- état
    def snapshot(self) -> dict:
        """État JSON-sérialisable pour routes IPC / shim / diagnostics."""
        return {
            "files": [dict(entry) for entry in self.files],
            "file_type": self.file_type,
            "last_list": self.last_list,
            "last_position": dict(self.last_position),
            "last_failed": self.last_failed,
            "last_cancel": self.last_cancel,
            "last_done": self.last_done,
            "incoming_files": [dict(entry) for entry in self.incoming_files],
            "outgoing_pushes": [dict(entry) for entry in self.outgoing_pushes],
            "play_requests": list(self.play_requests),
            "pending_lists": sum(1 for fut in self._pending_lists
                                 if not fut.done()),
            "unsolicited_lists": len(self._unsolicited_lists),
            "history_count": len(self.history),
            **({"file_http": self.file_http.snapshot()}
               if self.file_http is not None else {}),
        }
