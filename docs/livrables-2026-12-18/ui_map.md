# T11 — Cartographie UI O+ Connect 16.0.33 (renderer Vue non minifié /tmp/ui16_src) ↔ main (official/asar/background.js) ↔ dsp-service

Références : `/tmp/ui16_src/src` (renderer 16.0.33 désassemblé), `official/asar/background.js` (main 16.0.33, offsets en octets), `src/dsp-service` (pile Linux), `harness/shims/neon-bridge`.

## 1. État / conditions d'affichage

Route par défaut après `/welcome` : `/home` → route enfant `interconnection` (`render/router/index.js:52-62`).
Vues : `render/views/interconnection/index.vue` (page d'accueil互联), `.../mydevice/index.vue` (liste/cartes), `.../devicefound/FoundDevice.vue` + `NoDevicesFound.vue`, popup `render/components/popup/connect/ConnectMainDialog.vue` (toujours montée dans `home/index.vue`, rendue par `el-dialog` `modelValue = store.state.showConnectMainDialog`, onglets `MS_CONNECT_SCAN` (QR) / `MS_CONNECT_USB`).

Store clé `render/store/index.js` :
- `showConnectMainDialog:false` (L.66) → popup QR/USB ; mutations `setShowConnectMainDialog` L.343.
- `currentConnectedId:''` (L.31), `deviceName:''` (L.33), `isSameAccount:false`, `connectionState:''`, `showIsConnecting`, `showWaitPermission`, `showConnectConfirm`, `showConnectErrorRetry`, `showConnectFailedNoRetry`, `showUsb*` — tous pilotent les panneaux internes de ConnectMainDialog (`showDefault` L.192-201).
- `isHaveCastAbility:null` (L.78) / `isHaveCastButton: eStore.get('isHaveCastButton') || false` (L.79) / `castMirrorScreenStatus:0` (L.81) → bouton de cast et page `/screen`.
- `isFoundDevice:'true'` (L.56), `isAnyDialogOpen`.
- sous-modules : `castScreenState`, `phoneScreenState` (appList/recent/wallpaper).

Conditions (render compilé, extraits) :
- `interconnection/index.vue:149` `isLogin = store.state.userInfo !== null` ; `isValidArray` = historique `eStore('devicesList')` vide ; rendu :
  - si `!isValidArray` → page accueil avec boutons « Connexion auto » (`login`) et « Connexion manuelle » (`checkout`, L.236-249 → `commit('setShowConnectMainDialog', true)`).
  - si `isLogin && isValidArray && !isGdpr` → `FoundDevice` si `store.state.isFoundDevice` sinon `NoDevicesFound` (cartes « appareil trouvé / aucun appareil »).
- `mydevice/index.vue` : `list` = `eStore('devicesList')` ; rend `SingleDeviceCard` (1 appareil) ou `MultipleDeviceCard`, chaque item = `{deviceId, deviceName, connectType, ip, isSameAccount, deviceType, status, isDiscovered, isHaveCastAbility, usb_serial}`. Le bouton cast de la carte est `SingleDeviceCard.vue:332` gardé par `isHaveCastButton` (L.90) ; clic → `goCast` → `emits("goCast")` → `mydevice/index.vue:1060 onGoCast()` → `router.push('/screen')` (si `store.state.opendialog == false`).
- La popup QR/USB est ouverte par : `interconnection.checkout` (clic connexion manuelle), `FoundDevice.addDevice` (L.73), `NoDevicesFound` (L.187), `mydevice` (clics connexion L.525/529/629/674), `home/index.vue:3070` sur IPC `SHOW_DIALOG_TO_CONNECT` (main: clic notification USB ou SDK `openConnectQrCodePage`, `background.js` ≈346069/207375/876040), `home/index.vue:2049` (permission réseau local), et **maintenue ouverte** tant qu'aucun callback `onConnected`/`onError`/`OnLinkChangeError` ne la ferme (`ConnectMainDialog.vue:398-490`). C'est le symptôme observé : clic « Connecter » → `setShowConnectMainDialog(true)` + `setShowIsConnecting`/`setShowWaitPermission`, puis sans `connect_callback onConnected` la popup retombe sur son panneau par défaut QR/USB.

## 2. Canaux IpcChannel (main → renderer) et payloads attendus

`common/ipcmanager/IpcChannel.js` :
- `ConnectionEventType` (L.282-337) : `GET_CONNECT_CB_EVENT:'get_connect_cb_event'` (L.284), `PUSH_SEARCH_DEVICES_EVENT:'push_search_devices'` (L.285), `PUSH_SEARCH_DEVICES_TO_DEVICE_LIST_EVENT:'push_search_devices_in_deivce_list'` (L.307), `ON_AGENT_LOST:'on_agent_lost'` (L.297), `EXPOSED_TO_DIFFERENT_WINDOWS_CONNECT_STATUS:'exposed_to_different_windows_connect_status'` (L.309), `UPDATE_IS_SAME_ACCOUNT_STATUS`, `REMOTE_DEVICE_NAME_CHANGE_CB`, `SERVICE_DISCONNECTED_TO_RENDER`, `GET_CONNECT_CB_EVENT`, `RENDER_DISCONNECT_NOTIFY`.
- `DeviceEventType` (L.585-588) : `DEVICEINFO_UPDATE:'deviceInfo_update'`, `HAVE_CAST_ABILITY:'HaveCastAbility_update'`.
- `MiniWindowEventType` : `MINI_WINDOW_GET_CONNECTED_NOTICE` (L.33), `GET_AND_UPDATE_DEVICEINFO:'get_and_update_deviceinfo'` (L.32).
- `processEventType` (L.483-502) : `CAST_START:'process_cast_start'`, `CHANGE_IMAGE_QUALITY`, `ONDISCONNECTED_CLOSE_CAST_PROCESS`, `PROCESS_EXIT`…
- `ScreenCastType` (L.650) : `OPEN_SCREEN_CAST`, `CLOSE_SCREEN_CAST`, `castTabChangeEvent`.
- Canaux « bruts » hors énum : `castScreenStatusChanged`, `appCastScreenStatusChanged`, `esportsCastScreenStatusChanged`, `NoticeCastScreenStateUpate`, `onImageQualityChanged`, `onAudioOutputChanged`, `onShowFrontWindows`, `ConnectSendOpSwitchStatus`, `onInitPhoneScreenData`, `app_cast_fail`.

Payloads attendus côté renderer :
- `GET_CONNECT_CB_EVENT` : `{event, data}` avec `event ∈ onConnectRequested|onConnected|onDisconnected|onError` (+ `onPeerAccepted`, `onRequestConfirm`, `OnLinkChanged`, `OnLinkChangeError`, `permissionEvent`) ; `data = {device_id, device_name, device_type, device_address, is_same_account, connect_type, usb_serial?}`. Consommé par `ConnectMainDialog.handleConnectCallback` (L.379-496), `home/index.vue:2060 handleConnectCallback` (onConnectRequested/onDisconnected/permissionEvent), `device.hook.js`, `miniwindow`, `CrossFileConnect`.
- `PUSH_SEARCH_DEVICES_TO_DEVICE_LIST_EVENT` : **chaîne JSON** d'un device découvert, champs `protcol_device_id`, `device_name`, `is_same_account`, `connect_address`, `device_type` (`mydevice/index.vue:1124-1127` → `handleDiscoveryDevice` L.304-357, `JSON.parse(msg)`). Note : si le device n'est pas déjà dans `eStore('devicesList')`, `handleDiscoveryDevice` ne l'ajoute PAS à la liste visible (L.352-355) — il faut un `onConnected` pour créer la carte.
- `PUSH_SEARCH_DEVICES_EVENT` : même forme, plus consommé par le renderer (`ConnectMainDialog.vue:1638` commenté).
- `HAVE_CAST_ABILITY` : objet d'état complet `ae` (contient `isHaveCastAbility`, `isHaveCastButton`, `isHaveGameCastAbility`, `CastAbility`, `Resolution`, `PhoneModel`…) → `home/index.vue:1008 handleDeviceHaveCastAbility` → commits `setIsHaveCastAbility`, `setIsHaveCastButton`, `setIsHaveGameCastAbility`.
- `DEVICEINFO_UPDATE` / `GET_AND_UPDATE_DEVICEINFO` : `ae` (batteryLevel, batteryCharging, connectCallbackInfo…).
- `castScreenStatusChanged` : nombre 0/1 → `home/index.vue:791` → `setCastScreenStatus`.
- `device.hook.js`: `GET_AND_UPDATE_DEVICEINFO` → lit `res.connectCallbackInfo.device_name` ; `EXPOSED_TO_DIFFERENT_WINDOWS_CONNECT_STATUS` → `res.event==='onConnected'` → `res.data`.

## 3. Côté main (`official/asar/background.js`) : abonnements DSP → IPC renderer

Table des canaux : `background.js` ≈ offset 14000-16200 (`p={...GET_CONNECT_CB_EVENT:"get_connect_cb_event",PUSH_SEARCH_DEVICES_EVENT:"push_search_devices",...}`). `BRIDGE_EVENT` ≈ 50300-50700 (`CONNECT_CALLBACK:"connect_callback"`, `DATABUS_CALLBACK`, `USB_STATE_CALLBACK`…).

1. `M.default.subscribe(BRIDGE_EVENT.DATABUS_CALLBACK, e => b.a.handleDataBusCallback(JSON.parse(e)))` (≈175700). `DatabusManager.topicMacReceived` (≈631300) décode `{topic_name, topic_message}` puis `n.key` :
   - `key == "switchStatus"` → `JSON.parse(n.value)` → `emit(SWITCH_STATUS, obj)` (≈631503).
   - `key == "phone_start_mirror"` → `emit(PHONE_START_MIRROR, value)`.
   - Handler `b.a.on(SWITCH_STATUS, e => {...})` (≈185174) : remplit `ae.CastAbility/GameCastAbility/Resolution/PhoneModel/...`, calcule `isHaveCastButton = R.m({deviceType:ae.connectCallbackInfo.device_type, v1, v2:"160000000", CastAbility, GameCastAbility, connectType})`, puis **`i.a.emit(HAVE_CAST_ABILITY, ae)`** (canal `HaveCastAbility_update`) et `ConnectSendOpSwitchStatus`.
   - Handler `PHONE_START_MIRROR` (≈185950) : garde `d.a.getNewKey().dev.CastAbility >= 1000` (valeur par défaut 1000, ≈44181) → `ge(e)` → `castStart` (`z`, ≈605695) → `G(e,Y)` démarre `phoneCast.exe` (`O.start("cast")`, ≈600900), s'abonne `subscribeCast("cast_callback")` (≈607100, attend `cast_service_enable` 20×500 ms), puis `Y(e)` (≈611300) : `GET {getCastUrl()=/tmp/oplus-cast-ipc}/start_mirror?scope=1&params=<b64>}}`.
2. `M.default.subscribe(BRIDGE_EVENT.CONNECT_CALLBACK, async n => { t=JSON.parse(n); Ne(t,e); ... })` (≈175950). `Ne(e)` (≈186650) : log `callbackRes is: ...`, **`i.a.emit(GET_CONNECT_CB_EVENT, e)`** dans toutes les fenêtres ; puis selon `e.event` :
   - `onConnected` : `G.set("CurrentConnectedDevice", e.data.device_id)`, `ae.connectCallbackInfo = e.data`, ... ;
   - `onDisconnected` : reset `ae`, `emit(HAVE_CAST_ABILITY, ae)`, `emit(UPDATE_IS_SAME_ACCOUNT_STATUS, {is_same_account:false})`...
   - `onConnectRequested` : `pe(e)`.
   Le callback appelle aussi `GET /get_remote_device?scope=1` puis `ne={event:"onConnected",data:t}` si `status===0` (≈176000-176150).
3. `E.subscribe("onAgentFound", t => { a.a.emit(PUSH_SEARCH_DEVICES_EVENT, t); a.a.emit(PUSH_SEARCH_DEVICES_TO_DEVICE_LIST_EVENT, t) })` (≈592540) ; `E.subscribe("onAgentLost", t => a.a.emit(ON_AGENT_LOST, t))` (≈592700). Le payload est la **chaîne** livrée par le shim (déjà normalisée `protcol_device_id/device_name/is_same_account/connect_address/device_type`).
4. `M.default.subscribe("onPeerDeviceInfoChanged", e => { const t=JSON.parse(e), n=JSON.parse(t.batteryInfo); ae.batteryLevel=n.batteryLevel; ae.batteryCharging=n.batteryCharging; Y.emit("deviceInfo_update", ae) })` (≈181423) → `w.on(DEVICEINFO_UPDATE, e => l.a.emit(GET_AND_UPDATE_DEVICEINFO, e))` (≈973981).
5. `M.default.subscribe("bind_service", t => { this.status=JSON.parse(t).status; handleBindServiceCallback(status,e) })` (≈397884) → `SERVICE_CONNECTED`/`SERVICE_DISCONNECTED` (utilisés par login et par `SERVICE_DISCONNECTED_TO_RENDER`).
6. `B.default.subscribe("account_status", …)` (≈849688) : renouvellement de jeton de compte uniquement.
7. Cast : `subscribeCast("cast_callback", l => ...)` (≈607158) : `{event:"cast_service_enable"|"cast_service_unable"|"onCastSuccess"|"onCastEnd"|..., msg}` → `a.a.emit(...)`. Les états de miroir sont aussi poussés par `setCastMirrorScreenStatus` (`a.a.emit("castScreenStatusChanged", e)`, ≈602600) et `esportsCastScreenStatusChanged`/`appCastScreenStatusChanged`.

## 4. Clic « Connecter » / cast dans le renderer

- Bouton « Connecter » d'une carte/historique (`mydevice/index.vue:505-537 handleConnect` ; même code `ConnectMainDialog.vue:1029-1042 requestConnection`) :
  pas d'IPC : requête **HTTP au dsp-service** `GET appinfo.getDspUrl()+"/request_connection?scope=1&params="+btoa(JSON.stringify({connect_type:0, device_id, device_address, is_same_account, usb_serial, device_type}))`. `getDspUrl()` = `/tmp/oplus-dsp-ipc` (mac/linux ; `background.js` ≈47895/48090 ; le harnais force le mode mac/linux).
  USB : `GET /get_usb_device_list?scope=1&params=`, puis `/request_connection` avec `connect_type:128, device_id, usb_serial` (`ConnectMainDialog.vue:589/661`).
  Déconnexion : `GET /stop_connection?scope=1&params=<b64>` (`mydevice/index.vue:795`).
  Le popup affiche aussi l'état via `GET /get_remote_device?scope=1&params=` (`ConnectMainDialog.vue:953`).
- Bouton cast sur la carte (`SingleDeviceCard.vue:332`, gardé par `isHaveCastButton`) → `router.push('/screen')` (`/screen` → `MobileScreenMirroring.vue`) → clic cast (L.250-278) : `ipcManager.emit(processEventType.CAST_START, {deviceName, deviceType, ip: getDeviceIp() (depuis eStore devicesList), isSameAccount, deviceId, action:'start'|'close', cast_soure, castType:castType.mirrorScreen, castMode:0})`. Variantes : `crossFile/index.vue:830-844` (uniquement `{deviceName,deviceType,ip,isSameAccount,deviceId,action,cast_soure}`), `EsportsScreenCasting.vue:88/114`. Arrêt : `processEventType.ONDISCONNECTED_CLOSE_CAST_PROCESS`.
  Main : `a.a.on(i.K.CAST_START, e => z(e.data))` (≈602798) → `/start_mirror` sur `/tmp/oplus-cast-ipc` (voir §3). Paramètres de `/start_mirror` (≈611741) : `remote_device_type, remote_device_ip, is_same_account, deviceId, phone_name, local_ip:R.v, image_quality, current_language, main_window_bounds, cast_mode, phone_width/phone_height (d.b.Resolution), phone_model (d.b.PhoneModel)`.
- `screen/index.vue` onMounted et changement d'onglet émettent `ScreenCastType.castTabChangeEvent` (`castTabChangeEvent`, main ≈605616 → `C.a(e.data)`).

## 5. Comparaison avec le dsp-service actuel (`src/dsp-service`)

Existant (OK) :
- `ipc/events.py:39-51` : vocabulaire `EVENTS` inclut `connect_callback` (helper `connect_callback(event,data)` L.181-186, `CONNECT_EVENTS` = onConnectRequested/onConnected/onDisconnected/onError). Format ligne `{"event":…,"msg":"<json>"}` (L.132-140) conforme au shim.
- `main.py:189-216 handle_engine_event` : `databus`→`events.databus_callback`, `agent_found`→`onAgentFound`, `agent_lost`, `peer_info`→`onPeerDeviceInfoChanged`, `connect`→`events.connect_callback(event,data)`.
- `engine/__init__.py:401-430 _on_session_ready` : émet `{"event":"onConnected","data":{device_id,device_name,device_type,device_address,is_same_account,connect_type,lan_ip}}` ; `_on_session_closed` L.444-452 émet `onDisconnected` (même data). Champs conformes à `Ne(e)` / `handleOnConnected`.
- `bind_service`: `main.py:128-134` `service_connected` (replay), `transport_enable` (replay), `service_disconnected`.
- `agent_found`: device = `{deviceId, deviceName, deviceType, ip, deviceIp, isSameAccount, online, connected, abilityInfo{Resolution,PhoneModel}}` (`engine/__init__.py:317-360`). Le shim neon-bridge (`shim/neon-bridge/events.js` `agentFoundValue`) normalise vers `protcol_device_id/device_name/is_same_account/connect_address/device_type` (device_type ← `deviceType`, `DSP_PHONE_DEVICE_TYPE` défaut "1" — à mettre à 8 pour un téléphone, cf. `DEVICE_TYPE.PHONE=8` dans `SingleDeviceCard.vue:99`).

Manquant / différent :
1. **`switchStatus` databus jamais émis** (0 occurrence de `switchStatus` dans `src/dsp-service`) : la réponse attendue est un message databus sur `Oplus_MacConnect` avec `key:"switchStatus"`, `value` = chaîne JSON `{OPverionCode, Synergy_CastUnlock_Version, crossdeviceClipboardVersion, CastAbility:>=1000, GameCastAbility, CrossNotifyAbility, Resolution:"1272*2772", BigResolution, PhoneModel}` (handler main ≈185174/631503). Sans lui : `HAVE_CAST_ABILITY` n'est jamais émis → `store.state.isHaveCastButton` reste **false** → bouton cast masqué sur la carte (SingleDeviceCard L.332) et entrée « Projection » masquée dans la sidebar (`ExpandSidebar.vue:1880`), et `d.b.Resolution`/`d.b.PhoneModel` restent vides (phone_width/height=0 dans `/start_mirror`).
2. **`phone_start_mirror` / `rsp_odmf_key`** : côté pile, `engine/__init__.py:260-264` déclenche `_trigger_cast` quand `publish` d'un message `phone_start_mirror` ; le clic UI PC n'appelle que `cast-service /start_mirror` (main) — si le téléphone n'émet pas `phone_start_mirror`, il faut que le PC le publie (ou que `cast_sequence` soit déclenché sur `/start_mirror`), sinon la réponse `rsp_odmf_key` ne part pas. (Voir docs/ETAT-CAST.md : sur 14.x c'est le téléphone qui déclenche.)
3. **`request_connection` absent** de `src/dsp-service/ipc/routes.py` (liste L.20-53 : init, ping, get_local_device, get_remote_device, register_app, create_publisher, create_subscribe, publish_message, publish_message_to_device, get_channel_local_ip_with_device_id, get_feature_enable, update_device_status, cancel_all_connection, reject_connection, start_child_process, kill_child_process, notify_process_restart, ui_process_exit, set_log_mode, set_file_path, auto_upload_log_feedback, statistics_setting, statistics_record, file_transfer_status, set_websocket_status, cleanup_committed_backup, prepare_app_update, commit_app_update) : le clic « Connecter » du renderer (`/request_connection`, `/stop_connection`, `/get_usb_device_list`) tombe donc en route inconnue. Comme la connexion réelle est initiée par le téléphone (EPI/SDP → `_on_session_ready`), ce n'est pas bloquant pour l'affichage « connecté », mais la popup ne se fermera pas via `request_connection` ; en revanche `connect_callback onConnected` doit être émis **dès** la connexion (déjà le cas) et le renderer ferme alors la popup (`ConnectMainDialog.vue:425`).
4. **Champs `onPeerDeviceInfoChanged`** : le main attend `JSON.parse(e).batteryInfo` comme **chaîne JSON** (`{"batteryLevel":…,"batteryCharging":…}`, ≈181423) ; le shim (`events.js` README) synthétise `batteryInfo` depuis `batteryLevel/batteryCharging` — vérifier que `peer_device_info` du dsp passe bien par ce chemin (device plat) et non `{batteryInfo: objet}`.
5. **Replay à l'abonnement** : `EventBus` rejoue `bind_service` etc. ; `connect_callback`/`onAgentFound` ne sont pas mémorisés (`remember`) — si le renderer/main s'abonne après la connexion, il faut un replay (ou le main garde `ae` et ré-émet). À vérifier dans l'ordre de démarrage : `seachConnectInit` s'abonne à `onAgentFound` au démarrage (`≈592519`) ; `agent_found` doit être émis après (ou rejoué) sinon aucun device découvert.
6. `device_type` : `DSP_PHONE_DEVICE_TYPE` défaut `"1"` ; le renderer attend 8 (phone) / 10 (pad) (`SingleDeviceCard.vue:98-99`, `store/index.js:70-71`).

## 6. Actions ordonnées recommandées

1. `dsp-service` : à la connexion EPI (dans `engine/__init__.py::_on_session_ready`, après ou avec `connect_callback onConnected`) publier un `databus_callback` `topic=Oplus_MacConnect`, `key="switchStatus"`, `value=json({"OPverionCode":"…","Synergy_CastUnlock_Version":"…","crossdeviceClipboardVersion":"…","CastAbility":1000,"GameCastAbility":1000,"CrossNotifyAbility":1,"Resolution":"1272*2772","BigResolution":"1272*2772","PhoneModel":"<nom>","CrossNotifyAbility":1})` ; c'est ce qui déclenche `HAVE_CAST_ABILITY` → `isHaveCastButton=true` (bouton cast carte + entrée sidebar + page `/screen`) et remplit `PhoneModel/Resolution` pour `/start_mirror`.
2. `dsp-service` : fixer `DSP_PHONE_DEVICE_TYPE=8` (phone) pour la carte/historique renderer ; vérifier `onAgentFound` émis au moins une fois après le démarrage de l'UI (sinon le rendre rejouable ou déclencher un nouvel `agent_found` sur `get_remote_device`).
3. Côté harnais/main : s'assurer que `connect_callback` arrive bien au renderer et porte `device_type` (8), `connect_type`, `device_address` — c'est ce qui ferme la popup QR/USB (`ConnectMainDialog.vue:425`), remplit `currentConnectedId`, crée la carte dans `eStore('devicesList')` et l'affiche « connectée ».
4. Vérifier `request_connection` (404) : optionnel pour l'affichage, obligatoire si on veut que le clic « Connecter » déclenche la connexion depuis le PC (alors implémenter la route/déclencher SDP ou publier une invitation). Sinon documenter que la connexion est initiée par le téléphone.
5. Cast : le clic bouton cast (`SingleDeviceCard` → `/screen` → `MobileScreenMirroring` → IPC `process_cast_start`) est fonctionnel dès que `isHaveCastButton=true` et que l'entrée `devicesList` contient `ip`/`deviceType`/`isSameAccount`/`deviceId` (issus du `onConnected`). Le main spawn `phoneCast.exe` (cast-service) et appelle `/start_mirror` sur `/tmp/oplus-cast-ipc` ; la réponse `rsp_odmf_key` doit être produite par `dsp-service` — vérifier que le clic PC déclenche aussi `cast_sequence` (publier `phone_start_mirror` vers le téléphone ou déclencher `_trigger_cast` sur `/start_mirror`).
