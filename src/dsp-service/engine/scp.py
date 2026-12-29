"""Répondeur SCP (:10152) : handshake ECDH + canal chiffré, miroir de l'officiel.

Porté de `oconnect/protocol/scp_responder.py` legacy (handshake hello/fiche/ver/
salt/key-change/oobkey-finished, canal AES-GCM, `SYNC_SECURE` qui transmet au
téléphone notre `ksc` + `kscAlias` pour l'auth EPI).

Adaptations Linux (cf. engine/__init__.py) :
  * identité de signature : clé ECDSA P-256 locale persistée
    (`/tmp/oplus-dsp-scp-identity.pem`, surcharge `OCONNECT_SCP_IDENTITY_KEY`) —
    le legacy signait avec l'identité Windows `ndsf.db` indisponible ici ; un
    fichier JSON au format legacy (`SCP_IDENTITY_JSON`) reste accepté ;
  * pas de WebSocket synergy (`announce_synergy`) ni sonde 10153.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import struct
import time
from typing import Callable, Optional

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from config import DEVICE_NAME
from . import ukey2

CURVE = ec.SECP256R1()

PROTO_THREADED = 0x30
SCP_PORT_DEFAULT = 10152
AUTH_TIMEOUT = 20.0

MSG_HELLO, MSG_SYNC, MSG_SYNC_SECURE = 0, 1, 2
MSG_UKEY2_INIT, MSG_UKEY2_FINISHED = 3, 4
MSG_DISCONNECT = 65535


# ------------------------------------------------------------------ protobuf
def read_varint(b: bytes, i: int):
    v, shift = 0, 0
    while i < len(b):
        c = b[i]
        i += 1
        v |= (c & 0x7F) << shift
        shift += 7
        if not (c & 0x80):
            return v, i
    raise ValueError("varint tronqué")


def pb_varint(n: int) -> bytes:
    n &= (1 << 64) - 1
    out = b""
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out += bytes([b | 0x80])
        else:
            return out + bytes([b])


def pb_int(field: int, n: int) -> bytes:
    return bytes([field << 3 | 0]) + pb_varint(n)


def pb_bytes(field: int, data: bytes) -> bytes:
    return bytes([field << 3 | 2]) + pb_varint(len(data)) + data


def pb_fields(b: bytes) -> dict:
    out, i = {}, 0
    while i < len(b):
        key, i = read_varint(b, i)
        f, wt = key >> 3, key & 7
        if wt == 0:
            v, i = read_varint(b, i)
        elif wt == 2:
            ln, i = read_varint(b, i)
            v, i = b[i:i + ln], i + ln
        elif wt == 5:
            v, i = b[i:i + 4], i + 4
        elif wt == 1:
            v, i = b[i:i + 8], i + 8
        else:
            raise ValueError(f"wire type {wt}")
        out[f] = v
    return out


def _mirror(frame: bytes, inner_tag_index: int) -> bytes:
    """Miroir : byte1 -> 0x34, varint de sous-message indexé += 1."""
    out = bytearray(frame)
    body = frame[12:]
    if body[0] == 0x08:
        _, off = read_varint(body, 1)
        prefix = body[:off]
    else:
        prefix = b""
        off = 0
    if body[off] != 0x12:
        raise ValueError(f"pas de sous-message field2: {body[:12].hex()}")
    mlen, i = read_varint(body, off + 1)
    inner = body[i:i + mlen]
    rest = body[i + mlen:]
    j, idx, new_inner = 0, 0, b""
    while j < len(inner):
        tag, j2 = read_varint(inner, j)
        wire = tag & 7
        if wire == 0:
            v, j3 = read_varint(inner, j2)
            new_inner += inner[j:j2] + pb_varint(
                v + 1 if idx == inner_tag_index else v)
            j = j3
            idx += 1
        elif wire == 2:
            ln, j3 = read_varint(inner, j2)
            new_inner += inner[j:j3 + ln]
            j = j3 + ln
            idx += 1
        else:
            raise ValueError(f"wire inconnu {wire}")
    new_body = prefix + b"\x12" + pb_varint(len(new_inner)) + new_inner + rest
    out[1] = 0x34
    out[2:4] = struct.pack(">H", len(new_body))
    return bytes(out[:12] + new_body)


def _frame_out(frame: bytes, new_body: bytes) -> bytes:
    out = bytearray(frame)
    out[1] = 0x34
    out[2:4] = struct.pack(">H", len(new_body))
    return bytes(out[:12] + new_body)


def _json_from_frame(frame: bytes):
    body = frame[12:]
    _, off = read_varint(body, 1)
    mlen, i = read_varint(body, off + 1)
    return json.loads(body[i:i + mlen]), body, off, mlen, i


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


# ------------------------------------------------------------------ identité
class ScpIdentity:
    """Clé ECDSA P-256 qui signe le transcript SCP (`tpks`) et fournit `pk`/`pks`."""

    def __init__(self, key: ec.EllipticCurvePrivateKey, pk: bytes, cert: bytes):
        self.key = key
        self.pk = pk
        self.cert = cert

    def sign(self, data: bytes) -> bytes:
        return self.key.sign(data, ec.ECDSA(hashes.SHA256()))

    @classmethod
    def from_private_key(cls, key, cert: Optional[bytes] = None,
                         pk: Optional[bytes] = None) -> "ScpIdentity":
        if pk is None:
            n = key.public_key().public_numbers()
            pk = n.x.to_bytes(32, "big") + n.y.to_bytes(32, "big")
        if cert is None:
            cert = key.sign(pk, ec.ECDSA(hashes.SHA256()))
        return cls(key, pk, cert)

    @classmethod
    def load_or_create(cls, path: str) -> "ScpIdentity":
        if os.path.exists(path):
            with open(path, "rb") as handle:
                raw = handle.read()
            try:
                key = serialization.load_pem_private_key(raw, None)
            except ValueError:
                key = serialization.load_der_private_key(raw, None)
            return cls.from_private_key(key)
        key = ec.generate_private_key(CURVE)
        pem = key.private_bytes(serialization.Encoding.PEM,
                                serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(pem)
        return cls.from_private_key(key)

    @classmethod
    def from_legacy_json(cls, path: str) -> "ScpIdentity":
        """Fichier `ndsf` legacy : `{private_key, public_key, key_signature}` b64."""
        with open(path, "r", encoding="utf-8") as handle:
            d = json.load(handle)
        key = serialization.load_der_private_key(
            base64.b64decode(d["private_key"]), password=None)
        pk = base64.b64decode(d["public_key"])[1:]
        cert = base64.b64decode(d["key_signature"])
        return cls(key, pk, cert)


class ScpSession:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                 peer) -> None:
        self.reader = reader
        self.writer = writer
        self.peer = peer
        self.state: dict = {}
        self.closed = False

    def send(self, data: bytes) -> None:
        if self.closed:
            raise OSError("session SCP fermée")
        self.writer.write(data)


class ScpResponder:
    def __init__(self, *, device_id: str, ksc: bytes, alias: bytes,
                 log: Callable[[str], None],
                 identity_path: Optional[str] = None,
                 legacy_identity: Optional[str] = None,
                 device_name: str = DEVICE_NAME,
                 model_id: str = "000000",
                 on_peer: Optional[Callable[[str, str], None]] = None,
                 require_authorization: bool = False,
                 on_connect_request: Optional[Callable] = None) -> None:
        self.device_id = device_id.upper()
        self.ksc = ksc
        self.alias = alias
        self.device_name = device_name or DEVICE_NAME
        self.model_id = model_id or "000000"
        self.log = log
        self.identity_path = identity_path or "/tmp/oplus-dsp-scp-identity.pem"
        self.legacy_identity = legacy_identity
        self.on_peer = on_peer
        self.require_authorization = bool(require_authorization)
        self.on_connect_request = on_connect_request
        self.identity: Optional[ScpIdentity] = None
        self.port = SCP_PORT_DEFAULT
        self._server: Optional[asyncio.AbstractServer] = None
        self._sessions: set[ScpSession] = set()
        self._probes: dict[tuple[str, int], asyncio.Task] = {}

    async def start(self, host: str, port: int) -> int:
        if self.legacy_identity:
            self.identity = ScpIdentity.from_legacy_json(self.legacy_identity)
        else:
            self.identity = ScpIdentity.load_or_create(self.identity_path)
        self._server = await asyncio.start_server(self._handle, host, port)
        self.port = self._server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        for task in list(self._probes.values()):
            task.cancel()
        self._probes.clear()
        for session in list(self._sessions):
            self._close(session)
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    def close_sessions(self, ip: Optional[str] = None) -> int:
        """Ferme les sessions SCP ciblées (toutes si `ip` est absent)."""
        closed = 0
        for session in list(self._sessions):
            if ip and str(session.peer[0]) != ip:
                continue
            self._close(session)
            closed += 1
        return closed

    def _close(self, session: ScpSession) -> None:
        if session.closed:
            return
        session.closed = True
        timer = session.state.pop("auth_timer", None)
        if timer is not None:
            timer.cancel()
        session.state.pop("pending_sync", None)
        self._sessions.discard(session)
        try:
            session.writer.close()
        except Exception:  # noqa: BLE001
            pass

    async def _handle(self, reader: asyncio.StreamReader,
                      writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername") or ("?", 0)
        session = ScpSession(reader, writer, peer)
        self._sessions.add(session)
        self.log(f"SCP-CONNECTED {peer}")
        self._start_cloud_probe(str(peer[0]))
        buf = b""
        try:
            while True:
                chunk = await reader.read(65536)
                if not chunk:
                    break
                buf += chunk
                while len(buf) >= 12:
                    plen = struct.unpack(">H", buf[2:4])[0]
                    if len(buf) < 12 + plen:
                        break
                    pkt, buf = buf[:12 + plen], buf[12 + plen:]
                    self._on_packet(session, pkt)
        except (OSError, asyncio.CancelledError):
            pass
        finally:
            self._close(session)
            self.log(f"SCP-CLOSED {peer}")

    # ------------------------------------------- sonde LAN (CloudProbeConnection)
    def _start_cloud_probe(self, peer_ip: str) -> None:
        """Le téléphone attend que le pair se connecte à lui sur 10153
        (`CloudProbeConnection.startListenProbe`, legacy `probe_phone`) pour valider
        le chemin LAN ; sinon `lan probe fail, retry other connect` + DISCONNECT
        « wlan connect failed ». Fenêtre ~2 s (PairContract), on réessaie ~8 s."""
        if os.environ.get("DSP_CLOUD_PROBE", "1") == "0":
            return
        try:
            port = int(os.environ.get("DSP_CLOUD_PROBE_PORT", "10153"))
            tries = int(os.environ.get("DSP_CLOUD_PROBE_TRIES", "40"))
            delay = float(os.environ.get("DSP_CLOUD_PROBE_DELAY", "0.2"))
        except ValueError:
            port, tries, delay = 10153, 40, 0.2
        key = (peer_ip, port)
        if key in self._probes:
            return
        self._probes[key] = asyncio.ensure_future(
            self._cloud_probe(peer_ip, port, tries, delay))

    async def _cloud_probe(self, ip: str, port: int, tries: int,
                           delay: float) -> None:
        try:
            for _ in range(max(1, tries)):
                try:
                    reader, writer = await asyncio.open_connection(ip, port)
                except (OSError, asyncio.TimeoutError):
                    await asyncio.sleep(delay)
                    continue
                self.log(f"SCP sonde LAN {ip}:{port} connectée (CloudProbe)")
                try:
                    while await reader.read(4096):
                        pass
                except (OSError, asyncio.CancelledError):
                    pass
                finally:
                    try:
                        writer.close()
                    except Exception:  # noqa: BLE001
                        pass
                self.log(f"SCP sonde LAN {ip}:{port} fermée")
                return
            self.log(f"SCP sonde LAN {ip}:{port} impossible ({tries} essais)")
        finally:
            self._probes.pop((ip, port), None)

    # ---------------------------------------------------------------- trames
    def _on_packet(self, session: ScpSession, pkt: bytes) -> None:
        if session.closed:
            return
        mtype = pkt[1]
        if mtype & 0xF8 == 0x38:
            self._on_channel_frame(session, pkt)
            return
        if mtype == PROTO_THREADED and pkt[12:15] == b"\x08\x07\x12":
            pl, ln = pkt[12:][3:], pkt[12:][2]
            session.state["peer_nonce"] = pl[:ln]
            self.log(f"SCP peer OOBKEY_FINISHED nonce={pl[:ln].hex()}")
            return
        if (self.require_authorization and pkt[12:].startswith(b"\x08\x01\x12")
                and not session.state.get("authorized")):
            if "auth_timer" in session.state:
                return
            if self.on_connect_request is None:
                self.reject_session(session)
                return
            session.state["pending_sync"] = pkt
            self._note_fiche(session, pkt[12:])
            session.state["auth_timer"] = asyncio.get_running_loop().call_later(
                AUTH_TIMEOUT, self.reject_session, session)
            try:
                self.on_connect_request(session, dict(session.state.get("fiche") or {}))
            except Exception as exc:  # noqa: BLE001
                self.reject_session(session)
                self.log(f"on_connect_request en échec : {exc!r}")
            return
        if (self.require_authorization and not session.state.get("authorized")
                and not pkt[12:].startswith(b"\x12")):
            return
        try:
            reply = self._reply_for(session, pkt)
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            self.log(f"SCP message {mtype:#04x} illisible ({exc!r})")
            reply = None
        if reply:
            session.send(reply)

    def _flush_pending_sync(self, session: ScpSession) -> bool:
        frame = session.state.pop("pending_sync", None)
        if frame is None or session.closed:
            return False
        try:
            reply = self._reply_for(session, frame)
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            self.log(f"SCP SYNC différé illisible ({exc!r})")
            return False
        if reply:
            session.send(reply)
        return True

    def authorize_session(self, session: ScpSession) -> bool:
        """`/accept_connection` : libère le SYNC SCP retenu (handshake poursuit)."""
        if session.closed:
            return False
        timer = session.state.get("auth_timer")
        if self.require_authorization:
            if timer is None:
                return False
            if asyncio.get_running_loop().time() >= timer.when():
                self.reject_session(session)
                return False
        if timer is not None:
            timer.cancel()
            del session.state["auth_timer"]
        session.state["authorized"] = True
        return self._flush_pending_sync(session) or bool(session.state.get("authorized"))

    def reject_session(self, session: ScpSession) -> bool:
        """`/reject_connection` : ferme la session SCP en attente (pas de SYNC)."""
        if session.closed:
            return False
        session.state["auth_rejected"] = True
        self._close(session)
        return True

    def _reply_for(self, session: ScpSession, frame: bytes) -> Optional[bytes]:
        body = frame[12:]
        if not body:
            return None
        if body[0] == 0x12:
            return _mirror(frame, inner_tag_index=0)        # hello
        if body.startswith(b"\x08\x01\x12"):
            if "fiche" not in session.state:
                self._note_fiche(session, body)
            return self._build_sync_reply(session, frame)
        if body.startswith(b"\x08\x03\x12"):
            return self._on_ukey2_init(session, frame)
        if body.startswith(b"\x08\x04\x12"):
            return self._on_ukey2_finished(session, frame)
        if body.startswith(b"\x08\x05\x12"):
            return self._build_ver_reply(frame)
        if body.startswith(b"\x08\x06\x12"):
            req, _, _, _, _ = _json_from_frame(frame)
            if "tpk" in req:
                return self._build_key_change_reply(session, frame, req)
            if req.get("op") == 204:
                return self._build_oobkey_finished(session, frame)
            return self._build_salt_reply(session, frame, req)
        return None

    def _note_fiche(self, session: ScpSession, body: bytes) -> None:
        """La fiche d'appairage porte le nom/modèle du téléphone (champs Gson)."""
        try:
            _, off = read_varint(body, 1)
            mlen, i = read_varint(body, off + 1)
            fields = pb_fields(body[i:i + mlen])
        except (ValueError, IndexError):
            return
        info = {}
        for key, name in ((1, "name"), (2, "role"), (6, "model")):
            val = fields.get(key)
            if isinstance(val, bytes):
                try:
                    info[name] = val.decode("utf-8")
                except UnicodeDecodeError:
                    pass
        if info:
            session.state["fiche"] = info
            self.log(f"SCP fiche {session.peer[0]} : {info}")

    def _build_sync_reply(self, session: ScpSession, frame: bytes) -> bytes:
        """SYNC (ScpSyncData x0, cf. ag/x0.java) : {1:deviceName, 2:keyType,
        3:customData, 4:deviceType, 5:activeTriggerMode, 6:modelId, 7:linkType}.

        Négociation 17.x (RealScpClient.handshakeInternal) : le client compare le
        keyType du serveur à son keyType local. Si le serveur annonce UKEY2(1) alors
        que le téléphone a demandé OOBKEY(2), le client logue « key type not match，
        change to ukey2 » et bascule sur ScpUKey2. En 17.x l'OOBKEY(2) délègue tout
        au service NDSF du compte O+ (payloads 5/6/7 opaques, non rejouables par le
        PC) ; avec BOTH(3) le client garde OOBKEY(2) et attend un msgType 6 pendant
        10 s. On annonce donc toujours UKEY2(1) et un PC (deviceType=6)."""
        body = frame[12:]
        _, off = read_varint(body, 1)
        mlen, i = read_varint(body, off + 1)
        fields = pb_fields(body[i:i + mlen])
        key_type = fields.get(2, 1)
        if not isinstance(key_type, int):
            key_type = 1
        key_type_out = 1
        phone_custom = fields.get(3, b"")
        if not isinstance(phone_custom, bytes):
            phone_custom = b""
        # Ne PAS annoncer le port LAN (ScpLanInfo.port=8080) ici : il est repris par la
        # couche datatrans du téléphone comme port du serveur EPI (au lieu de 46888), la
        # connexion EPI aboutit sur le wss 8080 et meurt en PD timer expired -> pas de
        # session TL, pas de onConnected UI (régression 5e5d533, run 23:49). On échoit
        # le customData du téléphone (vide) comme au run validé 15:09 ; OPSynergy 14.x
        # utilise DEFAULT_SYNERGY_PORT_FOR_PC=8080 si mIpPort<=0.
        custom = phone_custom
        active = fields.get(5, 0)
        if not isinstance(active, int):
            active = 0
        link = fields.get(7, 1)
        if not isinstance(link, int):
            link = 1
        sub = (pb_bytes(1, self.device_name.encode()) + pb_int(2, key_type_out)
               + pb_bytes(3, custom) + pb_int(4, 6) + pb_int(5, active)
               + pb_bytes(6, self.model_id.encode()) + pb_int(7, link))
        session.state["key_type"] = key_type
        session.state["key_type_reply"] = key_type_out
        self.log(f"SCP SYNC keyType={key_type} -> réponse keyType={key_type_out} "
                 f"(deviceType=6, {self.device_name}, "
                 f"customData(phone)={phone_custom.hex() or '-'} -> écho)")
        return _frame_out(frame, pb_int(1, MSG_SYNC) + pb_bytes(2, sub))

    def _on_ukey2_init(self, session: ScpSession, frame: bytes) -> Optional[bytes]:
        body = frame[12:]
        _, off = read_varint(body, 1)
        mlen, i = read_varint(body, off + 1)
        data = body[i:i + mlen]
        responder = session.state.get("ukey2")
        if responder is None:
            responder = ukey2.Ukey2Responder()
            session.state["ukey2"] = responder
        server_init = responder.process_client_init(data)
        self.log(f"SCP UKEY2_INIT ({len(data)} o.) -> SERVER_INIT "
                 f"({len(server_init)} o.)")
        return _frame_out(frame, pb_int(1, MSG_UKEY2_INIT) + pb_bytes(2, server_init))

    def _on_ukey2_finished(self, session: ScpSession, frame: bytes) -> Optional[bytes]:
        body = frame[12:]
        _, off = read_varint(body, 1)
        mlen, i = read_varint(body, off + 1)
        data = body[i:i + mlen]
        responder = session.state.get("ukey2")
        if responder is None or not data:
            self.log("SCP UKEY2_FINISHED inattendu (pas de UKEY2_INIT)")
            return _frame_out(frame, pb_int(1, MSG_UKEY2_FINISHED) + pb_bytes(2, b""))
        key = responder.process_client_finished(data)
        session.state["session_key"] = key
        session.state["channel_nonce"] = responder.channel_nonce
        self.log(f"SCP UKEY2 terminé key={key.hex()[:16]}… "
                 f"nonce={responder.channel_nonce.hex()}")
        return _frame_out(frame, pb_int(1, MSG_UKEY2_FINISHED) + pb_bytes(2, b""))

    def _build_ver_reply(self, frame: bytes) -> bytes:
        req, _, _, _, _ = _json_from_frame(frame)
        chosen = max(req["ver"])
        js = json.dumps({"ver": chosen, "op": 1}, separators=(",", ":")).encode()
        new_body = b"\x08\x06\x12" + pb_varint(len(js)) + js
        return _frame_out(frame, new_body)

    def _keyid(self, req: dict) -> str:
        mode = os.environ.get("KEYID_MODE", "zero")
        if mode == "zero":
            return "0_000000000000"
        if mode == "hash":
            return "1_" + hashlib.sha256(self.identity.pk).hexdigest().upper()
        return req["keyId"]

    def _build_salt_reply(self, session: ScpSession, frame: bytes,
                          req: dict) -> bytes:
        st = session.state
        st["client_salt_b64"] = req["salt"].replace(r"\u003d", "=")
        st["client_id_b64"] = req["id"].replace(r"\u003d", "=")
        st["client_ts"] = req.get("ts", int(time.time() * 1000))
        st["peer_salt"] = req["salt"]
        st["peer_id"] = req["id"]
        st["key_id"] = req["keyId"]
        rsp = {
            "type": req.get("type", 0),
            "salt": _b64(os.urandom(32)),
            "id": _b64(os.urandom(32)),
            "keyId": self._keyid(req),
            "keyListVer": req.get("keyListVer", 1),
            "op": req.get("op", 200) + 1,
        }
        st["server_salt_b64"] = rsp["salt"]
        st["server_id_b64"] = rsp["id"]
        js = json.dumps(rsp, separators=(",", ":")).encode().replace(
            b"=", b"\\u003d")
        new_body = b"\x08\x06\x12" + pb_varint(len(js)) + js
        return _frame_out(frame, new_body)

    def _derive_session_key(self, st: dict) -> bytes:
        a = st["client_salt_b64"].encode()
        b = st["server_salt_b64"].encode()
        raw = base64.b64decode(st["client_tpk_b64"].replace(r"\u003d", "="))
        peer = ec.EllipticCurvePublicNumbers(
            int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"),
            CURVE).public_key()
        ikm = st["our_tpk_priv"].exchange(ec.ECDH(), peer)
        return HKDF(algorithm=hashes.SHA256(), length=32, salt=a + b,
                    info=b + a).derive(ikm)

    def _build_key_change_reply(self, session: ScpSession, frame: bytes,
                                req: dict) -> bytes:
        st = session.state
        tr = ec.generate_private_key(CURVE)
        n = tr.public_key().public_numbers()
        tpk_raw = n.x.to_bytes(32, "big") + n.y.to_bytes(32, "big")
        st["our_tpk_priv"] = tr
        st["our_tpk_b64"] = _b64(tpk_raw)
        st["client_tpk_b64"] = req["tpk"]
        st["session_key"] = self._derive_session_key(st)
        tpk_b64 = _b64(tpk_raw).encode()
        c_s = st["client_salt_b64"].encode()
        c_i = st["client_id_b64"].encode()
        s_s = st["server_salt_b64"].encode()
        s_i = st["server_id_b64"].encode()
        modes = {
            "1": tpk_b64 + c_s + c_i, "2": tpk_b64 + c_i + c_s,
            "3": tpk_b64 + s_s + s_i, "4": tpk_b64 + s_i + s_s,
            "5": tpk_b64 + c_s + s_i, "6": tpk_b64 + s_i + c_s,
            "7": tpk_b64 + c_i + s_s, "8": tpk_b64 + s_s + c_i,
            "9": tpk_b64 + s_s + c_s, "10": tpk_b64 + c_s + s_s,
        }
        mode = os.environ.get("TPK_MODE", "9")
        transcript = modes.get(mode, modes["9"])
        tpks = self.identity.sign(transcript)
        rsp = {
            "tpk": _b64(tpk_raw),
            "tpks": _b64(tpks),
            "pk": _b64(self.identity.pk),
            "pks": _b64(self.identity.cert),
            "pkv": 1,
            "op": req.get("op", 202) + 1,
        }
        js = json.dumps(rsp, separators=(",", ":")).encode().replace(
            b"=", b"\\u003d")
        new_body = b"\x08\x06\x12" + pb_varint(len(js)) + js
        return _frame_out(frame, new_body)

    def _build_oobkey_finished(self, session: ScpSession, frame: bytes) -> bytes:
        raw = os.environ.get("CHANNEL_NONCE")
        nonce = bytes.fromhex(raw) if raw else os.urandom(12)
        session.state["channel_nonce"] = nonce
        self.log(f"SCP OOBKEY_FINISHED nonce={nonce.hex()} (téléphone {session.peer[0]})")
        new_body = pb_int(1, 7) + pb_bytes(2, nonce)
        return _frame_out(frame, new_body)

    # ------------------------------------------------------------------ canal
    def _on_channel_frame(self, session: ScpSession, pkt: bytes) -> None:
        st = session.state
        key = st.get("session_key")
        if not key:
            self.log("SCP trame canal avant dérivation de session_key")
            return
        body = pkt[12:]
        plain = None
        for name in ("channel_nonce", "peer_nonce"):
            nonce = st.get(name)
            if not nonce:
                continue
            for off in (0, 1):
                try:
                    plain = AESGCM(key).decrypt(nonce, body[off:], None)
                    break
                except Exception:  # noqa: BLE001 — InvalidTag : on essaie le candidat suivant
                    continue
            if plain is not None:
                break
        if plain is None:
            self.log(f"SCP canal non déchiffré ({len(body)} o., nonces connus : "
                     f"{[n for n in ('channel_nonce', 'peer_nonce') if st.get(n)]})")
            uk = st.get("ukey2")
            if uk is not None and getattr(uk, "finished", False):
                try:
                    import json as _json
                    rec = {
                        "client_init": uk._client_init_raw.hex(),
                        "server_init": uk._server_init_raw.hex(),
                        "iv_spec": uk.iv_spec.hex(),
                        "secret": uk.secret.hex(),
                        "next_key": uk.next_key.hex(),
                        "client_key": uk.client_key.hex(),
                        "server_key": uk.server_key.hex(),
                        "body": body.hex(),
                        "frame": pkt.hex(),
                    }
                    with open("/tmp/ukey2_fail.jsonl", "a") as _fh:
                        _fh.write(_json.dumps(rec) + "\n")
                except Exception:  # noqa: BLE001
                    pass
            return
        self._on_channel_plain(session, plain, pkt[1])

    def _send_channel_frame(self, session: ScpSession, pt: bytes,
                            msg_op: int = 0x3c) -> None:
        st = session.state
        ct = AESGCM(st["session_key"]).encrypt(st["channel_nonce"], pt, None)
        frame = (bytes([0x40, msg_op]) + struct.pack(">H", len(ct))
                 + b"\x00" * 4 + b"\x7b\x08\xad\x12" + ct)
        session.send(frame)

    def _build_sync_secure(self) -> bytes:
        """`ScpSyncSecureData{1: deviceId, 2: ksc(16), 3: kscAlias(6)}`."""
        sub = (pb_bytes(1, self.device_id.encode()) + pb_bytes(2, self.ksc)
               + pb_bytes(3, self.alias))
        return pb_int(1, MSG_SYNC_SECURE) + pb_bytes(2, sub)

    def _on_channel_plain(self, session: ScpSession, pt: bytes, op: int) -> None:
        try:
            fields = pb_fields(pt)
        except ValueError:
            fields = {}
        mtype = fields.get(1)
        if mtype == MSG_SYNC_SECURE:
            sub = pb_fields(fields.get(2, b"") or b"")
            peer_raw = sub.get(1, b"")
            peer_id = (peer_raw.decode("utf-8", "replace")
                       if isinstance(peer_raw, bytes) else str(peer_raw))
            self.log(f"SCP SYNC_SECURE de {peer_id!r} ksc={sub.get(2, b'')!r} "
                     f"alias={sub.get(3, b'')!r} -> réponse (id {self.device_id})")
            if self.on_peer is not None and peer_id:
                fiche = session.state.get("fiche") or {}
                try:
                    self.on_peer(session.peer[0], peer_id, fiche.get("name"),
                                 fiche.get("model"))
                except Exception as exc:  # noqa: BLE001
                    self.log(f"SCP on_peer en échec : {exc!r}")
            self._send_channel_frame(session, self._build_sync_secure(), 0x3c)
            return
        if mtype == MSG_DISCONNECT:
            inner = pb_fields(fields.get(2, b"") or b"")
            self.log(f"SCP DISCONNECT seq={inner.get(1)} code={inner.get(2)} "
                     f"raison={inner.get(3)!r}")
            return
        op_srv = (op | 0x04) if op else 0x3d
        self.log(f"SCP << business {pt!r} (op reçu {op:#04x}) >> accept (op {op_srv:#04x})")
        self._send_channel_frame(session, b"accept", op_srv)
        if pt == b"interact hello":
            asyncio.ensure_future(self._probe_peer(session.peer[0]))

    async def _probe_peer(self, ip: str, port: int = 10153) -> None:
        """Probe LAN exigé par CloudProbeConnection < 2 s après accept."""
        try:
            _, writer = await asyncio.wait_for(
                asyncio.open_connection(ip, port), timeout=1.0)
            self.log(f"SCP probe LAN {ip}:{port} connecté")
            await asyncio.sleep(0.5)
            writer.close()
            await writer.wait_closed()
        except Exception as exc:  # noqa: BLE001
            self.log(f"SCP probe LAN {ip}:{port} échoué ({exc!r})")
