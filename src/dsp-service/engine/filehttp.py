"""Serveur HTTP de fichiers du PC pour le transfert effectif (`file_transfer` 17.x).

Le JSON `file_transfer` du canal B ne transporte pas les octets : 2001 annonce
`fileServerIp`/`fileServerPort` + `TransferFileInfo`, 1004 fournit les
métadonnées du fichier tél→PC. Sur le téléphone 17.x réel, les octets passent
par ICDF gRPC (`FileService/writeFile|readFile`, `docs/livrables-2026-12-18/icdf_proto.md`)
— non implémenté ici. Ce module fournit le serveur HTTP/1.1 qui rend le
transfert effectif côté Linux (remplacement du serveur fichier Windows, sans
dépendance externe) :

  PC→tél (2001)  `GET|HEAD /file/<token>[/<nom>]`
                 `Accept-Ranges: bytes`, `206` sur `Range`, `Content-Length`,
                 `Content-Disposition`, `ETag`/`X-File-Md5`/`X-File-Name`,
                 `416` si range insatisfaisable, `410` si annulé (2002).
                 `GET /info/<token>` : état + progression (`bytesSent`/`size`).
  tél→PC (1004)  `POST|PUT /upload/<uploadId>` (ou `/upload?name=…`) :
                 `Content-Length` obligatoire, écriture `.part` puis renommage
                 atomique, dossier `recv_dir`, anti-collision `nom (1).ext`,
                 vérification taille + MD5 attendus (`400` sinon, fichier
                 supprimé), `413` au-delà de `max_upload_bytes`.
  commun         `GET /health`, `GET /transfers`, `OPTIONS` (CORS).

Annulation : `cancel_download(token)` / `cancel_upload(id)` /
`cancel_session(session_code, kind=...)` coupent les flux actifs (fermeture du
socket) et rendent l'état `cancelled`. `on_event(event, entry)` notifie
`("download", entry)` et `("upload", entry)` ; `DspEngine` en dérive les
réponses 1006/1005 et alimente `FileTransferService`.

Aucune dépendance externe (asyncio + stdlib).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import stat as filemode
import time
import urllib.parse
from typing import Any, Callable, Optional

DEFAULT_RECV_DIR = "/tmp/oplus-file-recv"
DEFAULT_MAX_UPLOAD = 2 * 1024 * 1024 * 1024
DOWNLOAD_CHUNK = 65536
MAX_HEADER_BYTES = 32768
READ_TIMEOUT = 20.0

STATUS_TEXT = {
    100: "Continue", 200: "OK", 204: "No Content", 206: "Partial Content",
    400: "Bad Request", 404: "Not Found", 405: "Method Not Allowed",
    409: "Conflict", 410: "Gone", 411: "Length Required",
    413: "Payload Too Large", 416: "Range Not Satisfiable",
    431: "Request Header Fields Too Large", 500: "Internal Server Error",
}

CORS_HEADERS = [
    ("Access-Control-Allow-Origin", "*"),
    ("Access-Control-Allow-Methods", "GET, HEAD, POST, PUT, OPTIONS"),
    ("Access-Control-Allow-Headers",
     "Content-Type, Content-Length, X-File-Name, X-File-Md5, X-File-Size, "
     "X-File-Session, Range"),
    ("Access-Control-Expose-Headers",
     "Content-Length, Content-Range, Accept-Ranges, X-File-Md5, X-File-Name, "
     "X-File-Size"),
]


class FileHttpError(ValueError):
    """Erreur HTTP du serveur de fichiers (`status`, `message`, `extra`)."""

    def __init__(self, status: int, message: str,
                 extra: Optional[list[tuple[str, str]]] = None) -> None:
        super().__init__(message)
        self.status = int(status)
        self.message = message
        self.extra = list(extra or [])


def sanitize_filename(raw: Any, fallback: str = "fichier.bin") -> str:
    """Réduit un nom reçu à un basename sûr (pas de chemin, contrôle, `..`)."""
    text = str(raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    text = "".join(ch for ch in text if ch >= " " and ch != "\x7f").strip()
    text = text.lstrip(".")
    if not text:
        return fallback
    if len(text) > 200:
        stem, ext = os.path.splitext(text)
        text = stem[: 200 - len(ext) - 8] + ext[-8:]
    return text


def unique_path(directory: str, name: str) -> str:
    """Chemin anti-collision : `nom.ext`, `nom (1).ext`, `nom (2).ext`…"""
    candidate = os.path.join(directory, name)
    if not os.path.exists(candidate):
        return candidate
    stem, ext = os.path.splitext(name)
    for index in range(1, 10000):
        candidate = os.path.join(directory, f"{stem} ({index}){ext}")
        if not os.path.exists(candidate):
            return candidate
    raise FileHttpError(409, f"collision de nom insatiable pour {name!r}")


def _desktop_open(path: str):
    if not os.path.isabs(path) or os.path.normpath(path) != path:
        raise OSError('chemin invalide')
    parts = path.split('/')[1:]
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    directory = os.open('/', flags)
    try:
        for part in parts[:-1]:
            child = os.open(part, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=directory)
    finally:
        os.close(directory)
    if not filemode.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError('fichier non ordinaire')
    return os.fdopen(fd, 'rb')


def _identity(info: os.stat_result) -> tuple:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _digest(handle, chunk: int = 1 << 20) -> str:
    digest = hashlib.md5()
    for block in iter(lambda: handle.read(chunk), b''):
        digest.update(block)
    return digest.hexdigest()


def file_md5(path: str, chunk: int = 1 << 20) -> str:
    with open(path, 'rb') as handle:
        return _digest(handle, chunk)


def parse_range(header: str, size: int) -> Optional[tuple[int, int]]:
    """`Range: bytes=…` → `(start, end)` inclusifs ; `None` = servir 200.

    Lève `FileHttpError(416)` si la plage est syntaxiquement valide mais
    insatisfaisable (début au-delà de la taille, suffixe nul, `end < start`).
    Une syntaxe invalide ou multi-plages est ignorée (RFC 9110).
    """
    text = (header or "").strip()
    if not text.lower().startswith("bytes="):
        return None
    spec = text[6:].strip()
    if not spec or "," in spec or "-" not in spec:
        return None
    first, _, last = spec.partition("-")
    first, last = first.strip(), last.strip()
    try:
        if first == "":
            if not last.isdigit():
                return None
            suffix = int(last)
            if suffix <= 0 or size <= 0:
                raise FileHttpError(
                    416, "plage suffixe insatisfaisable",
                    [("Content-Range", f"bytes */{size}")])
            return (max(0, size - suffix), size - 1)
        if not first.isdigit():
            return None
        start = int(first)
        if last == "":
            if start >= size:
                raise FileHttpError(
                    416, "début de plage au-delà de la taille",
                    [("Content-Range", f"bytes */{size}")])
            return (start, size - 1)
        if not last.isdigit():
            return None
        end = int(last)
        if start >= size or end < start:
            raise FileHttpError(
                416, "plage insatisfaisable",
                [("Content-Range", f"bytes */{size}")])
        return (start, min(end, size - 1))
    except FileHttpError:
        raise
    except ValueError:
        return None


class FileHttpServer:
    """Serveur HTTP/1.1 de fichiers (téléchargement PC→tél + upload tél→PC)."""

    def __init__(self, *, host: str = "0.0.0.0", port: int = 0,
                 public_ip: str = "127.0.0.1",
                 recv_dir: str = DEFAULT_RECV_DIR,
                 max_upload_bytes: int = DEFAULT_MAX_UPLOAD,
                 log: Optional[Callable[[str], None]] = None,
                 on_event: Optional[Callable[[str, dict], None]] = None) -> None:
        self.host = host
        self.port = int(port)
        self.public_ip = public_ip or "127.0.0.1"
        self.recv_dir = recv_dir
        self.max_upload_bytes = max(0, int(max_upload_bytes))
        self.log = log or (lambda _msg: None)
        self.on_event = on_event
        self.running = False
        self._server: Optional[asyncio.AbstractServer] = None
        self._writers: set[asyncio.StreamWriter] = set()
        self.downloads: dict[str, dict] = {}
        self.uploads: dict[str, dict] = {}
        self._download_writers: dict[str, set[asyncio.StreamWriter]] = {}
        self._md5_cache: dict[tuple, str] = {}

    # ------------------------------------------------------------ cycle de vie
    async def start(self) -> int:
        if self.running:
            return self.port
        os.makedirs(self.recv_dir, exist_ok=True)
        self._server = await asyncio.start_server(
            self._handle_conn, self.host, self.port,
            limit=MAX_HEADER_BYTES)
        sock = self._server.sockets[0]
        self.port = sock.getsockname()[1]
        self.running = True
        self.log(f"écoute http://{self.host}:{self.port} "
                 f"(public={self.public_ip}:{self.port}, recv={self.recv_dir})")
        return self.port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
        for token, entry in list(self.downloads.items()):
            if entry.get('_peer'):
                self.revoke_download(token)
        for writer in list(self._writers):
            self._close_writer(writer)
        deadline = time.monotonic() + 1.5
        while self._writers and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        if self._server is not None:
            try:
                await self._server.wait_closed()
            except Exception:  # noqa: BLE001 — fermeture best-effort
                pass
        self._server = None
        self.running = False
        self.log("arrêté")

    def endpoint(self) -> tuple[str, int]:
        return (self.public_ip, self.port)

    def base_url(self) -> str:
        return f"http://{self.public_ip}:{self.port}"

    # --------------------------------------------------------------- transferts
    def register_download(self, path: str, *, name: str = "", md5: str = "",
                          session_code: str = "",
                          transfer_id: str = "", desktop_peer: str = "",
                          desktop_identity: Optional[list[str]] = None) -> dict:
        """Déclare un fichier local à servir (token + URL HTTP)."""
        expected_md5 = (md5 or "").strip().lower()
        if desktop_peer:
            try:
                with _desktop_open(path) as handle:
                    stat = os.fstat(handle.fileno())
                    selected = [str(stat.st_dev), str(stat.st_ino), str(stat.st_ctime_ns)]
                    if desktop_identity is not None and desktop_identity != selected:
                        raise OSError('sélection modifiée')
                    expected_md5 = _digest(handle)
                    if _identity(os.fstat(handle.fileno())) != _identity(stat):
                        raise OSError('source modifiée')
            except (OSError, ValueError, TypeError):
                raise FileHttpError(404, 'source indisponible') from None
        else:
            if not path or not os.path.isfile(path):
                raise FileHttpError(404, f"fichier introuvable: {path!r}")
            stat = os.stat(path)
        clean_name = sanitize_filename(name or os.path.basename(path))
        if not expected_md5:
            key = (path, stat.st_size, stat.st_mtime_ns)
            expected_md5 = self._md5_cache.get(key, "")
            if not expected_md5:
                expected_md5 = file_md5(path)
                self._md5_cache[key] = expected_md5
        token = secrets.token_hex(8)
        while token in self.downloads:
            token = secrets.token_hex(8)
        url = (f"{self.base_url()}/file/{token}/"
               f"{urllib.parse.quote(clean_name, safe='')}")
        entry = {
            "kind": "download", "token": token, "path": path,
            "name": clean_name, "size": stat.st_size, "md5": expected_md5,
            "sessionCode": session_code, "transferId": transfer_id,
            "url": url, "state": "pending", "bytesSent": 0, "requests": 0,
            "ranges": [], "error": "", "createdAt": int(time.time() * 1000),
            "finishedAt": 0,
        }
        if desktop_peer:
            entry['_peer'] = desktop_peer
            entry['_identity'] = _identity(stat)
            entry['_expires'] = time.monotonic() + 300
            entry['_timer'] = asyncio.get_running_loop().call_later(300, self.revoke_download, token)
        self.downloads[token] = entry
        self.log('Téléchargement prêt')
        return self.public_entry(entry)

    def register_upload(self, *, name: str, size: int = 0, md5: str = "",
                        session_code: str = "",
                        transfer_id: str = "") -> dict:
        """Réserve un emplacement d'upload (uploadId + URL HTTP)."""
        clean_name = sanitize_filename(name)
        upload_id = secrets.token_hex(8)
        while upload_id in self.uploads:
            upload_id = secrets.token_hex(8)
        url = f"{self.base_url()}/upload/{upload_id}"
        entry = {
            "kind": "upload", "uploadId": upload_id, "name": clean_name,
            "expectedSize": int(size or 0),
            "expectedMd5": (md5 or "").strip().lower(),
            "sessionCode": session_code, "transferId": transfer_id,
            "url": url, "state": "pending", "bytesReceived": 0, "md5": "",
            "savedPath": "", "error": "", "createdAt": int(time.time() * 1000),
            "finishedAt": 0, "overwrite": False,
        }
        self.uploads[upload_id] = entry
        self.log(f"upload attendu {clean_name} (size={entry['expectedSize']} "
                 f"md5={entry['expectedMd5'] or '-'}) id={upload_id} "
                 f"session={session_code!r} -> {url}")
        return self.public_entry(entry)

    def cancel_download(self, token: str, reason: str = "") -> dict:
        entry = self.downloads.get(token)
        if entry is None:
            raise FileHttpError(404, f"téléchargement inconnu: {token!r}")
        self._cancel_download(entry, reason)
        return self.public_entry(entry)

    def cancel_upload(self, upload_id: str, reason: str = "") -> dict:
        entry = self.uploads.get(upload_id)
        if entry is None:
            raise FileHttpError(404, f"upload inconnu: {upload_id!r}")
        self._cancel_upload(entry, reason)
        return self.public_entry(entry)

    def revoke_downloads(self, session_code: str) -> int:
        """Révoque aussi les URL déjà utilisées, sans toucher aux fichiers."""
        if not session_code:
            return 0
        tokens = [token for token, entry in self.downloads.items()
                  if entry["sessionCode"] == session_code]
        for token in tokens:
            self.revoke_download(token)
        return len(tokens)

    def revoke_download(self, token: str) -> None:
        entry = self.downloads.pop(token, None)
        if entry is None:
            return
        entry['state'] = 'cancelled'
        if '_timer' in entry:
            entry['_timer'].cancel()
        for writer in self._download_writers.pop(token, set()):
            self._close_writer(writer)

    def _authorized_download(self, token: str, writer: asyncio.StreamWriter) -> Optional[dict]:
        entry = self.downloads.get(token)
        if entry and entry.get('_peer'):
            if time.monotonic() >= entry['_expires']:
                self.revoke_download(token)
                return None
            peer = writer.get_extra_info('peername')
            if not peer or peer[0] != entry['_peer']:
                return None
        return entry

    def cancel_session(self, session_code: str, reason: str = "",
                       kind: str = "all") -> int:
        """Annule les transferts d'une session (`kind`: all|download|upload)."""
        if not session_code:
            return 0
        cancelled = 0
        if kind in ("all", "download"):
            for entry in list(self.downloads.values()):
                if entry.get('_peer') and entry.get('sessionCode') == session_code:
                    self.revoke_download(entry['token'])
                    cancelled += 1
                elif (entry.get("sessionCode") == session_code
                        and entry["state"] in ("pending", "active", "partial")):
                    self._cancel_download(entry, reason)
                    cancelled += 1
        if kind in ("all", "upload"):
            for entry in list(self.uploads.values()):
                if (entry.get("sessionCode") == session_code
                        and entry["state"] in ("pending", "active")):
                    self._cancel_upload(entry, reason)
                    cancelled += 1
        if cancelled:
            self.log(f"session {session_code!r} : {cancelled} transfert(s) "
                     f"annulé(s) ({reason or 'sans raison'})")
        return cancelled

    def _cancel_download(self, entry: dict, reason: str) -> None:
        if entry["state"] in ("done", "cancelled"):
            return
        entry["state"] = "cancelled"
        entry["error"] = reason
        entry["finishedAt"] = int(time.time() * 1000)
        for writer in list(self._download_writers.get(entry["token"], ())):
            self._close_writer(writer)
        self._notify("download", entry)

    def _cancel_upload(self, entry: dict, reason: str) -> None:
        if entry["state"] in ("done", "failed", "cancelled"):
            return
        entry["state"] = "cancelled"
        entry["error"] = reason
        entry["finishedAt"] = int(time.time() * 1000)
        tmp_path = entry.get("_tmp")
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        writer = entry.get("_writer")
        if writer is not None:
            self._close_writer(writer)

    # -------------------------------------------------------------------- état
    def public_entry(self, entry: dict) -> dict:
        return {key: value for key, value in entry.items()
                if not key.startswith("_")}

    def snapshot(self) -> dict:
        return {
            "running": self.running, "port": self.port,
            "public_ip": self.public_ip, "base_url": self.base_url(),
            "recv_dir": self.recv_dir,
            "downloads": [self.public_entry(entry)
                          for entry in self.downloads.values()],
            "uploads": [self.public_entry(entry)
                        for entry in self.uploads.values()],
        }

    def _notify(self, event: str, entry: dict) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(event, self.public_entry(entry))
        except Exception as exc:  # noqa: BLE001 — un abonné ne casse pas le serveur
            self.log(f"on_event({event}) en échec : {exc!r}")

    # ------------------------------------------------------------------- HTTP
    async def _handle_conn(self, reader: asyncio.StreamReader,
                           writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        try:
            await self._serve(reader, writer)
        except (ConnectionError, asyncio.IncompleteReadError,
                asyncio.CancelledError):
            pass
        finally:
            self._writers.discard(writer)
            self._close_writer(writer)

    def _close_writer(self, writer: asyncio.StreamWriter) -> None:
        try:
            if not writer.is_closing():
                writer.close()
        except Exception:  # noqa: BLE001
            pass

    async def _serve(self, reader: asyncio.StreamReader,
                     writer: asyncio.StreamWriter) -> None:
        try:
            raw_head = await asyncio.wait_for(
                reader.readuntil(b"\r\n\r\n"), READ_TIMEOUT)
        except asyncio.IncompleteReadError:
            return
        except asyncio.LimitOverrunError:
            await self._send_error(writer, 431, "en-têtes trop volumineux")
            return
        except asyncio.TimeoutError:
            return
        if len(raw_head) > MAX_HEADER_BYTES:
            await self._send_error(writer, 431, "en-têtes trop volumineux")
            return
        lines = raw_head.decode("latin-1").split("\r\n")
        request_line = lines[0].strip()
        parts = request_line.split(" ")
        if len(parts) != 3 or not parts[2].upper().startswith("HTTP/"):
            await self._send_error(writer, 400, "ligne de requête invalide")
            return
        method, target, _version = parts
        method = method.upper()
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if not line:
                continue
            name, sep, value = line.partition(":")
            if not sep:
                await self._send_error(writer, 400, "en-tête invalide")
                return
            key = name.strip().lower()
            if key not in headers:
                headers[key] = value.strip()
        split = urllib.parse.urlsplit(target)
        query = urllib.parse.parse_qs(split.query, keep_blank_values=True)
        segments = [seg for seg in split.path.split("/") if seg]

        def qp(*names: str) -> str:
            for candidate in names:
                values = query.get(candidate)
                if values:
                    return values[0]
            return ""

        if method == "OPTIONS":
            await self._write_head(writer, 204, [])
            return
        if not segments:
            await self._send_error(writer, 404, "route inconnue")
            return
        head = segments[0]
        if head in ("health", "transfers") and len(segments) == 1:
            if method != "GET":
                await self._send_error(writer, 405, "méthode non autorisée")
                return
            await self._send_json(writer, 200, {
                "status": "ok", "port": self.port,
                "downloads": len(self.downloads),
                "uploads": len(self.uploads)})
            return
        if head == "info" and len(segments) == 2:
            if method != "GET":
                await self._send_error(writer, 405, "méthode non autorisée")
                return
            token = urllib.parse.unquote(segments[1])
            entry = self._authorized_download(token, writer)
            if entry is None:
                await self._send_error(writer, 404, "téléchargement inconnu")
                return
            await self._send_json(writer, 200, {
                key: entry[key] for key in ("size", "state", "bytesSent", "requests")
            })
            return
        if head == "file" and len(segments) >= 2:
            if method not in ("GET", "HEAD"):
                await self._send_error(writer, 405, "méthode non autorisée")
                return
            token = urllib.parse.unquote(segments[1])
            await self._serve_download(writer, token, headers, method == "HEAD")
            return
        if head == "upload" and len(segments) in (1, 2):
            if method not in ("POST", "PUT"):
                await self._send_error(writer, 405, "méthode non autorisée")
                return
            upload_id = (urllib.parse.unquote(segments[1])
                         if len(segments) == 2 else "")
            await self._serve_upload(reader, writer, upload_id, headers, qp)
            return
        await self._send_error(writer, 404, "route inconnue")

    # ------------------------------------------------------------- réponses
    async def _write_head(self, writer: asyncio.StreamWriter, status: int,
                          headers: list[tuple[str, str]]) -> None:
        lines = [f"HTTP/1.1 {status} {STATUS_TEXT.get(status, 'Error')}"]
        lines += [f"{name}: {value}" for name, value in CORS_HEADERS]
        lines += [f"{name}: {value}" for name, value in headers]
        lines.append("Connection: close")
        try:
            writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
            await writer.drain()
        except ConnectionError:
            pass

    async def _send_json(self, writer: asyncio.StreamWriter, status: int,
                         payload: dict,
                         extra: Optional[list[tuple[str, str]]] = None) -> None:
        body = json.dumps(payload, ensure_ascii=False,
                          separators=(",", ":")).encode("utf-8")
        headers = [("Content-Type", "application/json; charset=utf-8"),
                   ("Content-Length", str(len(body))),
                   ("Cache-Control", "no-store")] + list(extra or [])
        await self._write_head(writer, status, headers)
        try:
            writer.write(body)
            await writer.drain()
        except ConnectionError:
            pass

    async def _send_error(self, writer: asyncio.StreamWriter, status: int,
                          message: str,
                          extra: Optional[list[tuple[str, str]]] = None) -> None:
        await self._send_json(writer, status,
                              {"status": "error", "error": message}, extra)

    # ---------------------------------------------------------- téléchargement
    async def _serve_download(self, writer: asyncio.StreamWriter, token: str,
                              headers: dict, head_only: bool) -> None:
        entry = self._authorized_download(token, writer)
        if entry is None:
            await self._send_error(writer, 404, "téléchargement inconnu")
            return
        if entry["state"] == "cancelled":
            await self._send_error(writer, 410, "transfert annulé")
            return
        path = entry["path"]
        if not entry.get('_peer') and not os.path.isfile(path):
            await self._send_error(writer, 404, 'fichier introuvable')
            return
        try:
            handle = _desktop_open(path) if entry.get('_peer') else open(path, 'rb')
        except OSError:
            if entry.get('_peer'):
                self.revoke_download(token)
            await self._send_error(writer, 404, 'fichier introuvable')
            return
        with handle:
            info = os.fstat(handle.fileno())
            if entry.get('_peer') and _identity(info) != entry['_identity']:
                self.revoke_download(token)
                await self._send_error(writer, 404, 'source indisponible')
                return
            await self._stream_download(writer, entry, headers, head_only, handle, info.st_size)

    async def _stream_download(self, writer, entry, headers, head_only, handle, size):
        token = entry['token']
        entry["size"] = size
        try:
            byte_range = parse_range(headers.get("range", ""), size)
        except FileHttpError as exc:
            await self._send_error(writer, exc.status, exc.message, exc.extra)
            return
        start, end = byte_range if byte_range else (0, max(0, size - 1))
        length = (end - start + 1) if size else 0
        status = 206 if byte_range else 200
        disposition = urllib.parse.quote(entry["name"], safe="")
        out_headers = [
            ("Content-Type", "application/octet-stream"),
            ("Content-Length", str(length)),
            ("Accept-Ranges", "bytes"),
            ("Content-Disposition",
             f"attachment; filename*=UTF-8''{disposition}"),
            ("X-File-Name", disposition),
            ("X-File-Size", str(size)),
            ("X-File-Md5", entry["md5"]),
            ("ETag", f'"{entry["md5"]}"'),
            ("Cache-Control", "no-store"),
        ]
        if byte_range:
            out_headers.append(
                ("Content-Range", f"bytes {start}-{end}/{size}"))
        await self._write_head(writer, status, out_headers)
        if entry['state'] == 'cancelled':
            return
        if head_only:
            entry["headRequests"] = entry.get("headRequests", 0) + 1
            return
        self._download_writers.setdefault(token, set()).add(writer)
        if entry["state"] not in ("done", "active"):
            entry["state"] = "active"
        entry["requests"] += 1
        entry["ranges"].append([start, end])
        if len(entry["ranges"]) > 64:
            del entry["ranges"][:-64]
        sent_now = 0
        error_text = ""
        try:
            handle.seek(start)
            remaining = length
            while remaining > 0:
                if entry['state'] == 'cancelled':
                    return
                chunk = handle.read(min(DOWNLOAD_CHUNK, remaining))
                if entry.get('_peer') and (time.monotonic() >= entry['_expires'] or
                        _identity(os.fstat(handle.fileno())) != entry['_identity']):
                    self.revoke_download(token)
                    return
                if not chunk:
                    raise FileHttpError(500, 'fichier tronqué')
                writer.write(chunk)
                await writer.drain()
                remaining -= len(chunk)
                sent_now += len(chunk)
                entry['bytesSent'] += len(chunk)
        except FileHttpError as exc:
            error_text = exc.message
        except (ConnectionError, OSError) as exc:
            error_text = f"{exc.__class__.__name__}: {exc}"
        finally:
            self._download_writers.get(token, set()).discard(writer)
        if entry["state"] == "cancelled":
            return
        entry["finishedAt"] = int(time.time() * 1000)
        if error_text:
            entry["state"] = "aborted"
            entry["error"] = error_text
        elif byte_range and not (start == 0 and end == size - 1):
            entry["state"] = "partial"
        else:
            entry["state"] = "done"
            entry["error"] = ""
        self._notify("download", entry)
        if error_text and entry.get('_peer'):
            self.revoke_download(token)
        self.log(f"Téléchargement : {entry['state']} +{sent_now} o")

    # ------------------------------------------------------------------ upload
    async def _serve_upload(self, reader: asyncio.StreamReader,
                            writer: asyncio.StreamWriter, upload_id: str,
                            headers: dict,
                            qp: Callable[..., str]) -> None:
        if upload_id:
            entry = self.uploads.get(upload_id)
            if entry is None:
                await self._send_error(writer, 404, "upload inconnu")
                return
            if entry["state"] in ("done", "failed", "cancelled"):
                await self._send_error(
                    writer, 409,
                    f"upload déjà terminé ({entry['state']})")
                return
        else:
            name = (qp("name", "fileName", "filename")
                    or headers.get("x-file-name", ""))
            if not name:
                await self._send_error(writer, 400, "nom de fichier manquant")
                return
            size_raw = qp("size") or headers.get("x-file-size", "")
            try:
                size = int(size_raw) if size_raw else 0
            except ValueError:
                await self._send_error(writer, 400, "size invalide")
                return
            try:
                reg = self.register_upload(
                    name=name, size=max(0, size),
                    md5=qp("md5") or headers.get("x-file-md5", ""),
                    session_code=(qp("session", "sessionCode")
                                  or headers.get("x-file-session", "")))
            except FileHttpError as exc:
                await self._send_error(writer, exc.status, exc.message)
                return
            entry = self.uploads[reg["uploadId"]]
        entry["overwrite"] = qp("overwrite") in ("1", "true", "yes")
        raw_length = headers.get("content-length")
        if raw_length is None:
            await self._send_error(writer, 411, "Content-Length requis")
            return
        try:
            length = int(raw_length)
        except ValueError:
            await self._send_error(writer, 400, "Content-Length invalide")
            return
        if length < 0:
            await self._send_error(writer, 400, "Content-Length négatif")
            return
        if self.max_upload_bytes and length > self.max_upload_bytes:
            await self._send_error(
                writer, 413,
                f"fichier trop volumineux ({length} > "
                f"{self.max_upload_bytes} octets)")
            return
        if entry["expectedSize"] and length != entry["expectedSize"]:
            await self._fail_upload(
                writer, entry, 400,
                f"taille reçue {length} != attendue {entry['expectedSize']}")
            return
        if headers.get("expect", "").lower() == "100-continue":
            writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
            await writer.drain()
        entry["state"] = "active"
        entry["_writer"] = writer
        entry_dir = self.recv_dir
        tmp_path = os.path.join(
            entry_dir,
            f".upload-{entry['uploadId']}-{secrets.token_hex(4)}.part")
        entry["_tmp"] = tmp_path
        digest = hashlib.md5()
        received = 0
        incomplete = False
        try:
            with open(tmp_path, "wb") as handle:
                remaining = length
                while remaining > 0:
                    if entry["state"] == "cancelled":
                        break
                    chunk = await reader.read(min(DOWNLOAD_CHUNK, remaining))
                    if not chunk:
                        incomplete = True
                        break
                    handle.write(chunk)
                    digest.update(chunk)
                    remaining -= len(chunk)
                    received += len(chunk)
                    entry["bytesReceived"] = received
        except (ConnectionError, OSError):
            incomplete = True
        finally:
            entry.pop("_writer", None)
        if entry["state"] == "cancelled":
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            entry.pop("_tmp", None)
            return
        if incomplete or received != length:
            self._discard_tmp(entry, tmp_path)
            await self._fail_upload(
                writer, entry, 400,
                f"corps incomplet ({received}/{length} octets)")
            return
        actual_md5 = digest.hexdigest()
        entry["md5"] = actual_md5
        if entry["expectedMd5"] and actual_md5.lower() != entry["expectedMd5"]:
            self._discard_tmp(entry, tmp_path)
            await self._fail_upload(
                writer, entry, 400,
                f"MD5 reçu {actual_md5} != attendu {entry['expectedMd5']}")
            return
        try:
            os.makedirs(entry_dir, exist_ok=True)
            if entry["overwrite"]:
                final_path = os.path.join(entry_dir, entry["name"])
            else:
                final_path = unique_path(entry_dir, entry["name"])
            os.replace(tmp_path, final_path)
        except (OSError, FileHttpError) as exc:
            self._discard_tmp(entry, tmp_path)
            await self._fail_upload(writer, entry, 500,
                                    f"enregistrement impossible: {exc}")
            return
        entry.pop("_tmp", None)
        entry["savedPath"] = final_path
        entry["expectedSize"] = entry["expectedSize"] or received
        entry["state"] = "done"
        entry["error"] = ""
        entry["finishedAt"] = int(time.time() * 1000)
        self.log(f"upload {entry['name']} id={entry['uploadId']} "
                 f"{received} o md5={actual_md5} -> {final_path}")
        await self._send_json(writer, 200, {
            "status": "ok", "uploadId": entry["uploadId"],
            "fileName": entry["name"], "savedPath": final_path,
            "size": received, "md5": actual_md5,
            "sessionCode": entry["sessionCode"]})
        self._notify("upload", entry)

    def _discard_tmp(self, entry: dict, tmp_path: str) -> None:
        entry.pop("_tmp", None)
        try:
            os.unlink(tmp_path)
        except OSError:
            pass

    async def _fail_upload(self, writer: asyncio.StreamWriter, entry: dict,
                           status: int, message: str) -> None:
        entry["state"] = "failed"
        entry["error"] = message
        entry["finishedAt"] = int(time.time() * 1000)
        entry.pop("_tmp", None)
        self.log(f"upload échoué {entry['name']} id={entry['uploadId']} : "
                 f"{message}")
        await self._send_json(writer, status, {
            "status": "error", "error": message,
            "uploadId": entry["uploadId"], "fileName": entry["name"]})
        self._notify("upload", entry)
