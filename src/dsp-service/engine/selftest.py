#!/usr/bin/env python3
"""Preuves du moteur protocole `DspEngine` : faux téléphone en loopback.

    cd src/dsp-service && python3 -m engine.selftest
    cd src/dsp-service && python3 engine/selftest.py

Couvre, sans téléphone réel :
  1. SDP : QUERY -> ANNOUNCE (PDID/DN/DT/CSP/DSP/VIRTUAL_IP) ;
  2. SCP : hello/fiche/ver/salt/ServerKeyChange/OOBKEY_FINISHED, vérification de
     la signature `tpks`, dérivation HKDF, canal AES-GCM, `SYNC_SECURE` (ksc+alias) ;
  3. EPI : OFFER, AUTH_REQUEST/RESPONSE/CONFIRM (HMAC-SHA512 sur ksc), type 0
     `10 01` écho, Capex (sonde + query/response/confirm) ;
  4. TL : HELLO DBR, topic sync du databus, publication bidirectionnelle ;
  5. séquence cast complète (sync -> extras allow_value=0 -> rsp_odmf_key ->
     pc_control -> extras post), odmf_auth_info depuis l'identité publiée,
     réponse unique `{allow_value: 0}` à `screen_record_authorize`, recast sur
     `phone_start_mirror` ;
  6. `publish()` (comptage, filtre device_id, charge utile str/dict), événements
     `databus`/`agent_found`/`peer_info`/`agent_lost`, `local_device`/`remote_devices`.
"""

from __future__ import annotations

import asyncio
from unittest.mock import Mock, patch
import base64
import hashlib
import hmac
import inspect
import json
import os
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["DSP_MIRROR_INPUT"] = "0"

from engine import CastConfigError, DspEngine                      # noqa: E402
from engine import cast as cast_mod, epi as epi_mod, scp as scp_mod, tl as tl_mod  # noqa: E402
from engine import sdp as sdp_mod                                # noqa: E402
from engine.filetransfer import FileTransferError                # noqa: E402

ENGINE_ID = "9F0928687F48"
PHONE_ID = "A1B2C3D4E5F6"

RESULTS: list[tuple[bool, str, str]] = []


def check(condition, label: str, detail: str = "") -> bool:
    passed = bool(condition)
    RESULTS.append((passed, label, detail))
    print(("  OK   " if passed else "  FAIL ") + label
          + (f"  [{detail}]" if detail else ""), flush=True)
    return passed


def section(title: str) -> None:
    print(f"\n== {title}", flush=True)


def report() -> int:
    ok = all(passed for passed, _, _ in RESULTS)
    print(("\nSELF-CHECK DSP-ENGINE OK   " if ok else "\nSELF-CHECK DSP-ENGINE ÉCHEC ")
          + f"({len(RESULTS)} vérifications, "
          + f"{sum(1 for r in RESULTS if r[0])} ok)")
    return 0 if ok else 1


def hmac8(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha512).digest()[:8]


def scp_packet(mtype: int, body: bytes) -> bytes:
    return (bytes([0x40, mtype]) + struct.pack(">H", len(body))
            + b"\x00" * 4 + b"\x7b\x08\xad\x12" + body)


async def scp_read(reader: asyncio.StreamReader):
    head = await reader.readexactly(12)
    plen = struct.unpack(">H", head[2:4])[0]
    body = await reader.readexactly(plen)
    return head, body


async def wait_for(predicate, timeout: float = 4.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.01)
    return bool(predicate())


async def can_connect(port: int, timeout: float = 1.5) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            _reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.close()
            return True
        except OSError:
            await asyncio.sleep(0.02)
    return False


async def ukey2_scp_probe(port: int, device_id: str, key_type: int = 1) -> dict:
    """Client SCP/UKY2 (ws/c.java + ScpUKey2) ; key_type=1 sans compte O+, 2 pour
    le téléphone 17.x avec compte O+ (bascule UKEY2 sur réponse serveur 1)."""
    from engine import ukey2 as uk
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    info: dict = {}
    # SYNC x0 : keyType local (UKEY2=1, OOBKEY=2, BOTH=3)
    x0 = (scp_mod.pb_bytes(1, b"PHONE") + scp_mod.pb_int(2, key_type)
          + scp_mod.pb_bytes(3, b"{}") + scp_mod.pb_int(4, 8)
          + scp_mod.pb_int(5, 0) + scp_mod.pb_bytes(6, b"000000")
          + scp_mod.pb_int(7, 1))
    writer.write(scp_packet(0x30, scp_mod.pb_int(1, 1) + scp_mod.pb_bytes(2, x0)))
    await writer.drain()
    head, body = await scp_read(reader)
    sync = scp_mod.pb_fields(scp_mod.pb_fields(body)[2])
    info["sync_keytype"] = sync.get(2)
    info["sync_dt"] = sync.get(4)
    info["sync_name"] = sync.get(1)

    priv = ec.generate_private_key(ec.SECP256R1())
    iv_spec = os.urandom(16)
    gpk = uk._encode_ec_public_key(priv.public_key())
    fin_raw = scp_mod.pb_int(1, 4) + scp_mod.pb_bytes(
        2, scp_mod.pb_bytes(1, gpk) + scp_mod.pb_bytes(2, iv_spec))
    commitment = hashlib.sha512(fin_raw).digest()
    ci_pb = (scp_mod.pb_int(1, 1) + scp_mod.pb_bytes(2, os.urandom(32))
             + scp_mod.pb_bytes(3, scp_mod.pb_int(1, 100)
                                + scp_mod.pb_bytes(2, commitment))
             + scp_mod.pb_bytes(4, b"AES_256_CBC-HMAC_SHA256"))
    ci_raw = scp_mod.pb_int(1, 2) + scp_mod.pb_bytes(2, ci_pb)
    writer.write(scp_packet(0x30, scp_mod.pb_int(1, 3) + scp_mod.pb_bytes(2, ci_raw)))
    await writer.drain()
    _, body = await scp_read(reader)
    si_raw = scp_mod.pb_fields(body)[2]
    si_msg = scp_mod.pb_fields(si_raw)
    si = scp_mod.pb_fields(si_msg[2])
    info["server_init_ok"] = (si_msg.get(1) == 3 and si.get(1) == 1
                              and len(si.get(2, b"")) == 32
                              and si.get(3) == 100)
    spub = uk._decode_ec_public_key(si[4])
    secret = hashlib.sha256(priv.exchange(ec.ECDH(), spub)).digest()
    transcript = ci_raw + si_raw
    nxt = uk._hkdf(secret, b"UKEY2 v1 next", transcript)
    client_key = uk._hkdf(nxt, uk.KEY_SALT, b"client")
    writer.write(scp_packet(0x30, scp_mod.pb_int(1, 4) + scp_mod.pb_bytes(2, fin_raw)))
    await writer.drain()
    head, body = await scp_read(reader)
    info["finished_ack"] = head[1] == 0x34 and scp_mod.pb_fields(body).get(1) == 4

    nonce = iv_spec[:12]
    z0 = (scp_mod.pb_bytes(1, device_id.encode())
          + scp_mod.pb_bytes(2, os.urandom(16)) + scp_mod.pb_bytes(3, os.urandom(6)))
    pt = scp_mod.pb_int(1, 2) + scp_mod.pb_bytes(2, z0)
    ct = AESGCM(client_key).encrypt(nonce, pt, None)
    writer.write(scp_packet(0x38, ct))
    await writer.drain()
    _, body = await scp_read(reader)
    try:
        plain = AESGCM(client_key).decrypt(nonce, body, None)
        sub = scp_mod.pb_fields(scp_mod.pb_fields(plain)[2])
        info["ukey2_channel_ok"] = (scp_mod.pb_fields(plain).get(1) == 2
                                    and sub.get(1) == ENGINE_ID.encode())
    except Exception as exc:  # noqa: BLE001
        info["ukey2_channel_ok"] = False
        info["ukey2_channel_err"] = repr(exc)
    writer.close()
    return info


class FakePhone:
    """Téléphone de test : SCP, EPI/TL, databus, réponses automatiques."""

    def __init__(self, *, device_id: str = PHONE_ID, name: str = "CPH2791",
                 has_conflict: bool = False):
        self.device_id = device_id
        self.name = name
        self.has_conflict = has_conflict
        self.auto_continue = True
        self.server_id = ENGINE_ID.lower()
        self.ksc: bytes = b""
        self.alias: bytes = b""
        self.qcqs: bytes = b""
        self.tx = 0
        self.reader = None
        self.writer = None
        self.epi_frames: list[tuple[int, bytes]] = []
        self.dbrs: list[dict] = []
        self.databus: list[tuple[str, dict, dict]] = []
        self.engine_topic_sync: list[dict] = []
        self.hello_replies: list[bytes] = []
        self.capex_frames: list[bytes] = []
        self.auto_sync = True
        self._task = None

    # ------------------------------------------------------------------ SCP
    async def scp_handshake(self, port: int, auth_hook=None) -> dict:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        info: dict = {}
        nonce = 12345
        inner = (scp_mod.pb_int(1, nonce) + scp_mod.pb_bytes(2, b"active_connection")
                 + scp_mod.pb_bytes(3, b"com.heytap.accessory"))
        writer.write(scp_packet(0x30, scp_mod.pb_bytes(2, inner)))
        await writer.drain()
        head, body = await scp_read(reader)
        info["hello_type"] = head[1]
        inner2 = scp_mod.pb_fields(scp_mod.pb_fields(body)[2])
        info["hello_nonce_inc"] = inner2.get(1) == nonce + 1

        fiche_inner = (scp_mod.pb_bytes(1, self.name.encode())
                       + scp_mod.pb_int(2, 1)
                       + scp_mod.pb_bytes(6, self.name.encode()))
        writer.write(scp_packet(0x30, scp_mod.pb_int(1, 1)
                                + scp_mod.pb_bytes(2, fiche_inner)))
        await writer.drain()
        try:
            head, body = await asyncio.wait_for(scp_read(reader), 0.3)
        except asyncio.TimeoutError:
            info["fiche_pending"] = True
            if auth_hook is None:
                raise
            outcome = auth_hook()
            if inspect.isawaitable(outcome):
                await outcome
            head, body = await scp_read(reader)
        inner2 = scp_mod.pb_fields(scp_mod.pb_fields(body)[2])
        # Réponse SYNC sémantique : keyType écho (UKEY2=1, pas +1) et PC (DT=6).
        info["fiche_keytype_echo"] = inner2.get(2) == 1
        info["fiche_device_type_pc"] = inner2.get(4) == 6

        ver_req = json.dumps({"ver": [1, 2, 3], "op": 0},
                             separators=(",", ":")).encode()
        writer.write(scp_packet(0x30, scp_mod.pb_int(1, 5)
                                + scp_mod.pb_bytes(2, ver_req)))
        await writer.drain()
        _, body = await scp_read(reader)
        fields = scp_mod.pb_fields(body)
        info["ver_ok"] = (fields.get(1) == 6
                          and json.loads(fields[2]) == {"ver": 3, "op": 1})

        client_salt = scp_mod._b64(os.urandom(32))
        client_id = scp_mod._b64(os.urandom(32))
        salt_req = {"type": 0, "salt": client_salt, "id": client_id,
                    "keyId": "0_000000000000", "keyListVer": 1, "op": 200}
        writer.write(scp_packet(0x30, scp_mod.pb_int(1, 6) + scp_mod.pb_bytes(
            2, json.dumps(salt_req, separators=(",", ":")).encode())))
        await writer.drain()
        _, body = await scp_read(reader)
        fields = scp_mod.pb_fields(body)
        salt_rsp = json.loads(fields[2])
        server_salt = salt_rsp["salt"]
        info["salt_ok"] = (salt_rsp.get("op") == 201
                           and salt_rsp.get("keyId") == "0_000000000000"
                           and len(base64.b64decode(server_salt)) == 32)

        tr = ec.generate_private_key(ec.SECP256R1())
        nums = tr.public_key().public_numbers()
        tpk_raw = nums.x.to_bytes(32, "big") + nums.y.to_bytes(32, "big")
        tpk_b64 = base64.b64encode(tpk_raw).decode()
        writer.write(scp_packet(0x30, scp_mod.pb_int(1, 6) + scp_mod.pb_bytes(
            2, json.dumps({"tpk": tpk_b64, "op": 202},
                          separators=(",", ":")).encode())))
        await writer.drain()
        _, body = await scp_read(reader)
        fields = scp_mod.pb_fields(body)
        kc_rsp = json.loads(fields[2])
        server_tpk = base64.b64decode(kc_rsp["tpk"])
        pk_raw = base64.b64decode(kc_rsp["pk"])
        info["keychange_ok"] = (kc_rsp.get("op") == 203 and kc_rsp.get("pkv") == 1
                                and len(server_tpk) == 64 and len(pk_raw) == 64)
        try:
            pub = ec.EllipticCurvePublicNumbers(
                int.from_bytes(pk_raw[:32], "big"),
                int.from_bytes(pk_raw[32:64], "big"), ec.SECP256R1()).public_key()
            transcript = (kc_rsp["tpk"] + server_salt + client_salt).encode()
            pub.verify(base64.b64decode(kc_rsp["tpks"]), transcript,
                       ec.ECDSA(hashes.SHA256()))
            info["tpks_ok"] = True
        except Exception as exc:  # noqa: BLE001
            info["tpks_ok"] = False
            info["tpks_err"] = repr(exc)

        peer_pub = ec.EllipticCurvePublicNumbers(
            int.from_bytes(server_tpk[:32], "big"),
            int.from_bytes(server_tpk[32:], "big"), ec.SECP256R1()).public_key()
        ikm = tr.exchange(ec.ECDH(), peer_pub)
        a_s, b_s = client_salt.encode(), server_salt.encode()
        session_key = HKDF(algorithm=hashes.SHA256(), length=32, salt=a_s + b_s,
                           info=b_s + a_s).derive(ikm)

        writer.write(scp_packet(0x30, scp_mod.pb_int(1, 6) + scp_mod.pb_bytes(
            2, json.dumps({"op": 204}, separators=(",", ":")).encode())))
        await writer.drain()
        head, body = await scp_read(reader)
        fields = scp_mod.pb_fields(body)
        channel_nonce = fields.get(2) or b""
        info["oobkey_ok"] = (fields.get(1) == 7 and len(channel_nonce) == 12)

        phone_ksc, phone_alias = os.urandom(16), os.urandom(6)
        sub = (scp_mod.pb_bytes(1, self.device_id.encode())
               + scp_mod.pb_bytes(2, phone_ksc) + scp_mod.pb_bytes(3, phone_alias))
        pt = scp_mod.pb_int(1, 2) + scp_mod.pb_bytes(2, sub)
        ct = AESGCM(session_key).encrypt(channel_nonce, pt, None)
        writer.write(scp_packet(0x3c, ct))
        await writer.drain()
        head, body = await scp_read(reader)
        info["channel_op"] = head[1]
        try:
            plain = AESGCM(session_key).decrypt(channel_nonce, body, None)
            fields = scp_mod.pb_fields(plain)
            sub = scp_mod.pb_fields(fields[2])
            self.ksc = sub[2]
            self.alias = sub[3]
            info["sync_secure_ok"] = (fields.get(1) == 2
                                      and sub.get(1) == ENGINE_ID.encode()
                                      and len(self.ksc) == 16 and len(self.alias) == 6)
        except Exception as exc:  # noqa: BLE001
            info["sync_secure_ok"] = False
            info["sync_secure_err"] = repr(exc)
        writer.close()
        return info

    # ------------------------------------------------------------------ EPI
    def _epi_write(self, msg_type: int, body: bytes) -> None:
        self.writer.write(tl_mod.epi_frame(msg_type, body))

    async def _epi_read(self):
        head = await self.reader.readexactly(2)
        plen = struct.unpack(">H", head)[0]
        payload = await self.reader.readexactly(plen)
        return payload[0], payload[1:]

    async def epi_connect(self, port: int) -> dict:
        info: dict = {}
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", port)
        mt, body = await self._epi_read()
        info["offer_type"] = mt
        info["offer_protocol"] = int.from_bytes(body[:2], "big")
        info["offer_ok"] = (mt == 1 and body[:2] == b"\x00\x0a"
                            and body[2:38].startswith(b"OAFP_" + ENGINE_ID.encode())
                            and b"DeepPurple" in body)
        params = {}
        if len(body) > 40:
            pos = 40
            for _ in range(body[39]):
                key = body[pos]
                pos += 1
                if key == 1:
                    val, pos = body[pos:pos + 4], pos + 4
                elif key in (2, 3, 4, 5):
                    val, pos = body[pos:pos + 2], pos + 2
                elif key in (6, 7, 8):
                    size = body[pos]
                    pos += 1
                    val, pos = body[pos:pos + size], pos + size
                elif key in (10, 11, 12, 13):
                    val, pos = body[pos:pos + 1], pos + 1
                elif key == 14:
                    val, pos = body[pos:pos + 6], pos + 6
                else:
                    break
                params[key] = val
        info["offer_dev_category"] = params.get(10, b"\x00")[0]
        info["offer_friendly"] = params.get(8, b"").decode("utf-8", "replace")
        self._epi_write(2, b"\x00\x00")
        qc = os.urandom(8)
        tc = int(time.time() * 1000) & 0xFFFFFFFF
        self.tc = tc
        rc = hmac8(self.ksc, qc + struct.pack("<Q", tc))
        auth = (bytes([1]) + qc + struct.pack(">Q", tc) + rc
                + bytes.fromhex(self.device_id.lower()) + self.alias)
        self._epi_write(16, auth)
        mt, resp = await self._epi_read()
        while mt != 17:
            mt, resp = await self._epi_read()
        ver, status = resp[0], resp[1]
        qs, ts, rs = resp[2:10], struct.unpack(">Q", resp[10:18])[0], resp[18:26]
        expected = hmac8(self.ksc, qc + qs + struct.pack("<Q", ts))
        info["auth_ok"] = status == 0 and rs == expected
        self.qcqs = qc + qs
        rc2 = hmac8(self.ksc, qs + struct.pack("<Q", tc))
        self._epi_write(18, bytes([ver, 0]) + rc2)
        await self.writer.drain()
        self._task = asyncio.ensure_future(self._epi_reader())
        return info

    async def _epi_reader(self) -> None:
        try:
            while True:
                mt, body = await self._epi_read()
                await self._on_epi(mt, body)
        except (asyncio.IncompleteReadError, ConnectionError,
                asyncio.CancelledError):
            return

    async def _on_epi(self, mt: int, body: bytes) -> None:
        if mt == 0 and body[:1] == b"\x20":
            _hdr, _t, plain = tl_mod.tl_decrypt(self.ksc, self.qcqs, body)
            dbr = tl_mod.dbr_parse(plain)
            self.dbrs.append(dbr)
            self._on_dbr(dbr)
            return
        self.epi_frames.append((mt, body))
        if mt == 0 and body[:1] == b"\x08":
            self.capex_frames.append(body)
            if body[:2] == b"\x08\x01":
                self._epi_write(0, b"\x08\x02\x03\x00\x00\x00\x00\x00\x00")

    def _on_dbr(self, dbr: dict) -> None:
        payload = dbr.get("payload") or b""
        if payload.startswith(b"{"):
            try:
                outer = json.loads(payload)
            except ValueError:
                outer = None
            if isinstance(outer, dict) and "dbs_msg_payload" in outer:
                body = outer["dbs_msg_payload"]
                if isinstance(body, str):
                    try:
                        body = json.loads(body)
                    except ValueError:
                        pass
                kind = outer.get("dbs_msg_type")
                if kind == "msg_topic_sync" and isinstance(body, dict):
                    self.engine_topic_sync.append(body)
                elif isinstance(body, dict) and "key" in body:
                    topic = ((outer.get("dbs_msg_topic") or {})
                             .get("dbs_topic_name") or "")
                    self.databus.append((topic, body, outer))
                    if self.auto_sync:
                        self._maybe_auto_reply(body)
        if dbr["msgType"] == 3:
            self.hello_replies.append(payload)

    def _maybe_auto_reply(self, body: dict) -> None:
        if body.get("key") != "cast_ability_sync":
            return
        try:
            msg = json.loads(body.get("value"))
        except (ValueError, TypeError):
            return
        if not isinstance(msg, dict):
            return
        if msg.get("msg_cmd") == "pc_devicetype_supportodmf":
            self.send_phone_ability("phone_supportodmf_screenresolution", {
                "has_conflict": self.has_conflict,
                "phone_support_odmf": True,
                "phone_screen_resolution": "1272*2772",
                "confirm_component": "",
                "phone_is_fold_device": False,
                "cast_scene_quality": 2,
                "notify_key": "",
                "app_in_white_list": True,
                "phone_model": self.name,
            })
            return
        if msg.get("msg_cmd") == "process_cast_conflict" and self.has_conflict:
            body = msg.get("msg_body")
            if isinstance(body, str):
                try:
                    body = json.loads(body)
                except ValueError:
                    body = {}
            component = (body or {}).get("castComponent", "") \
                if isinstance(body, dict) else ""
            if self.auto_continue:
                self.send_phone_ability("continue_conflict_cast",
                                        {"component": component})

    # -------------------------------------------------------------- émission
    def send_tl(self, msg_type: int, payload: bytes, ids=None) -> None:
        self.tx += 1
        dbr = tl_mod.dbr_build(msg_type, self.device_id.lower(), self.server_id,
                               payload, ids=[] if ids is None else ids)
        frame = tl_mod.tl_encrypt(self.ksc, self.qcqs, tl_mod.TL_HDR, self.tx, dbr)
        self._epi_write(0, frame)

    def send_dbs(self, topic: str | None, payload, kind: str = "msg_normal_topic_data") -> None:
        env = {
            "dbs_msg_encrypt": False,
            "dbs_msg_from_device": self.device_id.upper(),
            "dbs_msg_id": "",
            "dbs_msg_payload": payload,
            "dbs_msg_priority": 0,
            "dbs_msg_to_device": "",
            "time": int(time.time() * 1000),
            "dbs_msg_type": kind,
        }
        if topic:
            env["dbs_msg_topic"] = {"dbs_topic_name": topic, "dbs_topic_tag": 0}
        self.send_tl(42, json.dumps(env, separators=(",", ":")).encode())

    def send_phone_ability(self, msg_cmd: str, msg_body) -> None:
        value = {
            "client_id": 1,
            "msg_body": (msg_body if isinstance(msg_body, str)
                         else json.dumps(msg_body, separators=(",", ":"))),
            "msg_cmd": msg_cmd,
            "msg_type": 0,
            "msg_value": 0,
        }
        payload = {"key": "cast_ability_sync",
                   "value": json.dumps(value, separators=(",", ":"))}
        self.send_dbs("Oplus_Cast", payload)

    def send_hello(self) -> None:
        self.send_tl(3, tl_mod.hello_payload(self.device_id, self.name),
                     ids=[self.server_id])

    def send_epi(self, msg_type: int, body: bytes) -> None:
        self._epi_write(msg_type, body)

    def send_capex_query(self) -> None:
        self._epi_write(0, bytes.fromhex("08010300000000"))

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
        if self.writer is not None:
            try:
                self.writer.close()
                await self.writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass


def cast_items(phone: FakePhone) -> list[dict]:
    """Décode les messages cast reçus du PC (topic Oplus_Cast)."""
    items = []
    for topic, payload, _outer in phone.databus:
        if topic != "Oplus_Cast":
            continue
        key = payload.get("key")
        value = payload.get("value")
        try:
            msg = json.loads(value) if isinstance(value, str) else value
        except ValueError:
            msg = value
        if key == "cast_ability_sync" and isinstance(msg, dict):
            cmd = msg.get("msg_cmd") or ""
            body = msg.get("msg_body")
            if isinstance(body, str) and body.strip()[:1] in ("{", "["):
                try:
                    body = json.loads(body)
                except ValueError:
                    pass
            items.append({"key": key, "cmd": cmd, "msg": msg, "body": body})
        else:
            items.append({"key": key, "cmd": key, "msg": msg, "body": None})
    return items


def switch_status_values(events: list[tuple[str, dict]]) -> list[dict]:
    """Charges `switchStatus` émises par le moteur sur `on_event('databus')`."""
    out = []
    for name, body in events:
        if name != "databus" or body.get("topic") != "Oplus_MacConnect":
            continue
        try:
            msg = json.loads(body.get("msg") or "{}")
            if msg.get("key") == "switchStatus":
                out.append({"body": body, "msg": msg,
                            "value": json.loads(msg.get("value") or "{}")})
        except (TypeError, ValueError):
            continue
    return out


def write_identity(path: str) -> dict:
    key = ec.generate_private_key(ec.SECP256R1())
    der = key.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo)
    obj = {"id": base64.b64encode(os.urandom(8)).decode(),
           "public_key": base64.b64encode(der).decode(),
           "timestamp": int(time.time() * 1000), "auth_version": 1}
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(obj, handle, separators=(",", ":"))
    return obj


def setup_env(tmpdir: str) -> None:
    for name in ("ODMF_AUTH", "CAST_EXTRA", "CAST_EXTRA_KEY", "CAST_MIRAGE_COMPONENT",
                 "OCONNECT_AUDIO_OUTPUT", "CAST_AUDIO_PATH", "CAST_PC_CONTROL",
                 "CAST_SYNC", "CAST_MT", "CAST_PORT", "CAST_SERVER_IP",
                 "CAST_CONFLICT_PROBE", "CAST_CONFLICT_WAIT", "CAST_SEQ_DELAY",
                 "CAST_STEP_DELAY", "CAST_EXTRA_POST_DELAY", "CAST_EXTRA_REPEAT",
                 "CAST_MIRAGE_KEYS", "SCP_IDENTITY_JSON", "CAST_IDENTITY_WAIT",
                 "DSP_KMS_PORT", "DSP_KMS_POINTER_PORT", "DSP_KMS_ENABLE",
                 "DSP_KMS_CRYPTO", "DSP_KMS_PASSWORD", "DSP_KMS_TEST_DATA",
                 "DSP_KMS_DISPLAY_ID", "DSP_PC_START_MIRROR",
                 "DSP_FILE_HTTP", "DSP_FILE_HTTP_PORT", "DSP_FILE_HTTP_HOST",
                 "DSP_FILE_HTTP_PUBLIC_IP", "DSP_FILE_RECV_DIR",
                 "DSP_FILE_AUTO_DONE", "DSP_FILE_MAX_UPLOAD",
                 "DSP_SDP_UNSOLICITED_ANNOUNCE", "DSP_ANNOUNCE_TARGETS",
                 "DSP_ANNOUNCE_PORT", "DSP_SDP_UDP_REPLY",
                 "DSP_SDP_PUBLISH_INTERVAL"):
        os.environ.pop(name, None)
    os.environ.update({
        "DSP_HOST": "127.0.0.1",
        "DSP_SDP_PORT": "0",
        "DSP_KMS_PORT": "0",
        "DSP_KMS_POINTER_PORT": "0",
        "DSP_SDP_UDP": "1",
        "DSP_SDP_UDP_PORT": "0",
        "DSP_SCP_PORT": "0",
        "DSP_EPI_PORTS": "0",
        "OCONNECT_SCP_IDENTITY_KEY": os.path.join(tmpdir, "scp-identity.pem"),
        "CAPEX_PROBE_DELAY": "0.05",
        "SYNERGY_HB_SECS": "0",
        "CAST_SEQ_DELAY": "0.05",
        "CAST_STEP_DELAY": "0.02",
        "CAST_CONFLICT_PROBE": "1.0",
        "CAST_CONFLICT_WAIT": "1.0",
        "CAST_EXTRA_POST_DELAY": "0.08",
        "CAST_EXTRA_REPEAT": "1",
        "DSP_CAST_AUTOSTART": "1",
        "CAST_IDENTITY_WAIT": "0",
        "SYNERGY_WSS_PORT": "0",
        "SYNERGY_CERT": os.path.join(tmpdir, "wss-cert.pem"),
        "SYNERGY_KEY": os.path.join(tmpdir, "wss-key.pem"),
        "SYNERGY_TRIGGER_FILE": os.path.join(tmpdir, "synergy-trigger.json"),
        "DSP_FILE_RECV_DIR": os.path.join(tmpdir, "file-recv"),
        "DSP_FILE_HTTP_PORT": "0",
    })


async def _wss_client_frame(opcode: int, payload: bytes) -> bytes:
    mask = b"\x11\x22\x33\x44"
    head = bytes([0x80 | opcode])
    n = len(payload)
    if n < 126:
        head += bytes([0x80 | n])
    elif n < 65536:
        head += bytes([0x80 | 126]) + n.to_bytes(2, "big")
    else:
        head += bytes([0x80 | 127]) + n.to_bytes(8, "big")
    return head + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(payload))


async def _wss_server_frame(reader, timeout: float = 3.0) -> tuple[int, bytes]:
    head = await asyncio.wait_for(reader.readexactly(2), timeout)
    opcode = head[0] & 0x0F
    n = head[1] & 0x7F
    if n == 126:
        n = struct.unpack(">H", await reader.readexactly(2))[0]
    elif n == 127:
        n = struct.unpack(">Q", await reader.readexactly(8))[0]
    payload = await reader.readexactly(n) if n else b""
    return opcode, payload


async def _wss_send_json(writer, obj: dict) -> None:
    writer.write(await _wss_client_frame(0x1, json.dumps(obj).encode()))
    await writer.drain()


async def _http_raw(port: int, method: str, target: str, *,
                    body: bytes = b"",
                    headers: dict | None = None) -> tuple[int, dict, bytes]:
    """Faux client HTTP minimal (une requête, réponse lue jusqu'à EOF)."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    lines = [f"{method} {target} HTTP/1.1", "Host: 127.0.0.1"]
    for name, value in (headers or {}).items():
        lines.append(f"{name}: {value}")
    if "Content-Length" not in (headers or {}) and (
            body or method in ("POST", "PUT")):
        lines.append(f"Content-Length: {len(body)}")
    writer.write(("\r\n".join(lines) + "\r\n\r\n").encode() + body)
    await writer.drain()
    raw = await asyncio.wait_for(reader.read(), 5)
    writer.close()
    head, _, rest = raw.partition(b"\r\n\r\n")
    head_lines = head.decode("latin-1").split("\r\n")
    status = int(head_lines[0].split(" ")[1])
    parsed: dict[str, str] = {}
    for line in head_lines[1:]:
        name, _, value = line.partition(":")
        parsed[name.strip().lower()] = value.strip()
    return status, parsed, rest


async def _wss_connect(port: int, *, expected_key: str = "dGhlIHNhbXBsZSBub25jZQ=="):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=ctx)
    writer.write((
        f"GET / HTTP/1.1\r\nHost: 192.168.42.1:8080\r\nUpgrade: websocket\r\n"
        f"Connection: Upgrade\r\nSec-WebSocket-Key: {expected_key}\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n").encode())
    await writer.drain()
    head = await reader.readuntil(b"\r\n\r\n")
    return reader, writer, head


async def kms_client_send(writer, event_type: int, body=None, *,
                           flags: int = 0, sequence: int = 0) -> None:
    raw_body = (b"" if body is None else
                body if isinstance(body, (bytes, bytearray)) else
                json.dumps(body, separators=(",", ":")).encode("utf-8"))
    raw = (struct.pack(">HBBHI", 0xAB12, 1, int(event_type), int(flags),
                       len(raw_body))
           + struct.pack(">HIQ", 0, int(sequence), int(time.time() * 1000))
           + raw_body)
    writer.write(raw)
    await writer.drain()


async def kms_client_read(reader, timeout: float = 2.0) -> dict:
    head = await asyncio.wait_for(reader.readexactly(24), timeout)
    (magic, version, event_type, flags, length, reserved, sequence,
     stamp) = struct.unpack(">HBBHIHIQ", head)
    body = await asyncio.wait_for(reader.readexactly(length), timeout) if length else b""
    try:
        parsed = json.loads(body.decode("utf-8")) if body else None
    except ValueError:
        parsed = None
    return {"magic": magic, "version": version, "type": event_type,
            "flags": flags, "length": length, "sequence": sequence,
            "timestamp": stamp, "body": body, "json": parsed}


async def kms_client_expect(reader, event_type: int, timeout: float = 2.0) -> dict:
    frame = await kms_client_read(reader, timeout)
    if frame["type"] != event_type:
        raise AssertionError(
            f"trame KMS type {frame['type']} (attendu {event_type}) : {frame['json']}")
    return frame


async def check_kms(engine, phone, events) -> None:
    from engine import epi as epi_mod
    from engine import kms as km
    section("KMS (T28) : input_service -> socket cast/pointeur, tap, touche Home, texte")

    env = epi_mod.dbs_envelope({"key": "kms_ability_sync", "value": "{}"},
                                topic="Oplus_KeyMouseLink",
                                kind="msg_normal_topic_data",
                                device_id=ENGINE_ID)
    check(isinstance(env["dbs_msg_payload"], str)
          and json.loads(env["dbs_msg_payload"])
          == {"key": "kms_ability_sync", "value": "{}"},
          "dbs_msg_payload sérialisé en chaîne JSON (format natif 17.x)")

    # ---- armement databus à l'ouverture de session
    ok_in = await wait_for(lambda: any(
        topic == "Oplus_Cast" and payload.get("key") == "input_service"
        for topic, payload, _ in phone.databus), 2)
    input_svc = next((payload for topic, payload, _ in phone.databus
                      if topic == "Oplus_Cast"
                      and payload.get("key") == "input_service"), None)
    check(ok_in and input_svc is not None,
          "session ouverte : input_service publié sur Oplus_Cast")
    input_msg = json.loads(input_svc["value"]) if input_svc else {}
    input_body = json.loads(input_msg.get("msg_body") or "{}")
    check(input_msg.get("msg_type") == 61
          and input_body == {"kms_socket_port": engine.ports["kms"],
                             "local_ip": "127.0.0.1", "display_id": -1,
                             "event_type": "connect"},
          "input_service = CastMessage 61 + kms_socket_port/local_ip/display_id/event_type",
          json.dumps(input_msg)[:180])

    ok_kms = await wait_for(lambda: any(
        topic == "Oplus_KeyMouseLink" and payload.get("key") == "kms_ability_sync"
        for topic, payload, _ in phone.databus), 2)
    kms_arm = next((payload for topic, payload, _ in phone.databus
                    if topic == "Oplus_KeyMouseLink"
                    and payload.get("key") == "kms_ability_sync"), None)
    check(ok_kms and kms_arm is not None,
          "session ouverte : kms_ability_sync publié sur Oplus_KeyMouseLink")
    kms_msg = json.loads(kms_arm["value"]) if kms_arm else {}
    kms_sync = json.loads(kms_msg.get("msg_body") or "{}")
    check(set(kms_msg) == {"client_id", "msg_body", "msg_cmd", "msg_type",
                           "msg_value"}
          and kms_msg.get("msg_cmd") == "pc_device_info"
          and kms_msg.get("client_id") == 0 and isinstance(kms_msg.get("msg_body"), str),
          "KmsMessage snake_case (msg_cmd=pc_device_info, msg_body en chaîne)",
          json.dumps(kms_msg)[:160])
    check(kms_sync.get("remote_device_type") == 8
          and kms_sync.get("local_device_type") == 1
          and kms_sync.get("local_ip") == "127.0.0.1"
          and kms_sync.get("socket_port") == engine.ports["kms_pointer"]
          and kms_sync.get("version") == "1"
          and kms_sync.get("local_device_id") == ENGINE_ID.lower()
          and kms_sync.get("remote_device_id") == PHONE_ID.lower()
          and kms_sync.get("remote_device_ip") == "127.0.0.1",
          "KmsLinkSync : remote=tél (type 8→PHONE), local=PC (type 1→PC_WIN), socket_port pointeur",
          json.dumps(kms_sync))

    # ---- canal cast (clavier) : le téléphone se connecte, envoie DEVICE_ID_SYNC
    cast_reader, cast_writer = await asyncio.open_connection(
        "127.0.0.1", engine.ports["kms"])
    silent = False
    try:
        await asyncio.wait_for(cast_reader.read(1), 0.05)
    except asyncio.TimeoutError:
        silent = True
    check(silent, "cast : le serveur n'émet rien avant la 1re trame du téléphone")
    await kms_client_send(cast_writer, 6,
                          {"deviceid": "android_cast_phone", "supportEncrypt": 0},
                          sequence=1)
    hello1 = await kms_client_expect(cast_reader, 1)
    hello2 = await kms_client_expect(cast_reader, 6)
    check(hello1["magic"] == 0xAB12 and hello1["version"] == 1
          and hello1["flags"] == 0 and hello1["sequence"] == 1
          and hello1["json"] == {"sync_t": "resolution", "width": 1272,
                                 "height": 2772, "density": 3.5}
          and hello2["json"] == {"deviceid": "oconnect_linux",
                                 "supportEncrypt": 0},
          "cast : hello SYN_INFO (1272x2772) + DEVICE_ID_SYNC (0xAB12, seq 1/2)",
          f"{hello1['json']} / {hello2['json']}")

    await kms_client_send(cast_writer, 4, {"heartbeat_id": 12345}, sequence=2)
    hb = await kms_client_expect(cast_reader, 5)
    check(hb["json"] == {"heartbeat_id": 12345} and hb["flags"] == 0,
          "HEARTBEAT_REQ -> HEARTBEAT_RESP réémet le heartbeat_id", str(hb["json"]))

    code = await engine.kms_key("home")
    k_down = await kms_client_expect(cast_reader, 3)
    k_up = await kms_client_expect(cast_reader, 3)
    check(code == 36
          and k_down["json"] == {"type": 3, "pressed": True, "keyCode": 36,
                                 "platform": 2, "modifier": 0}
          and k_up["json"] == {"type": 3, "pressed": False, "keyCode": 36,
                               "platform": 2, "modifier": 0},
          "key Home : INJECT type 3 keyCode=36 (VK_HOME) pressed true/false",
          f"{k_down['json']} / {k_up['json']}")

    codes = await engine.kms_text("hi")
    text_frames = [await kms_client_expect(cast_reader, 3) for _ in range(4)]
    seen = [(f["json"].get("keyCode"), f["json"].get("pressed"))
            for f in text_frames]
    check(codes == [72, 73]
          and seen == [(72, True), (72, False), (73, True), (73, False)]
          and all(f["json"].get("type") == 3 for f in text_frames),
          "text('hi') : touches VK H(72)/I(73) en INJECT type 3", str(seen))

    fr_events = km.text_vk_events("Az-1;", layout="fr")
    check(fr_events == [(81, True), (87, False), (54, False),
                        (49, True), (188, False)],
          "text_vk_events AZERTY fr : A->VK81+Maj, z->VK87, '-'->VK54, "
          "1->VK49+Maj, ';'->VK188", str(fr_events))
    codes_fr = await engine._kms.text("Az", layout="fr")
    fr_frames = [await kms_client_expect(cast_reader, 3) for _ in range(6)]
    seen_fr = [(f["json"].get("keyCode"), f["json"].get("pressed"))
               for f in fr_frames]
    check(codes_fr == [81, 87]
          and seen_fr == [(160, True), (81, True), (81, False),
                          (160, False), (87, True), (87, False)],
          "text('Az', layout=fr) : Maj 160 + VK 81 puis VK 87", str(seen_fr))

    sent = await engine.kms_publish_text("bonjour")
    ok_text = await wait_for(lambda: any(
        topic == "Oplus_Cast" and payload.get("key") == "key_events"
        and json.loads(payload.get("value") or "{}").get("msg_body") == "bonjour"
        for topic, payload, _ in phone.databus), 2)
    key_msg = next((json.loads(payload.get("value") or "{}")
                    for topic, payload, _ in phone.databus
                    if topic == "Oplus_Cast"
                    and payload.get("key") == "key_events"), {})
    check(sent == 1 and ok_text and key_msg.get("msg_type") == 23
          and key_msg.get("msg_body") == "bonjour",
          "texte IME : Oplus_Cast/key_events CastMessage TYPE_COMMIT_TEXT=23",
          json.dumps(key_msg))

    # ---- canal pointeur KMS : hello + tap + molette + glisser
    ptr_reader, ptr_writer = await asyncio.open_connection(
        "127.0.0.1", engine.ports["kms_pointer"])
    await kms_client_send(ptr_writer, 6,
                          {"deviceid": "android_cast_phone", "supportEncrypt": 0},
                          sequence=1)
    ph1 = await kms_client_expect(ptr_reader, 1)
    ph2 = await kms_client_expect(ptr_reader, 1)
    check(ph1["flags"] == 0
          and ph1["json"] == {"sync_t": "resolution", "width": 1272,
                              "height": 2772, "density": 3.5}
          and ph2["json"] == {"sync_t": "arrange", "count": 1, "direction": 3},
          "pointeur : hello SYN_INFO résolution + arrange direction=3 "
          "(pas de DEVICE_ID_SYNC : KmsInputManager ne traite que les events 1..5)",
          f"{ph1['json']} / {ph2['json']}")

    tap_info = await engine.kms_tap(636, 1386)
    t_move_in = await kms_client_expect(ptr_reader, 2)
    t_move = await kms_client_expect(ptr_reader, 3)
    t_down = await kms_client_expect(ptr_reader, 3)
    t_up = await kms_client_expect(ptr_reader, 3)
    check(tap_info.get("x") == 636 and tap_info.get("y") == 1386
          and t_move_in["json"] == {"pctX": 0.5, "pctY": 0.5}
          and t_move["json"].get("type") == 0
          and t_move["json"].get("deltaX") == 0
          and int(t_move["json"].get("deltaY", 0)) > 0
          and t_down["json"] == {"type": 1, "buttonType": 0, "pressed": True}
          and t_up["json"] == {"type": 1, "buttonType": 0, "pressed": False},
          "tap(636,1386) : MOVE_IN (0.5,0.5) + relatif type 0 + clic type 1 down/up",
          f"{t_move_in['json']} {t_move['json']} {t_down['json']}")

    await kms_client_send(cast_writer, 4, {"heartbeat_id": 99}, sequence=3)
    await kms_client_expect(cast_reader, 5)
    body_scroll = await engine.kms_scroll(delta_y=-30)
    sc = await kms_client_expect(ptr_reader, 3)
    check(sc["json"] == {"type": 5, "deltaX": 0, "deltaY": -30, "platform": 2,
                         "isContinuous": False, "scrollPhase": 2,
                         "momentumPhase": 0}
          and body_scroll == sc["json"],
          "scroll(delta_y=-30) : INJECT type 5 molette (isContinuous=false)",
          str(sc["json"]))

    swipe_info = await engine.kms_swipe(200, 400, 600, 800, duration_ms=16)
    sw_frames = [await kms_client_expect(ptr_reader, 3) for _ in range(5)]
    sw_types = [f["json"].get("type") for f in sw_frames]
    check(swipe_info.get("from") == [200.0, 400.0]
          and sw_types == [0, 1, 2, 2, 1]
          and sw_frames[1]["json"].get("pressed") is True
          and sw_frames[-1]["json"].get("pressed") is False
          and all(isinstance(f["json"].get("deltaX"), int)
                  and isinstance(f["json"].get("deltaY"), int)
                  for f in sw_frames if f["json"].get("type") == 2),
          "swipe : déplacement type 0 + clic tenu + drag type 2 + relâche",
          str(sw_types))

    # ---- T46 : API contrôle étendue (clic, longpress, drag, texte, miroir)
    from engine import mirror_input as mi
    click_down = await engine.kms_click(button_type=2, pressed=True)
    c_down = await kms_client_expect(ptr_reader, 3)
    click_up = await engine.kms_click(button_type=2, pressed=False)
    c_up = await kms_client_expect(ptr_reader, 3)
    check(click_down["action"] == "down" and click_up["action"] == "up"
          and c_down["json"] == {"type": 1, "buttonType": 2, "pressed": True}
          and c_up["json"] == {"type": 1, "buttonType": 2, "pressed": False},
          "kms_click button 2 pressed true/false -> INJECT type 1 down/up",
          f"{c_down['json']} / {c_up['json']}")

    lp = await engine.kms_long_press(x=600, y=800, duration_ms=10)
    lp_down = await kms_client_expect(ptr_reader, 3)
    lp_up = await kms_client_expect(ptr_reader, 3)
    check(lp.get("ms") == 10 and lp.get("x") == 600 and lp.get("y") == 800
          and lp_down["json"] == {"type": 1, "buttonType": 0, "pressed": True}
          and lp_up["json"] == {"type": 1, "buttonType": 0, "pressed": False},
          "kms_long_press(x=600,y=800,ms=10) -> clic gauche tenu puis relâché",
          str(lp))

    drag = await engine.kms_drag(x1=600, y1=800, x2=700, y2=800,
                                 duration_ms=16, steps=1)
    dr_down = await kms_client_expect(ptr_reader, 3)
    dr_move = await kms_client_expect(ptr_reader, 3)
    dr_up = await kms_client_expect(ptr_reader, 3)
    check(drag.get("from") == [600.0, 800.0] and drag.get("to") == [700.0, 800.0]
          and dr_down["json"].get("type") == 1 and dr_down["json"].get("pressed") is True
          and dr_move["json"].get("type") == 2
          and int(dr_move["json"].get("deltaX", 0)) > 0
          and dr_up["json"].get("type") == 1 and dr_up["json"].get("pressed") is False,
          "kms_drag -> click down + INJECT type 2 (drag) + click up",
          f"{dr_down['json']} {dr_move['json']} {dr_up['json']}")

    mv_rel = await engine.kms_move(dx=20, dy=0)
    await kms_client_expect(ptr_reader, 3)
    mv_drag = await engine.kms_move(dx=20, dy=0, drag=True)
    await kms_client_expect(ptr_reader, 3)
    check(mv_rel["delta"]["type"] == 0 and mv_rel["delta"]["deltaX"] == 10
          and mv_drag["delta"]["type"] == 2 and mv_drag["delta"]["deltaX"] == 10,
          "kms_move relatif type 0 (fond) et type 2 (drag=True)",
          f"{mv_rel['delta']} / {mv_drag['delta']}")

    auto_commit = await engine.kms_input_text("café", mode="auto")
    ok_ac = await wait_for(lambda: any(
        topic == "Oplus_Cast" and payload.get("key") == "key_events"
        and json.loads(payload.get("value") or "{}").get("msg_body") == "café"
        for topic, payload, _ in phone.databus), 2)
    check(auto_commit.get("mode") == "commit" and auto_commit.get("recipients") == 1
          and ok_ac,
          "kms_input_text('café') : non encodable VK -> IME key_events commitText",
          str(auto_commit))

    mapper = mi.MirrorInputMapper(1272, 2772)
    fx, fy = mapper.fraction(200, 400, 1000, 2000)
    px, py = mapper.point(200, 400, 1000, 2000)
    check(abs(fx - 0.2) < 1e-9 and abs(fy - 0.2) < 1e-9
          and abs(px - 254.4) < 1e-6 and abs(py - 554.4) < 1e-6
          and mapper.buttons_from_mask((1 << 8) | (1 << 10)) == (True, False, True)
          and mi.keysym_event(0x61) == ("text", "a")
          and mi.keysym_event(0x41) == ("text", "A")
          and mi.keysym_event(0xFF0D) == ("key", "enter")
          and mi.keysym_event(0xFF51) == ("key", "left")
          and mi.keysym_event(0xFFE1) == ("mod", "shift")
          and mi.keysym_event(0x1008FF12) is None
          and mapper.key_edges(bytes([0x01, 0x02]) + bytes(30),
                               bytes([0x03, 0x01]) + bytes(30))
          == [(1, True), (8, True), (9, False)],
          "mirror_input : géométrie fenêtre->téléphone, boutons X11, keysyms, "
          "arêtes clavier", f"fx={fx} px={px}")

    await engine._handle_mirror_event({"kind": "text", "text": "ab"})
    fe = [await kms_client_expect(cast_reader, 3) for _ in range(4)]
    seen_e = [(f["json"].get("keyCode"), f["json"].get("pressed"))
              for f in fe]
    check(seen_e == [(65, True), (65, False), (66, True), (66, False)],
          "mirror-input texte : touches VK (INJECT type 3) prioritaires sur key_events",
          str(seen_e))

    rep = mi.KeyRepeater(delay=0.5, interval=0.05)
    rep.press(38, "text", "a", 1.0)
    before = rep.due(1.49)
    first = rep.due(1.5)
    between = rep.due(1.54)
    second = rep.due(1.55)
    check(before is None
          and first == {"kind": "text", "text": "a", "repeat": True}
          and between is None
          and second == {"kind": "text", "text": "a", "repeat": True},
          "KeyRepeater texte : délai 0.5 s puis intervalle 0.05 s",
          f"{first} / {second}")
    rep.release(38)
    check(rep.due(2.0) is None,
          "KeyRepeater : release par keycode arrête la répétition")
    rep.press(56, "text", "b", 3.0)
    rep.release(38)
    shift_same = rep.due(3.6)
    rep.release(56)
    check(shift_same == {"kind": "text", "text": "b", "repeat": True}
          and rep.due(4.0) is None,
          "KeyRepeater : release d'un autre keycode n'arrête pas la touche tenue")
    rep.press(38, "text", "A", 5.0)
    rep.release(38)
    check(rep.due(6.0) is None,
          "KeyRepeater : Shift changé entre press ('A') et release → arrêt par keycode")
    rep.press(38, "text", "A", 7.0, True)
    shifted_rep = rep.due(7.5)
    rep.release(38)
    check(shifted_rep == {"kind": "text", "text": "A", "repeat": True,
                          "shift": True},
          "KeyRepeater : répétition d'un texte sous Shift conserve le drapeau shift",
          str(shifted_rep))
    rep.press(22, "key", "backspace", 10.0)
    key_rep = rep.due(10.5)
    rep.reset()
    check(key_rep == {"kind": "key", "name": "backspace", "pressed": True,
                      "repeat": True}
          and rep.due(11.5) is None,
          "KeyRepeater touche spéciale : repeat pressed=True, reset l'arrête",
          str(key_rep))
    rep.press(37, "mod", "ctrl", 20.0)
    rep.press(62, "key", "shift", 20.0)
    check(rep.due(21.0) is None,
          "KeyRepeater : modificateurs jamais répétés")
    prev_delay = os.environ.get("DSP_MIRROR_REPEAT_DELAY")
    prev_interval = os.environ.get("DSP_MIRROR_REPEAT_INTERVAL")
    try:
        os.environ["DSP_MIRROR_REPEAT_DELAY"] = "0.2"
        os.environ["DSP_MIRROR_REPEAT_INTERVAL"] = "0.01"
        rep_env = mi.KeyRepeater()
        os.environ["DSP_MIRROR_REPEAT_INTERVAL"] = "0"
        rep_env_min = mi.KeyRepeater()
    finally:
        for _name, _prev in (("DSP_MIRROR_REPEAT_DELAY", prev_delay),
                             ("DSP_MIRROR_REPEAT_INTERVAL", prev_interval)):
            if _prev is None:
                os.environ.pop(_name, None)
            else:
                os.environ[_name] = _prev
    rep_env.press(38, "text", "x", 0.0)
    check(rep_env.delay == 0.2 and rep_env.interval == 0.01
          and rep_env.due(0.19) is None and rep_env.due(0.2) is not None,
          "KeyRepeater : DSP_MIRROR_REPEAT_DELAY/INTERVAL surchargent les défauts",
          f"delay={rep_env.delay} interval={rep_env.interval}")
    check(rep_env_min.interval == 0.001,
          "KeyRepeater : DSP_MIRROR_REPEAT_INTERVAL env borné à >= 0.001 s",
          str(rep_env_min.interval))

    held_mods = {"ctrl": {37}, "alt": {64}}
    mod_releases = mi.release_held_modifiers(held_mods)
    check(mod_releases == [{"kind": "key", "name": "alt", "pressed": False},
                           {"kind": "key", "name": "ctrl", "pressed": False}]
          and held_mods == {},
          "mirror_input : release_held_modifiers émet les releases et vide l'état",
          str(mod_releases))
    held_ctrl: dict[str, set[int]] = {}
    ctrl_left = mi.press_held_modifier(held_ctrl, "ctrl", 37)
    ctrl_right = mi.press_held_modifier(held_ctrl, "ctrl", 105)
    ctrl_mid = mi.release_held_modifier(held_ctrl, "ctrl", 37)
    ctrl_last = mi.release_held_modifier(held_ctrl, "ctrl", 105)
    check(ctrl_left == {"kind": "key", "name": "ctrl", "pressed": True}
          and ctrl_right == {"kind": "key", "name": "ctrl", "pressed": True}
          and ctrl_mid is None
          and ctrl_last == {"kind": "key", "name": "ctrl", "pressed": False}
          and held_ctrl == {},
          "mirror_input : Ctrl gauche+droit → un seul release après le dernier",
          f"{ctrl_left}/{ctrl_mid}/{ctrl_last}")
    cap_events = []
    capture = mi.X11MirrorCapture(cap_events.append)
    capture._held_mods = {"ctrl": {37}, "meta": {133}}
    capture._release_window()
    check({(e["name"], e["pressed"]) for e in cap_events}
          == {("ctrl", False), ("meta", False)}
          and capture._held_mods == {},
          "X11MirrorCapture : _release_window émet le release des modificateurs tenus",
          str(cap_events))

    await engine._handle_mirror_event({"kind": "key", "name": "ctrl",
                                       "pressed": True})
    ctrl_down = await kms_client_expect(cast_reader, 3)
    check(ctrl_down["json"] == {"type": 3, "keyCode": 162, "pressed": True,
                                "platform": 2, "modifier": 0}
          and engine._mirror_mods == {"ctrl"},
          "mirror-input ctrl down -> INJECT type 3 keyCode 162 + mods suivis",
          str(ctrl_down["json"]))

    await engine._handle_mirror_event({"kind": "text", "text": "c"})
    cc_down = await kms_client_expect(cast_reader, 3)
    cc_up = await kms_client_expect(cast_reader, 3)
    ok_no_commit = not any(
        topic == "Oplus_Cast" and payload.get("key") == "key_events"
        and json.loads(payload.get("value") or "{}").get("msg_body") == "c"
        for topic, payload, _ in phone.databus)
    check(cc_down["json"].get("type") == 3
          and cc_down["json"].get("keyCode") == 67
          and cc_down["json"].get("pressed") is True
          and cc_up["json"].get("keyCode") == 67
          and cc_up["json"].get("pressed") is False
          and ok_no_commit,
          "mirror-input texte avec ctrl -> raccourci VK (keyCode 67 down/up) sans commit",
          f"{cc_down['json']} / {cc_up['json']}")

    await engine._handle_mirror_event({"kind": "text", "text": "é"})
    await asyncio.sleep(0.05)
    ok_skip_commit = not any(
        topic == "Oplus_Cast" and payload.get("key") == "key_events"
        and json.loads(payload.get("value") or "{}").get("msg_body") == "é"
        for topic, payload, _ in phone.databus)
    check(ok_skip_commit,
          "mirror-input raccourci : caractère hors VK ignoré sans commit texte")

    await engine._handle_mirror_event({"kind": "key", "name": "ctrl",
                                       "pressed": False})
    ctrl_up = await kms_client_expect(cast_reader, 3)
    check(ctrl_up["json"].get("keyCode") == 162
          and ctrl_up["json"].get("pressed") is False
          and engine._mirror_mods == set(),
          "mirror-input ctrl up -> INJECT type 3 keyCode 162 false, mods vidés",
          str(ctrl_up["json"]))

    await engine._handle_mirror_event({"kind": "text", "text": "c"})
    after_down = await kms_client_expect(cast_reader, 3)
    after_up = await kms_client_expect(cast_reader, 3)
    check(after_down["json"].get("keyCode") == 67
          and after_down["json"].get("pressed") is True
          and after_up["json"].get("keyCode") == 67
          and after_up["json"].get("pressed") is False,
          "mirror-input texte après relâchement ctrl -> chemin VK habituel (67 down/up)",
          f"{after_down['json']} / {after_up['json']}")

    await engine._handle_mirror_event({"kind": "text", "text": "é"})
    ok_commit_back = await wait_for(lambda: any(
        topic == "Oplus_Cast" and payload.get("key") == "key_events"
        and json.loads(payload.get("value") or "{}").get("msg_body") == "é"
        for topic, payload, _ in phone.databus), 2)
    check(ok_commit_back,
          "mirror-input texte non VK sans modificateur -> commit key_events rétabli")

    await engine._handle_mirror_event({"kind": "text", "text": "T",
                                       "shift": True})
    sh_frames = [await kms_client_expect(cast_reader, 3) for _ in range(4)]
    seen_sh = [(f["json"].get("keyCode"), f["json"].get("pressed"))
               for f in sh_frames]
    check(seen_sh == [(160, True), (84, True), (84, False), (160, False)]
          and engine._mirror_mods == set(),
          "mirror-input Shift+t -> shift 160 down, VK 84 down/up, shift 160 up",
          str(seen_sh))

    await engine._handle_mirror_event({"kind": "text", "text": "2",
                                       "shift": True})
    az_frames = [await kms_client_expect(cast_reader, 3) for _ in range(2)]
    seen_az = [(f["json"].get("keyCode"), f["json"].get("pressed"))
               for f in az_frames]
    check(seen_az == [(50, True), (50, False)],
          "mirror-input AZERTY Shift+é ('2') -> VK 50 sans shift 160",
          str(seen_az))

    await engine._handle_mirror_event({"kind": "key", "name": "ctrl",
                                       "pressed": True})
    az_ctrl = await kms_client_expect(cast_reader, 3)
    await engine._handle_mirror_event({"kind": "text", "text": "2",
                                       "shift": True})
    azc_frames = [await kms_client_expect(cast_reader, 3) for _ in range(2)]
    await engine._handle_mirror_event({"kind": "key", "name": "ctrl",
                                       "pressed": False})
    azc_up = await kms_client_expect(cast_reader, 3)
    seen_azc = [(f["json"].get("keyCode"), f["json"].get("pressed"))
                for f in azc_frames]
    check(az_ctrl["json"].get("keyCode") == 162
          and seen_azc == [(50, True), (50, False)]
          and azc_up["json"].get("keyCode") == 162,
          "mirror-input Ctrl+Shift+é ('2') -> ctrl 162 + VK 50 sans shift 160",
          f"{az_ctrl['json']} {seen_azc} {azc_up['json']}")

    await engine._handle_mirror_event({"kind": "text", "text": "à",
                                       "shift": True})
    ok_shift_commit = await wait_for(lambda: any(
        topic == "Oplus_Cast" and payload.get("key") == "key_events"
        and json.loads(payload.get("value") or "{}").get("msg_body") == "à"
        for topic, payload, _ in phone.databus), 2)
    check(ok_shift_commit,
          "mirror-input caractère non VK sous shift -> repli commit intact")

    await engine._handle_mirror_event({"kind": "key", "name": "ctrl",
                                       "pressed": True})
    cs_ctrl = await kms_client_expect(cast_reader, 3)
    await engine._handle_mirror_event({"kind": "text", "text": "T",
                                       "shift": True})
    cs_frames = [await kms_client_expect(cast_reader, 3) for _ in range(4)]
    await engine._handle_mirror_event({"kind": "key", "name": "ctrl",
                                       "pressed": False})
    cs_up = await kms_client_expect(cast_reader, 3)
    seen_cs = [(f["json"].get("keyCode"), f["json"].get("pressed"))
               for f in cs_frames]
    check(cs_ctrl["json"].get("keyCode") == 162
          and cs_ctrl["json"].get("pressed") is True
          and seen_cs == [(160, True), (84, True), (84, False), (160, False)]
          and cs_up["json"].get("keyCode") == 162
          and cs_up["json"].get("pressed") is False,
          "mirror-input Ctrl+Shift+t -> ctrl 162, shift 160 + VK 84, ctrl 162 up",
          f"{cs_ctrl['json']} {seen_cs} {cs_up['json']}")

    await engine._handle_mirror_event({"kind": "key", "name": "backspace",
                                       "pressed": True, "repeat": True})
    bs_rep = await kms_client_expect(cast_reader, 3)
    await engine._handle_mirror_event({"kind": "text", "text": "x",
                                       "repeat": True})
    xr_down = await kms_client_expect(cast_reader, 3)
    xr_up = await kms_client_expect(cast_reader, 3)
    check(bs_rep["json"].get("keyCode") == 8
          and bs_rep["json"].get("pressed") is True
          and xr_down["json"].get("keyCode") == 88
          and xr_down["json"].get("pressed") is True
          and xr_up["json"].get("keyCode") == 88
          and xr_up["json"].get("pressed") is False,
          "mirror-input repeat : touche spéciale pressed=true, texte VK down/up",
          f"{bs_rep['json']} {xr_down['json']}")

    await engine._handle_mirror_event({"kind": "key", "name": "alt",
                                       "pressed": True})
    alt_down = await kms_client_expect(cast_reader, 3)
    held_alt = set(engine._mirror_mods)
    await engine._stop_mirror_input()
    alt_stop = await kms_client_expect(cast_reader, 3)
    stopped_clear = set(engine._mirror_mods)
    await engine._handle_mirror_event({"kind": "key", "name": "meta",
                                       "pressed": True})
    meta_down = await kms_client_expect(cast_reader, 3)
    held_meta = set(engine._mirror_mods)
    engine._start_mirror_input()
    check(held_alt == {"alt"} and alt_down["json"].get("keyCode") == 164
          and alt_stop["json"].get("keyCode") == 164
          and alt_stop["json"].get("pressed") is False
          and stopped_clear == set()
          and held_meta == {"meta"} and meta_down["json"].get("keyCode") == 91
          and engine._mirror_mods == set(),
          "mirror-input arrêt/démarrage : release 164 émis puis modificateurs réinitialisés",
          f"{held_alt}/{alt_stop['json']}/{stopped_clear}/{held_meta}")

    await engine._handle_mirror_event({"kind": "key", "name": "ctrl",
                                       "pressed": True})
    await engine._handle_mirror_event({"kind": "key", "name": "meta",
                                       "pressed": True})
    await kms_client_expect(cast_reader, 3)
    await kms_client_expect(cast_reader, 3)
    emitted = mi.release_held_modifiers(set(engine._mirror_mods))
    for release_event in emitted:
        await engine._handle_mirror_event(release_event)
    rel_frames = [await kms_client_expect(cast_reader, 3) for _ in range(2)]
    check(engine._mirror_mods == set()
          and {(f["json"].get("keyCode"), f["json"].get("pressed"))
               for f in rel_frames} == {(162, False), (91, False)},
          "mirror-input releases émis (perte focus/fenêtre) -> _mirror_mods vidé",
          str(emitted))

    await engine._handle_mirror_event({"kind": "key", "name": "ctrl",
                                       "pressed": True})
    await engine._handle_mirror_event({"kind": "key", "name": "alt",
                                       "pressed": True})
    await engine._handle_mirror_event({"kind": "key", "name": "meta",
                                       "pressed": True})
    for _ in range(3):
        await kms_client_expect(cast_reader, 3)
    await engine._stop_mirror_input()
    stop_frames = [await kms_client_expect(cast_reader, 3) for _ in range(3)]
    check(engine._mirror_mods == set()
          and {f["json"].get("keyCode") for f in stop_frames}
          == {162, 164, 91}
          and all(f["json"].get("pressed") is False for f in stop_frames),
          "mirror-input _stop_mirror_input -> releases 162/164/91 false émis",
          str([f["json"] for f in stop_frames]))

    orig_kms_key = engine.kms_key

    async def _fail_kms_key(*_args, **_kwargs):
        raise km.KmsNotConnected("canal coupé")

    engine.kms_key = _fail_kms_key
    try:
        await engine._handle_mirror_event({"kind": "key", "name": "ctrl",
                                           "pressed": True})
    finally:
        engine.kms_key = orig_kms_key
    check(engine._mirror_mods == set(),
          "mirror-input échec kms_key : _mirror_mods inchangé",
          str(engine._mirror_mods))

    prev_queue = engine._mirror_queue
    test_queue = asyncio.Queue(maxsize=2)
    engine._mirror_queue = test_queue
    kept = []
    try:
        engine._queue_mirror_event({"kind": "move", "fx": 0.1, "fy": 0.1})
        engine._queue_mirror_event({"kind": "text", "text": "x"})
        engine._queue_mirror_event({"kind": "key", "name": "ctrl",
                                    "pressed": False})
        engine._queue_mirror_event({"kind": "text", "text": "y"})
        kept = [test_queue.get_nowait() for _ in range(test_queue.qsize())]
    finally:
        for _kept in kept:
            test_queue.task_done()
        engine._mirror_queue = prev_queue
    check([event.get("kind") for event in kept] == ["text", "key"]
          and kept[0].get("text") == "x"
          and kept[1].get("name") == "ctrl",
          "mirror-input file pleine : événement key conservé, autre kind jeté",
          str(kept))

    from engine import adb_input as ai
    with tempfile.TemporaryDirectory() as td:
        fake = os.path.join(td, "adb")
        out = os.path.join(td, "args.txt")
        with open(fake, "w") as fh:
            fh.write(f"#!/bin/sh\necho \"$@\" >> {out}\n")
        os.chmod(fake, 0o755)
        touch = ai.AdbTouch(1272, 2772, lambda _m: None, adb=fake,
                            serial="SER", enabled=True, timeout=5.0)
        await touch.handle({"kind": "move", "fx": 0.5, "fy": 0.5})
        await touch.handle({"kind": "press", "button": 0, "fx": 0.5, "fy": 0.5})
        await touch.handle({"kind": "release", "button": 0})
        await touch.handle({"kind": "press", "button": 0, "fx": 0.25, "fy": 0.25})
        await touch.handle({"kind": "move", "fx": 0.5, "fy": 0.5})
        await touch.handle({"kind": "release", "button": 0})
        await touch.handle({"kind": "scroll", "dx": 0, "dy": 30,
                            "fx": 0.5, "fy": 0.5})
        await touch.handle({"kind": "press", "button": 2, "fx": 0.5, "fy": 0.5})
        await touch.handle({"kind": "release", "button": 2})
        await touch.handle({"kind": "press", "button": 1, "fx": 0.5, "fy": 0.5})
        await touch.handle({"kind": "release", "button": 1})
        with open(out) as fh:
            cmds = [line.strip() for line in fh if line.strip()]
        check(cmds == ["-s SER shell input tap 636 1386",
                       "-s SER shell input swipe 318 693 636 1386 200",
                       "-s SER shell input swipe 636 1386 636 1606 150",
                       "-s SER shell input swipe 636 1386 636 1386 600"],
              "adb_input : repli pointeur (tap / swipe / molette haut->doigt bas / "
              "clic droit->appui long, bouton milieu ignoré)",
              str(cmds))

    # ---- trames entrantes tél→PC : MOVE_IN (2), CAST_APP_MESSAGE (7)
    await kms_client_send(ptr_writer, 2, {"pctX": 0.25, "pctY": 0.75}, sequence=2)
    ok_move_in = await wait_for(lambda: any(
        n == "kms" and b.get("event") == "move_in"
        and b.get("pctX") == 0.25 and b.get("pctY") == 0.75
        for n, b in events), 2)
    check(ok_move_in,
          "event 2 entrant (MOVE_IN tél→PC) -> on_event('kms', move_in, pctX/pctY)")
    await kms_client_send(cast_writer, 7, {
        "msg_type": 0, "msg_cmd": "synergy_pc_update_cursor_position",
        "msg_body": "12345", "msg_value": -1, "client_id": 0}, sequence=4)
    ok_cam = await wait_for(lambda: any(
        n == "kms" and b.get("event") == "cast_app_message"
        and (b.get("decoded") or {}).get("msg_cmd")
        == "synergy_pc_update_cursor_position"
        and (b.get("decoded") or {}).get("msg_body") == "12345"
        and (b.get("decoded") or {}).get("msg_value") == -1
        for n, b in events), 2)
    check(ok_cam and km.decode_cast_app_message(
              {"msg_type": 0, "msg_cmd": "enable_key_event",
               "msg_body": "1", "msg_value": -1, "client_id": 0})
          == {"msg_cmd": "enable_key_event", "msg_body": "1",
              "msg_value": -1, "client_id": 0, "msg_type": 0},
          "event 7 entrant (CastInputService) -> cast_app_message décodé "
          "(msg_cmd/msg_body/msg_value/client_id)")
    motion = km.decode_inject({"type": 1, "act": 2, "pts": [
        {"pt_id": 0, "tool_t": 1, "x": 0.5, "y": 0.4}]})
    keydec = km.decode_inject({"type": 3, "key_c": 29, "act": 0, "meta_s": 0})
    check(motion["kind"] == "motion" and motion["action"] == 2
          and motion["points"][0]["x"] == 0.5
          and keydec["kind"] == "key" and keydec["key_code"] == 29
          and keydec["action"] == 0,
          "decode_inject : KmsMotionEvent (pts) / KmsKeyEvent (key_c) tél→PC")

    # ---- état, événements et perte des liens
    state = engine.kms_state()
    check(state["cast"]["connected"] and state["pointer"]["connected"]
          and state["cast"]["peer"].startswith("127.0.0.1:")
          and state["port"] == engine.ports["kms"]
          and state["pointer_port"] == engine.ports["kms_pointer"]
          and state["codec"] == "plaintext",
          "kms_state() : 2 canaux connectés, ports, codec plaintext",
          json.dumps(state)[:180])
    kms_events = [body for name, body in events if name == "kms"]
    check(any(b.get("event") == "armed" for b in kms_events)
          and any(b.get("event") == "hello" and b.get("channel") == "cast"
                  for b in kms_events)
          and any(b.get("event") == "hello" and b.get("channel") == "pointer"
                  for b in kms_events)
          and any(b.get("event") == "heartbeat" for b in kms_events),
          "événements KMS émis (armed, hello cast/pointer, heartbeat)",
          str([b.get("event") for b in kms_events]))

    n_input = sum(1 for topic, payload, _ in phone.databus
                  if topic == "Oplus_Cast" and payload.get("key") == "input_service")
    n_pointer = sum(topic == "Oplus_KeyMouseLink" for topic, _, _ in phone.databus)
    ptr_writer.close()
    pointer_retry = await wait_for(lambda: sum(
        topic == "Oplus_KeyMouseLink" for topic, _, _ in phone.databus) > n_pointer, 3)
    check(pointer_retry and engine._kms.connected("cast") and n_input == sum(
        topic == "Oplus_Cast" and payload.get("key") == "input_service"
        for topic, payload, _ in phone.databus),
        "perte du pointeur seul : ré-armement sans interrompre le clavier")
    cast_writer.close()
    closed = await wait_for(lambda: not engine._kms.connected("cast")
                            and not engine._kms.connected("pointer"), 2)
    disc_events = [body for name, body in events
                   if name == "kms" and body.get("event") == "disconnected"]
    rearm = await wait_for(lambda: sum(
        1 for topic, payload, _ in phone.databus
        if topic == "Oplus_Cast" and payload.get("key") == "input_service") > n_input, 3)
    check(closed and {b.get("channel") for b in disc_events}
          == {"cast", "pointer"} and rearm,
          "fermeture des 2 clients KMS -> état déconnecté + événements disconnected "
          "+ ré-armement auto (input_service ré-émis)",
          f"{rearm} {[b.get('channel') for b in disc_events]}")
    disconnected_error = None
    try:
        await engine.kms_tap(10, 10)
    except km.KmsNotConnected as exc:
        disconnected_error = exc
    check(disconnected_error is not None,
          "tap sans lien pointeur -> KmsNotConnected (échec explicite)",
          str(disconnected_error)[:90])

    # ---- trame + couche crypto (codec isolé)
    raw = km.frame(km.EV_SYN_INFO, {"sync_t": "resolution", "width": 10,
                                    "height": 20, "density": 1.0},
                   sequence=7, timestamp=1234567890)
    parsed = km.parse_frame(raw)
    check(raw[:2] == b"\xab\x12" and len(raw) == 24 + parsed["length"]
          and parsed["event_type"] == 1 and parsed["sequence"] == 7
          and parsed["timestamp"] == 1234567890
          and parsed["json"] == {"sync_t": "resolution", "width": 10,
                                 "height": 20, "density": 1.0},
          "MessageProtocol : trame 0xAB12 24 o. BE (magic/version/type/seq/ts/JSON)")
    bad_magic = None
    try:
        km.parse_header(b"\x00" * 24)
    except km.KmsProtocolError as exc:
        bad_magic = exc
    check(bad_magic is not None and "magic" in str(bad_magic),
          "magic invalide -> KmsProtocolError", str(bad_magic))

    plain = km.PlaintextCodec()
    enc_plain, plain_flags = plain.encode(b'{"type":3}', encrypt=False)
    plain_refused = None
    try:
        plain.decode(b"x", km.FLAG_ENCRYPTED)
    except km.KmsCryptoError as exc:
        plain_refused = exc
    check(enc_plain == b'{"type":3}' and plain_flags == 0
          and plain_refused is not None,
          "PlaintextCodec : flags=0, corps chiffré (flags&1) refusé sans clé")

    codec = km.AesGcmCodec("session-pwd")
    test_data = codec.make_test_data()
    check(codec.name == "aes-gcm" and not codec.validated
          and codec.key == hashlib.sha256(b"session-pwd").digest()[:16],
          "AesGcmCodec (MessageCrypto 17.20.11) : clé = SHA-256(mdp UTF-8)[:16], "
          "non validé sans testData")
    raw_td = base64.b64decode(test_data)
    td_iv = raw_td[:12]
    td_plain = AESGCM(codec.key).decrypt(td_iv, raw_td[12:], None)
    codec_peer = km.AesGcmCodec("session-pwd", test_data=test_data)
    check(len(raw_td) == 12 + len(b"1234abcd") + 16 and td_plain == b"1234abcd"
          and codec_peer.validated and codec_peer.encryption_ready
          and not km.AesGcmCodec("autre-pwd", test_data=test_data).validated,
          "testData = base64(IV12 || AES-128-GCM('1234abcd')) (déchiffré hors "
          "codec par cryptography AESGCM)", f"len={len(raw_td)}")
    payload_plain = b'{"type":3,"pressed":true}'
    ct, enc_flags = codec_peer.encode(payload_plain, encrypt=True)
    check(enc_flags == km.FLAG_ENCRYPTED
          and len(ct) == 12 + len(payload_plain) + 16
          and codec_peer.decode(ct, enc_flags) == payload_plain
          and AESGCM(codec.key).decrypt(ct[:12], ct[12:], None) == payload_plain,
          "AES/GCM/NoPadding : corps = IV(12) || ciphertext || tag(16), flags&1, "
          "aucune AAD", f"clair={len(payload_plain)} chiffré={len(ct)}")
    wrong_ok = codec_peer.validate_peer_encryption(test_data)
    wrong_test = km.AesGcmCodec("autre-pwd").validate_peer_encryption(test_data)
    bad_tag = None
    try:
        codec_peer.decode(ct[:-1] + bytes([ct[-1] ^ 1]), enc_flags)
    except km.KmsCryptoError as exc:
        bad_tag = exc
    check(wrong_ok and not wrong_test and bad_tag is not None
          and km.codec_from_env({}).name == "plaintext",
          "validatePeerEncryption (déchiffrement + rechiffrement même IV), "
          "tag altéré refusé, défaut plaintext", f"wrong_ok={wrong_ok}")
    env_bad = None
    try:
        km.codec_from_env({"DSP_KMS_CRYPTO": "aes-gcm",
                           "DSP_KMS_PASSWORD": "session-pwd"})
    except km.KmsCryptoError as exc:
        env_bad = exc
    env_codec = km.codec_from_env({"DSP_KMS_CRYPTO": "aes-gcm",
                                   "DSP_KMS_PASSWORD": "session-pwd",
                                   "DSP_KMS_TEST_DATA": test_data})
    check(env_bad is not None and "DSP_KMS_TEST_DATA" in str(env_bad)
          and env_codec.name == "aes-gcm" and env_codec.validated
          and env_codec.encryption_ready,
          "codec_from_env : DSP_KMS_CRYPTO=aes-gcm exige testData valide "
          "(échec explicite sinon)", str(env_bad)[:80])

    # ---- session chiffrée de bout en bout (faux client KMS + serveur dédié)
    enc_server = km.KmsInputServer(
        host="127.0.0.1", port=0, pointer_port=0, local_ip="127.0.0.1",
        codec=km.AesGcmCodec("session-pwd", test_data=test_data),
        log=lambda _t: None, on_event=lambda _e, _b: None)
    enc_ports = await enc_server.start()
    enc_codec = km.AesGcmCodec("session-pwd", test_data=test_data)
    e_reader, e_writer = await asyncio.open_connection(
        "127.0.0.1", enc_ports["cast"])
    await kms_client_send(e_writer, 6, {"deviceid": "android_cast_phone",
                                        "supportEncrypt": 1}, sequence=1)
    eh1 = await kms_client_expect(e_reader, 1)
    eh2 = await kms_client_expect(e_reader, 6)
    check(eh1["flags"] == 0 and eh2["flags"] == 0
          and eh2["json"] == {"deviceid": "oconnect_linux",
                              "supportEncrypt": 1},
          "chiffrement : hello SYN_INFO + DEVICE_ID_SYNC en clair, "
          "supportEncrypt=1 (codec validé)", str(eh2["json"]))
    await enc_server.key("home")
    ek_down = await kms_client_expect(e_reader, 3)
    ek_up = await kms_client_expect(e_reader, 3)
    dec_down = enc_codec.decode(ek_down["body"], ek_down["flags"])
    check(ek_down["flags"] == km.FLAG_ENCRYPTED
          and ek_up["flags"] == km.FLAG_ENCRYPTED
          and len(ek_down["body"]) == 12 + len(dec_down) + 16
          and json.loads(dec_down) == {"type": 3, "pressed": True,
                                       "keyCode": 36, "platform": 2,
                                       "modifier": 0},
          "INJECT chiffré (flags=1) : IV(12)||AES-GCM, clair type 3 Home "
          "keyCode 36", f"flags={ek_down['flags']} len={len(ek_down['body'])}")
    await kms_client_send(e_writer, 4, {"heartbeat_id": 77}, sequence=2)
    e_hb = await kms_client_expect(e_reader, 5)
    check(e_hb["flags"] == 0 and e_hb["json"] == {"heartbeat_id": 77},
          "heartbeat en clair même en session chiffrée (event 5, flags=0)")
    e_writer.close()
    ep_reader, ep_writer = await asyncio.open_connection(
        "127.0.0.1", enc_ports["pointer"])
    await kms_client_send(ep_writer, 6,
                          {"deviceid": "android_cast_phone", "supportEncrypt": 1},
                          sequence=1)
    ep1 = await kms_client_expect(ep_reader, 1)
    ep2 = await kms_client_expect(ep_reader, 1)
    await enc_server.move_in(636, 1386)
    em = await kms_client_expect(ep_reader, 2)
    dec_m = enc_codec.decode(em["body"], em["flags"])
    check(ep1["flags"] == 0 and ep2["flags"] == 0
          and ep1["json"].get("sync_t") == "resolution"
          and ep2["json"].get("sync_t") == "arrange"
          and em["flags"] == km.FLAG_ENCRYPTED
          and json.loads(dec_m) == {"pctX": 0.5, "pctY": 0.5},
          "pointeur chiffré : hello clair (resolution+arrange), MOVE_IN "
          "chiffré (flags=1)", f"flags={em['flags']}")
    await enc_server.move_by(20, 0)
    em2 = await kms_client_expect(ep_reader, 3)
    dec_m2 = (json.loads(enc_codec.decode(em2["body"], em2["flags"]))
              if em2["flags"] == km.FLAG_ENCRYPTED else {})
    check(em2["flags"] == km.FLAG_ENCRYPTED
          and dec_m2.get("type") == 0 and dec_m2.get("deltaX") == 10,
          "INJECT relatif type 0 (deltaX=10) chiffré sur le canal pointeur",
          str(dec_m2))
    ep_writer.close()
    await enc_server.stop()


async def check_battery_and_cast_stop(engine, phone, events) -> None:
    section("batterie par DataSync 15001 + arrêt du cast : clavier rendu au téléphone")
    sync = {
        "data_sync_msg_encrypt": False,
        "data_sync_msg_id": "",
        "data_sync_msg_module": 15001,
        "data_sync_msg_payload": json.dumps(
            {"device_screen_status": True, "device_screen_locked_status": False,
             "batteryInfo": {"batteryLevel": 71, "batteryCharging": 1}},
            separators=(",", ":")),
        "data_sync_msg_priority": -1,
        "data_sync_msg_type": "15001",
    }
    phone.send_tl(81, json.dumps(sync, separators=(",", ":")).encode())

    def _battery_event() -> dict | None:
        match = None
        for name, body in events:
            if name != "databus" or body.get("topic") != "Oplus_MacConnect":
                continue
            try:
                outer = json.loads(body.get("msg") or "{}")
                value = json.loads(outer.get("value") or "{}")
            except ValueError:
                continue
            if outer.get("key") == "batteryInfo" and value.get("batteryLevel") == 71:
                match = value
        return match

    ok_bat = await wait_for(lambda: _battery_event() is not None, 2)
    bat = _battery_event() or {}
    check(ok_bat and bat.get("batteryLevel") == 71
          and bat.get("batteryCharging") == 1
          and str(bat.get("deviceId", "")).upper() == phone.device_id.upper()
          and bat.get("type_from") == 100,
          "DataSync module 15001 (batteryInfo) -> databus Oplus_MacConnect "
          "clé batteryInfo (type_from/batteryLevel/batteryCharging/deviceId)",
          json.dumps(bat))
    dev = next((d for d in engine.remote_devices()
                if str(d.get("deviceId", "")).upper() == phone.device_id.upper()),
               {})
    check(isinstance(dev.get("batteryInfo"), dict)
          and dev["batteryInfo"].get("batteryLevel") == 71,
          "modèle device : batteryInfo conservée (peer_info / onPeerDeviceInfoChanged)",
          str(dev.get("batteryInfo")))
    check(any(n == "peer_info" and isinstance(b.get("batteryInfo"), dict)
              and b["batteryInfo"].get("batteryLevel") == 71
              for n, b in events),
          "on_event('peer_info') émis avec batteryInfo (mise à jour de l'UI)")

    session = next((s for s in engine._epi.sessions if not s.closed), None)
    check(session is not None and session.cast.cast_active,
          "cast actif avant le déclencheur d'arrêt")
    reader, writer = await asyncio.open_connection("127.0.0.1", engine.ports["kms"])
    await kms_client_send(writer, 6,
                          {"deviceid": "android_cast_phone", "supportEncrypt": 0},
                          sequence=1)
    await kms_client_expect(reader, 1)
    await kms_client_expect(reader, 6)
    check(engine._kms.connected("cast"), "client KMS cast connecté avant l'arrêt")
    n_before = sum(1 for topic, payload, _ in phone.databus
                   if topic == "Oplus_Cast" and payload.get("key") == "input_service")
    trigger_file = os.environ.get("SYNERGY_TRIGGER_FILE", "")
    with open(trigger_file, "w", encoding="utf-8") as handle:
        json.dump({"event": "stop_mirror", "source": "cast-service", "params": {}},
                  handle)
    ok_stop = await wait_for(lambda: session is not None
                             and not session.cast.cast_active
                             and not engine._kms.connected("cast"), 2)
    check(ok_stop, "trigger stop_mirror : cast inactif + lien KMS fermé "
          "(clavier rendu au téléphone)")
    await asyncio.sleep(1.2)
    n_after = sum(1 for topic, payload, _ in phone.databus
                  if topic == "Oplus_Cast" and payload.get("key") == "input_service")
    check(n_after == n_before,
          "arrêt du cast : aucun ré-armement input_service (pas de clavier "
          "capturé hors cast)", f"{n_before} -> {n_after}")
    writer.close()
    if session is not None:
        engine._trigger_cast(session, "reprise après test")
        ok_rearm = await wait_for(lambda: session.cast.cast_active, 2)
        check(ok_rearm, "nouveau cast : armement KMS relancé")


async def check_synergy_wss(tmpdir: str) -> None:
    from engine import synergy
    section("wss Synergy (8080) : handshake, reqksc -> rspksc, ping/pong")
    check(synergy.accept_key("dGhlIHNhbXBsZSBub25jZQ==")
          == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=", "Sec-WebSocket-Accept RFC 6455")
    # certificat absent (défaut persistant, /tmp volatile) : paire auto-signée générée
    gen_cert = os.path.join(tmpdir, "gen", "synergy_cert.pem")
    gen_key = os.path.join(tmpdir, "gen", "synergy_key.pem")
    gen_logs: list[str] = []
    gen_srv = synergy.SynergyServer(host="127.0.0.1", port=0, cert=gen_cert, key=gen_key,
                                    log=gen_logs.append)
    gen_port = await gen_srv.start()
    check(bool(gen_port) and os.path.exists(gen_cert) and os.path.exists(gen_key),
          "wss sans certificat : paire auto-signée générée et serveur à l'écoute")
    check(os.path.exists(gen_key) and (os.stat(gen_key).st_mode & 0o777) == 0o600,
          "clé privée générée en 0600")
    check(any("auto-signée créée" in line for line in gen_logs),
          "journal : paire auto-signée signalée")
    if gen_port:
        await gen_srv.stop()
    gen_logs2: list[str] = []
    gen_srv2 = synergy.SynergyServer(host="127.0.0.1", port=0, cert=gen_cert, key=gen_key,
                                     log=gen_logs2.append)
    check(bool(await gen_srv2.start()), "wss : certificat généré réutilisé au démarrage suivant")
    await gen_srv2.stop()
    cert = os.path.join(tmpdir, "wss-cert.pem")
    key = os.path.join(tmpdir, "wss-key.pem")
    made = subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
         "-keyout", key, "-out", cert, "-days", "1", "-subj", "/CN=127.0.0.1"],
        capture_output=True, timeout=30)
    if made.returncode != 0 or not os.path.exists(cert):
        check(False, "certificat de test généré (openssl)", made.stderr[-120:].decode("utf-8", "replace"))
        return
    logs: list[str] = []
    hits: list[str] = []
    cmds: list[dict] = []
    infos: list[dict] = []
    client_events: list[tuple[str, str]] = []
    srv = synergy.SynergyServer(host="127.0.0.1", port=0, cert=cert, key=key,
                                log=logs.append,
                                on_start_mirror=lambda: hits.append("start_mirror"),
                                on_cmd=cmds.append, on_info=infos.append,
                                on_client=lambda event, tag: client_events.append(
                                    (event, tag)))
    port = await srv.start()
    check(bool(port), "serveur wss lié", str(port))
    if not port:
        return
    reader, writer, head = await _wss_connect(port)
    check(b"101 Switching Protocols" in head
          and b"s3pPLMBiTxaQ9kYGzzhZRbK+xOo=" in head, "handshake WS 101")
    check(srv.client_count == 1 and len(client_events) == 1
          and client_events[0][0] == "connected",
          "client WS enregistré (on_client('connected'))", str(client_events))
    check(srv.client_tags and srv.client_tags[0].startswith("127.0.0.1:"),
          "client tag peer ip:port", str(srv.client_tags))
    req = {"category": "synergy", "msg_body": {"cmd_body": "", "cmd_type": "reqksc",
           "cmd_value": -1}, "msg_type": "cmd", "src_role": "synergy"}
    writer.write(await _wss_client_frame(0x1, json.dumps(req).encode()))
    writer.write(await _wss_client_frame(0x9, b"ping"))
    await writer.drain()
    reply = await asyncio.wait_for(reader.readexactly(2), 3)
    import struct as _struct
    n = reply[1] & 0x7F
    if n == 126:
        n = _struct.unpack(">H", await reader.readexactly(2))[0]
    payload = await reader.readexactly(n)
    obj = json.loads(payload.decode())
    check(obj.get("msg_body", {}).get("cmd_type") == "rspksc"
          and len(obj["msg_body"].get("cmd_body", "")) == 32,
          "reqksc -> rspksc (cmd_body 32 zéros)", payload[:80].decode("utf-8", "replace"))
    pong = await asyncio.wait_for(reader.readexactly(2), 3)
    if (pong[1] & 0x7F):
        await reader.readexactly(pong[1] & 0x7F)
    check((pong[0] & 0x0F) == 0xA, "ping -> pong")
    info = {"category": "synergy", "msg_body": {"info_body": "", "info_type": "start_mirror",
            "info_value": 0}, "msg_type": "info", "src_role": "synergy"}
    writer.write(await _wss_client_frame(0x1, json.dumps(info).encode()))
    await writer.drain()
    ok_hit = await wait_for(lambda: bool(hits), 2)
    check(ok_hit, "info start_mirror -> on_start_mirror()")
    check(any("start_mirror" in line for line in logs), "start_mirror journalisé")
    check(any(entry.get("info_type") == "start_mirror" for entry in infos),
          "info start_mirror routé vers on_info", str(infos[-1:]))
    big = {"category": "synergy", "msg_body": {"info_body": "x" * 5000,
           "info_type": "wallpaper", "info_value": 0}, "msg_type": "info"}
    check(len(synergy.summarize(big)) < 200, "summarize tronque les gros corps (wallpaper)")

    # ------------------------------------------------ API sortante canal B
    section("canal B SynergyCmd : API sortante (start_mirror, file_transfer, key_events, …)")
    sent = srv.send_start_mirror()
    check(sent == 1, "send_start_mirror -> 1 client WS", str(sent))
    opcode, payload = await _wss_server_frame(reader)
    start_obj = json.loads(payload.decode())
    start_body = start_obj.get("msg_body") or {}
    check(opcode == 1 and start_obj.get("category") == "synergy"
          and start_obj.get("msg_type") == "cmd"
          and start_obj.get("src_role") == "synergy"
          and isinstance(start_obj.get("timestamp"), int)
          and start_obj.get("signature") == 268435455
          and isinstance(start_obj.get("noncestr"), int),
          "enveloppe SynergyMessage cmd (category/src_role/timestamp ms/signature)",
          payload[:100].decode("utf-8", "replace"))
    check(start_body.get("cmd_type") == "start_mirror"
          and start_body.get("cmd_body") == ""
          and start_body.get("cmd_value") == -1,
          "start_mirror : SynergyCmd{cmd_type:'start_mirror', cmd_body:'', cmd_value:-1}",
          json.dumps(start_body))

    ft_body = synergy.file_transfer_body(
        1001, file_type="image", x=100, y=200, cast_width=1272, cast_height=2772,
        files=[synergy.transfer_file_info("cat.jpg", 4321, "deadbeef",
                                          "content://media/1", "aGk=")])
    check(set(ft_body) == {"cmd", "fileType", "fileNum", "leftnum", "point_x",
                           "point_y", "castwidth", "castheight", "fileServerIp",
                           "fileServerPort", "sessionCode", "reason", "files"}
          and ft_body["files"][0]["fileSize"] == 4321
          and ft_body["files"][0]["file_md5"] == "deadbeef"
          and ft_body["files"][0]["img_base64"] == "aGk=",
          "FileTransferCmdBody : clés @SerializedName exactes (point_x, castwidth, fileSize, file_md5…)",
          json.dumps(ft_body))
    extra = Mock()
    extra.is_closing.return_value = False
    extra_id = srv._register_client(("127.0.0.1", 1), "second", extra)
    check(srv.send_file_transfer(ft_body) == 0 and not extra.write.called,
          "file_transfer : aucune diffusion à plusieurs clients")
    srv._unregister_client(extra_id)
    check(srv.send_file_transfer(ft_body) == 1, "send_file_transfer 1001 -> 1 client")
    opcode, payload = await _wss_server_frame(reader)
    ft_obj = json.loads(payload.decode())
    ft_msg = ft_obj.get("msg_body") or {}
    inner_text = ft_msg.get("cmd_body")
    check(ft_msg.get("cmd_type") == "file_transfer"
          and isinstance(inner_text, str)
          and json.loads(inner_text) == ft_body,
          "file_transfer 1001 : cmd_body = chaîne JSON du FileTransferCmdBody",
          str(inner_text)[:120])
    inner = json.loads(inner_text)
    check(inner.get("cmd") == 1001 and inner.get("point_x") == 100 and inner.get("point_y") == 200
          and inner.get("castwidth") == 1272 and inner.get("castheight") == 2772
          and inner.get("fileType") == "image" and inner.get("files")[0].get("fileName") == "cat.jpg",
          "file_transfer 1001 : cmd/fileType/point/cast/files", inner_text[:120])

    srv.send_key_events("KEYCODE_HOME", display_id=0)
    opcode, payload = await _wss_server_frame(reader)
    key_obj = json.loads(payload.decode())
    key_msg = key_obj.get("msg_body") or {}
    check(key_msg.get("cmd_type") == "key_events"
          and isinstance(key_msg.get("cmd_body"), str)
          and json.loads(key_msg["cmd_body"]) == {
              "displayid": 0, "keyname": "KEYCODE_HOME", "type": 0},
          "key_events : KeyEventCmdBody{type,keyname,displayid} en chaîne JSON",
          json.dumps(key_msg))

    call_expect = [
        ("accept_phone", srv.accept_phone, "synergy_accept_phone", "0"),
        ("end_phone", srv.end_phone, "synergy_end_phone", ""),
        ("ignore_phone", srv.ignore_phone, "synergy_ignore_phone", ""),
        ("respond_via_message", srv.respond_via_message,
         "synergy_respond_via_message", ""),
    ]
    ok_calls = True
    for name, method, expected_type, expected_body in call_expect:
        if method() != 1:
            ok_calls = False
        _, payload = await _wss_server_frame(reader)
        msg_body = (json.loads(payload.decode()).get("msg_body") or {})
        if not (msg_body.get("cmd_type") == expected_type
                and msg_body.get("cmd_body") == expected_body):
            ok_calls = False
            print(f"    {name}: {msg_body}", flush=True)
    check(ok_calls, "commandes d'appel : KEY_CMD_* direct (mCmdType, body non nul)",
          str([e[2] for e in call_expect]))

    for name, method, expected_type in (
            ("vdc_audio_enable", srv.send_vdc_audio_enable, "vdc_audio_enable"),
            ("vdc_audio_disable", srv.send_vdc_audio_disable, "vdc_audio_disable"),
            ("stop_mirror", srv.send_stop_mirror, "screen_status"),
            ("disconnect", srv.send_disconnect, "synergy_disconnect")):
        if method() != 1:
            check(False, f"{name} -> 1 client")
            continue
        _, payload = await _wss_server_frame(reader)
        msg_body = (json.loads(payload.decode()).get("msg_body") or {})
        check(msg_body.get("cmd_type") == expected_type,
              f"{name} : cmd_type {expected_type}", json.dumps(msg_body))
    srv.send_screen_status(2)
    _, payload = await _wss_server_frame(reader)
    check((json.loads(payload.decode()).get("msg_body") or {})
          == {"cmd_type": "screen_status", "cmd_body": 2, "cmd_value": -1},
          "screen_status(2) : cmd_body entier", payload.decode()[:100])
    srv.send_clipboard_status("1")
    _, payload = await _wss_server_frame(reader)
    check((json.loads(payload.decode()).get("msg_body") or {})
          .get("cmd_body") == "1"
          and (json.loads(payload.decode()).get("msg_body") or {})
          .get("cmd_type") == "clipboardstatus",
          "clipboardstatus : cmd_body chaîne", payload.decode()[:100])

    # ------------------------------------------------ API entrante canal B
    section("canal B SynergyCmd : routage entrant (start_mirror_result, file_transfer, key_events, infos)")
    result_cmd = {"category": "synergy", "msg_type": "cmd",
                  "msg_body": {"cmd_type": "start_mirror_result", "cmd_body": 1,
                               "cmd_value": -1}, "src_role": "synergy",
                  "timestamp": int(time.time() * 1000)}
    await _wss_send_json(writer, result_cmd)
    ok_res = await wait_for(lambda: any(
        c.get("cmd_type") == "start_mirror_result" for c in cmds), 2)
    hit = next((c for c in cmds if c.get("cmd_type") == "start_mirror_result"), {})
    check(ok_res and hit.get("cmd_body") == 1 and hit.get("cmd_value") == -1
          and bool(hit.get("peer")),
          "start_mirror_result routé vers on_cmd (body=1, peer)", json.dumps(hit))

    ft_reply = json.dumps(synergy.file_transfer_body(
        synergy.FT_SEND_FILE_PREVIEW_TO_PC_DONE, file_type="image",
        files=[synergy.transfer_file_info("a.jpg", 123, "abc", "content://a", "")]))
    await _wss_send_json(writer, {"category": "synergy", "msg_type": "cmd",
                                  "msg_body": {"cmd_type": "file_transfer",
                                               "cmd_body": ft_reply,
                                               "cmd_value": -1},
                                  "src_role": "synergy",
                                  "timestamp": int(time.time() * 1000)})
    ok_1002 = await wait_for(lambda: any(
        c.get("cmd_type") == "file_transfer" for c in cmds), 2)
    ft_hit = next((c for c in cmds if c.get("cmd_type") == "file_transfer"), {})
    ft_parsed = synergy.parse_inner_json(ft_hit.get("cmd_body"))
    check(ok_1002 and isinstance(ft_parsed, dict)
          and ft_parsed.get("cmd") == 1002 and ft_parsed.get("fileNum") == 1
          and ft_parsed.get("files")[0].get("fileName") == "a.jpg",
          "file_transfer 1002 routé (liste fichiers parsée)", str(ft_parsed)[:120])

    ft_1004 = json.dumps(synergy.file_transfer_body(
        synergy.FT_SEND_FILE_TO_PC, file_type="video",
        files=[synergy.transfer_file_info("clip.mp4", 999, "md5", "content://v", "")]))
    await _wss_send_json(writer, {"category": "synergy", "msg_type": "cmd",
                                  "msg_body": {"cmd_type": "file_transfer",
                                               "cmd_body": ft_1004,
                                               "cmd_value": -1},
                                  "src_role": "synergy",
                                  "timestamp": int(time.time() * 1000)})
    ok_1004 = await wait_for(lambda: any(
        isinstance(synergy.parse_inner_json(c.get("cmd_body")), dict)
        and synergy.parse_inner_json(c.get("cmd_body")).get("cmd") == 1004
        for c in cmds if c.get("cmd_type") == "file_transfer"), 2)
    check(ok_1004, "file_transfer 1004 (tél→PC) routé")

    await _wss_send_json(writer, {"category": "synergy", "msg_type": "cmd",
                                  "msg_body": {"cmd_type": "key_events",
                                               "cmd_body": json.dumps(
                                                   {"type": 0, "keyname": "KEYCODE_BACK",
                                                    "displayid": 0}),
                                               "cmd_value": -1},
                                  "src_role": "synergy",
                                  "timestamp": int(time.time() * 1000)})
    ok_key = await wait_for(lambda: any(
        c.get("cmd_type") == "key_events" for c in cmds), 2)
    key_hit = next((c for c in cmds if c.get("cmd_type") == "key_events"), {})
    key_inner = synergy.parse_inner_json(key_hit.get("cmd_body"))
    check(ok_key and isinstance(key_inner, dict)
          and key_inner.get("keyname") == "KEYCODE_BACK",
          "key_events entrant routé (KeyEventCmdBody parsé)", str(key_inner))

    info_reply = {"category": "synergy", "msg_type": "info",
                  "msg_body": {"info_type": "vdc_audio_enable_result",
                               "info_body": True, "info_value": 0},
                  "src_role": "synergy",
                  "timestamp": int(time.time() * 1000)}
    await _wss_send_json(writer, info_reply)
    ok_info = await wait_for(lambda: any(
        i.get("info_type") == "vdc_audio_enable_result" for i in infos), 2)
    info_hit = next((i for i in infos
                     if i.get("info_type") == "vdc_audio_enable_result"), {})
    check(ok_info and info_hit.get("info_body") is True,
          "info vdc_audio_enable_result routé vers on_info", json.dumps(info_hit))
    await _wss_send_json(writer, {
        "category": "synergy", "msg_type": "info",
        "msg_body": {"info_type": "vdc_audio_device_info",
                     "info_body": {"set_device_info": "pc", "isChange": "1",
                                   "current_device_info": "phone"},
                     "info_value": 0},
        "src_role": "synergy", "timestamp": int(time.time() * 1000)})
    ok_dev = await wait_for(lambda: any(
        i.get("info_type") == "vdc_audio_device_info" for i in infos), 2)
    check(ok_dev, "info vdc_audio_device_info routé")

    writer.close()
    ok_closed = await wait_for(lambda: srv.client_count == 0, 2)
    check(ok_closed and any(event == "closed" for event, _ in client_events),
          "déconnexion WS -> client retiré + on_client('closed')",
          str(client_events))
    await srv.stop()
    from engine import wfd
    argv = wfd.wfd_sink_argv({"DSP_ANNOUNCE_TARGETS": "192.168.42.10"})
    check(argv is not None and argv[1].endswith("heycast/wfd_sink.py")
          and "--host" in argv and argv[argv.index("--host") + 1] == "192.168.42.10"
          and argv[argv.index("--port") + 1] == "7236"
          and argv[argv.index("--transport") + 1] == "auto"
          and argv[argv.index("--connect-timeout") + 1] == "60",
          "wfd_sink_argv : start_mirror lance le sink WFD vers le tél (défauts)",
          str(argv))
    check("--embed-app" in argv and "--embed-title" not in argv,
          "wfd_sink_argv : miroir embarqué par défaut (--embed-app, titre par défaut "
          "côté sink)", str(argv))
    argv = wfd.wfd_sink_argv({"WFD_SINK_HOST": "10.0.0.5", "WFD_SINK_PORT": "7240",
                              "WFD_SINK_RENDER": "gl", "WFD_SINK_TRANSPORT": "udp",
                              "WFD_SINK_CONNECT_TIMEOUT": "5",
                              "DSP_ANNOUNCE_TARGETS": "192.168.42.10"})
    check(argv is not None and argv[argv.index("--host") + 1] == "10.0.0.5"
          and argv[argv.index("--port") + 1] == "7240"
          and argv[argv.index("--sink") + 1] == "gl"
          and argv[argv.index("--transport") + 1] == "udp"
          and argv[argv.index("--connect-timeout") + 1] == "5",
          "wfd_sink_argv : env WFD_SINK_* prioritaire", str(argv))
    check(wfd.wfd_sink_argv({}) is None
          and wfd.wfd_sink_argv({"WFD_SINK_ENABLE": "0",
                                 "DSP_ANNOUNCE_TARGETS": "192.168.42.10"}) is None,
          "wfd_sink_argv : rien si pas d'hôte ou WFD_SINK_ENABLE=0")
    argv = wfd.wfd_sink_argv({"DSP_ANNOUNCE_TARGETS": "192.168.42.10",
                              "WFD_SINK_EMBED": "0"})
    check(argv is not None and "--embed-app" not in argv
          and "--window-xid" not in argv and "--geometry" not in argv,
          "wfd_sink_argv : WFD_SINK_EMBED=0 -> fenêtre autonome", str(argv))
    argv = wfd.wfd_sink_argv({"DSP_ANNOUNCE_TARGETS": "192.168.42.10",
                              "WFD_SINK_EMBED_TITLE": "O+ Connect (dev)",
                              "WFD_SINK_WINDOW_XID": "0x2a00003",
                              "WFD_SINK_GEOMETRY": "800x600+10+20"})
    check(argv is not None
          and argv[argv.index("--embed-title") + 1] == "O+ Connect (dev)"
          and argv[argv.index("--window-xid") + 1] == "0x2a00003"
          and argv[argv.index("--geometry") + 1] == "800x600+10+20",
          "wfd_sink_argv : WFD_SINK_EMBED_TITLE / WINDOW_XID / GEOMETRY propagés",
          str(argv))

    # --------------- DspEngine : trigger cast-service -> start_mirror 17.x
    section("canal B via DspEngine : trigger /start_mirror (cast-service) -> start_mirror_result")
    trigger_file = os.environ.get("SYNERGY_TRIGGER_FILE", "")
    logs3: list[str] = []
    events3: list[tuple[str, dict]] = []
    engine3 = DspEngine(device_id=ENGINE_ID, device_name="DeepPurple",
                        device_type=6, local_ip="127.0.0.1",
                        identity_path=os.path.join(tmpdir, "oplus-cast-identity.json"),
                        log=logs3.append,
                        on_event=lambda e, b: events3.append((e, b)))
    await engine3.start()
    port3 = engine3.ports.get("wss")
    check(bool(port3), "DspEngine wss lié (certificat présent)", str(port3))
    if port3:
        with patch.object(engine3._filehttp, "register_download") as register:
            try:
                engine3.push_file_to_phone({"path": os.path.join(tmpdir, "offline")})
            except FileTransferError as exc:
                check("WSS" in str(exc) and not register.called,
                      "2001 sans client : refus avant inscription HTTP")
            else:
                check(False, "2001 sans client refusé")
        reader3, writer3, head3 = await _wss_connect(port3)
        check(b"101 Switching Protocols" in head3, "DspEngine : handshake WS 101")
        await _wss_send_json(writer3, {
            "category": "synergy", "msg_type": "cmd",
            "msg_body": {"cmd_type": "reqksc", "cmd_body": "",
                         "cmd_value": -1}, "src_role": "synergy",
            "timestamp": int(time.time() * 1000)})
        _, payload = await _wss_server_frame(reader3)
        check((json.loads(payload.decode()).get("msg_body") or {})
              .get("cmd_type") == "rspksc", "DspEngine : reqksc -> rspksc")
        check(engine3._wss.client_count == 1, "DspEngine : 1 client canal B")

        # cast-service dépose le trigger (même format que synergy_trigger.py)
        with open(trigger_file, "w", encoding="utf-8") as handle:
            json.dump({"event": "start_mirror", "source": "cast-service",
                       "ts": int(time.time() * 1000),
                       "params": {"deviceId": PHONE_ID,
                                  "phone_width": 1272,
                                  "phone_height": 2772}},
                      handle, separators=(",", ":"))
        _, payload = await _wss_server_frame(reader3, timeout=3.0)
        got = json.loads(payload.decode())
        got_body = got.get("msg_body") or {}
        check(got_body.get("cmd_type") == "start_mirror",
              "fichier trigger cast-service -> SynergyCmd start_mirror émis",
              json.dumps(got_body))
        check(not os.path.exists(trigger_file),
              "fichier trigger consommé (supprimé)")
        check(engine3.wss_start_mirror_sent == 1,
              "compteur wss_start_mirror_sent == 1")
        check(any(e == "synergy" and b.get("event") == "start_mirror_sent"
                  for e, b in events3),
              "événement socle synergy {event:start_mirror_sent}")

        # le faux téléphone répond start_mirror_result puis file_transfer/key_events/infos
        await _wss_send_json(writer3, {
            "category": "synergy", "msg_type": "cmd",
            "msg_body": {"cmd_type": "start_mirror_result", "cmd_body": 1,
                         "cmd_value": -1}, "src_role": "synergy",
            "timestamp": int(time.time() * 1000)})
        ok_ready = await wait_for(lambda: engine3.synergy_mirror_ready is True, 2)
        check(ok_ready and any(
            e == "synergy" and b.get("cmd_type") == "start_mirror_result"
            and b.get("ok") is True for e, b in events3),
            "start_mirror_result(1) -> synergy_mirror_ready + événement socle",
            str(events3[-2:]))

        ft_1004 = json.dumps(synergy.file_transfer_body(
            synergy.FT_SEND_FILE_TO_PC, file_type="image",
            files=[synergy.transfer_file_info("b.jpg", 10, "md5", "content://b", "")]))
        await _wss_send_json(writer3, {
            "category": "synergy", "msg_type": "cmd",
            "msg_body": {"cmd_type": "file_transfer", "cmd_body": ft_1004,
                         "cmd_value": -1}, "src_role": "synergy",
            "timestamp": int(time.time() * 1000)})
        ok_ft = await wait_for(lambda: any(
            e == "synergy" and b.get("file_cmd") == 1004 for e, b in events3), 2)
        ft_event = next((b for e, b in events3 if b.get("file_cmd") == 1004), {})
        check(ok_ft and (ft_event.get("file_transfer") or {}).get("files")
              [0].get("fileName") == "b.jpg",
              "DspEngine : file_transfer 1004 -> événement structuré (file_cmd, files)",
              str(ft_event.get("file_cmd")))

        await _wss_send_json(writer3, {
            "category": "synergy", "msg_type": "info",
            "msg_body": {"info_type": "vdc_audio_disable_result",
                         "info_body": True, "info_value": 0},
            "src_role": "synergy", "timestamp": int(time.time() * 1000)})
        ok_vdc = await wait_for(lambda: any(
            e == "synergy" and b.get("info_type") == "vdc_audio_disable_result"
            for e, b in events3), 2)
        check(ok_vdc, "DspEngine : info vdc_audio_disable_result -> événement socle")
        incallui_body = {
            "id": "call-1", "callerDisplayName": "Alice", "number": "10086",
            "callState": 4, "have_active_call": True,
            "photo": "aGk=", "slotId": 0,
        }
        await _wss_send_json(writer3, {
            "category": "synergy", "msg_type": "info",
            "msg_body": {"info_type": "incallui_info",
                         "info_body": incallui_body, "info_value": 0},
            "src_role": "synergy", "timestamp": int(time.time() * 1000)})
        ok_incall = await wait_for(lambda: any(
            e == "databus" and b.get("topic") == "Oplus_MacConnect"
            and json.loads(b.get("msg") or "{}").get("key") == "incallui_info"
            for e, b in events3), 2)
        incall_evt = next((b for e, b in events3
                           if e == "databus"
                           and b.get("topic") == "Oplus_MacConnect"
                           and json.loads(b.get("msg") or "{}").get("key") == "incallui_info"), {})
        incall_msg = json.loads(incall_evt.get("msg") or "{}")
        incall_val = json.loads(incall_msg.get("value") or "{}")
        check(ok_incall and isinstance(incall_msg.get("value"), str)
              and incall_val == incallui_body,
              "DspEngine : info canal B incallui_info → databus Oplus_MacConnect "
              "(DataBusMessage{\"key\":\"incallui_info\",\"value\":<JSON>})",
              repr(incall_evt)[:220])
        await _wss_send_json(writer3, {
            "category": "synergy", "msg_type": "cmd",
            "msg_body": {"cmd_type": "key_events",
                         "cmd_body": json.dumps({"type": 0, "keyname": "HOME",
                                                 "displayid": 0}),
                         "cmd_value": -1}, "src_role": "synergy",
            "timestamp": int(time.time() * 1000)})
        ok_ke = await wait_for(lambda: any(
            e == "synergy" and (b.get("key_event") or {}).get("keyname") == "HOME"
            for e, b in events3), 2)
        check(ok_ke, "DspEngine : key_events entrant -> événement structuré")

        # API wrappers DspEngine (émission réelle sur le WS)
        check(engine3.send_file_transfer(1001) == 1,
              "DspEngine.send_file_transfer(1001) -> 1 client")
        _, payload = await _wss_server_frame(reader3)
        msg = (json.loads(payload.decode()).get("msg_body") or {})
        check(msg.get("cmd_type") == "file_transfer"
              and json.loads(msg.get("cmd_body")).get("cmd") == 1001,
              "DspEngine.send_file_transfer : FileTransferCmdBody 1001 émis")
        check(engine3.send_vdc_audio_disable() == 1,
              "DspEngine.send_vdc_audio_disable -> 1 client")
        _, payload = await _wss_server_frame(reader3)
        check((json.loads(payload.decode()).get("msg_body") or {})
              .get("cmd_type") == "vdc_audio_disable",
              "DspEngine : cmd vdc_audio_disable émis")
        check(list(engine3.synergy_events) and engine3.synergy_last_cmd is not None,
              "DspEngine : journal synergy_events / synergy_last_cmd alimenté")

        # ------------- T33 : FileTransferService raccordé au canal B
        section("canal B via DspEngine : FileTransferService (1001 -> 1002, 2001, événements)")
        check(any(f.get("fileName") == "b.jpg"
                  for f in engine3.filetransfer.incoming_files)
              and any(e == "filetransfer" and b.get("direction") == "in"
                      and b.get("cmd") == 1004
                      and (b.get("files") or [{}])[0].get("fileName") == "b.jpg"
                      for e, b in events3),
              "1004 entrant routé vers FileTransferService + événement filetransfer",
              str(engine3.filetransfer.incoming_files))

        list_task = asyncio.ensure_future(engine3.request_file_list(
            x=100, y=200, cast_width=1272, cast_height=2772, file_type="image",
            timeout=3.0))
        _, payload = await _wss_server_frame(reader3)
        req_msg = (json.loads(payload.decode()).get("msg_body") or {})
        req_inner = json.loads(req_msg.get("cmd_body") or "{}")
        check(req_msg.get("cmd_type") == "file_transfer"
              and req_inner.get("cmd") == 1001
              and req_inner.get("point_x") == 100 and req_inner.get("point_y") == 200
              and req_inner.get("castwidth") == 1272
              and req_inner.get("castheight") == 2772
              and req_inner.get("fileType") == "image",
              "request_file_list -> SynergyCmd file_transfer 1001 (point/cast/type)",
              str(req_inner)[:120])
        await _wss_send_json(writer3, {
            "category": "synergy", "msg_type": "cmd",
            "msg_body": {"cmd_type": "file_transfer",
                         "cmd_body": json.dumps(synergy.file_transfer_body(
                             synergy.FT_SEND_FILE_PREVIEW_TO_PC_DONE,
                             file_type="image", x=100, y=200,
                             cast_width=1272, cast_height=2772,
                             files=[synergy.transfer_file_info(
                                 "cat.jpg", 4321, "deadbeef",
                                 "content://cat", "aGk=")])),
                         "cmd_value": -1},
            "src_role": "synergy", "timestamp": int(time.time() * 1000)})
        listed = await asyncio.wait_for(list_task, 3)
        check(listed.get("cmd") == 1002
              and listed.get("fileType") == "image"
              and [f.get("fileName") for f in listed.get("files") or []]
              == ["cat.jpg"]
              and engine3.filetransfer.files == listed.get("files")
              and engine3.filetransfer.last_list is not None,
              "réponse 1002 traitée : future résolu + files/last_list à jour",
              str(listed)[:120])
        check(any(e == "filetransfer" and b.get("direction") == "out"
                  and b.get("cmd") == 1001 for e, b in events3)
              and any(e == "filetransfer" and b.get("direction") == "in"
                      and b.get("cmd") == 1002
                      and (b.get("files") or [{}])[0].get("fileName") == "cat.jpg"
                      for e, b in events3),
              "événements on_event('filetransfer') émis (out 1001 + in 1002)",
              str([(e, b.get("direction"), b.get("cmd"))
                   for e, b in events3[-4:]]))

        push_body = engine3.send_file_to_phone(
            [synergy.transfer_file_info("dog.mp4", 2048, "cafe",
                                        "file:///tmp/dog.mp4")],
            file_server_ip="127.0.0.1", file_server_port=7236,
            file_type="video", session_code="push-1")
        _, payload = await _wss_server_frame(reader3)
        push_msg = (json.loads(payload.decode()).get("msg_body") or {})
        push_inner = json.loads(push_msg.get("cmd_body") or "{}")
        check(push_msg.get("cmd_type") == "file_transfer"
              and push_inner.get("cmd") == 2001
              and push_inner.get("fileServerIp") == "127.0.0.1"
              and push_inner.get("fileServerPort") == 7236
              and push_inner.get("sessionCode") == "push-1"
              and push_inner.get("files", [{}])[0].get("fileName") == "dog.mp4"
              and engine3.filetransfer.outgoing_pushes[-1] is push_body,
              "send_file_to_phone -> 2001 (fileServerIp/Port, files[0], sessionCode)",
              str(push_inner)[:140])
        await _wss_send_json(writer3, {
            "category": "synergy", "msg_type": "cmd",
            "msg_body": {"cmd_type": "file_transfer",
                         "cmd_body": json.dumps(synergy.file_transfer_body(
                             synergy.FT_SEND_FILE_TO_PHONE_DONE,
                             session_code="push-1")),
                         "cmd_value": -1},
            "src_role": "synergy", "timestamp": int(time.time() * 1000)})
        ok_done = await wait_for(lambda: any(
            p.get("sessionCode") == "push-1" and p.get("status") == "done"
            for p in engine3.filetransfer.outgoing_pushes), 2)
        check(ok_done, "2003 entrant -> push marqué done")

        pushed = engine3.push_file_to_phone(
            synergy.transfer_file_info("note.txt", 12, "aa",
                                       "file:///tmp/note.txt"),
            file_server_ip="127.0.0.1", file_server_port=7237,
            session_code="push-2")
        _, payload = await _wss_server_frame(reader3)
        push2_inner = json.loads((json.loads(payload.decode()).get("msg_body")
                                  or {}).get("cmd_body") or "{}")
        check(push2_inner.get("cmd") == 2001
              and push2_inner.get("files", [{}])[0].get("fileName") == "note.txt"
              and pushed.get("cmd") == 2001,
              "push_file_to_phone -> 2001 (fichier unique)", str(push2_inner)[:100])
        await _wss_send_json(writer3, {
            "category": "synergy", "msg_type": "cmd",
            "msg_body": {"cmd_type": "file_transfer",
                         "cmd_body": json.dumps(synergy.file_transfer_body(
                             synergy.FT_SEND_FILE_TO_PHONE_CANCEL,
                             session_code="push-2")),
                         "cmd_value": -1},
            "src_role": "synergy", "timestamp": int(time.time() * 1000)})
        ok_cancel = await wait_for(lambda: any(
            p.get("sessionCode") == "push-2" and p.get("status") == "cancelled"
            for p in engine3.filetransfer.outgoing_pushes), 2)
        check(ok_cancel, "2002 entrant -> push marqué cancelled")

        sent_cancel = engine3.send_file_to_phone_cancel(
            session_code="push-2", reason="stop")
        _, payload = await _wss_server_frame(reader3)
        cancel_msg = (json.loads(payload.decode()).get("msg_body") or {})
        cancel_inner = json.loads(cancel_msg.get("cmd_body") or "{}")
        check(cancel_msg.get("cmd_type") == "file_transfer"
              and cancel_inner.get("cmd") == 2002
              and cancel_inner.get("sessionCode") == "push-2"
              and cancel_inner.get("reason") == "stop"
              and sent_cancel.get("cmd") == 2002,
              "send_file_to_phone_cancel -> 2002", str(cancel_inner)[:120])
        done_body = engine3.send_file_to_pc_done(session_code="pc-1", reason="ok")
        _, payload = await _wss_server_frame(reader3)
        done_inner = json.loads((json.loads(payload.decode()).get("msg_body")
                                 or {}).get("cmd_body") or "{}")
        check(done_inner.get("cmd") == 1006 and done_body.get("cmd") == 1006,
              "send_file_to_pc_done -> 1006", str(done_inner)[:120])

        fail_task = asyncio.ensure_future(engine3.request_file_list(
            x=1, y=2, timeout=3.0))
        _, payload = await _wss_server_frame(reader3)
        fail_inner = json.loads((json.loads(payload.decode()).get("msg_body")
                                 or {}).get("cmd_body") or "{}")
        check(fail_inner.get("cmd") == 1001 and fail_inner.get("point_x") == 1,
              "request_file_list (2e) -> 1001 émis", str(fail_inner)[:80])
        await _wss_send_json(writer3, {
            "category": "synergy", "msg_type": "cmd",
            "msg_body": {"cmd_type": "file_transfer",
                         "cmd_body": json.dumps(synergy.file_transfer_body(
                             synergy.FT_SEND_FILE_PREVIEW_TO_PC_FAIL,
                             reason="denied")),
                         "cmd_value": -1},
            "src_role": "synergy", "timestamp": int(time.time() * 1000)})
        fail_text = ""
        try:
            await asyncio.wait_for(fail_task, 3)
        except FileTransferError as exc:
            fail_text = str(exc)
        check("denied" in fail_text
              and engine3.filetransfer.last_failed is not None
              and any(e == "filetransfer" and b.get("direction") == "in"
                      and b.get("cmd") == 1003 for e, b in events3),
              "réponse 1003 -> FileTransferError + last_failed/événement",
              fail_text)

        # ------------- T39 : serveur HTTP de fichiers (download/upload/2002)
        section("T39 : serveur HTTP de fichiers via DspEngine (2001/1004/1006/2002)")
        fh_port = engine3.ports.get("file_http")
        check(bool(fh_port) and fh_port == engine3._filehttp.port
              and engine3.file_http_endpoint() == ("127.0.0.1", fh_port)
              and engine3.filetransfer.file_http is engine3._filehttp
              and any(f.get("uploadUrl") and f.get("fileName") == "b.jpg"
                      for f in engine3.filetransfer.incoming_files),
              "DspEngine.start : serveur HTTP lié (ports/file_http, endpoint) "
              "+ 1004 précédent avec uploadUrl", str(fh_port))

        push_bytes = bytes((i * 13 + 5) & 0xFF for i in range(12345))
        push_md5 = hashlib.md5(push_bytes).hexdigest()
        push_path = os.path.join(tmpdir, "a_push.bin")
        with open(push_path, "wb") as handle:
            handle.write(push_bytes)
        engine3.push_file_to_phone({"path": push_path},
                                   session_code="http-push")
        _, payload = await _wss_server_frame(reader3)
        http_msg = (json.loads(payload.decode()).get("msg_body") or {})
        http_inner = json.loads(http_msg.get("cmd_body") or "{}")
        http_file = (http_inner.get("files") or [{}])[0]
        check(http_msg.get("cmd_type") == "file_transfer"
              and http_inner.get("cmd") == 2001
              and http_inner.get("fileServerIp") == "127.0.0.1"
              and http_inner.get("fileServerPort") == fh_port
              and http_file.get("fileName") == "a_push.bin"
              and http_file.get("fileSize") == len(push_bytes)
              and http_file.get("file_md5") == push_md5
              and http_file.get("fileUri", "").startswith(
                  f"http://127.0.0.1:{fh_port}/file/")
              and "path" not in http_file,
              "push_file_to_phone(path) : 2001 avec IP/port HTTP réels + fileUri HTTP",
              str(http_file)[:160])
        http_path = urllib.parse.urlsplit(http_file["fileUri"]).path
        got_status, got_head, got_body = await _http_raw(
            fh_port, "GET", http_path)
        check(got_status == 200 and got_body == push_bytes
              and got_head.get("x-file-md5") == push_md5
              and got_head.get("accept-ranges") == "bytes",
              "faux client HTTP : GET fileUri -> fichier complet")
        rng_status, rng_head, rng_body = await _http_raw(
            fh_port, "GET", http_path, headers={"Range": "bytes=100-199"})
        check(rng_status == 206 and rng_body == push_bytes[100:200]
              and rng_head.get("content-range") ==
              f"bytes 100-199/{len(push_bytes)}",
              "faux client HTTP : Range -> 206 partiel")
        check(any(e == "filehttp" and b.get("event") == "download"
                  and b.get("state") == "done"
                  and b.get("name") == "a_push.bin" for e, b in events3),
              "événement on_event('filehttp', download) émis")

        deliveries = [b for e, b in events3 if e == "filetransfer"
                      and b.get("direction") == "http"]
        check(len(deliveries) == 1 and deliveries[0]["cmd_name"] == "HTTP_DOWNLOAD_DONE"
              and deliveries[0]["body"]["sessionCode"] == "http-push"
              and deliveries[0]["body"]["fileUri"] == http_file["fileUri"],
              "GET complet seul : événement filetransfer corrélé à la session")

        up_bytes = b"hello t39 upload\n" * 500
        up_md5 = hashlib.md5(up_bytes).hexdigest()
        ft_1004_up = json.dumps(synergy.file_transfer_body(
            synergy.FT_SEND_FILE_TO_PC, file_type="image",
            session_code="up-9",
            files=[synergy.transfer_file_info(
                "up9.bin", len(up_bytes), up_md5, "content://up9", "")]))
        await _wss_send_json(writer3, {
            "category": "synergy", "msg_type": "cmd",
            "msg_body": {"cmd_type": "file_transfer", "cmd_body": ft_1004_up,
                         "cmd_value": -1}, "src_role": "synergy",
            "timestamp": int(time.time() * 1000)})
        ok_slot = await wait_for(lambda: any(
            f.get("fileName") == "up9.bin" and f.get("sessionCode") == "up-9"
            and f.get("uploadUrl") for f in engine3.filetransfer.incoming_files), 2)
        entry9 = next((f for f in reversed(engine3.filetransfer.incoming_files)
                       if f.get("fileName") == "up9.bin"), {})
        check(ok_slot and entry9.get("uploadUrl", "").startswith(
                  f"http://127.0.0.1:{fh_port}/upload/")
              and entry9.get("received") is False,
              "1004 (up-9) : uploadId/uploadUrl réservés dans incoming_files",
              str(entry9.get("uploadUrl")))
        up_status, up_head, up_body = await _http_raw(
            fh_port, "POST", urllib.parse.urlsplit(entry9["uploadUrl"]).path,
            body=up_bytes)
        up_reply = json.loads(up_body)
        _, payload = await _wss_server_frame(reader3)
        done_inner = json.loads((json.loads(payload.decode()).get("msg_body")
                                 or {}).get("cmd_body") or "{}")
        saved_list = [f for f in engine3.filetransfer.incoming_files
                      if f.get("fileName") == "up9.bin"]
        check(up_status == 200 and up_reply.get("status") == "ok"
              and up_reply.get("md5") == up_md5
              and up_reply.get("savedPath", "").startswith(
                  engine3._filehttp.recv_dir)
              and open(up_reply["savedPath"], "rb").read() == up_bytes,
              "faux client HTTP : POST uploadUrl -> 200, fichier écrit + MD5")
        check(done_inner.get("cmd") == 1006
              and done_inner.get("sessionCode") == "up-9",
              "upload terminé -> 1006 SEND_FILE_TO_PC_DONE émis sur le canal B",
              str(done_inner)[:120])
        check(saved_list and saved_list[-1].get("received") is True
              and saved_list[-1].get("status") == "done"
              and saved_list[-1].get("savedPath") == up_reply.get("savedPath")
              and any(e == "filehttp" and b.get("event") == "upload"
                      and b.get("state") == "done"
                      and b.get("uploadId") == entry9.get("uploadId")
                      for e, b in events3),
              "incoming_files à jour (received/savedPath) + événement filehttp upload")

        bad_bytes = b"mauvais md5"
        ft_1004_bad = json.dumps(synergy.file_transfer_body(
            synergy.FT_SEND_FILE_TO_PC, file_type="image",
            session_code="up-bad",
            files=[synergy.transfer_file_info(
                "bad.bin", len(bad_bytes), "deadbeef" * 4,
                "content://bad", "")]))
        await _wss_send_json(writer3, {
            "category": "synergy", "msg_type": "cmd",
            "msg_body": {"cmd_type": "file_transfer", "cmd_body": ft_1004_bad,
                         "cmd_value": -1}, "src_role": "synergy",
            "timestamp": int(time.time() * 1000)})
        await wait_for(lambda: any(
            f.get("fileName") == "bad.bin" and f.get("uploadUrl")
            for f in engine3.filetransfer.incoming_files), 2)
        entry_bad = next(f for f in reversed(engine3.filetransfer.incoming_files)
                         if f.get("fileName") == "bad.bin")
        bad_status, _, bad_body = await _http_raw(
            fh_port, "POST", urllib.parse.urlsplit(entry_bad["uploadUrl"]).path,
            body=bad_bytes)
        _, payload = await _wss_server_frame(reader3)
        cancel_inner = json.loads((json.loads(payload.decode()).get("msg_body")
                                   or {}).get("cmd_body") or "{}")
        bad_saved = os.path.join(engine3._filehttp.recv_dir, "bad.bin")
        check(bad_status == 400 and "MD5" in json.loads(bad_body)["error"]
              and not os.path.exists(bad_saved)
              and entry_bad.get("received") is False
              and entry_bad.get("status") == "failed",
              "upload MD5 faux : 400, aucun fichier, incoming_files failed")
        check(cancel_inner.get("cmd") == 1005
              and cancel_inner.get("sessionCode") == "up-bad",
              "upload échoué -> 1005 SEND_FILE_TO_PC_CANCEL émis",
              str(cancel_inner)[:120])

        engine3.push_file_to_phone({"path": push_path},
                                   session_code="http-cut")
        _, payload = await _wss_server_frame(reader3)
        cut_inner = json.loads((json.loads(payload.decode()).get("msg_body")
                                or {}).get("cmd_body") or "{}")
        cut_url = (cut_inner.get("files") or [{}])[0].get("fileUri", "")
        cut_token = urllib.parse.urlsplit(cut_url).path.split("/")[2]             if cut_url else ""
        engine3.send_file_to_phone_cancel(session_code="http-cut",
                                          reason="stop")
        _, payload = await _wss_server_frame(reader3)
        c2002 = json.loads((json.loads(payload.decode()).get("msg_body")
                            or {}).get("cmd_body") or "{}")
        cut_status, _, _ = await _http_raw(
            fh_port, "GET", urllib.parse.urlsplit(cut_url).path)
        check(c2002.get("cmd") == 2002
              and c2002.get("sessionCode") == "http-cut"
              and cut_token
              and engine3._filehttp.downloads[cut_token]["state"] == "cancelled"
              and cut_status == 410,
              "2002 émis : download HTTP de la session annulé (GET -> 410)",
              f"token={cut_token} status={cut_status}")

        # /start_mirror initié PC : SynergyCmd + cast_sequence (rsp_odmf_key)
        class _StubSession:
            closed = False
            qcqs = b"\x01" * 16
            peer_id = PHONE_ID
            device_id = PHONE_ID

        stub = _StubSession()
        engine3._epi.sessions.add(stub)
        triggered: list[tuple[object, str]] = []
        orig_trigger = engine3._trigger_cast
        engine3._trigger_cast = lambda session, why: triggered.append(
            (session, why))
        with open(trigger_file, "w", encoding="utf-8") as handle:
            json.dump({"event": "start_mirror", "source": "cast-service",
                       "params": {"deviceId": PHONE_ID}}, handle)
        _, payload = await _wss_server_frame(reader3, timeout=3.0)
        check((json.loads(payload.decode()).get("msg_body") or {})
              .get("cmd_type") == "start_mirror",
              "2e start_mirror canal B émis")
        ok_cast = await wait_for(lambda: bool(triggered), 2)
        engine3._trigger_cast = orig_trigger
        engine3._epi.sessions.discard(stub)
        check(ok_cast and triggered[0][0] is stub
              and "start_mirror" in triggered[0][1],
              "trigger cast-service -> cast_sequence (rsp_odmf_key) déclenché",
              str(triggered))
        check(engine3.wss_start_mirror_sent == 2,
              "compteur wss_start_mirror_sent == 2")

        writer3.close()
        await wait_for(lambda: engine3._wss.client_count == 0, 2)
        with open(trigger_file, "w", encoding="utf-8") as handle:
            json.dump({"event": "start_mirror", "params": {}}, handle)
        await wait_for(lambda: any(
            "aucun téléphone connecté" in line for line in logs3), 2)
        check(engine3.wss_start_mirror_sent == 2,
              "sans client WS : trigger ne relance pas l'envoi (journal explicite)")
    await engine3.stop()
    try:
        os.unlink(trigger_file)
    except OSError:
        pass


def test_desktop_mirror() -> None:
    engine = object.__new__(DspEngine)
    engine.connect_auth = True
    engine._trigger_cast = Mock()
    engine._on_cast_stop = Mock()
    engine._wss = Mock()
    session = Mock(closed=False, qcqs=True, dbs_synced=True, peer_ip="192.0.2.1",
                   device_id="PHONE", peer_id="PHONE", connect_data={"desktop_session": "current"})
    session.cast.cast_active = False
    session.cast.cast_task = None
    engine._epi = Mock(sessions=[session])
    engine._wss.client_count = 1
    engine._wss.single_peer_ip = session.peer_ip
    assert engine.desktop_files_ready("PHONE", session.peer_ip)
    assert not engine.desktop_files_ready("OTHER", session.peer_ip)
    assert not engine.desktop_files_ready("PHONE", "192.0.2.2")
    with patch.object(engine._wss, "client_count", 2):
        assert not engine.desktop_files_ready("PHONE", session.peer_ip)
    params = dict(deviceId="PHONE", desktop_session="current", desktop_owner="mine",
                  remote_device_ip="192.0.2.1")
    with patch.dict(os.environ, DSP_PC_START_MIRROR="1"):
        for key in ("deviceId", "desktop_session", "remote_device_ip"):
            assert not engine._desktop_mirror("start_mirror", {**params, key: "other"})
        engine._epi.sessions.append(Mock(closed=False))
        assert not engine.desktop_files_ready("PHONE", session.peer_ip)
        assert not engine._desktop_mirror("start_mirror", params)
        engine._epi.sessions.pop()
        for attr in ("qcqs", "dbs_synced"):
            with patch.object(session, attr, False):
                assert not engine._desktop_mirror("start_mirror", params)
        with patch.object(engine, "connect_auth", False):
            assert not engine._desktop_mirror("start_mirror", params)
        with patch.object(session.cast, "cast_active", True):
            assert not engine._desktop_mirror("start_mirror", params)
        with tempfile.TemporaryDirectory() as folder:
            engine._synergy_trigger_file = os.path.join(folder, "trigger")
            with open(engine._synergy_trigger_file + ".desktop", "w", encoding="utf-8") as handle:
                json.dump({"event": "start_mirror", "params": params}, handle)
            assert engine._consume_synergy_trigger() is None
            request = engine._consume_synergy_trigger(desktop=True)
            assert engine._desktop_mirror(request["event"], request["params"])
            assert engine._consume_synergy_trigger(desktop=True) is None
        engine._trigger_cast.assert_called_once_with(session, "start_mirror bureau")
        assert not engine._desktop_mirror("stop_mirror", {**params, "desktop_owner": "other"})
        assert engine._desktop_mirror("stop_mirror", params)
        engine._on_cast_stop.assert_called_once_with(params)
        engine._wss.send_start_mirror.assert_not_called()


async def run() -> int:
    test_desktop_mirror()
    tmpdir = tempfile.mkdtemp(prefix="dsp-engine-selftest-")
    setup_env(tmpdir)
    identity_path = os.path.join(tmpdir, "oplus-cast-identity.json")
    identity = write_identity(identity_path)

    logs: list[str] = []
    events: list[tuple[str, dict]] = []
    engine = DspEngine(device_id=ENGINE_ID, device_name="DeepPurple",
                       device_type=6, local_ip="127.0.0.1",
                       identity_path=identity_path,
                       log=logs.append, on_event=lambda e, b: events.append((e, b)))

    section("config sans réseau (CAST_EXTRA, odmf_auth_info, audio)")
    extras = cast_mod.dbs_extra_msgs()
    check(extras == [("resolution", {"resolution_value": 12722772}),
                     ("screen_record_authorize", {"allow_value": 0})],
          "CAST_EXTRA par défaut : screen_record_authorize=0", str(extras))
    try:
        cast_mod.cast_params("127.0.0.1", os.path.join(tmpdir, "absent.json"))
        check(False, "identité ODMF absente refusée")
    except CastConfigError as exc:
        check("identité ODMF introuvable" in str(exc),
              "identité ODMF absente refusée", str(exc)[:70])
    os.environ["ODMF_AUTH"] = "  "
    try:
        cast_mod.odmf_auth_info_text(identity_path)
        check(False, "ODMF_AUTH vide refusé")
    except CastConfigError:
        check(True, "ODMF_AUTH vide refusé")
    os.environ.pop("ODMF_AUTH")
    os.environ["OCONNECT_AUDIO_OUTPUT"] = "7"
    try:
        cast_mod.audio_output_path()
        check(False, "audio_output_path hors [0,2] refusé")
    except CastConfigError:
        check(True, "audio_output_path hors [0,2] refusé")
    os.environ.pop("OCONNECT_AUDIO_OUTPUT")

    section("garde de conflit : refus sans continue_conflict_cast")
    class _StubSession:
        def __init__(self):
            self.cast = cast_mod.CastState()
            self.sent: list = []

        def send_dbs(self, topic, payload, **kw):
            self.sent.append((topic, payload, kw))
            return 1

    stub = _StubSession()
    stub.cast.phone["has_conflict"] = True
    os.environ["CAST_CONFLICT_WAIT"] = "0.1"
    gate_ok = await cast_mod.conflict_gate(stub, log=lambda _t: None)
    check(gate_ok is False
          and stub.cast.last_error == "has_conflict sans continue_conflict_cast"
          and len(stub.sent) == 1,
          "has_conflict sans continue_conflict_cast : rsp_odmf_key non publié")
    os.environ["CAST_CONFLICT_WAIT"] = "1.0"

    stub2 = _StubSession()
    stub2.peer_id = PHONE_ID.lower()
    ok_bad = await cast_mod.cast_sequence(
        stub2, local_ip="127.0.0.1",
        identity_path=os.path.join(tmpdir, "absent.json"),
        log=lambda _t: None, why="test")
    check(ok_bad is False and "introuvable" in (stub2.cast.last_error or "")
          and not stub2.sent,
          "identité ODMF absente : cast_sequence abandonne sans rien publier")

    # cast-service publie son identité juste après avoir lié 7236 : `phone_start_mirror`
    # peut arriver avant. `CAST_IDENTITY_WAIT` laisse le temps au fichier d'apparaître.
    stub3 = _StubSession()
    stub3.peer_id = PHONE_ID.lower()
    os.environ["CAST_IDENTITY_WAIT"] = "2.0"
    os.environ["CAST_SYNC"] = "0"
    os.environ["CAST_EXTRA"] = "0"
    os.environ["CAST_PC_CONTROL"] = "0"
    late_path = os.path.join(tmpdir, "late-identity.json")

    async def _publish_late() -> None:
        await asyncio.sleep(0.15)
        write_identity(late_path)

    late_task = asyncio.ensure_future(_publish_late())
    late_logs: list[str] = []
    ok_late = await cast_mod.cast_sequence(
        stub3, local_ip="127.0.0.1", identity_path=late_path,
        log=late_logs.append, why="test-late")
    late_task.cancel()
    check(ok_late and stub3.cast.cast_sent and len(stub3.sent) == 1
          and any("pas encore publiée" in line for line in late_logs),
          "identité publiée pendant CAST_IDENTITY_WAIT : rsp_odmf_key part",
          f"{len(stub3.sent)} envoi(s)")
    os.environ["CAST_IDENTITY_WAIT"] = "0"
    for name in ("CAST_SYNC", "CAST_EXTRA", "CAST_PC_CONTROL"):
        os.environ.pop(name, None)

    await engine.start()
    section("démarrage et appareil local")
    check(engine.ports["sdp"] and engine.ports["scp"]
          and len(engine.ports["epi"]) == 1 and engine.ports["epi"][0],
          "serveurs SDP/SCP/EPI liés", str(engine.ports))
    local = engine.local_device()
    check(local["deviceId"] == ENGINE_ID and local["deviceName"] == "DeepPurple"
          and local["deviceType"] == 6 and local["ip"] == "127.0.0.1"
          and isinstance(local.get("abilityInfo"), dict),
          "local_device : deviceId/deviceName/deviceType/ip/abilityInfo")

    phone = FakePhone()

    # ------------------------------------------------------------------- SDP
    section("SDP : 17.x réactif QUERY/accept -> ANNOUNCE")
    reader, writer = await asyncio.open_connection("127.0.0.1", engine.ports["sdp"])
    writer.write(b'QUERY * HTTP/1.1\r\nMAN: "sdp/1"\r\n\r\n')
    await writer.drain()
    data = await asyncio.wait_for(reader.read(8192), 3)
    writer.close()
    announce = data.decode("utf-8", "replace")
    check(announce.startswith("ANNOUNCE * HTTP/1.1"), "ANNOUNCE en tête")
    check(f"PDID: {ENGINE_ID}" in announce and "DT: 6" in announce
          and "DN: DeepPurple" in announce and "VIRTUAL_IP: 127.0.0.1" in announce,
          "ANNOUNCE : PDID/DT/DN/VIRTUAL_IP")
    check(f"CSP: {engine.ports['scp']}" in announce
          and f"DSP: {engine.ports['sdp']}" in announce,
          "ANNOUNCE : CSP = port SCP réel, DSP = port SDP réel")
    reader17, writer17 = await asyncio.open_connection(
        "127.0.0.1", engine.ports["sdp"])
    data17 = await asyncio.wait_for(reader17.read(8192), 3)
    writer17.close()
    text17 = data17.decode("utf-8", "replace")
    check(text17.startswith("ANNOUNCE * HTTP/1.1")
          and f"PDID: {ENGINE_ID}" in text17 and "DT: 6" in text17,
          "SDP TCP 17.x : ANNOUNCE immédiat sans QUERY (AndroidTcpProbeClient)")

    # SDP sur UDP (docs/REVERSE-LAN-16.md §1.2/§1.6, docs/SDP-17.md) : le téléphone
    # émet ses QUERY en multicast 239.255.255.250:10150 depuis :10151 -> réponse
    # unicast vers l'IP source, port DSP/source, jamais vers l'adverteur :10150.
    udp_port = engine._sdp.udp_port
    check(bool(udp_port), "SDP UDP lié (multicast 239.255.255.250)")
    if udp_port:
        def _udp_query() -> bytes:
            usock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            usock.settimeout(3)
            usock.sendto(
                b'QUERY * HTTP/1.1\r\nMAN: "sdp/1"\r\nNS: scp.device\r\n\r\n',
                ("127.0.0.1", udp_port))
            try:
                return usock.recvfrom(4096)[0]
            except socket.timeout:
                return b""
            finally:
                usock.close()
        # client bloquant hors boucle asyncio (sinon le serveur UDP ne peut pas répondre)
        udp_data = await asyncio.to_thread(_udp_query)
        udp_text = udp_data.decode("utf-8", "replace")
        check(udp_text.startswith("ANNOUNCE * HTTP/1.1")
              and f"PDID: {ENGINE_ID}" in udp_text and "DT: 6" in udp_text,
              "SDP UDP : QUERY -> ANNOUNCE (PDID/DT)")
        udp_sent: list = []

        class _FakeUdpSock:
            def setsockopt(self, *args):
                pass

            def sendto(self, payload, target):
                udp_sent.append((payload, target))
                return len(payload)

        saved_udp_sock = engine._sdp._udp_sock
        engine._sdp._udp_sock = _FakeUdpSock()
        try:
            local_ip = engine.local_ip
            engine.local_ip = "192.168.1.10"
            try:
                result = await engine.discovery_query(5)
                await asyncio.sleep(0)
                check(result["mode"] == "query" and udp_sent == [
                    (engine._sdp.query(udp_port), ("239.255.255.250", udp_port))],
                    "Recherche active : QUERY local sans connaître l’IP du téléphone")
                udp_sent.clear()
                addr = ("192.168.1.95", 10150)
                reply = engine._sdp.announce().replace(b"DT: 6", b"DT: 8")
                engine._sdp._handle_datagram(engine._sdp.announce(), addr)
                check(not engine.local_device()["lan_phone_seen"], "ANNOUNCE PC ignoré")
                before = engine.remote_devices()
                engine._sdp._handle_datagram(reply, addr)
                check(engine.local_device()["lan_phone_seen"] and before == engine.remote_devices(),
                      "ANNOUNCE téléphone : présence sans création de session")
                await engine.discovery_query(0)
                engine._sdp._handle_datagram(reply, addr)
                check(not engine.local_device()["lan_phone_seen"] and engine._discovery_task is None,
                      "Arrêt de la recherche : réponse tardive ignorée")
            finally:
                engine.local_ip = local_ip
            targets = engine._sdp._udp_reply(("192.168.1.18", 10151), 10151)
        finally:
            engine._sdp._udp_sock = saved_udp_sock
        check(targets == [("192.168.1.18", 10151)]
              and [t[1] for t in udp_sent] == [("192.168.1.18", 10151)],
              "SDP UDP reply : unicast source/DSP 10151 dédupliqué, jamais :10150",
              str(targets))
        check(engine._sdp.announce_multicast() is False,
              "SDP ANNOUNCE multicast bloqué par défaut (17.x rejette non sollicité)")

    # ------------------------------------------------------------------- SCP
    section("SCP : handshake, signature, canal chiffré, SYNC_SECURE")
    scp_info = await phone.scp_handshake(engine.ports["scp"])
    check(scp_info.get("hello_type") == 0x34 and scp_info.get("hello_nonce_inc"),
          "hello miroir (type 0x34, nonce+1)")
    check(scp_info.get("fiche_keytype_echo"), "SYNC: keyType écho (UKEY2=1, pas +1)")
    check(scp_info.get("fiche_device_type_pc"), "SYNC: deviceType=6 (PC) annoncé")
    check(scp_info.get("ver_ok"), "ver : version max choisie (3) + op 1")
    check(scp_info.get("salt_ok"), "salt : sel/id 32 o., keyId, op+1")
    check(scp_info.get("keychange_ok"), "ServerKeyChange : tpk/pk/pks/pkv/op")
    check(scp_info.get("tpks_ok"), "tpks : signature ECDSA du transcript vérifiée",
          str(scp_info.get("tpks_err", "")))
    check(scp_info.get("oobkey_ok"), "oobkey finished : nonce canal 12 o. (type 7)")
    check(scp_info.get("sync_secure_ok"),
          "canal AES-GCM : SYNC_SECURE (notre id/ksc 16 o./alias 6 o.)",
          str(scp_info.get("sync_secure_err", "")))
    check(phone.ksc and phone.alias, "ksc/alias du PC reçus pour l'auth EPI",
          f"ksc={phone.ksc.hex()} alias={phone.alias.hex()}")

    # Téléphone sans compte O+ : SYNC keyType=UKEY2(1) puis handshake UKEY2 + canal.
    uk_info = await ukey2_scp_probe(engine.ports["scp"], PHONE_ID)
    check(uk_info.get("sync_keytype") == 1 and uk_info.get("sync_dt") == 6,
          "SYNC UKEY2 : keyType écho=1, deviceType=6")
    check(uk_info.get("server_init_ok"), "UKEY2 : SERVER_INIT (P256_SHA512, pk EC_P256)")
    check(uk_info.get("finished_ack"), "UKEY2 : CLIENT_FINISHED -> ack type 4")
    check(uk_info.get("ukey2_channel_ok"),
          "canal UKEY2 (clientKey/iv_spec[:12]) : SYNC_SECURE déchiffré",
          str(uk_info.get("ukey2_channel_err", "")))

    # Téléphone 17.x avec compte O+ : SYNC keyType=OOBKEY(2) -> le PC annonce
    # UKEY2(1), le client 17.x bascule sur ScpUKey2 (RealScpClient.handshakeInternal)
    # puis déroule le handshake UKEY2 et le canal.
    p17_info = await ukey2_scp_probe(engine.ports["scp"], PHONE_ID, key_type=2)
    check(p17_info.get("sync_keytype") == 1 and p17_info.get("sync_dt") == 6,
          "SYNC OOBKEY(2) 17.x : réponse UKEY2(1) (bascule UKEY2), deviceType=6",
          f"keyType reçu={p17_info.get('sync_keytype')}")
    check(p17_info.get("server_init_ok"), "17.x -> UKEY2 : SERVER_INIT")
    check(p17_info.get("finished_ack"), "17.x -> UKEY2 : CLIENT_FINISHED -> ack type 4")
    check(p17_info.get("ukey2_channel_ok"),
          "17.x -> UKEY2 : canal SYNC_SECURE déchiffré",
          str(p17_info.get("ukey2_channel_err", "")))
    both_info = await ukey2_scp_probe(engine.ports["scp"], PHONE_ID, key_type=3)
    check(both_info.get("sync_keytype") == 1 and both_info.get("ukey2_channel_ok"),
          "SYNC BOTH(3) : réponse UKEY2(1), canal UKEY2 établi",
          f"keyType reçu={both_info.get('sync_keytype')}")

    # ------------------------------------------------------------------- EPI
    section("EPI : OFFER, auth ksc, type 0 / Capex")
    epi_info = await phone.epi_connect(engine.ports["epi"][0])
    check(epi_info.get("offer_type") == 1 and epi_info.get("offer_ok")
          and epi_info.get("offer_protocol") == 10
          and epi_info.get("offer_dev_category") == 6
          and epi_info.get("offer_friendly") == "DeepPurple",
          "EPI OFFER (ProtocolVersion 10, PeerId OAFP_…, FriendlyName DeepPurple, DevCategory 6)",
          f"proto={epi_info.get('offer_protocol')} dev={epi_info.get('offer_dev_category')} "
          f"name={epi_info.get('offer_friendly')!r}")
    check(epi_info.get("auth_ok"), "AUTH_REQUEST -> AUTH_RESPONSE (rc/Rs sur ksc)")
    class _AfStub:
        def log(self, *args, **kwargs):
            return None
    sc_req = bytes.fromhex(
        "04011003f8346170703a636c6970626f617264736572766963653b"
        "00020285032f0068006e050104010000")
    sc_expected = bytes.fromhex(
        "0402f83410036170703a636c6970626f617264736572766963653b"
        "0000020285032f")
    sc_resp = engine._epi._af_accept_service_conn(_AfStub(), sc_req)
    check(sc_resp == sc_expected,
          "AF SC-REQUEST -> SC-RESPONSE accept (rôles inversés, status 0, sessionIds)",
          f"reçu={sc_resp.hex() if sc_resp else None}")
    t0101 = b"\x10\x01\x02\x02streaming;\x00filetransfer;"
    phone.send_epi(0, t0101)
    ok_echo = await wait_for(lambda: (0, t0101) in phone.epi_frames, 2)
    check(ok_echo, "10 01 : écho du corps")
    ok_probe = await wait_for(
        lambda: bytes.fromhex("08010300000000") in phone.capex_frames, 2)
    check(ok_probe, "CAPEX-PROBE `08 01 03 00 00 00 00` émis par le PC")
    ok_confirm = await wait_for(
        lambda: (0, b"\x08\x04\x00\x01\x00") in phone.epi_frames, 2)
    check(ok_confirm, "Capex : response du téléphone -> CONFIRM `08 04 00 01 00`")
    before = len(phone.epi_frames)
    chan_port = sdp_mod.free_port()
    req_ports = b"\x10\x02\x02\x02\x00" + str(chan_port).encode() + b";"
    phone.send_epi(0, req_ports)
    ok_echo2 = await wait_for(lambda: (0, req_ports) in phone.epi_frames[before:], 2)
    check(ok_echo2, "10 02 : écho du corps")
    check(await can_connect(chan_port), "PORT-REQUEST : canal ouvert sur le port demandé")

    before = len(phone.epi_frames)
    phone.send_capex_query()
    ok_reply = await wait_for(
        lambda: (0, bytes.fromhex("080203000000000000")) in phone.epi_frames[before:], 2)
    check(ok_reply, "Capex query du téléphone -> RESPONSE (0 service)")
    ok_late = await wait_for(
        lambda: sum(1 for mt, b in phone.epi_frames
                    if mt == 0 and b == b"\x08\x04\x00\x01\x00") >= 2, 2)
    check(ok_late, "CONFIRM différé (0,4 s) après la query")

    dec_q = epi_mod.capex_decode(
        bytes.fromhex("0801030000000001636f6d2e6f706c75733b"))
    check(bool(dec_q) and dec_q["msg_type"] == 1
          and dec_q["query_type"] == 3 and dec_q["checksum"] == 0
          and dec_q["records"] == ["com.oplus"],
          "Capex decode query filtrée (`com.oplus;`)")
    many = b"".join(b"p%03d;" % i for i in range(73))
    dec_many = epi_mod.capex_decode(b"\x08\x01\x03\x00\x00\x00\x00" + bytes([73]) + many)
    check(bool(dec_many) and len(dec_many["records"]) == 73
          and dec_many["records"][72] == "p072",
          "Capex decode query 73 records (compteur 0x49 non masqué)",
          f"lus={len(dec_many['records']) if dec_many else None}")
    rec73 = [f"wear:service{i}" for i in range(73)]
    rec73[60] = "app:clipboardservice"
    dec_f = epi_mod.capex_decode(
        b"\x08\x01\x03\x00\x00\x00\x00" + bytes([73])
        + b"".join(r.encode() + b";" for r in rec73))
    check(bool(dec_f) and dec_f["records"][60] == "app:clipboardservice",
          "Capex decode query : filtre au-delà du 63e record conservé")
    prof = [{"app": "com.oplus.pc", "friendly": "O+ Connect", "agents": [
        {"agent_id": 1, "profile_id": "app:fileservice",
         "version": 0x0100, "role": 0, "timeout": 10},
        {"agent_id": 2, "profile_id": "app:clipboardservice",
         "version": 0x0100, "role": 1, "timeout": 5}]}]
    resp = epi_mod.capex_response(prof, query_type=3)
    dec_r = epi_mod.capex_decode(resp)
    ag = dec_r["groups"][0]["agents"] if dec_r and dec_r["groups"] else []
    check(bool(dec_r) and dec_r["msg_type"] == 2
          and len(dec_r["groups"]) == 1
          and dec_r["groups"][0]["app"] == "com.oplus.pc"
          and dec_r["groups"][0]["friendly"] == "O+ Connect"
          and [(a["agent_id"], a["profile_id"], a["version"],
               a["role"], a["timeout"]) for a in ag]
          == [(1, "app:fileservice", 0x0100, 0, 10),
              (2, "app:clipboardservice", 0x0100, 1, 5)],
          "Capex response<->decode round-trip (2 agents)")
    check(epi_mod.capex_decode(bytes.fromhex("080203000000000000"))["groups"] == [],
          "Capex decode réponse 0 service du PC")

    # ------------------------------------------------------------------- TL
    section("TL : HELLO, topic sync, databus")
    phone.send_hello()
    ok_hello = await wait_for(lambda: len(phone.hello_replies) >= 1, 2)
    check(ok_hello, "HELLO DBR du téléphone -> HELLO du PC")
    if phone.hello_replies:
        obj = json.loads(phone.hello_replies[0])
        check((obj.get("mPayLoad") or {}).get("mDeviceName") == "DeepPurple"
              and (obj.get("mPayLoad") or {}).get("mOnetId") == ENGINE_ID,
              "HELLO PC : mDeviceName/mOnetId")
    ok_sync = await wait_for(lambda: len(phone.engine_topic_sync) >= 1, 2)
    sync = phone.engine_topic_sync[0] if phone.engine_topic_sync else {}
    sub_topics = [t.get("dbs_topic_name") for t in sync.get("sub", [])]
    pub_topics = [t.get("dbs_topic_name") for t in sync.get("pub", [])]
    check(ok_sync and "Oplus_Cast" in sub_topics and "Oplus_Cast" in pub_topics
          and "Oplus_MacConnect" in sub_topics and "Oplus_MacConnect" in pub_topics
          and "Oplus_PcConnect" in sub_topics and "Oplus_PcConnect" in pub_topics,
          "topic sync du PC (sub/pub incluent Oplus_Cast, Oplus_MacConnect, Oplus_PcConnect)")
    check(len(events) >= 1 and any(e == "agent_found" for e, _ in events),
          "événement agent_found émis (SCP SYNC_SECURE)",
          str([e for e, _ in events]))

    phone.send_dbs(None, {
        "sub": [{"dbs_topic_name": "Oplus_PcConnect", "dbs_topic_tag": 0}],
        "pub": [{"dbs_topic_name": "Oplus_PcConnect", "dbs_topic_tag": 0}],
    }, kind="msg_topic_sync")

    # ---------------------------------------------------------- séquence cast
    section("séquence cast (déclenchée par la 1re trame DBR de données)")
    ok_seq = await wait_for(lambda: (
        sum(1 for i in cast_items(phone) if i["cmd"] == "resolution") >= 2
        and sum(1 for i in cast_items(phone) if i["cmd"] == "rsp_odmf_key") >= 1
        and sum(1 for i in cast_items(phone) if i["cmd"] == "screen_record_authorize") >= 2
        and sum(1 for i in cast_items(phone) if i["cmd"] == "pc_control") >= 1
    ), 6)
    items = cast_items(phone)
    cmds = [i["cmd"] for i in items]
    check(ok_seq, "séquence cast complète reçue", str(cmds))
    expected_order = ["pc_devicetype_supportodmf", "resolution",
                      "screen_record_authorize", "rsp_odmf_key", "pc_control",
                      "resolution", "screen_record_authorize"]
    cast_cmds = [c for c in cmds if c not in ("input_service", "key_events")]
    check(cast_cmds[:len(expected_order)] == expected_order,
          "ordre officiel : sync -> extras -> rsp_odmf_key -> pc_control -> extras",
          str(cast_cmds[:len(expected_order)]))
    check("mirage_start" not in cmds, "mirage_start absent (component_name vide)")
    by_cmd = {}
    for item in items:
        by_cmd.setdefault(item["cmd"], []).append(item)
    res_bodies = [i["body"] for i in by_cmd.get("resolution", [])]
    check(all(b == {"resolution_value": 12722772} for b in res_bodies),
          "resolution : {resolution_value: 12722772}", str(res_bodies))
    authz_bodies = [i["body"] for i in by_cmd.get("screen_record_authorize", [])]
    check(all(b == {"allow_value": 0} for b in authz_bodies),
          "CAST_EXTRA screen_record_authorize : {allow_value: 0}", str(authz_bodies))
    rsp = by_cmd["rsp_odmf_key"][0]
    check(rsp["msg"].get("msg_body") != "" and isinstance(rsp["msg"]["msg_body"], str),
          "rsp_odmf_key : msg_body est une chaîne JSON")
    params = json.loads(rsp["msg"]["msg_body"])
    check(params.get("port") == 7236 and params.get("client_id") == 1
          and params.get("server_ip") == "127.0.0.1"
          and params.get("component_name") == "" and params.get("notifyKey") == ""
          and params.get("privacyProtect") is False,
          "CastParams : port 7236, client_id 1, server_ip, component/notifyKey vides",
          json.dumps({k: v for k, v in params.items() if k != "odmf_auth_info"}))
    try:
        auth_obj = json.loads(params["odmf_auth_info"])
        auth_ok = (auth_obj.get("public_key") == identity["public_key"]
                   and auth_obj.get("id") == identity["id"])
    except (ValueError, KeyError):
        auth_ok = False
    check(auth_ok, "odmf_auth_info = identité publiée (/tmp/oplus-cast-identity.json)")
    pcctl = by_cmd["pc_control"][0]
    check(pcctl["key"] == "pc_control" and pcctl["msg"].get("msg_cmd") == "pc_control"
          and pcctl["msg"].get("msg_body") == "",
          "pc_control : clé de premier rang (dispatch 60), CastMessage pc_control")
    sync_item = by_cmd["pc_devicetype_supportodmf"][0]
    check(sync_item["body"].get("device_type") == "Win"
          and sync_item["body"].get("pc_support_odmf") is True
          and sync_item["body"].get("audioPath") == 0,
          "pc_devicetype_supportodmf : CastSync (device_type Win, audioPath REMOTE)")

    section("screen_record_authorize reçu -> réponse unique allow_value=0")
    authz_before = [i for i in cast_items(phone)
                    if i["cmd"] == "screen_record_authorize"]
    phone.send_phone_ability("screen_record_authorize", {"allow_value": 2})
    await asyncio.sleep(0.05)
    phone.send_phone_ability("screen_record_authorize", {"allow_value": 0})
    await asyncio.sleep(0.3)
    authz_new = [i for i in cast_items(phone)
                 if i["cmd"] == "screen_record_authorize"][len(authz_before):]
    check(len(authz_new) == 1
          and all(isinstance(i["body"], dict)
                  and i["body"].get("allow_value") == 0 for i in authz_new),
          "une seule réponse {allow_value: 0} (garde anti-boucle)",
          f"nouvelles={len(authz_new)}")

    # -------------------------------------------------------------- publish
    section("publish() bidirectionnel et événements")
    n = await engine.publish("Oplus_MacConnect", {"key": "clipboard_data", "value": "hello"})
    check(n == 1, "publish dict -> 1 destinataire", str(n))
    ok = await wait_for(lambda: any(
        topic == "Oplus_MacConnect" and payload.get("key") == "clipboard_data"
        and payload.get("value") == "hello"
        for topic, payload, _ in phone.databus), 2)
    check(ok, "le téléphone reçoit la publication (topic Oplus_MacConnect)")
    n = await engine.publish("Oplus_MacConnect", json.dumps({"key": "k2", "value": "v2"}))
    check(n == 1 and await wait_for(lambda: any(
        payload.get("key") == "k2" and payload.get("value") == "v2"
        for topic, payload, _ in phone.databus if topic == "Oplus_MacConnect"), 2),
        "publish chaîne JSON désérialisée")
    n = await engine.publish("Oplus_MacConnect", {"key": "k3", "value": "v3"}, device_id=PHONE_ID)
    check(n == 1, "publish filtré sur device_id connu -> 1", str(n))
    n = await engine.publish("Oplus_MacConnect", {"key": "k4", "value": "v4"},
                             device_id="DEADBEEF0000")
    check(n == 0, "publish filtré sur device_id inconnu -> 0", str(n))

    section("presse-papiers tél → PC : clipboard_state_* sans IcdfStatus Init")
    clipboard_state = {"crossdeviceClipboardVersion": "1000",
                       "source": "windows", "state": 1}

    def clipboard_states() -> list[tuple[str, dict]]:
        out = []
        for topic, payload, _ in phone.databus:
            if topic != "Oplus_MacConnect":
                continue
            if payload.get("key") not in ("clipboard_state_first_time",
                                          "clipboard_state_active"):
                continue
            try:
                val = json.loads(payload.get("value") or "{}")
            except (TypeError, ValueError):
                val = {}
            out.append((payload.get("key"), val))
        return out

    states = clipboard_states()
    check(all(any(k == ck and v == clipboard_state for k, v in states)
              for ck in ("clipboard_state_first_time",
                         "clipboard_state_active")),
          "clipboard_state_first_time/active publiés dès la connexion "
          "(base téléphone vierge, sans IcdfStatus Init)",
          str(states[:4]))
    before_clip = len(states)
    phone.send_dbs("Oplus_MacConnect", {"key": "IcdfStatus", "value": "Init"})
    ok_clip_init = await wait_for(
        lambda: len(clipboard_states()) >= before_clip + 2, 2)
    check(ok_clip_init
          and clipboard_states()[-1][1] == clipboard_state,
          "IcdfStatus Init (1re copie) -> republication des deux clés",
          f"avant={before_clip} après={len(clipboard_states())}")

    phone.send_dbs("Oplus_MacConnect", {"key": "batteryInfo",
                                        "value": json.dumps({"batteryLevel": 77})})
    ok = await wait_for(lambda: any(
        name == "databus" and body.get("topic") == "Oplus_MacConnect"
        and body.get("device_id") == PHONE_ID
        and json.loads(body.get("msg", "{}")).get("key") == "batteryInfo"
        for name, body in events), 2)
    check(ok, "databus entrant -> on_event('databus', {topic, msg, device_id})")

    # ------------------------------------------ input_service tél→PC (B15)
    section("input_service (Oplus_Cast) : messages du téléphone remontés au socle")

    def input_events() -> list[dict]:
        return [b for n, b in events if n == "input"]

    phone.send_dbs("Oplus_Cast", {
        "key": "input_service",
        "value": json.dumps({
            "client_id": 1, "msg_cmd": "enable_key_event",
            "msg_body": json.dumps({"enable": True}, separators=(",", ":")),
            "msg_type": 0, "msg_value": 0}, separators=(",", ":")),
    })
    phone.send_dbs("Oplus_Cast", {
        "key": "input_service",
        "value": json.dumps({
            "client_id": 1, "msg_cmd": "synergy_pc_update_cursor_position",
            "msg_body": json.dumps({"x": 320, "y": 640}, separators=(",", ":")),
            "msg_type": 0, "msg_value": 0}, separators=(",", ":")),
    })
    phone.send_dbs("Oplus_Cast", {
        "key": "input_service",
        "value": json.dumps({
            "client_id": 1, "msg_cmd": "synergy_pc_update_cursor_position",
            "msg_body": "4120196", "msg_type": 0, "msg_value": 0},
            separators=(",", ":")),
    })
    phone.send_dbs("Oplus_Cast", {
        "key": "input_service",
        "value": json.dumps({
            "client_id": 1, "msg_cmd": "synergy_pc_input_mode_stop",
            "msg_body": "", "msg_type": 0, "msg_value": 0},
            separators=(",", ":")),
    })
    ok = await wait_for(lambda: len(input_events()) >= 4, 2)
    check(ok, "4 messages input_service -> 4 événements on_event('input')",
          str(input_events()))
    got = input_events()
    if len(got) >= 4:
        check(got[0].get("msg_cmd") == "enable_key_event"
              and got[0].get("enabled") is True
              and got[0].get("device_id") == PHONE_ID,
              "enable_key_event -> {msg_cmd, enabled:true, device_id}",
              json.dumps(got[0]))
        check(got[1].get("msg_cmd") == "synergy_pc_update_cursor_position"
              and got[1].get("x") == 320 and got[1].get("y") == 640,
              "synergy_pc_update_cursor_position {x,y} décodé", json.dumps(got[1]))
        check(got[2].get("msg_cmd") == "synergy_pc_update_cursor_position"
              and got[2].get("position") == "4120196"
              and "x" not in got[2],
              "curseur scalaire non décodable : position brute conservée",
              json.dumps(got[2]))
        check(got[3].get("msg_cmd") == "synergy_pc_input_mode_stop"
              and got[3].get("enabled") is False,
              "synergy_pc_input_mode_stop -> {msg_cmd, enabled:false}",
              json.dumps(got[3]))
    check(not any(i.get("key") == "cast_ability_sync"
                  and i.get("cmd") == "input_service"
                  for i in cast_items(phone)),
          "input_service reçu du téléphone n'est pas réémis dans cast_ability_sync "
          "(l'émission légitime est l'armement KMS, CastMessage 61 sur Oplus_Cast)")

    # ------------------------------------------ connect_callback (UI 16.0.33)
    section("connect_callback : onConnected à la session TL, onDisconnected à la fermeture")
    connected = [(b.get("data") or {}) for n, b in events
                 if n == "connect" and b.get("event") == "onConnected"]
    ok_connect = bool(connected) and connected[0].get("device_id") == PHONE_ID \
        and connected[0].get("device_address") == "127.0.0.1" \
        and bool(connected[0].get("device_name")) \
        and connected[0].get("device_type") == 8 \
        and connected[0].get("connect_type") == 8 \
        and "is_same_account" in connected[0] \
        and connected[0].get("lan_ip") == "127.0.0.1"
    check(ok_connect, "on_event('connect', {event:onConnected, data:{device_id, "
          "device_name, device_type:8, device_address, is_same_account, connect_type}})",
          json.dumps(connected[:1]))

    section("databus switchStatus (Oplus_MacConnect) : bouton cast UI 16.0.33")
    sw = switch_status_values(events)
    check(len(sw) == 1, "un seul switchStatus émis à la session établie", str(len(sw)))
    conn_idx = next((i for i, (n, b) in enumerate(events)
                     if n == "connect" and b.get("event") == "onConnected"), -1)
    check(bool(sw) and events.index(("databus", sw[0]["body"])) > conn_idx,
          "switchStatus émis après connect_callback onConnected")
    if sw:
        body, msg, val = sw[0]["body"], sw[0]["msg"], sw[0]["value"]
        check(body.get("device_id") == PHONE_ID
              and set(msg) == {"key", "value"}
              and isinstance(msg.get("value"), str),
              "on_event('databus', {topic:Oplus_MacConnect, msg:{key:switchStatus, "
              "value:<JSON en chaîne>}, device_id})", json.dumps(msg)[:140])
        check(val.get("CastAbility") == 1000
              and val.get("GameCastAbility") == 1000
              and int(val.get("OPverionCode", "0")) >= 160000000
              and val.get("Resolution") == "1272*2772"
              and val.get("BigResolution") == "1272*2772"
              and val.get("PhoneModel") == "CPH2791"
              and val.get("CrossNotifyAbility") == 1
              and val.get("Synergy_CastUnlock_Version") == "2000"
              and val.get("crossdeviceClipboardVersion") == "2000",
              "switchStatus : CastAbility 1000, OPverionCode >= 160000000 (v2), "
              "Resolution/PhoneModel", json.dumps(val))

    await check_kms(engine, phone, events)
    await check_battery_and_cast_stop(engine, phone, events)

    # ---------------------------------------------------- recast phone_start_mirror
    section("recast : phone_start_mirror reçu du téléphone")
    rsp_before = sum(1 for i in cast_items(phone) if i["cmd"] == "rsp_odmf_key")
    phone.send_dbs("Oplus_MacConnect", {
        "key": "phone_start_mirror",
        "value": json.dumps({"deviceType": 1, "ip": "127.0.0.1"}),
    })
    ok_recast = await wait_for(lambda: sum(
        1 for i in cast_items(phone) if i["cmd"] == "rsp_odmf_key") >= rsp_before + 1, 5)
    check(ok_recast, "phone_start_mirror déclenche une nouvelle séquence cast",
          f"rsp={sum(1 for i in cast_items(phone) if i['cmd'] == 'rsp_odmf_key')}")
    ok_recast_post = await wait_for(lambda: sum(
        1 for i in cast_items(phone) if i["cmd"] == "resolution") >= 4, 5)
    check(ok_recast_post, "extras post de la recast reçus")

    # --------------------------- /start_mirror PC sans canal B (tél 17.x)
    section("/start_mirror PC sans client canal B -> Oplus_Cast rsp_odmf_key (tél 17.x)")
    sess_main = next((s for s in engine._epi.sessions if not s.closed), None)
    if sess_main is not None:
        await wait_for(lambda: sess_main.cast.cast_task is None
                       or sess_main.cast.cast_task.done(), 4)
    check(engine._wss.client_count == 0,
          "aucun client WS canal B connecté (téléphone 17.x legacy)",
          f"clients={engine._wss.client_count}")
    trigger_file = os.environ.get("SYNERGY_TRIGGER_FILE", "")
    items_before = len(cast_items(phone))
    rsp_before_pc = sum(1 for i in cast_items(phone) if i["cmd"] == "rsp_odmf_key")
    with open(trigger_file, "w", encoding="utf-8") as handle:
        json.dump({"event": "start_mirror", "source": "cast-service",
                   "ts": int(time.time() * 1000),
                   "params": {"deviceId": PHONE_ID}}, handle,
                  separators=(",", ":"))
    ok_pc = await wait_for(lambda: sum(
        1 for i in cast_items(phone) if i["cmd"] == "rsp_odmf_key")
        >= rsp_before_pc + 1, 5)
    check(ok_pc,
          "/start_mirror (cast-service) -> nouveau rsp_odmf_key Oplus_Cast sans client WS",
          f"rsp={sum(1 for i in cast_items(phone) if i['cmd'] == 'rsp_odmf_key')}")
    check(not os.path.exists(trigger_file),
          "fichier trigger /start_mirror PC consommé (supprimé)")
    new_items = cast_items(phone)[items_before:]
    new_cmds = [i["cmd"] for i in new_items]
    check("pc_devicetype_supportodmf" in new_cmds
          and "screen_record_authorize" in new_cmds
          and "rsp_odmf_key" in new_cmds,
          "séquence Oplus_Cast PC : sync -> extras -> rsp_odmf_key",
          str(new_cmds[:6]))
    new_rsp = next((i for i in new_items if i["cmd"] == "rsp_odmf_key"), None)
    new_params = (json.loads(new_rsp["msg"]["msg_body"])
                  if new_rsp and new_rsp["msg"].get("msg_body") else {})
    check(new_params.get("port") == 7236
          and new_params.get("server_ip") == "127.0.0.1"
          and new_params.get("component_name") == ""
          and bool(new_params.get("odmf_auth_info")),
          "CastParams du /start_mirror PC : port 7236 + odmf_auth_info",
          json.dumps({k: v for k, v in new_params.items()
                      if k != "odmf_auth_info"}))
    check(engine.wss_start_mirror_sent == 0
          and any("aucun téléphone connecté" in line for line in logs),
          "aucun envoi WS : déclenchement par le databus Oplus_Cast",
          f"wss_sent={engine.wss_start_mirror_sent}")
    if sess_main is not None:
        await wait_for(lambda: sess_main.cast.cast_task is None
                       or sess_main.cast.cast_task.done(), 4)
    # garde d'autorisation par tentative de cast_sequence
    authz_before = [i for i in cast_items(phone)
                    if i["cmd"] == "screen_record_authorize"]
    phone.send_phone_ability("screen_record_authorize", {"allow_value": 2})
    await asyncio.sleep(0.05)
    phone.send_phone_ability("screen_record_authorize", {"allow_value": 0})
    ok_auth_pc = await wait_for(lambda: len(
        [i for i in cast_items(phone)
         if i["cmd"] == "screen_record_authorize"]) > len(authz_before), 2)
    await asyncio.sleep(0.25)
    authz_new = [i for i in cast_items(phone)
                 if i["cmd"] == "screen_record_authorize"][len(authz_before):]
    check(ok_auth_pc and len(authz_new) == 1
          and isinstance(authz_new[0].get("body"), dict)
          and authz_new[0]["body"].get("allow_value") == 0,
          "nouvelle tentative PC : une réponse {allow_value: 0} (garde par séquence)",
          f"nouvelles={len(authz_new)}")
    # switch DSP_PC_START_MIRROR=0 : plus de déclenchement databus sans client WS
    os.environ["DSP_PC_START_MIRROR"] = "0"
    rsp_off = sum(1 for i in cast_items(phone) if i["cmd"] == "rsp_odmf_key")
    with open(trigger_file, "w", encoding="utf-8") as handle:
        json.dump({"event": "start_mirror", "source": "cast-service",
                   "params": {}}, handle, separators=(",", ":"))
    await wait_for(lambda: not os.path.exists(trigger_file), 2)
    await asyncio.sleep(0.3)
    check(sum(1 for i in cast_items(phone)
              if i["cmd"] == "rsp_odmf_key") == rsp_off,
          "DSP_PC_START_MIRROR=0 : /start_mirror sans client WS n'émet pas rsp_odmf_key")
    os.environ.pop("DSP_PC_START_MIRROR", None)

    # --------------------------------------------------------- remote_devices
    section("appareils distants et cycle de vie")
    remotes = engine.remote_devices()
    target = next((d for d in remotes if d.get("deviceId") == PHONE_ID), None)
    check(target is not None, "remote_devices contient le téléphone", str(remotes)[:160])
    if target:
        check(target.get("connected") is True and target.get("ip") == "127.0.0.1"
              and target.get("deviceName") == "CPH2791"
              and target.get("deviceType") == 8
              and target.get("device_address") == "127.0.0.1"
              and target.get("lan_ip") == "127.0.0.1"
              and target.get("connect_type") == 8
              and target.get("isSameAccount") in (True, False)
              and target["abilityInfo"].get("PhoneModel") == "CPH2791"
              and target["abilityInfo"].get("Resolution") == "1272*2772",
              "objet device : id/nom/ip/connecté/deviceType=8/connect_type/lan_ip/abilityInfo",
              json.dumps(target))
    check(any(name == "peer_info" for name, _ in events),
          "événement peer_info émis")

    section("switchStatus : ré-émis si le téléphone change resolution/modèle")
    check(len(switch_status_values(events)) == 1,
          "pas de ré-émission quand le téléphone confirme 1272*2772/CPH2791",
          str(len(switch_status_values(events))))
    phone.send_phone_ability("phone_supportodmf_screenresolution", {
        "has_conflict": False,
        "phone_support_odmf": True,
        "phone_screen_resolution": "1440*3200",
        "confirm_component": "",
        "phone_is_fold_device": False,
        "cast_scene_quality": 2,
        "notify_key": "",
        "app_in_white_list": True,
        "phone_model": "PJZ110",
    })
    ok_sw2 = await wait_for(lambda: len(switch_status_values(events)) >= 2, 3)
    sw2 = switch_status_values(events)
    check(ok_sw2 and sw2[-1]["value"].get("Resolution") == "1440*3200"
          and sw2[-1]["value"].get("BigResolution") == "1440*3200"
          and sw2[-1]["value"].get("PhoneModel") == "PJZ110",
          "switchStatus ré-émis avec la resolution/le modèle du téléphone",
          json.dumps(sw2[-1]["value"]) if sw2 else "")

    await phone.close()
    ok_lost = await wait_for(lambda: any(
        name == "agent_lost" and body.get("deviceId") == PHONE_ID
        for name, body in events), 2)
    check(ok_lost, "fermeture session -> on_event('agent_lost', {deviceId})")
    ok_disc = any(n == "connect" and b.get("event") == "onDisconnected"
                  and (b.get("data") or {}).get("device_id") == PHONE_ID
                  for n, b in events)
    check(ok_disc, "fermeture session -> on_event('connect', {event:onDisconnected})")
    check(engine.remote_devices() == [], "remote_devices vidé après perte")

    await engine.stop()
    section("arrêt")
    check(True, "engine.stop() sans exception")
    check(not await can_connect(chan_port, 0.5), "canal PORT-REQUEST fermé à l'arrêt")

    # ---------------------------------- second moteur : conflit + mode fenêtre
    section("mirage + has_conflict (second moteur)")
    os.environ["CAST_MIRAGE_COMPONENT"] = "com.test.app"
    os.environ["CAST_EXTRA_POST_DELAY"] = "0.05"
    logs2: list[str] = []
    events2: list[tuple[str, dict]] = []
    engine2 = DspEngine(device_id=ENGINE_ID, device_name="DeepPurple",
                        device_type=6, local_ip="127.0.0.1",
                        identity_path=identity_path,
                        log=logs2.append,
                        on_event=lambda e, b: events2.append((e, b)))
    await engine2.start()
    phone2 = FakePhone(device_id="B2C3D4E5F607", name="CPH2791", has_conflict=True)
    info2 = await phone2.scp_handshake(engine2.ports["scp"])
    check(info2.get("sync_secure_ok"), "SCP (2e moteur) : SYNC_SECURE")
    epi2 = await phone2.epi_connect(engine2.ports["epi"][0])
    check(epi2.get("auth_ok"), "EPI (2e moteur) : auth ksc")
    phone2.send_dbs(None, {
        "sub": [{"dbs_topic_name": "Oplus_Cast", "dbs_topic_tag": 0}],
        "pub": [{"dbs_topic_name": "Oplus_Cast", "dbs_topic_tag": 0}],
    }, kind="msg_topic_sync")
    ok2 = await wait_for(lambda: (
        sum(1 for i in cast_items(phone2) if i["cmd"] == "mirage_start") >= 1
        and sum(1 for i in cast_items(phone2) if i["cmd"] == "screen_record_authorize") >= 2
    ), 6)
    items2 = cast_items(phone2)
    cmds2 = [i["cmd"] for i in items2]
    check(ok2, "séquence cast en conflit + mirage reçue", str(cmds2))
    cast_cmds2 = [c for c in cmds2 if c not in ("input_service", "key_events")]
    check(cast_cmds2[:7] == ["pc_devicetype_supportodmf", "process_cast_conflict",
                             "resolution", "screen_record_authorize",
                             "rsp_odmf_key", "pc_control", "mirage_start"],
          "conflit : process_cast_conflict -> … -> mirage_start",
          str(cast_cmds2[:8]))
    by2 = {}
    for item in items2:
        by2.setdefault(item["cmd"], []).append(item)
    conflict_body = by2["process_cast_conflict"][0]["body"]
    check(conflict_body.get("castComponent") == "com.test.app"
          and conflict_body.get("device_type") == "Win",
          "process_cast_conflict : CastSync castComponent=component_name")
    params2 = json.loads(by2["rsp_odmf_key"][0]["msg"]["msg_body"])
    check(params2.get("component_name") == "com.test.app"
          and by2["pc_devicetype_supportodmf"][0]["body"].get("castComponent")
          == "com.test.app",
          "mode fenêtre : component_name/castComponent = CAST_MIRAGE_COMPONENT")
    check(by2["mirage_start"][0]["msg"].get("msg_cmd") == "mirage_start"
          and by2["mirage_start"][0]["key"] == "mirage_start",
          "mirage_start : clé de premier rang (dispatch 6)")

    section("découverte SDP à la demande : probe_devices / discovery_query")
    rem2 = engine2.remote_devices()
    dev2 = next((d for d in rem2 if d.get("deviceId") == "B2C3D4E5F607"), None)
    check(dev2 is not None and dev2.get("deviceType") == 8
          and dev2.get("device_address") == "127.0.0.1"
          and dev2.get("lan_ip") == "127.0.0.1"
          and dev2.get("connect_type") == 8,
          "device connecté : device_type=8, device_address/lan_ip/connect_type",
          json.dumps(dev2)[:180])
    conn2 = [(b.get("data") or {}) for n, b in events2
             if n == "connect" and b.get("event") == "onConnected"]
    check(bool(conn2) and conn2[0].get("device_type") == 8
          and conn2[0].get("device_address") == "127.0.0.1"
          and conn2[0].get("lan_ip") == "127.0.0.1"
          and conn2[0].get("connect_type") == 8,
          "onConnected (2e moteur) : device_type 8/device_address/lan_ip/connect_type",
          json.dumps(conn2[:1]))

    received: list[bytes] = []
    phone_announce = (
        b'ANNOUNCE * HTTP/1.1\r\nMAN: "sdp/1"\r\nNS: scp.device\r\n'
        b"DSP: 10151\r\nCSP: 10152\r\nDMS: 0\r\nPDID: A1B2C3D4E5F6\r\n"
        b"AD: 2fe175\r\nDT: 8\r\nDN: OPPO Test\r\n"
        b"VIRTUAL_IP: 127.0.0.1\r\n\r\n")

    async def _sdp_sink(reader, writer):
        try:
            query = await asyncio.wait_for(reader.read(4096), 2)
            received.append(query)
            if query.startswith(b"QUERY"):
                writer.write(phone_announce)
                await writer.drain()
        finally:
            writer.close()

    sink_server = await asyncio.start_server(_sdp_sink, "127.0.0.1", 0)
    sink_port = sink_server.sockets[0].getsockname()[1]
    old_announce_port = os.environ.get("DSP_ANNOUNCE_PORT")
    os.environ["DSP_ANNOUNCE_PORT"] = str(sink_port)
    sent = await engine2.probe_devices([{"ip": "127.0.0.1", "deviceName": "x"}])
    got_probe = await wait_for(lambda: len(received) >= 1, 2)
    first_query = received[0] if received else b""
    check(sent == 1 and got_probe
          and first_query.startswith(b"QUERY * HTTP/1.1")
          and b'MAN: "sdp/1"' in first_query and b"NS: scp.device" in first_query
          and f"PDID: {ENGINE_ID}".encode() in first_query
          and b"DT: 6" in first_query,
          "probe_devices : QUERY SDP TCP (17.x) vers l'IP connue -> ANNOUNCE lu",
          str(received[:1])[:160])
    check(await engine2.probe_devices([]) == 0,
          "probe_devices liste vide -> 0")
    before = len(received)
    started_probe = time.monotonic()
    stale = await engine2.probe_devices(
        [{"ip": "192.168.42.10"}, {"ip": "192.168.42.16"}])
    stale_elapsed = time.monotonic() - started_probe
    check(stale == 0 and stale_elapsed < 0.5 and len(received) == before,
          "probe_devices : IP hors sous-réseau (192.168.42.10/.5.16) ignorées "
          "sans timeout ni trafic", f"{stale_elapsed:.3f}s")
    mixed = await engine2.probe_devices(
        [{"ip": "192.168.42.10"}, {"ip": "127.0.0.1"}])
    mixed_query = await wait_for(lambda: len(received) > before, 2)
    check(mixed == 1 and mixed_query and received[-1].startswith(b"QUERY"),
          "probe_devices : mélange cible périmée + IP locale -> 1 QUERY émis")
    if old_announce_port is None:
        os.environ.pop("DSP_ANNOUNCE_PORT", None)
    else:
        os.environ["DSP_ANNOUNCE_PORT"] = old_announce_port
    sink_server.close()
    await sink_server.wait_closed()

    legacy_received: list[bytes] = []

    async def _legacy_sink(reader, writer):
        try:
            legacy_received.append(
                await asyncio.wait_for(reader.read(4096), 2))
        finally:
            writer.close()

    legacy_server = await asyncio.start_server(_legacy_sink, "127.0.0.1", 0)
    legacy_port = legacy_server.sockets[0].getsockname()[1]
    blocked_legacy = await engine2._sdp.announce_once("127.0.0.1", legacy_port)
    check(blocked_legacy is False and not legacy_received,
          "announce_once : ANNOUNCE poussé bloqué par défaut (17.x)")
    os.environ["DSP_SDP_UNSOLICITED_ANNOUNCE"] = "1"
    try:
        pushed = await engine2._sdp.announce_once("127.0.0.1", legacy_port)
        got_legacy = await wait_for(lambda: len(legacy_received) >= 1, 2)
        check(pushed is True and got_legacy
              and legacy_received[0].startswith(b"ANNOUNCE * HTTP/1.1"),
              "announce_once : compat 14/16 avec DSP_SDP_UNSOLICITED_ANNOUNCE=1")
    finally:
        os.environ.pop("DSP_SDP_UNSOLICITED_ANNOUNCE", None)
        legacy_server.close()
        await legacy_server.wait_closed()

    orig_mcast = engine2._sdp.announce_multicast
    orig_once = engine2._sdp.announce_once
    mcast_calls = {"n": 0}

    def _fake_mcast() -> bool:
        mcast_calls["n"] += 1
        return True

    async def _fake_once(host, port=10150) -> bool:
        return False

    engine2._sdp.announce_multicast = _fake_mcast
    engine2._sdp.announce_once = _fake_once
    res_passive = await engine2.discovery_query(2)
    check(res_passive.get("discovering") is True
          and res_passive.get("interval") == 2
          and res_passive.get("mode") == "passive"
          and engine2._discovery_task is None
          and mcast_calls["n"] == 0,
          "discovery_query is>0 : 17.x passif (aucun ANNOUNCE non sollicité)")
    check((await engine2.discovery_query(0)).get("discovering") is False,
          "discovery_query is=0 : passif, rien à arrêter")
    os.environ["DSP_SDP_UNSOLICITED_ANNOUNCE"] = "1"
    try:
        res_on = await engine2.discovery_query(2)
        started = await wait_for(lambda: mcast_calls["n"] >= 1, 2)
        check(res_on.get("discovering") is True and res_on.get("interval") == 2
              and res_on.get("mode") == "legacy" and started,
              "discovery_query is>0 legacy : sonde ANNOUNCE relancée "
              "(multicast, DSP_SDP_UNSOLICITED_ANNOUNCE=1)")
    finally:
        res_off = await engine2.discovery_query(0)
        os.environ.pop("DSP_SDP_UNSOLICITED_ANNOUNCE", None)
        engine2._sdp.announce_multicast = orig_mcast
        engine2._sdp.announce_once = orig_once
    check(res_off.get("discovering") is False
          and engine2._discovery_task is None,
          "discovery_query is=0 legacy : sonde SDP arrêtée")
    check(engine2.enable_senseless_discovery(True) is True
          and engine2.senseless_discovery is True,
          "enable_senseless_discovery : état moteur")
    check(engine2.update_senseless_toggle_status(1) == 1
          and engine2.senseless_toggle == 1,
          "update_senseless_toggle_status : état moteur")

    section("disconnect() : fermeture réelle SCP/EPI + onDisconnected + agent_lost")
    scp_reader, scp_writer = await asyncio.open_connection(
        "127.0.0.1", engine2.ports["scp"])
    scp_open = await wait_for(lambda: len(engine2._scp._sessions) >= 1, 2)
    check(scp_open, "session SCP brute ouverte (avant disconnect)")
    closed = engine2.disconnect("B2C3D4E5F607")
    disc2 = await wait_for(lambda: any(
        n == "connect" and b.get("event") == "onDisconnected"
        and (b.get("data") or {}).get("device_id") == "B2C3D4E5F607"
        for n, b in events2), 2)
    lost2 = await wait_for(lambda: any(
        n == "agent_lost" and b.get("deviceId") == "B2C3D4E5F607"
        for n, b in events2), 2)
    check(closed >= 2 and disc2 and lost2,
          "disconnect() : sessions SCP/EPI fermées + onDisconnected + agent_lost",
          f"closed={closed}")
    scp_eof = await asyncio.wait_for(scp_reader.read(1), 2)
    check(len(engine2._scp._sessions) == 0 and scp_eof == b"",
          "disconnect() : socket SCP fermée côté pair (EOF)")
    check(engine2.remote_devices() == [],
          "disconnect() : remote_devices vidé (device list)")
    scp_writer.close()
    await phone2.close()
    await engine2.stop()

    section("autorisation de connexion 17.x (T41) : onConnectRequested / accept")
    events3: list[tuple[str, dict]] = []
    logs3: list[str] = []
    engine3 = DspEngine(device_id=ENGINE_ID, device_name="DeepPurple",
                        device_type=6, local_ip="127.0.0.1",
                        identity_path=identity_path,
                        log=logs3.append,
                        on_event=lambda e, b: events3.append((e, b)),
                        connect_auth=True)
    await engine3.start()
    registrations = ["HeySynergy_Notification_" + suffix for suffix in ("Add", "Delete", "Error")]
    for key in registrations:
        await engine3.publish(epi_mod.TOPIC_NOTIFY_OUT, {"key": key, "value": ""})
    await engine3.publish(epi_mod.TOPIC_NOTIFY_OUT, {"key": registrations[0], "value": "private"})
    await engine3.publish(epi_mod.TOPIC_NOTIFY_OUT, {"key": "other", "value": ""})
    phone3 = FakePhone(device_id="C3D4E5F60718", name="CPH2791")
    seen: dict = {}

    def _accept_pending() -> None:
        seen["pending"] = engine3.pending_connections()
        seen["requested"] = [b for n, b in events3
                             if n == "connect"
                             and b.get("event") == "onConnectRequested"]
        seen["result"] = engine3.accept_connection(
            {"request_id": seen["pending"][0]["request_id"]})

    info3 = await phone3.scp_handshake(engine3.ports["scp"],
                                       auth_hook=_accept_pending)
    req_data = (seen.get("requested") or [{}])[0].get("data") or {}
    check(info3.get("fiche_pending") is True
          and seen.get("result", {}).get("accepted") is True
          and info3.get("sync_secure_ok") is True,
          "SYNC SCP retenu -> onConnectRequested -> accept_connection -> handshake",
          str(seen.get("result")))
    check(len(seen.get("requested") or []) == 1
          and req_data.get("device_name") == "CPH2791"
          and req_data.get("device_address") == "127.0.0.1"
          and req_data.get("device_type") == 8
          and req_data.get("connect_type") == 8,
          "onConnectRequested : device_name/device_address/device_type/connect_type",
          json.dumps(req_data))
    check(bool(seen.get("pending"))
          and seen["pending"][0].get("device_address") == "127.0.0.1"
          and engine3.pending_connections() == [],
          "pending_connections : demande listée puis retirée après accept")
    writer = Mock()
    writer.is_closing.return_value = False
    client = engine3._wss._register_client(("127.0.0.1", 1), "phone", writer)
    try:
        engine3.filetransfer.send_list_request()
    except FileTransferError as exc:
        check("session TL" in str(exc) and not writer.write.called,
              "1001 refusé : SCP accepté mais TL absente")
    else:
        check(False, "1001 sans TL refusé")

    await phone3.epi_connect(engine3.ports["epi"][0])
    phone3.send_dbs(None, {"sub": [], "pub": []}, kind="msg_topic_sync")
    ready = await wait_for(lambda: any(s.connect_notified
                                       for s in engine3._epi.sessions), 2)
    sync_notify = {"sub": [{"dbs_topic_name": epi_mod.TOPIC_NOTIFY_OUT}], "pub": []}
    phone3.send_dbs(None, sync_notify, kind="msg_topic_sync")
    phone3.send_dbs(None, sync_notify, kind="msg_topic_sync")
    def received_notifications():
        return [payload for topic, payload, _ in phone3.databus if topic == epi_mod.TOPIC_NOTIFY_OUT]
    await wait_for(lambda: len(received_notifications()) >= 3, 2)
    check(received_notifications() == [{"key": key, "value": ""} for key in registrations],
          "notifications : seules les trois inscriptions vides sont rejouées après connexion")
    before_notice = switch_status_values(events3)[-1]["value"]["CrossNotifyAbility"]
    phone3.send_dbs(epi_mod.TOPIC_NOTIFY_IN, {"key": registrations[0],
                                            "value": json.dumps({"key": "test-1"})})
    received = await wait_for(lambda: any(n == "databus" and b.get("topic") == epi_mod.TOPIC_NOTIFY_IN
                                          for n, b in events3), 2)
    notices = [b["topic"] for n, b in events3 if n == "databus"]
    check(received and before_notice < 1000 and notices[-2:] == ["Oplus_MacConnect", epi_mod.TOPIC_NOTIFY_IN]
          and switch_status_values(events3)[-1]["value"]["CrossNotifyAbility"] == 1000,
          "notifications : capacité confirmée avant la première alerte du téléphone")
    engine3._wss._unregister_client(client)
    client = engine3._wss._register_client(("127.0.0.2", 1), "other", writer)
    with patch.object(engine3._filehttp, "register_download") as register:
        try:
            engine3.push_file_to_phone({"path": "unreachable"})
        except FileTransferError as exc:
            check(ready and "session TL" in str(exc) and not register.called
                  and not writer.write.called,
                  "2001 refusé avant inscription : IP WSS différente de la session TL")
        else:
            check(False, "2001 vers une autre IP refusé")
    engine3._wss._unregister_client(client)
    client = engine3._wss._register_client(("127.0.0.1", 1), "phone", writer)
    engine3.filetransfer.send_list_request()
    engine3.push_file_to_phone({"fileName": "test.txt"},
                               file_server_ip="127.0.0.1", file_server_port=8081)
    check(ready and writer.write.call_count == 2,
          "1001 et 2001 autorisés : même IP et session TL prête")
    engine3._wss._unregister_client(client)
    await phone3.close()

    reader4, writer4 = await asyncio.open_connection(
        "127.0.0.1", engine3.ports["scp"])
    inner4 = (scp_mod.pb_int(1, 222)
              + scp_mod.pb_bytes(2, b"active_connection")
              + scp_mod.pb_bytes(3, b"com.heytap.accessory"))
    writer4.write(scp_packet(0x30, scp_mod.pb_bytes(2, inner4)))
    await writer4.drain()
    await scp_read(reader4)
    fiche4 = (scp_mod.pb_bytes(1, b"CPH2791")
              + scp_mod.pb_int(2, 1)
              + scp_mod.pb_bytes(6, b"CPH2791"))
    writer4.write(scp_packet(0x30, scp_mod.pb_int(1, 1)
                             + scp_mod.pb_bytes(2, fiche4)))
    await writer4.drain()
    pending4 = await wait_for(lambda: len(engine3._pending_connections) == 1, 2)
    current = engine3.pending_connections()[0]
    previous = req_data["request_id"]
    check(len(previous) == 32 and previous == seen["pending"][0]["request_id"]
          and current["request_id"] != previous,
          "request_id : identifiant par demande, partagé entre événement et liste")
    for token in (previous, None, "", 42):
        stale = {"device_address": "127.0.0.1", "request_id": token}
        check(not engine3.accept_connection(stale)["accepted"]
              and not engine3.reject_connection(stale)["rejected"]
              and engine3.pending_connections() == [current],
              f"request_id périmé ou invalide ({type(token).__name__}) : aucun repli sur IP")
    rejected = engine3.reject_connection({"request_id": current["request_id"]})
    eof4 = False
    try:
        await asyncio.wait_for(scp_read(reader4), 2)
    except (asyncio.IncompleteReadError, ConnectionError):
        eof4 = True
    check(pending4 and rejected.get("rejected") is True and eof4
          and engine3.pending_connections() == [],
          "onConnectRequested /reject_connection : session SCP fermée (EOF)")
    writer4.close()
    responder = engine3._scp
    sync = scp_packet(0x30, scp_mod.pb_int(1, 1) + scp_mod.pb_bytes(2, fiche4))
    for callback in (None, Mock(side_effect=RuntimeError("indisponible"))):
        session = scp_mod.ScpSession(None, Mock(), ("127.0.0.1", 1))
        with patch.object(responder, "on_connect_request", callback):
            responder._on_packet(session, sync)
        check(session.closed and not session.writer.write.called
              and "auth_timer" not in session.state and not responder.authorize_session(session),
              "Consentement absent ou en erreur : fermeture sans SYNC")
    for immediate in (False, True):
        session = scp_mod.ScpSession(None, Mock(), ("127.0.0.1", 1))
        with patch.object(scp_mod, "AUTH_TIMEOUT", 0 if immediate else 0.01):
            responder._on_packet(session, sync)
            timer = session.state["auth_timer"]
            responder._on_packet(session, sync)
        request = engine3.pending_connections()[0]
        if not immediate:
            await wait_for(lambda: session.closed, 1)
        check(not engine3.accept_connection(request)["accepted"] and session.closed
              and timer.cancelled() and not session.writer.write.called
              and not engine3.pending_connections(),
              "Consentement expiré : refus même avant exécution du rappel de délai")
    await engine3.stop()
    await check_synergy_wss(tmpdir)

    section("epi cast_autostart : désactivé par défaut, opt-in DSP_CAST_AUTOSTART=1")
    prev_autostart = os.environ.pop("DSP_CAST_AUTOSTART", None)

    class _FakeEpiWriter:
        def get_extra_info(self, name):
            return (("192.0.2.10", 40000) if name == "peername"
                    else ("192.0.2.1", 46888))

    def _autostart_probe():
        hits: list[str] = []
        srv = epi_mod.EpiServer(device_id=ENGINE_ID, device_name="PC",
                                device_type=8, local_ip="127.0.0.1",
                                ksc=b"k" * 32, alias=b"PC",
                                log=lambda _msg: None,
                                on_cast_trigger=lambda _s, why: hits.append(why))
        sess = epi_mod.EpiSession(srv, None, _FakeEpiWriter())
        sess.dbs_synced = True
        srv._on_tl_frame(sess, {"src": PHONE_ID.lower(), "msgType": 82,
                                "payload": b"{}"})
        return srv.cast_autostart, hits, sess.autostart_done

    try:
        default_auto, default_hits, default_done = _autostart_probe()
        os.environ["DSP_CAST_AUTOSTART"] = "1"
        optin_auto, optin_hits, optin_done = _autostart_probe()
    finally:
        if prev_autostart is None:
            os.environ.pop("DSP_CAST_AUTOSTART", None)
        else:
            os.environ["DSP_CAST_AUTOSTART"] = prev_autostart
    check(default_auto is False and default_hits == [] and default_done is False
          and optin_auto is True and optin_hits == ["session"]
          and optin_done is True,
          "epi cast_autostart : défaut 0 (la connexion n'ouvre pas le miroir), "
          "DSP_CAST_AUTOSTART=1 opt-in",
          f"défaut={default_auto}/{default_hits}/{default_done} "
          f"opt-in={optin_auto}/{optin_hits}/{optin_done}")
    return report()


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
