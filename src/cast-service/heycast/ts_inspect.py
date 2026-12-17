"""Inspection d'une capture MPEG-TS WFD/HeyCast (NAL H.264/H.265, SPS/PPS, décodage).

    python3 src/cast-service/heycast/ts_inspect.py /tmp/wfd_stream.ts

Sort : PID vidéo/audio (PMT), nombre de NAL par type (H.264 : 7=SPS 8=PPS 5=IDR
1=slice ; H.265 : 32=VPS 33=SPS 34=PPS 19/20=IDR), présence SPS/PPS, et si `--decode`
compte les images décodées par la branche du sink (`media.pipeline.build_elementary_branch`).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

STREAM_TYPES = {0x1B: "H264", 0x24: "H265", 0x0F: "AAC-ADTS", 0x03: "MPEG1-AUDIO",
                0x04: "MPEG2-AUDIO"}
H264_NALS = {1: "slice", 5: "IDR", 6: "SEI", 7: "SPS", 8: "PPS", 9: "AUD"}
H265_NALS = {32: "VPS", 33: "SPS", 34: "PPS", 19: "IDR_W_RADL", 20: "IDR_N_LP",
             1: "TRAIL_R", 39: "SEI", 35: "AUD"}


def parse_ts(path: str) -> dict:
    data = Path(path).read_bytes()
    pids: dict[int, int] = {}
    pmt_pid = None
    streams: dict[int, int] = {}
    es: dict[int, bytearray] = {}
    pos = 0
    while pos + 188 <= len(data):
        if data[pos] != 0x47:
            pos += 1
            continue
        pkt = data[pos:pos + 188]
        pos += 188
        pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
        pusi = (pkt[1] >> 6) & 1
        afc = (pkt[3] >> 4) & 3
        pids[pid] = pids.get(pid, 0) + 1
        off = 4
        if afc in (2, 3):
            off += 1 + pkt[4]
        if afc not in (1, 3) or off >= 188:
            continue
        payload = pkt[off:]
        if pid == 0 and pusi:
            pmt_pid = _psi_pmt_pid(payload)
        elif pmt_pid is not None and pid == pmt_pid and pusi:
            streams = _psi_streams(payload)
        elif pid in streams or pid not in (0, pmt_pid):
            es.setdefault(pid, bytearray())
            if pusi and payload[:3] == b"\x00\x00\x01":
                if len(payload) > 8:
                    payload = payload[9 + payload[8]:]
            es[pid] += payload
    return {"size": len(data), "packets": len(data) // 188, "pids": pids,
            "pmt_pid": pmt_pid, "streams": streams, "es": es}


def _psi_pmt_pid(payload: bytes):
    start = 1 + payload[0] if payload else -1
    if start < 0 or start + 8 > len(payload):
        return None
    section = payload[start:]
    if len(section) < 12 or section[0] != 0x00:
        return None
    section_len = ((section[1] & 0x0F) << 8) | section[2]
    off = 8
    end = min(len(section), 3 + section_len - 4)
    while off + 4 <= end:
        program = (section[off] << 8) | section[off + 1]
        pid = ((section[off + 2] & 0x1F) << 8) | section[off + 3]
        if program != 0:
            return pid
        off += 4
    return None


def _psi_streams(payload: bytes) -> dict[int, int]:
    start = 1 + payload[0]
    section = payload[start:]
    if len(section) < 12 or section[0] != 0x02:
        return {}
    section_len = ((section[1] & 0x0F) << 8) | section[2]
    prog_info_len = ((section[10] & 0x0F) << 8) | section[11]
    off = 12 + prog_info_len
    streams = {}
    end = min(len(section), 3 + section_len - 4)
    while off + 5 < end + 1:
        stype = section[off]
        pid = ((section[off + 1] & 0x1F) << 8) | section[off + 2]
        streams[pid] = stype
        if off + 5 > end:
            break
        off += 5 + (((section[off + 3] & 0x0F) << 8) | section[off + 4])
    return streams


def nal_counts(es: bytes, codec: str) -> dict[str, int]:
    names = H264_NALS if codec == "H264" else H265_NALS
    counts: dict[str, int] = {}
    n = len(es)
    i = 0
    while i < n - 4:
        if es[i] == 0 and es[i + 1] == 0:
            if es[i + 2] == 1:
                start, sc = i + 3, 3
            elif es[i + 2] == 0 and es[i + 3] == 1:
                start, sc = i + 4, 4
            else:
                i += 1
                continue
            if start < n:
                nal_type = es[start] & (0x1F if codec == "H264" else 0x7E)
                if codec == "H265":
                    nal_type = (es[start] >> 1) & 0x3F
                name = names.get(nal_type, str(nal_type))
                counts[name] = counts.get(name, 0) + 1
            i = start + 1
            continue
        i += 1
    return counts


def decode(path: str, timeout: float = 10.0) -> dict:
    import gi

    gi.require_version("Gst", "1.0")
    from gi.repository import Gst

    Gst.init(None)
    from heycast.wfd_sink import build_audio_branch
    from media import pipeline as gst_pipeline

    pipeline = Gst.parse_launch(f"filesrc location={path} ! tsdemux name=demux")
    demux = pipeline.get_by_name("demux")
    stats = {"frames": 0, "width": 0, "height": 0, "decoder": "",
             "audio_frames": 0, "audio_codec": "", "errors": []}

    def probe(pad, info, _data):
        stats["frames"] += 1
        caps = pad.get_current_caps()
        if stats["frames"] == 1 and caps and caps.get_size():
            s = caps.get_structure(0)
            stats["width"] = s.get_int("width")[1] if s.has_field("width") else 0
            stats["height"] = s.get_int("height")[1] if s.has_field("height") else 0
        return Gst.PadProbeReturn.OK

    def audio_probe(pad, info, _data):
        stats["audio_frames"] += 1
        return Gst.PadProbeReturn.OK

    def on_pad(_demux, pad):
        if pad.get_direction() != Gst.PadDirection.SRC:
            return
        caps = pad.get_current_caps() or pad.query_caps(None)
        if not caps or not caps.get_size():
            return
        structure = caps.get_structure(0)
        name = structure.get_name()
        codec = {"video/x-h264": "H264", "video/x-h265": "H265"}.get(name)
        if codec is None:
            if name in ("audio/mpeg", "audio/x-aac"):
                bin_, decoder = build_audio_branch("fakesink sync=false")
                pipeline.add(bin_)
                bin_.sync_state_with_parent()
                pad.link(bin_.get_static_pad("sink"))
                decoder.get_static_pad("src").add_probe(
                    Gst.PadProbeType.BUFFER, audio_probe, None)
                stats["audio_codec"] = "AAC"
            return
        branch = gst_pipeline.build_elementary_branch(codec, "fake")
        pipeline.add(branch.element)
        branch.element.sync_state_with_parent()
        pad.link(branch.element.get_static_pad("sink"))
        branch.decoder.get_static_pad("src").add_probe(
            Gst.PadProbeType.BUFFER, probe, None)
        stats["decoder"] = branch.decoder.get_factory().get_name()

    demux.connect("pad-added", on_pad)
    pipeline.set_state(Gst.State.PLAYING)
    bus = pipeline.get_bus()
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        msg = bus.pop()
        if msg is None:
            time.sleep(0.02)
            continue
        if msg.type == Gst.MessageType.ERROR:
            stats["errors"].append(msg.parse_error()[0].message)
            break
        if msg.type == Gst.MessageType.EOS:
            break
    pipeline.set_state(Gst.State.NULL)
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspecte une capture MPEG-TS WFD")
    parser.add_argument("path")
    parser.add_argument("--decode", action="store_true",
                        help="décode avec la branche du sink (compte les images)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    info = parse_ts(args.path)
    report: dict = {
        "fichier": args.path,
        "taille": info["size"],
        "paquets_ts": info["packets"],
        "pmt_pid": info["pmt_pid"],
        "flux": {str(pid): STREAM_TYPES.get(st, hex(st))
                 for pid, st in info["streams"].items()},
        "es_octets": {str(pid): len(es) for pid, es in info["es"].items()
                      if pid in info["streams"]},
    }
    for pid, stype in info["streams"].items():
        codec = STREAM_TYPES.get(stype)
        if codec in ("H264", "H265") and pid in info["es"]:
            counts = nal_counts(bytes(info["es"][pid]), codec)
            report["nal"] = counts
            report["sps_pps"] = bool(counts.get("SPS") and counts.get("PPS"))
    if args.decode:
        report["decode"] = decode(args.path)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        for key, value in report.items():
            print(f"{key}: {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
