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
     session (`DSP_CAST_AUTOSTART=1`, équivalent legacy `EPI_CAST=1`), (b) à la
     réception de `phone_start_mirror` du téléphone (`Oplus_MacConnect` ou
     `cast_ability_sync`), (c) par `publish()` sur `Oplus_MacConnect`/`Oplus_Cast`
     avec `key="phone_start_mirror"`. Correctifs ETAT-CAST : `screen_record_authorize`
     reçu ⇒ réponse `{allow_value: 1}` (garde `record_authorized_reply` par
     session), `CAST_EXTRA` par défaut
     `resolution=12722772,screen_record_authorize=1`.
  9. **Événements** : `on_event(event, body)` est appelé de façon synchrone dans
     la boucle — le socle relaie sur `/tmp/oplus-dsp-event` :
       ("databus", {"topic": str, "msg": str, "device_id": str}) — `msg` est le
         JSON (chaîne) du `dbs_msg_payload` reçu, ex. `{"key":…,"value":…}` ;
         émis aussi par le moteur juste après `onConnected` pour `Oplus_MacConnect`
         `{"key":"switchStatus","value":"<JSON>"}` (bouton cast de l'UI 16.0.33 :
         `getHaveShowCastButton` exige `deviceType != 10` et `CastAbility >= 1000`) ;
       ("agent_found", device) / ("peer_info", device) / ("agent_lost",
         {"deviceId": str}) — `device` inclut `deviceId`, `deviceName`,
         `deviceType`, `ip`, `deviceIp`, `isSameAccount`, `online`, `connected`,
         `abilityInfo` (`Resolution`, `PhoneModel`).
  10. **`publish(topic, payload, device_id=None) -> int`** : envoie un message
      `msg_normal_topic_data` (DBR 42) aux sessions TL connectées (`device_id`
      filtre sur l'id hexadécimal 12 o.) et rend le nombre de destinataires
      joignables. `payload` dict est passé tel quel dans `dbs_msg_payload`
      (`{"key":…,"value":…}`) ; une chaîne JSON est désérialisée.
  11. **`device_id`** : 12 hexadécimaux (ex. `9F0928687F48`), normalisé en
      majuscules côté API (`deviceId`), en minuscules dans les trames DBR.
  12. **Limite connue** : le socle (`ipc/`) adapte la forme exacte des charges
      `databus_callback` / `onAgentFound` / `get_local_device` / `get_remote_device`
      aux attentes du JS officiel ; le moteur fournit les objets ci-dessus.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from typing import Callable, Optional

from . import cast as cast_mod
from . import epi, scp, sdp, synergy, wfd
from .cast import CastConfigError

__all__ = ["DspEngine", "CastConfigError", "switch_status"]

SWITCH_STATUS_KEY = "switchStatus"
SWITCH_STATUS_RESOLUTION = "1272*2772"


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
                 on_event: Callable[[str, dict], None]) -> None:
        self.device_id = _norm_device_id(device_id)
        self.device_name = device_name or "DeepPurple"
        self.device_type = int(device_type)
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
        self.ports: dict = {"sdp": None, "scp": None, "epi": []}

        self._devices: dict[str, dict] = {}
        self._announce_task: Optional[asyncio.Task] = None
        self._started = False

        self._scp = scp.ScpResponder(
            device_id=self.device_id, ksc=self.ksc, alias=self.ksc_alias,
            log=lambda text: self.log(f"[scp] {text}"),
            device_name=self.device_name,
            identity_path=os.environ.get("OCONNECT_SCP_IDENTITY_KEY",
                                        "/tmp/oplus-dsp-scp-identity.pem"),
            legacy_identity=os.environ.get("SCP_IDENTITY_JSON"),
            on_peer=self._on_peer)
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
            on_session_closed=self._on_session_closed,
            on_session_ready=self._on_session_ready,
            on_peer=self._on_peer)
        self._wss = synergy.synergy_from_env(
            log=lambda text: self.log(f"[wss] {text}"), host=self.host,
            on_start_mirror=self._on_wss_start_mirror)
        self.wss_start_mirror = False
        self._wfd_sink_proc: Optional[subprocess.Popen] = None

    # ------------------------------------------------------------ cycle de vie
    async def start(self) -> None:
        if self._started:
            return
        scp_port = await self._scp.start(self.host, self._scp_port)
        self._sdp.csp_port = scp_port
        sdp_port = await self._sdp.start(self.host, self._sdp_port)
        epi_ports = await self._epi.start(self.host, self._epi_ports)
        wss_port = await self._wss.start()
        self.ports = {"sdp": sdp_port, "scp": scp_port, "epi": epi_ports,
                      "wss": wss_port}
        self._started = True
        self.log(f"moteur protocole prêt : SDP {sdp_port}, SCP {scp_port}, "
                 f"EPI {', '.join(map(str, epi_ports))} "
                 f"wss {wss_port if wss_port else 'non démarré'} "
                 f"(device_id={self.device_id}, nom={self.device_name})")
        targets = [t.strip() for t in os.environ.get("DSP_ANNOUNCE_TARGETS", "").split(",")
                   if t.strip()]
        if targets:
            self._announce_task = asyncio.ensure_future(self._announce_loop(targets))

    async def stop(self) -> None:
        if self._announce_task is not None:
            self._announce_task.cancel()
            self._announce_task = None
        if self._wfd_sink_proc is not None and self._wfd_sink_proc.poll() is None:
            self._wfd_sink_proc.terminate()
            try:
                self._wfd_sink_proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._wfd_sink_proc.kill()
        self._wfd_sink_proc = None
        await self._sdp.stop()
        await self._scp.stop()
        await self._epi.stop()
        await self._wss.stop()
        self._started = False
        self.log("moteur protocole arrêté")

    def _on_wss_start_mirror(self) -> None:
        self.wss_start_mirror = True
        self.log("[wss] start_mirror reçu du téléphone (miroir HeyCast 14.x)")
        self._launch_wfd_sink()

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

    async def _announce_loop(self, targets: list[str]) -> None:
        port = int(os.environ.get("DSP_ANNOUNCE_PORT", "10150"))
        interval = float(os.environ.get("DSP_ANNOUNCE_INTERVAL", "20"))
        try:
            while True:
                for target in targets:
                    await self._sdp.announce_once(target, port)
                await asyncio.sleep(interval)
        except asyncio.CancelledError:
            return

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
                "deviceType": int(os.environ.get("DSP_PHONE_DEVICE_TYPE", "8")),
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
        msg_text = (payload if isinstance(payload, str)
                    else json.dumps(payload, separators=(",", ":")))
        self._emit("databus", {"topic": topic, "msg": msg_text, "device_id": did})
        key = payload.get("key") if isinstance(payload, dict) else None
        value = payload.get("value") if isinstance(payload, dict) else None
        try:
            trigger = cast_mod.handle_phone_message(
                session, topic, key, value, log=session.log)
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
        data = {
            "device_id": did,
            "device_name": session.device_name or device.get("deviceName") or "",
            "device_type": int(device.get("deviceType")
                               or os.environ.get("DSP_PHONE_DEVICE_TYPE", "8")),
            "device_address": session.peer_ip,
            "is_same_account": os.environ.get("DSP_SAME_ACCOUNT", "0") != "0",
            "connect_type": int(os.environ.get("DSP_CONNECT_TYPE", "8")),
            "lan_ip": session.peer_ip,
        }
        session.connect_data = data
        self._emit("connect", {"event": "onConnected", "data": data})
        self._emit_switch_status(session)

    def _emit_switch_status(self, session: epi.EpiSession) -> None:
        """Databus `switchStatus` sur `Oplus_MacConnect` (chemin `on_event("databus")`).

        Émis juste après `connect_callback onConnected` (le handler officiel lit
        `ae.connectCallbackInfo.device_type`/`connect_type`), puis ré-émis si le
        téléphone annonce une autre résolution/modèle (`Oplus_Cast`).
        """
        data = session.connect_data or {}
        did = (session.device_id or session.peer_id or "").upper()
        phone = session.cast.phone
        value = json.dumps(switch_status(
            device_name=str(data.get("device_name") or session.device_name or ""),
            resolution=str(phone.get("phone_screen_resolution") or ""),
            phone_model=str(phone.get("phone_model") or "")),
            separators=(",", ":"))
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
        device = self._devices.pop(did, None)
        if device is None:
            return
        device["connected"] = False
        device["online"] = False
        self._emit("peer_info", self._copy_device(device))
        self._emit("agent_lost", {"deviceId": device.get("deviceId", "")})
