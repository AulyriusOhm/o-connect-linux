"""Séquence cast sur le topic `Oplus_Cast` (et déclencheur `phone_start_mirror`).

Porté de `oconnect/protocol/epi_tl.py` legacy (`cast_params`, `cast_sync_payload`,
`dbs_extra_msgs`, `dbs_cast_payload`, `cast_sequence`, `conflict_gate`,
`send_pc_control`, `send_mirage_start`, `on_cast_message`) + correctifs
`docs/ETAT-CAST.md` (2026-11-13) :

  * sur `screen_record_authorize` reçu du téléphone, répondre
    `cast_ability_sync` / `screen_record_authorize` `{allow_value: 0}`, avec la
    garde anti-boucle `record_authorized_reply` (une réponse par session) ;
  * `CAST_EXTRA` par défaut `resolution=12722772,screen_record_authorize=0`.
    Preuve 17.20.11 (`CastScreenRecordAuthorize` enum + `CastMessageManager.sendAuthorizeResult`
    qui envoie `ordinal()`) : 0 = ON_ALLOW, 1 = ON_DISALLOW, 2 = ON_DIALOG.
    Envoyer 1 (= refus) faisait stopper la source sur le téléphone
    (`REMOTE_DISCONNECT: Source Release`) ;
  * `odmf_auth_info` lit l'identité publiée par cast-service
    (`identity_path`, défaut `/tmp/oplus-cast-identity.json`), surchargeable
    par `ODMF_AUTH` (legacy). Vide ou invalide ⇒ `CastConfigError` explicite,
    `rsp_odmf_key` n'est pas publié.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Callable, Optional

CAST_PORT_DEFAULT = 7236

# `CastDispatchMessage.messageList` (docs/SESSION-EXACTE.md §1) : six clés de
# premier rang, pas une de plus ; toute autre clé est refusée.
CAST_DISPATCH = {
    "cast_ability_sync": 50,
    "pc_control": 60,
    "input_service": 61,
    "key_events": 23,
    "mirage_start": 6,
    "mirage_stop": 7,
}

# `AudioOutputPath` (heycast/…/audio/AudioOutputPath.java) : l'ordinal EST le protocole.
AUDIO_OUTPUT = {"REMOTE": 0, "LOCAL": 1, "BOTH": 2}
AUDIO_OUTPUT_NAMES = {v: k for k, v in AUDIO_OUTPUT.items()}

TOPIC_CAST = "Oplus_Cast"
TOPIC_MAC = "Oplus_MacConnect"

DEFAULT_CAST_EXTRA = "resolution=12722772,screen_record_authorize=0"


class CastConfigError(RuntimeError):
    """Config qui rendrait la session muette côté téléphone : on échoue fort."""


class CastState:
    """État cast d'une session TL (ex-ST/PHONE de epi_tl legacy)."""

    def __init__(self) -> None:
        self.phone: dict = {}
        self.events = {"resolution": asyncio.Event(), "continue": asyncio.Event()}
        self.record_authorized_reply = False
        self.cast_sent = False
        self.cast_task: Optional[asyncio.Task] = None
        self.cast_active = False
        self.last_error: Optional[str] = None


# ------------------------------------------------------------------ config env
def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        raise CastConfigError(f"{name}={raw!r} : entier attendu") from None


def cast_port() -> int:
    return _env_int("CAST_PORT", CAST_PORT_DEFAULT)


def cast_client_id() -> int:
    return _env_int("CAST_CLIENT_ID", 1)


def mirage_component() -> str:
    """`component_name` du CastParams : vide = miroir, non vide = fenêtre applicative."""
    return (os.environ.get("CAST_MIRAGE_COMPONENT") or "").strip()


def cast_server_ip(local_ip: str) -> str:
    return os.environ.get("CAST_SERVER_IP") or local_ip


def audio_output_path() -> int:
    """`audio_output_path` : hors [0, 2] le téléphone répond -2 et jette le paramètre."""
    raw = (os.environ.get("OCONNECT_AUDIO_OUTPUT")
           or os.environ.get("CAST_AUDIO_PATH") or "REMOTE")
    text = raw.strip().upper()
    if text.lstrip("+-").isdigit():
        path = int(text)
        if path not in AUDIO_OUTPUT_NAMES:
            raise CastConfigError(
                f"audio_output_path={path} hors [0,2] : le téléphone répond -2 "
                f"(« Illegal audio output path:{path} », CastService.java:2074)")
        return path
    if text not in AUDIO_OUTPUT:
        raise CastConfigError(
            f"audio_output_path={raw!r} inconnu : AudioOutputPath = "
            f"{', '.join(AUDIO_OUTPUT)} (ou 0/1/2)")
    return AUDIO_OUTPUT[text]


def audio_output_name(path: Optional[int] = None) -> str:
    value = audio_output_path() if path is None else path
    return AUDIO_OUTPUT_NAMES.get(value, str(value))


def _validate_auth_text(text: str, origin: str) -> str:
    stripped = text.strip()
    if not stripped:
        raise CastConfigError(f"{origin} vide : le téléphone refuse "
                              f"(« odmf auth info empty ») et n'appelle jamais startCast")
    try:
        obj = json.loads(stripped)
    except ValueError as exc:
        raise CastConfigError(f"{origin} n'est pas du JSON ({exc}) : refusé par "
                              f"setNearFieldAuthInfo") from None
    if not isinstance(obj, dict) or not obj.get("public_key") or not obj.get("id"):
        raise CastConfigError(
            f"{origin} doit être l'objet AuthUtils {{id, public_key, timestamp, "
            f"auth_version}} : setNearFieldAuthInfo le refuse sinon")
    return stripped


def odmf_auth_info_text(identity_path: str) -> str:
    """`odmf_auth_info` du CastParams : JSON AuthUtils, jamais un faux JSON.

    Source : `ODMF_AUTH` si présent (legacy), sinon le fichier d'identité publié
    par cast-service (`identity_path`, `/tmp/oplus-cast-identity.json`).
    """
    raw = os.environ.get("ODMF_AUTH")
    if raw is not None:
        return _validate_auth_text(raw, "ODMF_AUTH")
    try:
        with open(identity_path, "r", encoding="utf-8") as handle:
            text = handle.read()
    except OSError as exc:
        raise CastConfigError(
            f"identité ODMF introuvable ({identity_path}) : cast-service doit la "
            f"publier avant le cast ({exc.strerror})") from None
    return _validate_auth_text(text, f"identité ODMF {identity_path}")


async def wait_identity(identity_path: str, *, log: Callable[[str], None],
                        timeout: Optional[float] = None,
                        interval: float = 0.05) -> str:
    """`odmf_auth_info` en attendant la publication d'identité par cast-service.

    cast-service (spawné par `phoneCast.exe`/le harnais au moment du cast) écrit
    `/tmp/oplus-cast-identity.json` atomiquement dès que sa signalisation écoute ;
    `phone_start_mirror` peut arriver avant. On attend `CAST_IDENTITY_WAIT`
    secondes (défaut 2 s, 0 = aucune attente) au lieu d'abandonner la séquence.
    """
    if timeout is None:
        timeout = float(os.environ.get("CAST_IDENTITY_WAIT", "2.0"))
    deadline = time.monotonic() + max(0.0, timeout)
    annonce = False
    while True:
        try:
            return odmf_auth_info_text(identity_path)
        except CastConfigError as exc:
            if time.monotonic() >= deadline:
                raise
            if not annonce:
                log(f"CAST identité ODMF pas encore publiée ({exc}) : "
                    f"attente jusqu'à {timeout:g}s")
                annonce = True
            await asyncio.sleep(interval)


def cast_params(local_ip: str, identity_path: str) -> dict:
    """com.oplus.linker…CastSceneManager$CastParams (Gson)."""
    return {
        "port": cast_port(),
        "client_id": cast_client_id(),
        "odmf_auth_info": odmf_auth_info_text(identity_path),
        "server_ip": cast_server_ip(local_ip),
        "component_name": mirage_component(),
        "notifyKey": os.environ.get("CAST_NOTIFY_KEY", ""),
        "privacyProtect": os.environ.get("OCONNECT_PRIVACY_PROTECT", "0") != "0",
    }


def cast_sync_payload() -> dict:
    """`CastSceneManager$CastSync` (msgCmd `pc_devicetype_supportodmf`)."""
    return {
        "device_type": os.environ.get("CAST_PC_DEVICE_TYPE", "Win"),
        "pc_support_odmf": os.environ.get("CAST_PC_SUPPORT_ODMF", "1") != "0",
        "notifyKey": os.environ.get("CAST_NOTIFY_KEY", ""),
        "mirageFrom": 0,
        "castMode": 0,
        "castComponent": mirage_component(),
        "audioPath": audio_output_path(),
    }


def dbs_extra_msgs() -> list[tuple[str, dict]]:
    """Messages supplémentaires à publier avant/après `rsp_odmf_key`.

    Format `CAST_EXTRA="resolution=12722772,screen_record_authorize=0"`.
    """
    spec = os.environ.get("CAST_EXTRA", DEFAULT_CAST_EXTRA)
    out = []
    for item in spec.split(","):
        item = item.strip()
        if not item:
            continue
        cmd, _, val = item.partition("=")
        key = ("resolution_value" if cmd == "resolution"
               else os.environ.get("CAST_EXTRA_KEY", "allow_value"))
        try:
            number = int(val)
        except ValueError:
            raise CastConfigError(f"CAST_EXTRA {cmd!r} : valeur entière attendue, "
                                  f"reçu {val!r}") from None
        out.append((cmd, {key: number}))
    return out


# ------------------------------------------------------------ charges utiles
def cast_message(msg_cmd: str, msg_body=None, msg_type: int = 0,
                 msg_value: int = 0) -> dict:
    """`CastMessage` (`@SerializedName` snake_case) : l'enveloppe de tout le canal."""
    return {
        "client_id": cast_client_id(),
        "msg_body": "" if msg_body is None else (
            msg_body if isinstance(msg_body, str)
            else json.dumps(msg_body, separators=(",", ":"))),
        "msg_cmd": msg_cmd,
        "msg_type": msg_type,
        "msg_value": msg_value,
    }


def dbs_ability_payload(msg_cmd: str, msg_body) -> dict:
    return {
        "key": "cast_ability_sync",
        "value": json.dumps({
            "client_id": cast_client_id(),
            "msg_body": (msg_body if isinstance(msg_body, str)
                         else json.dumps(msg_body, separators=(",", ":"))),
            "msg_cmd": msg_cmd,
            "msg_type": 0,
            "msg_value": 0,
        }, separators=(",", ":")),
    }


def dbs_cast_payload(local_ip: str, identity_path: str) -> dict:
    """`rsp_odmf_key` : clé `cast_ability_sync`, valeur = CastMessage dont
    `msg_body` est le JSON CastParams **en chaîne**."""
    return {
        "key": "cast_ability_sync",
        "value": json.dumps({
            "client_id": cast_client_id(),
            "msg_body": json.dumps(cast_params(local_ip, identity_path),
                                   separators=(",", ":")),
            "msg_cmd": "rsp_odmf_key",
            "msg_type": 0,
            "msg_value": 0,
        }, separators=(",", ":")),
    }


# ----------------------------------------------------------------- émissions
def send_ability(session, msg_cmd: str, msg_body, *, tag: str = "EXTRA",
                 log: Callable[[str], None]) -> int:
    payload = dbs_ability_payload(msg_cmd, msg_body)
    t = session.send_dbs(TOPIC_CAST, payload, ids=[])
    log(f"DBS SEND {tag} {msg_cmd} msgType=42 t={t} body={payload['value']}")
    return t


def send_cast_sync(session, *, log: Callable[[str], None]) -> int:
    return send_ability(session, "pc_devicetype_supportodmf", cast_sync_payload(),
                        tag="SYNC", log=log)


def send_first_rank(session, key: str, msg: dict, *, tag: str,
                    log: Callable[[str], None]) -> int:
    if key not in CAST_DISPATCH:
        raise CastConfigError(f"clé databus hors table CastDispatchMessage : {key}")
    payload = {"key": key, "value": json.dumps(msg, separators=(",", ":"))}
    t = session.send_dbs(TOPIC_CAST, payload, ids=[])
    log(f"DBS SEND {tag} key={key} dispatch={CAST_DISPATCH[key]} msgType=42 t={t} "
        f"body={payload['value']}")
    return t


def send_pc_control(session, *, log: Callable[[str], None]) -> int:
    return send_first_rank(session, "pc_control", cast_message("pc_control"),
                           tag="PCCTL", log=log)


def send_mirage_start(session, component: Optional[str] = None, *,
                      log: Callable[[str], None]) -> int:
    component = component if component is not None else mirage_component()
    return send_first_rank(session, "mirage_start",
                           cast_message("mirage_start", {"component": component}),
                           tag="MIRAGE", log=log)


def send_mirage_stop(session, display_id: Optional[int] = None, *,
                     log: Callable[[str], None]) -> int:
    if display_id is None:
        display_id = int(os.environ.get("CAST_MIRAGE_DISPLAY_ID", "-1"))
    return send_first_rank(session, "mirage_stop",
                           cast_message("mirage_stop", msg_value=int(display_id)),
                           tag="MIRAGE", log=log)


def send_process_conflict(session, component: str = "", *,
                          log: Callable[[str], None]) -> int:
    body = dict(cast_sync_payload())
    body["castComponent"] = component
    return send_ability(session, "process_cast_conflict", body, tag="CONFLICT",
                        log=log)


def send_cast(session, local_ip: str, identity_path: str, *,
              log: Callable[[str], None]) -> int:
    payload = dbs_cast_payload(local_ip, identity_path)
    text = json.dumps(payload, separators=(",", ":"))
    raw_mts = os.environ.get("CAST_MT", "42")
    try:
        mts = [int(x) for x in raw_mts.split(",") if x.strip()]
    except ValueError:
        raise CastConfigError(f"CAST_MT={raw_mts!r} : entiers attendus") from None
    last = 0
    for mt in mts:
        ids = [] if mt == 42 else [session.peer_id]
        last = session.send_dbs(TOPIC_CAST, payload, ids=ids, raw=mt)
        log(f"CAST SEND rsp_odmf_key msgType={mt} t={last} ({len(payload['value'])}B "
            f"value) -> {session.peer_id}")
    return last


# ---------------------------------------------------------- messages entrants
def _parse_val(value):
    if isinstance(value, str):
        stripped = value.strip()
        if stripped[:1] in ("{", "["):
            try:
                return json.loads(stripped)
            except ValueError:
                return value
    return value


# ------------------------------------------------------- input tél→PC (B15)
def _as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no", "off")
    return bool(value)


def _parse_cursor_position(body) -> Optional[dict]:
    """`synergy_pc_update_cursor_position` : `{x, y}`, `[x, y]` ou `"x,y"`."""
    if isinstance(body, dict):
        x = body.get("x", body.get("X", body.get("posX")))
        y = body.get("y", body.get("Y", body.get("posY")))
        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
            return {"x": int(x), "y": int(y)}
        return None
    if isinstance(body, (list, tuple)) and len(body) == 2:
        if all(isinstance(v, (int, float)) for v in body):
            return {"x": int(body[0]), "y": int(body[1])}
        return None
    if isinstance(body, str):
        parts = body.replace(",", " ").split()
        if len(parts) == 2 and all(p.lstrip("-").isdigit() for p in parts):
            return {"x": int(parts[0]), "y": int(parts[1])}
    return None


def parse_input_service(cmd: str, body) -> dict:
    """Message `input_service` du téléphone → événement remonté au socle.

    Commandes connues (le téléphone pilote le PC) : `enable_key_event`,
    `synergy_pc_update_cursor_position`, `synergy_pc_input_mode_stop` ; les
    autres `msg_cmd` sont remontés tels quels.
    """
    cmd = (cmd or "").strip()
    event: dict = {"msg_cmd": cmd}
    if cmd == "enable_key_event":
        raw = body
        if isinstance(body, dict):
            raw = body.get("enable", body.get("enabled", body.get("value", True)))
        event["enabled"] = _as_bool(raw)
        return event
    if cmd == "synergy_pc_input_mode_stop":
        event["enabled"] = False
        return event
    if cmd == "synergy_pc_update_cursor_position":
        position = _parse_cursor_position(body)
        if position is not None:
            event.update(position)
        else:
            event["position"] = body
        return event
    event["msg_body"] = body
    return event


def handle_phone_message(session, topic: str, key, value, *,
                         log: Callable[[str], None],
                         on_input: Optional[Callable[[dict], None]] = None) -> Optional[str]:
    """Traite un message databus entrant du téléphone.

    Rend `"cast"` quand le message déclenche la séquence cast
    (`phone_start_mirror`), sinon `None`. Les réponses exigées par le téléphone
    (`screen_record_authorize` → `{allow_value: 0}`) partent ici. `input_service`
    est parsé et remonté via le hook `on_input` (aucune souris pilotée ici).
    """
    state: CastState = session.cast
    if topic == TOPIC_MAC:
        if key == "phone_start_mirror":
            state.phone["phone_start_mirror"] = _parse_val(value)
            log("CAST RECV phone_start_mirror (Oplus_MacConnect) -> cast")
            return "cast"
        return None
    if topic != TOPIC_CAST:
        return None
    val = _parse_val(value)
    if not isinstance(val, dict):
        log(f"CAST RECV {key!r} illisible : {str(value)[:120]!r}")
        return None
    cmd = val.get("msg_cmd") or ""
    body = _parse_val(val.get("msg_body"))
    if key == "input_service":
        event = parse_input_service(cmd, body)
        state.phone["input"] = event
        if "enabled" in event:
            state.phone["input_enabled"] = bool(event["enabled"])
        shown = (json.dumps(body, separators=(",", ":"))
                 if isinstance(body, (dict, list)) else body)
        log(f"CAST RECV input_service msg_cmd={cmd!r} body={shown}")
        if on_input is not None:
            try:
                on_input(event)
            except Exception as exc:                          # noqa: BLE001
                log(f"input_service : hook en échec : {exc!r}")
        return None
    if key == "pc_control":
        state.phone["accept_pc_control"] = cmd == "accept_pc_control"
        state.phone["accept_pc_control_value"] = val.get("msg_body")
        log(f"CAST RECV pc_control msg_cmd={cmd!r} "
            f"accept={state.phone['accept_pc_control']} "
            f"body={val.get('msg_body')!r}")
        return None
    if key != "cast_ability_sync":
        log(f"CAST RECV clé {key!r} (hors cast_ability_sync) msg_cmd={cmd!r}")
        return None
    log(f"CAST RECV {cmd} body="
        f"{json.dumps(body, separators=(',', ':')) if isinstance(body, (dict, list)) else body}")
    if cmd == "phone_supportodmf_screenresolution":
        if isinstance(body, dict):
            state.phone.update(body)
        state.phone["has_conflict"] = bool(state.phone.get("has_conflict"))
        log(f"CAST PHONE has_conflict={state.phone['has_conflict']} "
            f"confirm_component={state.phone.get('confirm_component')!r} "
            f"phone_support_odmf={state.phone.get('phone_support_odmf')} "
            f"quality={state.phone.get('cast_scene_quality')} "
            f"notify_key={state.phone.get('notify_key')!r}")
        state.events["resolution"].set()
        return None
    if cmd == "continue_conflict_cast":
        state.phone["continue_component"] = (
            body.get("component") if isinstance(body, dict) else None)
        state.phone["continue_at"] = time.time()
        log(f"CAST RECV continue_conflict_cast "
            f"component={state.phone['continue_component']!r} "
            f"-> cast autorisé par le téléphone")
        state.events["continue"].set()
        return None
    if cmd in ("not_in_whitelist", "stop_mirage_cast", "close_all_window"):
        state.phone[cmd] = body
        log(f"CAST RECV {cmd} : le téléphone ferme la fenêtre ({body!r})")
        return None
    if cmd == "quality_tier_change":
        state.phone["cast_scene_quality"] = (
            (body or {}).get("cast_scene_quality") if isinstance(body, dict) else None)
        return None
    if cmd == "screen_record_authorize":
        state.phone["allow_value"] = (
            (body or {}).get("allow_value") if isinstance(body, dict) else None)
        log(f"CAST RECV screen_record_authorize allow_value={state.phone['allow_value']}")
        if not state.record_authorized_reply:
            try:
                send_ability(session, "screen_record_authorize", {"allow_value": 0},
                             tag="AUTHZ", log=log)
            except OSError as exc:
                log(f"screen_record_authorize réponse échouée : {exc!r}")
                return None
            state.record_authorized_reply = True
            log("CAST SEND screen_record_authorize allow_value=0 (réponse)")
        else:
            log("screen_record_authorize déjà répondu (garde anti-boucle)")
        return None
    if cmd in ("pc_audio_output", "phone_audio_output", "both_audio_output"):
        path = {"pc_audio_output": 0, "phone_audio_output": 1,
                "both_audio_output": 2}[cmd]
        state.phone["audio_output"] = path
        state.phone["is_remote_audio"] = path != 1
        log(f"CAST RECV {cmd} : audio_output_path={path} "
            f"is_remote_audio={int(path != 1)} (bascule confirmée)")
        return None
    if cmd == "pc_vdc_audio_event":
        state.phone["vdc_audio"] = body
        log(f"CAST RECV pc_vdc_audio_event {body!r}")
        return None
    if cmd == "phone_start_mirror":
        return "cast"
    return None


# --------------------------------------------------------------- séquence
async def _wait_event(event: asyncio.Event, timeout: float) -> bool:
    try:
        await asyncio.wait_for(event.wait(), timeout)
        return True
    except asyncio.TimeoutError:
        return False


async def conflict_gate(session, *, log: Callable[[str], None]) -> bool:
    state: CastState = session.cast
    if not state.phone.get("has_conflict"):
        log(f"CONFLICT has_conflict=false : cast direct "
            f"(audio_output_path={audio_output_path()} {audio_output_name()})")
        return True
    component = state.phone.get("confirm_component") or mirage_component()
    state.events["continue"].clear()
    log(f"CONFLICT has_conflict=true : envoi process_cast_conflict "
        f"component={component!r}, attente de continue_conflict_cast")
    send_process_conflict(session, component, log=log)
    wait = float(os.environ.get("CAST_CONFLICT_WAIT", "30"))
    if not await _wait_event(state.events["continue"], wait):
        log(f"CONFLICT has_conflict=true et pas de continue_conflict_cast en "
            f"{wait:.0f}s : rsp_odmf_key NON publié (le téléphone refuserait)")
        state.last_error = "has_conflict sans continue_conflict_cast"
        return False
    log("CONFLICT continue_conflict_cast reçu : cast autorisé")
    return True


async def cast_sequence(session, *, local_ip: str, identity_path: str,
                        log: Callable[[str], None], why: str = "session") -> bool:
    """Publication du PC sur `Oplus_Cast`, dans l'ordre du client officiel.

    `pc_devicetype_supportodmf` -> (`process_cast_conflict` si `has_conflict`) ->
    extras -> `rsp_odmf_key` -> `pc_control` / `mirage_start` -> extras (post).
    """
    state: CastState = session.cast
    state.last_error = None
    state.cast_sent = False
    state.record_authorized_reply = False
    step = float(os.environ.get("CAST_STEP_DELAY", "0.2"))
    delay = float(os.environ.get("CAST_SEQ_DELAY", "0.3"))
    try:
        if delay > 0:
            await asyncio.sleep(delay)
        await wait_identity(identity_path, log=log)
        params = cast_params(local_ip, identity_path)
        log(f"CAST CONFIG port={params['port']} "
            f"component_name={params['component_name']!r} "
            f"audio_output_path={audio_output_path()} ({audio_output_name()}) "
            f"odmf_auth_info={params['odmf_auth_info'][:48]}…")
        if os.environ.get("CAST_SYNC", "1") != "0":
            state.events["resolution"].clear()
            send_cast_sync(session, log=log)
            if step > 0:
                await asyncio.sleep(step)
            probe = float(os.environ.get("CAST_CONFLICT_PROBE", "3"))
            if not await _wait_event(state.events["resolution"], probe):
                log("has_conflict inconnu (pas de réponse du téléphone) : cast direct")
            elif not await conflict_gate(session, log=log):
                return False
        elif not await conflict_gate(session, log=log):
            return False
        if os.environ.get("CAST_EXTRA", "1") != "0":
            for cmd, body in dbs_extra_msgs():
                send_ability(session, cmd, body, tag="PRE", log=log)
                if step > 0:
                    await asyncio.sleep(step)
        send_cast(session, local_ip, identity_path, log=log)
        state.cast_sent = True
        if step > 0:
            await asyncio.sleep(step)
        if os.environ.get("CAST_PC_CONTROL", "1") != "0":
            send_pc_control(session, log=log)
            if step > 0:
                await asyncio.sleep(step)
        if mirage_component() and os.environ.get("CAST_MIRAGE_KEYS", "1") != "0":
            send_mirage_start(session, log=log)
            if step > 0:
                await asyncio.sleep(step)
        if (os.environ.get("CAST_EXTRA", "1") != "0"
                and os.environ.get("CAST_EXTRA_POST", "1") != "0"):
            post_delay = float(os.environ.get("CAST_EXTRA_POST_DELAY", "1.5"))
            reps = int(os.environ.get("CAST_EXTRA_REPEAT", "1"))
            for i in range(reps):
                await asyncio.sleep(post_delay)
                for cmd, body in dbs_extra_msgs():
                    send_ability(session, cmd, body, tag=f"POST{i + 1}/{reps}",
                                 log=log)
                    if step > 0:
                        await asyncio.sleep(step)
        log(f"CAST ENVOYE ({why}) : rsp_odmf_key"
            f"{' + pc_control' if os.environ.get('CAST_PC_CONTROL', '1') != '0' else ''}"
            f"{' + mirage_start' if mirage_component() else ''}"
            f" audio_output_path={audio_output_path()} ({audio_output_name()})")
        return True
    except CastConfigError as exc:
        state.last_error = str(exc)
        log(f"CAST ABANDONNE ({why}) : {exc}")
        return False
    except OSError as exc:
        state.last_error = repr(exc)
        log(f"CAST ABANDONNE ({why}) : canal TL perdu ({exc!r})")
        return False
