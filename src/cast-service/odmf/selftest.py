"""Preuves du plan de contrôle ODMF — vecteurs connus puis handshake complet.

    python3 odmf/selftest.py

(a) encadrement et chiffrement contre les vecteurs de `oconnect/protocol/odmf_proto.py`
    (préfixe u16 BE de `{"cmd":"ping"}` = `00 0e`, discriminant `{`/0x01, resync,
    layout `0x01 || 13 || IV(12) || CT+tag`) plus un vecteur AES-256-GCM figé ;
(b) ECDH P-256 + `VerifyClientIdentity` (le clair doit être l'`odmf_id` exact) ;
(c) handshake TCP complet à deux sockets contre `SignalingServer` branché sur
    `media.fake.FakeMediaSession` : appairage, SDP retenu jusqu'à `PairSuccess`,
    trames chiffrées après `PairSuccess`, `answer` + candidat, `interaction` ->
    `SET_PARAMETER`, `ROTATION` -> `DISPLAY_RESOLUTION`, stats -> `onCastSuccess`,
    `stop_mirror` -> `onCastEnd`.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from media.fake import FAKE_OFFER_SDP, FakeMediaFactory           # noqa: E402
from odmf import auth, commands, framing                     # noqa: E402
from odmf.auth import Identity                               # noqa: E402
from odmf.signaling import ControlConfig, SignalingServer    # noqa: E402

# Vecteur figé : clé 00..1f, meta = horodatage ms ASCII 13 o, IV 00..0b,
# clair `{"cmd":"ping"}` -> `0x01 || 13 || IV(12) || CT||tag(16)`.
AES_GCM_KAT_KEY = bytes(range(32))
AES_GCM_KAT_META = b"1731000000000"
AES_GCM_KAT_IV = bytes(range(12))
AES_GCM_KAT_HEX = (
    "0131373331303030303030303030000102030405060708090a0b"
    "3c20b576a1c7f839fd28f9ec93949491357610ea8bd872e8c877b7dd32de"
)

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
    print(("\nSELF-CHECK ODMF OK   " if ok else "\nSELF-CHECK ODMF ÉCHEC ")
          + f"({len(RESULTS)} vérifications, {sum(1 for r in RESULTS if r[0])} ok)")
    return 0 if ok else 1


# --------------------------------------------------------------------- (a) trames
def check_framing() -> None:
    section("(a) encadrement — vecteurs odmf_proto.py")
    payload = b'{"cmd":"ping"}'
    raw = framing.frame(payload)
    check(raw[:2] == b"\x00\x0e" and raw[2:] == payload,
          "framing u16 BE : 00 0e + 14 octets", raw[:2].hex())

    reader = framing.FrameReader()
    for offset in range(0, len(raw), 3):
        reader.feed(raw[offset:offset + 3])
    frames = []
    while True:
        popped = reader.pop()
        if popped is None:
            break
        frames.append(popped)
    check(frames == [payload], "trame coupée en 5 morceaux réassemblée",
          f"{len(frames)} trame(s)")

    reader = framing.FrameReader()
    reader.feed(b"\x00\x04junk" + framing.frame(payload))
    first = reader.pop()
    check(first == payload and reader.invalid == 1 and reader.resyncs == 1,
          "discriminant invalide rejeté + resynchronisation",
          f"invalid={reader.invalid} resyncs={reader.resyncs}")

    reader = framing.FrameReader()
    reader.feed(b"\x00\x02\xff\xfe")
    reader.pop()
    check(reader.invalid == 1 and len(reader.buf) <= 2,
          "début invalide isolé : tampon vidé (2 o gardés au plus)", f"{len(reader.buf)} o")

    check(framing.frame({"cmd": "ping"}) == raw, "dict -> JSON compact sans espace")
    try:
        framing.frame(b"x" * 70000)
        check(False, "trame > 0xffff refusée")
    except ValueError:
        check(True, "trame > 0xffff refusée (préfixe u16)")


def check_crypto() -> None:
    section("(a) chiffrement — layout §2.4 et vecteur AES-256-GCM figé")
    sealed = framing.seal(AES_GCM_KAT_KEY, b'{"cmd":"ping"}',
                          meta=AES_GCM_KAT_META, iv=AES_GCM_KAT_IV)
    check(sealed.hex() == AES_GCM_KAT_HEX, "vecteur AES-256-GCM figé",
          f"{len(sealed)} o")
    check(sealed[0:1] == b"\x01" and sealed[0:1] != b"{", "octet 0 = 0x01 (chiffré)")
    check(sealed[1:14] == AES_GCM_KAT_META, "octets 1..13 = meta 13 o (AAD)",
          sealed[1:14].decode())
    check(sealed[14:26] == AES_GCM_KAT_IV, "octets 14..25 = IV 12 o")
    check(len(sealed[26:]) == len(b'{"cmd":"ping"}') + 16,
          "octets 26.. = ciphertext + tag GCM 16 o", f"{len(sealed[26:])} o")

    plain, used_key = framing.unseal([AES_GCM_KAT_KEY], sealed)
    check(plain == b'{"cmd":"ping"}' and used_key == AES_GCM_KAT_KEY,
          "déchiffrement aller-retour 0x01||13||IV||CT")
    check(framing.is_encrypted(sealed) and not framing.is_encrypted(b'{"cmd":"x"}'),
          "is_encrypted distingue 0x01 de '{'")
    try:
        framing.unseal([os.urandom(32)], sealed)
        check(False, "clé étrangère -> InvalidTag")
    except ValueError:
        check(True, "clé étrangère -> InvalidTag")
    try:
        framing.seal(AES_GCM_KAT_KEY, b"x", meta=b"court")
        check(False, "meta != 13 octets refusée")
    except ValueError:
        check(True, "meta != 13 octets refusée")

    # 13 octets = horodatage ms ASCII
    meta = framing.timestamp_meta()
    check(len(meta) == 13 and meta.isdigit(), "timestamp_meta = 13 chiffres ASCII",
          meta.decode())


# ------------------------------------------------------------------ (b) auth ECDH
def check_auth() -> None:
    section("(b) auth — ECDH P-256, JSON d'identité, VerifyClientIdentity")
    pc = Identity.generate()
    phone = Identity.generate()

    info = pc.auth_info()
    check(list(info) == ["id", "public_key", "timestamp", "auth_version"],
          "JSON d'identité = id, public_key, timestamp, auth_version",
          ",".join(info))
    check(info["auth_version"] == 1 and isinstance(info["timestamp"], int),
          "auth_version = 1, timestamp entier")
    check(len(base64.b64decode(info["id"])) == 8, "odmf_id = 8 octets décodés")
    der = base64.b64decode(info["public_key"])
    check(der[:1] == b"\x30", "public_key = DER SubjectPublicKeyInfo",
          der[:4].hex())

    shared_pc = pc.shared_secret(phone.public_b64)
    shared_phone = phone.shared_secret(pc.public_b64)
    check(shared_pc == shared_phone and len(shared_pc) == 32,
          "ECDH P-256 : secret 32 o identique des deux côtés")

    # ce que fait le téléphone : chiffrer l'odmf_id du PC avec le secret partagé
    timestamp = str(framing.timestamp_meta().decode())
    iv, ciphertext = auth.encrypt(shared_phone, pc.odmf_id, timestamp.encode())
    verified = pc.verify_client_identity(phone.public_b64,
                                         base64.b64encode(iv).decode(),
                                         base64.b64encode(ciphertext).decode(),
                                         timestamp)
    check(verified == shared_pc, "VerifyClientIdentity rend le secret ECDH")
    try:
        pc.verify_client_identity(phone.public_b64,
                                  base64.b64encode(iv).decode(),
                                  base64.b64encode(ciphertext).decode(),
                                  str(int(timestamp) + 1))
        check(False, "mauvais id / mauvais AAD -> refus")
    except ValueError:
        check(True, "mauvais id / mauvais AAD -> refus")

    key = auth.make_odmf_key()
    check(len(key) == 32 and key != auth.make_odmf_key(), "odmf_key = 32 o aléatoires")

    parsed = commands.parse(json.dumps(info))
    check(parsed == info, "auth_info JSON relu à l'identique")


# ------------------------------------------------------- (c) handshake TCP complet
class RecordingEvents:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def emit(self, event: str, body=None) -> None:
        self.events.append((event, body or {}))

    def names(self) -> list[str]:
        return [name for name, _ in self.events]


class PhoneSocket:
    """Le téléphone vu par le serveur : deux sockets ODMF, auth ECDH, trames u16."""

    def __init__(self, identity: Identity, port: int, bus_id: str) -> None:
        self.identity = identity
        self.port = port
        self.bus_id = bus_id
        self.application_id = "oplus-cast"
        self.odmf_key: bytes | None = None
        self.framer = framing.FrameReader()
        self.transcript: list[tuple[bool, dict]] = []
        self.reader = None
        self.writer = None

    async def open(self) -> None:
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", self.port)

    def close(self) -> None:
        if self.writer is not None:
            self.writer.close()

    async def send(self, message: dict) -> None:
        body = framing.dumps(message)
        if self.odmf_key is not None and message.get("cmd") not in (
                "OdmfAuthResponse", "PairRequest", "ping"):
            body = framing.seal(self.odmf_key, body)
        self.writer.write(framing.frame(body))
        await self.writer.drain()

    async def recv(self, timeout: float = 5.0) -> tuple[bool, dict]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            payload = self.framer.pop()
            if payload is not None:
                encrypted = framing.is_encrypted(payload)
                plain = (framing.unseal([self.odmf_key], payload)[0]
                         if encrypted else payload)
                body = commands.parse(plain)
                self.transcript.append((encrypted, body))
                return encrypted, body
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError(f"{self.bus_id}: rien reçu ({len(self.transcript)} déjà)")
            chunk = await asyncio.wait_for(self.reader.read(65536), remaining)
            if not chunk:
                raise EOFError(f"{self.bus_id}: socket fermé")
            self.framer.feed(chunk)

    async def wait_for(self, key: str, value: str = "", timeout: float = 5.0):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            encrypted, body = await self.recv(max(0.05, deadline - loop.time()))
            if body.get(key) == value:
                return encrypted, body

    def commands_seen(self) -> list[str]:
        return [body.get("cmd") or commands.name(body) for _, body in self.transcript]

    async def authenticate(self, pc: Identity, phone_key: Identity) -> None:
        await self.send({"cmd": "ping"})
        encrypted, body = await self.wait_for("cmd", "OdmfAuthRequest")
        assert encrypted is False, "OdmfAuthRequest doit être en clair"
        assert body["auth_version"] == 1

        shared = phone_key.shared_secret(pc.public_b64)
        timestamp = str(framing.timestamp_meta().decode())
        iv, ciphertext = auth.encrypt(shared, pc.odmf_id, timestamp.encode())
        auth_info = {"public_key": phone_key.public_b64,
                     "iv": base64.b64encode(iv).decode(),
                     "encrypt_cipher": base64.b64encode(ciphertext).decode(),
                     "timestamp": timestamp,
                     "auth_version": 1}
        await self.send({"cmd": "OdmfAuthResponse",
                         "local_user_id": "1234",
                         "local_user_name": "phone",
                         "local_transportbus_id": self.bus_id,
                         "local_application_id": self.application_id,
                         "auth_info": json.dumps(auth_info)})

        encrypted, body = await self.wait_for("cmd", "AuthSuccess")
        assert encrypted is False, "AuthSuccess doit être en clair"
        inner = auth.decrypt(shared, base64.b64decode(body["iv"]),
                             base64.b64decode(body["encrypt_cipher"]),
                             body["timestamp"].encode())
        key_info = json.loads(inner)
        assert base64.b64decode(key_info["id"]) == pc.odmf_id, "id Echo"
        self.odmf_key = base64.b64decode(key_info["key"])
        assert len(self.odmf_key) == 32

    async def pair(self) -> None:
        await self.send({"cmd": "PairRequest"})
        encrypted, _ = await self.wait_for("cmd", "PairSuccess")
        assert encrypted is False, "PairSuccess doit être en clair"

    async def wait_send(self, send_type: str, timeout: float = 5.0) -> tuple:
        """Prochaine trame `send{type:...}` (offer/answer/candidate via `msg`)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            encrypted, body = await self.recv(max(0.05, deadline - loop.time()))
            if body.get("cmd") != "send":
                continue
            inner = commands.parse(body.get("msg")) if body.get("msg") else None
            if (inner or body).get("type") == send_type:
                return encrypted, body, inner

    async def wait_custom(self, command_name: str, timeout: float = 5.0) -> dict:
        """Prochaine `customBroadcast` portant ce `COMMAND`."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            _, body = await self.recv(max(0.05, deadline - loop.time()))
            if body.get("cmd") != "customBroadcast":
                continue
            inner = commands.parse(body["data"]["msg"])
            if commands.name(inner) == command_name:
                return inner

    async def drain(self, seconds: float = 0.25) -> None:
        """Lit tout ce qui est déjà arrivé, puis rend la main."""
        try:
            while True:
                await self.recv(timeout=seconds)
        except TimeoutError:
            return


async def check_signaling() -> None:
    section("(c) signalisation — handshake TCP complet sur le port éphémère")
    pc_identity = Identity.generate()
    phone_key = Identity.generate()
    factory = FakeMediaFactory()
    events = RecordingEvents()
    cfg = ControlConfig(port=0, host="127.0.0.1", fps=60)
    server = SignalingServer(factory=factory, cfg=cfg, identity=pc_identity,
                             events=events, log=lambda message: None)
    port = await server.start()
    check(port > 0, "serveur de signalisation à l'écoute", f"port {port}")

    applied = server.start_mirror({"deviceId": "dev-1", "phone_width": 1272,
                                   "phone_height": 2772, "image_quality": "auto",
                                   "audio_output_source": 0, "theme": "LIGHT"})
    check(applied["width"] == 1272 and applied["height"] == 2772,
          "/start_mirror mémorise la cible (1272x2772)", json.dumps(applied))

    video = PhoneSocket(pc_identity, port, "12345678")           # bus vidéo, 8 chiffres
    audio = PhoneSocket(pc_identity, port, "0000000123456")      # bus audio, 13 chiffres
    await video.open()
    await audio.open()
    await video.authenticate(pc_identity, phone_key)
    check(video.odmf_key is not None, "socket vidéo authentifié (odmf_key reçue)")
    await audio.authenticate(pc_identity, phone_key)
    check(len(server.sessions) == 1, "les 2 sockets appairés -> 1 session",
          f"{len(server.sessions)} session(s)")
    check(len(factory.sessions) == 1,
          "la fabrique de MediaSession a été appelée 1 fois",
          f"{len(factory.sessions)} session(s) média")
    media = factory.last()
    check("create_offer" in [call[0] for call in media.calls],
          "la MediaSession a reçu create_offer (bus initiateur)")
    # `SetVideoResolutionAndBitrate` doit précéder la négociation : la plage de débit
    # n'existe que dans la description locale (spec §4.4, docs/DIAGNOSTIC-VIDEO.md).
    names = [call[0] for call in media.calls]
    check(names[:2] == ["set_bitrate_range", "create_offer"],
          "set_bitrate_range AVANT create_offer", f"{names[:3]}")
    bitrate = media.calls[0]
    check(bitrate[1:] == (10000, 10000),
          "plage 2K imposee par /start_mirror (1272x2772)", f"{bitrate[1:]}")

    sdp_sent_before_pair = any(
        body.get("cmd") == "send" for _, body in video.transcript)
    check(not sdp_sent_before_pair,
          "aucun SDP émis avant PairSuccess (file d'attente)",
          f"{video.commands_seen()}")

    await video.pair()
    await audio.pair()
    pair_position = len(video.transcript) - 1
    check("PairSuccess" in video.commands_seen(), "PairSuccess reçu sur le bus vidéo",
          str(video.commands_seen()))

    offer_encrypted, _, offer_inner = await video.wait_send("offer")
    offer_position = len(video.transcript) - 1
    check(offer_position > pair_position, "SDP émis après PairSuccess (file vidée)",
          f"PairSuccess@{pair_position} offer@{offer_position}")
    check(offer_encrypted and offer_inner and offer_inner.get("type") == "offer",
          "send{type:offer,sdp} chiffré en 0x01 (msg = JSON en chaîne)",
          f"{len((offer_inner or {}).get('sdp', ''))} o de SDP")
    check(offer_inner.get("sdp") == FAKE_OFFER_SDP,
          "le SDP transmis est celui rendu par la MediaSession")

    candidate_encrypted, _, candidate_inner = await video.wait_send("candidate")
    check(candidate_encrypted and candidate_inner.get("id") == "0"
          and candidate_inner.get("label") == 0,
          "candidat ICE local : send{msg:{type:candidate,id,label,candidate}}",
          str(candidate_inner.get("candidate"))[:48])

    await video.drain(0.2)
    set_parameter = [commands.parse(body["data"]["msg"]) for _, body in video.transcript
                     if body.get("cmd") == "customBroadcast"
                     and commands.name(commands.parse(body["data"]["msg"])) == "SET_PARAMETER"]
    check(bool(set_parameter), "SET_PARAMETER envoyé après PairSuccess (§4.2)")
    first = set_parameter[0]
    check(first == {"COMMAND": "SET_PARAMETER", "width": 1272, "height": 2772,
                    "fps": 60, "rotatesWithContent": True,
                    "foldRotatesWithContent": False},
          "corps SET_PARAMETER exact", json.dumps(first))

    await video.send({"cmd": "send",
                      "msg": json.dumps({"type": "answer", "sdp": "v=0\r\nfake\r\n"})})
    await video.send({"cmd": "send", "type": "candidate", "id": "0", "label": 0,
                      "candidate": "candidate:1 1 udp 1 10.0.0.2 5000 typ host"})
    await asyncio.sleep(0.1)
    names = [call[0] for call in media.calls]
    check("set_remote_description" in names,
          "send{type:answer} -> MediaSession.set_remote_description", str(names))
    answer_call = next(call for call in media.calls
                      if call[0] == "set_remote_description")
    check(answer_call[1] == "answer", "type transmis = answer", answer_call[1])
    check("add_remote_candidate" in names,
          "send{type:candidate} -> MediaSession.add_remote_candidate")

    await video.send({"cmd": "customBroadcast", "data": {"msg": json.dumps(
        {"COMMAND": "interaction"})}})
    probe = await video.wait_custom("SET_PARAMETER")
    check(commands.name(probe) == "SET_PARAMETER",
          "interaction -> SET_PARAMETER immédiat (§4.2)")

    media.push_stats(frames=12)
    await asyncio.sleep(0.1)
    check("onCastSuccess" in events.names(),
          "première trame -> événement onCastSuccess", str(events.names()))

    await video.send({"cmd": "customBroadcast", "data": {"msg": json.dumps(
        {"COMMAND": "ROTATION", "rotation": 1})}})
    resolution = await video.wait_custom("DISPLAY_RESOLUTION")
    check(resolution == {"COMMAND": "DISPLAY_RESOLUTION", "width": 1272,
                         "height": 2772, "rotation": 90},
          "ROTATION 1 -> DISPLAY_RESOLUTION rotation 90 (§4.5)",
          json.dumps(resolution))

    await video.send({"cmd": "customBroadcast", "data": {"msg": json.dumps(
        {"COMMAND": "REMOTE_DISCONNECT", "error": "Source Release"})}})
    await asyncio.sleep(0.1)
    check("onCastEnd" in events.names(), "REMOTE_DISCONNECT -> onCastEnd",
          str(events.names()))
    check(media.closed is True, "MediaSession.close() appelé")

    stopped = server.stop_all_cast()
    check(stopped == {"closed": 0}, "stop_all_cast après fin de session",
          json.dumps(stopped))
    check(len(server.sessions) == 0, "session retirée du registre")

    video.close()
    audio.close()
    await server.stop()
    await asyncio.sleep(0.05)


def check_commands() -> None:
    section("(c) COMMAND — corps JSON exacts de la spec")
    check(set(commands.COMMANDS) == {
        "interaction", "SET_PARAMETER", "RECONFIG", "RECONFIG_ACK",
        "DISPLAY_RESOLUTION", "ROTATION", "SUB_MODE", "REMOTE_DISCONNECT",
        "SOURCE_STATUS", "PC_HARDWARE_INFO", "EXTENDED_VIDEO_CONFIG",
        "VIDEO_BITRATE_ANALYTICS"}, "12 COMMAND de la spec", str(len(commands.COMMANDS)))
    check(commands.reconfig(1272, 2772, 30) ==
          {"COMMAND": "RECONFIG", "width": 1272, "height": 2772, "fps": 30},
          "RECONFIG corps exact")
    check(commands.reconfig(-1, -1, -1) ==
          {"COMMAND": "RECONFIG", "width": 0, "height": 0, "fps": 0},
          "RECONFIG : max(x,0) sur w/h et fps=0 si ≤ 0 (§4.3)")
    check(commands.display_resolution(1272, 2772, 90) ==
          {"COMMAND": "DISPLAY_RESOLUTION", "width": 1272, "height": 2772,
           "rotation": 90}, "DISPLAY_RESOLUTION corps exact")
    check(commands.sub_mode(3, True) ==
          {"COMMAND": "SUB_MODE", "subMode": 3, "force": True}, "SUB_MODE corps exact")
    check(commands.remote_disconnect("bye") ==
          {"COMMAND": "REMOTE_DISCONNECT", "error": "bye"},
          "REMOTE_DISCONNECT corps exact")
    check(commands.command("SOURCE_STATUS", fold=1) ==
          {"COMMAND": "SOURCE_STATUS", "fold": 1}, "SOURCE_STATUS corps exact")
    check(commands.video_bitrate_analytics(500, 2000) ==
          {"COMMAND": "VIDEO_BITRATE_ANALYTICS",
           "data": {"min_video_bitrate": 500, "max_video_bitrate": 2000}},
          "VIDEO_BITRATE_ANALYTICS en kbps sous data{}")
    check(commands.extended_video_config(1272, 2772, 30, "H265") ==
          {"COMMAND": "EXTENDED_VIDEO_CONFIG",
           "data": {"video_width": 1272, "video_height": 2772,
                    "video_framerate": 30, "video_codec": "H265"}},
          "EXTENDED_VIDEO_CONFIG corps exact")
    hardware = {key: "x" for key in commands.HARDWARE_INFO_KEYS}
    hardware["hardware_acceleration"] = 1
    body = commands.pc_hardware_info(hardware)
    check(list(body["data"]) == list(commands.HARDWARE_INFO_KEYS),
          "PC_HARDWARE_INFO : 11 clés prouvées dans l'ordre §4.6a",
          str(len(body["data"])))
    try:
        commands.pc_hardware_info({**hardware, "inconnue": 1})
        check(False, "clé hors spec refusée dans PC_HARDWARE_INFO")
    except ValueError:
        check(True, "clé hors spec refusée dans PC_HARDWARE_INFO")
    check(commands.rotation_of_degrees(270) == 3, "270° -> quart de tour 3")
    check(commands.parse('{"cmd":"ping"}') == {"cmd": "ping"},
          "parse d'un JSON en chaîne")
    check(commands.parse('"{\\"cmd\\":\\"ping\\"}"') == {"cmd": "ping"},
          "parse du double encodage (msg en chaîne)")
    check(commands.parse("pas du json") is None, "parse d'un non-JSON -> None")


def main() -> int:
    check_framing()
    check_crypto()
    check_auth()
    check_commands()
    asyncio.run(check_signaling())
    return report()


if __name__ == "__main__":
    sys.exit(main())
