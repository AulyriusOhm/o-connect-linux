"""Moteur protocole téléphone de dsp-service (`DspEngine`, docs/CONTRATS-DSP.md §2.4).

Remplace le rôle protocole de `daemon/devicespace.exe` + `datatrans.dll` : SDP
(découverte), SCP (appairage/canal chiffré), EPI/TL (transport datatrans chiffré)
et databus bidirectionnel (topic `Oplus_Cast`, `Oplus_MacConnect`, …).

Repris tel quel du legacy éprouvé (`oconnect-linux/src/oconnect/protocol/`) :
  * `sdp.py`  ← `sdp_responder.py` : ANNOUNCE (MAN/NS/DSP/CSP/DMS/PDID/AD/DT/DN/
    VIRTUAL_IP), réponse aux QUERY.
  * `scp.py`  ← `scp_responder.py` : trames 12 o. + protobuf, miroir hello/fiche,
    ver, salt, key-change (ECDH P-256, HKDF-SHA256), oobkey-finished (nonce canal),
    canal AES-256-GCM, `SYNC_SECURE` (notre `ksc` 16 o. + `kscAlias` 6 o.).
  * `epi.py`  ← `epi_server.py` + `epi_tl.py` : OFFER, AUTH_REQUEST/RESPONSE/
    CONFIRM (HMAC-SHA512[:8] sur `ksc`), type 0 (Capex, PORT-REQUEST, trame TL
    `20 04 00 01`), DBR (src/seq/msgType/payload), HELLO, databus `dbs_msg_*`.
  * `cast.py` ← `epi_tl.py` (`cast_sequence`, `conflict_gate`, `dbs_extra_msgs`,
    `cast_params`, `cast_sync_payload`) + correctifs `docs/ETAT-CAST.md`.
  * `tl.py`   ← crypto TL et tramage DBR (fonctions pures, sans état de module).

Points tranchés pour le portage Linux (à connaître du socle `dsp-ipc`) :
  1. **Async/await** : `start`/`stop`/`publish` sont des coroutines ; toute la
     machinerie réseau est `asyncio`. `publish` et `local_device`/`remote_devices`
     n'ont pas à être appelés hors boucle.
  2. **Ports** : configurés par `DSP_SDP_PORT` (10150), `DSP_SCP_PORT` (10152),
     `DSP_EPI_PORTS` (46888,47888,48888), `DSP_HOST` (0.0.0.0). `0` = port
     éphémère ; les ports réellement liés sont exposés dans `engine.ports`
     (`{"sdp", "scp", "epi"}`) — utile aux tests locaux. `CSP` de l'ANNOUNCE
     annonce le port SCP réellement lié (le legacy annonçait 10151, port mort).
  3. **Identité ODMF** : `odmf_auth_info` lit `identity_path` (défaut
     `/tmp/oplus-cast-identity.json`, publié par cast-service), surcharge
     `ODMF_AUTH` conservée. Absent/invalide ⇒ `CastConfigError`, `rsp_odmf_key`
     non publié (jamais de faux JSON).
  4. **Signalisation ODMF (7236)** : NON ouverte par le moteur — c'est
     cast-service qui écoute et publie son identité (docs/ARCHITECTURE.md). Le
     moteur transmet `port` (`CAST_PORT`, 7236) et `server_ip`
     (`CAST_SERVER_IP` sinon `local_ip`) dans `CastParams`.
  5. **Identité SCP** : le legacy signait `tpks` avec la clé Windows `ndsf.db`
     (absente sous Linux). Le moteur persiste sa propre clé ECDSA P-256
     (`/tmp/oplus-dsp-scp-identity.pem`, surcharge `OCONNECT_SCP_IDENTITY_KEY`)
     et émet `pk` = point public brut (64 o.) et `pks` = auto-signature ; un
     fichier au format legacy reste lisible via `SCP_IDENTITY_JSON`.
  6. **KSC** : `KSC_HEX` / `KSC_ALIAS_HEX` (défauts legacy) comme clé de l'auth
     EPI ; le téléphone la reçoit dans `SYNC_SECURE` pendant le canal SCP.
  7. **Pas de WebSocket synergy** (le legacy en ouvrait un sur 8080), pas de
     sonde du port 10153, pas de TL keepalive (`TL_KEEPALIVE=0` par défaut
     legacy). Le heartbeat 16005 (`SYNERGY_HB_SECS`, 2 s) et la réponse
     `action.tv.synergy.heartbeat.response` sont conservés.
  8. **Séquence cast** : déclenchée (a) à la première trame DBR de données de la
     session **si** `DSP_CAST_AUTOSTART=1` (opt-in, désactivé par défaut : une
     simple connexion n'ouvre pas le miroir), (b) à la
     réception de `phone_start_mirror` du téléphone (`Oplus_MacConnect` ou
     `cast_ability_sync`), (c) par `publish()` sur `Oplus_MacConnect`/`Oplus_Cast`
     avec `key="phone_start_mirror"`, (d) par le trigger `/start_mirror` de
     cast-service (`SYNERGY_TRIGGER_FILE`) : envoi `SynergyCmd start_mirror` sur
     le canal B s'il y a un client WS **et** publication `Oplus_Cast`
     (`rsp_odmf_key` + extras) sur les sessions TL même sans client WS (chemin
     téléphone 17.x legacy, switch `DSP_PC_START_MIRROR`, défaut 1).
     Correctifs ETAT-CAST : `screen_record_authorize`
     reçu ⇒ réponse `{allow_value: 0}` (garde `record_authorized_reply` par
     tentative de séquence), `CAST_EXTRA` par défaut
     `resolution=12722772,screen_record_authorize=0` (0 = ON_ALLOW,
     1 = ON_DISALLOW, 2 = ON_DIALOG d'après `CastScreenRecordAuthorize` 17.20.11).
  9. **Événements** : `on_event(event, body)` est appelé de façon synchrone dans
     la boucle — le socle relaie sur `/tmp/oplus-dsp-event` :
       ("databus", {"topic": str, "msg": str, "device_id": str}) — `msg` est le
         JSON (chaîne) du `dbs_msg_payload` reçu, ex. `{"key":…,"value":…}` ;
         émis aussi par le moteur juste après `onConnected` pour `Oplus_MacConnect`
         `{"key":"switchStatus","value":"<JSON>"}` (bouton cast de l'UI 16.0.33 :
         `getHaveShowCastButton` exige `deviceType != 10` et `CastAbility >= 1000`) ;
       ("filetransfer", {event, direction, cmd, cmd_name, body, files, ts})
         — événements `file_transfer` du canal B (1001→1002, 1004, 2001…) ;
       ("agent_found", device) / ("peer_info", device) / ("agent_lost",
         {"deviceId": str}) — `device` inclut `deviceId`, `deviceName`,
         `deviceType`, `ip`, `deviceIp`, `isSameAccount`, `online`, `connected`,
         `abilityInfo` (`Resolution`, `PhoneModel`).
  10. **`publish(topic, payload, device_id=None) -> int`** : envoie un message
      `msg_normal_topic_data` (DBR 42) aux sessions TL connectées (`device_id`
      filtre sur l'id hexadécimal 12 o.) et rend le nombre de destinataires
      joignables. `payload` dict/list est sérialisé en chaîne JSON dans
      `dbs_msg_payload` (format natif 17.x) ; une chaîne est transmise telle
      quelle (`{"key":…,"value":…}`).
  11. **`device_id`** : 12 hexadécimaux (ex. `9F0928687F48`), normalisé en
      majuscules côté API (`deviceId`), en minuscules dans les trames DBR.
  12. **Limite connue** : le socle (`ipc/`) adapte la forme exacte des charges
      `databus_callback` / `onAgentFound` / `get_local_device` / `get_remote_device`
      aux attentes du JS officiel ; le moteur fournit les objets ci-dessus.
  13. **Serveur HTTP de fichiers (T39)** : `filehttp.FileHttpServer` démarre avec
      le moteur (`DSP_FILE_HTTP=1` par défaut ; `0/false/off/no` le désactive) sur
      `DSP_FILE_HTTP_HOST` (défaut `DSP_HOST`) et `DSP_FILE_HTTP_PORT` (défaut `0`
      = éphémère ; port réel dans `ports["file_http"]`). IP annoncée :
      `DSP_FILE_HTTP_PUBLIC_IP` sinon `local_ip` (127.0.0.1 si 0.0.0.0). Dossier de
      réception tél→PC : `DSP_FILE_RECV_DIR` (défaut `/tmp/oplus-file-recv`),
      taille max `DSP_FILE_MAX_UPLOAD`. `send_file_to_phone`/`push_file_to_phone`
      injectent l'IP/le port réels dans 2001 quand ils sont omis (ou 0) et
      enregistrent les entrées `path` (fichier local → `fileUri` = URL HTTP) ;
      1004 réserve un `uploadUrl` par fichier dans `incoming_files` ; un upload
      terminé (taille+MD5 vérifiés) émet 1006 (`DSP_FILE_AUTO_DONE=1`), un échec
      émet 1005. 2002/1005 annulent les flux HTTP de la session.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import subprocess
import uuid
from typing import Callable, Optional

from config import DEVICE_NAME
from . import cast as cast_mod
from . import (adb_input, epi, filehttp, filetransfer, kms, mirror_input, scp,
               sdp, synergy, wfd)
from .cast import CastConfigError

__all__ = ["DspEngine", "CastConfigError", "switch_status"]

SWITCH_STATUS_KEY = "switchStatus"
SWITCH_STATUS_RESOLUTION = "1272*2772"
KEY_INCALLUI_INFO = "incallui_info"


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def _parse_json(raw):
    if isinstance(raw, (dict, list)):
        return raw
    if not isinstance(raw, str):
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _filehttp_public_ip(local_ip: str, override: str) -> str:
    text = (override or "").strip()
    if text:
        return text
    local = (local_ip or "").strip()
    if local and local not in ("0.0.0.0", "::"):
        return local
    return "127.0.0.1"


_PREFIX_CACHE: dict[str, int] = {}


def _local_prefix_len(local_ip: str) -> int:
    """Longueur de préfixe réelle de l'interface portant `local_ip` (`ip -j addr`).

    Repli /24 (IPv4) ou /64 (IPv6) si iproute2 est absent ou l'IP introuvable.
    """
    ip = (local_ip or "").strip()
    if ip in _PREFIX_CACHE:
        return _PREFIX_CACHE[ip]
    prefix: Optional[int] = None
    try:
        out = subprocess.run(["ip", "-j", "addr"], capture_output=True, text=True,
                             timeout=2, check=False).stdout
        for interface in json.loads(out or "[]"):
            for info in interface.get("addr_info") or []:
                if info.get("local") == ip and info.get("prefixlen") is not None:
                    prefix = int(info["prefixlen"])
                    break
            if prefix is not None:
                break
    except (OSError, ValueError, subprocess.SubprocessError):
        prefix = None
    if prefix is None:
        try:
            prefix = 24 if ipaddress.ip_address(ip).version == 4 else 64
        except ValueError:
            prefix = 24
    _PREFIX_CACHE[ip] = prefix
    return prefix


def _same_local_subnet(ip: str, local_ip: str) -> bool:
    try:
        target = ipaddress.ip_address((ip or "").strip())
        local = ipaddress.ip_address((local_ip or "").strip())
    except ValueError:
        return False
    if target.version != local.version:
        return False
    prefix = _local_prefix_len(str(local))
    try:
        return target in ipaddress.ip_network(f"{local}/{prefix}", strict=False)
    except ValueError:
        return False


def _norm_device_id(device_id: str) -> str:
    text = (device_id or "").strip()
    if len(text) != 12:
        raise ValueError(f"device_id attendu 12 hexadécimaux, reçu {device_id!r}")
    try:
        bytes.fromhex(text)
    except ValueError:
        raise ValueError(f"device_id non hexadécimal : {device_id!r}") from None
    return text.upper()


def switch_status(device_name: str = "", resolution: str = "",
                  phone_model: str = "") -> dict:
    """Charge du databus `switchStatus` (topic `Oplus_MacConnect`).

    Lue par le main officiel (`topicMacReceived` → handler `SWITCH_STATUS`,
    background.js@185174) qui calcule `isCastButton` via `getHaveShowCastButton`
    (background.js@138815) : `deviceType != PAD(10)` et
    `CastAbility >= IsSupportCastVersion(1000)`, puis émet `HAVE_CAST_ABILITY`
    (`isCastButton` → `store.isHaveCastButton`, bouton cast de la carte et
    entrée « Projection »). `Resolution` alimente `phone_width`/`phone_height`
    de `/start_mirror`, `PhoneModel` son `phone_model`.
    """
    res = resolution or SWITCH_STATUS_RESOLUTION
    return {
        "OPverionCode": os.environ.get("DSP_OP_VERSION", "160000000"),
        "Synergy_CastUnlock_Version": "2000",
        "crossdeviceClipboardVersion": "2000",
        "CastAbility": 1000,
        "GameCastAbility": 1000,
        "CrossNotifyAbility": 1,
        "Resolution": res,
        "BigResolution": res,
        "PhoneModel": phone_model or device_name or "O+ Connect",
    }


class DspEngine:
    def __init__(self, *, device_id: str, device_name: str, device_type: int,
                 local_ip: str, identity_path: str,
                 log: Callable[[str], None],
                 on_event: Callable[[str, dict], None],
                 connect_auth: bool = False) -> None:
        self.device_id = _norm_device_id(device_id)
        self.device_name = device_name or DEVICE_NAME
        self.device_type = int(device_type)
        self.phone_device_type = int(os.environ.get("DSP_PHONE_DEVICE_TYPE", "8"))
        self.local_ip = local_ip
        self.identity_path = identity_path
        self.log = log
        self.on_event = on_event

        self._sdp_port = int(os.environ.get("DSP_SDP_PORT", "10150"))
        self._scp_port = int(os.environ.get("DSP_SCP_PORT", "10152"))
        raw_ports = os.environ.get("DSP_EPI_PORTS", "46888,47888,48888")
        self._epi_ports = [int(x) for x in raw_ports.split(",") if x.strip()]
        self.host = os.environ.get("DSP_HOST", "0.0.0.0")
        self.ksc = bytes.fromhex(os.environ.get(
            "KSC_HEX", "44656570507572706c654b5343303031"))
        self.ksc_alias = bytes.fromhex(os.environ.get("KSC_ALIAS_HEX", "deadbeef0001"))
        self.ports: dict = {"sdp": None, "scp": None, "epi": [],
                            "kms": None, "kms_pointer": None,
                            "file_http": None}
        self._kms_tasks: set[asyncio.Task] = set()
        self._kms_rearm: Optional[asyncio.Task] = None
        self._notification_registrations: set[str] = set()
        self._kms_rearm_tries = 0
        self._kms_rearm_max = _env_int("DSP_KMS_REARM_MAX", 5)
        self._mirror_input = None
        self._mirror_queue: Optional[asyncio.Queue] = None
        self._mirror_worker: Optional[asyncio.Task] = None
        self._mirror_loop: Optional[asyncio.AbstractEventLoop] = None
        self._mirror_mods: set[str] = set()
        self._mirror_enabled = (
            os.environ.get("DSP_MIRROR_INPUT", "1").strip().lower()
            not in ("0", "false", "off", "no"))
        self._kms = kms.KmsInputServer(
            host=self.host,
            port=kms.env_port("DSP_KMS_PORT",
                              kms.env_port("OCONNECT_INPUT_PORT",
                                           kms.DEFAULT_PORT)),
            pointer_port=kms.env_port(
                "DSP_KMS_POINTER_PORT",
                kms.env_port("OCONNECT_INPUT_KMS_PORT",
                             kms.DEFAULT_POINTER_PORT)),
            local_ip=self.local_ip, device_id=self.device_id,
            device_id_name=os.environ.get("DSP_KMS_DEVICE_ID",
                                          "oconnect_linux"),
            codec=kms.codec_from_env(),
            log=lambda text: self.log(f"[kms] {text}"),
            on_event=self._on_kms_event,
            enabled=os.environ.get("DSP_KMS_ENABLE", "1") != "0")
        self._adb_touch = adb_input.AdbTouch(
            self._kms.width, self._kms.height, self.log,
            size_fn=lambda: (self._kms.width, self._kms.height), peer_fn=self._mirror_peer)

        self._devices: dict[str, dict] = {}
        self._announce_task: Optional[asyncio.Task] = None
        self._discovery_task: Optional[asyncio.Task] = None
        self._sdp_skipped_targets: set[str] = set()
        self.senseless_discovery = False
        self.senseless_toggle = 0
        self.last_connection_request: dict = {}
        self.connect_auth = bool(connect_auth)
        self._pending_connections: dict = {}
        self._started = False

        self._scp = scp.ScpResponder(
            device_id=self.device_id, ksc=self.ksc, alias=self.ksc_alias,
            log=lambda text: self.log(f"[scp] {text}"),
            device_name=self.device_name,
            identity_path=os.environ.get("OCONNECT_SCP_IDENTITY_KEY",
                                        "/tmp/oplus-dsp-scp-identity.pem"),
            legacy_identity=os.environ.get("SCP_IDENTITY_JSON"),
            on_peer=self._on_peer,
            require_authorization=self.connect_auth,
            on_connect_request=self._on_scp_connect_request)
        self._sdp = sdp.SdpResponder(
            device_id=self.device_id, device_name=self.device_name,
            device_type=self.device_type, local_ip=self.local_ip,
            csp_port=self._scp_port,
            log=lambda text: self.log(f"[sdp] {text}"),
            on_query=self._on_sdp_query)
        self._epi = epi.EpiServer(
            device_id=self.device_id, device_name=self.device_name,
            device_type=self.device_type, local_ip=self.local_ip,
            ksc=self.ksc, alias=self.ksc_alias,
            log=lambda text: self.log(f"[epi] {text}"),
            on_databus=self._on_phone_databus,
            on_cast_trigger=self._trigger_cast,
            on_kms_trigger=self._on_kms_sub_retrigger,
            on_session_closed=self._on_session_closed,
            on_session_ready=self._on_session_ready,
            on_topic_sync=self._on_phone_topic_sync,
            on_peer=self._on_peer)
        self._wss = synergy.synergy_from_env(
            log=lambda text: self.log(f"[wss] {text}"), host=self.host,
            on_start_mirror=self._on_wss_start_mirror,
            on_cmd=self._on_synergy_cmd, on_info=self._on_synergy_info,
            on_client=self._on_wss_client)
        self.wss_start_mirror = False
        self._wfd_sink_proc: Optional[subprocess.Popen] = None
        self.synergy_events: list[dict] = []
        self.synergy_last_cmd: Optional[dict] = None
        self.synergy_mirror_ready: Optional[bool] = None
        self.wss_start_mirror_sent = 0
        self._filehttp_enabled = (
            os.environ.get("DSP_FILE_HTTP", "1").strip().lower()
            not in ("0", "false", "off", "no"))
        self._filehttp_auto_done = (
            os.environ.get("DSP_FILE_AUTO_DONE", "1").strip().lower()
            not in ("0", "false", "off", "no"))
        self._filehttp = filehttp.FileHttpServer(
            host=os.environ.get("DSP_FILE_HTTP_HOST", self.host),
            port=_env_int("DSP_FILE_HTTP_PORT", 0),
            public_ip=_filehttp_public_ip(
                self.local_ip, os.environ.get("DSP_FILE_HTTP_PUBLIC_IP", "")),
            recv_dir=os.environ.get("DSP_FILE_RECV_DIR",
                                    filehttp.DEFAULT_RECV_DIR),
            max_upload_bytes=_env_int("DSP_FILE_MAX_UPLOAD",
                                      filehttp.DEFAULT_MAX_UPLOAD),
            log=lambda text: self.log(f"[filehttp] {text}"),
            on_event=self._on_filehttp_event)
        self.filetransfer = filetransfer.FileTransferService(
            send=lambda text: self.send_file_transfer(text),
            recipient_count=self._file_recipient_count,
            log=lambda text: self.log(f"[filetransfer] {text}"),
            on_event=self._on_filetransfer_event,
            file_http=self._filehttp)
        self.filetransfer_events: list[dict] = []
        self._synergy_trigger_file = os.environ.get(
            "SYNERGY_TRIGGER_FILE", "/tmp/oplus-synergy-start-mirror")
        self._synergy_trigger_task: Optional[asyncio.Task] = None

    # ------------------------------------------------------------ cycle de vie
    async def start(self) -> None:
        if self._started:
            return
        try:
            scp_port = await self._scp.start(self.host, self._scp_port)
            self._sdp.csp_port = scp_port
            sdp_port = await self._sdp.start(self.host, self._sdp_port)
            epi_ports = await self._epi.start(self.host, self._epi_ports)
            wss_port = await self._wss.start()
            file_http_port = (await self._filehttp.start()
                              if self._filehttp_enabled else None)
            kms_ports = await self._kms.start()
        except Exception:
            # Un port déjà pris (8080, 10152…) ne doit pas laisser SCP/SDP/EPI liés
            # avec _started=False : on défait tout avant de remonter l'échec.
            try:
                await self.stop()
            except Exception as exc:  # noqa: BLE001
                self.log(f"démarrage : défaite partielle impossible : {exc!r}")
            raise
        self.ports = {"sdp": sdp_port, "scp": scp_port, "epi": epi_ports,
                      "wss": wss_port, "kms": kms_ports.get("cast"),
                      "kms_pointer": kms_ports.get("pointer"),
                      "file_http": file_http_port}
        if os.environ.get("SYNERGY_TRIGGER_WATCH", "1") != "0":
            self._synergy_trigger_task = asyncio.ensure_future(
                self._synergy_trigger_loop())
        self._start_mirror_input()
        self._started = True
        self.log(f"moteur protocole prêt : SDP {sdp_port}, SCP {scp_port}, "
                 f"EPI {', '.join(map(str, epi_ports))} "
                 f"wss {wss_port if wss_port else 'non démarré'} "
                 f"fichiers http://{self._filehttp.public_ip}:"
                 f"{file_http_port if file_http_port else '-'} "
                 f"(device_id={self.device_id}, nom={self.device_name})")
        targets = self._local_sdp_targets(
            [t.strip() for t in os.environ.get("DSP_ANNOUNCE_TARGETS", "").split(",")
             if t.strip()], "DSP_ANNOUNCE_TARGETS ")
        if targets and sdp.unsolicited_allowed():
            self._announce_task = asyncio.ensure_future(self._announce_loop(targets))
        elif targets:
            self.log("SDP 17.x : ANNOUNCE TCP non sollicité désactivé "
                     "(DSP_ANNOUNCE_TARGETS ignoré ; DSP_SDP_UNSOLICITED_ANNOUNCE=1 "
                     "pour le legacy 14/16)")

    async def stop(self) -> None:
        if self._synergy_trigger_task is not None:
            self._synergy_trigger_task.cancel()
            self._synergy_trigger_task = None
        if self._announce_task is not None:
            self._announce_task.cancel()
            self._announce_task = None
        if self._discovery_task is not None:
            self._discovery_task.cancel()
            self._discovery_task = None
        if self._wfd_sink_proc is not None and self._wfd_sink_proc.poll() is None:
            self._wfd_sink_proc.terminate()
            try:
                self._wfd_sink_proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._wfd_sink_proc.kill()
        self._wfd_sink_proc = None
        await self._stop_mirror_input()
        for task in list(self._kms_tasks):
            task.cancel()
        self._kms_tasks.clear()
        await self._kms.stop()
        await self._sdp.stop()
        await self._scp.stop()
        await self._epi.stop()
        await self._wss.stop()
        await self._filehttp.stop()
        self._pending_connections.clear()
        self._started = False
        self.log("moteur protocole arrêté")

    # ------------------------------------------------- capture fenêtre miroir (T46)
    def _start_mirror_input(self) -> None:
        self._mirror_mods.clear()
        if not self._mirror_enabled or self._mirror_input is not None:
            return
        try:
            pattern = os.environ.get(
                "DSP_MIRROR_INPUT_TITLE", r"(OpenGL renderer|O\+ Connect mirror|Lecteur vidéo)")
            fps = float(os.environ.get("DSP_MIRROR_INPUT_FPS", "60"))
        except ValueError:
            pattern, fps = r"(OpenGL renderer|O\+ Connect mirror|Lecteur vidéo)", 60.0
        self._mirror_loop = asyncio.get_running_loop()
        self._mirror_queue = asyncio.Queue(maxsize=256)
        capture = mirror_input.X11MirrorCapture(
            self._on_mirror_raw_event, title_pattern=pattern, fps=fps,
            mapper=mirror_input.MirrorInputMapper(self._kms.width,
                                                  self._kms.height),
            log=lambda text: self.log(f"[mirror-input] {text}"))
        if capture.available() and capture.start():
            self._mirror_input = capture
            self._mirror_worker = asyncio.ensure_future(self._mirror_event_worker())
        else:
            self._mirror_queue = None
            self._mirror_loop = None
            self.log("[mirror-input] capture inactive (pas de DISPLAY ou DSP_MIRROR_INPUT=0)")

    async def _stop_mirror_input(self) -> None:
        capture = self._mirror_input
        self._mirror_input = None
        for name in sorted(self._mirror_mods):
            try:
                await self.kms_key(name, pressed=False)
            except (kms.KmsError, OSError):
                pass
        self._mirror_mods.clear()
        if capture is not None:
            capture.stop()
        worker = self._mirror_worker
        self._mirror_worker = None
        if worker is not None:
            worker.cancel()
        self._mirror_queue = None
        self._mirror_loop = None

    def _on_mirror_raw_event(self, event: dict) -> None:
        loop = self._mirror_loop
        if loop is None or loop.is_closed():
            return
        loop.call_soon_threadsafe(self._queue_mirror_event, event)

    def _queue_mirror_event(self, event: dict) -> None:
        queue = self._mirror_queue
        if queue is None:
            return
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            if event.get("kind") != "key":
                return
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            else:
                queue.task_done()
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass

    async def _mirror_event_worker(self) -> None:
        queue = self._mirror_queue
        if queue is None:
            return
        self.log("[mirror-input] worker événements démarré")
        while True:
            event = await queue.get()
            try:
                await self._handle_mirror_event(event)
            except Exception as exc:  # noqa: BLE001
                self.log(f"[mirror-input] event {event.get('kind')} "
                         f"en échec : {exc!r}")
            finally:
                queue.task_done()

    async def _handle_mirror_event(self, event: dict) -> None:
        kind = event.get("kind")
        try:
            if kind in ("move", "press", "release", "scroll"):
                if not self._kms.connected("pointer"):
                    await self._adb_touch.handle(event)
                    return
            if kind == "move":
                await self.kms_move(fx=event.get("fx"), fy=event.get("fy"),
                                    drag=bool(event.get("drag")))
            elif kind == "press":
                await self.kms_click(fx=event.get("fx"), fy=event.get("fy"),
                                     button_type=int(event.get("button", 0)),
                                     pressed=True)
            elif kind == "release":
                await self.kms_click(button_type=int(event.get("button", 0)),
                                     pressed=False)
            elif kind == "scroll":
                await self.kms_scroll(int(event.get("dx", 0)),
                                      int(event.get("dy", 0)))
            elif kind == "text":
                text = str(event.get("text") or "")
                if not text:
                    return
                if self._mirror_mods:
                    if not self._kms.connected("cast"):
                        await self.kms_input_text(text, mode="commit")
                        return
                    try:
                        codes = kms.text_vk(text, layout="us")
                    except kms.KmsDialectError as exc:
                        self.log(f"[mirror-input] texte ignoré (modificateur maintenu, "
                                 f"sans touche VK) : {exc!r}")
                        return
                    shift = (bool(event.get("shift"))
                             and any("A" <= char <= "Z" for char in text))
                    if shift:
                        await self.kms_key("shift", pressed=True)
                    try:
                        for code in codes:
                            await self.kms_key(code, pressed=True)
                            await self.kms_key(code, pressed=False)
                    finally:
                        if shift:
                            await self.kms_key("shift", pressed=False)
                    return
                await self.kms_input_text(text, mode="auto")
            elif kind == "key":
                name = str(event.get("name") or "")
                pressed = event.get("pressed")
                key = name.strip().lower()
                await self.kms_key(name, pressed=pressed)
                if key in ("ctrl", "alt", "meta"):
                    if pressed:
                        self._mirror_mods.add(key)
                    else:
                        self._mirror_mods.discard(key)
            else:
                return
        except kms.KmsNotConnected:
            pass
        except (kms.KmsError, OSError, ValueError) as exc:
            self.log(f"[mirror-input] {kind} ignoré : {exc!r}")
        except Exception as exc:  # noqa: BLE001
            self.log(f"[mirror-input] {kind} erreur interne : {exc!r}")

    def _on_wss_start_mirror(self) -> None:
        self.wss_start_mirror = True
        self.log("[wss] start_mirror reçu du téléphone (miroir HeyCast 14.x)")
        self._launch_wfd_sink()

    def _on_wss_client(self, event: str, tag: str) -> None:
        self.log(f"[wss] telephones canal B : {event} {tag} "
                 f"({self._wss.client_count} connecté(s))")

    # ------------------------------------------------- canal B SynergyCmd
    def _synergy_record(self, kind: str, payload: dict) -> None:
        entry = {"kind": kind, **payload}
        self.synergy_events.append(entry)
        if len(self.synergy_events) > 256:
            del self.synergy_events[:128]
        self._emit("synergy", entry)

    def _on_synergy_cmd(self, payload: dict) -> None:
        cmd_type = str(payload.get("cmd_type") or "")
        body = payload.get("cmd_body")
        self.synergy_last_cmd = dict(payload)
        if cmd_type == synergy.CMD_START_MIRROR_RESULT:
            ok = body in (1, "1", True) or str(body).strip().lower() in (
                "1", "true")
            self.synergy_mirror_ready = ok
            self.log(f"[wss] start_mirror_result -> {'OK' if ok else 'ÉCHEC'} "
                     f"(body={body!r}, value={payload.get('cmd_value')!r})")
            self._synergy_record("cmd", {**payload, "ok": ok})
            return
        if cmd_type == synergy.CMD_FILE_TRANSFER:
            parsed = synergy.parse_inner_json(body)
            code = parsed.get("cmd") if isinstance(parsed, dict) else None
            count = len(parsed.get("files") or []) if isinstance(parsed, dict) else 0
            self.log(f"[wss] file_transfer reçu cmd={code!r} files={count}")
            self._synergy_record("cmd", {**payload, "file_transfer": parsed,
                                         "file_cmd": code})
            try:
                self.filetransfer.handle_synergy_message(payload)
            except filetransfer.FileTransferError as exc:
                self.log(f"[wss] file_transfer illisible : {exc}")
            return
        if cmd_type == synergy.CMD_KEY_EVENTS:
            parsed = synergy.parse_inner_json(body)
            key = parsed.get("keyname") if isinstance(parsed, dict) else None
            self.log(f"[wss] key_events reçu keyname={key!r}")
            self._synergy_record("cmd", {**payload, "key_event": parsed})
            return
        self.log(f"[wss] SynergyCmd reçu {cmd_type} body={str(body)[:120]!r}")
        self._synergy_record("cmd", payload)

    def _on_synergy_info(self, payload: dict) -> None:
        info_type = str(payload.get("info_type") or "")
        body = payload.get("info_body")
        if info_type in (synergy.INFO_VDC_AUDIO_ENABLE_RESULT,
                         synergy.INFO_VDC_AUDIO_DISABLE_RESULT,
                         synergy.INFO_VDC_AUDIO_ENABLE_RESULT_NOTIFICATION,
                         synergy.INFO_VDC_AUDIO_DISABLE_RESULT_NOTIFICATION,
                         synergy.INFO_VDC_AUDIO_DEVICE_INFO,
                         synergy.INFO_VDC_AUDIO_DEVICE_INFO_INCALLUI):
            self.log(f"[wss] info {info_type} body={body!r}")
        elif info_type == synergy.INFO_START_MIRROR:
            self.log("[wss] info start_mirror (déclencheur 14.x)")
        elif info_type == KEY_INCALLUI_INFO:
            self.log(f"[wss] info incallui_info body={str(body)[:120]!r}")
            self._relay_incallui_info(body)
        else:
            self.log(f"[wss] SynergyInfo reçu {info_type} body={str(body)[:120]!r}")
        self._synergy_record("info", payload)

    def _relay_incallui_info(self, body) -> None:
        """Relais canal B `SynergyInfo{incallui_info}` → databus `Oplus_MacConnect`.

        Le tél 17.x (InCallScene.sendIncallInfo) envoie l'appel entrant en
        `SynergyInfo` sur le canal B ; le main 16.0.33 n'écoute `incallui_info`
        que sur le databus `Oplus_MacConnect` (`topicMacReceived` →
        `receiveIncalluiInfo`). On reconstruit donc le `DataBusMessage`.
        """
        value = (body if isinstance(body, str)
                 else json.dumps(body if body is not None else {},
                                 separators=(",", ":")))
        msg = json.dumps({"key": KEY_INCALLUI_INFO, "value": value},
                         separators=(",", ":"))
        self._emit("databus", {
            "topic": cast_mod.TOPIC_MAC,
            "msg": msg,
            "device_id": self._primary_device_id(),
        })
        self.log(f"[wss] info incallui_info -> databus {cast_mod.TOPIC_MAC}")

    def _primary_device_id(self) -> str:
        for device in self._devices.values():
            if not device.get("connected"):
                continue
            did = str(device.get("deviceId") or "").strip().upper()
            if did:
                return did
        return ""

    def _emit_synergy_sent(self, event: str, count: int,
                           **extra) -> None:
        self._synergy_record("sent", {"event": event, "clients": count,
                                      **extra})

    def desktop_files_ready(self, device_id: str, ip: str) -> bool:
        if (not self.connect_auth or not device_id or not ip or self._wss.client_count != 1
                or self._wss.single_peer_ip != ip):
            return False
        sessions = [s for s in self._epi.sessions if not s.closed]
        if len(sessions) != 1:
            return False
        session = sessions[0]
        return bool(session.qcqs and session.peer_id and session.dbs_synced
                    and session.peer_ip == ip
                    and (session.device_id or session.peer_id).upper() == device_id.upper())

    def _file_recipient_count(self) -> int:
        count = self._wss.client_count
        if self.connect_auth and count == 1:
            ip = self._wss.single_peer_ip
            if not ip or not any(
                    not session.closed and session.peer_ip == ip
                    and session.qcqs and session.peer_id and session.dbs_synced
                    for session in self._epi.sessions):
                raise filetransfer.FileTransferError(
                    "WSS : aucune session TL active et prête pour ce téléphone")
        return count

    def send_synergy_cmd(self, cmd_type: str, body=None, value: int = -1,
                         reason: Optional[str] = None,
                         target: Optional[str] = None) -> int:
        """API sortante générique du canal B (`SynergyCmd` JSON, wss 8080)."""
        if (cmd_type == synergy.CMD_FILE_TRANSFER and self.connect_auth
                and self._file_recipient_count() != 1):
            return 0
        sent = self._wss.send_cmd(cmd_type, body, value, reason, target)
        self.log(f"[wss] SynergyCmd -> {cmd_type} : {sent} client(s)")
        if sent:
            if cmd_type == synergy.CMD_FILE_TRANSFER:
                self._emit_synergy_sent("cmd_sent", sent, cmd_type=cmd_type)
            else:
                self._emit_synergy_sent("cmd_sent", sent, cmd_type=cmd_type,
                                        cmd_body=body if isinstance(body, (int, float, bool))
                                        else str(body)[:200])
        return sent

    def send_synergy_info(self, info_type: str, body=None, value: int = 0,
                          target: Optional[str] = None) -> int:
        sent = self._wss.send_info(info_type, body, value, target)
        self.log(f"[wss] SynergyInfo -> {info_type} : {sent} client(s)")
        if sent:
            self._emit_synergy_sent("info_sent", sent, info_type=info_type)
        return sent

    def start_mirror_from_pc(self, params: Optional[dict] = None) -> int:
        """Envoie `TYPE_CMD_START_MIRROR` au téléphone (17.x) sur le canal B.

        Le téléphone répond `start_mirror_result` puis démarre HeyCast/ODMF ; les
        trames ODMF arrivent ensuite à cast-service (onCastSuccess). Sans client
        WebSocket connecté (téléphone 14.x / non connecté au canal B), aucun envoi.
        """
        sent = self._wss.send_start_mirror()
        if sent:
            self.wss_start_mirror_sent += 1
            self.log(f"[wss] start_mirror envoyé au téléphone ({sent} client(s))")
            self._emit_synergy_sent("start_mirror_sent", sent,
                                    params=params or {})
        else:
            self.log("[wss] start_mirror non envoyé : aucun téléphone connecté "
                     "sur le canal B (wss)")
        return sent

    def stop_mirror_from_pc(self, target: Optional[str] = None) -> int:
        sent = self._wss.send_stop_mirror(target)
        self.log(f"[wss] stop_mirror (screen_status 0) : {sent} client(s)")
        return sent

    def send_screen_status(self, state: int,
                           target: Optional[str] = None) -> int:
        return self.send_synergy_cmd(synergy.CMD_SCREEN_STATUS, int(state),
                                     target=target)

    def send_clipboard_status(self, status="",
                              target: Optional[str] = None) -> int:
        return self.send_synergy_cmd(synergy.CMD_CLIPBOARD_STATUS, str(status),
                                     target=target)

    def send_file_transfer(self, body, target: Optional[str] = None) -> int:
        if isinstance(body, int):
            body = synergy.file_transfer_body(body)
        if isinstance(body, dict):
            body = json.dumps(body, separators=(",", ":"))
        return self.send_synergy_cmd(synergy.CMD_FILE_TRANSFER, body,
                                     target=target)

    def _on_filetransfer_event(self, event: str, payload: dict) -> None:
        entry = {"event": event, **payload}
        self.filetransfer_events.append(entry)
        if len(self.filetransfer_events) > 256:
            del self.filetransfer_events[:128]
        self._emit("filetransfer", entry)

    def _on_filehttp_event(self, event: str, entry: dict) -> None:
        """Transfert HTTP terminé/échoué : état filetransfer + 1006/1005."""
        if event == "upload":
            state = entry.get("state")
            self.log(f"[filehttp] upload état={state} {entry.get('bytesReceived')} o")
            if state == "done":
                self.filetransfer.mark_upload_received(entry)
                if self._filehttp_auto_done:
                    try:
                        self.send_file_to_pc_done(
                            session_code=entry.get("sessionCode") or "",
                            reason="http-upload")
                    except filetransfer.FileTransferError as exc:
                        self.log(f"[filehttp] 1006 non émis : {exc}")
            else:
                self.filetransfer.mark_upload_failed(entry)
                if self._filehttp_auto_done and entry.get("sessionCode"):
                    try:
                        self.send_file_to_pc_cancel(
                            session_code=entry.get("sessionCode") or "",
                            reason=entry.get("error") or "http-upload")
                    except filetransfer.FileTransferError as exc:
                        self.log(f"[filehttp] 1005 non émis : {exc}")
        else:
            self.log(f"[filehttp] download état={entry.get('state')} "
                     f"{entry.get('bytesSent')}/{entry.get('size')} o")
            if event == "download" and entry.get("state") == "done":
                self._on_filetransfer_event("filetransfer", {
                    "direction": "http", "cmd": filetransfer.FT_SEND_FILE_TO_PHONE,
                    "cmd_name": "HTTP_DOWNLOAD_DONE", "files": [],
                    "body": {"sessionCode": entry["sessionCode"],
                             "fileName": entry["name"], "fileSize": entry["size"],
                             "fileUri": entry["url"]},
                    "ts": entry["finishedAt"],
                })
        self._emit("filehttp", {"event": event, **entry})

    def file_http_endpoint(self) -> tuple[str, int]:
        """(ip publique, port) du serveur HTTP de fichiers (port 0 si arrêté)."""
        return self._filehttp.endpoint() if self._filehttp_enabled else ("", 0)

    # -------------------------------------------- API filetransfer (canal B)
    def send_file_list_request(self, *, x: int = 0, y: int = 0,
                               cast_width: int = 0, cast_height: int = 0,
                               file_type: str = "", session_code: str = "",
                               left_num: int = 0) -> dict:
        """Émet 1001 (`SEND_FILE_PREVIEW_TO_PC`) sans attendre la réponse."""
        return self.filetransfer.send_list_request(
            x=x, y=y, cast_width=cast_width, cast_height=cast_height,
            file_type=file_type, session_code=session_code, left_num=left_num)

    async def request_file_list(self, *, x: int = 0, y: int = 0,
                                cast_width: int = 0, cast_height: int = 0,
                                file_type: str = "", session_code: str = "",
                                left_num: int = 0,
                                timeout: Optional[float] = 5.0) -> dict:
        """1001 puis attente de la réponse 1002 (corps `FileTransferCmdBody`)."""
        return await self.filetransfer.request_list(
            x=x, y=y, cast_width=cast_width, cast_height=cast_height,
            file_type=file_type, session_code=session_code,
            left_num=left_num, timeout=timeout)

    def send_file_to_phone(self, files, *, file_server_ip: str = "",
                           file_server_port: int = 0, **kwargs) -> dict:
        """2001 (`SEND_FILE_TO_PHONE`) : `fileServerIp/Port` = serveur HTTP si omis."""
        return self.filetransfer.send_file_to_phone(
            files, file_server_ip=file_server_ip,
            file_server_port=file_server_port, **kwargs)

    def push_file_to_phone(self, file: dict, *, file_server_ip: str = "",
                           file_server_port: int = 0, **kwargs) -> dict:
        """Raccourci 2001 pour un unique `TransferFileInfo`."""
        return self.filetransfer.push_file_to_phone(
            file, file_server_ip=file_server_ip,
            file_server_port=file_server_port, **kwargs)

    def revoke_downloads(self, session_code: str) -> int:
        return self._filehttp.revoke_downloads(session_code)

    def send_file_to_phone_cancel(self, *, session_code: str = "",
                                  reason: str = "") -> dict:
        return self.filetransfer.send_file_to_phone_cancel(
            session_code=session_code, reason=reason)

    def send_file_to_phone_done(self, *, session_code: str = "",
                                reason: str = "") -> dict:
        return self.filetransfer.send_file_to_phone_done(
            session_code=session_code, reason=reason)

    def send_file_to_pc_cancel(self, *, session_code: str = "",
                               reason: str = "") -> dict:
        return self.filetransfer.send_file_to_pc_cancel(
            session_code=session_code, reason=reason)

    def send_file_to_pc_done(self, *, session_code: str = "",
                             reason: str = "") -> dict:
        return self.filetransfer.send_file_to_pc_done(
            session_code=session_code, reason=reason)

    def send_file_list_failed(self, *, session_code: str = "",
                              reason: str = "") -> dict:
        return self.filetransfer.send_list_failed(
            session_code=session_code, reason=reason)

    def send_play_file_on_pc_cancel(self, *, session_code: str = "",
                                    reason: str = "") -> dict:
        return self.filetransfer.send_play_file_on_pc_cancel(
            session_code=session_code, reason=reason)

    def send_play_file_on_pc_done(self, *, session_code: str = "",
                                  reason: str = "") -> dict:
        return self.filetransfer.send_play_file_on_pc_done(
            session_code=session_code, reason=reason)

    def file_transfer_snapshot(self) -> dict:
        return self.filetransfer.snapshot()

    def send_key_events(self, key_name: str, event_type: int = 0,
                        display_id: int = 0,
                        target: Optional[str] = None) -> int:
        body = json.dumps(synergy.key_event_body(key_name, event_type,
                                                 display_id),
                          separators=(",", ":"))
        return self.send_synergy_cmd(synergy.CMD_KEY_EVENTS, body,
                                     target=target)

    def send_key_command(self, key_name: str, body="0", value: int = -1,
                         target: Optional[str] = None) -> int:
        return self.send_synergy_cmd(key_name, body, value, target=target)

    def accept_phone(self, body="0", value: int = -1,
                     target: Optional[str] = None) -> int:
        return self.send_key_command(synergy.KEY_ACCEPT_PHONE, body, value, target)

    def end_phone(self, target: Optional[str] = None) -> int:
        return self.send_key_command(synergy.KEY_END_PHONE, "", -1, target)

    def ignore_phone(self, target: Optional[str] = None) -> int:
        return self.send_key_command(synergy.KEY_IGNORE_PHONE, "", -1, target)

    def respond_via_message(self, target: Optional[str] = None) -> int:
        return self.send_key_command(synergy.KEY_SMS_RESPOND, "", -1, target)

    def send_vdc_audio_enable(self, target: Optional[str] = None) -> int:
        return self.send_synergy_cmd(synergy.CMD_VDC_AUDIO_ENABLE, "",
                                     target=target)

    def send_vdc_audio_disable(self, target: Optional[str] = None) -> int:
        return self.send_synergy_cmd(synergy.CMD_VDC_AUDIO_DISABLE, "",
                                     target=target)

    def send_disconnect(self, body="0", target: Optional[str] = None) -> int:
        return self.send_synergy_cmd(synergy.CMD_DISCONNECT, body, target=target)

    async def _synergy_trigger_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(0.05)
                scoped = self._consume_synergy_trigger(desktop=True)
                if scoped and isinstance(scoped.get("params"), dict):
                    self._desktop_mirror(scoped.get("event"), scoped["params"])
                payload = self._consume_synergy_trigger()
                if payload is not None:
                    event = str(payload.get("event") or "start_mirror")
                    params = payload.get("params") or {}
                    if isinstance(params, dict) and "desktop_session" in params:
                        self._desktop_mirror(event, params)
                        continue
                    if event == "stop_mirror":
                        self.log("[kms] trigger /stop_mirror reçu de cast-service")
                        self._on_cast_stop(params)
                        continue
                    self.log("[wss] trigger /start_mirror reçu de cast-service")
                    sent = self.start_mirror_from_pc(params)
                    if sent or self.pc_start_mirror_databus_enabled():
                        self._trigger_cast_pc_start(params)
        except asyncio.CancelledError:
            return

    def _desktop_mirror(self, event: str, params: dict) -> bool:
        # Le canal B historique diffuse : seul le databus de cette session est admissible.
        owner = params.get("desktop_owner")
        if not self.connect_auth or not isinstance(owner, str) or not owner:
            return False
        sessions = [s for s in self._epi.sessions if not s.closed]
        if len(sessions) != 1:
            return False
        session = sessions[0]
        if not (session.qcqs and session.peer_id and session.dbs_synced
                and session.connect_data and session.connect_data.get("desktop_session")
                and session.connect_data["desktop_session"] == params.get("desktop_session")
                and session.peer_ip == params.get("remote_device_ip")
                and (session.device_id or session.peer_id).upper() == params.get("deviceId")):
            return False
        state = session.cast
        if event == "stop_mirror":
            if getattr(session, "desktop_owner", None) != owner:
                return False
            session.desktop_owner = None
            if state.cast_task and not state.cast_task.done():
                state.cast_task.cancel()
            self._on_cast_stop(params)
            return True
        if (event != "start_mirror" or state.cast_active or not self.pc_start_mirror_databus_enabled()
                or (state.cast_task and not state.cast_task.done())):
            return False
        session.desktop_owner = owner
        self._trigger_cast(session, "start_mirror bureau")
        return True

    @staticmethod
    def pc_start_mirror_databus_enabled() -> bool:
        raw = os.environ.get("DSP_PC_START_MIRROR", "1").strip().lower()
        return raw not in ("0", "false", "off", "no")

    def _trigger_cast_pc_start(self, params: dict) -> int:
        """`/start_mirror` initié PC : publier `Oplus_Cast` (rsp_odmf_key) sur
        les sessions TL, avec ou sans client canal B (téléphone 17.x).

        Le téléphone 17.x (OPSynergy 17.20.11 `pc.cast.scene` / `CastDbsReceiver`)
        démarre le miroir sur `cast_ability_sync` `rsp_odmf_key` reçu du databus
        `Oplus_Cast` ; le canal B `start_mirror` (`PCSynergyReceive` → scène 42 →
        `restartCast`) ne s'applique qu'au plugin une fois son WebSocket ouvert
        (`rspksc` → scène 2 → `startCast`).
        """
        wanted = str(params.get("deviceId") or params.get("device_id")
                     or "").upper()
        triggered = 0
        for session in list(self._epi.sessions):
            if session.closed or not session.qcqs or not session.peer_id:
                continue
            did = (session.device_id or session.peer_id or "").upper()
            if wanted and did != wanted and session.peer_id.upper() != wanted:
                continue
            self._trigger_cast(session, "start_mirror PC")
            triggered += 1
        if triggered:
            self.log(f"[cast] /start_mirror PC : cast_sequence Oplus_Cast "
                     f"(rsp_odmf_key) demandée sur {triggered} session(s) TL")
        else:
            self.log("[cast] /start_mirror PC : aucune session TL appairée "
                     "(téléphone non connecté SCP/EPI/TL)")
        return triggered

    def _consume_synergy_trigger(self, desktop: bool = False) -> Optional[dict]:
        path = self._synergy_trigger_file
        if desktop and path:
            path += ".desktop"
        if not path or not os.path.exists(path):
            return None
        if desktop:
            # Ne pas effacer un arrêt arrivé pendant la lecture du démarrage.
            claimed = f"{path}.{os.getpid()}.read"
            try:
                os.replace(path, claimed)
            except OSError:
                return None
            path = claimed
        try:
            with open(path, "r", encoding="utf-8") as handle:
                raw = handle.read()
        except OSError as exc:
            self.log(f"[wss] trigger illisible : {type(exc).__name__}")
            return None
        try:
            os.unlink(path)
        except OSError:
            pass
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {"params": {}, "raw": raw[:200]}
        return parsed if isinstance(parsed, dict) else {"params": parsed}

    def _launch_wfd_sink(self) -> None:
        """Lance le récepteur WFD (sink RTSP + décodage) sur `start_mirror`."""
        if self._wfd_sink_proc is not None and self._wfd_sink_proc.poll() is None:
            self.log("[wfd] récepteur déjà en cours, pas de relance")
            return
        argv = wfd.wfd_sink_argv(os.environ)
        if argv is None:
            self.log("[wfd] récepteur non lancé (WFD_SINK_ENABLE=0 ou "
                     "WFD_SINK_HOST/DSP_ANNOUNCE_TARGETS absent)")
            return
        try:
            self._wfd_sink_proc = subprocess.Popen(argv)
        except OSError as exc:
            self.log(f"[wfd] lancement impossible : {exc!r}")
            return
        self.log(f"[wfd] récepteur lancé pid={self._wfd_sink_proc.pid} : "
                 f"{' '.join(argv[1:])}")

    @staticmethod
    def _announce_port() -> int:
        try:
            return int(os.environ.get("DSP_ANNOUNCE_PORT", "10150"))
        except ValueError:
            return 10150

    def _local_sdp_targets(self, ips: list[str], context: str = "") -> list[str]:
        kept: list[str] = []
        skipped: list[str] = []
        for ip in ips:
            if _same_local_subnet(ip, self.local_ip):
                if ip not in kept:
                    kept.append(ip)
            elif ip not in skipped:
                skipped.append(ip)
        new_skipped = [ip for ip in skipped if ip not in self._sdp_skipped_targets]
        if new_skipped:
            self._sdp_skipped_targets.update(new_skipped)
            self.log(f"{context}cible(s) SDP hors sous-réseau local "
                     f"{self.local_ip} ignorée(s) : {', '.join(new_skipped)}")
        return kept

    async def _announce_loop(self, targets: list[str]) -> None:
        if not sdp.unsolicited_allowed():
            self.log("SDP 17.x : ANNOUNCE TCP non sollicité ignoré")
            return
        port = self._announce_port()
        interval = _env_float("DSP_ANNOUNCE_INTERVAL", 20.0)
        try:
            while True:
                for target in targets:
                    await self._sdp.announce_once(target, port)
                await asyncio.sleep(interval)
        except asyncio.CancelledError:
            return

    async def _announce_discovery_once(self) -> int:
        if not sdp.unsolicited_allowed():
            return 0
        sent = 1 if self._sdp.announce_multicast() else 0
        targets = [t.strip().split(":")[0]
                   for t in os.environ.get("DSP_ANNOUNCE_TARGETS", "").split(",")
                   if t.strip()]
        for device in list(self._devices.values()):
            ip = str(device.get("ip") or "").split(":")[0]
            if ip and ip not in targets:
                targets.append(ip)
        port = self._announce_port()
        for ip in self._local_sdp_targets(targets, "discovery_query: "):
            if await self._sdp.announce_once(ip, port):
                sent += 1
        return sent

    async def _discovery_loop(self, interval: int) -> None:
        try:
            while True:
                await self._announce_discovery_once()
                await asyncio.sleep(interval)
        except asyncio.CancelledError:
            return

    async def _query_loop(self, interval: int) -> None:
        # Six requêtes au plus, même si le bureau disparaît sans envoyer is=0.
        for attempt in range(6):
            if attempt:
                await asyncio.sleep(interval)
            if not self._sdp.query_multicast():
                return

    async def discovery_query(self, interval) -> dict:
        """Recherche LAN bornée en 17.x ; is=0 interrompt aussi le mode legacy."""
        self._sdp.stop_query()
        if self._discovery_task is not None:
            self._discovery_task.cancel()
            self._discovery_task = None
        try:
            seconds = int(interval)
        except (TypeError, ValueError):
            seconds = 0
        if seconds <= 0:
            self.log("discovery_query: arrêt de la sonde SDP")
            return {"discovering": False}
        if not sdp.unsolicited_allowed():
            if self.local_ip not in sdp.LOOPBACK_HOSTS and self._sdp.udp_port:
                self._discovery_task = asyncio.create_task(self._query_loop(seconds))
                return {"discovering": True, "interval": seconds, "mode": "query"}
            return {"discovering": True, "interval": max(1, seconds),
                    "mode": "passive"}
        self._discovery_task = asyncio.ensure_future(
            self._discovery_loop(max(1, seconds)))
        self.log(f"discovery_query: sonde SDP/ANNOUNCE legacy relancée "
                 f"(intervalle {seconds} s)")
        return {"discovering": True, "interval": max(1, seconds),
                "mode": "legacy"}

    def enable_senseless_discovery(self, enable: bool) -> bool:
        self.senseless_discovery = bool(enable)
        self.log(f"enable_senseless_discovery: {self.senseless_discovery}")
        return self.senseless_discovery

    def update_senseless_toggle_status(self, value) -> int:
        try:
            self.senseless_toggle = 1 if int(value) else 0
        except (TypeError, ValueError):
            self.senseless_toggle = 1 if value else 0
        self.log(f"update_senseless_toggle_status: {self.senseless_toggle}")
        return self.senseless_toggle

    async def probe_devices(self, devices) -> int:
        """`/probe_devices [device]` : QUERY SDP TCP vers chaque IP connue (17.x)."""
        if isinstance(devices, dict):
            devices = devices.get("devices") if isinstance(
                devices.get("devices"), list) else [devices]
        if not isinstance(devices, list):
            devices = []
        port = self._announce_port()
        ips = []
        for entry in devices:
            if isinstance(entry, str):
                ip = entry.split(":")[0]
            elif isinstance(entry, dict):
                raw = (entry.get("ip") or entry.get("deviceIp")
                       or entry.get("connect_address")
                       or entry.get("device_address") or "")
                ip = str(raw).split(":")[0]
            else:
                continue
            if ip and ip not in ips:
                ips.append(ip)
        ips = self._local_sdp_targets(ips, "probe_devices: ")
        if not ips:
            return 0
        results = await asyncio.gather(
            *(self._sdp.query_once(ip, port) for ip in ips),
            return_exceptions=True)
        sent = 0
        for ip, result in zip(ips, results):
            ok = isinstance(result, (bytes, bytearray)) and result.startswith(b"ANNOUNCE")
            if ok:
                info = self._sdp.parse_announce(bytes(result))
                self.log(f"probe_devices: {ip}:{port} -> ANNOUNCE "
                         f"PDID={info.get('PDID', '?')} DN={info.get('DN', '')!r}")
                sent += 1
            else:
                self.log(f"probe_devices: {ip}:{port} -> pas de réponse ANNOUNCE")
        return sent

    async def request_connection(self, params: dict) -> dict:
        """`/request_connection` : le PC ne peut pas initier SCP (téléphone client).

        On relance une sonde SDP/ANNOUNCE si l'adresse est connue et on mémorise
        la demande ; la connexion reste déclenchée par le téléphone.
        """
        params = dict(params or {})
        self.last_connection_request = params
        device_id = str(params.get("device_id") or "").strip().upper()
        address = str(params.get("device_address") or params.get("ip") or "")
        ip = address.split(":")[0]
        if ip and _same_local_subnet(ip, self.local_ip):
            port = self._announce_port()
            await self._sdp.query_once(ip, port, timeout=0.5)
        elif ip:
            self._local_sdp_targets([ip], "request_connection: ")
        self.log(f"request_connection device={device_id or '?'} "
                 f"connect_type={params.get('connect_type')!r} : "
                 f"PC passif (le téléphone initie SCP/EPI)")
        return {"device_id": device_id, "pending": True}

    # ------------------------------------ autorisation de connexion 17.x (T41)
    def _prune_pending(self) -> None:
        for session in list(self._pending_connections):
            if session.closed:
                self._pending_connections.pop(session, None)

    def _on_scp_connect_request(self, session, fiche: dict) -> None:
        """Premier SYNC SCP d'un téléphone : demande `onConnectRequested`."""
        ip = str(session.peer[0]) if session.peer else ""
        device = next((dev for dev in self._devices.values()
                       if str(dev.get("ip") or dev.get("deviceIp") or "")
                       .split(":")[0] == ip), None)
        did = str((device or {}).get("deviceId") or "").strip().upper()
        name = str(fiche.get("name") or (device or {}).get("deviceName") or "")
        data = {
            "request_id": uuid.uuid4().hex,
            "device_id": did,
            "device_name": name,
            "device_type": self.phone_device_type,
            "device_address": ip,
            "is_same_account": os.environ.get("DSP_SAME_ACCOUNT", "0") != "0",
            "connect_type": _env_int("DSP_CONNECT_TYPE", 8),
            "lan_ip": ip,
        }
        self._pending_connections[session] = {"session": session, "data": data}
        self.log(f"demande de connexion {did or '?'} ({name or '?'}) {ip} : "
                 f"onConnectRequested (attente /accept_connection)")
        self._emit("connect", {"event": "onConnectRequested", "data": dict(data)})

    def pending_connections(self) -> list[dict]:
        self._prune_pending()
        return [dict(entry["data"]) for entry in self._pending_connections.values()]

    def _take_pending(self, params: Optional[dict] = None):
        self._prune_pending()
        params = dict(params or {})
        if "request_id" in params:
            # Une décision tardive ne doit jamais viser une nouvelle session du même pair.
            token = params["request_id"]
            if isinstance(token, str) and token:
                for session, entry in self._pending_connections.items():
                    if entry["data"]["request_id"] == token:
                        return session, self._pending_connections.pop(session)["data"]
            return None, None
        target = str(params.get("device_id") or "").strip().upper()
        addr = str(params.get("device_address") or params.get("ip") or "").split(":")[0]
        for session, entry in list(self._pending_connections.items()):
            data = entry["data"]
            did = str(data.get("device_id") or "").upper()
            peer = str(data.get("device_address") or "").split(":")[0]
            if target and did and did == target:
                self._pending_connections.pop(session, None)
                return session, data
            if addr and peer == addr:
                self._pending_connections.pop(session, None)
                return session, data
            if not target and not addr:
                self._pending_connections.pop(session, None)
                return session, data
        if target:
            _key, device = self._find_device_entry(target)
            dip = str((device or {}).get("ip") or "").split(":")[0]
            if dip:
                for session, entry in list(self._pending_connections.items()):
                    if str(entry["data"].get("device_address") or "").split(":")[0] == dip:
                        self._pending_connections.pop(session, None)
                        return session, entry["data"]
        return None, None

    def accept_connection(self, params: Optional[dict] = None) -> dict:
        """`/accept_connection` : libère le handshake SCP en attente."""
        session, data = self._take_pending(params)
        if session is None:
            self.log("accept_connection : aucune demande en attente")
            return {"accepted": False}
        ok = self._scp.authorize_session(session)
        self.log(f"accept_connection {data.get('device_id') or '?'} "
                 f"{data.get('device_address')} : handshake SCP libéré")
        return {"accepted": bool(ok), "device_id": data.get("device_id"),
                "device_address": data.get("device_address")}

    def reject_connection(self, params: Optional[dict] = None) -> dict:
        """`/reject_connection` : ferme la session SCP en attente (refus)."""
        session, data = self._take_pending(params)
        if session is None:
            self.log("reject_connection : aucune demande en attente")
            return {"rejected": False}
        self._scp.reject_session(session)
        self.log(f"reject_connection {data.get('device_id') or '?'} "
                 f"{data.get('device_address')} : session SCP fermée (refus)")
        return {"rejected": True, "device_id": data.get("device_id"),
                "device_address": data.get("device_address")}

    def _find_device_entry(self, target: str):
        target = (target or "").strip().upper()
        if not target:
            return None, None
        if target in self._devices:
            return target, self._devices[target]
        for key, device in self._devices.items():
            if str(device.get("deviceId") or "").upper() == target:
                return key, device
        return None, None

    def _connect_data_from_device(self, device: dict) -> dict:
        did = str(device.get("deviceId") or "").upper()
        address = str(device.get("device_address") or device.get("ip") or "")
        return {
            "device_id": did,
            "device_name": str(device.get("deviceName") or ""),
            "device_type": int(device.get("deviceType") or self.phone_device_type),
            "device_address": address,
            "is_same_account": bool(device.get("isSameAccount", False)),
            "connect_type": int(device.get("connect_type") or _env_int("DSP_CONNECT_TYPE", 8)),
            "lan_ip": str(device.get("lan_ip") or address),
        }

    def disconnect(self, device_id: Optional[str] = None) -> int:
        """`/stop_connection` : ferme les sessions SCP/EPI et émet onDisconnected."""
        target = (device_id or "").strip().upper()
        sessions = []
        ips = set()
        for session in list(self._epi.sessions):
            ident = (session.device_id or session.peer_id or "").upper()
            if target and target != ident:
                continue
            sessions.append(session)
            ips.add(session.peer_ip)
        notified = any(session.connect_data is not None for session in sessions)
        closed = self._epi.close_sessions(device_id=target or None)
        if target:
            if not ips:
                _key, device = self._find_device_entry(target)
                if device and device.get("ip"):
                    ips.add(str(device["ip"]).split(":")[0])
            for ip in ips:
                closed += self._scp.close_sessions(ip=ip)
        else:
            closed += self._scp.close_sessions()
        for sess, entry in list(self._pending_connections.items()):
            data = entry["data"]
            if (not target
                    or str(data.get("device_id") or "").upper() == target
                    or str(data.get("device_address") or "").split(":")[0] in ips):
                self._pending_connections.pop(sess, None)
                self._scp.reject_session(sess)
        if not notified:
            if target:
                key, device = self._find_device_entry(target)
            else:
                key, device = None, None
                for other_key, other in list(self._devices.items()):
                    if other.get("connected"):
                        key, device = other_key, other
                        break
            if device is not None and (device.get("connected") or device.get("online")):
                did = str(device.get("deviceId") or target or "")
                data = self._connect_data_from_device(device)
                offline = {**device, "connected": False, "online": False}
                self._devices.pop(key if key is not None else did, None)
                self._emit("connect", {"event": "onDisconnected", "data": data})
                self._emit("peer_info", self._copy_device(offline))
                self._emit("agent_lost", {"deviceId": did})
                closed = max(closed, 1)
        if not any(not other.closed for other in self._epi.sessions):
            self._cancel_kms_rearm()
            self._kms.close_links()
        self.log(f"disconnect device={target or 'tous'} : {closed} session(s)/device(s)")
        return closed

    # -------------------------------------------------------------- databus
    async def publish(self, topic: str, payload, device_id: Optional[str] = None) -> int:
        if isinstance(payload, str):
            try:
                parsed = json.loads(payload)
            except ValueError:
                parsed = None
            payload_obj = parsed if isinstance(parsed, dict) else {"value": payload}
        elif isinstance(payload, dict):
            payload_obj = payload
        else:
            payload_obj = {"value": payload}
        target = device_id.strip().upper() if device_id else None
        count = 0
        for session in list(self._epi.sessions):
            if session.closed or not session.qcqs or not session.peer_id:
                continue
            if target and (session.peer_id.upper() != target
                           and (session.device_id or "").upper() != target):
                continue
            try:
                session.send_dbs(topic, payload_obj, device_id=target)
                count += 1
            except (OSError, ValueError) as exc:
                session.log(f"publish {topic} échoué : {exc!r}")
        # Le bureau initialise ces abonnements avant que le téléphone soit connecté.
        # Ne mémoriser ni contenu, ni commande ciblée, ni action de l'utilisateur.
        if (not count and not target and topic == epi.TOPIC_NOTIFY_OUT
                and payload_obj.get("value") == "" and payload_obj.get("key") in (
                    "HeySynergy_Notification_Add", "HeySynergy_Notification_Delete",
                    "HeySynergy_Notification_Error")):
            self._notification_registrations.add(payload_obj["key"])
        if count and target and payload_obj.get("key") == "phone_start_mirror":
            for session in list(self._epi.sessions):
                if not session.closed and session.peer_id.upper() == target:
                    self._trigger_cast(session, "publish phone_start_mirror")
        elif count and not target and payload_obj.get("key") == "phone_start_mirror":
            for session in list(self._epi.sessions):
                if not session.closed and session.peer_id:
                    self._trigger_cast(session, "publish phone_start_mirror")
        return count

    # ------------------------------------------------------------- appareils
    def local_device(self) -> dict:
        return {
            "deviceId": self.device_id,
            "deviceName": self.device_name,
            "deviceType": self.device_type,
            "ip": self.local_ip,
            "deviceIp": self.local_ip,
            "lan_phone_seen": self._sdp.phone_seen,
            "isSameAccount": True,
            "online": True,
            "connected": True,
            "local_device_id": self.device_id,
            "local_device_name": self.device_name,
            "local_module_id": os.environ.get("DSP_MODEL_ID", "B5339A"),
            "client_device_id": os.environ.get("DSP_CLIENT_DEVICE_ID", self.device_id),
            "abilityInfo": {
                "Resolution": os.environ.get("DSP_LOCAL_RESOLUTION", ""),
                "PhoneModel": os.environ.get("DSP_LOCAL_MODEL", "OplusConnect Linux"),
            },
        }

    def remote_devices(self) -> list[dict]:
        return [self._copy_device(dev) for dev in self._devices.values()]

    @staticmethod
    def _copy_device(device: dict) -> dict:
        copy = {k: v for k, v in device.items() if k != "_announced"}
        copy["abilityInfo"] = dict(device.get("abilityInfo") or {})
        return copy

    def _touch_device(self, ip: Optional[str], *, device_id: Optional[str] = None,
                      name: Optional[str] = None, model: Optional[str] = None,
                      resolution: Optional[str] = None,
                      battery: Optional[dict] = None,
                      connected: Optional[bool] = None,
                      announce: bool = True) -> Optional[dict]:
        did = (device_id or "").strip().upper()
        key = did or (f"ip:{ip}" if ip else "")
        if not key:
            return None
        existing = None
        old_key = None
        if did:
            existing = self._devices.get(did)
        if existing is None and ip:
            for other_key, other in self._devices.items():
                if other.get("ip") != ip:
                    continue
                if did and other.get("deviceId") and other["deviceId"] != did:
                    continue
                if not did and other.get("deviceId"):
                    continue
                existing, old_key = other, other_key
                break
        if existing is None:
            existing = {
                "deviceId": did,
                "deviceName": "",
                "deviceType": self.phone_device_type,
                "ip": ip or "",
                "deviceIp": ip or "",
                "isSameAccount": True,
                "online": True,
                "connected": False,
                "abilityInfo": {"Resolution": "", "PhoneModel": ""},
                "_announced": False,
            }
            self._devices[key] = existing
        elif old_key and old_key != key:
            del self._devices[old_key]
            self._devices[key] = existing
        before = json.dumps({k: v for k, v in existing.items() if k != "_announced"},
                            sort_keys=True)
        if did:
            existing["deviceId"] = did
        if ip:
            existing["ip"] = ip
            existing["deviceIp"] = ip
        if name:
            existing["deviceName"] = name
        if model:
            existing["abilityInfo"]["PhoneModel"] = model
        if resolution:
            existing["abilityInfo"]["Resolution"] = resolution
        if battery is not None:
            existing["batteryInfo"] = dict(battery)
        if connected is not None:
            existing["connected"] = bool(connected)
        existing["online"] = True
        if not existing.get("_announced"):
            if existing.get("deviceId") or announce:
                existing["_announced"] = True
                self._emit("agent_found", self._copy_device(existing))
        elif json.dumps({k: v for k, v in existing.items() if k != "_announced"},
                        sort_keys=True) != before:
            self._emit("peer_info", self._copy_device(existing))
        return existing

    def _emit(self, event: str, body: dict) -> None:
        try:
            self.on_event(event, body)
        except Exception as exc:  # noqa: BLE001 — un abonné ne casse pas le moteur
            self.log(f"on_event({event}) en échec : {exc!r}")

    # ------------------------------------------------------ API KMS (T28)
    async def kms_tap(self, x: float, y: float,
                      display_id: Optional[int] = None) -> dict:
        return await self._kms.tap(x, y, display_id)

    async def kms_swipe(self, x1: float, y1: float, x2: float, y2: float,
                        duration_ms: int = 300) -> dict:
        return await self._kms.swipe(x1, y1, x2, y2, duration_ms)

    async def kms_scroll(self, delta_x: int = 0, delta_y: int = 0,
                         **kwargs) -> dict:
        return await self._kms.scroll(delta_x, delta_y, **kwargs)

    async def kms_key(self, keycode, **kwargs) -> int:
        return await self._kms.key(keycode, **kwargs)

    async def kms_text(self, text: str, **kwargs) -> list[int]:
        return await self._kms.text(text, **kwargs)

    async def kms_three_finger(self, action: str = "home", **kwargs) -> dict:
        return await self._kms.three_finger(action, **kwargs)

    async def kms_point(self, *, x=None, y=None, fx=None, fy=None) -> tuple[float, float]:
        return self._kms.point_px(x=x, y=y, fx=fx, fy=fy)

    async def kms_move(self, *, x=None, y=None, fx=None, fy=None,
                       dx=None, dy=None, drag: bool = False) -> dict:
        if dx is not None or dy is not None:
            body = await self._kms.move_by(float(dx or 0), float(dy or 0),
                                           drag=drag)
            cursor = self._kms.cursor()
            return {"cursor": [cursor[0], cursor[1]] if cursor else None,
                    "delta": body}
        px, py = self._kms.point_px(x=x, y=y, fx=fx, fy=fy)
        cursor = await self._kms.move_to(px, py, drag=drag)
        return {"x": cursor[0], "y": cursor[1], "cursor": [cursor[0], cursor[1]]}

    async def kms_click(self, *, x=None, y=None, fx=None, fy=None,
                        button_type: int = 0, pressed: Optional[bool] = None) -> dict:
        return await self._kms.click(x=x, y=y, fx=fx, fy=fy,
                                     button_type=button_type, pressed=pressed)

    async def kms_long_press(self, *, x=None, y=None, fx=None, fy=None,
                             duration_ms: int = 800, button_type: int = 0) -> dict:
        return await self._kms.long_press(x=x, y=y, fx=fx, fy=fy,
                                          duration_ms=duration_ms,
                                          button_type=button_type)

    async def kms_drag(self, **kwargs) -> dict:
        return await self._kms.drag(**kwargs)

    async def kms_pinch(self, magnification: float = 0.6, steps: int = 4,
                        gap_ms: int = 80, *, fx=None, fy=None,
                        x=None, y=None) -> dict:
        if any(value is not None for value in (x, y, fx, fy)):
            px, py = self._kms.point_px(x=x, y=y, fx=fx, fy=fy)
            await self._kms.move_to(px, py)
        return await self._kms.pinch(magnification, steps, gap_ms)

    async def kms_input_text(self, text: str, mode: str = "auto",
                             gap: float = 0.0,
                             display_id: Optional[int] = None,
                             device_id: Optional[str] = None,
                             layout: Optional[str] = None) -> dict:
        """Texte clavier : touches VK (ASCII) ou IME `key_events` (dispatch 23).

        `mode` : `keys` (INJECT type 3), `commit` (databus Oplus_Cast
        `key_events`), `auto` (touches VK si tout est encodable et un canal KMS
        est connecté, sinon `key_events`).
        `layout` : disposition téléphone (`us` par défaut, `fr` AZERTY) ;
        `DSP_KMS_LAYOUT` sert de défaut.
        """
        mode = str(mode or "auto").lower()
        if mode not in ("auto", "keys", "commit"):
            raise kms.KmsDialectError(f"mode texte inconnu : {mode!r}")
        if mode in ("auto", "keys"):
            try:
                kms.text_vk_events(text, layout=layout)
                encodable = True
            except kms.KmsDialectError:
                if mode == "keys":
                    raise
                encodable = False
            if mode == "auto" and encodable and (
                    self._kms.connected("cast") or self._kms.connected("pointer")):
                sent = await self._kms.text(text, gap=gap, display_id=display_id,
                                            layout=layout)
                return {"text": text, "mode": "keys", "keys": sent}
            if mode == "keys":
                sent = await self._kms.text(text, gap=gap, display_id=display_id,
                                            layout=layout)
                return {"text": text, "mode": "keys", "keys": sent}
        recipients = await self.kms_publish_text(text, device_id)
        if mode == "commit" and not recipients:
            raise kms.KmsNotConnected("texte IME : aucun abonné databus (session absente)")
        return {"text": text, "mode": "commit", "recipients": int(recipients)}

    async def kms_publish_text(self, text: str,
                               device_id: Optional[str] = None) -> int:
        """Texte IME 17.x : `Oplus_Cast`/`key_events` (dispatch 23)."""
        payload = kms.key_events_payload(text)
        return await self.publish(cast_mod.TOPIC_CAST, payload, device_id)

    async def kms_switch_display(self, display_id: int,
                                 device_id: Optional[str] = None) -> int:
        """`window_switch` même port : le tél change `display_id` sans reconnecter."""
        msg = kms.input_service_message(self.local_ip, self._kms.port,
                                        display_id=int(display_id),
                                        event_type="window_switch")
        payload = {"key": "input_service",
                   "value": json.dumps(msg, separators=(",", ":"))}
        return await self.publish(cast_mod.TOPIC_CAST, payload, device_id)

    def kms_state(self) -> dict:
        return self._kms.state()

    # ------------------------------------------------------------- callbacks
    def _on_sdp_query(self, ip: str) -> None:
        self._touch_device(ip, connected=None, announce=False)

    def _on_peer(self, ip: str, device_id: str, name: Optional[str] = None,
                 model: Optional[str] = None) -> None:
        self._touch_device(ip, device_id=device_id, name=name, model=model,
                           connected=True)

    def _on_phone_databus(self, session: epi.EpiSession, topic: str, payload: dict,
                          outer: dict) -> None:
        did = str(outer.get("dbs_msg_from_device") or session.device_id
                  or session.peer_id or "").upper()
        if did:
            self._touch_device(session.peer_ip, device_id=did, connected=True)
        # Le client filtre les alertes si CrossNotifyAbility < 1000. Un abonnement
        # seul ne prouve rien : attendre une alerte structurée du pair connecté.
        if (topic == epi.TOPIC_NOTIFY_IN and session.connect_notified
                and session.connect_data and session.connect_data.get("desktop_session")
                and did == (session.peer_id or "").upper() and not session.notification_received
                and isinstance(payload, dict) and payload.get("key") == "HeySynergy_Notification_Add"):
            notice = _parse_json(payload.get("value"))
            if isinstance(notice, dict) and notice.get("key"):
                session.notification_received = True
                self._emit_switch_status(session)
        msg_text = (payload if isinstance(payload, str)
                    else json.dumps(payload, separators=(",", ":")))
        self._emit("databus", {"topic": topic, "msg": msg_text, "device_id": did})
        key = payload.get("key") if isinstance(payload, dict) else None
        value = payload.get("value") if isinstance(payload, dict) else None
        if key == "IcdfStatus" and value == "Init":
            self._publish_clipboard_state(session, did, "IcdfStatus Init reçu")
        if did and key == "batteryInfo":
            parsed_battery = _parse_json(value)
            if isinstance(parsed_battery, dict):
                self._touch_device(session.peer_ip, device_id=did,
                                   connected=True, battery=parsed_battery)
        try:
            trigger = cast_mod.handle_phone_message(
                session, topic, key, value, log=session.log,
                on_input=lambda event: self._emit(
                    "input", dict(event, device_id=did)))
        except Exception as exc:  # noqa: BLE001
            session.log(f"traitement cast en échec : {exc!r}")
            trigger = None
        resolution = session.cast.phone.get("phone_screen_resolution")
        model = session.cast.phone.get("phone_model")
        if did and ((isinstance(resolution, str) and resolution)
                    or (isinstance(model, str) and model)):
            self._touch_device(
                session.peer_ip, device_id=did, connected=True,
                resolution=resolution if isinstance(resolution, str) else None,
                model=model if isinstance(model, str) else None)
        if session.connect_notified:
            self._emit_switch_status(session)
        if trigger == "cast":
            self._trigger_cast(session, "phone_start_mirror")

    # -------------------------------------------------------- KMS (input PC->tél)
    def _schedule_kms_arm(self, session: epi.EpiSession) -> None:
        if not self._kms.enabled:
            return
        task = asyncio.ensure_future(self._arm_kms(session))
        self._kms_tasks.add(task)
        task.add_done_callback(self._kms_tasks.discard)

    async def _arm_kms(self, session: epi.EpiSession) -> None:
        """Arme les deux sockets KMS dès la session TL/databus prête.

        `input_service` (Oplus_Cast, dispatch 61) fait ouvrir `CastSocketInputHost`
        (clavier, `type` 3/7/8) ; `kms_ability_sync` (Oplus_KeyMouseLink) fait
        ouvrir `KmsInputManager` (pointeur, `type` 0/1/2/3/4/5/9 + MOVE_IN).
        Les deux publications sont espacées (> 1 ms) : le DBR du datatrans
        déduplique par `(source, seq)` et `seq` est l'horloge ms.
        """
        port = self._kms.port
        if not port:
            session.log("KMS : aucun port cast lié, input_service non publié")
            return
        display_id = _env_int("DSP_KMS_DISPLAY_ID", -1)
        try:
            if session.closed or not self._started:
                return
            self._send_kms_cast(session)
            await asyncio.sleep(0.01)
            if session.closed or not self._started:
                return
            pointer_port = self._kms.pointer_port
            if pointer_port:
                self._send_kms_pointer(session)
            self._emit("kms", {"event": "armed", "cast_port": port,
                               "pointer_port": pointer_port,
                               "device_id": (session.device_id or "").upper(),
                               "display_id": display_id})
            if session.cast.cast_active and self._kms_missing():
                self._schedule_kms_rearm(2.0)
        except (OSError, kms.KmsCryptoError) as exc:
            session.log(f"KMS armement échoué : {exc!r}")

    def _send_kms_cast(self, session: epi.EpiSession) -> bool:
        """`input_service` (Oplus_Cast, dispatch 61) : ouvre le socket KMS cast."""
        port = self._kms.port
        if not port:
            return False
        display_id = _env_int("DSP_KMS_DISPLAY_ID", -1)
        random_pwd = ""
        test_data = ""
        if getattr(self._kms.codec, "validated", False):
            random_pwd = os.environ.get("DSP_KMS_PASSWORD", "")
            test_data = os.environ.get("DSP_KMS_TEST_DATA", "")
        msg = kms.input_service_message(
            self.local_ip, port, display_id=display_id,
            event_type="connect", random_pwd=random_pwd, test_data=test_data)
        cast_mod.send_first_rank(session, "input_service", msg,
                                 tag="KMS-INPUT", log=session.log)
        return True

    def _on_kms_event(self, event: str, body: dict) -> None:
        name = body.get("event") if isinstance(body, dict) else None
        if name == "disconnected" and body.get("channel") in ("cast", "pointer"):
            self._schedule_kms_rearm()
        elif name == "connected" and not self._kms_missing():
            self._cancel_kms_rearm()
        self._emit(event, body)

    def _mirror_peer(self) -> Optional[str]:
        peers = [s.peer_ip for s in self._epi.sessions if not s.closed and s.cast.cast_active]
        return peers[0] if len(peers) == 1 else None

    def _any_cast_active(self) -> bool:
        return any((not s.closed) and s.cast.cast_active
                   for s in self._epi.sessions)

    def _cancel_kms_rearm(self) -> None:
        task, self._kms_rearm = self._kms_rearm, None
        if task is not None and not task.done():
            task.cancel()
        self._kms_rearm_tries = 0

    def _on_cast_stop(self, params: Optional[dict] = None) -> int:
        """`/stop_mirror` (cast-service) : rend le clavier au téléphone.

        Sans cast actif, le téléphone ne doit plus garder le mode ``input PC``
        (`input_service` 61) ni le socket KMS : on ferme les liens et on
        annule toute reprise en cours.
        """
        params = dict(params or {})
        wanted = str(params.get("deviceId") or params.get("device_id")
                     or "").upper()
        stopped = 0
        for session in list(self._epi.sessions):
            if session.closed:
                continue
            did = (session.device_id or session.peer_id or "").upper()
            if wanted and did != wanted and (session.peer_id or "").upper() != wanted:
                continue
            session.cast.cast_active = False
            session.desktop_owner = None
            stopped += 1
        self._cancel_kms_rearm()
        closed = self._kms.close_links()
        self.log(f"[kms] cast arrêté ({stopped} session(s)) : {closed} lien(s) "
                 f"clavier/pointeur fermé(s), clavier rendu au téléphone")
        return stopped

    def _schedule_kms_rearm(self, delay: float = 1.0) -> None:
        if not self._kms.enabled or not self._started:
            return
        if not self._any_cast_active():
            return
        if self._kms_rearm_tries >= self._kms_rearm_max:
            return
        if self._kms_rearm is not None and not self._kms_rearm.done():
            return
        self._kms_rearm_tries += 1
        self._kms_rearm = asyncio.ensure_future(self._kms_rearm_cast(delay))

    def _kms_missing(self) -> bool:
        return bool((self._kms.port and not self._kms.connected("cast")) or
                    (self._kms.pointer_port and not self._kms.connected("pointer")))

    async def _kms_rearm_cast(self, delay: float) -> None:
        await asyncio.sleep(delay)
        if not self._started or not self._kms_missing():
            return
        for session in list(self._epi.sessions):
            if session.closed or not session.cast.cast_active:
                continue
            try:
                if not self._kms.connected("cast") and self._send_kms_cast(session):
                    await asyncio.sleep(0.01)  # Séparer les séquences databus en ms.
                if (not session.closed and session.cast.cast_active
                        and not self._kms.connected("pointer")):
                    self._send_kms_pointer(session)
            except (OSError, kms.KmsCryptoError) as exc:
                session.log(f"KMS ré-armement échoué : {exc!r}")
        self._kms_rearm = None
        if self._kms_missing():
            self._schedule_kms_rearm(min(10.0, max(1.0, delay * 2.0)))

    def _send_kms_pointer(self, session: epi.EpiSession) -> None:
        pointer_port = self._kms.pointer_port
        if not pointer_port:
            return
        random_pwd = ""
        test_data = ""
        if getattr(self._kms.codec, "validated", False):
            random_pwd = os.environ.get("DSP_KMS_PASSWORD", "")
            test_data = os.environ.get("DSP_KMS_TEST_DATA", "")
        remote_id = (session.device_id or session.peer_id or "").lower()
        payload = kms.kms_ability_payload(
            self.local_ip, pointer_port, self.device_id, remote_id,
            phone_ip=session.peer_ip,
            local_device_name=self.device_name,
            remote_device_name=session.device_name or "phone",
            random_pwd=random_pwd, test_data=test_data)
        session.send_dbs("Oplus_KeyMouseLink", payload, ids=[])
        session.log(
            f"DBS SEND KMS-POINTER key=kms_ability_sync "
            f"msg_cmd=pc_device_info socket_port={pointer_port} "
            f"-> {session.peer_id}")

    def _on_kms_sub_retrigger(self, session: epi.EpiSession, reason: str) -> None:
        """Abonnement `Oplus_KeyMouseLink` annoncé : ré-émettre `kms_ability_sync`
        si le socket pointeur n'est pas connecté, et `input_service` si le cast
        est actif et le socket clavier absent (l'armement peut précéder
        l'abonnement du téléphone et être perdu)."""
        if not self._kms.enabled or session.closed:
            return
        if not self._kms.connected("cast") and session.cast.cast_active:
            session.log(f"KMS cast non connecté ({reason}) : renvoi input_service")
            try:
                self._send_kms_cast(session)
            except (OSError, kms.KmsCryptoError) as exc:
                session.log(f"KMS cast renvoi échoué : {exc!r}")
        if self._kms.connected("pointer"):
            return
        session.log(f"KMS pointer non connecté ({reason}) : renvoi kms_ability_sync")
        try:
            self._send_kms_pointer(session)
        except (OSError, kms.KmsCryptoError) as exc:
            session.log(f"KMS pointer renvoi échoué : {exc!r}")

    def _publish_clipboard_state(self, session: epi.EpiSession, did: str,
                                 why: str) -> None:
        """État presse-papiers PC sur `Oplus_MacConnect` (sens tél -> PC).

        Sans `clipboard_state_first_time`/`clipboard_state_active`, le tél 17.x ne
        publie jamais `clipboard_data`. Sur une base téléphone vierge, `IcdfStatus Init`
        n'arrive qu'à la première copie : on publie donc aussi à la connexion et à
        l'abonnement databus du téléphone.
        """
        session.log(f"{why} → état presse-papiers PC publié")
        state = json.dumps({"crossdeviceClipboardVersion": "1000",
                            "source": "windows", "state": 1},
                           separators=(",", ":"))
        for ck in ("clipboard_state_first_time", "clipboard_state_active"):
            asyncio.ensure_future(self.publish(
                "Oplus_MacConnect", {"key": ck, "value": state},
                device_id=did or None))

    async def _register_notifications(self, session: epi.EpiSession) -> None:
        for key in sorted(self._notification_registrations):
            await asyncio.sleep(0.01)
            if session.closed or epi.TOPIC_NOTIFY_OUT not in session.phone_sub:
                return
            try:
                session.send_dbs(epi.TOPIC_NOTIFY_OUT, {"key": key, "value": ""},
                                 device_id=session.peer_id)
            except (OSError, ValueError) as exc:
                session.log(f"inscription notifications échouée : {exc!r}")
                return
        session.log("notifications : inscriptions transmises au téléphone")

    def _arm_notifications(self, session: epi.EpiSession) -> None:
        if (self._notification_registrations and session.notification_task is None
                and self.connect_auth and session.connect_data and session.qcqs
                and session.peer_id and not session.closed
                and epi.TOPIC_NOTIFY_OUT in session.phone_sub):
            session.notification_task = asyncio.create_task(self._register_notifications(session))

    def _on_phone_topic_sync(self, session: epi.EpiSession) -> None:
        self._arm_notifications(session)
        if session.clipboard_state_topic_sent:
            return
        session.clipboard_state_topic_sent = True
        did = (session.device_id or session.peer_id or "").upper()
        self._publish_clipboard_state(session, did, "abonnement databus tél")

    def _on_session_ready(self, session: epi.EpiSession) -> None:
        """Session TL/databus prête : `connect_callback` `onConnected` pour l'UI 16.0.33.

        L'UI officielle ne connaît l'état connecté que par cet événement
        (`BRIDGE_EVENT.CONNECT_CALLBACK` → `Ne(e)` « callbackRes ») : il remplit
        `ae.connectCallbackInfo` (device_type, device_address, is_same_account,
        connect_type, device_id, device_name) lu par le handler `phone_start_mirror`.
        """
        did = (session.device_id or session.peer_id or "").upper()
        device = self._touch_device(session.peer_ip, device_id=did or None,
                                    name=session.device_name or None,
                                    connected=True) or {}
        device_type = self.phone_device_type
        is_same_account = os.environ.get("DSP_SAME_ACCOUNT", "0") != "0"
        connect_type = _env_int("DSP_CONNECT_TYPE", 8)
        data = {
            "device_id": did,
            "device_name": session.device_name or device.get("deviceName") or "",
            "device_type": device_type,
            "device_address": session.peer_ip,
            "is_same_account": is_same_account,
            "connect_type": connect_type,
            "lan_ip": session.peer_ip,
        }
        if device:
            device.update({
                "deviceId": did or device.get("deviceId") or "",
                "deviceName": data["device_name"],
                "deviceType": device_type,
                "ip": session.peer_ip,
                "deviceIp": session.peer_ip,
                "device_address": session.peer_ip,
                "lan_ip": session.peer_ip,
                "isSameAccount": is_same_account,
                "connect_type": connect_type,
                "connected": True,
                "online": True,
            })
        if self.connect_auth:
            data["desktop_session"] = uuid.uuid4().hex
        session.connect_data = data
        self._arm_notifications(session)
        self._emit("connect", {"event": "onConnected", "data": data})
        self._emit_switch_status(session)
        self._publish_clipboard_state(session, did, "connexion")

    def _emit_switch_status(self, session: epi.EpiSession) -> None:
        """Databus `switchStatus` sur `Oplus_MacConnect` (chemin `on_event("databus")`).

        Émis juste après `connect_callback onConnected` (le handler officiel lit
        `ae.connectCallbackInfo.device_type`/`connect_type`), puis ré-émis si le
        téléphone annonce une autre résolution/modèle (`Oplus_Cast`).
        """
        data = session.connect_data or {}
        did = (session.device_id or session.peer_id or "").upper()
        phone = session.cast.phone
        status = switch_status(
            device_name=str(data.get("device_name") or session.device_name or ""),
            resolution=str(phone.get("phone_screen_resolution") or ""),
            phone_model=str(phone.get("phone_model") or ""))
        if session.notification_received:
            status["CrossNotifyAbility"] = 1000
        value = json.dumps(status, separators=(",", ":"))
        if session.switch_status_sent == value:
            return
        session.switch_status_sent = value
        msg = json.dumps({"key": SWITCH_STATUS_KEY, "value": value},
                         separators=(",", ":"))
        self._emit("databus", {"topic": cast_mod.TOPIC_MAC, "msg": msg,
                               "device_id": did})
        session.log(f"databus SEND switchStatus : {value}")

    def _trigger_cast(self, session: epi.EpiSession, why: str) -> None:
        state = session.cast
        if state.cast_task is not None and not state.cast_task.done():
            session.log(f"CAST déjà en cours ({why} ignoré)")
            return
        if not state.cast_active:
            state.cast_active = True
            self._kms_rearm_tries = 0
            self._schedule_kms_arm(session)
        state.cast_task = asyncio.ensure_future(self._run_cast(session, why))

    async def _run_cast(self, session: epi.EpiSession, why: str) -> None:
        try:
            await cast_mod.cast_sequence(
                session, local_ip=self.local_ip, identity_path=self.identity_path,
                log=session.log, why=why)
        except Exception as exc:  # noqa: BLE001
            session.log(f"CAST tâche en échec : {exc!r}")

    def _on_session_closed(self, session: epi.EpiSession) -> None:
        did = (session.device_id or session.peer_id or "").upper()
        data = session.connect_data
        if data is not None:
            session.connect_data = None
            self._emit("connect", {"event": "onDisconnected", "data": dict(data)})
        if not did:
            return
        alive = any((not other.closed) and other is not session
                    and ((other.device_id or "").upper() == did
                         or (other.peer_id or "").upper() == did)
                    for other in self._epi.sessions)
        if alive:
            return
        session.cast.cast_active = False
        if not any(not other.closed for other in self._epi.sessions):
            self._cancel_kms_rearm()
            self._kms.close_links()
        device = self._devices.pop(did, None)
        if device is None:
            return
        device["connected"] = False
        device["online"] = False
        self._emit("peer_info", self._copy_device(device))
        self._emit("agent_lost", {"deviceId": device.get("deviceId", "")})
