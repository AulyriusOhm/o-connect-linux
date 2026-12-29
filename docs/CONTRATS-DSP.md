# CONTRATS-DSP — dsp-service Linux, shim neon-bridge, harnais

Décision d'architecture du 2026-12-17. Complète `docs/ARCHITECTURE.md` (portage 1:1) :
`daemon/devicespace.exe` (+ `datatrans.dll`) et `neon-bridge/index.node` sont
remplacés par deux composants Linux dont les contrats sont figés ici.

## 1. Transports locaux (figés)

Tous les services sont des **serveurs Unix** (pas de TCP local), en JSON par ligne
ou HTTP/1.1-json. Les chemins sont configurables par variables d'environnement
(valeurs par défaut ci-dessous, alignées sur `src/cast-service/config.py`).

| Service | Requête/réponse (HTTP sur socket Unix) | Flux d'événements (socket Unix) |
|---|---|---|
| cast-service (existe) | `/tmp/oplus-cast-ipc` (`CAST_IPC_SOCKET`) | `/tmp/oplus-cast-event` (`CAST_EVENT_SOCKET`) — **servi par cast-service** |
| dsp-service (nouveau) | `/tmp/oplus-dsp-ipc` (`DSP_IPC_SOCKET`) | `/tmp/oplus-dsp-event` (`DSP_EVENT_SOCKET`) — **servi par dsp-service** |
| ex / rc (hors périmètre) | `/tmp/oplus-ex-ipc`, `/tmp/dsprc-ipc` | — |

**Événements** : chaque ligne est `{"event": "<nom>", "msg": "<JSON en chaîne>"}`
(double encodage officiel, NATIFS-CONTRATS §2.3). Le consommateur JS
(`neon-bridge`, voir §3) est **client** de ces sockets.

**HTTP** (identique à `src/cast-service/ipc/http_server.py`) :
- `GET /nom?scope=1&params=<base64(JSON)>` (ou `scope=9`, `scope=2`), ou `POST /nom`
  avec corps JSON.
- Réponse JSON `{"status": 200, "data": <libre>, "msg": ""}` ; erreur : `status`
  ≠ 200 et `msg` lisible.

## 2. dsp-service (`src/dsp-service/`)

### 2.1 Endpoints HTTP (tous ceux de `dspipc`, NATIFS-CONTRATS §2.2)

`/init`, `/ping`, `/get_local_device`, `/get_remote_device`, `/register_app`,
`/create_publisher`, `/create_subscribe`, `/publish_message`,
`/publish_message_to_device`, `/get_channel_local_ip_with_device_id`,
`/get_feature_enable`, `/update_device_status`, `/cancel_all_connection`,
`/reject_connection`, `/start_child_process`, `/kill_child_process`,
`/notify_process_restart`, `/ui_process_exit`, `/set_log_mode`, `/set_file_path`,
`/auto_upload_log_feedback`, `/statistics_setting`, `/statistics_record`,
`/file_transfer_status`, `/set_websocket_status`, `/cleanup_committed_backup`,
`/prepare_app_update`, `/commit_app_update`.

Corps (NATIFS-CONTRATS §2.2) :
- `/init` `{user_path}`
- `/create_publisher` `{app_id, topic_name, topic_tag:0}`
- `/create_subscribe` `{app_id, topic_name, topic_tag:0}`
- `/publish_message` `{app_id, topic_tag:0, topic_name, msg}` — `msg` est une
  **chaîne JSON** (`JSON.stringify({key, value})` côté JS).
- `/publish_message_to_device` idem + `device_ids:[…]`
- `/get_local_device` / `/get_remote_device` : `data` = objet(s) device
  (voir §2.3)
- `/get_channel_local_ip_with_device_id` `{deviceId}` → `data` = IP locale
- `/start_child_process` `{name, path, args:[], require_elevation}` → `data` = pid
- `/kill_child_process` `{pid}`

Les endpoints sans effet sur Linux répondent `{status:200, data:{}, msg:""}`
journalisés (jamais d'exception non gérée).

### 2.2 Événements émis sur `/tmp/oplus-dsp-event`

Vocabulaire officiel (§2.3) : `databus_callback`, `child_process_callback`,
`onAgentFound`, `onAgentLost`, `onPeerDeviceInfoChanged`, `onNetworkChange`,
`account_status`, `bind_service`, `ptc_exit`, `onLogBroadcast`.

- `databus_callback` : publication reçue sur un topic souscrit. `msg` doit
  porter ce que le JS officiel attend (dériver de `official/asar/background.js`
  `subscribe(BRIDGE_EVENT.DATABUS_CALLBACK)` et de `oconnect-linux` legacy).
- `onAgentFound`/`onAgentLost` : `msg` = objet device (§2.3).
- `child_process_callback` : `{event:"OnChildProcessExit", data:{status, pid}}`
  (format officiel spécial, non double-encodé, §2.3).

### 2.3 Objet device (local et distant)

Champs dérivés de `docs/OFFICIEL-TELEPHONE.md` / legacy `device.py` :
`deviceId`, `deviceName`, `deviceType`, `ip` (ou `deviceIp`), `isSameAccount`,
`abilityInfo` (`{Resolution, PhoneModel, …}`), `online`/`connected`.
Le service utilise le nom d’hôte Linux au démarrage. `DSP_DEVICE_NAME` est prioritaire sur `OCONNECT_DEVICE_NAME`, puis sur le nom d’hôte.

### 2.4 Interface entre le socle (`ipc/`, `databus.py`, `device.py`) et le moteur (`engine/`)

Le socle (`dsp-ipc`) ne connaît **aucun** protocole téléphone. Le moteur
(`dsp-proto`) implémente exactement ceci dans `src/dsp-service/engine/__init__.py` :

```python
class DspEngine:
    def __init__(self, *,
                 device_id: str, device_name: str, device_type: int,
                 local_ip: str,
                 identity_path: str,              # /tmp/oplus-cast-identity.json (clé publique ODMF)
                 log: Callable[[str], None],
                 on_event: Callable[[str, dict], None]) -> None: ...
        # on_event(event, body) : le socle relaie sur /tmp/oplus-dsp-event :
        #   ("databus", {"topic": str, "msg": str, "device_id": str})
        #   ("agent_found", {device...}) / ("agent_lost", {"deviceId": str})
        #   ("peer_info", {device...})

    async def start(self) -> None      # SDP/SCP : le PC s'annonce, accepte le téléphone
    async def stop(self) -> None
    async def publish(self, topic: str, payload: dict | str,
                      device_id: str | None = None) -> int: ...
        # publie sur le databus des téléphones connectés (via EPI/TL) ;
        # retourne le nombre de destinataires.
        # C'est ici que vit la séquence de cast (rsp_odmf_key, CAST_EXTRA,
        # screen_record_authorize allow_value=1) déclenchée par la publication
        # du topic déclencheur (voir legacy epi_tl.cast_sequence).
    def local_device(self) -> dict
    def remote_devices(self) -> list[dict]
```

- Le socle démarre le moteur dans son `start()` (ou sonde `engine.DspEngine`
  importable ; en test, un fake engine est acceptable).
- La source de vérité du protocole téléphone est le legacy
  `/home/user/Documents/perso/developpement/oconnect-linux/src/oconnect/protocol/`
  (`sdp_responder.py`, `scp_responder.py`, `epi_server.py`, `epi_tl.py`,
  `odmf_proto.py`) + `services/listeners.py` + docs
  `oconnect-linux/docs/{ODMF_CAST,SESSION-EXACTE,OFFICIEL-TELEPHONE,EPI}.md`.
- Correctifs de `docs/ETAT-CAST.md` (2026-11-13) **à appliquer** : sur
  `screen_record_authorize` reçu, répondre `{allow_value: 1}` (garde
  anti-boucle), `CAST_EXTRA` par défaut `resolution=…,screen_record_authorize=1`.
- L'identité ODMF du PC est publiée par cast-service dans
  `/tmp/oplus-cast-identity.json` (clé publique ECDH) — le moteur la lit pour
  remplir `odmf_auth_info` de `rsp_odmf_key`.

## 3. Shim neon-bridge Linux (`harness/shims/neon-bridge/index.js`)

Remplace `resources/neon-bridge/index.node` (N-API Rust, absent sous Linux).
Module **JS pur**, chargé par `harness-main.js` (même point d'interception que
le stub historique `harness/stubs/neon-bridge/index.js`, retiré du dépôt le 19/12).

- `subscribe(id, cb)` : ids `child_process_callback`, `databus_callback`,
  `account_status`, `bind_service`, `ptc_exit`, `onNetworkChange`,
  `onAgentFound`, `onAgentLost`, `onPeerDeviceInfoChanged`, `onLogBroadcast`
  → client Unix de `/tmp/oplus-dsp-event`.
- `subscribeCast(id, cb)` : `cast_callback` → client de `/tmp/oplus-cast-event`.
- `subscribeEx(id, cb)`, `subscribeRc(id, cb)`, `subscribeRcUi(id, cb)` :
  même principe sur `/tmp/oplus-ex-event`, `/tmp/dsprc-event`,
  `/tmp/dsprcui-event` (connexion tolérante : socket absent = pas de crash).
- Format d'un événement reçu : ligne JSON `{event, msg}` ; `cb` reçoit ce que le
  JS officiel attend (dériver de `official/asar/background.js` : le code fait
  `JSON.parse(s)` puis `JSON.parse(_.msg)`).
- Reconnexion automatique + rejeu des abonnements.
- **Tout le reste de l'API** (82 méthodes, NATIFS-CONTRATS §5) : Proxy de repli
  qui journalise `BRIDGE_ACCESS <nom>` et renvoie une valeur inoffensive ; les
  méthodes réellement appelées au démarrage/UI sont implémentées en JS
  (info système, volume/mute via `pactl` si dispo, notifications no-op,
  registre → fichier JSON, etc.). Aucun appel ne doit lever.

## 4. Harnais (`harness/`)

- `official/asar` (16.0.33) est extrait de l'installation Wine locale
  (`/home/user/.wine/drive_c/Program Files/O+Connect/resources/app.asar`) —
  il est **gitignoré** et peut être un lien symbolique dans un worktree.
- `reset.sh` : copie `official/asar`, l'`index.node` de Wine (pour trace), les
  `assets`, patchs, `phoneCast.exe` = script qui lance **cast-service**
  (`python3 -m main 1 0` dans `src/cast-service`), et `neon-bridge` = shim JS (§3).
- `harness-main.js` : spawne **dsp-service** (`python3 -m main` dans
  `src/dsp-service`) au démarrage au lieu de `dsp-stub.js` si présent, et charge
  le shim neon-bridge (§3) pour `require(*.node)`.
- `patches/patches.js` : ré-dérivés pour `background.js` 16.0.33 (branches Linux
  de `getAppExePath`, `getDspUrl/getRcUrl/getCastUrl/getEXUrl`, chemins
  `phoneCast`), vérifiés par `apply.js` / `verify.js`.

## 5. Accès à l'émulateur ColorOS (cobaye téléphone, hors dépôt)

- VM QEMU tebox : `/home/user/Documents/perso/developpement/oconnect_emulator/tebox`
  (`scripts/boot-qemu.sh`, instance `/home/user/oc_vm`).
- Console root invité : `python3 tebox/scripts/qemu-console.py '<cmd>' --socket /home/user/oc_vm/debug.sock`.
- L'invité joint le host par `10.0.2.2` (slirp) ; le host joint l'invité par
  `hostfwd` (ou QMP `hostfwd_add`). O+ Connect est installé et son privacy
  validé ; entrée UI : `am start -a com.oplus.linker.action.SHOW_DEVICE_DISCOVERY`.
- Vue live : http://127.0.0.1:9006/ (`tools/live_view.py`), upload `/home/user/oc_vm`.
