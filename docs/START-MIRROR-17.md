# START-MIRROR-17 — comment le PC déclenche le miroir sur un téléphone 17.x

Tâche T32 (reverse statique + correctif, sans téléphone branché). Sources :

| Source | Chemin | Usage |
|---|---|---|
| Plugin PC-connection 17.x (OPSynergy) | `/tmp/plugin_opsyn/opsynergy_plugin_pcconnection-oppo-pall-export-aall-plugin-release.apk` (3 dex) + décompilation `/tmp/pcconn_jadx/sources/**` | chaîne exacte canal B / WebSocket / scènes `wisecast` |
| Déassembly dex du plugin | `/home/user/Android/Sdk/build-tools/36.0.0/dexdump -d classes2.dex` | offsets de méthode cités ci-dessous (colonne `[offset]`) |
| Cartographie 17.20.11 | `docs/livrables-2026-12-18/phone17_features.md` (§1.1, §2.3) | classes/offsets `pc.cast.*` du tél 17.20.11, table `CastDispatchMessage` |
| Analyse main 17.x (`p054pc`) + HeyCast | `docs/CAST-GATE.md` (§0, §1.7, §3.3) | chaîne `rsp_odmf_key` → `startCast` / `startMirrorWithLockCheck` |
| Run réel 2026-12-18 (tél CPH2791 17.20.11) | `docs/livrables-2026-12-18/matrice_1to1.md` (§1 ligne 5, §2, §4.3) | messages réellement échangés PC↔tél |
| PC Windows 16.0.33 | `official/asar/background.js`, `official/asar/js/*.js` (grep) | ce que l'UI/main émet réellement |

> Note : les dossiers `/tmp/plugin_opsyn`, `/tmp/pcconn_jadx`, `/tmp/t32_jadx` sont
> éphémères ; les preuves (classe, méthode, offset dex, ligne jadx) sont recopiées ici.

---

## 1. Verdict

Il y a **deux piles cast distinctes** dans OPSynergy 17.20.11, et le PC ne les déclenche
pas par le même message :

1. **Pile « main » `pc.cast.scene` (legacy 17.x, active sur le tél réel 2026-12-18)** —
   déclenchée **par le databus `Oplus_Cast`** : clé de premier rang `cast_ability_sync`
   (dispatch 50), `CastMessage.msg_cmd = "rsp_odmf_key"`, `msg_body` = JSON `CastParams`
   (`port=7236`, `client_id`, `odmf_auth_info`, `server_ip`, `component_name`, `notifyKey`,
   `privacyProtect`) **en chaîne**. Le tél passe par
   `pc.cast.dbs.CastDbsReceiver.onReceive` (dex 17.20.11 `0x2607bc`) →
   `pc.cast.scene.CastSceneManager` → `handleOdmfKeyReceived` →
   `pc.cast.scene.CastSceneImpl.startCast` (`0x26fd2c`) /
   `startMirrorWithLockCheck` (`0x27028c`) → HeyCast/ODMF (le tél ouvre **2 sockets TCP
   vers `PC:7236`** et pousse le flux WebRTC H265). C'est **le seul chemin qui a
   réellement démarré le miroir** dans le run du 2026-12-18, et il ne dépend **pas**
   d'un WebSocket côté tél.
2. **Pile plugin `pcconnection` 17.x (`wisecast`, canal B WebSocket)** — le plugin
   contient sa propre chaîne : `PCSynergyReceive` → `CastSceneManager` →
   `wisecast.CastSceneImpl.startCast` → `HeycastSdkWrapper.startMirror` →
   `com.oplus.cast` (HeyCast). Mais **le téléphone est client WebSocket** :
   il n'ouvre `wss://<IP PC>:<port>` que sur un événement local (OAF near-connect,
   tâche `TaskType`/ONet P2P, QR), et **le message `SynergyCmd start_mirror` n'est
   qu'un `restartCast()` après un `startCast()` déjà déclenché par `rspksc`**.
   Dans le run réel, le tél n'a **jamais** ouvert ce WS 8080 (log dsp
   `start_mirror non envoyé : aucun téléphone connecté sur le canal B (wss)`).

Côté **Windows 16.0.33**, le JS n'émet aucun message cast vers le tél : il appelle
seulement le service local `phoneCast.exe` (`GET /start_mirror?...`), et c'est le
binaire natif `cast-service` (+ le socle databus `dsp-service`) qui parle au tél.
Sous Linux, l'équivalent est `cast-service` (route `/start_mirror` → fichier trigger)
puis `dsp-service` (`engine/__init__.py` + `engine/cast.py` + `wss synergy.py`).

**Correctif T32 appliqué** : sur `/start_mirror` (trigger cast-service), `dsp-service`
émet désormais la séquence databus `Oplus_Cast` (`pc_devicetype_supportodmf` → extras
`resolution=12722772` + `screen_record_authorize=1` → `rsp_odmf_key` → `pc_control`)
sur les sessions TL **même sans client WebSocket canal B** (switch
`DSP_PC_START_MIRROR`, défaut `1`), tout en conservant l'envoi `SynergyCmd start_mirror`
sur le canal B s'il y a un client WS et le déclencheur 14.x WFD (`info start_mirror`).
La garde `record_authorized_reply` est réinitialisée à chaque tentative de
`cast_sequence` pour qu'une relance PC reçoive bien sa réponse `{allow_value: 1}`.

---

## 2. Pile A — plugin 17.x `wisecast` / canal B `SynergyCmd`

### 2.1 Transport : le téléphone est client WebSocket

- URL : `PCSynergyDevice.getWebSocketUrl()` =
  `"wss://" + mIp + ":" + mPort` (**pas de chemin**) —
  jadx `bus/PCSynergyDevice.java:86-91`, dex `0x371418`.
- Client : `WebSocketConnectManager.buildWebClientForComputer(Context)`
  (`0x36f388`) : OkHttp TLSv1.2, **trust anchor = asset `server.cer` du plugin**
  (`assets/server.cer` extrait : sujet/émetteur `CN=192.168.137.1`, O=oppo,
  2020-07-29 → 2030-07-27), hostnameVerifier spécial `192.168.137.1` sinon
  vérification standard ; timeout connect 3 s, ping 5 s.
- Ports : `DEFAULT_SYNERGY_PORT_FOR_PC = "8080"` (`util/Config.java:133`) ;
  `mPortList = [8080, 39888, 8080, 49888, 59888]`
  (`WebSocketConnectManager.java:179`) ; `setWebSocketPortList(port)` (dex
  `0x36ff64`) remplace la liste par 5×`port` ; `createWebsocketsForCast` lit
  `Bundle.getString("WebSocketPort")`.
- Fichier de requête : `WebSocketConnectManager.buildRequest(url)` (`0x36f7a0`),
  `SynergyConnection.connect()` (`0x376450`), `newWebSocket`.
- **Conséquence** : un PC Linux avec un certificat auto-signé `/tmp/synergy_cert.pem`
  ne peut pas satisfaire ce TLS sur un tél stock (il faudrait la clé privée associée
  à `server.cer`, ou un plugin patché). De plus, le PC doit être joignable sur le port
  et l'IP que le tél a mémorisés dans ONet.

### 2.2 Ce qui fait ouvrir le WebSocket au téléphone (3 entrées)

`WebSocketScene` (`bus/websocket/WebSocketScene.java`) :

| Entrée | Bundle / source | Preuve |
|---|---|---|
| `createWebsocketsForCast(Bundle)` | `RemoteDvd` (device id), `WebSocketPort` optionnel ; récupère `ConnectionManager.getP2PConnectInfo(id).b()` = IP PC, `getP2PConnectedOnetDevice(id, 3)` (type 6 = `SYNERGY_PC`), `getBTConnectInfo(id)` ; construit `Synergy{Mac,ServerIp,DeviceName,DeviceId,DeviceType,SYNERGY_PC,ServerPort}` puis `connectWebSocket(...)` | dex `0x375580` ; jadx `WebSocketScene.java:174-180` (corps en mode simple `WebSocketScene_simple.java:197-290`) |
| `createWebsocketsForOafNear(Bundle)` | clés `OAFBackGroundScanRemoteIP`, `OAFBackGroundScanRemoteMAC`, `OAFBackGroundScanDeviceID`, `OAFBackGroundScanDeviceType` (6=PC), `OAFBackGroundScanKSCDeviceName`, `OAFBackGroundScanKSCAliases` ; port 8080 | dex `0x3757b0` ; jadx `WebSocketScene.java:182-210` |
| `createWebsocketsForQr(qrResult, onetDevice)` | JSON `Synergy` du QR, `mServerPort` par défaut 8080 | dex `0x3758dc` ; jadx `WebSocketScene.java:211-235` |

Qui appelle `createWebsocketsForCast` : `WiseConnectScene.startCastConnect(Bundle)`
(dex `0x3e63cc`, jadx `WiseConnectScene.java:198-223`) exige
`P2PStatus == CONNECTED` + `RemoteDvd`, appelle `saveCastAppInfo(bundle)`
(`CastPort`, `SourcePkgName`, `RelayStatus`, `RemoteDvd`) puis
`createWebsocketsForCast`. `executeTask(Bundle)` (`0x3e6040`) traite
`TaskType = "NO_SENSE_CAST"` (`TASK_TYPE_MIRROR_CAST_START`, ligne 58) via
`CastMirrorManager.checkCastMirror` + `checkWifiAndBTPermission` (`0x3e5d74`), et
`TaskType = "P2P_CONNECT_BY_START_MIRROR"` (`TASK_TYPE_MIRROR_CAST_P2P_SUCCESS`)
→ `startCastConnect` (lignes 254-255). Ces bundles arrivent par
`PcCastEngineService.onReceiveBundle` (`0x379d0c`) →
`ExternalCallParamsParser.parseEvent` (`0x38a038`, événements `1001` TaskType /
`1003` OAF near-connect / `1004` OAF manuel / `1002` QR) → `checkAndStartConnect`
(`0x3796a0`, dispatche scène 23) ou `checkAndNearConnect` (`0x379618`) →
`ConnectionManager.startNearConnect` → `createWebsocketsForOafNear`.

Autrement dit : sans **découverte ONet/OAF** côté PC (ou QR), le téléphone n'a
aucune raison d'ouvrir le WS. Le run réel PC↔tél via SCP/EPI/TL n'a jamais
déclenché cette découverte ONet → 0 client WS sur 8080.

### 2.3 Ce qui démarre réellement le cast dans cette pile

1. Le WS s'ouvre → `PCSynergyConnection.onOpen` (`0x370c18`, jadx
   `bus/PCSynergyConnection.java:290-318`) envoie `SynergyCmd{cmd_type:"reqksc"}`
   (`ligne 311`) et arme `mSendKscRunnable` à 2000 ms (`REQUEST_KSC_WAIT_TIME = 2000`)
   qui poste `EventMessage(10, RESPONSE_KSC_CODE="0"*32)` si rien n'arrive.
2. Réception `rspksc` : `PCSynergyReceive.handleSynergyCmd` (`0x37165c`, jadx
   `bus/PCSynergyReceive.java:215-219`) poste `EventMessage(10, cmd_body)`.
3. `PcCastEngineService.onReceiveMsg` (`0x379da4`, type 10) :
   `SceneDispatcher.dispatch(2, msg)`.
4. `CastSceneManager.execute(int, String, Object)` (`0x3df0e0`, jadx
   `wisecast/CastSceneManager.java:546-555`) cas **2 (`SCENE_TYPE_RSP_KSC`)** :
   `WebSocketScene.updateKscAndBuildInfo(ksc)` →
   `ConnectionManager.startLogicConnect(onetDevice)` → **`getCastScene().startCast()`**.
5. `wisecast.CastSceneImpl.startCast()` (`0x3dde20`, jadx
   `wisecast/CastSceneImpl.java:747-800`) construit `CastDevice{deviceName,
   deviceType=SYNERGY_PC, uid=deviceId, deviceIp=localP2PIp}`, appelle
   `HeycastSdkWrapper.startMirror(castDevice, buildStartMirrorExtends(), StartMirrorCallBack)`
   → `HeyCastClientManager`/`com.oplus.cast` (`HeycastSdkWrapper.java:336-465`).
   `buildStartMirrorExtends` ajoute `CastPort` + `cast_app_package_name` si une
   mirage/app cast est en attente.
6. Autorisation capture : `StartMirrorCallBack.onScreenRecordAuthorize(int)`
   (dex `0x3db7ac`, jadx `CastSceneImpl.java:168-198`) :
   - `0` (allow) : envoie `SynergyInfo{info_type:"start_mirror"}` au PC
     (`PCSynergyConnection.sendSynergyInfo`) puis `sendAuthorizeResult(0)` et
     `dispatch(34)` ;
   - `1` (disallow) : `sendAuthorizeResult(1)` + `dispatch(35)` ;
   - `2` (dialog) : `sendAuthorizeResult(2)`.
   `sendAuthorizeResult` (`0x3ddb44`, jadx `CastSceneImpl.java:624-636`) publie sur
   le databus `Oplus_PcConnect` (pour `SYNERGY_PC`) un `DataBusMessage{key:
   Config.SCREEN_RECORD_AUTHORIZE="ScreenRecordAuthorize" (majuscules),
   value:"<int JSON>"}`.
7. **`SynergyCmd start_mirror` entrant** (`TYPE_CMD_START_MIRROR="start_mirror"`,
   `protocol/SynergyCmd.java:60`) : `PCSynergyReceive.handleSynergyCmd`
   (`PCSynergyReceive.java:303-308`) :
   `SceneDispatcher.dispatch(42, new Bundle(), null)` puis réponse immédiate
   `SynergyCmd{cmd_type:"start_mirror_result", cmd_body:1}`.
   `CastSceneManager.execute(int, Bundle, Object)` (`0x3df00c`, jadx
   `CastSceneManager.java:355-384`) cas **42 (`SCENE_TYPE_RE_CAST`)** →
   `CastSceneImpl.restartCast()` (`0x3ddad4`, jadx `CastSceneImpl.java:732-739`) qui
   n'agit que **si `mCurrentCastDevice != null`** (donc après un `startCast()` issu
   de `RSP_KSC` ou d'un cast précédent) et rappelle `HeycastSdkWrapper.startMirror(
   mCurrentCastDevice, new Bundle(), callback)`.
   ⇒ **`start_mirror` seul, sans session WS préalable + `rspksc`, ne démarre rien.**

### 2.4 Autres scènes cast du plugin (canal B / scènes)

| Scène / commande | Traitement plugin | Preuve |
|---|---|---|
| `TYPE_CMD_OPEN_MIRAGE_WINDOW` (`open_mirage_window`, body=pkg, `mValue`=port) / `OPEN_MIRAGE_WINDOW_BY_PHONE` | `PCSynergyReceive` construit bundle `{cast_app_package_name, CastPort}` → `dispatch(6)` (`SCENE_TYPE_START_MIRAGE`) → `CastSceneManager.execute(Bundle,6)` → `MirageScene.startMirageCast(params)` (qui lance `CastSceneImpl.startMirageCast` → HeyCast) | jadx `PCSynergyReceive.java:220-238` ; `SceneDispatchCode.java` (`START_MIRAGE=6`, `STOP_MIRAGE=7`, `RE_CAST=42`, `CLOSE_CAST=40`) ; `CastSceneManager.java:362-363` ; `MirageScene.java:532-539` |
| `TYPE_CMD_CLOSE_MIRAGE_WINDOW` (`close_mirage_window`, body=displayId) | `dispatch(7)` → `MirageScene.stopMirageCast(displayId)` | `PCSynergyReceive.java:246-251` ; `CastSceneManager.java:567-568` |
| scène `40` (`CLOSE_CAST`) | `CastSceneManager.execute(String,40)` → `MirageScene.unregisterMirageObserver()` + `CastSceneImpl.onAllCastStopped()` (envoie `synergy_disconnect`) ; déclenchée par broadcast local `pc_connect_close_cast` (`PcCastEngineService.mConnectReceiver`), pas par une commande canal B | `CastSceneManager.java:575-578` ; `PcCastEngineService.java:183-230` |
| scène `34/35` (`SCREEN_RECORD_SUCCESS/FAIL`) | post-actions / cleanup après autorisation ou refus | `CastSceneManager.java:577-...` ; `CastSceneImpl.java:168-198` |
| `SynergyCmd.TYPE_CMD_DISCONNECT` | cleanup connexion + état device | `PCSynergyReceive.java:205-214` |

---

## 3. Pile B — main OPSynergy 17.x `pc.cast.scene` via databus `Oplus_Cast` (chemin validé en réel)

Preuves croisées T22 (`phone17_features.md` §1.1/§2.3) et CAST-GATE (§0/§1.7/§3.3),
confirmées par les logs du run réel 2026-12-18 (`matrice_1to1.md` §2/§4.3) :

- **Réception tél** : `pc.cast.dbs.CastDbsReceiver.onReceive` (dex 17.20.11
  `0x2607bc`) traite le topic `Oplus_Cast` ; enveloppe
  `{"key":"<CastDispatchMessage>", "value":"<CastMessage JSON>"}` avec
  `CastMessage{msg_type,msg_cmd,msg_body,msg_value,client_id}`.
  `CastDispatchMessage.messageList` (`pc.cast.constants`) route 6 clés :
  `cast_ability_sync`→50, `pc_control`→60, `input_service`→61, `key_events`→23,
  `mirage_start`→6, `mirage_stop`→7. `CastSceneDispatcher.dispatch(value,
  CastMessage, null)` → `pc.cast.scene.CastSceneManager.execute(50, CastMessage, …)`.
- **Déclencheur du miroir** : `cast_ability_sync` + `msg_cmd = "rsp_odmf_key"`
  (`CastMessage` type 50) dont `msg_body` est le JSON **en chaîne** `CastParams` :
  `{port:7236, client_id:1, odmf_auth_info:"{id,public_key,timestamp,auth_version}",
  server_ip, component_name:"", notifyKey:"", privacyProtect:false}`.
  `CastSceneManager.handleOdmfKeyReceived` (CAST-GATE §1.7/§2.8 :
  `CastSceneManager.java:1031-1035` pour 17.7.30, mêmes gardes en 17.20.11) refuse
  si `port == -1` ou `odmf_auth_info == null`, sinon `setNearFieldAuthInfo` →
  `pc.cast.scene.CastSceneImpl.startCast` (dex 17.20.11 `0x26fd2c`) /
  `startMirrorWithLockCheck` (`0x27028c`) → `sendAuthorizeResult` (`0x26fa78`) →
  HeyCast/ODMF. Le tél ouvre alors **deux sockets TCP vers `PC:7236`** (bus vidéo +
  bus audio ; `OdmfAuthRequest/Response`, `PairRequest/Success`, `start_play`,
  offre WebRTC `recvonly` H265 — cf. `docs/CAST-GATE.md` §1.7 et
  `docs/ETAT-CAST.md`).
- **Scènes main `CastSceneDispatchCode`** (T22) : 6 `START_MIRAGE`, 40 `CLOSE_CAST`,
  42 `RE_CAST`, 47 `START_CAST` (ainsi que 50 `PC_CAST_PARAMETERS`, 60 `PC_CONTROL`,
  61 `INPUT_SERVICE`, 23 `KEY_EVENT`). Le miroir simple passe par
  `cast_ability_sync`/`rsp_odmf_key` (50) ; `mirage_start` (6) ne sert que les
  fenêtres app (`component_name` non vide). `screen_record_authorize` est aussi un
  `msg_cmd` de `cast_ability_sync` (le tél envoie `{allow_value: 0|2}` et le PC
  répond `{allow_value: 1}`).
- **Preuve du run réel 2026-12-18** (tél 17.20.11, `OPverionCode=170200011`,
  PC 192.168.42.71 ↔ tél 192.168.42.16) :
  - `10:47:06,371` PC → `Oplus_Cast` : `CAST CONFIG port=7236` +
    `pc_devicetype_supportodmf` (`CAST CONFIG` / `DBS SEND`) ;
  - `10:47:07,527` le tél ouvre 2 sockets ODMF vers `cast-service:7236`
    (`AUTH SUCCESS` ×2, `PAIRED`, `START_PLAY`) ;
  - `10:47:09,282` PC → `Oplus_Cast` : `rsp_odmf_key` (475 o.) + `pc_control` ;
  - 1re paire ODMF avortée uniquement sur **B6** (SDP PC avec ligne vide, corrigé
    T27) — pas un refus du tél ;
  - `10:48:32,930` tap tél « Activer Screencast » → `phone_start_mirror` sur
    `Oplus_MacConnect` → UI appelle `/start_mirror` (cible 1272x2772@60) et dsp
    relance `cast_sequence` → 2e paire ODMF `PAIRED` → `10:48:35,190` première
    trame H265 1272×2772 décodée → `onCastSuccess` ;
  - côté tél : `screen_record_authorize` (0/2) et `input_service` reçus sur
    `Oplus_Cast` dans la même session.
  - **aucun WebSocket canal B** n'a été ouvert par ce tél (aucun client WS 8080).
- **PC Windows 16.0.33** : `official/asar/background.js` appelle uniquement le service
  local via `GET /start_mirror?scope=1&params=<b64>}}` (`background.js@613048`,
  wrapper `Y(e)` `@611721`), et aucun fichier JS ne contient `mirage_start`,
  `cast_ability_sync`, `Oplus_Cast`, `rsp_odmf_key`, `OneSpacePcStartMirror` ; le
  seul `start_mirror` hors `phone_start_mirror` est cette URL IPC locale (0 dans
  `official/asar/js/*.js`). C'est donc le **binaire natif `phoneCast.exe`** (et le
  socle databus `dsp-service`) qui émet le message vers le tél. Sous Linux,
  `cast-service` + `dsp-service` remplacent ce binaire : `cast-service` traite
  `/start_mirror`, dépose le trigger `SYNERGY_TRIGGER_FILE`, et `dsp-service`
  exécute `cast_sequence` (`engine/cast.py`) sur la session TL + l'API canal B
  (`engine/synergy.py`).

---

## 4. Correctif T32 implémenté

### 4.1 Cause du blocage réel

`src/dsp-service/engine/__init__.py` `_synergy_trigger_loop` :

```python
sent = self.start_mirror_from_pc(params)   # SynergyCmd start_mirror sur WS canal B
if sent:                                    # ← seulement si un client WS est connecté
    self._trigger_cast_pc_start(params)     # cast_sequence Oplus_Cast (rsp_odmf_key)
```

Avec un tél 17.x qui n'ouvre pas le WS canal B, `sent == 0` :
- log `[wss] start_mirror non envoyé : aucun téléphone connecté sur le canal B (wss)` ;
- **aucun** `rsp_odmf_key` / `cast_sequence` n'est émis → le clic PC « Screencast »
  ne déclenche rien (le tél ne démarre le miroir que sur `phone_start_mirror` tapé
  à la main ou sur un nouveau `rsp_odmf_key`).

### 4.2 Changements

| Fichier | Changement |
|---|---|
| `src/dsp-service/engine/__init__.py` | `_synergy_trigger_loop` : sur trigger `/start_mirror`, envoie `SynergyCmd start_mirror` au canal B s'il y a un client WS (`start_mirror_from_pc`) **et** déclenche `cast_sequence` (`Oplus_Cast`, `rsp_odmf_key`) via `_trigger_cast_pc_start(params)` dès que `sent > 0` **ou** que le switch `DSP_PC_START_MIRROR` est actif (défaut `1` ; `0/false/off/no` désactivent le déclenchement databus sans client WS). `_trigger_cast_pc_start` filtre sur `params.deviceId`/`device_id`, journalise le nombre de sessions TL ciblées ou « aucune session TL appairée », et renvoie le compte. |
| `src/dsp-service/engine/cast.py` | `cast_sequence` réinitialise `cast_sent` et `record_authorized_reply` au début de chaque tentative : une relance PC (ou `phone_start_mirror`) reçoit sa propre réponse unique `{allow_value: 1}` à `screen_record_authorize` ; la garde anti-boucle reste par tentative (deux demandes consécutives dans la même séquence ⇒ une seule réponse). |
| `src/cast-service/synergy_trigger.py`, `src/cast-service/ipc/routes.py` | docstring/logs : le trigger déposé sur `/start_mirror` sert au canal B **et** au databus `Oplus_Cast` (`rsp_odmf_key`) ; comportement du fichier inchangé. |
| `src/dsp-service/engine/selftest.py` | +8 vérifications (voir §5) : faux tél 17.x connecté TL **sans** client WS → trigger `/start_mirror` → nouveau `rsp_odmf_key` + `CastParams` valides ; garde d'autorisation par tentative ; `DSP_PC_START_MIRROR=0` ⇒ aucun `rsp_odmf_key`. |

Séquence émise sur `/start_mirror` PC (session TL active, sans WS) :

```
pc_devicetype_supportodmf            (cast_ability_sync / code 50, CastSync)
resolution {resolution_value:12722772}   (cast_ability_sync)
screen_record_authorize {allow_value:1}  (cast_ability_sync, autorisation proactive)
rsp_odmf_key  CastMessage{msg_cmd:"rsp_odmf_key", msg_body:"<CastParams>"}
pc_control                               (clé premier rang, code 60)
[mirage_start si CAST_MIRAGE_COMPONENT]  (clé premier rang, code 6)
[extras post resolution + screen_record_authorize]
```

… puis le téléphone se connecte en ODMF à `cast-service:7236` (deux sockets), paire
AUTH/PAIR, offre WebRTC H265, première trame → `onCastSuccess` (T27/T32).

### 4.3 Ce qui est conservé

- **Canal B** : `SynergyCmd start_mirror` (et toutes les API `send_*`), handshake
  `reqksc`→`rspksc`, routage `start_mirror_result`/`file_transfer`/`key_events`/infos.
- **Déclencheur 14.x** : `SynergyInfo info_type=start_mirror` reçu sur le WS →
  `on_start_mirror` → `_launch_wfd_sink()` ; `emulator_trigger` (adb) côté
  cast-service inchangé.
- **Séquence cast** : ordre des messages, `CAST_EXTRA`, `conflict_gate`
  (`process_cast_conflict`/`continue_conflict_cast`), `pc_control`, `mirage_start`.

### 4.4 Variables d'environnement utiles

| Variable | Effet |
|---|---|
| `DSP_PC_START_MIRROR` | `0/false/off/no` : sur `/start_mirror`, ne déclenche le databus `Oplus_Cast` que si un client WS canal B a reçu `start_mirror` (ancien comportement) ; défaut `1` : déclenche aussi sans client WS. |
| `DSP_CAST_AUTOSTART` | `1/true/yes/on` : lance `cast_sequence` dès la première trame DBR de la session (ouvre le miroir à la connexion) ; défaut `0` : le miroir ne démarre que sur `phone_start_mirror` (tél) ou `/start_mirror` (PC). |
| `CAST_EXTRA` / `CAST_EXTRA_KEY` | extras `cast_ability_sync` (défaut `resolution=12722772,screen_record_authorize=1`). |
| `CAST_PORT`, `CAST_SERVER_IP`, `CAST_MIRAGE_COMPONENT` | `CastParams`/miroir (port 7236, IP serveur, `component_name`). |

---

## 5. Tests exécutés (sans adb, sans pile live)

| Suite | Résultat |
|---|---|
| `src/dsp-service/engine/selftest.py` | **167/167 OK** (159 + 8 nouvelles : faux tél 17.x sans WS → `/start_mirror` → `rsp_odmf_key` `Oplus_Cast` avec `CastParams{port:7236, server_ip:127.0.0.1, component_name:"", odmf_auth_info}` + `pc_devicetype_supportodmf`/`screen_record_authorize`/`pc_control` ; aucun envoi WS ; garde auth par tentative ; `DSP_PC_START_MIRROR=0` → pas de `rsp_odmf_key`). Les tests existants canal B (`reqksc`→`rspksc`, `start_mirror_result`, `file_transfer`, `key_events`, infos, trigger avec client WS) restent verts. |
| `src/dsp-service/selftest.py` | 117/117 OK |
| `src/cast-service/ipc/selftest.py` | 52/52 OK |
| `src/cast-service/odmf/selftest.py` | 77/77 OK |
| `src/cast-service/selftest_e2e.py` | 47/47 OK |
| `src/dsp-service/selftest_filetransfer.py` | 53/53 OK |
| `src/cast-service/selftest_emulator_trigger.py` | 32/32 OK |

---

## 6. Ce qui restera à valider avec le téléphone rebranché

1. **Clic PC « Screencast » sans toucher au tél** : appeler `/start_mirror` sur
   `/tmp/oplus-cast-ipc` → logs dsp : `trigger /start_mirror reçu de cast-service`,
   `CAST SEND rsp_odmf_key`, puis `cast-service.log` : deux connexions ODMF
   `192.168.42.16:* -> 7236`, `AUTH SUCCESS`, `PAIRED`, `première trame décodée`.
   Logcat tél attendu (si accessible) : réception `rsp_odmf_key` → `startCast` /
   `startMirrorWithLockCheck` ; un dialogue système de consentement capture
   (MediaProjection) peut s'afficher sur le tél — l'autoriser une fois.
2. **Si le tél ne démarre toujours pas** : vérifier dans logcat 17.20.11 quelle
   pile cast est active (`pc.cast.scene.CastSceneManager` vs plugin
   `wisecast`). Si c'est le plugin `wisecast`, le déclenchement PC nécessitera soit
   la découverte ONet/OAF qui pousse le tél à ouvrir le WS canal B (non implémentée
   côté PC Linux) avec un certificat accepté par `server.cer` (CN=192.168.137.1),
   soit un contournement (APK plugin patché / modification du trust store tél).
   `SynergyCmd start_mirror` seul ne suffira pas : il faut d'abord `reqksc`→`rspksc`
   pour la scène 2 (`startCast`), `start_mirror` n'étant que `restartCast`.
3. **Effets de bord plugin à surveiller si un client WS 17.x se connecte un jour** :
   `StartMirrorCallBack.onScreenRecordAuthorize` envoie `SynergyInfo{info_type:
   "start_mirror"}` au PC comme notification d'autorisation ; notre
   `_on_wss_start_mirror` l'interprète actuellement comme le déclencheur 14.x et
   lance `wfd_sink` (processus inutile en 17.x). À garder derrière un switch si le
   canal B 17.x devient opérationnel.
4. **Statut d'autorisation plugin** : `sendAuthorizeResult` publie sur
   `Oplus_PcConnect` la clé `ScreenRecordAuthorize` (majuscules, valeur entière) ;
   `engine/cast.py` ne traite aujourd'hui que `screen_record_authorize`
   (minuscules) sur `Oplus_Cast`. Sans impact sur le chemin `rsp_odmf_key` validé,
   à logger/exploiter si `screen_record_authorize` côté `Oplus_PcConnect` apparaît.
5. **Champs `CastParams`** : vérifier que `odmf_auth_info` publié par cast-service
   (`/tmp/oplus-cast-identity.json`) correspond bien à la clé privée utilisée par
   cast-service pour ODMF (T27) et que `port=7236` est celui écouté ; le correctif
   envoie la même structure que celle qui a fonctionné au 2e essai du 2026-12-18.
