"""Lancement du récepteur WFD/HeyCast 14.x sur `start_mirror` (wss Synergy 8080).

Quand le téléphone (génération 14.x) envoie `start_mirror`, il ouvre son serveur
RTSP `rtsp://<tel>:7236/wfd1.0` ; le PC doit être le sink WFD
(`src/cast-service/heycast/wfd_sink.py`). Ici : construction de la commande depuis
l'environnement, sans dépendre de GStreamer côté dsp-service.

    WFD_SINK_ENABLE=1|0            (défaut 1)
    WFD_SINK_HOST=<ip tél>         (défaut : 1re entrée de DSP_ANNOUNCE_TARGETS)
    WFD_SINK_PORT=7236
    WFD_SINK_RENDER=auto|gl|wayland|fake   (défaut auto)
    WFD_SINK_CONNECT_TIMEOUT=60    secondes d'attente du bind 7236 (pré-armé)
    WFD_SINK_TIMEOUT=3600          durée max de la session média
    WFD_SINK_TRANSPORT=auto        udp|tcp|auto (défaut auto)
    WFD_SINK_EMBED=1|0             miroir dans un conteneur calé sur l'app (défaut 1)
    WFD_SINK_EMBED_TITLE='O+ Connect'  titre exact de la fenêtre app suivie
    WFD_SINK_WINDOW_XID=<xid>      XID de la fenêtre à suivre (sinon titre)
    WFD_SINK_GEOMETRY=WxH+X+Y      géométrie fixe du conteneur (sans suivi d'app)
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
WFD_SINK_SCRIPT = REPO_ROOT / "src" / "cast-service" / "heycast" / "wfd_sink.py"


def wfd_sink_argv(env, script: Path = WFD_SINK_SCRIPT) -> list[str] | None:
    if env.get("WFD_SINK_ENABLE", "1").strip().lower() in ("0", "false", "no", "off"):
        return None
    host = env.get("WFD_SINK_HOST", "").strip()
    if not host:
        targets = [t.strip() for t in env.get("DSP_ANNOUNCE_TARGETS", "").split(",")
                   if t.strip()]
        host = targets[0] if targets else ""
    if not host:
        return None
    argv = [
        sys.executable, str(script),
        "--host", host,
        "--port", env.get("WFD_SINK_PORT", "7236").strip() or "7236",
        "--sink", env.get("WFD_SINK_RENDER", "auto").strip() or "auto",
        "--transport", env.get("WFD_SINK_TRANSPORT", "auto").strip() or "auto",
        "--connect-timeout", env.get("WFD_SINK_CONNECT_TIMEOUT", "60").strip() or "60",
        "--timeout", env.get("WFD_SINK_TIMEOUT", "3600").strip() or "3600",
        "--until-frames", "1000000000",
    ]
    embed = env.get("WFD_SINK_EMBED", "1").strip().lower() not in (
        "0", "false", "no", "off")
    if embed:
        argv.append("--embed-app")
        title = env.get("WFD_SINK_EMBED_TITLE", "").strip()
        if title:
            argv += ["--embed-title", title]
        xid = env.get("WFD_SINK_WINDOW_XID", "").strip()
        if xid:
            argv += ["--window-xid", xid]
        geometry = env.get("WFD_SINK_GEOMETRY", "").strip()
        if geometry:
            argv += ["--geometry", geometry]
    return argv
