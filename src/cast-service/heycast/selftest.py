"""Preuve du récepteur WFD/HeyCast 14.x (sink RTSP) contre un faux source local.

    source scripts/oc_gst_env.sh
    python3 src/cast-service/heycast/selftest.py

Le faux source joue le serveur RTSP du téléphone 14.x (`rtsp://127.0.0.1:<port>/wfd1.0`,
« half source-first » : `OPTIONS *` puis attend l'`OPTIONS *` du sink avant son
`GET_PARAMETER(noms)` -> capacités sink en valeurs, puis `SET_PARAMETER` négocié +
`wfd_presentation_URL`, puis trigger `wfd_trigger_method: SETUP` ; répond `454` à tout
`GET_PARAMETER`/`SET_PARAMETER` du sink) ; `WfdSink` répond, envoie son `OPTIONS *`
puis enchaîne `SETUP` + `PLAY` et décode les frames GStreamer
(`tsdemux -> h265parse -> libde265dec`).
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
gi.require_version("GstVideo", "1.0")
from gi.repository import Gst, GstVideo  # noqa: E402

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
    for transport in args.transports:
        await run_one(args, transport)
    check_embedding()
    return report()


def check_embedding() -> None:
    from heycast import wfd_sink
    from media import pipeline as gst_pipeline

    check(wfd_sink.parse_geometry("640x480+10+20") == (640, 480, 10, 20)
          and wfd_sink.parse_geometry("800x600") == (800, 600, 0, 0)
          and wfd_sink.parse_geometry("") is None,
          "--geometry WxH+X+Y / WxH analysé",
          str(wfd_sink.parse_geometry("640x480+10+20")))
    bad = None
    try:
        wfd_sink.parse_geometry("invalide")
    except ValueError as exc:
        bad = str(exc)
    check(bad is not None and wfd_sink.parse_xid("0x2a00003") == 0x2a00003
          and wfd_sink.parse_xid("1234") == 1234,
          "--geometry invalide rejetée, --window-xid hex|dec analysé", str(bad))
    branch = gst_pipeline.build_elementary_branch("H264", "fake")
    check(branch.sink is not None and branch.sink.get_name() == "videosink"
          and branch.element.get_by_name("videosink") is branch.sink,
          "sink vidéo nommé videosink et exposé par Branch",
          branch.sink.get_name() if branch.sink is not None else "none")
    gl_branch = gst_pipeline.build_elementary_branch("H264", "gl")
    check(gl_branch.sink is not None
          and gl_branch.sink.get_name() == "videosink"
          and isinstance(gl_branch.sink, GstVideo.VideoOverlay),
          "sink GL nommé videosink implémente GstVideo.VideoOverlay",
          type(gl_branch.sink).__name__ if gl_branch.sink is not None else "none")
    check(wfd_sink.find_window_by_title("titre inexistant selftest wfd") is None,
          "découverte fenêtre app : titre absent -> None (repli autonome)")
    fake_sink = wfd_sink.WfdSink("127.0.0.1", 7236, sink="fake", embed_app=True,
                                 log=lambda line: None)
    fake_sink._prepare_embed()
    check(fake_sink._embed is None and fake_sink._embed_xid is None,
          "embed ignoré pour un sink non GL (fake), sans fenêtre X11")


async def run_one(args, transport: str) -> None:
    print(f"\n=== transport {transport} ===", flush=True)
    source = WfdSource(args.source, codec="h265", log=lambda line: print(line, flush=True))
    port = await source.start()
    print(f"faux source WFD : 127.0.0.1:{port}, capture {args.source}")
    sink = WfdSink("127.0.0.1", port, sink=args.sink, transport=transport,
                   log=lambda line: print(line, flush=True))
    stats = {"frames": 0, "width": 0, "height": 0, "codec": "", "exchanges": [],
             "transport": "", "transport_mode": "", "source_params": {},
             "audio_frames": 0, "audio_codec": "",
             "errors": ["exception"]}
    try:
        stats = await sink.run(until_frames=args.frames, timeout=args.timeout)
    finally:
        await sink.close()
        await asyncio.sleep(0.1)
        await source.stop()

    methods = [method for method, _url, _code in stats["exchanges"]]
    check(source.requests[:4] ==
          [("OPTIONS", "*"), ("GET_PARAMETER", "wfd1.0"),
           ("SET_PARAMETER", "wfd1.0"), ("SET_PARAMETER", "wfd1.0")]
          and all(code == 200 for code in source.request_statuses),
          f"[{transport}] le source pilote : OPTIONS + GET_PARAMETER(noms) + "
          "SET_PARAMETER négocié + trigger SETUP, tous acquittés 200 par le sink",
          f"{source.requests} {source.request_statuses}")
    check(all(k in source.sink_caps and source.sink_caps[k]
              for k in ("wfd_video_formats", "wfd_audio_codecs",
                        "wfd_client_rtp_ports", "wfd_uibc_capability",
                        "wfd_content_protection", "osc_rotates_with_content",
                        "osc_display_mode", "wfd_videosize_capability",
                        "wfd_standby_resume_capability")),
          f"[{transport}] réponse M2 du sink = toutes les capacités (dont "
          "content_protection: none, osc_rotates_with_content: true)",
          str(list(source.sink_caps)))
    check("session" not in source.m1_headers
          and "session" not in source.sink_caps_headers,
          f"[{transport}] pas de Session dans les réponses M1/M2 (session pas "
          "encore créée)",
          f"{source.m1_headers} / {source.sink_caps_headers}")
    check(source.sink_caps_headers.get("content-type") == "text/parameters",
          f"[{transport}] M2 porte Content-Type: text/parameters",
          source.sink_caps_headers.get("content-type", ""))
    check(source.sink_cseqs and min(source.sink_cseqs) >= 1000,
          f"[{transport}] CSeq du sink >= 1000 (pas de collision avec les CSeq "
          "1/2/3/4 du téléphone)",
          str(source.sink_cseqs))
    check(source.sink_methods[:3] == ["OPTIONS", "SETUP", "PLAY"]
          and "GET_PARAMETER" not in source.sink_methods
          and "SET_PARAMETER" not in source.sink_methods
          and "TEARDOWN" not in source.sink_methods,
          f"[{transport}] le sink envoie uniquement OPTIONS * puis SETUP et PLAY "
          "(jamais GET_PARAMETER/SET_PARAMETER/TEARDOWN)",
          str(source.sink_methods))
    check(methods[:3] == ["OPTIONS", "SETUP", "PLAY"],
          f"[{transport}] handshake sink : OPTIONS * -> SETUP -> PLAY sur la "
          "wfd_presentation_URL", str(methods))
    check(all(code == 200 for _, _, code in stats["exchanges"]),
          f"[{transport}] toutes les requêtes RTSP du sink -> 200",
          str(stats["exchanges"]))
    check(stats["source_params"].get("wfd_presentation_url", "").startswith(
              "rtsp://") and "wfd_video_formats" in stats["source_params"]
          and "wfd_client_rtp_ports" in stats["source_params"],
          f"[{transport}] le sink exploite le SET_PARAMETER du source "
          "(URL + formats + ports)",
          str(list(stats["source_params"])))
    check(stats["transport_mode"] == transport,
          f"[{transport}] mode de transport négocié = {transport}",
          f"{stats['transport_mode']} / {stats['transport']}")
    check(not source.errors,
          f"[{transport}] aucune erreur côté source", str(source.errors))
    check(not stats["errors"],
          f"[{transport}] aucune erreur côté sink", str(stats["errors"]))
    if transport == "udp":
        check(source.client_port == sink.video_port,
              "[udp] SETUP client_port = port UDP du sink",
              f"{source.client_port} / {sink.video_port}")
        check("client_port" in stats["transport"],
              "[udp] réponse SETUP avec Transport", stats["transport"])
    else:
        check("interleaved" in stats["transport"],
              "[tcp] réponse SETUP avec Transport interleaved",
              stats["transport"])
    check(stats["frames"] >= args.frames,
          f"[{transport}] trames décodées >= {args.frames}",
          str(stats["frames"]))
    check(stats["codec"] == "H265" and stats["width"] == 1272
          and stats["height"] == 2772,
          f"[{transport}] codec H265 1272x2772 décodé",
          f"{stats['codec']} {stats['width']}x{stats['height']}")
    check(stats["audio_codec"] == "AAC" and stats["audio_frames"] >= 1,
          f"[{transport}] piste audio AAC décodée",
          f"{stats['audio_codec']} {stats['audio_frames']} trames")


def main() -> int:
    parser = argparse.ArgumentParser(description="Selftest du récepteur WFD/HeyCast 14.x")
    parser.add_argument("--source", default=None)
    parser.add_argument("--sink", default="fake", choices=("auto", "gl", "wayland", "fake"))
    parser.add_argument("--frames", type=int, default=15)
    parser.add_argument("--timeout", type=float, default=25.0)
    parser.add_argument("--transports", default="udp,tcp",
                        help="modes à tester (udp,tcp)")
    args = parser.parse_args()
    args.transports = [m.strip() for m in args.transports.split(",") if m.strip()]
    if args.source is None:
        args.source = default_source("h265")
    Gst.init(None)
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
