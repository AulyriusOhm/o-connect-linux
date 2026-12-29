"""Autotest du trigger adb émulateur branche sur `/start_mirror` (commande factice).

    python3 src/cast-service/selftest_emulator_trigger.py

Aucun adb réel n'est lancé : `ADB` pointe vers un script factice qui enregistre
ses arguments (ou dort pour prouver le timeout).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import shlex
import socket
import stat
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import emulator_trigger                                      # noqa: E402
from ipc.http_server import UnixHttpServer                   # noqa: E402
from ipc.routes import CastRoutes                            # noqa: E402

RESULTS: list[tuple[bool, str, str]] = []

ENV_KEYS = (
    "OC_EMULATOR_CAST_TRIGGER", "OC_EMULATOR_SERIAL", "ADB",
    "OC_EMULATOR_TRIGGER_TIMEOUT", "OC_LAN_HOST_IP", "OC_CAST_MAC",
    "OC_CAST_DEV_ID", "OC_CAST_DEV_TYPE", "OC_CAST_DEV_NAME",
    "SYNERGY_TRIGGER_FILE", "DSP_DEVICE_NAME", "OCONNECT_DEVICE_NAME",
)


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
    print(("\nSELF-CHECK TRIGGER ÉMULATEUR OK   " if ok
           else "\nSELF-CHECK TRIGGER ÉMULATEUR ÉCHEC ")
          + f"({len(RESULTS)} vérifications, {sum(1 for r in RESULTS if r[0])} ok)")
    return 0 if ok else 1


@contextlib.contextmanager
def env(values: dict):
    saved = {key: os.environ.get(key) for key in ENV_KEYS}
    try:
        for key in ENV_KEYS:
            os.environ.pop(key, None)
        for key, value in values.items():
            if value is not None:
                os.environ[key] = str(value)
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def wait_for(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def make_fake_adb(directory: Path, name: str, out: Path, *, sleep: bool = False,
                  exit_code: int = 0, stderr: str = "") -> Path:
    script = directory / name
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, sys, time\n"
        f"if {sleep!r}:\n"
        "    time.sleep(30)\n"
        f"with open({str(out)!r}, 'w', encoding='utf-8') as handle:\n"
        "    json.dump(sys.argv[1:], handle)\n"
        f"if {stderr!r}:\n"
        f"    sys.stderr.write({stderr!r})\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


class DummyService:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def start_mirror(self, params: dict) -> dict:
        self.calls.append(params)
        return {"device_id": params.get("deviceId"), "image_quality": "auto",
                "width": 1272, "height": 2772, "fps": 60}


def official_target(params: dict) -> str:
    encoded = base64.b64encode(json.dumps(params, separators=(",", ":")).encode()).decode()
    return "/start_mirror?scope=1&params=" + encoded + "}}"


async def http_get(socket_path: str, target: str) -> tuple[int, dict]:
    reader, writer = await asyncio.open_unix_connection(socket_path)
    writer.write(f"GET {target} HTTP/1.1\r\nHost: localhost\r\n"
                 "Connection: close\r\n\r\n".encode("iso-8859-1"))
    await writer.drain()
    head = await reader.readuntil(b"\r\n\r\n")
    length = 0
    for line in head.decode("iso-8859-1").split("\r\n"):
        key, _, value = line.partition(":")
        if key.strip().lower() == "content-length":
            length = int(value.strip())
    body = await reader.readexactly(length)
    writer.close()
    return int(head.split(b" ")[1]), json.loads(body)


def check_defaults() -> None:
    section("(a) configuration par défaut et surcharges env")
    with env({}):
        check(emulator_trigger.enabled(), "OC_EMULATOR_CAST_TRIGGER absent -> activé")
        check(emulator_trigger.serial() == "192.168.42.10:5555",
              "série par défaut 192.168.42.10:5555", emulator_trigger.serial())
        adb = emulator_trigger.adb_path()
        check(adb.endswith("Android/Sdk/platform-tools/adb")
              and not adb.startswith("~"),
              "ADB par défaut ~/Android/Sdk/platform-tools/adb développé", adb)
        argv = emulator_trigger.command()
        expected = [
            adb, "-s", "192.168.42.10:5555", "shell",
            "am", "startservice",
            "-n", "com.oplus.linker/.synergy.castengine.engine.pc.PcCastEngineService",
            "-a", "dev.trigger.near",
            "--es", "OAFBackGroundScanRemoteIP", "192.168.42.1",
            "--es", "OAFBackGroundScanRemoteMAC", "AABBCCDDEEFF",
            "--es", "OAFBackGroundScanDeviceID", "9F0928687F48",
            "--ei", "OAFBackGroundScanDeviceType", "6",
            "--es", "OAFBackGroundScanKSCDeviceName", shlex.quote(socket.gethostname()),
        ]
        check(argv == expected, "commande adb du trigger 14.x exacte",
              " ".join(argv[1:]))
        check(emulator_trigger.timeout_seconds() == 5.0,
              "timeout par défaut 5 s", str(emulator_trigger.timeout_seconds()))

    with env({"DSP_DEVICE_NAME": "PC du salon", "OCONNECT_DEVICE_NAME": "Autre"}):
        check(emulator_trigger.command()[-1] == "'PC du salon'", "nom DSP protégé pour adb shell")
    with env({"OC_EMULATOR_CAST_TRIGGER": "0"}):
        check(not emulator_trigger.enabled(), "OC_EMULATOR_CAST_TRIGGER=0 -> désactivé")
    with env({"ADB": "/opt/adb", "OC_EMULATOR_SERIAL": "10.0.0.7:5555",
              "OC_EMULATOR_TRIGGER_TIMEOUT": "0.4", "OC_LAN_HOST_IP": "10.0.0.1",
              "OC_CAST_MAC": "001122334455", "OC_CAST_DEV_ID": "CAFE",
              "OC_CAST_DEV_TYPE": "9", "OC_CAST_DEV_NAME": "Phone"}):
        argv = emulator_trigger.command()
        custom = [
            "/opt/adb", "-s", "10.0.0.7:5555", "shell", "am", "startservice",
            "-n", "com.oplus.linker/.synergy.castengine.engine.pc.PcCastEngineService",
            "-a", "dev.trigger.near",
            "--es", "OAFBackGroundScanRemoteIP", "10.0.0.1",
            "--es", "OAFBackGroundScanRemoteMAC", "001122334455",
            "--es", "OAFBackGroundScanDeviceID", "CAFE",
            "--ei", "OAFBackGroundScanDeviceType", "9",
            "--es", "OAFBackGroundScanKSCDeviceName", "Phone",
        ]
        check(argv == custom,
              "ADB, OC_EMULATOR_SERIAL et extras surchargés", " ".join(argv))
        check(emulator_trigger.timeout_seconds() == 0.4,
              "OC_EMULATOR_TRIGGER_TIMEOUT surchargé")
    with env({"OC_EMULATOR_TRIGGER_TIMEOUT": "n'importe quoi"}):
        check(emulator_trigger.timeout_seconds() == 5.0,
              "timeout invalide -> défaut 5 s")


def check_disabled(tmp: Path) -> None:
    section("(b) désactivé : aucun sous-processus")
    out = tmp / "disabled.json"
    adb = make_fake_adb(tmp, "adb-disabled", out)
    logs: list[str] = []
    with env({"OC_EMULATOR_CAST_TRIGGER": "0", "ADB": str(adb)}):
        proc = emulator_trigger.trigger(log=logs.append)
    check(proc is None, "trigger() renvoie None quand désactivé")
    time.sleep(0.2)
    check(not out.exists(), "l'adb factice n'a pas été exécuté")
    check(any("désactivé" in line for line in logs),
          "journal : trigger désactivé", " | ".join(logs))


def check_trigger(tmp: Path) -> None:
    section("(c) trigger activé : commande factice non bloquante")
    out = tmp / "enabled.json"
    adb = make_fake_adb(tmp, "adb-enabled", out)
    logs: list[str] = []
    with env({"OC_EMULATOR_CAST_TRIGGER": "1", "ADB": str(adb),
              "OC_EMULATOR_SERIAL": "192.168.42.10:5555"}):
        expected = emulator_trigger.command()
        started = time.monotonic()
        proc = emulator_trigger.trigger(log=logs.append)
        elapsed = time.monotonic() - started
        check(proc is not None and proc.pid > 0, "trigger() renvoie le Popen")
        check(elapsed < 0.5, "trigger() rend la main immédiatement",
              f"{elapsed * 1000:.0f} ms")
        if proc is None:
            check(False, "l'adb factice a été exécuté")
            return
        check(wait_for(out.exists), "l'adb factice a été exécuté")
        recorded = json.loads(out.read_text()) if out.exists() else []
        check(recorded == expected[1:],
              "arguments transmis = command()[1:] (série, service, extras)",
              " ".join(recorded[:8]))
        check(wait_for(lambda: any("adb OK" in line for line in logs)),
              "journal : résultat adb consigné", " | ".join(logs[-2:]))


async def check_hook(tmp: Path) -> None:
    section("(d) hook /start_mirror sur la socket IPC (réponse inchangée)")
    out = tmp / "hook.json"
    adb = make_fake_adb(tmp, "adb-hook", out)
    service = DummyService()
    logger = logging.getLogger("cast.emulator")
    records: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = Capture()
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    socket_path = str(tmp / "cast-ipc.sock")
    http = UnixHttpServer(socket_path, CastRoutes(service, log=lambda _m: None),
                          log=lambda _m: None)
    try:
        await http.start()
        params = {"deviceId": "EMU01", "phone_width": 1272, "phone_height": 2772,
                  "image_quality": "auto"}
        signal = tmp / "synergy-trigger.json"
        with env({"OC_EMULATOR_CAST_TRIGGER": "1", "ADB": str(adb),
                  "OC_EMULATOR_SERIAL": "192.168.42.10:5555",
                  "SYNERGY_TRIGGER_FILE": str(signal)}):
            started = time.monotonic()
            status, reply = await http_get(socket_path, official_target(params))
            elapsed = time.monotonic() - started
        check(status == 200 and reply["status"] == 200,
              "/start_mirror?scope=1&params=<b64>}} -> 200", json.dumps(reply))
        expected_data = {"device_id": "EMU01", "image_quality": "auto",
                         "width": 1272, "height": 2772, "fps": 60}
        check(reply["data"] == expected_data,
              "réponse = celle du plan de contrôle (inchangée)",
              json.dumps(reply["data"]))
        check(service.calls == [params], "les paramètres arrivent au service")
        check(signal.exists(), "signal canal B déposé par /start_mirror", str(signal))
        payload = json.loads(signal.read_text()) if signal.exists() else {}
        check(payload.get("event") == "start_mirror"
              and payload.get("source") == "cast-service"
              and (payload.get("params") or {}).get("deviceId") == "EMU01",
              "signal canal B : event/source/params", json.dumps(payload)[:160])
        check(elapsed < 1.0, "réponse IPC non ralentie par le trigger adb",
              f"{elapsed * 1000:.0f} ms")
        check(wait_for(out.exists), "l'adb factice a été lancé par /start_mirror")
        recorded = json.loads(out.read_text()) if out.exists() else []
        with env({"ADB": str(adb), "OC_EMULATOR_SERIAL": "192.168.42.10:5555"}):
            expected = emulator_trigger.command()[1:]
        check(recorded == expected, "commande adb issue du hook conforme",
              " ".join(recorded[:8]))
        check(wait_for(lambda: any("adb OK" in line for line in records)),
              "journal cast.emulator : adb OK", " | ".join(records[-2:]))

        section("(e) trigger en échec : la réponse reste 200")
        def boom():
            raise RuntimeError("boom")
        broken = UnixHttpServer(str(tmp / "cast-ipc-boom.sock"),
                                CastRoutes(service, log=lambda _m: None, trigger=boom),
                                log=lambda _m: None)
        await broken.start()
        try:
            with env({"SYNERGY_TRIGGER_FILE": str(tmp / "boom-trigger.json")}):
                status, reply = await http_get(str(tmp / "cast-ipc-boom.sock"),
                                               official_target(params))
        finally:
            await broken.stop()
        check(status == 200 and reply["status"] == 200
              and reply["data"]["device_id"] == "EMU01",
              "trigger qui lève -> /start_mirror répond quand même 200",
              json.dumps(reply))
    finally:
        await http.stop()
        logger.removeHandler(handler)
        logger.setLevel(old_level)


def check_timeout(tmp: Path) -> None:
    section("(f) timeout court : sous-processus tué, trigger non bloquant")
    out = tmp / "timeout.json"
    adb = make_fake_adb(tmp, "adb-sleep", out, sleep=True)
    logs: list[str] = []
    with env({"OC_EMULATOR_CAST_TRIGGER": "1", "ADB": str(adb),
              "OC_EMULATOR_TRIGGER_TIMEOUT": "0.3"}):
        started = time.monotonic()
        proc = emulator_trigger.trigger(log=logs.append)
        elapsed = time.monotonic() - started
        check(proc is not None and elapsed < 0.5,
              "trigger() avec adb bloquant rend la main", f"{elapsed * 1000:.0f} ms")
        if proc is None:
            check(False, "adb bloquant tué après le timeout")
            return
        killed = wait_for(lambda: proc.poll() is not None, 3.0)
        check(killed, "adb bloquant tué après le timeout",
              f"code={proc.poll()}")
        check(wait_for(lambda: any("timeout" in line for line in logs)),
              "journal : timeout consigné", " | ".join(logs))


def check_missing_adb(tmp: Path) -> None:
    section("(g) adb introuvable : erreur journalisée, aucune exception")
    logs: list[str] = []
    with env({"OC_EMULATOR_CAST_TRIGGER": "1",
              "ADB": str(tmp / "absent" / "adb")}):
        proc = emulator_trigger.trigger(log=logs.append)
    check(proc is None, "trigger() renvoie None si adb absent")
    check(any("non lancé" in line for line in logs),
          "journal : adb non lancé", " | ".join(logs))


def check_failure(tmp: Path) -> None:
    section("(h) adb en échec : code et stderr remontés dans le journal")
    out = tmp / "fail.json"
    adb = make_fake_adb(tmp, "adb-fail", out, exit_code=1,
                        stderr="\nerror: device offline\n\n")
    logs: list[str] = []
    with env({"OC_EMULATOR_CAST_TRIGGER": "1", "ADB": str(adb)}):
        proc = emulator_trigger.trigger(log=logs.append)
    check(proc is not None, "trigger() renvoie le Popen (échec adb)")
    check(wait_for(lambda: any("adb code 1" in line for line in logs)),
          "journal : code de sortie adb 1", " | ".join(logs))
    check(wait_for(lambda: any("error: device offline" in line for line in logs)),
          "journal : dernière ligne stderr adb remontée", " | ".join(logs))


def main() -> int:
    check_defaults()
    with tempfile.TemporaryDirectory(prefix="cast-trigger-") as name:
        tmp = Path(name)
        check_disabled(tmp)
        check_trigger(tmp)
        asyncio.run(check_hook(tmp))
        check_timeout(tmp)
        check_missing_adb(tmp)
        check_failure(tmp)
    return report()


if __name__ == "__main__":
    sys.exit(main())
