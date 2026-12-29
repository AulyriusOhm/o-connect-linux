"""Preuves du protocole `file_transfer` (canal B, JSON) sans ADB ni réseau.

    cd src/dsp-service && python3 selftest_filetransfer.py

Simule un téléphone 17.x qui répond aux `FileTransferCmdBody` du PC et vérifie
les constructions/parses 1001..3003, la requête liste async, le push 2001,
les événements et l'état `snapshot()`.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import urllib.parse

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from engine import filehttp as fh                                # noqa: E402
from engine import filetransfer as ft                           # noqa: E402
from engine.filetransfer import (                                # noqa: E402
    CMD_NAMES, FT_PLAY_FILE_ON_PC, FT_PLAY_FILE_ON_PC_CANCEL,
    FT_PLAY_FILE_ON_PC_DONE, FT_SEND_FILE_PREVIEW_TO_PC,
    FT_SEND_FILE_PREVIEW_TO_PC_DONE, FT_SEND_FILE_PREVIEW_TO_PC_FAIL,
    FT_SEND_FILE_TO_PC, FT_SEND_FILE_TO_PC_CANCEL, FT_SEND_FILE_TO_PC_DONE,
    FT_SEND_FILE_TO_PHONE, FT_SEND_FILE_TO_PHONE_CANCEL,
    FT_SEND_FILE_TO_PHONE_DONE, FileTransferError, FileTransferService,
    file_transfer_body, normalize_file_info, parse_file_transfer_body,
    transfer_file_info)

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
    print(("\nSELF-CHECK FILE_TRANSFER OK   " if ok
           else "\nSELF-CHECK FILE_TRANSFER ÉCHEC ")
          + f"({len(RESULTS)} vérifications, "
            f"{sum(1 for r in RESULTS if r[0])} ok)")
    return 0 if ok else 1


def expect_error(fn, label: str) -> None:
    try:
        fn()
    except FileTransferError as exc:
        check(True, label, str(exc)[:100])
        return
    else:
        check(False, label, "aucune exception")


def synergy_envelope(cmd_body, *, cmd_type: str = "file_transfer") -> dict:
    payload = (json.dumps(cmd_body, separators=(",", ":"))
               if isinstance(cmd_body, (dict, list)) else cmd_body)
    return {
        "category": "synergy", "msg_type": "cmd",
        "msg_body": {"cmd_type": cmd_type, "cmd_body": payload,
                     "cmd_value": -1},
        "noncestr": 1797587313000, "signature": 268435455,
        "src_role": "synergy", "timestamp": 1797587313000,
    }


def check_construction() -> None:
    section("(a) FileTransferCmdBody / TransferFileInfo : clés exactes")
    check(CMD_NAMES[1001] == "SEND_FILE_PREVIEW_TO_PC"
          and CMD_NAMES[1002] == "SEND_FILE_PREVIEW_TO_PC_DONE"
          and CMD_NAMES[1003] == "SEND_FILE_PREVIEW_TO_PC_FAIL"
          and CMD_NAMES[1004] == "SEND_FILE_TO_PC"
          and CMD_NAMES[1005] == "SEND_FILE_TO_PC_CANCEL"
          and CMD_NAMES[1006] == "SEND_FILE_TO_PC_DONE"
          and CMD_NAMES[2001] == "SEND_FILE_TO_PHONE"
          and CMD_NAMES[2002] == "SEND_FILE_TO_PHONE_CANCEL"
          and CMD_NAMES[2003] == "SEND_FILE_TO_PHONE_DONE"
          and CMD_NAMES[3001] == "PLAY_FILE_ON_PC"
          and CMD_NAMES[3002] == "PLAY_FILE_ON_PC_CANCEL"
          and CMD_NAMES[3003] == "PLAY_FILE_ON_PC_DONE",
          "table des 12 codes mCmd (bytecode 17.20.11)")

    info = transfer_file_info("cat.jpg", 4321, "deadbeef", "content://cat", "aW1n")
    check(info == {"fileName": "cat.jpg", "fileSize": 4321,
                   "file_md5": "deadbeef", "fileUri": "content://cat",
                   "img_base64": "aW1n"},
          "TransferFileInfo : 5 clés @SerializedName", json.dumps(info))
    norm = normalize_file_info({"fileName": "a.mp4", "fileSize": "999",
                                "file_md5": "x", "fileUri": "u",
                                "img_base64": "", "extraKey": 7})
    check(norm["fileSize"] == 999 and norm["extraKey"] == 7,
          "normalize_file_info : fileSize chaîne -> int, extras conservés")
    expect_error(lambda: normalize_file_info("pas un objet"),
                 "TransferFileInfo non objet -> FileTransferError")
    expect_error(lambda: normalize_file_info({"fileSize": "abc"}),
                 "fileSize non entier -> FileTransferError")
    expect_error(lambda: normalize_file_info({"fileName": 12}),
                 "fileName non chaîne -> FileTransferError")

    b1001 = file_transfer_body(FT_SEND_FILE_PREVIEW_TO_PC, x=120, y=340,
                               cast_width=1272, cast_height=2772,
                               file_type="image", session_code="s1")
    expected_keys = {"cmd", "fileType", "fileNum", "leftnum", "point_x",
                     "point_y", "castwidth", "castheight", "fileServerIp",
                     "fileServerPort", "sessionCode", "reason", "files"}
    check(set(b1001) == expected_keys
          and b1001["cmd"] == 1001 and b1001["point_x"] == 120
          and b1001["point_y"] == 340 and b1001["castwidth"] == 1272
          and b1001["castheight"] == 2772,
          "1001 : clés FileTransferCmdBody exactes", json.dumps(b1001))
    check(b1001["fileType"] == "image" and b1001["fileNum"] == 0
          and b1001["files"] == [] and b1001["sessionCode"] == "s1",
          "1001 : champs point/type/session propagés")

    b2001 = file_transfer_body(
        FT_SEND_FILE_TO_PHONE, files=[info], file_type="image", left_num=2,
        file_server_ip="192.168.42.71", file_server_port=7236,
        session_code="sess-1", x=5, y=6, cast_width=100, cast_height=200)
    check(b2001["fileNum"] == 1 and b2001["leftnum"] == 2
          and b2001["fileServerIp"] == "192.168.42.71"
          and b2001["fileServerPort"] == 7236
          and b2001["files"][0]["fileName"] == "cat.jpg",
          "2001 : fileServerIp/Port + files[0] + fileNum/leftnum")
    pos = file_transfer_body(FT_SEND_FILE_TO_PHONE, files=[info], position={
        "x": 10, "y": 20, "width": 30, "height": 40})
    check(pos.get("filePosition") == {"x": 10, "y": 20, "width": 30,
                                      "height": 40},
          "filePosition inclus quand fourni")
    check("filePosition" not in b1001, "filePosition absent sinon")

    parsed = parse_file_transfer_body(json.dumps(b2001, separators=(",", ":")))
    check(parsed["cmd"] == 2001 and parsed["cmd_name"] == "SEND_FILE_TO_PHONE"
          and parsed["fileServerIp"] == "192.168.42.71"
          and parsed["fileServerPort"] == 7236
          and parsed["files"][0]["fileSize"] == 4321
          and parsed["fileNum"] == 1 and parsed["leftnum"] == 2,
          "parse 2001 : tous les champs normalisés", json.dumps(parsed)[:140])
    check(parse_file_transfer_body(json.dumps(b1001).encode())["point_x"] == 120,
          "parse accepte bytes UTF-8")
    check(parse_file_transfer_body({"cmd": "1002", "files": []})["cmd"] == 1002,
          "parse accepte cmd numérique en chaîne")
    check(parse_file_transfer_body({"cmd": 9999})["cmd_name"] == "UNKNOWN_9999",
          "code inconnu toléré en lecture (UNKNOWN_9999)")
    expect_error(lambda: parse_file_transfer_body(""),
                 "corps vide -> FileTransferError")
    expect_error(lambda: parse_file_transfer_body("{pas du json"),
                 "JSON invalide -> FileTransferError")
    expect_error(lambda: parse_file_transfer_body({"fileType": "image"}),
                 "champ cmd absent -> FileTransferError")
    expect_error(lambda: parse_file_transfer_body({"cmd": "x"}),
                 "cmd non entier -> FileTransferError")
    expect_error(lambda: parse_file_transfer_body({"cmd": 1002, "files": {}}),
                 "files non liste -> FileTransferError")
    expect_error(lambda: parse_file_transfer_body(
        {"cmd": 1002, "files": [{"fileSize": "zz"}]}),
        "files[].fileSize invalide -> FileTransferError")
    expect_error(lambda: file_transfer_body(1001, position="x"),
                 "filePosition non objet -> FileTransferError")
    expect_error(lambda: file_transfer_body(1001, file_num="x"),
                 "file_num invalide -> FileTransferError")


def check_list_and_push() -> None:
    section("(b) PC ↔ faux tél : 1001 -> 1002 (mFiles), 2001, événements")
    sent: list[dict] = []
    events: list[tuple[str, dict]] = []
    logs: list[str] = []

    def fake_phone(text: str) -> int:
        body = json.loads(text)
        sent.append(body)
        if body["cmd"] == FT_SEND_FILE_PREVIEW_TO_PC:
            reply = file_transfer_body(
                FT_SEND_FILE_PREVIEW_TO_PC_DONE, file_type="image",
                files=[transfer_file_info("img1.jpg", 100, "md5a",
                                          "content://img1", ""),
                       transfer_file_info("img2.png", 200, "md5b",
                                          "content://img2", "aGk=")])
            service.handle_synergy_message(synergy_envelope(reply))
        return 1

    service = FileTransferService(send=fake_phone, log=logs.append,
                                  on_event=lambda e, b: events.append((e, b)))

    async def run_list() -> dict:
        return await service.request_list(
            x=120, y=340, cast_width=1272, cast_height=2772,
            file_type="image", timeout=1.0)

    reply = asyncio.run(run_list())
    check(len(sent) == 1 and sent[0]["cmd"] == 1001
          and sent[0]["point_x"] == 120 and sent[0]["point_y"] == 340
          and sent[0]["castwidth"] == 1272 and sent[0]["castheight"] == 2772
          and sent[0]["fileType"] == "image",
          "1001 émis avec point/cast/type", json.dumps(sent[0])[:160])
    check(reply["cmd"] == 1002 and len(reply["files"]) == 2
          and reply["files"][0]["fileName"] == "img1.jpg"
          and reply["files"][1]["fileSize"] == 200,
          "réponse 1002 : files parsés (nom/taille)", json.dumps(reply)[:120])
    check(service.files == reply["files"] and service.file_type == "image"
          and service.last_list is not None
          and service.last_position == {"point_x": 120, "point_y": 340,
                                        "castwidth": 1272,
                                        "castheight": 2772},
          "état : files/file_type/last_list/last_position")
    check(any(e == "filetransfer" and b.get("direction") == "out"
              and b.get("cmd") == 1001 for e, b in events)
          and any(e == "filetransfer" and b.get("direction") == "in"
                  and b.get("cmd") == 1002 and len(b.get("files") or []) == 2
                  for e, b in events),
          "événements socle out 1001 + in 1002")
    check(any("file_transfer SEND 1001" in line for line in logs)
          and any("file_transfer RECV 1002" in line for line in logs),
          "journal SEND 1001 / RECV 1002")

    # 1002 non sollicité (pas de requête en attente) : état mis à jour
    unsolicited = file_transfer_body(FT_SEND_FILE_PREVIEW_TO_PC_DONE,
                                     file_type="video",
                                     files=[transfer_file_info("v.mp4", 5)])
    service.handle_cmd_body(json.dumps(unsolicited))
    snap = service.snapshot()
    check(snap["file_type"] == "video" and len(snap["files"]) == 1
          and snap["unsolicited_lists"] == 1,
          "1002 non sollicité : état + compteur unsolicited", str(snap)[:120])
    check(service.handle_synergy_message(synergy_envelope(
        {"cmd": 1}, cmd_type="screen_status")) is None,
          "handle_synergy_message ignore une autre cmd Synergy")

    # push 2001 + suivi 2002/2003
    f = transfer_file_info("doc.pdf", 2048, "md5d", "content://doc", "")
    push = service.push_file_to_phone(
        f, file_server_ip="192.168.42.71", file_server_port=7236,
        file_type="doc", session_code="push-1", left_num=3)
    last = sent[-1]
    check(last["cmd"] == 2001 and last["fileServerIp"] == "192.168.42.71"
          and last["fileServerPort"] == 7236
          and last["files"][0]["fileName"] == "doc.pdf"
          and last["files"][0]["fileSize"] == 2048
          and last["leftnum"] == 3 and last["sessionCode"] == "push-1",
          "2001 push_file_to_phone : fileServerIp/Port + files[0]")
    check(len(service.outgoing_pushes) == 1
          and service.outgoing_pushes[0]["cmd"] == 2001,
          "outgoing_pushes alimenté")
    check(push["cmd"] == FT_SEND_FILE_TO_PHONE and
          any(b.get("cmd") == 2001 and b.get("direction") == "out"
              for e, b in events if e == "filetransfer"),
          "événement out 2001 émis")

    cancel = service.send_file_to_phone_cancel(session_code="push-1",
                                               reason="user")
    done = service.send_file_to_phone_done(session_code="push-1")
    phone_cancel = file_transfer_body(FT_SEND_FILE_TO_PHONE_CANCEL,
                                      session_code="push-1", reason="user")
    phone_done = file_transfer_body(FT_SEND_FILE_TO_PHONE_DONE,
                                    session_code="push-1")
    service.handle_synergy_message(synergy_envelope(phone_cancel))
    check(service.outgoing_pushes[0].get("status") == "cancelled"
          and cancel["cmd"] == 2002 and done["cmd"] == 2003
          and sent[-2]["cmd"] == 2002 and sent[-1]["cmd"] == 2003,
          "2002/2003 : envois + statut outgoing push mis à jour")
    service.handle_synergy_message(synergy_envelope(phone_done))


def check_failures() -> None:
    section("(c) 1003, timeout, canal non câblé")
    sent: list[dict] = []

    def phone_fail(text: str) -> int:
        body = json.loads(text)
        sent.append(body)
        if body["cmd"] == FT_SEND_FILE_PREVIEW_TO_PC:
            reply = file_transfer_body(FT_SEND_FILE_PREVIEW_TO_PC_FAIL,
                                       reason="permission refusée")
            service.handle_synergy_message(synergy_envelope(reply))
        return 1

    service = FileTransferService(send=phone_fail)

    async def run_fail() -> None:
        await service.request_list(x=0, y=0, timeout=1.0)

    try:
        asyncio.run(run_fail())
    except FileTransferError as exc:
        check("1003" in str(exc) and "permission refusée" in str(exc),
              "1003 -> request_list lève FileTransferError avec reason", str(exc))
    else:
        check(False, "1003 -> request_list lève FileTransferError")
    check(service.snapshot()["pending_lists"] == 0
          and service.last_failed is not None,
          "1003 : pending vidé + last_failed enregistré")
    check(sent[-1]["cmd"] == 1001, "1001 émis avant 1003")

    slow = FileTransferService(send=lambda _text: 1)

    async def run_timeout() -> None:
        await slow.request_list(timeout=0.05)

    try:
        asyncio.run(run_timeout())
    except FileTransferError as exc:
        check("1002 non reçu" in str(exc),
              "timeout court -> FileTransferError explicite", str(exc))
    else:
        check(False, "timeout court -> FileTransferError")
    check(slow.snapshot()["pending_lists"] == 0,
          "timeout : future retiré des pending")

    offline = FileTransferService(send=lambda _text: 0)
    try:
        asyncio.run(offline.request_list(timeout=0.1))
    except FileTransferError as exc:
        check("WSS" in str(exc) and not offline.history
              and offline.snapshot()["pending_lists"] == 0,
              "1001 sans client : erreur WSS immédiate, sans attente ni événement")
    else:
        check(False, "1001 sans client refusé")

    no_send = FileTransferService()
    expect_error(lambda: no_send.send_list_request(x=0, y=0),
                 "sans callback send -> FileTransferError")
    check(no_send.snapshot()["history_count"] == 0,
          "sans callback send : rien d'enregistré")

    broken = FileTransferService(send=lambda _text: 1,
                                 on_event=lambda _e, _b: 1 / 0,
                                 log=lambda _m: None)
    check(broken.send_list_request(x=1, y=2)["cmd"] == 1001,
          "on_event en échec n'interrompt pas l'envoi")


def check_incoming_and_play() -> None:
    section("(d) tél→PC 1004/1005/1006, 3001/3002/3003, send_cmd")
    sent: list[dict] = []
    events: list[tuple[str, dict]] = []
    service = FileTransferService(
        send=lambda text: sent.append(json.loads(text)) or 1,
        on_event=lambda e, b: events.append((e, b)), max_history=3)

    f1 = transfer_file_info("photo.heic", 5000, "md5p",
                            "content://media/1", "aW1n")
    body_1004 = file_transfer_body(
        FT_SEND_FILE_TO_PC, files=[f1], file_type="image", session_code="pc1",
        x=11, y=22, cast_width=1080, cast_height=2400)
    parsed = service.handle_synergy_message(synergy_envelope(body_1004))
    check(parsed["cmd"] == 1004 and parsed["cmd_name"] == "SEND_FILE_TO_PC"
          and service.incoming_files == [f1],
          "1004 tél→PC : incoming_files + parse", json.dumps(parsed)[:120])
    check(any(b.get("cmd") == 1004 and b.get("direction") == "in"
              for e, b in events if e == "filetransfer"),
          "événement in 1004 émis")

    done_1006 = service.send_file_to_pc_done(session_code="pc1")
    cancel_1005 = service.send_file_to_pc_cancel(session_code="pc2",
                                                 reason="stop")
    fail_1003 = service.send_list_failed(reason="nope")
    check(done_1006["cmd"] == 1006 and cancel_1005["cmd"] == 1005
          and fail_1003["cmd"] == 1003
          and [b["cmd"] for b in sent[-3:]] == [1006, 1005, 1003],
          "1006/1005/1003 construits et émis")
    service.handle_cmd_body(file_transfer_body(FT_SEND_FILE_TO_PC_CANCEL,
                                               session_code="pc2"))
    check(service.last_cancel is not None
          and service.last_cancel["sessionCode"] == "pc2",
          "1005 entrant -> last_cancel")

    body_3001 = file_transfer_body(
        FT_PLAY_FILE_ON_PC, files=[transfer_file_info("film.mp4", 9000,
                                                      "md5f",
                                                      "content://film", "")],
        file_type="video", session_code="play-1")
    service.handle_synergy_message(synergy_envelope(body_3001))
    check(len(service.play_requests) == 1
          and service.play_requests[0]["files"][0]["fileName"] == "film.mp4",
          "3001 tél→PC : play_requests enregistré")
    done_3003 = service.send_play_file_on_pc_done(session_code="play-1")
    cancel_3002 = service.send_play_file_on_pc_cancel(session_code="play-1")
    check(done_3003["cmd"] == 3003 and cancel_3002["cmd"] == 3002
          and sent[-2]["cmd"] == 3003 and sent[-1]["cmd"] == 3002,
          "3002/3003 émis par le PC")
    service.handle_cmd_body(file_transfer_body(FT_PLAY_FILE_ON_PC_DONE,
                                               session_code="play-1"))
    check(service.last_done is not None
          and service.last_done["cmd"] == 3003,
          "3003 entrant -> last_done")
    service.push_file_to_phone(f1, file_server_ip="127.0.0.1",
                               file_server_port=7236, session_code="x")
    cancel2002 = service.send_file_to_phone_cancel(session_code="x",
                                                   reason="r")
    generic = service.send_cmd(FT_SEND_FILE_TO_PHONE_DONE, session_code="x")
    check(cancel2002["cmd"] == 2002 and generic["cmd"] == 2003
          and service.outgoing_pushes[0]["status"] == "cancelled",
          "2002/2003 : wrapper met le statut push à cancelled, send_cmd générique")

    snap = service.snapshot()
    check(snap["history_count"] == 3 and len(service.history) == 3,
          "historique borné à max_history=3", str(snap["history_count"]))
    check(snap["last_list"] is None and snap["incoming_files"] == [f1]
          and len(snap["play_requests"]) == 1
          and len(snap["outgoing_pushes"]) == 1
          and snap["pending_lists"] == 0,
          "snapshot() : état JSON-sérialisable complet",
          json.dumps(snap)[:160])
    check(json.loads(json.dumps(snap)) == snap,
          "snapshot() sérialisable JSON sans perte")


# ------------------------------------------------ T39 : serveur HTTP de fichiers
async def _http_request(port: int, method: str, target: str, *,
                        body: bytes = b"",
                        headers: dict | None = None) -> tuple[int, dict, bytes]:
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


async def _wait(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.01)
    return bool(predicate())


def _md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


async def check_file_http() -> None:
    section("(e) T39 serveur HTTP de fichiers : download, Range/HEAD, upload, MD5")
    check(fh.sanitize_filename("../../etc/passwd") == "passwd"
          and fh.sanitize_filename("..\\..\\win\\evil.txt") == "evil.txt"
          and fh.sanitize_filename("a\x00b\n.txt") == "ab.txt"
          and fh.sanitize_filename("") == "fichier.bin",
          "sanitize_filename : basename, contrôle, repli")
    check(fh.parse_range("bytes=0-0", 10) == (0, 0)
          and fh.parse_range("bytes=5-", 10) == (5, 9)
          and fh.parse_range("bytes=8-99", 10) == (8, 9)
          and fh.parse_range("bytes=-3", 10) == (7, 9)
          and fh.parse_range("bytes=zz", 10) is None
          and fh.parse_range("bytes=0-1,4-5", 10) is None,
          "parse_range : plage, ouverte, bornée, suffixe, invalide ignoré")

    tmpdir = tempfile.mkdtemp(prefix="dsp-filehttp-selftest-")
    recv_dir = os.path.join(tmpdir, "recv")
    payload = bytes((i * 7 + (i >> 3)) & 0xFF for i in range(200_000))
    src_path = os.path.join(tmpdir, "source 1.bin")
    with open(src_path, "wb") as handle:
        handle.write(payload)
    src_md5 = _md5(payload)
    events: list[tuple[str, dict]] = []
    logs: list[str] = []
    server = fh.FileHttpServer(
        host="127.0.0.1", port=0, public_ip="127.0.0.1",
        recv_dir=recv_dir, max_upload_bytes=1_000_000,
        log=logs.append, on_event=lambda e, b: events.append((e, b)))
    port = await server.start()
    check(port > 0 and server.running and server.endpoint() == ("127.0.0.1", port)
          and os.path.isdir(recv_dir),
          "FileHttpServer.start : port lié, recv_dir créé", str(port))
    try:
        reg = server.register_download(src_path, session_code="s1")
        url_path = urllib.parse.urlsplit(reg["url"]).path
        check(reg["name"] == "source 1.bin" and reg["size"] == len(payload)
              and reg["md5"] == src_md5
              and reg["url"].startswith(f"http://127.0.0.1:{port}/file/")
              and urllib.parse.quote("source 1.bin", safe="") in reg["url"]
              and reg["state"] == "pending",
              "register_download : token, URL, nom, taille, MD5", reg["url"])
        status, hdrs, body = await _http_request(port, "GET", url_path)
        check(status == 200 and body == payload
              and hdrs.get("content-length") == str(len(payload))
              and hdrs.get("accept-ranges") == "bytes"
              and hdrs.get("x-file-md5") == src_md5
              and hdrs.get("etag") == f'"{src_md5}"'
              and hdrs.get("content-disposition", "").startswith(
                  "attachment; filename*=UTF-8''")
              and hdrs.get("content-type") == "application/octet-stream",
              "GET /file/<token> : 200 + octets + en-têtes (md5/range/etag)")
        state = server.downloads[reg["token"]]
        check(state["state"] == "done" and state["bytesSent"] == len(payload)
              and state["requests"] == 1
              and any(e == "download" and b["state"] == "done"
                      for e, b in events),
              "download terminé : état done, bytesSent, événement")

        status, hdrs, body = await _http_request(port, "HEAD", url_path)
        check(status == 200 and body == b""
              and hdrs.get("content-length") == str(len(payload))
              and state["bytesSent"] == len(payload)
              and state.get("headRequests") == 1,
              "HEAD /file : en-têtes seuls (pas de corps, pas de progression)")

        status, hdrs, body = await _http_request(
            port, "GET", url_path, headers={"Range": "bytes=10-19"})
        check(status == 206 and body == payload[10:20]
              and hdrs.get("content-range") == f"bytes 10-19/{len(payload)}"
              and hdrs.get("content-length") == "10"
              and state["state"] == "partial"
              and state["bytesSent"] == len(payload) + 10
              and state["ranges"][-1] == [10, 19],
              "Range bytes=10-19 : 206 + Content-Range + état partial")

        status, hdrs, body = await _http_request(
            port, "GET", url_path, headers={"Range": "bytes=-16"})
        check(status == 206 and body == payload[-16:]
              and hdrs.get("content-range") ==
              f"bytes {len(payload) - 16}-{len(payload) - 1}/{len(payload)}",
              "Range suffixe bytes=-16 : 206 + fin de fichier")

        status, hdrs, body = await _http_request(
            port, "GET", url_path,
            headers={"Range": f"bytes={len(payload) - 5}-"})
        check(status == 206 and body == payload[-5:],
              "Range ouverte bytes=<taille-5>- : 206 + 5 derniers octets")

        status, hdrs, body = await _http_request(
            port, "GET", url_path, headers={"Range": f"bytes={len(payload)}-"})
        check(status == 416
              and hdrs.get("content-range") == f"bytes */{len(payload)}"
              and json.loads(body).get("status") == "error",
              "Range insatisfaisable -> 416 + Content-Range bytes */taille")
        status, hdrs, body = await _http_request(
            port, "GET", url_path, headers={"Range": "bytes=zz"})
        check(status == 200 and body == payload,
              "Range illisible ignorée -> 200 complet")

        status, hdrs, body = await _http_request(port, "GET", "/info/" + reg["token"])
        info = json.loads(body)
        check(status == 200 and set(info) == {"size", "state", "bytesSent", "requests"}
              and info["size"] == len(payload)
              and info["state"] == "done"
              and info["bytesSent"] == 2 * len(payload) + 10 + 16 + 5
              and info["requests"] == 5
              and info["bytesSent"] == state["bytesSent"],
              "GET /info/<token> : progression (bytesSent/size/state)",
              json.dumps(info)[:140])
        status, _, body = await _http_request(port, "GET", "/transfers")
        snap = json.loads(body)
        check(status == 200 and snap == {
            "status": "ok", "port": port, "downloads": len(server.downloads),
            "uploads": len(server.uploads)},
            "GET /transfers : compteurs seuls, sans chemins, URL ni jetons")
        check(any(d["token"] == reg["token"] and d["path"] == src_path
                  for d in server.snapshot()["downloads"]),
              "snapshot interne : inscriptions conservées")
        status, _, body = await _http_request(port, "GET", "/health")
        check(status == 200 and json.loads(body).get("status") == "ok"
              and json.loads(body).get("port") == port,
              "GET /health : status ok + port")
        status, _, _ = await _http_request(port, "POST", url_path)
        check(status == 405, "POST /file -> 405")
        status, _, _ = await _http_request(port, "GET", "/file/inconnu")
        check(status == 404, "GET /file/inconnu -> 404")
        status, _, _ = await _http_request(port, "GET", "/nimporte")
        check(status == 404, "route inconnue -> 404")
        status, hdrs, _ = await _http_request(port, "OPTIONS", url_path)
        check(status == 204 and hdrs.get("access-control-allow-origin") == "*",
              "OPTIONS -> 204 + CORS")

        # --- annulation d'un téléchargement (2002) : coupure + 410
        big = bytes(1024) * 8192          # 8 Mio
        big_path = os.path.join(tmpdir, "big.bin")
        with open(big_path, "wb") as handle:
            handle.write(big)
        reg_big = server.register_download(big_path, session_code="s-cut")
        big_url = urllib.parse.urlsplit(reg_big["url"]).path
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(f"GET {big_url} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        await writer.drain()
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 3)
        cut = server.cancel_download(reg_big["token"], "2002")
        rest = await asyncio.wait_for(reader.read(), 3)
        writer.close()
        check(cut["state"] == "cancelled"
              and b"200 OK" in head and len(rest) < len(big)
              and server.downloads[reg_big["token"]]["state"] == "cancelled"
              and any(e == "download" and b["state"] == "cancelled"
                      and b["token"] == reg_big["token"] for e, b in events),
              "cancel_download : flux coupé, état cancelled, événement",
              f"reçu={len(rest)}/{len(big)}")
        status, _, _ = await _http_request(port, "GET", big_url)
        check(status == 410, "GET après annulation -> 410 Gone")

        # --- upload tél→PC : slot enregistré, succès, anti-collision
        up_data = b"contenu de la photo\n" * 1000
        up_md5 = _md5(up_data)
        slot = server.register_upload(name="photo.jpg", size=len(up_data),
                                      md5=up_md5, session_code="up-1")
        status, _, body = await _http_request(
            port, "POST", urllib.parse.urlsplit(slot["url"]).path, body=up_data)
        reply = json.loads(body)
        saved1 = reply.get("savedPath", "")
        check(status == 200 and reply.get("status") == "ok"
              and reply.get("fileName") == "photo.jpg"
              and reply.get("size") == len(up_data)
              and reply.get("md5") == up_md5
              and reply.get("sessionCode") == "up-1"
              and saved1 == os.path.join(recv_dir, "photo.jpg")
              and os.path.isfile(saved1)
              and open(saved1, "rb").read() == up_data
              and server.uploads[slot["uploadId"]]["state"] == "done"
              and any(e == "upload" and b["state"] == "done"
                      and b["uploadId"] == slot["uploadId"] for e, b in events),
              "POST /upload/<id> : 200 + fichier écrit + MD5 vérifié")

        slot2 = server.register_upload(name="photo.jpg", size=len(up_data),
                                       md5=up_md5, session_code="up-2")
        status, _, body = await _http_request(
            port, "POST", urllib.parse.urlsplit(slot2["url"]).path, body=up_data)
        saved2 = json.loads(body).get("savedPath", "")
        check(status == 200 and saved2 == os.path.join(recv_dir, "photo (1).jpg")
              and os.path.isfile(saved2) and saved1 != saved2,
              "anti-collision : photo (1).jpg au lieu d'écraser", saved2)

        slot3 = server.register_upload(name="photo.jpg", size=len(up_data),
                                       md5=up_md5, session_code="up-3")
        status, _, body = await _http_request(
            port, "POST",
            urllib.parse.urlsplit(slot3["url"]).path + "?overwrite=1",
            body=up_data)
        check(status == 200
              and json.loads(body).get("savedPath") == saved1,
              "overwrite=1 : remplace le fichier existant")

        # --- MD5 / taille invalides : 400, fichier supprimé, .part nettoyé
        bad_slot = server.register_upload(name="corrompu.bin",
                                          size=len(up_data),
                                          md5="deadbeef", session_code="up-bad")
        status, _, body = await _http_request(
            port, "POST", urllib.parse.urlsplit(bad_slot["url"]).path,
            body=up_data)
        reply = json.loads(body)
        check(status == 400 and reply["status"] == "error"
              and "MD5" in reply["error"]
              and not os.path.exists(os.path.join(recv_dir, "corrompu.bin"))
              and not [f for f in os.listdir(recv_dir) if f.endswith(".part")]
              and server.uploads[bad_slot["uploadId"]]["state"] == "failed"
              and any(e == "upload" and b["state"] == "failed"
                      and b["uploadId"] == bad_slot["uploadId"]
                      for e, b in events),
              "upload MD5 faux : 400, rien d'écrit, .part supprimé, événement")

        size_slot = server.register_upload(name="taille.bin", size=10,
                                           session_code="up-size")
        status, _, body = await _http_request(
            port, "POST", urllib.parse.urlsplit(size_slot["url"]).path,
            body=up_data)
        check(status == 400 and "taille" in json.loads(body)["error"]
              and not os.path.exists(os.path.join(recv_dir, "taille.bin")),
              "upload taille != attendue : 400 avant écriture")

        too_big_slot = server.register_upload(name="geant.bin", size=0,
                                              session_code="up-big")
        status, _, body = await _http_request(
            port, "POST", urllib.parse.urlsplit(too_big_slot["url"]).path,
            body=up_data, headers={"Content-Length": "1000001"})
        check(status == 413 and "volumineux" in json.loads(body)["error"],
              "upload > max_upload_bytes : 413")

        # --- ad hoc /upload?name=… + traversée de chemin
        adhoc = ("/upload?name="
                 + urllib.parse.quote("..\\..\\evade.txt", safe="")
                 + "&md5=" + up_md5)
        status, _, body = await _http_request(
            port, "POST", adhoc, body=up_data)
        reply = json.loads(body)
        check(status == 200 and reply["fileName"] == "evade.txt"
              and reply["savedPath"] == os.path.join(recv_dir, "evade.txt")
              and open(reply["savedPath"], "rb").read() == up_data,
              "POST /upload?name=../../evade.txt : nom assaini, dans recv_dir")

        status, _, body = await _http_request(port, "POST", "/upload",
                                              body=up_data)
        check(status == 400, "POST /upload sans nom -> 400")
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"POST /upload?name=x.bin HTTP/1.1\r\nHost: x\r\n\r\n")
        await writer.drain()
        raw = await asyncio.wait_for(reader.read(), 3)
        writer.close()
        check(b"411" in raw, "POST /upload sans Content-Length -> 411")

        # --- upload annulé (1005) et corps incomplet (déconnexion)
        cut_slot = server.register_upload(name="coupe.bin",
                                          size=len(up_data),
                                          session_code="up-cut")
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write((f"POST {urllib.parse.urlsplit(cut_slot['url']).path} "
                      f"HTTP/1.1\r\nHost: x\r\n"
                      f"Content-Length: {len(up_data)}\r\n\r\n").encode())
        writer.write(up_data[:100])
        await writer.drain()
        await _wait(lambda: server.uploads[cut_slot["uploadId"]]["state"]
                    == "active", 2)
        cancelled = server.cancel_session("up-cut", "1005", kind="upload")
        raw = await asyncio.wait_for(reader.read(), 3)
        writer.close()
        check(cancelled == 1
              and server.uploads[cut_slot["uploadId"]]["state"] == "cancelled"
              and raw == b""
              and not os.path.exists(os.path.join(recv_dir, "coupe.bin"))
              and not [f for f in os.listdir(recv_dir) if f.endswith(".part")],
              "cancel_session(upload) : flux coupé, .part supprimé, aucun fichier")

        part_slot = server.register_upload(name="partiel.bin",
                                           size=len(up_data),
                                           session_code="up-part")
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write((f"POST {urllib.parse.urlsplit(part_slot['url']).path} "
                      f"HTTP/1.1\r\nHost: x\r\n"
                      f"Content-Length: {len(up_data)}\r\n\r\n").encode())
        writer.write(up_data[:500])
        await writer.drain()
        writer.close()
        ok_part = await _wait(
            lambda: server.uploads[part_slot["uploadId"]]["state"] == "failed", 3)
        check(ok_part
              and "incomplet" in server.uploads[part_slot["uploadId"]]["error"]
              and not os.path.exists(os.path.join(recv_dir, "partiel.bin"))
              and not [f for f in os.listdir(recv_dir) if f.endswith(".part")]
              and any(e == "upload" and b["state"] == "failed"
                      and b["uploadId"] == part_slot["uploadId"]
                      for e, b in events),
              "corps incomplet (client coupé) : failed, .part supprimé, événement")

        # --- FileTransferService branché : IP/port réels dans 2001, 1004→upload
        sent: list[dict] = []
        service = FileTransferService(send=lambda text: sent.append(json.loads(text)) or 1,
                                      file_http=server)
        before = dict(server.downloads)
        offline = FileTransferService(send=lambda _text: 0, file_http=server)
        expect_error(lambda: offline.send_file_to_phone({"path": src_path}),
                     "2001 écriture WSS impossible")
        expect_error(lambda: service.send_file_to_phone(
            [{"path": src_path}, {"path": src_path + ".missing"}]),
            "2001 deuxième fichier absent")
        check(server.downloads == before and not offline.history
              and not offline.outgoing_pushes and not sent,
              "2001 échec : aucune inscription résiduelle ni faux succès")
        push = service.send_file_to_phone(
            [{"path": src_path, "fileUri": src_path}], session_code="sess-push")
        push_inner = sent[-1]
        check(push_inner["fileServerIp"] == "127.0.0.1"
              and push_inner["fileServerPort"] == port
              and push_inner["files"][0]["fileName"] == "source 1.bin"
              and push_inner["files"][0]["fileSize"] == len(payload)
              and push_inner["files"][0]["file_md5"] == src_md5
              and "path" not in push_inner["files"][0]
              and push_inner["files"][0]["fileUri"].startswith(
                  f"http://127.0.0.1:{port}/file/")
              and push["cmd"] == 2001,
              "FileTransferService.send_file_to_phone : 2001 ip/port réels + fileUri HTTP",
              json.dumps(push_inner)[:160])
        uri_path = urllib.parse.urlsplit(
            push_inner["files"][0]["fileUri"]).path
        status, _, body = await _http_request(port, "GET", uri_path)
        check(status == 200 and body == payload,
              "le fileUri du 2001 se télécharge via le serveur HTTP")

        desktop = os.path.join(tmpdir, 'desktop-private.bin')
        os.symlink(src_path, desktop)
        expect_error(lambda: service.send_file_to_phone(
            {'path': desktop}, desktop_peer='127.0.0.1'), 'Bureau : lien symbolique refusé')
        os.unlink(desktop)
        with open(desktop, 'wb') as handle:
            handle.write(payload)
        before = dict(server.downloads)
        expect_error(lambda: offline.send_file_to_phone(
            {'path': desktop}, desktop_peer='127.0.0.1'), 'Bureau : émission impossible')
        check(server.downloads == before, 'Bureau : révocation sur échec WSS')
        selected = os.stat(desktop)
        identity = [str(selected.st_dev), str(selected.st_ino), str(selected.st_ctime_ns)]
        for index in range(3):
            changed = identity.copy()
            changed[index] = '0'
            expect_error(lambda: service.send_file_to_phone(
                {'path': desktop}, desktop_peer='127.0.0.1', desktop_identity=changed),
                f'Bureau : identité de sélection modifiée (champ {index})')
        check(server.downloads == before, 'Bureau : aucune publication après changement de sélection')
        denied = service.send_file_to_phone({'path': desktop}, desktop_peer='127.0.0.2',
                                            desktop_identity=identity)
        denied_path = urllib.parse.urlsplit(denied['files'][0]['fileUri']).path
        denied_token = denied_path.split('/')[2]
        for method, target in [('HEAD', denied_path), ('GET', denied_path),
                               ('GET', '/info/' + denied_token)]:
            status, _, _ = await _http_request(port, method, target)
            check(status == 404, 'Bureau : autre pair refusé ' + method + ' ' + target.split('/')[1])
        server.revoke_download(denied_token)
        reg_pc = server.register_download(desktop, desktop_peer='127.0.0.1')
        pc_path = urllib.parse.urlsplit(reg_pc['url']).path
        status, _, data = await _http_request(port, 'GET', pc_path)
        check(status == 200 and data == payload, 'Bureau : pair exact accepté')
        os.replace(desktop, desktop + '.old')
        with open(desktop, 'wb') as handle:
            handle.write(payload)
        status, _, _ = await _http_request(port, 'GET', pc_path)
        check(status == 404 and reg_pc['token'] not in server.downloads,
              'Bureau : remplacement même taille refusé, lien révoqué')
        expire = server.register_download(desktop, desktop_peer='127.0.0.1')
        record = server.downloads[expire['token']]
        check(record['_timer'].when() <= asyncio.get_running_loop().time() + 300,
              'Bureau : expiration serveur à cinq minutes au plus')
        record['_expires'] = time.monotonic() - 1
        status, _, _ = await _http_request(port, 'GET', '/info/' + expire['token'])
        check(status == 404 and expire['token'] not in server.downloads and record['_timer'].cancelled(),
              'Bureau : expiration vérifiée même sans déclenchement du minuteur')
        check(not any(desktop in line or 'desktop-private' in line or denied_token in line for line in logs),
              'Bureau : aucune URL ni nom de fichier journalisé')

        used = server.register_download(src_path, session_code="expire")
        server.register_download(src_path, session_code="expire")
        used_path = urllib.parse.urlsplit(used["url"]).path
        first, _, _ = await _http_request(port, "GET", used_path)
        revoked = server.revoke_downloads("expire")
        after, _, _ = await _http_request(port, "GET", used_path)
        other, _, data = await _http_request(port, "GET", uri_path)
        check(first == 200 and revoked == 2 and after == 404
              and server.revoke_downloads("expire") == 0
              and other == 200 and data == payload,
              "révocation ciblée et idempotente : URL utilisée + en attente, source intacte")

        incoming = file_transfer_body(
            FT_SEND_FILE_TO_PC, file_type="image", session_code="up-1004",
            files=[transfer_file_info("recu.bin", len(up_data), up_md5,
                                      "content://recu")])
        service.handle_cmd_body(incoming)
        entry = service.incoming_files[-1]
        check(entry.get("uploadId") and entry.get("uploadUrl", "").startswith(
                  f"http://127.0.0.1:{port}/upload/")
              and entry["received"] is False,
              "1004 entrant : uploadId + uploadUrl réservés",
              str(entry.get("uploadUrl")))
        status, _, body = await _http_request(
            port, "POST", urllib.parse.urlsplit(entry["uploadUrl"]).path,
            body=up_data)
        upload_entry = server.uploads[entry["uploadId"]]
        marked = service.mark_upload_received(upload_entry)
        check(status == 200 and marked is entry
              and entry["received"] is True and entry["status"] == "done"
              and entry["savedPath"] == os.path.join(recv_dir, "recu.bin")
              and entry["file_md5"] == up_md5,
              "upload 1004 terminé : mark_upload_received -> incoming_files à jour")

        service.incoming_files.append({
            "fileName": "jamais.bin", "fileSize": 1, "file_md5": "",
            "fileUri": "", "img_base64": "", "received": False,
            "sessionCode": "up-x"})
        failed = service.mark_upload_failed(
            {**upload_entry, "uploadId": "", "name": "jamais.bin",
             "sessionCode": "up-x", "state": "failed", "error": "MD5 faux"})
        check(failed is not None and failed["received"] is False
              and failed["status"] == "failed"
              and failed["error"] == "MD5 faux",
              "mark_upload_failed : incoming_files marqué failed")

        # 2002/annulation : le push sess-push est annulé + download coupé
        pending = server.register_download(src_path, session_code="sess-push")
        service.send_file_to_phone_cancel(session_code="sess-push",
                                          reason="stop")
        check(sent[-1]["cmd"] == 2002
              and server.downloads[pending["token"]]["state"] == "cancelled"
              and server.downloads[reg["token"]]["state"] in ("partial", "done"),
              "send_file_to_phone_cancel : 2002 + download de la session annulé")
        status, _, _ = await _http_request(
            port, "GET", urllib.parse.urlsplit(pending["url"]).path)
        check(status == 410, "download annulé par 2002 -> 410")

        # 1005 entrant annule les uploads de la session
        cut_slot2 = server.register_upload(name="stop.bin", size=100,
                                           session_code="up-1005")
        service.handle_cmd_body(file_transfer_body(
            FT_SEND_FILE_TO_PC_CANCEL, session_code="up-1005", reason="stop"))
        check(server.uploads[cut_slot2["uploadId"]]["state"] == "cancelled",
              "1005 entrant : upload de la session annulé")

        snap = service.snapshot()
        check("file_http" in snap and snap["file_http"]["port"] == port
              and snap["file_http"]["downloads"]
              and json.loads(json.dumps(snap)) == snap,
              "snapshot() expose file_http (sérialisable JSON)")
    finally:
        await server.stop()
    check(not server.running, "server.stop : running False")
    refused = False
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.close()
    except OSError:
        refused = True
    check(refused, "port fermé après stop()")
    shutil.rmtree(tmpdir, ignore_errors=True)


def main() -> int:
    check_construction()
    check_list_and_push()
    check_failures()
    check_incoming_and_play()
    asyncio.run(check_file_http())
    return report()


if __name__ == "__main__":
    sys.exit(main())
