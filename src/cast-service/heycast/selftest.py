"""Preuve du récepteur WFD/HeyCast 14.x (sink RTSP) contre un faux source local.

    source scripts/oc_gst_env.sh
    python3 src/cast-service/heycast/selftest.py

Le faux source joue le serveur RTSP du téléphone 14.x (`rtsp://127.0.0.1:<port>/wfd1.0`,
source qui parle en premier : OPTIONS + GET_PARAMETER noms -> capacités du sink en
valeurs, puis sink GET_PARAMETER/SET_PARAMETER(M4)/SETUP/PLAY, RTP/MPEG-TS d'une
capture H.265) ; `WfdSink` fait le handshake complet et décode les trames dans
GStreamer (`tsdemux -> h265parse -> libde265dec`).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from heycast.wfd_sink import WfdSink  # noqa: E402
from heycast.wfd_source import WfdSource  # noqa: E402
from media.selftest import default_source  # noqa: E402

RESULTS: list[tuple[bool, str, str]] = []


def check(condition, label: str, detail: str = "") -> bool:
    passed = bool(condition)
    RESULTS.append((passed, label, detail))
    print(("  OK   " if passed else "  FAIL ") + label
          + (f"  [{detail}]" if detail else ""), flush=True)
    return passed


def report() -> int:
    ok = all(passed for passed, _, _ in RESULTS)
    print(("\nSELF-CHECK HEYCAST WFD OK   " if ok else "\nSELF-CHECK HEYCAST WFD ÉCHEC ")
          + f"({len(RESULTS)} vérifications, {sum(1 for r in RESULTS if r[0])} ok)")
    return 0 if ok else 1


async def run(args) -> int:
    source = WfdSource(args.source, codec="h265", log=lambda line: print(line, flush=True))
    port = await source.start()
    print(f"faux source WFD : 127.0.0.1:{port}, capture {args.source}")
    sink = WfdSink("127.0.0.1", port, sink=args.sink,
                   log=lambda line: print(line, flush=True))
    stats = {"frames": 0, "width": 0, "height": 0, "codec": "", "exchanges": [],
             "errors": ["exception"]}
    try:
        stats = await sink.run(until_frames=args.frames, timeout=args.timeout)
    finally:
        await sink.close()
        await asyncio.sleep(0.1)
        await source.stop()

    methods = [method for method, _url, _code in stats["exchanges"]]
    check([m for m, _u in source.requests][:3] ==
          ["OPTIONS", "GET_PARAMETER", "SET_PARAMETER"]
          and len(source.requests) >= 3,
          "le source parle en premier : OPTIONS + GET_PARAMETER(noms) + trigger SETUP",
          str(source.requests))
    sink_caps_values = source.sink_caps
    check(all(k in sink_caps_values and sink_caps_values[k]
              for k in ("wfd_video_formats", "wfd_audio_codecs",
                        "wfd_client_rtp_ports", "wfd_uibc_capability")),
          "réponse du sink au GET_PARAMETER du source = valeurs de capacités",
          str(list(sink_caps_values)))
    check(methods[:4] == ["GET_PARAMETER", "SET_PARAMETER", "SETUP", "PLAY"],
          "handshake WFD complet : GET_PARAMETER(M3) -> SET_PARAMETER(M4) -> "
          "SETUP -> PLAY (source parle en premier, sink ne renvoie pas OPTIONS)",
          str(methods))
    check(all(code == 200 for _, _, code in stats["exchanges"]),
          "toutes les requêtes RTSP du sink -> 200", str(stats["exchanges"]))
    check(stats["source_params"].get("wfd_video_formats")
          and stats["source_params"].get("wfd_presentation_url"),
          "le sink a lu les capacités du source (formats + presentation_URL)",
          str(list(stats["source_params"])))
    required = ("wfd_video_formats", "wfd_audio_codecs", "wfd_client_rtp_ports",
                "wfd_uibc_capability", "wfd_presentation_url",
                "wfd_trigger_method", "wfd_pc_display_mode",
                "wfd_car_display_mode", "osc_display_mode")
    missing = [key for key in required if key not in source.m4_params]
    check(not missing, "M4 porte les choix exigés (dont modes fork PC/car/osc)",
          f"manquants={missing}")
    check(source.m4_params.get("wfd_trigger_method", "").upper() == "SETUP",
          "M4 déclenche SETUP (wfd_trigger_method: SETUP)",
          source.m4_params.get("wfd_trigger_method", ""))
    check(source.m4_params.get("wfd_client_rtp_ports", "").find(
        str(sink.video_port)) >= 0,
          "wfd_client_rtp_ports annonce le port UDP du sink",
          source.m4_params.get("wfd_client_rtp_ports", ""))
    check(source.client_port == sink.video_port,
          "SETUP client_port = port UDP du sink",
          f"{source.client_port} / {sink.video_port}")
    check("client_port" in stats["transport"], "réponse SETUP avec Transport",
          stats["transport"])
    check(not source.errors, "aucune erreur côté source", str(source.errors))
    check(not stats["errors"], "aucune erreur côté sink", str(stats["errors"]))
    check(stats["frames"] >= args.frames,
          f"trames décodées >= {args.frames}", str(stats["frames"]))
    check(stats["codec"] == "H265" and stats["width"] == 1272
          and stats["height"] == 2772,
          "codec H265 1272x2772 décodé",
          f"{stats['codec']} {stats['width']}x{stats['height']}")
    return report()


def main() -> int:
    parser = argparse.ArgumentParser(description="Selftest du récepteur WFD/HeyCast 14.x")
    parser.add_argument("--source", default=None)
    parser.add_argument("--sink", default="fake", choices=("auto", "gl", "wayland", "fake"))
    parser.add_argument("--frames", type=int, default=15)
    parser.add_argument("--timeout", type=float, default=25.0)
    args = parser.parse_args()
    if args.source is None:
        args.source = default_source("h265")
    Gst.init(None)
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
