"""Serveur EPI (PDF/PD datatrans) + canal TL chiffré + databus bidirectionnel.

Porté de `oconnect/protocol/epi_server.py` + `epi_tl.py` legacy :
  * OFFER/ANSWER, AUTH_REQUEST/RESPONSE/CONFIRM (HMAC-SHA512 tronqué 8 o., ksc),
  * type 0 : Capex (`08 xx`), demande de types de canal / ports (`10 01`/`10 02`),
    trame TL (`20 04 00 01 …`, HMAC-SHA512 + AES-128-GCM, compteur `t` par session),
  * DBR (HELLO, diffusion 42, données 81) et databus DBS (`dbs_msg_*`),
  * réponses de maintien de session : `action.tv.synergy.heartbeat.response`,
    heartbeat sortant module 16005 (`SYNERGY_HB_SECS`).

Les messages applicatifs (cast, Oplus_Cast, Oplus_MacConnect, …) sont remontés au
moteur par `on_databus(session, topic, payload, outer)`.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import struct
import time
from typing import Callable, Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import cast as cast_mod
from . import tl

MSG_OFFER, MSG_ANSWER, MSG_PROBE, MSG_CONFIRM = 1, 2, 3, 4
MSG_AUTH_REQ, MSG_AUTH_RESP, MSG_AUTH_CONFIRM, MSG_KSC_ERROR = 16, 17, 18, 20
MSG_QUERY = 0

EPI_PORTS_DEFAULT = (46888, 47888, 48888)

TOPIC_NOTIFY_IN = "Oplus_HeySynergy_PcConnect_SyncNotification_Publisher"
TOPIC_NOTIFY_OUT = "Oplus_HeySynergy_PcConnect_SyncNotification_Subscriber"
TOPIC_PC = "Oplus_PcConnect"
TOPIC_MAC = "Oplus_MacConnect"
TOPIC_LINKER = "Oplus_LinkerConnect"
TOPIC_LINKER_PAD = "Oplus_LinkerToPadConnect"
TOPIC_PAD = "Oplus_PadConnect"
TOPIC_CAST = "Oplus_Cast"
TOPIC_KEYMOUSE = "Oplus_KeyMouseLink"
TOPIC_MATERIAL = "MaterialFlowTopic"
TOPIC_PC_ONE_SPACE = "PcOneSpaceTopic"
TOPIC_CAST_MATERIAL = "Oplus_HeySynergy_PadConnect_CastMaterial"

SUBSCRIBE = (TOPIC_NOTIFY_IN, TOPIC_PC, TOPIC_MAC, TOPIC_MATERIAL,
             TOPIC_PC_ONE_SPACE, TOPIC_CAST_MATERIAL, TOPIC_PAD, TOPIC_CAST)
PUBLISH = (TOPIC_NOTIFY_OUT, TOPIC_LINKER, TOPIC_MAC, TOPIC_PC, TOPIC_CAST)

HB_DATA_SYNC = {
    "data_sync_msg_encrypt": False,
    "data_sync_msg_id": "",
    "data_sync_msg_module": 16005,
    "data_sync_msg_payload": "{\"type\":\"heartbeat\",\"timestamp\":\"ping\"}",
    "data_sync_msg_priority": -1,
    "data_sync_msg_type": "heart_data_query",
}


def mac(ksc: bytes, data: bytes) -> bytes:
    return hmac.new(ksc, data, hashlib.sha512).digest()[:8]


def _now_ms() -> int:
    return int(time.time() * 1000)


CAPEX_TAG = 0x08
CAPEX_QUERY, CAPEX_RESPONSE, CAPEX_UPDATE, CAPEX_CONFIRM = 1, 2, 3, 4
CAPEX_CHECKSUM_QTYPES = (2, 3)


def _capex_read_str(buf: bytes, pos: int) -> tuple[str, int]:
    end = buf.find(b";", pos)
    if end < 0:
        return buf[pos:].decode("utf-8", "replace"), len(buf)
    return buf[pos:end].decode("utf-8", "replace"), end + 1


def _capex_parse_agents(buf: bytes, pos: int, count: int) -> tuple[list, int]:
    agents = []
    for _ in range(count):
        if pos + 2 > len(buf):
            raise ValueError("agentId tronqué")
        agent_id = int.from_bytes(buf[pos:pos + 2], "big")
        pos += 2
        if pos < len(buf) and buf[pos] == 0x3D:
            profile_id = buf[pos:pos + 17].decode("utf-8", "replace")
            pos += 17
            agents.append({"agent_id": agent_id, "profile_id": profile_id,
                           "short_id": True})
            continue
        profile_id, pos = _capex_read_str(buf, pos)
        if pos + 5 > len(buf):
            raise ValueError("agent tronqué")
        version = int.from_bytes(buf[pos:pos + 2], "big")
        role = buf[pos + 2]
        timeout = int.from_bytes(buf[pos + 3:pos + 5], "big")
        pos += 5
        agents.append({"agent_id": agent_id, "profile_id": profile_id,
                       "version": version, "role": role, "timeout": timeout})
    return agents, pos


def capex_decode(body: bytes) -> Optional[dict]:
    """Décode une trame Capex (EPI type 0, tag 0x08) du 17.x.

    Format reversé dans `com/oplus/pantaconnect/datatrans/service/f.java`
    (`ServiceExpFrameUtils`) et `security/d.java` :
    `08 | msgType u8 | queryType u8 | [checksum u32 BE] | ...`.
    QUERY : compteur 1 o. (0..255) puis chaînes `;`-terminées ;
    RESPONSE/UPDATE : compteur u16 BE puis groupes (app, friendly, agents).
    """
    if len(body) < 3 or body[0] != CAPEX_TAG:
        return None
    p = body[1:]
    out: dict = {"msg_type": p[0], "query_type": p[1], "checksum": None,
                 "records": [], "groups": []}
    pos = 2
    try:
        if p[1] in CAPEX_CHECKSUM_QTYPES:
            if len(p) < pos + 4:
                out["truncated"] = True
                return out
            out["checksum"] = int.from_bytes(p[pos:pos + 4], "big")
            pos += 4
        if p[0] == CAPEX_QUERY:
            count = p[pos] if pos < len(p) else 0
            pos += 1 if pos < len(p) else 0
            for _ in range(count):
                value, pos = _capex_read_str(p, pos)
                out["records"].append(value)
        elif p[0] in (CAPEX_RESPONSE, CAPEX_UPDATE):
            if pos + 2 > len(p):
                out["truncated"] = True
                return out
            count = int.from_bytes(p[pos:pos + 2], "big")
            pos += 2
            for _ in range(count):
                app, pos = _capex_read_str(p, pos)
                friendly, pos = _capex_read_str(p, pos)
                if pos + 2 > len(p):
                    raise ValueError("groupe tronqué")
                n_agents = int.from_bytes(p[pos:pos + 2], "big")
                pos += 2
                agents, pos = _capex_parse_agents(p, pos, n_agents)
                out["groups"].append({"app": app, "friendly": friendly,
                                      "agents": agents})
        else:
            out["tail"] = p[pos:].hex()
    except (IndexError, ValueError):
        out["truncated"] = True
    return out


def capex_response(groups: list, query_type: int = 3, checksum: int = 0) -> bytes:
    """Construit une réponse Capex (msgType=2) à partir de groupes de profils."""
    qtype = query_type if query_type in CAPEX_CHECKSUM_QTYPES else 3
    out = bytearray([CAPEX_TAG, CAPEX_RESPONSE, qtype])
    if qtype in CAPEX_CHECKSUM_QTYPES:
        out += int(checksum).to_bytes(4, "big")
    out += len(groups).to_bytes(2, "big")
    for group in groups:
        out += str(group.get("app", "")).encode() + b";"
        out += str(group.get("friendly", "")).encode() + b";"
        agents = group.get("agents") or []
        out += len(agents).to_bytes(2, "big")
        for agent in agents:
            out += int(agent.get("agent_id", 0)).to_bytes(2, "big")
            out += str(agent["profile_id"]).encode() + b";"
            out += int(agent.get("version", 0x0100)).to_bytes(2, "big")
            out += bytes([int(agent.get("role", 0)) & 0xFF])
            out += int(agent.get("timeout", 10)).to_bytes(2, "big")
    return bytes(out)


def build_offer(*, device_id: str, device_name: str, device_type: int,
                product_id: str, mac_hex: str) -> bytes:
    """EPI_OFFER (PD Offer) : offre PC au format attendu par `rg.b.d`/`rg.i.b`.

    Le champ MessageType est porté par l'entête `epi_frame`, le corps commence
    donc par ProtocolVersion (u16 BE), PeerId (36 o.), SapLayerModes puis le
    bloc de paramètres (`count` + `key|valeur`).
    """
    peer_id = (b"OAFP_" + device_id.upper().encode() + b"0" * 19)[:36]
    body = bytearray()
    body += struct.pack(">H", 10)
    body += peer_id
    body += b"\x20"
    params = []
    params.append(b"\x01" + (0x00100000).to_bytes(4, "big"))
    params.append(b"\x02" + struct.pack(">H", 0xfff5))
    params.append(b"\x03" + struct.pack(">H", 0x03fe))
    params.append(b"\x04" + struct.pack(">H", 10000))
    params.append(b"\x05" + struct.pack(">H", 10))
    for key, val in ((b"\x06", product_id.encode()),
                     (b"\x07", b"OPPO"),
                     (b"\x08", device_name.encode())):
        params.append(key + bytes([len(val)]) + val)
    params.append(b"\x0a" + bytes([int(device_type) & 0xFF]))
    params.append(b"\x0b\x01")
    params.append(b"\x0c\x7a")
    params.append(b"\x0d\x01")
    params.append(b"\x0e" + bytes.fromhex(mac_hex))
    body += bytes([len(params)])
    for param in params:
        body += param
    return tl.epi_frame(MSG_OFFER, bytes(body))


def dbs_envelope(payload, *, topic: Optional[str], kind: str, device_id: str,
                 to_device: str = "") -> dict:
    if isinstance(payload, (dict, list)):
        payload = json.dumps(payload, separators=(",", ":"))
    env = {
        "dbs_msg_encrypt": False,
        "dbs_msg_from_device": device_id.upper(),
        "dbs_msg_id": "",
        "dbs_msg_payload": payload,
        "dbs_msg_priority": 0,
        "dbs_msg_to_device": to_device,
        "time": _now_ms(),
        "dbs_msg_type": kind,
    }
    if topic:
        env["dbs_msg_topic"] = {"dbs_topic_name": topic, "dbs_topic_tag": 0}
    return env


class EpiSession:
    def __init__(self, server: "EpiServer", reader: asyncio.StreamReader,
                 writer: asyncio.StreamWriter) -> None:
        self.server = server
        self.reader = reader
        self.writer = writer
        peer = writer.get_extra_info("peername") or ("?", 0)
        sockname = writer.get_extra_info("sockname") or ("?", 0)
        self.peer = peer
        self.peer_ip = peer[0]
        self.epi_port = sockname[1]
        self.ksc = server.ksc
        self.alias = server.alias
        self.last: dict = {}
        self.qcqs: Optional[bytes] = None
        self.peer_id = ""
        self.device_id = ""
        self.device_name = ""
        self.tx = 0
        self.hello_sent = False
        self.dbs_synced = False
        self.phone_sub: list[str] = []
        self.phone_pub: list[str] = []
        self.capex_probed = False
        self.cast = cast_mod.CastState()
        self.autostart_done = False
        self.cast_sub_retriggered = False
        self.kms_sub_retriggered = False
        self.connect_notified = False
        self.connect_data: Optional[dict] = None
        self.switch_status_sent: Optional[str] = None
        self.clipboard_state_topic_sent = False
        self.notification_task: Optional[asyncio.Task] = None
        self.notification_received = False
        self.hb_task: Optional[asyncio.Task] = None
        self.closed = False

    def log(self, text: str) -> None:
        self.server.log(f"[{self.peer_ip}:{self.epi_port}] {text}")

    # ------------------------------------------------------------- émission
    def send_raw(self, data: bytes) -> None:
        if self.closed:
            raise OSError("session EPI fermée")
        self.writer.write(data)

    def send_dbr(self, msg_type: int, payload: bytes, ids: Optional[list[str]] = None,
                 seq: Optional[int] = None) -> int:
        if not self.qcqs:
            raise OSError("canal TL non établi (pas de qc/qs)")
        if not self.peer_id:
            raise OSError("peer_id inconnu (aucune trame DBR reçue)")
        self.tx += 1
        t = self.tx
        dbr = tl.dbr_build(msg_type, self.server.device_id.lower(), self.peer_id,
                           payload, seq=seq, ids=ids)
        frame = tl.tl_encrypt(self.ksc, self.qcqs, tl.TL_HDR, t, dbr)
        self.send_raw(tl.epi_frame(MSG_QUERY, frame))
        return t

    def send_dbs(self, topic: Optional[str], payload, *, ids: Optional[list[str]] = None,
                 device_id: Optional[str] = None, kind: str = "msg_normal_topic_data",
                 raw: Optional[int] = None) -> int:
        env = dbs_envelope(payload, topic=topic, kind=kind,
                           device_id=self.server.device_id,
                           to_device=device_id or "")
        if ids is None:
            ids = [device_id] if device_id else []
        return self.send_dbr(raw if raw is not None else tl.MSG_DBR_BROADCAST,
                             json.dumps(env, separators=(",", ":")).encode(), ids=ids)

    def send_topic_sync(self) -> int:
        payload = {
            "sub": [{"dbs_topic_name": name, "dbs_topic_tag": 0} for name in SUBSCRIBE],
            "pub": [{"dbs_topic_name": name, "dbs_topic_tag": 0} for name in PUBLISH],
        }
        t = self.send_dbs(None, payload, kind="msg_topic_sync", ids=[])
        self.log(f"databus : abonnements annoncés (sync) : {', '.join(SUBSCRIBE)}")
        return t

    def send_hello(self) -> int:
        payload = tl.hello_payload(self.server.device_id, self.server.device_name)
        t = self.send_dbr(tl.MSG_HELLO, payload, ids=[self.peer_id])
        self.log(f"TL SEND HELLO ({len(payload)}B JSON) t={t} -> {self.peer_id}")
        return t

    # -------------------------------------------------------------- auth EPI
    def do_auth_request(self, body: bytes) -> Optional[bytes]:
        if len(body) < 1 + 8 + 8 + 8:
            self.log(f"AUTH_REQUEST trop court: {body.hex()}")
            return None
        ver = body[0]
        qc = body[1:9]
        tc = struct.unpack(">Q", body[9:17])[0]
        rc = body[17:25]
        dev_id = body[25:31]
        rem_alias = body[31:37]
        self.log(f"AUTH_REQUEST ver={ver} qc={qc.hex()} tc={tc} rc={rc.hex()} "
                 f"dev={dev_id.hex()} alias={rem_alias.hex()}")
        if rem_alias and rem_alias != self.alias:
            self.log(f"alias différent de notre SYNC_SECURE ({self.alias.hex()}) "
                     f"— ksc inconnu ?")
        local = mac(self.ksc, qc + struct.pack("<Q", tc))
        self.log(f"rc local={local.hex()} -> {'OK' if local == rc else 'MISMATCH'}")
        self.last["tc"] = tc
        qs = os.urandom(8)
        self.last["qs"] = qs
        ts = int(time.monotonic())
        rs = mac(self.ksc, qc + qs + struct.pack("<Q", ts))
        self.log(f"AUTH_RESPONSE qs={qs.hex()} ts={ts} Rs={rs.hex()}")
        return tl.epi_frame(MSG_AUTH_RESP,
                            bytes([ver, 0]) + qs + struct.pack(">Q", ts) + rs)

    def do_auth_confirm(self, body: bytes) -> None:
        ver = body[0] if body else 0
        status = body[1] if len(body) > 1 else 0
        rc2 = body[2:10]
        self.log(f"AUTH_CONFIRM ver={ver} status={status} rc_2={rc2.hex()}")
        if self.last.get("qs") is not None and self.last.get("tc") is not None:
            local = mac(self.ksc, self.last["qs"] + struct.pack("<Q", self.last["tc"]))
            self.log(f"rc_2 local={local.hex()} -> "
                     f"{'OK (auth EPI/ksc CONFIRMÉE)' if local == rc2 else 'MISMATCH'}")


class EpiServer:
    def __init__(self, *, device_id: str, device_name: str, device_type: int,
                 local_ip: str, ksc: bytes, alias: bytes,
                 log: Callable[[str], None],
                 on_databus: Optional[Callable] = None,
                 on_cast_trigger: Optional[Callable] = None,
                 on_kms_trigger: Optional[Callable] = None,
                 on_session_closed: Optional[Callable] = None,
                 on_session_ready: Optional[Callable] = None,
                 on_topic_sync: Optional[Callable] = None,
                 on_peer: Optional[Callable] = None,
                 product_id: Optional[str] = None,
                 mac_hex: Optional[str] = None) -> None:
        self.device_id = device_id.upper()
        self.device_name = device_name
        self.device_type = int(device_type)
        self.local_ip = local_ip
        self.ksc = ksc
        self.alias = alias
        self.log = log
        self.on_databus = on_databus
        self.on_cast_trigger = on_cast_trigger
        self.on_kms_trigger = on_kms_trigger
        self.on_session_closed = on_session_closed
        self.on_session_ready = on_session_ready
        self.on_topic_sync = on_topic_sync
        self.on_peer = on_peer
        self.product_id = product_id or os.environ.get("DSP_PRODUCT_ID", "B5339A")
        self.mac_hex = mac_hex or os.environ.get("DSP_MAC", "9c6b002fc7d7")
        self.capex_probe = os.environ.get("CAPEX_PROBE", "1") != "0"
        self.capex_probe_delay = float(os.environ.get("CAPEX_PROBE_DELAY", "1"))
        self.capex_probe_body = os.environ.get("CAPEX_PROBE_BODY",
                                               "08010300000000").split(",")
        self.capex_resp = os.environ.get("EPI_CAPEX_RESP", "1") != "0"
        self.capex_profiles = self._load_capex_profiles()
        self.query_reply_mode = os.environ.get("EPI_QUERY_REPLY", "echo")
        self.synergy_hb_secs = float(os.environ.get("SYNERGY_HB_SECS", "2"))
        self.cast_autostart = (os.environ.get("DSP_CAST_AUTOSTART", "0")
                               .strip().lower()
                               not in ("", "0", "false", "off", "no"))
        self.sessions: set[EpiSession] = set()
        self._servers: list[asyncio.AbstractServer] = []
        self._channel_servers: dict[int, asyncio.AbstractServer] = {}
        self._channel_writers: set[asyncio.StreamWriter] = set()
        self._tasks: set[asyncio.Task] = set()
        self._local_ip = local_ip

    # -------------------------------------------------------------- serveurs
    async def start(self, host: str, ports: list[int]) -> list[int]:
        bound = []
        for port in ports:
            server = await asyncio.start_server(self._handle, host, port)
            self._servers.append(server)
            actual = server.sockets[0].getsockname()[1]
            bound.append(actual)
            self.log(f"EPI à l'écoute :{actual}")
        return bound

    async def stop(self) -> None:
        for session in list(self.sessions):
            self._close_session(session)
        for server in self._servers:
            server.close()
        for server in self._servers:
            await server.wait_closed()
        self._servers.clear()
        for server in self._channel_servers.values():
            server.close()
        for server in self._channel_servers.values():
            await server.wait_closed()
        self._channel_servers.clear()
        for writer in list(self._channel_writers):
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass
        self._channel_writers.clear()
        for task in list(self._tasks):
            task.cancel()
        self._tasks.clear()

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _load_capex_profiles(self) -> list:
        raw = os.environ.get("DSP_CAPEX_PROFILES", "").strip()
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except ValueError as exc:
            self.log(f"DSP_CAPEX_PROFILES JSON invalide : {exc}")
            return []
        if isinstance(data, dict):
            data = [data]
        groups = []
        for group in data if isinstance(data, list) else []:
            if not isinstance(group, dict) or not group.get("app"):
                continue
            agents = [a for a in group.get("agents") or []
                      if isinstance(a, dict) and a.get("profile_id")]
            if not agents:
                continue
            groups.append({"app": str(group["app"]),
                           "friendly": str(group.get("friendly", "")),
                           "agents": agents})
        return groups

    def _capex_reply_groups(self, decoded: Optional[dict]) -> list:
        if not self.capex_profiles:
            return []
        filters = [str(f).strip().lower()
                   for f in (decoded or {}).get("records", []) if str(f).strip()]
        if not filters:
            return self.capex_profiles
        groups = []
        for group in self.capex_profiles:
            agents = [a for a in group["agents"]
                      if any(str(a["profile_id"]).lower().startswith(f)
                             for f in filters)]
            if agents:
                groups.append({**group, "agents": agents})
        return groups

    # ------------------------------------------------------------- connexion
    async def _handle(self, reader: asyncio.StreamReader,
                      writer: asyncio.StreamWriter) -> None:
        session = EpiSession(self, reader, writer)
        self.sessions.add(session)
        session.log("EPI-CONNECTED")
        try:
            offer = build_offer(device_id=self.device_id,
                                device_name=self.device_name,
                                device_type=self.device_type,
                                product_id=self.product_id, mac_hex=self.mac_hex)
            session.send_raw(offer)
        except OSError as exc:
            session.log(f"EPI-SEND-OFFER échec : {exc!r}")
        buf = b""
        try:
            while True:
                chunk = await reader.read(65536)
                if not chunk:
                    break
                buf += chunk
                while len(buf) >= 2:
                    plen = struct.unpack(">H", buf[:2])[0]
                    if len(buf) < 2 + plen:
                        break
                    payload, buf = buf[2:2 + plen], buf[2 + plen:]
                    if not payload:
                        continue
                    msg_type, body = payload[0], payload[1:]
                    reply = await self._on_frame(session, msg_type, body)
                    if reply:
                        session.send_raw(reply)
        except (OSError, asyncio.CancelledError):
            pass
        finally:
            self._close_session(session)

    def close_sessions(self, device_id: Optional[str] = None,
                       ip: Optional[str] = None) -> int:
        """Ferme les sessions EPI ciblées (toutes si aucun filtre)."""
        target = (device_id or "").strip().upper()
        closed = 0
        for session in list(self.sessions):
            if target and target not in ((session.device_id or "").upper(),
                                         (session.peer_id or "").upper()):
                continue
            if ip and session.peer_ip != ip:
                continue
            self._close_session(session)
            closed += 1
        return closed

    def _close_session(self, session: EpiSession) -> None:
        if session.closed:
            return
        session.closed = True
        self.sessions.discard(session)
        if session.notification_task is not None:
            session.notification_task.cancel()
        if session.hb_task is not None:
            session.hb_task.cancel()
        cast_task = getattr(session.cast, "cast_task", None)
        if cast_task is not None and not cast_task.done():
            cast_task.cancel()
        try:
            session.writer.close()
        except Exception:  # noqa: BLE001
            pass
        session.log("EPI-CLOSED")
        if self.on_session_closed is not None:
            try:
                self.on_session_closed(session)
            except Exception as exc:  # noqa: BLE001
                self.log(f"on_session_closed en échec : {exc!r}")

    async def _on_frame(self, session: EpiSession, msg_type: int,
                        body: bytes) -> Optional[bytes]:
        session.log(f"msg type={msg_type} body={body[:80].hex()}"
                    f"{'…' if len(body) > 80 else ''} len={len(body)}")
        if msg_type == MSG_AUTH_REQ:
            reply = session.do_auth_request(body)
            if len(body) >= 17:
                session.qcqs = body[1:9] + session.last.get("qs", b"")
            return reply
        if msg_type == MSG_AUTH_CONFIRM:
            session.do_auth_confirm(body)
            if self.capex_probe and not session.capex_probed:
                session.capex_probed = True
                self._spawn(self._capex_probe(session))
            return None
        if msg_type == MSG_KSC_ERROR:
            session.log("KSC_ERROR reçu du téléphone")
            return None
        if msg_type == MSG_QUERY:
            reply = await self._on_query(session, body)
            if (reply and body[:2] == b"\x08\x01" and self.capex_resp):
                self._spawn(self._late_confirm(session))
            return reply
        reply = self._ptc_handle(session, bytes([msg_type]) + body)
        if reply is not None:
            return reply
        session.log(f"type EPI inconnu {msg_type}")
        return None

    def _ptc_handle(self, session: EpiSession,
                    payload: bytes) -> Optional[bytes]:
        """Trame PTC datatrans (ProtocolHeader) transportée par l'EPI.

        `[0]` b0 = (frameType<<4) | ((sessionId>>6)&0x0F) ; `[1]` b1 =
        ((sessionId&0x3F)<<2) | frag. DATA (frameType 0) : seq u16 BE, flags
        (0x04 = chiffré), puis soit clair, soit t u64 BE + AES-GCM (AppCipher,
        clé/IV/AAD = HMAC-SHA512(ksc, qcqs || t_be8)). CONTROL (frameType 1) :
        ackType u8 + seq u16 BE, en clair. On acquitte les DATA par un
        BLOCK_ACK (frameType 1, ackType 1) sinon le téléphone retransmet.
        """
        if len(payload) < 2:
            return None
        b0, b1 = payload[0], payload[1]
        version = (b0 >> 5) & 7
        frame_type = (b0 >> 4) & 1
        session_id = ((b0 & 0x0F) << 6) | ((b1 & 0xFC) >> 2)
        frag = b1 & 3
        if version != 0 or frag != 0:
            return None
        if frame_type == 1:
            ack = payload[2] if len(payload) > 2 else -1
            seq = int.from_bytes(payload[3:5], "big") if len(payload) >= 5 else -1
            session.log(f"PTC CONTROL session={session_id} ackType={ack} "
                        f"seq={seq} len={len(payload)}")
            return None
        if len(payload) < 4:
            return None
        seq = int.from_bytes(payload[2:4], "big")
        flag = payload[4] if len(payload) > 4 else 0
        plain: Optional[bytes] = None
        if flag & 0x04:
            if len(payload) >= 5 + 8 + 16 and session.ksc and session.qcqs:
                t = int.from_bytes(payload[5:13], "big")
                digest = hmac.new(session.ksc,
                                  session.qcqs + t.to_bytes(8, "big"),
                                  hashlib.sha512).digest()
                key, iv, aad = digest[:16], digest[16:28], digest[28:48]
                try:
                    plain = AESGCM(key).decrypt(iv, payload[13:], aad)
                except Exception as exc:  # noqa: BLE001
                    session.log(f"PTC déchiffrement ÉCHEC session={session_id} "
                                f"seq={seq} t={t}: {exc!r}")
            else:
                session.log("PTC chiffré sans ksc/qcqs — ignoré")
        else:
            plain = payload[5:] if len(payload) > 5 else b""
        if plain is not None:
            session.log(f"PTC DATA session={session_id} seq={seq} "
                        f"flag={flag:#04x} len={len(payload)} "
                        f"clair({len(plain)}o)={plain.hex()} "
                        f"txt={plain!r}")
        ack = bytes([0x10 | ((session_id >> 6) & 0x0F),
                     ((session_id & 0x3F) << 2) & 0xFC, 1,
                     (seq >> 8) & 0xFF, seq & 0xFF])
        session.log(f"PTC BLOCK-ACK session={session_id} seq={seq} {ack.hex()}")
        session.send_raw(tl.epi_frame(ack[0], ack[1:]))
        return None

    # ------------------------------------------------------- type 0 / Capex
    async def _on_query(self, session: EpiSession, body: bytes) -> Optional[bytes]:
        if body[:1] == b"\x20":
            await self._on_tl(session, body)
            return None
        if len(body) > 10 and body[0] == 0x04 and body[1] == 0x01:
            resp = self._af_accept_service_conn(session, body)
            if resp is not None:
                return tl.epi_frame(MSG_QUERY, resp)
            session.log(f"TYPE0 AF msg non traité len={len(body)} body={body[:160].hex()}")
            return None
        if len(body) > 1 and body[0] == 0x10 and body[1] in (0x01, 0x02):
            session.log(f"TYPE0 body={body[:120].hex()}"
                        f"{'…' if len(body) > 120 else ''} len={len(body)}")
            if body[1] == 0x02:
                ports = sorted({int(x) for x in re.findall(rb"\d{4,5}", body)
                                if 1024 < int(x) < 65535})
                session.log(f"PORT-REQUEST ports={ports}")
                for port in ports:
                    await self._spawn_channel_listener(port)
            if self.capex_probe and not session.capex_probed:
                session.capex_probed = True
                self._spawn(self._capex_probe(session))
        elif len(body) > 2 and body[0] == 0x08:
            decoded = capex_decode(body)
            detail = ""
            if decoded:
                if decoded["query_type"] in CAPEX_CHECKSUM_QTYPES:
                    detail += f" checksum={decoded.get('checksum')}"
                if decoded["msg_type"] == CAPEX_QUERY:
                    detail += f" filters={decoded.get('records')}"
                elif decoded.get("groups"):
                    detail += (" groups=" + str([
                        (g["app"], g["friendly"],
                         [a["profile_id"] for a in g["agents"]])
                        for g in decoded["groups"]]))
                if decoded.get("truncated"):
                    detail += " TRONQUE"
            session.log(f"CAPEX msgType={body[1]} queryType={body[2]}"
                        f" len={len(body)} body={body[:512].hex()}"
                        f"{'…' if len(body) > 512 else ''}{detail}")
            if body[1] == CAPEX_QUERY and self.capex_resp:
                groups = self._capex_reply_groups(decoded)
                if groups:
                    resp = capex_response(groups, query_type=body[2])
                    session.log(
                        f"CAPEX-RESPONSE ({len(groups)} groupe(s), "
                        f"{sum(len(g['agents']) for g in groups)} agent(s)) "
                        f"{resp[:200].hex()}")
                else:
                    resp = bytes.fromhex("080203000000000000")
                    session.log(f"CAPEX-RESPONSE (0 service) {resp.hex()}")
                return tl.epi_frame(MSG_QUERY, resp)
            if body[1] == CAPEX_RESPONSE and self.capex_resp:
                session.log(f"CAPEX-REPONSE du téléphone len={len(body)}")
                return tl.epi_frame(MSG_QUERY,
                                    b"\x08\x04" + struct.pack(">H", 1) + b"\x00")
        session.log(f"TYPE0 tag non traité {body[:1].hex() or '-'} len={len(body)} "
                    f"body={body[:160].hex()}{'…' if len(body) > 160 else ''}")
        if self.query_reply_mode == "none":
            return None
        out = (body if self.query_reply_mode == "echo"
               else bytes.fromhex(self.query_reply_mode))
        return tl.epi_frame(MSG_QUERY, out)

    def _af_accept_service_conn(self, session: EpiSession,
                                body: bytes) -> Optional[bytes]:
        """Accepte un ServiceConnectionRequest AF (EPI type 0 tag 0x04).

        BaseMessage `messageType=1` (d0.E) : remoteAgentId u16, localAgentId u16,
        profileId ';', nSessions u16, sessionIds u16[], channelId u16[],
        qos.type u8[], qos.classType u8[], payloadType u8[].
        Réponse `messageType=2` (rôles inversés) avec status 0 et les mêmes
        sessionIds, ce qui permet au téléphone d'ouvrir ses canaux OAF.
        """
        pos = 2
        remote = int.from_bytes(body[pos:pos + 2], "big")
        local = int.from_bytes(body[pos + 2:pos + 4], "big")
        pos += 4
        end = body.find(b";", pos)
        if end < 0:
            session.log("AF SC-REQUEST profileId non terminé")
            return None
        profile = body[pos:end].decode("utf-8", "replace")
        pos = end + 1
        n_sessions = int.from_bytes(body[pos:pos + 2], "big")
        pos += 2
        sessions = [int.from_bytes(body[pos + 2 * i:pos + 2 * i + 2], "big")
                    for i in range(n_sessions)]
        pos += 2 * n_sessions
        channels = [int.from_bytes(body[pos + 2 * i:pos + 2 * i + 2], "big")
                    for i in range(n_sessions)]
        session.log(f"AF SC-REQUEST remote={remote} local={local} "
                    f"profile={profile!r} sessions={sessions} "
                    f"channels={channels} len={len(body)}")
        resp = bytearray(b"\x04\x02")
        resp += local.to_bytes(2, "big")
        resp += remote.to_bytes(2, "big")
        resp += profile.encode("utf-8") + b";"
        resp += b"\x00"
        resp += len(sessions).to_bytes(2, "big")
        for sid in sessions:
            resp += sid.to_bytes(2, "big")
        session.log(f"AF SC-RESPONSE accepté {bytes(resp).hex()}")
        return bytes(resp)

    async def _capex_probe(self, session: EpiSession) -> None:
        try:
            await asyncio.sleep(self.capex_probe_delay)
            for hex_body in self.capex_probe_body:
                if session.closed:
                    return
                frame = tl.epi_frame(MSG_QUERY, bytes.fromhex(hex_body))
                session.send_raw(frame)
                session.log(f"CAPEX-PROBE envoyé {frame.hex()}")
                await asyncio.sleep(0.5)
        except (OSError, asyncio.CancelledError, ValueError):
            return

    async def _late_confirm(self, session: EpiSession) -> None:
        try:
            await asyncio.sleep(0.4)
            if session.closed:
                return
            frame = tl.epi_frame(MSG_QUERY,
                                 b"\x08\x04" + struct.pack(">H", 1) + b"\x00")
            session.send_raw(frame)
            session.log(f"CAPEX-CONFIRM envoyé {frame.hex()}")
        except (OSError, asyncio.CancelledError):
            return

    async def _spawn_channel_listener(self, port: int) -> None:
        if port in self._channel_servers:
            return
        try:
            server = await asyncio.start_server(self._channel_conn, "0.0.0.0", port)
        except OSError as exc:
            self.log(f"port canal {port} indisponible : {exc!r}")
            return
        self._channel_servers[port] = server
        self.log(f"écoute canal :{port}")

    async def _channel_conn(self, reader: asyncio.StreamReader,
                            writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername") or ("?", 0)
        self._channel_writers.add(writer)
        self.log(f"CANAL-CONNECTED {peer}")
        try:
            while await reader.read(65536):
                pass
        except (OSError, asyncio.CancelledError):
            pass
        finally:
            self._channel_writers.discard(writer)
            self.log(f"CANAL-CLOSED {peer}")
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------- canal TL
    async def _on_tl(self, session: EpiSession, body: bytes) -> None:
        if not session.qcqs:
            session.log("pas de qc/qs (auth non faite) — trame TL ignorée")
            return
        try:
            hdr, t, plain = tl.tl_decrypt(session.ksc, session.qcqs, body)
        except Exception as exc:  # noqa: BLE001 — trame corrompue : on ignore
            session.log(f"déchiffrement TL ÉCHEC: {exc!r}")
            return
        try:
            msg = tl.dbr_parse(plain)
        except Exception as exc:  # noqa: BLE001
            session.log(f"TL clair={plain.hex()} (parse DbrMsg échec: {exc!r})")
            return
        session.log(f"TL RECV hdr={hdr.hex()} t={t} {msg['msgType']} src={msg['src']} "
                    f"des={msg['localDes']} ids={msg['ids']} seq={msg['seq']} "
                    f"plen={len(msg['payload'])}")
        session.log(f"TL payload {msg['payload'][:400].decode('utf-8', 'replace')}")
        self._on_tl_frame(session, msg)

    def _on_tl_frame(self, session: EpiSession, msg: dict) -> None:
        src = msg["src"]
        session.peer_id = src
        did = src.upper()
        if did != session.device_id:
            session.device_id = did
            self._notify_peer(session.peer_ip, did, None)
        if not session.dbs_synced:
            session.dbs_synced = True
            try:
                session.send_topic_sync()
            except OSError as exc:
                session.log(f"topic sync échec : {exc!r}")
        self._databus(session, msg)
        self._synergy_hb_response(session, msg)
        if msg["msgType"] == tl.MSG_HELLO and not session.hello_sent:
            session.hello_sent = True
            try:
                session.send_hello()
            except OSError as exc:
                session.log(f"HELLO échec : {exc!r}")
            self._note_hello_name(session, msg)
        if self.synergy_hb_secs > 0 and session.hb_task is None:
            session.hb_task = asyncio.ensure_future(
                self._synergy_hb_loop(session))
        if (msg["msgType"] in (81, 82, tl.MSG_DBR_BROADCAST)
                and self.cast_autostart and not session.autostart_done):
            session.autostart_done = True
            if self.on_cast_trigger is not None:
                self.on_cast_trigger(session, "session")
        if (not session.connect_notified and session.peer_id
                and session.qcqs and session.dbs_synced):
            session.connect_notified = True
            self._notify_session_ready(session)

    def _notify_session_ready(self, session: EpiSession) -> None:
        """Session TL/databus prête (`qcqs`, `peer_id`, topic sync émis)."""
        session.log(f"SESSION-CONNECTEE device={session.device_id} "
                    f"name={session.device_name!r} ip={session.peer_ip}")
        if self.on_session_ready is None:
            return
        try:
            self.on_session_ready(session)
        except Exception as exc:  # noqa: BLE001
            self.log(f"on_session_ready en échec : {exc!r}")

    def _note_hello_name(self, session: EpiSession, msg: dict) -> None:
        try:
            obj = json.loads(msg["payload"].decode("utf-8"))
            name = (obj.get("mPayLoad") or {}).get("mDeviceName") or ""
        except (ValueError, UnicodeDecodeError, AttributeError):
            return
        if name:
            session.device_name = name
            self._notify_peer(session.peer_ip, session.device_id, name)

    def _notify_peer(self, ip: str, device_id: str, name: Optional[str]) -> None:
        if self.on_peer is None:
            return
        try:
            if name is None:
                self.on_peer(ip, device_id)
            else:
                self.on_peer(ip, device_id, name)
        except Exception as exc:  # noqa: BLE001
            self.log(f"on_peer en échec : {exc!r}")

    def _databus(self, session: EpiSession, msg: dict) -> None:
        payload = msg.get("payload") or b""
        if not payload.startswith(b"{"):
            return
        try:
            outer = json.loads(payload)
        except ValueError:
            return
        if isinstance(outer, dict) and "data_sync_msg_payload" in outer:
            self._data_sync(session, outer)
            return
        if not isinstance(outer, dict) or "dbs_msg_payload" not in outer:
            return
        body = outer.get("dbs_msg_payload")
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except ValueError:
                return
        kind = outer.get("dbs_msg_type")
        if kind == "msg_topic_sync" or (
                isinstance(body, dict) and isinstance(body.get("sub"), list)):
            subs = [t.get("dbs_topic_name") for t in (body.get("sub") or [])
                    if isinstance(t, dict)]
            pubs = [t.get("dbs_topic_name") for t in (body.get("pub") or [])
                    if isinstance(t, dict)]
            session.phone_sub = [t for t in subs if t]
            session.phone_pub = [t for t in pubs if t]
            session.log(f"téléphone : abonné à {len(session.phone_sub)} topics "
                        f"({', '.join(session.phone_sub)}), publie sur "
                        f"{len(session.phone_pub)} ({', '.join(session.phone_pub)})")
            if (TOPIC_CAST in session.phone_sub and session.autostart_done
                    and not session.cast_sub_retriggered
                    and self.on_cast_trigger is not None):
                session.cast_sub_retriggered = True
                self.on_cast_trigger(session, "abonnement Oplus_Cast")
            if (TOPIC_KEYMOUSE in session.phone_sub
                    and not session.kms_sub_retriggered
                    and self.on_kms_trigger is not None):
                session.kms_sub_retriggered = True
                self.on_kms_trigger(session, "abonnement Oplus_KeyMouseLink")
            if self.on_topic_sync is not None:
                try:
                    self.on_topic_sync(session)
                except Exception as exc:  # noqa: BLE001
                    self.log(f"on_topic_sync en échec : {exc!r}")
            return
        if isinstance(body, dict) and body.get("key") is not None:
            topic = ((outer.get("dbs_msg_topic") or {}).get("dbs_topic_name") or "")
            from_device = str(outer.get("dbs_msg_from_device") or "")
            if from_device and from_device.upper() == self.device_id.upper():
                return
            if self.on_databus is not None:
                try:
                    self.on_databus(session, topic, body, outer)
                except Exception as exc:  # noqa: BLE001 — le databus ne coupe pas la session
                    session.log(f"on_databus en échec : {exc!r}")

    def _data_sync(self, session: EpiSession, outer: dict) -> None:
        """`DataSyncMessage` (module 15001) : batterie/écran du téléphone.

        Le 17.x n'envoie plus `batteryInfo` sur le databus après la connexion :
        la batterie n'arrive que dans ces trames TL (`device_screen_status`,
        `batteryInfo`), toutes les quelques secondes. On la rejoue sur
        `Oplus_MacConnect` en clé `batteryInfo` (format du message natif :
        `type_from`, `batteryLevel`, `batteryCharging`, `deviceId`).
        """
        payload = outer.get("data_sync_msg_payload")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                return
        if not isinstance(payload, dict):
            return
        battery = payload.get("batteryInfo")
        if not isinstance(battery, dict):
            return
        did = (session.device_id or session.peer_id or "").upper()
        body = {"type_from": 100, **battery, "deviceId": did}
        value = json.dumps(body, separators=(",", ":"))
        if self.on_databus is not None:
            try:
                self.on_databus(session, "Oplus_MacConnect",
                                {"key": "batteryInfo", "value": value},
                                {"dbs_msg_from_device": did})
            except Exception as exc:  # noqa: BLE001
                session.log(f"data_sync battery en échec : {exc!r}")

    def _synergy_hb_response(self, session: EpiSession, msg: dict) -> None:
        pl = msg.get("payload") or b""
        if b"action.tv.synergy.heartbeat" not in pl or b"heartbeat.response" in pl:
            return
        try:
            body = json.loads(pl)
            inner = body["data_sync_msg_payload"]
            body["data_sync_msg_payload"] = inner.replace(
                "action.tv.synergy.heartbeat", "action.tv.synergy.heartbeat.response")
        except (ValueError, KeyError, TypeError):
            session.log("SYNERGY HB payload non-DataSyncMessage — pas de réponse")
            return
        try:
            t = session.send_dbr(tl.MSG_DATA,
                                 json.dumps(body, separators=(",", ":")).encode(),
                                 ids=[msg["src"]])
            session.log(f"SYNERGY HB-RESP action.tv.synergy.heartbeat.response "
                        f"t={t} -> {msg['src']}")
        except OSError as exc:
            session.log(f"SYNERGY HB-RESP échec : {exc!r}")

    async def _synergy_hb_loop(self, session: EpiSession) -> None:
        n = 0
        try:
            while not session.closed and not session.writer.is_closing():
                await asyncio.sleep(self.synergy_hb_secs)
                if session.closed or not session.qcqs or not session.peer_id:
                    return
                payload = json.dumps(HB_DATA_SYNC, separators=(",", ":")).encode()
                t = session.send_dbr(tl.MSG_DATA, payload, ids=[session.peer_id])
                n += 1
                if n == 1 or n % 30 == 0:  # 1 ligne / min au lieu de 1 / 2 s
                    session.log(f"TL HEARTBEAT 16005 heart_data_query t={t} n={n}")
        except (OSError, asyncio.CancelledError):
            return
