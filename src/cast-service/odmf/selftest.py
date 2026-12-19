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
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from media.fake import (FAKE_AUDIO_OFFER_SDP, FAKE_OFFER_SDP,   # noqa: E402
                       FakeMediaFactory)
from odmf import auth, commands, framing                     # noqa: E402
from odmf.auth import Identity                               # noqa: E402
from odmf.phone_client import PhoneSocket                   # noqa: E402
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

    applied = server.start_mirror({
        "deviceId": "dev-1", "phone_width": 1272, "phone_height": 2772,
        "image_quality": "auto", "audio_output_source": 0, "theme": "LIGHT",
        "component_name": "", "application_name": "", "cast_mode": 0,
        "welt_auto_hide": True, "show_front_windows": False,
        "shortcut_key": {"screen_control": "Alt+W"}, "notify_key": "nk",
        "mirage_from": 1, "main_window_bounds": {"x": 1, "y": 2, "width": 800,
                                                 "height": 600, "is_focus": True},
        "current_language": "fr-FR", "is_same_account": True, "version": "17.100.10"})
    check(applied["width"] == 1272 and applied["height"] == 2772,
          "/start_mirror mémorise la cible (1272x2772)", json.dumps(applied))
    check(cfg_fields_ok(server.cfg),
          "B13 : 11 clés ignorées de /start_mirror lues (app cast, mode, window bounds…)",
          f"comp={server.cfg.component_name!r} mode={server.cfg.cast_mode} "
          f"lang={server.cfg.current_language} bounds={server.cfg.main_window_bounds.get('width')}")
    check(server.cfg.shortcut_keys.get("screen_control") == "Alt+W",
          "shortcut_key de /start_mirror fusionnée dans cfg.shortcut_keys")

    video = PhoneSocket(pc_identity, port, "12345678")           # bus vidéo, 8 chiffres
    audio = PhoneSocket(pc_identity, port, "0000000123456")      # bus audio, 13 chiffres
    await video.open()
    await audio.open()
    await video.authenticate(pc_identity, phone_key)
    check(video.odmf_key is not None, "socket vidéo authentifié (odmf_key reçue)")
    await audio.authenticate(pc_identity, phone_key)
    check(len(server.sessions) == 1, "les 2 sockets appairés -> 1 session",
          f"{len(server.sessions)} session(s)")
    check(len(factory.sessions) == 2,
          "la fabrique de MediaSession a été appelée 2 fois (bus vidéo + bus audio)",
          f"{len(factory.sessions)} session(s) média")
    media, audio_media = factory.sessions
    check("create_offer" in [call[0] for call in media.calls],
          "la MediaSession vidéo a reçu create_offer (bus initiateur)")
    check(media.video_only is True,
          "T44/T48 : bus vidéo → offre vidéo seule (le tél 17.x est ONLY_VIDEO)")
    check(audio_media.audio_only is True and "create_offer" in
          [call[0] for call in audio_media.calls],
          "T48 : bus audio → MediaSession audio seule avec create_offer")
    check(not any(call[0] == "set_bitrate_range" for call in audio_media.calls),
          "T48 : aucune plage vidéo imposée à la session audio")
    # `SetVideoResolutionAndBitrate` doit précéder la négociation : la plage de débit
    # n'existe que dans la description locale (spec §4.4, docs/DIAGNOSTIC-VIDEO.md).
    names = [call[0] for call in media.calls]
    check(names[:2] == ["set_bitrate_range", "create_offer"],
          "set_bitrate_range AVANT create_offer", f"{names[:3]}")
    bitrate = media.calls[0]
    check(bitrate[1:] == (500, 2000),
          "plage 720p- imposée par la fenêtre (main_window_bounds 800x600)", f"{bitrate[1:]}")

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

    audio_offer_encrypted, _, audio_offer_inner = await audio.wait_send("offer")
    check(audio_offer_encrypted and audio_offer_inner
          and audio_offer_inner.get("type") == "offer"
          and audio_offer_inner.get("sdp") == FAKE_AUDIO_OFFER_SDP,
          "T48 : le bus audio reçoit sa propre offre audio seule chiffrée",
          f"{len((audio_offer_inner or {}).get('sdp', ''))} o")
    audio_candidate_encrypted, _, audio_candidate_inner = await audio.wait_send("candidate")
    check(audio_candidate_encrypted and audio_candidate_inner.get("id") == "audio0"
          and audio_candidate_inner.get("label") == 0,
          "T48 : candidat ICE audio local sur le bus audio",
          str(audio_candidate_inner.get("candidate"))[:48])

    await video.drain(0.2)
    set_parameter = [commands.parse(body["data"]["msg"]) for _, body in video.transcript
                     if body.get("cmd") == "customBroadcast"
                     and commands.name(commands.parse(body["data"]["msg"])) == "SET_PARAMETER"]
    check(bool(set_parameter), "SET_PARAMETER envoyé après PairSuccess (§4.2)")
    first = set_parameter[0]
    check(first == {"COMMAND": "SET_PARAMETER", "width": 720, "height": 1568,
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

    await audio.send({"cmd": "send",
                      "msg": json.dumps({"type": "answer", "sdp": "v=0\r\nfake-audio\r\n"})})
    await audio.send({"cmd": "send", "type": "candidate", "id": "audio0", "label": 0,
                      "candidate": "candidate:2 1 udp 1 10.0.0.2 5000 typ host"})
    await asyncio.sleep(0.1)
    audio_names = [call[0] for call in audio_media.calls]
    check("set_remote_description" in audio_names and
          "add_remote_candidate" in audio_names,
          "T48 : answer/candidat du bus audio routés vers la MediaSession audio",
          str(audio_names))
    audio_answer = next(call for call in audio_media.calls
                        if call[0] == "set_remote_description")
    check(audio_answer[1] == "answer" and "fake-audio" in audio_answer[2],
          "T48 : answer audio transmis à la session audio", audio_answer[2][:40])
    check(not any(call[0] == "set_remote_description" and "fake-audio" in str(call)
                  for call in media.calls),
          "T48 : answer audio n'est pas routé vers la session vidéo")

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
    check(media.closed is True and audio_media.closed is True,
          "MediaSession.close() appelé sur les sessions vidéo et audio")

    stopped = server.stop_all_cast()
    check(stopped == {"closed": 0}, "stop_all_cast après fin de session",
          json.dumps(stopped))
    check(len(server.sessions) == 0, "session retirée du registre")

    video.close()
    audio.close()
    await server.stop()
    await asyncio.sleep(0.05)

    # Sans /start_mirror : la résolution de repli 720x1568 (B6) sert de cible, donc
    # SET_PARAMETER valide + plage 720p- dans le SDP ; aucun 0x0.
    section("(c) sans /start_mirror — repli 720x1568 (B6) + MEDIA STATS au consult")
    factory2 = FakeMediaFactory()
    logs2: list[str] = []
    server2 = SignalingServer(factory=factory2,
                              cfg=ControlConfig(port=0, host="127.0.0.1", fps=60),
                              identity=Identity.generate(), events=RecordingEvents(),
                              log=logs2.append)
    port2 = await server2.start()
    video2 = PhoneSocket(Identity.generate(), port2, "12345678")
    audio2 = PhoneSocket(Identity.generate(), port2, "0000000123456")
    await video2.open()
    await audio2.open()
    await video2.authenticate(server2.identity, Identity.generate())
    await audio2.authenticate(server2.identity, Identity.generate())
    await video2.pair()
    await audio2.pair()
    await video2.drain(0.35)
    broadcasts = [commands.parse(body["data"]["msg"])
                  for _, body in video2.transcript
                  if body.get("cmd") == "customBroadcast"]
    targets = [b for b in broadcasts if commands.name(b) == "SET_PARAMETER"]
    check(bool(targets) and all(b.get("width") == 720 and b.get("height") == 1568
                                for b in targets),
          "sans /start_mirror : SET_PARAMETER 720x1568 (repli), jamais 0x0",
          str(targets[:1]))
    media2 = factory2.sessions[0]
    media2_calls = [call[0] for call in media2.calls]
    check(media2_calls[:2] == ["set_bitrate_range", "create_offer"]
          and media2.calls[0][1:] == (500, 2000),
          "sans /start_mirror : plage repli fenêtre 1280x720 (500..2000) AVANT create_offer",
          f"{media2.calls[:1]}")
    check(len(factory2.sessions) == 2
          and factory2.sessions[1].audio_only is True,
          "sans /start_mirror : la session audio est créée elle aussi")
    check(any("MEDIA STATS (consult t+0.05s)" in line for line in logs2),
          "B7 : MediaStats (frames/fps/bitrate) journalisés au consult",
          next((l for l in logs2 if "MEDIA STATS" in l), ""))
    check("create_offer" in media2_calls,
          "sans /start_mirror : la session média offre quand même (pas de crash)")
    video2.close()
    audio2.close()
    await server2.stop()
    await asyncio.sleep(0.05)

    # Repli désactivé (fallback 0) + sortie audio téléphone : aucun 0x0, vidéo seule.
    section("(c) repli désactivé + audio téléphone -> vidéo seule, aucun SET_PARAMETER 0x0")
    factory3 = FakeMediaFactory()
    server3 = SignalingServer(
        factory=factory3,
        cfg=ControlConfig(port=0, host="127.0.0.1", fps=60,
                          fallback_width=0, fallback_height=0, audio_output_source=1),
        identity=Identity.generate(), events=RecordingEvents(),
        log=lambda message: None)
    port3 = await server3.start()
    video3 = PhoneSocket(Identity.generate(), port3, "12345678")
    audio3 = PhoneSocket(Identity.generate(), port3, "0000000123456")
    await video3.open()
    await audio3.open()
    await video3.authenticate(server3.identity, Identity.generate())
    await audio3.authenticate(server3.identity, Identity.generate())
    await video3.pair()
    await audio3.pair()
    await video3.drain(0.3)
    broadcasts3 = [commands.parse(body["data"]["msg"])
                   for _, body in video3.transcript
                   if body.get("cmd") == "customBroadcast"]
    zero_targets = [b for b in broadcasts3
                    if commands.name(b) == "SET_PARAMETER" and b.get("width") == 0]
    check(not zero_targets, "repli désactivé : aucun SET_PARAMETER 0x0",
          str(zero_targets[:1]))
    media3 = factory3.last()
    check(len(factory3.sessions) == 1 and media3.video_only is True,
          "F13/T48 : audio_output_source=1 (téléphone) -> vidéo seule, pas de session audio")
    check(not any(call[0] == "set_bitrate_range" for call in media3.calls),
          "repli désactivé : aucune plage de débit imposée",
          str([c[0] for c in media3.calls]))
    video3.close()
    audio3.close()
    await server3.stop()
    await asyncio.sleep(0.05)

    # Extended Display (cast_mode=3) : vidéo seule même avec audio PC.
    cfg_ext = ControlConfig(port=0, host="127.0.0.1", cast_mode=3, audio_output_source=0)
    check(cfg_ext.wants_video_only() is True,
          "cast_mode=3 (Extended Display) -> video_only=True")
    cfg_audio = ControlConfig(port=0, host="127.0.0.1", force_video_only=False,
                              audio_output_source=0)
    check(cfg_audio.wants_video_only() is False,
          "CAST_VIDEO_ONLY=0 (force_video_only=False) -> m=audio réactivé en mode standard PC")
    cfg_audio_phone = ControlConfig(port=0, host="127.0.0.1", force_video_only=False,
                                    audio_output_source=1)
    check(cfg_audio_phone.wants_video_only() is True,
          "CAST_VIDEO_ONLY=0 + sortie téléphone -> vidéo seule malgré tout")
    check(ControlConfig(port=0, host="127.0.0.1").wants_audio() is True,
          "T48 : audio_output_source=0 (PC) -> bus audio actif par défaut")
    check(ControlConfig(port=0, host="127.0.0.1", audio_output_source=1).wants_audio() is False,
          "T48 : sortie téléphone -> pas d'offre audio")
    check(ControlConfig(port=0, host="127.0.0.1", cast_mode=3).wants_audio() is False,
          "T48 : Extended Display -> pas d'offre audio")
    check(ControlConfig(port=0, host="127.0.0.1", force_video_only=True).wants_audio() is False,
          "T48 : CAST_VIDEO_ONLY=1 -> pas d'offre audio")


async def _open_pair(server, port):
    phone_key = Identity.generate()
    video = PhoneSocket(server.identity, port, "12345678")
    audio = PhoneSocket(server.identity, port, "0000000123456")
    await video.open()
    await audio.open()
    await video.authenticate(server.identity, phone_key)
    await audio.authenticate(server.identity, phone_key)
    await video.pair()
    await audio.pair()
    return video, audio


async def check_restart_and_bitrate() -> None:
    section("(d) plage de débit — bounds vide + cible /start_mirror (repli 1280x720)")
    factory = FakeMediaFactory()
    logs: list[str] = []
    server = SignalingServer(factory=factory,
                             cfg=ControlConfig(port=0, host="127.0.0.1", fps=60),
                             identity=Identity.generate(), events=RecordingEvents(),
                             log=logs.append)
    port = await server.start()
    server.start_mirror({"deviceId": "dev-1272", "phone_width": 1272,
                         "phone_height": 2772, "image_quality": "auto"})
    video, audio = await _open_pair(server, port)
    await video.drain(0.1)
    media = factory.sessions[0]
    check(media.calls and media.calls[0][0] == "set_bitrate_range"
          and media.calls[0][1:] == (500, 2000),
          "bounds vide + cible /start_mirror 1272x2772 auto -> plage 500..2000",
          str(media.calls[:1]))
    check(any("repli 1280x720" in line for line in logs),
          "log 'repli 1280x720 (fenêtre inconnue)' présent",
          next((line for line in logs if "repli 1280x720" in line), ""))
    video.close()
    audio.close()
    await server.stop()
    await asyncio.sleep(0.05)

    section("(d) cap qualité — largeur cible plafonnée par le palier de la fenêtre")
    check(ControlConfig(width=1272, height=2772, image_quality="1080",
                        main_window_bounds={"width": 800, "height": 600}
                        ).target_resolution() == (720, 1568, False),
          "1080 + fenêtre 800x600 -> 720x1568")
    check(ControlConfig(width=1272, height=2772, image_quality="1080",
                        main_window_bounds={"width": 1920, "height": 1080}
                        ).target_resolution() == (1080, 2354, False),
          "1080 + fenêtre 1920x1080 -> 1080x2354")
    check(ControlConfig(width=1272, height=2772,
                        image_quality="1080").target_resolution() == (720, 1568, False),
          "1080 sans bounds -> 720x1568 (repli 1280x720)")
    check(ControlConfig(width=1272, height=2772, image_quality="auto",
                        main_window_bounds={"width": 800, "height": 600}
                        ).target_resolution() == (720, 1568, False),
          "auto + fenêtre 800x600 -> 720x1568")

    section("(d) erreur média — fermeture réelle + reprise auto bornée")
    restarts: list[dict] = []
    events = RecordingEvents()
    logs_r: list[str] = []
    factory_r = FakeMediaFactory()
    server_r = SignalingServer(factory=factory_r,
                               cfg=ControlConfig(port=0, host="127.0.0.1", fps=60),
                               identity=Identity.generate(), events=events,
                               log=logs_r.append,
                               on_restart=lambda params: restarts.append(params) or True,
                               restart_delays=(0.05,))
    port_r = await server_r.start()
    params = {"deviceId": "dev-restart", "phone_width": 1272,
              "phone_height": 2772, "image_quality": "auto"}
    server_r.start_mirror(params)
    video_r, audio_r = await _open_pair(server_r, port_r)
    media_r, audio_media_r = factory_r.sessions
    media_r.fail("connexion WebRTC en échec")
    await asyncio.sleep(0.15)
    check("onCastFailed" in events.names() and "onCastEnd" in events.names(),
          "erreur média : onCastFailed ET onCastEnd émis", str(events.names()))
    check(media_r.closed is True and audio_media_r.closed is True,
          "erreur média : pipelines vidéo ET audio fermés (close_media=True)")
    check(len(restarts) == 1 and restarts[0] == params,
          "erreur média : reprise auto avec les paramètres mémorisés",
          f"{len(restarts)} appel(s), phone_width="
          f"{restarts[0].get('phone_width') if restarts else '-'}")
    check(any("reprise auto" in line for line in logs_r),
          "log 'reprise auto' présent",
          next((line for line in logs_r if "reprise auto" in line), ""))
    check(server_r.sessions == [], "session retirée du registre après erreur")
    server_r.schedule_restart("encore")
    await asyncio.sleep(0.1)
    check(len(restarts) == 1,
          "borne des tentatives : aucune nouvelle reprise au-delà de restart_delays",
          f"{len(restarts)} appel(s)")
    video_r.close()
    audio_r.close()
    await server_r.stop()
    await asyncio.sleep(0.05)

    section("(d) stop_mirror annule une reprise en attente")
    restarts5: list[dict] = []
    factory5 = FakeMediaFactory()
    server5 = SignalingServer(factory=factory5,
                              cfg=ControlConfig(port=0, host="127.0.0.1", fps=60),
                              identity=Identity.generate(), events=RecordingEvents(),
                              log=lambda message: None,
                              on_restart=lambda params: restarts5.append(params) or True,
                              restart_delays=(0.2,))
    port5 = await server5.start()
    video5, audio5 = await _open_pair(server5, port5)
    factory5.sessions[0].fail("ICE en échec")
    await asyncio.sleep(0.05)
    server5.stop_mirror()
    await asyncio.sleep(0.3)
    check(not restarts5, "stop_mirror annule la reprise auto programmée", str(restarts5))
    video5.close()
    audio5.close()
    await server5.stop()
    await asyncio.sleep(0.05)

    section("(d) REMOTE_DISCONNECT n'entraîne aucune reprise")
    restarts6: list[dict] = []
    factory6 = FakeMediaFactory()
    server6 = SignalingServer(factory=factory6,
                              cfg=ControlConfig(port=0, host="127.0.0.1", fps=60),
                              identity=Identity.generate(), events=RecordingEvents(),
                              log=lambda message: None,
                              on_restart=lambda params: restarts6.append(params) or True,
                              restart_delays=(0.05,))
    port6 = await server6.start()
    video6, audio6 = await _open_pair(server6, port6)
    await video6.send({"cmd": "customBroadcast", "data": {"msg": json.dumps(
        {"COMMAND": "REMOTE_DISCONNECT", "error": "Source Release"})}})
    await asyncio.sleep(0.1)
    check(not restarts6,
          "REMOTE_DISCONNECT : aucune reprise auto déclenchée", str(restarts6))
    video6.close()
    audio6.close()
    await server6.stop()
    await asyncio.sleep(0.05)

    section("(d) plage de débit — fenêtre 1920x1080 et cap qualité")
    factory9 = FakeMediaFactory()
    logs9: list[str] = []
    server9 = SignalingServer(factory=factory9,
                              cfg=ControlConfig(port=0, host="127.0.0.1", fps=60),
                              identity=Identity.generate(), events=RecordingEvents(),
                              log=logs9.append)
    port9 = await server9.start()
    server9.start_mirror({"deviceId": "dev-9", "phone_width": 1272,
                          "phone_height": 2772, "image_quality": "auto",
                          "main_window_bounds": {"width": 1920, "height": 1080}})
    video9, audio9 = await _open_pair(server9, port9)
    await video9.drain(0.1)
    media9 = factory9.sessions[0]
    check(media9.calls and media9.calls[0][0] == "set_bitrate_range"
          and media9.calls[0][1:] == (500, 2000),
          "fenêtre 1920x1080 + auto -> cible 720 -> plage 500..2000 (pas 10 000)",
          str(media9.calls[:1]))
    check(any("palier de la cible 720x1568" in line for line in logs9),
          "log plage : palier de la cible (pas fenêtre brute)",
          next((line for line in logs9 if "palier de la cible" in line), ""))
    video9.close()
    audio9.close()
    await server9.stop()
    await asyncio.sleep(0.05)

    factory10 = FakeMediaFactory()
    server10 = SignalingServer(factory=factory10,
                               cfg=ControlConfig(port=0, host="127.0.0.1", fps=60),
                               identity=Identity.generate(), events=RecordingEvents(),
                               log=lambda message: None)
    port10 = await server10.start()
    server10.start_mirror({"deviceId": "dev-10", "phone_width": 1272,
                           "phone_height": 2772, "image_quality": "1080",
                           "main_window_bounds": {"width": 1920, "height": 1080}})
    video10, audio10 = await _open_pair(server10, port10)
    await video10.drain(0.1)
    media10 = factory10.sessions[0]
    check(server10.cfg.target_resolution() == (1080, 2354, False),
          "fenêtre 1920x1080 + image_quality 1080 -> cible 1080x2354",
          str(server10.cfg.target_resolution()))
    check(media10.calls and media10.calls[0][1:] == (10000, 10000),
          "cible 1080 -> plage du palier 1080p (cohérente avec la cible)",
          str(media10.calls[:1]))
    video10.close()
    audio10.close()
    await server10.stop()
    await asyncio.sleep(0.05)

    section("(d) reprise auto — escalade des délais et abandon après 3 tentatives")
    restarts7: list[dict] = []
    logs7: list[str] = []
    factory7 = FakeMediaFactory()
    server7 = SignalingServer(factory=factory7,
                              cfg=ControlConfig(port=0, host="127.0.0.1", fps=60),
                              identity=Identity.generate(), events=RecordingEvents(),
                              log=logs7.append,
                              on_restart=lambda params: restarts7.append(params) or True,
                              restart_delays=(0.05, 0.1, 0.15))
    port7 = await server7.start()
    server7.start_mirror({"deviceId": "dev-7", "phone_width": 1272,
                          "phone_height": 2772, "image_quality": "auto"})
    video7, audio7 = await _open_pair(server7, port7)
    factory7.sessions[0].fail("ICE en échec")
    check(await _wait_until(lambda: len(restarts7) >= 1),
          "reprise auto : tentative 1/3 déclenchée", str(len(restarts7)))
    check(await _wait_until(lambda: len(restarts7) >= 2),
          "reprise auto : tentative 2/3 déclenchée au délai suivant",
          str(len(restarts7)))
    check(await _wait_until(lambda: len(restarts7) >= 3),
          "reprise auto : tentative 3/3 déclenchée", str(len(restarts7)))
    check(await _wait_until(lambda: any("abandonnée" in line for line in logs7)),
          "reprise auto : abandonnée après 3 tentatives",
          next((line for line in logs7 if "abandonnée" in line), ""))
    await asyncio.sleep(0.2)
    check(len(restarts7) == 3, "exactement 3 tentatives (pas de boucle infinie)",
          str(len(restarts7)))
    video7.close()
    audio7.close()
    await server7.stop()
    await asyncio.sleep(0.05)

    section("(d) reprise auto — compteur conservé à la reconnexion, reset sur succès")
    restarts8: list[dict] = []
    logs8: list[str] = []
    factory8 = FakeMediaFactory()
    server8 = SignalingServer(factory=factory8,
                              cfg=ControlConfig(port=0, host="127.0.0.1", fps=60),
                              identity=Identity.generate(), events=RecordingEvents(),
                              log=logs8.append,
                              on_restart=lambda params: restarts8.append(params) or True,
                              restart_delays=(0.15, 0.2))
    port8 = await server8.start()
    server8.start_mirror({"deviceId": "dev-8", "phone_width": 1272,
                          "phone_height": 2772, "image_quality": "auto"})
    video8, audio8 = await _open_pair(server8, port8)
    factory8.sessions[0].fail("ICE en échec")
    await asyncio.sleep(0.05)
    video8.close()
    audio8.close()
    video8b, audio8b = await _open_pair(server8, port8)
    await asyncio.sleep(0.25)
    check(not restarts8,
          "nouvelle session : l'essai en attente est annulé (pas de relance), "
          "compteur conservé", str(restarts8))
    media8 = factory8.sessions[2]
    media8.fail("ICE en échec (2)")
    check(await _wait_until(lambda: len(restarts8) >= 1),
          "2e échec : reprise déclenchée", str(len(restarts8)))
    check(any("tentative 2/2" in line for line in logs8),
          "2e échec : tentative 2/2 (compteur conservé à travers la reconnexion)",
          next((line for line in logs8 if "tentative 2/2" in line), ""))
    video8b.close()
    audio8b.close()
    video8c, audio8c = await _open_pair(server8, port8)
    media8c = factory8.sessions[4]
    media8c.push_stats(frames=1)
    await asyncio.sleep(0.05)
    avant = len(logs8)
    media8c.fail("ICE en échec (3)")
    check(await _wait_until(
        lambda: any("tentative 1/2" in line for line in logs8[avant:])),
          "succès (1re trame) : compteur remis à zéro (retour tentative 1/2)",
          " | ".join(line for line in logs8[avant:] if "reprise auto" in line))
    video8c.close()
    audio8c.close()
    await server8.stop()
    await asyncio.sleep(0.05)


async def _wait_until(predicate, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.01)
    return predicate()


def cfg_fields_ok(cfg) -> bool:
    return (cfg.component_name == "" and cfg.application_name == ""
            and cfg.cast_mode == 0 and cfg.welt_auto_hide is True
            and cfg.show_front_windows is False and cfg.notify_key == "nk"
            and cfg.mirage_from == 1 and cfg.current_language == "fr-FR"
            and cfg.is_same_account is True and cfg.version == "17.100.10"
            and cfg.main_window_bounds.get("width") == 800)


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
    asyncio.run(check_restart_and_bitrate())
    return report()


if __name__ == "__main__":
    sys.exit(main())
