r"""Preuves de la couche IPC : HTTP sur socket Unix + flux d'événements.

    python3 ipc/selftest.py

(a) aller-retour HTTP complet sur la socket Unix du contrat (`\\\\.\\pipe\\castipc` ->
    `/tmp/oplus-cast-ipc`) pour les 9 endpoints du sous-ensemble cast, avec
    `?scope=1&params=<base64(JSON)>` — y compris la forme fautive de l'officiel qui
    termine l'URL par `}}` (NATIFS-CONTRATS §2.1/§7.8) — et `keep-alive` ;
(b) émission des événements : `cast_service_enable` rejoué à l'abonné, puis
    `{event, msg}` avec `msg` **en chaîne** (double encodage de `\\.\pipe\castevent`,
    NATIFS-CONTRATS §2.3) et vocabulaire officiel (§4.5).
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

os.environ["OC_EMULATOR_CAST_TRIGGER"] = "0"
os.environ["SYNERGY_TRIGGER_FILE"] = "/tmp/cast-selftest-synergy-trigger.json"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from ipc.events import EVENTS, EventBus                         # noqa: E402
from ipc.http_server import UnixHttpServer, decode_params, parse_target        # noqa: E402
from ipc.routes import ROUTES, CastRoutes                        # noqa: E402
from media.fake import FakeMediaFactory                          # noqa: E402
from odmf.auth import Identity                                   # noqa: E402
from odmf.signaling import ControlConfig, SignalingServer        # noqa: E402

IPC_PATH = "/tmp/cast-selftest-ipc.sock"
EVENT_PATH = "/tmp/cast-selftest-event.sock"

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
    print(("\nSELF-CHECK IPC OK   " if ok else "\nSELF-CHECK IPC ÉCHEC ")
          + f"({len(RESULTS)} vérifications, {sum(1 for r in RESULTS if r[0])} ok)")
    return 0 if ok else 1


def params_of(obj) -> str:
    """`base64(JSON.stringify(obj))` — forme exacte de l'officiel pour scope=1."""
    return base64.b64encode(json.dumps(obj, separators=(",", ":")).encode()).decode()


class IpcClient:
    """Client HTTP/1.1 minimal sur socket Unix (comme `http.request({socketPath})`)."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.reader = None
        self.writer = None

    async def connect(self) -> None:
        self.reader, self.writer = await asyncio.open_unix_connection(self.path)

    def close(self) -> None:
        if self.writer is not None:
            self.writer.close()

    async def request(self, target: str, method: str = "GET", body: bytes = b"",
                      connection: str = "keep-alive") -> tuple[int, dict]:
        head = (f"{method} {target} HTTP/1.1\r\nHost: localhost\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\n"
                f"Connection: {connection}\r\n\r\n")
        self.writer.write(head.encode("iso-8859-1") + body)
        await self.writer.drain()
        raw_head = await self.reader.readuntil(b"\r\n\r\n")
        status = int(raw_head.split(b" ")[1])
        length = 0
        for line in raw_head.decode("iso-8859-1").split("\r\n"):
            key, _, value = line.partition(":")
            if key.strip().lower() == "content-length":
                length = int(value.strip())
        payload = await self.reader.readexactly(length)
        return status, json.loads(payload)


class EventSubscriber:
    """Abonné du flux d'événements : une ligne JSON par événement (§2.3)."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.reader = None
        self.writer = None

    async def connect(self) -> None:
        self.reader, self.writer = await asyncio.open_unix_connection(self.path)

    def close(self) -> None:
        if self.writer is not None:
            self.writer.close()

    async def next_event(self, timeout: float = 5.0) -> tuple[str, str]:
        line = await asyncio.wait_for(self.reader.readline(), timeout)
        if not line:
            raise EOFError("flux d'événements fermé")
        message = json.loads(line)
        return message["event"], message["msg"]


# ------------------------------------------------------------------ (a) HTTP
def test_desktop_mirror() -> None:
    server = SignalingServer(factory=Mock(), identity=Mock())
    emulator = Mock()
    routes = CastRoutes(server, trigger=emulator)
    target = dict(deviceId="PHONE", remote_device_ip="192.0.2.1",
                  desktop_session="a" * 32, desktop_owner="b" * 36)

    def call(action, params=target):
        path = f"/desktop/{action}_mirror?scope=1&params=" + params_of(params)
        return routes.dispatch(parse_target("GET", path))[0]

    with TemporaryDirectory() as folder, patch.dict(os.environ, SYNERGY_TRIGGER_FILE=folder + "/trigger"):
        legacy = Path(folder, "trigger")
        scoped = Path(folder, "trigger.desktop")
        server.sessions.append(Mock())
        assert call("start") == 503
        server.sessions.clear()
        assert call("start", {}) == 400
        assert call("start") == 200 and call("start") == 503
        assert json.loads(scoped.read_text())["params"] == target and not legacy.exists()
        def status(params=target):
            path = "/desktop/mirror_status?scope=1&params=" + params_of(params)
            return routes.dispatch(parse_target("GET", path))[1]["state"]

        assert status() == "waiting"
        other = Mock(peer_ip="192.0.2.2")
        assert server._start_session(other, other) is None
        assert server.desktop_target == target and not server.sessions
        video, audio = Mock(peer_ip="192.0.2.1"), Mock(peer_ip="192.0.2.1")
        with patch("odmf.signaling.CastSession") as factory:
            factory.return_value.disconnected = False
            owned = server._start_session(video, audio)
            assert owned is factory.return_value
            owned.media.desktop_window_state.return_value = "visible"
            assert status() == "visible"
            assert status(dict(target, desktop_owner="c" * 36)) == "ended"
            owned.media.desktop_window_state.return_value = "closed"
            assert status() == "closed"
            assert server._start_session(video, audio) is None
            assert call("stop", dict(target, desktop_owner="c" * 36)) == 200
            owned.end.assert_not_called()
            assert call("stop") == 200 and server.desktop_target is None
            owned.end.assert_called_once()
            assert status() == "ended"
        assert json.loads(scoped.read_text())["event"] == "stop_mirror" and not legacy.exists()
        emulator.assert_not_called()


async def check_http() -> None:
    test_desktop_mirror()
    section("(a) HTTP sur socket Unix — 11 endpoints du sous-ensemble cast")
    factory = FakeMediaFactory()
    events = EventBus(EVENT_PATH, log=lambda message: None)
    await events.start()
    server = SignalingServer(factory=factory, cfg=ControlConfig(port=0, host="127.0.0.1"),
                             identity=Identity.generate(), events=events,
                             log=lambda message: None)
    http = UnixHttpServer(IPC_PATH, CastRoutes(server, log=lambda message: None),
                          log=lambda message: None)
    await http.start()

    check(sorted(ROUTES) == [
        "change_audio_output", "change_hardware_acceleration", "change_image_quality",
        "change_set_short_cut_key", "change_show_front_windows", "change_theme",
        "change_welt_auto_hide", "start_gamecast_setting",
        "start_mirror", "stop_all_cast", "stop_mirror"],
        "11 endpoints : les 9 de NATIFS-CONTRATS §2.2 + change_welt_auto_hide et "
        "change_show_front_windows de l'UI 16.0.33", f"{len(ROUTES)} routes")
    check(os.path.exists(IPC_PATH), "socket Unix IPC créée", IPC_PATH)

    start_mirror = {"remote_device_type": 1, "local_device_type": 1,
                    "component_name": "", "remote_device_ip": "192.168.42.20",
                    "is_same_account": True, "version": "17.100.10",
                    "deviceId": "dev-42", "phone_name": "Find X9",
                    "local_ip": "192.168.42.75", "image_quality": "1080",
                    "welt_auto_hide": True, "show_front_windows": False,
                    "current_language": "fr-FR", "audio_output_source": 0,
                    "main_window_bounds": {"x": 0, "y": 0, "width": 1920,
                                           "height": 1080, "is_focus": True},
                    "application_name": "", "cast_mode": 0, "mirage_from": 1,
                    "shortcut_key": {}, "phone_width": 1272, "phone_height": 2772,
                    "phone_model": "Find X9", "theme": "LIGHT"}
    client = IpcClient(IPC_PATH)
    await client.connect()
    status, reply = await client.request(
        f"/start_mirror?scope=1&params={params_of(start_mirror)}}}")
    check(status == 200 and reply["status"] == 200,
          "/start_mirror?scope=1&params=<base64>}} -> 200 (les }} sont tolérés)",
          json.dumps(reply["data"]))
    check(reply["data"]["width"] == 1272 and reply["data"]["height"] == 2772,
          "les 24 clés de /start_mirror sont décodées", str(reply["data"]["device_id"]))
    check(server.last_start_mirror["remote_device_ip"] == "192.168.42.20",
          "les paramètres arrivent intacts au plan de contrôle")
    signal_path = os.environ["SYNERGY_TRIGGER_FILE"]
    check(os.path.exists(signal_path),
          "signal canal B déposé pour dsp-service sur /start_mirror", signal_path)
    signal = json.loads(Path(signal_path).read_text()) if os.path.exists(signal_path) else {}
    check(signal.get("event") == "start_mirror"
          and signal.get("source") == "cast-service"
          and (signal.get("params") or {}).get("deviceId") == "dev-42",
          "signal canal B : event/source/params", json.dumps(signal)[:160])
    cfg = server.cfg
    check(reply["data"].get("component_name") == "" and cfg.application_name == ""
          and cfg.cast_mode == 0 and cfg.welt_auto_hide is True
          and cfg.show_front_windows is False and cfg.current_language == "fr-FR"
          and cfg.mirage_from == 1 and cfg.is_same_account is True
          and cfg.version == "17.100.10"
          and cfg.main_window_bounds.get("width") == 1920,
          "B13 : les 11 clés ignorées de /start_mirror sont lues et propagées",
          f"lang={cfg.current_language} mode={cfg.cast_mode} same={cfg.is_same_account}")

    status, reply = await client.request(
        f"/start_mirror?scope=1&params=" + params_of({
            "phone_width": 1080, "phone_height": 1920, "component_name": "com.oplus.camera",
            "application_name": "Camera", "cast_mode": 1, "welt_auto_hide": False,
            "show_front_windows": True, "shortcut_key": {"screen_control": "Alt+W"},
            "notify_key": "nkey", "mirage_from": 0, "is_same_account": False,
            "version": "17.2"}))
    check(status == 200 and reply["data"].get("component_name") == "com.oplus.camera"
          and reply["data"].get("application_name") == "Camera"
          and reply["data"].get("cast_mode") == 1
          and reply["data"].get("welt_auto_hide") is False
          and reply["data"].get("show_front_windows") is True
          and server.cfg.notify_key == "nkey" and server.cfg.mirage_from == 0
          and server.cfg.is_same_account is False and server.cfg.version == "17.2"
          and server.cfg.shortcut_keys.get("screen_control") == "Alt+W",
          "/start_mirror app cast : component_name/application_name/cast_mode appliqués",
          json.dumps({k: reply["data"].get(k) for k in (
              "component_name", "application_name", "cast_mode")}))

    status, reply = await client.request(
        "/change_welt_auto_hide?scope=1&params=" + params_of({"weltAutoHide": False}))
    check(status == 200 and reply["data"] == {"weltAutoHide": False}
          and server.cfg.welt_auto_hide is False,
          "/change_welt_auto_hide {weltAutoHide:false} -> 200 + config", json.dumps(reply["data"]))
    status, reply = await client.request(
        "/change_welt_auto_hide?scope=1&params=" + params_of({"weltAutoHide": True}))
    check(status == 200 and reply["data"] == {"weltAutoHide": True},
          "/change_welt_auto_hide {weltAutoHide:true} -> 200")
    status, reply = await client.request(
        "/change_welt_auto_hide?scope=1&params=" + params_of({"weltAutoHide": "oui"}))
    check(status == 400, "/change_welt_auto_hide valeur non booléenne -> 400", reply["msg"])

    status, reply = await client.request(
        "/change_show_front_windows?scope=1&params=" + params_of({"showFrontWindows": True}))
    check(status == 200 and reply["data"] == {"showFrontWindows": True}
          and server.cfg.show_front_windows is True,
          "/change_show_front_windows {showFrontWindows:true} -> 200 + config",
          json.dumps(reply["data"]))
    status, reply = await client.request(
        "/change_show_front_windows?scope=1&params=" + params_of({"showFrontWindows": 2}))
    check(status == 400, "/change_show_front_windows valeur non booléenne -> 400", reply["msg"])

    status, reply = await client.request(
        f"/start_mirror?scope=1&params={params_of(start_mirror)}")
    check(status == 200, "/start_mirror sans les }} -> 200 (les deux formes acceptées)")

    status, reply = await client.request(
        "/start_mirror?scope=1&params=" + params_of({"phone_width": 1080,
                                                     "phone_height": 1920,
                                                     "image_quality": "720"}))
    check(reply["data"]["width"] == 1080, "cible mise à jour (1080x1920)")
    check(reply["data"]["image_quality"] == "720", "image_quality mémorisée")

    status, reply = await client.request(
        "/change_image_quality?scope=1&params=" + params_of({"image_quality": "1440"}))
    check(status == 200 and reply["data"] == {"image_quality": "1440"},
          "/change_image_quality 1440 -> 200", json.dumps(reply["data"]))
    status, reply = await client.request(
        "/change_image_quality?scope=1&params=" + params_of({"image_quality": "999"}))
    check(status == 400 and "image_quality" in reply["msg"],
          "/change_image_quality hors auto|720|1080|1440 -> 400", reply["msg"])

    status, reply = await client.request(
        "/change_audio_output?scope=1&params=" + params_of({"audio_output_source": 1}))
    check(status == 200 and reply["data"] == {"audio_output_source": 1},
          "/change_audio_output 1 (téléphone) -> 200")
    status, reply = await client.request(
        "/change_audio_output?scope=1&params=" + params_of({"audio_output_source": 7}))
    check(status == 400, "/change_audio_output hors 0|1 -> 400")

    status, reply = await client.request(
        "/change_theme?scope=1&params=" + params_of({"theme": "DARK"}))
    check(status == 200 and reply["data"] == {"theme": "DARK"}, "/change_theme DARK -> 200")
    status, reply = await client.request(
        "/change_theme?scope=1&params=" + params_of({"theme": "BLEU"}))
    check(status == 400, "/change_theme hors LIGHT|DARK -> 400")

    status, reply = await client.request(
        "/change_set_short_cut_key?scope=1&params="
        + params_of({"screenshot": "Alt+Shift+S", "fullscreen": "Alt+F"}))
    keys = reply["data"]["shortcut_key"]
    check(status == 200 and keys.get("screenshot") == "Alt+Shift+S"
          and keys.get("fullscreen") == "Alt+F"
          and keys.get("screen_control") == "Alt+W",
          "/change_set_short_cut_key 2 touches -> 200 (fusion avec /start_mirror)",
          json.dumps(keys))

    status, reply = await client.request(
        "/change_hardware_acceleration?scope=1&params="
        + params_of({"isFirstLaunch": True, "switch": True}))
    check(status == 200 and reply["data"] == {"supported": True, "switch": True,
                                             "isFirstLaunch": True},
          "/change_hardware_acceleration -> {supported, switch, isFirstLaunch} (§4.3)",
          json.dumps(reply["data"]))

    status, reply = await client.request(
        "/stop_mirror?scope=1&params=" + params_of({"component_name": "com.oplus.app",
                                                    "device_id": "dev-42"}))
    check(status == 200 and reply["data"] == {"closed": 0},
          "/stop_mirror -> 200 (aucune session vivante)", json.dumps(reply["data"]))

    status, reply = await client.request("/stop_all_cast")
    check(status == 200 and reply["data"] == {"closed": 0},
          "/stop_all_cast sans params -> 200", json.dumps(reply["data"]))
    status, reply = await client.request('/stop_all_cast?scope=1&params=""')
    check(status == 200, '/stop_all_cast?params="" (corps vide de l\'officiel) -> 200')

    status, reply = await client.request("/start_gamecast_setting?scope=1&params="
                                         + params_of({}))
    check(status == 200, "/start_gamecast_setting -> 200")

    status, reply = await client.request(
        "/start_mirror?scope=1&params=" + base64.b64encode(b"pas du json").decode())
    check(status == 400, "params valide en base64 mais non JSON -> 400", reply["msg"])

    status, reply = await client.request("/endpoint_inconnu")
    check(status == 404, "endpoint inconnu -> 404", reply["msg"])

    status, reply = await client.request("/start_mirror", method="POST",
                                         body=json.dumps({"phone_width": 1440,
                                                          "phone_height": 3120}).encode())
    check(status == 200 and reply["data"]["width"] == 1440,
          "POST avec corps JSON accepté (params absents)", json.dumps(reply["data"]))
    check(http.requests >= 16, "toutes les requêtes servies sur la même socket",
          f"{http.requests} requêtes")
    client.close()

    # --- (b) événements ---------------------------------------------------
    section("(b) flux d'événements — {event, msg} avec msg en chaîne")
    check(len(EVENTS) == 13, "vocabulaire cast_callback de 13 événements (§2.3)",
          str(len(EVENTS)))
    events.service_ready()
    subscriber = EventSubscriber(EVENT_PATH)
    await subscriber.connect()
    name, message = await subscriber.next_event()
    check(name == "cast_service_enable",
          "cast_service_enable rejoué à l'abonné qui arrive après coup", name)
    check(isinstance(message, str) and json.loads(message) == {},
          "msg est une CHAÎNE JSON (double encodage §2.3)", repr(message))

    client = IpcClient(IPC_PATH)
    await client.connect()
    await client.request("/change_audio_output?scope=1&params="
                         + params_of({"audio_output_source": 0}))
    name, message = await subscriber.next_event()
    body = json.loads(message)
    check(name == "onAudioOutputChanged" and body == {"audio_output_source": 0},
          "onAudioOutputChanged émis par /change_audio_output", repr(message))

    events.emit("onImageQualityChanged", {"image_quality": "1080"})
    name, message = await subscriber.next_event()
    check(name == "onImageQualityChanged" and json.loads(message)["image_quality"] == "1080",
          "onImageQualityChanged passe par le bus")
    events.cast_success({"frames": 1})
    name, message = await subscriber.next_event()
    check(name == "onCastSuccess", "onCastSuccess passe par le bus", name)
    events.cast_failed("décodage")
    name, message = await subscriber.next_event()
    check(name == "onCastFailed" and json.loads(message) == {"error": "décodage"},
          "onCastFailed porte l'erreur", repr(message))
    events.cast_end()
    name, message = await subscriber.next_event()
    check(name == "onCastEnd", "onCastEnd passe par le bus", name)
    events.show_front_windows({"show": True})
    name, _ = await subscriber.next_event()
    check(name == "onShowFrontWindows", "onShowFrontWindows passe par le bus", name)

    client = IpcClient(IPC_PATH)
    await client.connect()
    status, _ = await client.request(
        "/change_show_front_windows?scope=1&params=" + params_of({"showFrontWindows": True}))
    name, message = await subscriber.next_event()
    check(status == 200 and name == "onShowFrontWindows"
          and json.loads(message) == {"showFrontWindows": True},
          "/change_show_front_windows émet onShowFrontWindows {showFrontWindows}", message)
    client.close()

    try:
        events.emit("onInvention", {})
        check(False, "événement hors vocabulaire refusé")
    except ValueError:
        check(True, "événement hors vocabulaire refusé")

    events.service_unable("arrêt")
    name, _ = await subscriber.next_event()
    check(name == "cast_service_unable", "cast_service_unable émis à l'arrêt", name)
    check(events.emitted >= 7, "compteur d'émissions", str(events.emitted))

    subscriber.close()
    client.close()
    await http.stop()
    await events.stop()


def check_helpers() -> None:
    section("(a) décodage des params")
    check(decode_params(params_of({"a": 1})) == {"a": 1}, "base64(JSON) -> dict")
    check(decode_params(params_of({"a": 1}) + "}}") == {"a": 1},
          "base64(JSON) + }} -> dict identique (tolérance de l'officiel)")
    check(decode_params(base64.b64encode(
        b"{\"a\":1}").decode().replace("=", "")) == {"a": 1},
        "padding base64 absent -> complété")
    check(decode_params("") == {}, "params vide -> {}")
    check(decode_params("IiI=") == {},
          "UI 16.0.33 /stop_all_cast : base64(\"\") -> {} (pas de 400)")
    check(decode_params(base64.b64encode(b"[1]").decode()) == {},
          "JSON non objet -> {}")
    check(decode_params(base64.b64encode(
        b"%7B%22a%22%3A1%7D").decode()) == {"a": 1},
        "scope=5 : base64(encodeURIComponent(JSON)) accepté")
    check(decode_params(base64.b64encode(json.dumps(
        {"clé": "valeur accentuée"}).encode()).decode()) == {"clé": "valeur accentuée"},
        "UTF-8 non ASCII conservé")


async def main_async() -> None:
    try:
        os.unlink(os.environ["SYNERGY_TRIGGER_FILE"])
    except OSError:
        pass
    await check_http()
    try:
        os.unlink(os.environ["SYNERGY_TRIGGER_FILE"])
    except OSError:
        pass


def main() -> int:
    check_helpers()
    asyncio.run(main_async())
    return report()


if __name__ == "__main__":
    sys.exit(main())
