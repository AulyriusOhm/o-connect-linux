"""Point d'entrée de cast-service — équivalent Linux de `app_process/phoneCast.exe`.

`phoneCast.exe` est lancé par le main process Electron avec `["1","0"]` (cast) ou
`["1","1",<PhoneModel>]` (fenêtre de réglages esport) — NATIFS-CONTRATS §1.3 ; les
arguments sont acceptés et journalisés, ils ne changent ici que le mode annoncé.

Le service démarre les deux transports locaux (HTTP sur socket Unix, flux
d'événements) puis le serveur de signalisation ODMF, et émet `cast_service_enable`
dès qu'il est prêt (attendus du main : retry 20 × 500 ms, §4.2).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import sys
from typing import Optional

import config
import synergy_trigger
from ipc.events import EventBus
from ipc.http_server import UnixHttpServer
from ipc.routes import CastRoutes
from odmf.auth import Identity
from odmf.signaling import SignalingServer

LOG = logging.getLogger("cast")


def parse_argv(argv) -> tuple[str, str]:
    """`argv` compatible `phoneCast.exe` : `[prog, "1", mode, PhoneModel?]`.

    `mode` "0" = cast, "1" = réglages esport ; `argv[0]` vaut toujours "1" chez
    l'officiel. Le mode n'est pas prouvé côté binaire (§7.1 des inconnues).
    """
    args = [str(value) for value in list(argv)[1:]]
    mode = "setting" if len(args) >= 2 and args[1] == "1" else "cast"
    phone_model = args[2] if len(args) > 2 else ""
    return mode, phone_model


def publish_identity(identity: Identity) -> None:
    """Écrit l'identité publique du service pour l'orchestrateur.

    `rsp_odmf_key` transporte `odmf_auth_info` : la clé publique avec laquelle le
    téléphone chiffre son `odmf_id`. Le déchiffrement se fait ici, donc c'est cette
    clé-là qui doit partir, et non celle d'un autre processus.

    Écriture atomique (fichier temporaire + `os.replace`) : dsp-service lit ce
    fichier pendant que cast-service démarre, il ne doit jamais voir un JSON partiel.
    """
    path = config.IDENTITY_PUBLISH_PATH
    if not path:
        return
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(identity.auth_info(), handle, separators=(",", ":"))
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        LOG.info("identité publiée dans %s", path)
    except OSError as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        LOG.warning("identité non publiée (%s) : l'orchestrateur utilisera la sienne",
                    exc)


_GUPNP_NOISE = ("Error creating GUPnP context", "Failed to find IP of interface")
_GLIB_LEVEL_NAMES = {4: "ERROR", 8: "CRITICAL", 16: "WARNING", 32: "MESSAGE",
                     64: "INFO", 128: "DEBUG"}


def _glib_log_filter(domain, level, message, _user_data=None):
    text = message or ""
    if any(pat in text for pat in _GUPNP_NOISE):
        return
    prefix = f"{domain}-" if domain else ""
    name = _GLIB_LEVEL_NAMES.get(int(level), "LOG")
    try:
        sys.stderr.write(f"{prefix}{name}: {text}\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass


def silence_gupnp_noise() -> None:
    """Filtre le bruit `GUPnP / libnice` (m17).

    libnice crée un contexte GUPnP sur chaque interface locale (dont le TUN
    `pc_principal` en /32) et logue « Error creating GUPnP context: Failed to
    find IP of interface … » une dizaine de fois par session. On garde toutes
    les autres messages GLib.
    """
    try:
        from gi.repository import GLib
    except Exception:  # noqa: BLE001
        return
    for domain in (None, "GUPnP", "libgupnp", "GSSDP", "libnice"):
        try:
            GLib.log_set_handler(domain, GLib.LogLevelFlags.LEVEL_MASK,
                                 _glib_log_filter, None)
        except Exception:  # noqa: BLE001
            pass


def setup_logging(level: Optional[str] = None) -> None:
    silence_gupnp_noise()
    logging.basicConfig(
        level=getattr(logging, (level or config.LOG_LEVEL).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )


async def serve(argv=None) -> None:
    argv = sys.argv if argv is None else argv
    mode, phone_model = parse_argv(argv)
    LOG.info("cast-service démarrage (mode=%s, phone_model=%r, argv=%s)",
             mode, phone_model, list(argv)[1:])

    # Nouvelle paire de clés : la publication précédente (autre clé) ne doit pas
    # être lue par dsp-service pendant ce démarrage.
    existing_key = os.path.exists(config.IDENTITY_KEY_PATH)
    identity = Identity.load_or_create(config.IDENTITY_KEY_PATH, config.IDENTITY_ID_PATH)
    if not existing_key and config.IDENTITY_PUBLISH_PATH:
        try:
            os.unlink(config.IDENTITY_PUBLISH_PATH)
        except OSError:
            pass
    cfg = config.build_config()
    events = EventBus(config.EVENT_SOCKET, log=LOG.info)
    await events.start()

    server = SignalingServer(factory=config.make_media_session, cfg=cfg,
                             identity=identity, events=events, log=LOG.info,
                             on_restart=lambda params: synergy_trigger.notify_start_mirror(
                                 params, log=LOG.info),
                             on_cast_end=lambda params: synergy_trigger.notify_stop_mirror(
                                 params, log=LOG.info))
    http = UnixHttpServer(config.IPC_SOCKET, CastRoutes(server, log=LOG.info),
                          log=LOG.info)
    try:
        await http.start()
        port = await server.start()
    except Exception as exc:
        events.service_unable(str(exc))
        await events.stop()
        raise
    # Publiée une fois la signalisation liée : sa présence garantit à dsp-service
    # (qui l'attend avant `rsp_odmf_key`) que le port 7236 accepte déjà le téléphone.
    publish_identity(identity)
    LOG.info("cast-service prêt : signalisation %s:%d, IPC %s, événements %s "
             "(odmf_id=%s)", cfg.host, port, config.IPC_SOCKET, config.EVENT_SOCKET,
             identity.id_b64)
    events.service_ready()

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signame in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(signame, stop.set)
        except NotImplementedError:
            signal.signal(signame, lambda *_: stop.set())
    await stop.wait()

    LOG.info("cast-service arrêt demandé")
    await server.stop()
    await http.stop()
    await events.stop()


def main(argv=None) -> int:
    setup_logging()
    try:
        asyncio.run(serve(argv))
    except KeyboardInterrupt:
        return 0
    except Exception as exc:                                  # noqa: BLE001
        LOG.error("cast-service arrêt sur erreur : %r", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
