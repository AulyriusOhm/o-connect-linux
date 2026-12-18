"""Point d'entrée de rc-service — équivalent Linux de `oplus_remote_service.exe`
+ `oplus_remote_ui.exe` (pipes `dsprcipc` / `dsprcuiipc`).

Expose :
  - HTTP/1.1 sur socket Unix `/tmp/dsprc-ipc` (37 routes, `getRcUrl()`) ;
  - HTTP/1.1 sur socket Unix `/tmp/dsprcui-ipc` (`/set_privacy_screen_user`, `getRcUiUrl()`) ;
  - les flux d'événements `/tmp/dsprc-event` et `/tmp/dsprcui-event`
    (`bind_service` `rc_service_connected` rejoué aux abonnés, comme cast-service).
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
from typing import Optional

import config
from host import HostActions
from ipc.events import EventBus
from ipc.http_server import UnixHttpServer
from routes import RcRoutes, RcUiRoutes
from service import RcService

LOG = logging.getLogger("rc")


def setup_logging(level: Optional[str] = None) -> None:
    logging.basicConfig(
        level=getattr(logging, (level or config.LOG_LEVEL).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )


async def serve() -> None:
    LOG.info("rc-service démarrage (ipc=%s, rcui=%s, events=%s/%s, dry_run=%s)",
             config.IPC_SOCKET, config.RCUI_IPC_SOCKET, config.EVENT_SOCKET,
             config.RCUI_EVENT_SOCKET, config.DRY_RUN)
    events = EventBus(config.EVENT_SOCKET, log=LOG.info, name="rc")
    events_ui = EventBus(config.RCUI_EVENT_SOCKET, log=LOG.info, name="rcui")
    await events.start()
    await events_ui.start()

    host = HostActions(dry_run=config.DRY_RUN, log=LOG.info)
    service = RcService(host=host, events=events, events_ui=events_ui,
                        history_path=config.HISTORY_PATH, queue_path=config.QUEUE_PATH,
                        log=LOG.info)
    http = UnixHttpServer(config.IPC_SOCKET, RcRoutes(service, log=LOG.info),
                          log=LOG.info, name="rc")
    http_ui = UnixHttpServer(config.RCUI_IPC_SOCKET, RcUiRoutes(service, log=LOG.info),
                             log=LOG.info, name="rcui")
    try:
        await http.start()
        await http_ui.start()
    except Exception as exc:
        await http.stop()
        await http_ui.stop()
        await events.stop()
        await events_ui.stop()
        raise
    events.service_ready()
    events_ui.service_ready()
    LOG.info("rc-service prêt : IPC %s, rcui %s, événements %s / %s (historique %s)",
             config.IPC_SOCKET, config.RCUI_IPC_SOCKET, config.EVENT_SOCKET,
             config.RCUI_EVENT_SOCKET, config.HISTORY_PATH)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signame in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(signame, stop.set)
        except NotImplementedError:
            signal.signal(signame, lambda *_: stop.set())
    await stop.wait()

    LOG.info("rc-service arrêt demandé")
    events.service_closed()
    events_ui.service_closed()
    await asyncio.sleep(0.05)
    await http.stop()
    await http_ui.stop()
    await events.stop()
    await events_ui.stop()


def main() -> int:
    setup_logging()
    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        return 0
    except Exception as exc:                                  # noqa: BLE001
        LOG.error("rc-service arrêt sur erreur : %r", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
