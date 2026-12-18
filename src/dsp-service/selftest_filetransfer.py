"""Preuves du protocole `file_transfer` (canal B, JSON) sans ADB ni réseau.

    cd src/dsp-service && python3 selftest_filetransfer.py

Simule un téléphone 17.x qui répond aux `FileTransferCmdBody` du PC et vérifie
les constructions/parses 1001..3003, la requête liste async, le push 2001,
les événements et l'état `snapshot()`.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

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


def main() -> int:
    check_construction()
    check_list_and_push()
    check_failures()
    check_incoming_and_play()
    return report()


if __name__ == "__main__":
    sys.exit(main())
