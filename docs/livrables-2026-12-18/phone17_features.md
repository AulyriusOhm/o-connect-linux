# /tmp/phone17_features.md — Cartographie côté TÉLÉPHONE (réel CPH2791, OPSynergy 17.20.11)
Tâche T22 (@phone17-inv, scout lecture seule). Sources : APK 17.x extraits de l'appareil (`/tmp/phone17apks/`),
`dexdump -d` des 7 dex d'OPSynergy + 4 dex d'AccessoryFramework (dumps `/tmp/p17/opsyn*.dump`, `/tmp/p17/af*.dump`),
décompilation ciblée jadx 1.5 (`--single-class`, sortie `/tmp/p17/sc/`), assets/manifest OPSynergy,
et état réel du téléphone (`adb -s DEMO000000000001`, lecture seule : dumpsys/pm/aapt/logcat/settings).

Packages réels (aapt badging, vérifié) :
| APK | package | version |
|---|---|---|
| AccessoryFramework.apk | `com.heytap.accessory` | 17.101.13 (versionCode 171010013) |
| OPSynergy.apk | `com.oplus.linker` | 17.20.11 (170200011) |
| HeyCast.apk | `com.oplus.cast` | 17.0.020 |
| MyDevices.apk | `com.heytap.mydevices` | 17.25.15 |

Processus/services vus live (`dumpsys activity services`) : `com.oplus.linker` (principal + `:app`) → `com.oplus.linker/.synergy.castengine.engine.CastEngineService`,
`/.synergy.castengine.engine.pc.PcCastEngineService`, `/.pc.cast.entry.CastCoreService`, `/.pc.expand.entry.ExpandCoreService`,
`/.synergy.service.SynergyCoreService`, `com.oplus.interconnect.service.InterconnectService`, `/.synergy.fileshareengine.engine.FileShareEngineService`,
`/.devicemanager.DeviceManagerService`, `/.keymouselink.entry.KmsCoreService`, `/.drag.core.service.DragCoreService`,
`/.synergy.service.PcSynergyService` (action `com.oplus.synergy.action.PcSynergyService`), `/.synergy.service.SdkSwitchCastService`,
`/.synergy.engine.HandOffEngineService`, `/.synergy.engine.RelayService`, `com.oplus.interconnect.service.OneTapService`,
`com.heytap.accessory` → `com.oplus.pantaconnect.service.persistent.InterconnectionPersistentService`,
`com.oplus.pantaconnect.pluginmgr.services.IsolatedService` (process `com.heytap.accessory.Plugin`),
`com.oplus.pantaconnect.datatrans.platform.services.FileService`, `com.oplus.pantaconnect.transport.file.sender.FileProviderImpl`.

Aucune modification du dépôt (hors livrable /tmp).

---

## 0. Résumé exécutif (ce qui est utile au PC Linux)

1. **Il n'y a pas de socket unique PC↔tél** : côté tél il y a **6 canaux distincts**, tous portés par AF (`com.heytap.accessory`) :
   - **(A) Databus OAF « topics »** — API `com.oplus.pantaconnect.sdk.extensions.{Topic, DataBusPublisher, DataBusSubscriber}`
     (dans OPSynergy, `publish(String payload)` / `subscribe(MessageCallback)`). Côté tél, la réception arrive **par broadcast Android** :
     action `com.oplus.onet.DBS_STATIC_SUBSCRIBER`, extra `key_broadcast_event=state_msg_received`,
     bundle `key_broadcast_bundle{key_topic_name, key_msg_payload, key_from_device}`.
     C'est le **chemin principal de commandes PC→tél** (cast, expand, keymouse, clipboard, materialflow, verificationcode, notices).
     Constantes : `com.oplus.onet.dbs.DbsConstants` (`ACTION`, `KEY_*`, `VARIABLE_DBS_*`, `MESSAGE_TYPE_NORMAL_TOPIC_DATA="msg_normal_topic_data"`).
     Publication tél→PC : `com.oplus.linker.synergy.bus.databus.DataBusCoreManager.publish/publishMsg` (0x2d6160 / 0x2d6204-0x2d62b4).
   - **(B) Canal JSON « SynergyCmd » (WebSocket PCSynergy)** — `com.oplus.linker.synergy.bus.PCSynergyConnection` /
     `PCSynergyReceive.handleSynergyCmd` (0x2d3b18), proto/enveloppe `com.oplus.linker.synergy.protocol.SynergyCmd`
     (champs `mCmdType`, `mCmdBody`, `mValue`) + `SynergyInfo` pour les réponses. Sert : start_mirror, file_transfer (navigation + transfert),
     open/close mirage window, key_events (appels), vdc_audio (audio d'appel), clipboard status, screen_status, disconnect…
     Constantes complètes : `SynergyCmd.TYPE_CMD_*` / `SynergyCmd.TYPE_INFO_*` / `SynergyCmd.KEY_CMD_*`.
     Port/découverte : `Config.DEFAULT_SYNERGY_PORT_FOR_PC = "8080"` (Oplus…), le port réel est négocié par AF ;
     les commandes mirage portent un `port` (fenêtre applicative = port dédié, `bindCastingPort` dans `CastSceneManager`).
   - **(C) Canal ICDF fichiers/streams** (flux binaires, protobuf) — `com.oplus.linker.synergy.IcdfManager` +
     `com.oplus.linker.synergy.wisetransfer.*.icdf.*` (FileService/ClipBoardService) ; implémentation AF :
     `com.oplus.pantaconnect.datatrans.platform.services.FileService`, `com.oplus.pantaconnect.transport.file.sender.FileProviderImpl`.
   - **(D) Socket KMS / entrée clavier-souris PC→tél** — port **36931** par défaut (`com.oplus.linker.pc.cast.socket.CastSocketConstants.DEFAULT_KMS_SOCKET_PORT`),
     port réel transmis par le PC dans le message databus `input_service` (`kms_socket_port`, `local_ip`, `display_id`, `randomPwd`) ;
     hôte `CastSocketInputHost` (0x2b19b4/0x2b19fc/0x2b1b30/0x2b1d6c) + `ClientSocket` + `MessageProtocol` + `MessageCrypto` (chiffrement par mot de passe de session).
   - **(E) Sink / UIBC (PC→tél écran étendu & tél→PC contrôle inverse)** — SDK natif `com.oplus.sink.SinkManager`
     (0x4522f0 sendKeyEvent, 0x452358 sendMouseEvent, 0x4524b8 sendTouchEvent, + sendPenEvent/sendScrollEvent/setVolume),
     sessions UIBC `com.oplus.sink.uibc.{IUibcSession,PcExtDisplayUibcSession,UibcListener}`.
   - **(F) Moteur média** — HeyCast `com.oplus.cast` (capture écran/audio ODMF, `com.oplus.cast.engine.impl.odmf.*`,
     `...impl.crossscreen.remoteplaycmd`, `...impl.synergy.nativeapi`, `...service.CastService/CastManagerService`) ;
     ports : `Config.CAST_PORT_MIRROR = 7236` (RTSP/UIBC casting), `DEFAULT_SYNERGY_PORT_FOR_PC = 8080`, synergie `8792` = pad.
2. **Sens d'initiation** : découverte/appairage et *toutes* les ouvertures de session sont pilotés par le **PC** (ou par la carte appareil) ;
   le tél répond sur le même canal (databus publish, ou `SynergyInfo` sur le canal B). Le tél peut aussi initier :
   partage de fichiers (`MaterialFlow`), presse-papiers (`clipboard_data`), code de vérification SMS (`VerificationCode`), état/notice, `start_mirror` inversé via carte.
3. **Preuve réelle côté notification** : sur le tél branché, `settings get secure enabled_notification_listeners` **ne contient ni
   `com.oplus.linker` ni `com.heytap.accessory`**. OPSynergy n'embarque qu'**un seul** `NotificationListenerService` :
   `com.oplus.linker.feature.ios.client.connection.notification.IosNotificationListenerService` (client iPhone).
   ⇒ **la synchro des notifications tél→PC n'existe pas comme service d'écoute sur ce tél** ; ce qui existe est
   (a) le code de vérification SMS (`VerificationCodeScene`) et (b) les interrupteurs d'état `phoneUserNoticeStatus`/`Notice_*`.
   (À confronter avec T21 côté Windows : si l'app Windows « attend » des notifications, il faudra vérifier qu'elle ne les tire pas d'ailleurs.)

---

## 1. Topics du databus (côté tél : producers/consumers)

Constantes topics : `com.oplus.linker.synergy.util.Config` (`DATABUS_TOPIC_*`, `DATABUS_RECEIVER_*`), copie dans
`com.oplus.linker.pc.cast.util.Config`, `com.oplus.synergy.utils.Config`, `com.oplus.onet.dbs.DbsConstants`.

| Topic | Constante (classe) | Consommé par (tél) | Émis par (tél) | Usage |
|---|---|---|---|---|
| `Oplus_Cast` | `Config.DATABUS_TOPIC_CAST` | `com.oplus.linker.pc.cast.dbs.CastDbsReceiver.onReceive` 0x2607bc (reçoit `DBS_STATIC_SUBSCRIBER`) | `pc.cast.dbs.CastDataBusManager.publishMsg` 0x2602f8 / `CastDataBusImpl.sendDataBusMessage` | **Commande de mirroring/cast PC→tél (phone→PC)** ; payload générique `{"key":<nom>, "value":"<CastMessage json>"}` |
| `Oplus_ExpandCast` | `pc.expand.constants.ConstantsKt.DATABUS_TOPIC_MAC` (valeur "Oplus_ExpandCast") | `pc.expand.dbs.ExpandDbsReceiver.onReceive` 0x2814dc | `pc.expand.dbs.ExpandDataBusManager.publishMsg` 0x28101c / `ExpandDataBusImpl` | **Écran étendu PC→tél** ("扩展屏"/screen extend) ; `{"key":"ex_ability_sync","value":"<ExpandMessage>"}` |
| `Oplus_KeyMouseLink` | `keymouselink.constants.DataBusConstantsKt.DATA_BUS_TOPIC` | `keymouselink.dbs.KmsDbsReceiver.onReceive` 0x20955c (enregistre `"kms_ability_sync"` → `KmsMsgSyncImpl`) | `keymouselink.dbs.KmsDataBusManager.publishMsg` 0x2090a0 | **Clavier/souris partagés** (curseur qui traverse PC↔tél) |
| `Oplus_PcConnect` | `Config.DATABUS_TOPIC_PC` | `synergy.bus.databus.DataBusSubscriberBroadcastReceiver.onReceive` 0x2d6d10 (dispatch par `msgType`/`key`) + scènes dédiées (`ClipBoardDataBusScene`, `MaterialTransferDataBusScene`, `VerificationCodeScene`) | idem `DataBusCoreManager.publishMsg` | **Databus historique PC** : clipboard, MaterialFlow, verification code, notices, version/occupancy queries |
| `Oplus_LinkerConnect` | `Config.DATABUS_RECEIVER_TOPIC_LINKER_CONNECT` | `DataBusSubscriberBroadcastReceiver` (`dbsDealLinkerTopic`, `isTopicOfPadPanelCardType`, `sendClipboardInfoDbsToPhone`) ; `interconnect.touch.session.PadTouchIdentityContract.TOPIC_PAD_TO_PHONE` | `DataBusCoreManager` | Carte appareil / panneau, états pad, clipboard info, touch pad |
| `Oplus_MacConnect` | `Config.DATABUS_TOPIC_MAC` | `mac.client.dbs.MacDbsReceiver.onReceive` 0x22b940 | `mac.*` | Variante macOS (même protocole) |
| `Oplus_LinkerToPadConnect`, `Oplus_PadConnect` | `Config.DATABUS_TOPIC_LINKER_TO_PAD_CONNECT` / `DATABUS_TOPIC_PAD` | `DataBusSubscriberBroadcastReceiver` (`dealWithPhoneLinkerDbs` = no-op téléphone), `PadPanelDataBusHelper` | `DataBusCoreManager`, `NoticeStateChangeHelper` | Pad uniquement (tablette) |
| `MaterialFlowTopic` | `Config.DATABUS_RECEIVER_TOPIC_MATERIALFLOW` + `DbsConstants.MATERIALFLOWTOPIC` | `DataBusSubscriberBroadcastReceiver.dbsDealMaterialFlow` | — | Transfert de fichiers « drag » / MaterialFlow |
| `PcOneSpaceTopic` | `Config.DATABUS_QUERY_PC_VERSION_TOPIC` | `DataBusSubscriberBroadcastReceiver.dbsDealPcOneSpaceTopic` → `SceneDispatcher.dispatch(43/44/45)` | — | Requêtes version PC / occupation P2P / état opération écran |
| `Oplus_HeySynergy_PCConnect_Relay`, `Oplus_HeySynergy_ApplicationRelay_00`, `Oplus_HeySynergy_PadConnect_CheckAbility`, `Oplus_HeySynergy_PadConnect_CastMaterial` | `Config.TOPIC_PC_RELAY_NAME`, `TOPIC_MAIN_NAME`, `TOPIC_NFC_FEATURE`, `TOPIC_CAST_MATERIAL_NAME` ; `DbsConstants.OPLUS_HEYSYNERGY_*` | `com.oplus.synergy.linkmanager.LinkManager` 0x4718ce/0x4721ac, `ONetDbsReceiver.dispatchTopicMessage` 0x464114-0x464156 | idem | Relais applicatif / app relay / capacités |
| `Oplus_Olc_ReleatedId` | `Config.DATABUS_RECEIVER_OLC_RELEATEDID` | `DataBusSubscriberBroadcastReceiver.dbsDealLinkerTopic` (log d'exception) | — | Diagnostics OLC |
| `Oplus_SceneManager` | `com.oplus.synergy.scene.ability.SceneManager.TAG` | — | — | TAg de log du SceneManager |
| `Oplus_Wifi_ApConnect`, `Oplus_Wifi_NetShare` | `DbsConstants.OPLUS_WIFI_APCONNECT` / `OPLUS_WIFI_ONETSHARE` | **aucun consommateur dans OPSynergy** (seule la constante existe dans `DbsConstants`) | — | Définis pour partage de réseau/hotspot ; traités par d'autres composants système (non présents ici) |
| `Oplus_PadConnect` (annexe) | — | — | — | — |

Payload databus standard (tél) : `com.oplus.linker.synergy.bus.databus.DataBusMessage` = `{ key:String, value:String, type:int, deviceId:String, ratioX:float, ratioY:float }`
(JSON). Exemple côté `Oplus_Cast` : enveloppe `{"key":"<CastDispatchMessage.name>","value":"<CastMessage JSON>"}`
(`CastDbsReceiver` lit `jSONObject.getString("key")` puis `"value"`).
`CastMessage` (`com.oplus.linker.pc.cast.protocol.CastMessage`) champs JSON :
`{"msg_type":int,"msg_cmd":String,"msg_body":String,"msg_value":int,"client_id":int}` ;
constantes `TYPE_COMMIT_TEXT=23`, `TYPE_KEY_EVENT=24`, `TYPE_KEY_ACTION=25`, `TYPE_SYNERGY_DISPLAYID_CHANGE=37`.
`ExpandMessage` (`com.oplus.linker.pc.expand.protocol.ExpandMessage`) : mêmes 5 champs.

### 1.1 Table de dispatch `Oplus_Cast` (PC→tél) — `CastDispatchMessage.messageList`
`com.oplus.linker.pc.cast.constants.CastDispatchMessage` (classes2.dex) : liste statique `(name, value)` :
| `key` reçu | valeur | dispatch (`CastSceneDispatchCode`, `pc.cast.scene`) |
|---|---|---|
| `cast_ability_sync` | 50 | `SCENE_TYPE_PC_CAST_PARAMETERS = 50` |
| `pc_control` | 60 | `DATABUS_MESSAGE_KEY_PC_CONTROL = 60` |
| `input_service` | 61 | `DATABUS_MESSAGE_KEY_PC_INPUT = 61` |
| `key_events` (`SynergyCmd.TYPE_CMD_KEY_EVENTS`) | 23 | `DATABUS_MESSAGE_KEY_EVENT = 23` |
| `mirage_start` | 6 | `SCENE_TYPE_START_MIRAGE = 6` |
| `mirage_stop` | 7 | `SCENE_TYPE_STOP_MIRAGE = 7` |

`CastDbsReceiver.onReceive` (0x2607bc) : pour `DATABUS_TOPIC_CAST`, il enregistre `CastSceneManager` + `InputServiceManager`
puis `CastSceneDispatcher.dispatch(value, CastMessage, null)`. Tous les codes de scène de `pc.cast.scene.CastSceneDispatchCode` :
1 CLOSE, 2 RSP_ODMF_KEY, 4 INCOMING_CALL, 5 REGISTER_MIRAGE, 6 START_MIRAGE, 7 STOP_MIRAGE, 8 INIT_ICDF_ALL, 9 INIT_ICDF_FILE_AND_INPUT,
11 INIT_ICDF_CLIPBOARD, 12 WRITE_LIST_FILE, 13 WRITE_SINGE_FILE, 14 STOP_FILE_TRANSFER_LOADING_DIALOG, 15 CANCEL_FILE_TRANSFER_AND_CLEAN_FILES,
16 CLIPBOARD_STATUS, 17 CLEAR_ICDF_ALL, 18 SHOW_FILE_TRANSFER_GUIDE, 19 COPY_TO_CLIP, 21 ASK_OPEN_MIRAGE, 22 OPEN_MIRAGE_TOAST,
23 WISE_CONNECT_TASK_TYPE, 25 VERIFICATION_CODE, 26 MATERIAL_TRANSFER, 32 INIT_ICDF_FILE, 33 CLEAR_ICDF_FILE, 34 SCREEN_RECORD_SUCCESS,
35 SCREEN_RECORD_FAIL, 37 PASS_CURRENT_CLIP, 40 CLOSE_CAST, 41 UPDATE_CAST_STATE, 42 RE_CAST, 43 ONE_SPACE_PC_VERSION,
44 ONE_SPACE_PC_P2P_OCCUPY_STATUS, 45 ONE_SPACE_SCREEN_OPERATION_STATUS, 46 SEND_SECURITY_PAGE, 47 START_CAST, 48 START_RELAY, 50 PC_CAST_PARAMETERS.

`Oplus_ExpandCast` : `ExpandDispatchMessage.messageList` = singleton `("ex_ability_sync", 50)` → `ExpandSceneDispatchCode.SCENE_TYPE_PC_EXPAND_PARAMETERS = 50`
→ `ExpandSceneManager.execute(int, ExpandMessage)` 0x28b4f4..0x28b580 → `handleReceiveData(msg.msg_cmd, msg.msg_body)` 0x28b5d8.

`Oplus_KeyMouseLink` : clé `kms_ability_sync` → `com.oplus.linker.keymouselink.dbs.KmsMsgSyncImpl` ; clés de `DataBusConstantsKt` :
`pcCrossConnectInfo`, `pc_device_info`, `android_device_info`, `androidScreenInfo`, `pcMonitorEnableInfo`, `pcEffectShowInfo`,
`pcEffectMoveInfo`, `pcEffectHideInfo`, `screenOn`, `width`, `height`, `type`.

---

## 2. Feature par feature

### 2.1 Input PC→tél : clavier (touches) 
- **Entrée** : databus `Oplus_Cast` key `key_events` (dispatch 23) → `CastInputService`/EventBus `CastMessage(TYPE_COMMIT_TEXT=23)`
  (texte/IME) ; `key_events` = `SynergyCmd.TYPE_CMD_KEY_EVENTS` = `"key_events"`.
  - `InputServiceManager.execute(int, CastMessage, Object)` 0x2642e0..0x2643c4 : `type==23` → poste `CastMessage(23)` sur EventBus ;
    `type==60` (`pc_control`) → `handlePcControlFallback()` (bascule sur IME synergy) ;
    `type==61` (`input_service`) → `parseKmsSocketInfo(msg, parseEventType(msg))` 0x264438.
  - `parseKmsSocketInfo` lit `msg_body` JSON : `{"event_type":"connect"|"window_switch","kms_socket_port":int,"local_ip":"...","display_id":int,"randomPwd":"...","testData":"..."}`
    puis démarre `CastSocketInputHost` (socket KMS, `setSessionEncryptPassword` 0x2b1d6c, `registerSynergyIme` 0x2b19fc,
    `sendInfoSyncMessageLocked` 0x2b1b30, `notifyPeerEncryptCapabilityIfConnected` 0x2b19b4).
- **Clavier événementiel (touches)** : databus `Oplus_Cast` key `input_service` (61) / socket KMS → `CastHandlePcInject`
  (`com.oplus.linker.pc.cast.inputmanager`) : `handlePcInputMessage(JSONObject)` 0x2acb84 lit `type` :
  `type==3` → `handleKeyEvent` 0x2ac4d8 (JSON : `pressed` bool, `keyCode` int, `platform` int, `modifier` int, `displayId` int) ;
  `type==7` → `handleMacModifier` ; `type==8` → `handleMacCaps`. `platform` : 1 = macOS, 2 = Windows (`KeyCodeMapper.macToLinux/windowsToLinux`).
  Injection réelle : `CastInputInjectHelper.injectKeyWithUinput` (clavier virtuel uinput) ou `injectKeyForDisplay(code, action, displayId)`
  pour l'écran secondaire (displayId de l'app mirrorée) ; `releaseAllPressedKeys()` au stop.
  `CastInputService` (`InputMethodService` synergy, `android:permission` via `OplusInputMethodManager.registerInputMethodSynergyService`) ;
  `CastInputMethodService` + `SynergyInputMethodService` pour l'IME partagé (touche `enable_key_event`).
- **Touches spéciales/langue** : `handleKeyEvent` → `getSpecialAndroidKeyCode` (platform 2: 106→HOME 17, 27→BACK 4 ; platform 1: 67→17, 53→4),
  bascule langue (`triggerImeLangSwitch` injecte Shift 42 ou Ctrl+Space 29/97 selon IME Google).
- **Activation** : nécessite la session cast active (donc `Oplus_Cast` + scène 6/42/47) ; `display_id` = écran cible (0 = écran principal).

### 2.2 Input PC→tél : tactile / souris (tap, swipe, glisser)
- **Canal** : socket KMS (port par défaut **36931**, `CastSocketConstants.DEFAULT_KMS_SOCKET_PORT`) ou `CastSocketInputHost` (protocole
  `MessageProtocol`/`MessageCrypto`, chiffré mot de passe session) ; le PC pousse les événements souris/tactile bruts.
- **Tél** : `com.oplus.linker.pc.cast.inputservice.scene.InputServiceManager` (gestion socket + bascule IME),
  `CastInputInjectHelper` (injection `uinput` / `injectKeyForDisplay`), `InputServiceUtil.getDisplayIdByClientId`,
  `CastSocketInputHost.setTargetDisplayId` (multi-écran : cible l'écran secondaire).
- **Variante tactile « tél→PC »** (contrôle inverse) : voir 2.8.
- Indice : `ACTION_PC_KEY_EVENT` (`com.oplus.synergy.action.synergy_pc_recieve_key_event`), `ACTION_STOP_INPUT_SERVICE`
  (`com.oplus.synergy.action.synergy_stop_input_service`), `KEY_CMD_ENABLE_KEY_EVENT="enable_key_event"`.

### 2.3 Mirroring écran tél→PC (cast / mirage / multi-fenêtres)
- **Initiation PC** : `Oplus_Cast` + `SynergyCmd.TYPE_CMD_START_MIRROR="start_mirror"` → `PCSynergyReceive.handleSynergyCmd`
  (0x2d3b18) → `SceneDispatcher.dispatch(42 /*RE_CAST*/, …)` puis réponse `SynergyCmd.TYPE_CMD_START_MIRROR_RESULT` body `1`
  (`FLAG_START_MIRROR_SUCCESS`) ; corps `start_mirror_result` renvoyé au PC.
- **Autorisation** : `pc.cast.scene.CastSceneImpl.startCast` 0x26fd2c / `startMirrorWithLockCheck` 0x27028c / `sendAuthorizeResult` 0x26fa78,
  `wisecast.CastSceneImpl.startCast` 0x3ae380 / `startMirrorWithLockCheck` 0x3ae588 / `startMirrorWithAudioPolicy` 0x3ae540 / `sendAuthorizeResult` 0x3ae090,
  `CastScreenRecordAuthorize` (`castScreenRecordAuthorizeOnAllow/OnDialog/OnDisallow`), scènes 34/35 `SCREEN_RECORD_SUCCESS/FAIL`,
  `com.oplus.linker.pc.cast.sdk.CastScreenAuthorize`, `KEY_CMD_NEED_PRIVACY_TOAST="synergy_need_privacy_toast"`.
- **Moteur** : `com.oplus.linker.synergy.castengine.engine.CastEngineService` + `PcCastEngineService`
  (dans OPSynergy) délèguent à **HeyCast** (`com.oplus.cast`, 17.0.020) : capture ODMF
  (`com.oplus.cast.engine.impl.odmf.display.castdisplaymanager`, `...odmf.audio.capture`), API native `...impl.synergy.nativeapi`,
  service `com.oplus.cast.service.CastService/CastManagerService` ; port casting `Config.CAST_PORT_MIRROR = 7236`.
- **Mirage / multi-fenêtre (multi-écran app relay)** : commandes PC `TYPE_CMD_OPEN_MIRAGE_WINDOW` (body = nom de package, `mValue` = port)
  et `TYPE_CMD_OPEN_MIRAGE_WINDOW_BY_PHONE` ; `TYPE_CMD_CLOSE_MIRAGE_WINDOW` (body displayId), `TYPE_CMD_MINIMIZE_WINDOW` (status+port),
  `TYPE_CMD_WINDOW_STATE_CHANGED` (status/port/density), `TYPE_CMD_MAX_RESOLUTION`, `TYPE_CMD_SUPPORT_RESOLUTION`,
  `TYPE_CMD_PAD_ROTATION` (rotation+package). Côté tél : `PCSynergyReceive` dispatch scène 6 (`START_MIRAGE`) → `MirageScene`
  (`com.oplus.linker.synergy.wisecast.MirageScene`, `CastSceneManager.bindCastingPort` 0x3af148 région) ;
  états PC→tél via scènes 21/22 (`ASK_OPEN_MIRAGE`, `OPEN_MIRAGE_TOAST`), tél→PC via `sendMirageWindowToPc` (access$ 0x26dfa8).
  `CastSceneManager` (pc.cast.scene) : `getMirageCastDevices`, `sendMirageWindowToPc`, `savePCRelayVDResolution`.
  Entrées `com.oplus.linker.mac.client.*` = équivalent macOS.
- **Côté « carte appareil »** : `PcCastEngineService.handleCtrlDevice(deviceId, propertyId, propertyValue)` 0x2eb4f8 ;
  `propertyId == "cast_status_for_card"` → `handleCastStatusControl` 0x2eb43c (valeur `"2"` = START → `QuickActionsUtils.startPhoneMirror`,
  `"4"` = STOP → `QuickActionsUtils.stopPhoneMirror`) ; états `STATUS_*` de `PadPanelDataBusHelper` : `"0"` unavailable, `"1"` off,
  `"2"` starting, `"3"` on, `"4"` stopping. `applyTapScreenLocationFromBundle` : `synergy_pc_text_content`/`KEY_TAP_SCREEN_RATIO_X/Y`.

### 2.4 Transfert de fichiers + navigation dans les fichiers du tél
Trois voies distinctes côté tél :

**(a) Navigation + transfert par le canal SynergyCmd (« file_transfer »)** — `PCSynergyReceive.handleSynergyCmd` 0x2d3b18,
`FileTransferCmdBody` (`wisetransfer.fileservice.protocol.filetransfer.FileTransferCmdBody`) :
`{ mCmd:int, mFileType:String, mFileNum:int, mLeftNum:int, mXSite:int, mYSite:int, mCastWidth:int, mCastHeight:int,
   mFileServerIp:String, mFileServerPort:int, mSessionCode:String, mReason:String, mPosition, mFiles:[TransferFileInfo] }`
`TransferFileInfo` : `mFileName, mFileSize, mFileMd5, mFileUri, mImgBase64`.
Codes `mCmd` (vérifiés dans le bytecode) :
| cmd | nom | sens | traitement tél |
|---|---|---|---|
| 1001 | SEND_FILE_PREVIEW_TO_PC / requête liste | PC→tél (avec `mXSite/mYSite` = point écran cliqué) | appelle `ISynergyFileTransferCallback.onGetFileInfo(FilePosition)` → remplit `mFileslist` → répond **1002** avec `mFileType/mFileNum/mFiles` |
| 1002 | SEND_FILE_PREVIEW_TO_PC_DONE | tél→PC | réponse liste |
| 1003 | SEND_FILE_PREVIEW_TO_PC_FAIL | tél | échec |
| 1004 | SEND_FILE_TO_PC | tél→PC | `FileTransferManager.startSendFileToPc(mFileslist)` 0x3c79a8 (+ ICDF) |
| 1005 | SEND_FILE_TO_PC_CANCEL | PC→tél | `FileTransferManager.sendFileToPcCancel(sessionCode)` (scène 15) |
| 1006 | SEND_FILE_TO_PC_DONE | PC→tél | `IcdfManager.stopFileTransferLoadingDialog()` |
| 2001 | SEND_FILE_TO_PHONE | PC→tél (`mFileServerIp`, `mFileServerPort`, `mFiles[0]`) | `FileServiceUtils.setAllFileCount/setIsAllFileReceivedFlag/setPhysicalPoint`, puis `FileTransferManager.startReceiveFileFromPc(ip, port, TransferFileInfo)` 0x3c7904 → `IcdfManager.receiveFile(Fileservice$FileInfo{filepath,length,uri})` |
| 2002 | SEND_FILE_TO_PHONE_CANCEL | PC→tél | `FileTransferManager.sendFileToPhoneCancel(sessionCode)` → `IcdfManager.cancelFileTransferAndCleanFile()` |
| 2003 | SEND_FILE_TO_PHONE_DONE | PC→tél | — |
| 3001/3002/3003 | PLAY_FILE_ON_PC / _CANCEL / _DONE | tél→PC | `FileTransferManager.startOpenFileOnPc(FileInfo)` → `IcdfManager.writeFile` ; `SynergyCmd.TYPE_CMD_FILE_OPEN` |
| — | `SynergyCmd.TYPE_CMD_FILE_TRANSFER_MODE` body `"enter"`/`"exit"` | tél→PC | `PCSynergyConnection` (sendSynergyCmd du mode) ; `TYPE_CMD_FILE_PC_BACKUP`, `TYPE_CMD_IS_SEND_FILE_TO_PC` |

**(b) Drag & MaterialFlow (databus)** — sens tél→PC principalement :
- Tél→PC : `MaterialTransferDataBusScene` (`synergy.wisetransfer.fileservice.scene`) `materialTransfer` 0x3c8a8c, `publishData` 0x3c8d8c :
  `DataBusMessage{key: Config.DATABUS_MATERIALFLOW="MaterialFlow", value: JSON}` sur `Oplus_PcConnect` (et `Oplus_PadConnect`) ;
  variante rapide `DATABUS_MATERIALFLOW_QUICK="MaterialFlow_Quick"` (miniatures 160px/qualité 35, images <128 o),
  `MaterialFlow_DeleteFile`, `MaterialFlow_InitIcdf`, `MaterialFlow_TriggerFinal`, `MaterialFlow_Quick`, `Notice_MaterialFlow`.
  Drag : `SynergyCmd.TYPE_CMD_DRAG_FILE_TO_PC_START="startdragfile"` / `TYPE_CMD_DRAG_FILE_TO_PC_STOP="enddragfile"`.
  Annulation : valeur `"1005"` (`CANCEL`) ou `TYPE_CMD_DRAG_FILE_TO_PC_STOP` → `DataBusSubscriberBroadcastReceiver.dbsDealMaterialFlow`.
- PC→tél (push) : scène 26 `SCENE_TYPE_MATERIAL_TRANSFER` (`CastSceneDispatchCode`), puis ICDF `FileService`
  (`wisetransfer.fileservice.icdf.FileServiceImpl/FileServiceConsumerImpl/FileServiceManager`),
  `SendFileManager` (`setIsPcSendingToPhone`, `setDataList`, `setCancelState`), `FileServiceHelper`.
- Icdf : clés `DATABUS_CLIPBOARD_INIT="Init"`, `..._READY="Ready"`, `..._FILE_INIT="Init_File"`, `..._FILE_READY="Ready_File"`,
  `..._P2P_CONNECT_INIT="Init_P2P_CONNECT"`, `..._P2P_CONNECT_READY="Ready_P2P_CONNECT"`, `..._P2P_CONNECT_FAILED="Failed_P2P_CONNECT"`,
  `DISCONNECT_P2P` ; `FileShareEngineService.ICDF_STATUS="IcdfStatus"`, `P2P_STATUS="P2PStatus"`, `WLAN_STATUS="WlanStatus"`,
  `TASK_TYPE="TaskType"`; tâches : `ACROSS_DEVICE_CLIPBOARD`, `NO_SENSE_CAST`, `P2P_CONNECT_BY_MATERIAL_FLOW`, `P2P_CONNECT_BY_RELAY`,
  `P2P_CONNECT_BY_START_MIRROR`, `WLAN_CONNECT_BY_MATERIAL_FLOW`, `RELAY_SOURCE_CLICK`.
- Répertoire : `FileShareEngineService.MATERIALFLOW_PATH="path"` ; `FileTransferManager` (filetransfer) gère la dialog de progression.
- **Sens** : la navigation (1001/1002) et le push PC→tél (2001) sont **initiés par le PC** ; le tél peut initier 1004 (fichier→PC) et 3001 (ouvrir sur PC).

### 2.5 Presse-papiers (bidirectionnel)
- **Topic** `Oplus_PcConnect` (+ `Oplus_MacConnect`, `Oplus_PadConnect`, `Oplus_LinkerConnect`), clés :
  `DATABUS_CLIPBOARD_DATA="clipboard_data"`, `DATABUS_CLIPBOARD_DATA_STATE="clipboard_data_state"`,
  `DATABUS_CLIPBOARD_ACTIVE="clipboard_state_active"`, `DATABUS_CLIPBOARD_STATE_FIRST="clipboard_state_first_time"`,
  et `FileShareEngineService.ICDF_STATUS="IcdfStatus"` (utilisée par `ClipBoardDataBusScene.publishClipMsg` 0x3c0ac4).
- **Scène tél** : `com.oplus.linker.synergy.wisetransfer.clipboard.scene.ClipBoardDataBusScene` (topics `mPadTopic/mPcTopic/mMacTopic/mOPTopic/mOPtoPhoneTopic`),
  `sendClipToRemote` 0x3c0ea8, `sendClipboardData` 0x3c0f10 ; `ClipboardFileDataBusScene` (fichiers/images du clipboard, ICDF + P2P) ;
  `ClipboardFileManager`, `ClipBoardServiceImpl/ClipBoardServiceConsumer`, `ClipboardProvider`, `ClipboardDialog*` (UI de consentement).
- **Format** `ClipboardBean` : `{crossdeviceClipboardVersion, source, data}` ; source ∈ `phone|windows|macos|pad|pc_on_pad`
  (`Config.CLIPBOARD_SOURCE_*`) ; `DataBean` : `{text:{content,encoding}, html:String, htmlData:{content,charset,htmlVersion}, image:String, files:String}` ;
  `ClipInfoBean` : `{clipState, deviceType, source, version}`.
- **Sens** : bidirectionnel ; le tél publie quand le presse-papiers local change (`ClipBoardUtil.isClipDataRepeat()` évite les boucles) ;
  le PC pousse via `clipboard_data`. Les grosses images/fichiers passent par ICDF (`Init_File/Ready_File` + P2P).
- **Scènes associées** (`SceneDispatchCode`, `synergy.bus.scene`) : 16 CLIPBOARD_STATUS, 19 COPY_TO_CLIP, 27/28 INIT_FROM_REMOTE(_METIS),
  29 INIT_READY_TO_PUBLISH, 30 READY, 31 CLEAR_CLIPBOARD, 37 PASS_CURRENT_CLIP, 70 OPEN_FILE, 71..77 (transfert/P2P),
  90/91/92/93 (SEND_DATA / STATE_DATA / SEND_DATA_PAD / PC_STATE_DATA).
- **Commande du canal B** : `SynergyCmd.TYPE_CMD_CLIPBOARD_STATUS="clipboardstatus"`.

### 2.6 Audio
- **Mirroring tél→PC (son du tél sur le PC)** : HeyCast `com.oplus.cast.engine.impl.odmf.audio.capture` + ODMF display capture ;
  côté OPSynergy `com.oplus.linker.synergy.wisecast.PadAudioOutputPolicyController`, `CastSceneImpl` (`checkCastDevice`,
  `isEarPhoneDevice`, `callBackOuterAudioPath` 0x26e038), `AudioProtos.AudioMsg` (`com.oplus.synergy.AudioProtos`,
  champs `CustomData`) — proto compilé mais **aucun appelant visible dans OPSynergy** (utilisé par le natif HeyCast/odmf).
  Liste d'apps première init audio : `assets/default_synergy_pc_first_init_audio_list.xml` (抖音/快手/腾讯视频… → `isFirstInitAudio`).
- **Audio PC→tél (écran étendu)** : `com.oplus.sink.SinkManager` (callbacks `onAudioInitialized/onAudioDataReceived`, `setVolume`) ;
  ExpandMessage `pc_audio_mode` : `audio_output_pc` | `audio_output_android` (`ExpandSceneManager.handleReceiveData` cas -264606152).
- **Audio d'appel (VDC = virtual device consumer)** — routage du son d'appel vers le PC via canal B :
  `SynergyCmd.TYPE_CMD_VDC_AUDIO_ENABLE="vdc_audio_enable"` / `TYPE_CMD_VDC_AUDIO_DISABLE="vdc_audio_disable"` →
  `PCSynergyReceive` (répond `TYPE_INFO_VDC_AUDIO_DISABLE_RESULT` / `..._ENABLE_RESULT` / `TYPE_INFO_VDC_AUDIO_DEVICE_INFO`) ;
  `com.oplus.linker.synergy.wisetransfer.vdc.VirtualDeviceConsumer` (`switchAudioDeviceToPC`, `followOperationalAudioDevice`,
  `CustomAudioDeviceCallback`), `PcPanelAudioManger` (`switchAudio(boolean)`), `OcastInCallManager`, `InterruptManager`, `InCallScene`.
  Le tél annonce `TYPE_INFO_VDC_AUDIO_ENABLE_RESULT_NOTIFICATION` / `..._DISABLE_RESULT_NOTIFICATION` (écoutés par `InCallScene`).
- **Commande dédiée** `SynergyCmd.TYPE_CMD_VDC_AUDIO_*` ; scène `SCENE_TYPE_PHONE_WITCH_AUDIO_PATH = 63`.

### 2.7 Notifications (tél→PC) — état réel
- **Aucun `NotificationListenerService` OPSynergy/AF actif** (vérifié live, liste ci-dessus). OPSynergy ne déclare que
  `com.oplus.linker/.feature.ios.client.connection.notification.IosNotificationListenerService` (client iPhone) ;
  `com.heytap.accessory` n'a que des receivers de clic (`NotificationClickReceiver`, `FnNasNotificationReceiver`).
- **Ce qui existe pour le PC** :
  - `com.oplus.linker.synergy.wisetransfer.verificationcode.VerificationCodeScene.getVerificationCode(Bundle)` 0x353168 :
    publie sur `Oplus_PcConnect` **et** `Oplus_MacConnect`, `DataBusMessage{key: Config.DATABUS_MERIFICATIONCODE="VerificationCode",
    value: {verification_code, message_title, sms_content, appName}}` ; **gardé par** `ConnectPCUtil.getPcNoticeSwitchState(ctx)`
    (interrupteur « 跨端通知同步 » = `provider_notice_sync_switch`). Appelé depuis `CastSceneManager.execute` (scène 25).
  - Interrupteurs / états : `NoticeStateChangeHelper.updateToPcDeviceNoticeState`, `updateToPcDeviceNoticeState`
    (`Oplus_PcConnect`), `updatePeerDeviceNoticeState` (`Oplus_PadConnect`), `updateToPcDeviceClipboardState` ;
    `Config.DATABUS_MESSAGE_KEY_PHONE_NOTICE_STATUS="phoneUserNoticeStatus"`,
    `DATABUS_MESSAGE_KEY_REQUEST_PHONE_NOTICE="requestPhoneUserNoticeStatus"`, `..._PAD_NOTICE_STATUS="padUserNoticeStatus"`,
    `DATABUS_NOTICE_CROSS_DEVICE="Notice_CrossDevice"`, `Notice_ClipBoard`, `Notice_MaterialFlow`, `Notice_AppRelay`
    (dialogues de consentement → `DialogActivity`), `ACTION_PC_NOTICE_TOGGLE_STATE="oplus.intent.action.synergy.notice.state"`.
  - `com.oplus.linker.appfunction.providers.MultiScreenStateProvider` : état `pc_sync_notification` (appfunction/OAF).
- **Conséquence** : côté tél, « notifications » = **code de vérification SMS uniquement** (+ états d'interrupteur).
  Il n'y a pas de flux Notification → PC sur ce firmware, sauf via une app tierce (ex. `com.microsoft.appmanager` présent sur ce tél, hors O+ Connect).

### 2.8 Écran étendu / multi-écran + contrôle du PC à distance (« phone controls PC »)
- **Topic** `Oplus_ExpandCast` key `ex_ability_sync` → `ExpandSceneManager.execute(int, ExpandMessage)` 0x28b4f4,
  `ExpandDbsReceiver.onReceive` 0x2814dc ; réception → `handleReceiveData(msg_cmd, msg_body)` 0x28b5d8.
  `msg_cmd` (= clé) traités : `pc_device_info` (JSON `ExpandSync` : `remote_device_type, local_device_type, local_ip,
  remote_device_ip, local_device_name, remote_device_name, mode (EXPAND_ABILITY_EXPAND_MODE=1 / MIRROR_MODE=2), rotation_type
  (HORIZONTAL=0/VERTICAL=1), screen_width, screen_height, screen_ratio, screen_setting, audio_output, connection_type, version, ...`),
  `pc_audio_mode`, `pc_display_config_changed`, `pc_general_track`, `pc_auth_ready`, `pc_close_extend_window`,
  `pc_windows_screen_locked` / `pc_windows_screen_unlock`, `android_device_info`, `connect_type`, `connect_type_info`, `type` (fold).
- **Tél** : sur `pc_device_info` → `handleSyncData`, `WindowController.launchExpandWindow(ctx)`, `initClientWithRetry`,
  `ExpandMessageManager.sendCastParameters()` ; fenêtre flottante `com.oplus.linker.pc.expand.window.{ExpandWindow,WindowController,
  CustomSurfaceView,DraggableFloatingBall}`, `ExpandFluidCloud*` (capsule) ; `ExpandCoreService` (binder).
- **Le tél affiche et pilote le PC** : `com.oplus.sink.SinkManager.createSinkClient` → sessions **UIBC** (`com.oplus.sink.uibc.PcExtDisplayUibcSession`) ;
  entrée inverse : `com.oplus.linker.pc.expand.reverse` :
  `CommonReverseControl` (`handleMouseEvent` 0x28784c, `handleTouchEvent` 0x287f6c, `handleStylusEvent`, `handleOnTouchEvent`,
  `sendSingleFingerTouchEvent` 0x2883f4, `sendSingleFingerSwipeEvent`, transform coords → `SinkManager.sendMouseEvent/sendTouchEvent/sendScrollEvent`),
  `KeyBoardReverseControl` (clavier), `StylusControlManager`/`StylusNetworkShowManager` (stylet).
  `init()` : `Action_MacConnect`/`ConnectionImpl` (com.oplus.linker.pc.expand.util.ConnectionImpl, `ConnectionType`, `LinkType`) ;
  fin : `ExpandSceneManager.releaseExpand()` 0x28c078 → `ExpandDataBusImpl.unregisterDataBusByTopic("Oplus_ExpandCast")` ;
  `initExpand()` 0x28be7c, `startMirror()` 0x28c118, `stopExpand(rtspPort)` 0x28c150, `stopMirror(rtspPort)` 0x28c1fc (le port RTSP vient de la session HeyCast).
- **Sens** : PC envoie `ex_ability_sync` (souvent après accord) ; le tél ouvre la fenêtre ; ensuite média PC→tél (Sink) et entrée tél→PC (Sink/UIBC).
- **Caveat** : `com.oplus.remotecontrol` (app OPPO « 远程协助 », cible `RemoteControlActivity`) est référencé par OPSynergy
  (`com.oplus.linker.entrance.scan.helper.RemoteControlHelper`, `datalayer/remotecontrol/RCRepositoryDelegate`) **mais n'est pas installé** ici
  (`pm list packages` ne le montre pas) — ne pas confondre avec le contrôle inverse de l'écran étendu.

### 2.9 Appels / SMS
- **Appels tél→PC** : `com.oplus.linker.synergy.wisetransfer.vdc.InCallScene`
  (`dealWithIncomingCall` 0x3cb2f4, `sendIncallInfo` 0x3cbcb0, `listenIncallInfo`, `listenVDCState`, `listenAudioModeState`) ;
  source côté tél : `com.oplus.synergy.service.SynergyCoreService` (`dealwithIncallInfo`, `parseBundle`,
  action `com.oplus.synergy.action.synergy_4caller` = `Config.ACTION_PC_CALL_INFO`, extras `callState`, `callerDisplayName`,
  `callId`, `number`, `isCdmaDialing`), `com.oplus.callcastscreen.common.call.ParcelableCall` ;
  scène 4 `SCENE_TYPE_INCOMING_CALL`, 80 `OCAST_INCOMING_CALL`, 81 `MAC_INCALL_UI_REPLY`.
- **Commandes PC→tél (canal B `key_events`/`KeyEventCmdBody{mType, mKeyName}`)** :
  `SynergyCmd.KEY_CMD_PHONE_ACCEPT="synergy_accept_phone"` (→ `dealPhoneAccept` : `TelecomManager.acceptRingingCall(0|aucun)` +
  `VirtualDeviceConsumer.switchAudioDeviceToPC`/`followOperationalAudioDevice` pour router l'audio),
  `KEY_CMD_PHONE_END_CALL="synergy_end_phone"` (→ `TelecomManager.endCall()`, réponse `TYPE_INFO_PHONE_END_CALL_RESULT`),
  `KEY_CMD_PHONE_IGNORE="synergy_ignore_phone"` (→ `TelecomManager.silenceRinger()`),
  `KEY_CMD_SMS_RESPOND="synergy_respond_via_message"` (ouvre `oplus.intent.action.SHOW_RESPONSE_SMS` / `PrivilegedInCallActivity`).
- **Capacité** : `SynergyCmd.TYPE_CMD_SEND_PC_TEL_SUPPORT="is_pc_tel_support"` + `Util.isPCTelSupport()` ; `KEY_CMD_NEED_PRIVACY_TOAST`.
- **SMS** : pas de service SMS dédié PC ; seul le **code de vérification** (2.7) part vers le PC, et la **réponse par SMS** d'un appel
  entrant passe par l'UI téléphone. `feature.ios.client.*` (`SmsSharingFragment`, `CallSharing`, `SyncIncomingCallDialog`) = client iPhone, pas PC.

### 2.10 Hotspot / partage de réseau
- **Côté PC (carte appareil)** : `PadPanelDataBusHelper` : `SHARE_NETWORK="share_network"`, `SHARE_NETWORK_ENABLE="share_network_enable"`,
  `PROPERTY_SHARE_NETWORK_STATUS_FOR_CARD="share_network_for_card"`, `PHONE_AP_STATUS="phone_ap_status"`,
  `RECOVER_PHONE_NETWORK_STATUS`, `RECOVER_PAD_NETWORK_SETTING_STATUS`, `PHONE_P2P_STATUS`, `PHONE_SEND_P2P_STATUS`.
  `PcCastEngineService.handleCtrlDevice` 0x2eb4f8 → `handleShareNetworkStatusControl(deviceId, value)` ;
  `updateShareNetworkStatusForCard` / `…Sync` ; `QuickActionsUtils$ShareNetworkProperties/$ShareNetworkStatusResult`.
- **Topics** `DbsConstants.OPLUS_WIFI_APCONNECT="Oplus_Wifi_ApConnect"` / `OPLUS_WIFI_ONETSHARE="Oplus_Wifi_NetShare"` :
  définis mais **aucun producteur/consommateur dans OPSynergy** (traités par le framework système OneT/Connectivity + `com.oplus.sau`/MyDevices).
- **Feature « 通信共享 »** (partage réseau mobile, appels, SMS, localisation) : déclarée comme provider de capacités
  (`assets/provider_communication_share/capabilities.json`, `…/provider_content_sync` pour le presse-papiers) mais son UI/impl est
  côté assistant (API content provider `com.oplus.linker.synergy.provider.speechactive`, méthodes `api_communication_share`,
  `api_screen_mirror_page`, etc.). Interrupteurs téléphone : `synergy_notice_sync_setting/open/close` (strings),
  `pc_notice_toggle`, `ACTION_PC_*_TOGGLE_STATE` (`oplus.intent.action.synergy.{clipboard,notice,collaboration,app.relay,cross.file,picture.relay}.state`).
- **Conclusion** : partage d'AP/hotspot piloté exclusivement par la carte/panneau du PC via les propriétés `share_network*` ;
  pas de bascule hotspot par databus `Oplus_Wifi_*` dans OPSynergy.

### 2.11 Notes
- Pas de service de synchronisation de notes PC dans OPSynergy. L'app tél est `com.coloros.note` (installée sur ce tél).
  OPSynergy référence `com.coloros.note` uniquement via le pipeline de partage/drag :
  `com.oplus.interconnect.launchapp.NoteProtocolShareKt` (`isNoteProtocolShare`, `isNoteProtocolContent`,
  `PACKAGE_COLOROS_NOTE`, `PACKAGE_ONEPLUS_NOTE`) + `com.oplus.interconnect.share.sdk` + `CrossAbilityRouter` (drag cross).
- Donc : une note se « partage » vers le PC comme n'importe quel contenu partagé (OShare/drag/ICDF), sans topic dédié.

### 2.12 Recherche
- Aucune recherche PC→tél. Côté tél : indexation de réglages pour la recherche système :
  `com.oplus.linker.search.LinkerSearchIndexablesProvider`, `com.oplus.linker.synergy.search.PcConnectionSearchIndexContributor`,
  `com.oplus.linker.entrance.search.EntranceSearchIndexContributor`, `com.oplus.linker.synergy.settingscast.search.TvCastSearchIndexContributor`.
- `SCENE_TYPE_MAC_SEARCH = 54` existe dans `SceneDispatchCode` (recherche côté Mac, non utilisée pour PC ici).

### 2.13 Divers connexes présents côté tél (utiles pour l'ingénierie Linux)
- **Datalogic / contrats de pairing & SCP** : AF (`com.heytap.accessory`) : `com.oplus.pantaconnect.pair.*` (`scp`, `nego`, `packet`,
  `keygenerator`, `persistence`), `com.oplus.pantaconnect.ukey2.{client,server}`, `com.oplus.pantaconnect.scp.*`,
  `com.oplus.pantaconnect.datatrans.scp` ; topics `Oplus_*` portés par `com.oplus.pantaconnect.sdk.extensions.*`.
- **Relais d'app / handoff TV** : `com.oplus.synergy.linkmanager.LinkManager` (topics `Oplus_HeySynergy_*`),
  `com.oplus.linker.synergy.castengine.RelayAppManager`, `PageAppRelayFragment`/`RelayAppPreference`,
  `SynergyCmd.TYPE_CMD_START_RELAY` → scène 48.
- **Capteurs/proximité NFC & QR (déclencheurs de connexion)** : `com.oplus.linker.plugin.devicediscovery.*`
  (`DeviceSearchingManager`, `OPPOSearchImpl`, `WFDSearchImpl`, `LeBoSearchImpl`), `com.oplus.interconnect.nfc.*`,
  `ACTION_NFC_FAST_DISCOVERED`, `TYPE_TRIGGER_*` (`Config.BIT_TRIGGER_TYPE_*`).
- **SynergyCore / services transverses** : `com.oplus.synergy.service.SynergyCoreService` (dispatch des actions
  `com.oplus.synergy.action.*` : `synergy_4caller`, `synergy_4oaf`, `synergy_4wxcall`, `command`, `synergy_main`…),
  `PCSynergyConnection`/`PCSynergyFactory` (canal B), `SdkSwitchCastService`, `HandOffEngineService`, `RelayService`.
- **Sécurité/ports** : `Config.DEFAULT_SYNERGY_PORT_FOR_PC="8080"`, `DEFAULT_SYNERGY_PORT_FOR_PAD="8792"`,
  `DEFAULT_SYNERGY_PORT_FOR_TV="8892"`, `CAST_PORT_MIRROR=7236`, KMS `DEFAULT_KMS_SOCKET_PORT=36931`,
  `CastSocketConstants.CLIENT_CONNECT_TIMEOUT_MS=5000`, `CLIENT_CONNECT_RETRY_COUNT=1` ;
  crypto socket KMS : `com.oplus.linker.pc.cast.socket.MessageCrypto` (`DecryptResult`, `PeerEncryptionValidationResult`),
  `setSessionEncryptionParams(user, pwd)` 0x2b1d6c/…, `randomPwd` fourni par le PC dans `input_service`.
- **Modalités d'activation générique (UI tél)** : quasiment tout est piloté par l'app PC → aucune action UI tél requise **sauf**
  (a) le dialogue d'autorisation de capture d'écran (`CastScreenAuthorize` / `CastScreenRecordAuthorize`, scènes 34/35),
  (b) les dialogues de consentement (`Notice_*` → `DialogActivity`), (c) l'IME synergy (bascule d'IME si l'IME courant le nécessite,
  `InputMethodMonitor.needSynergyImePathForCurrentIme`).

---

## 3. Format des trames clés (récap pour reconstruction PC)

```
# Databus (AF SDK Topic::create(name), publish(jsonString)) ; réception tél = broadcast:
#   action  com.oplus.onet.DBS_STATIC_SUBSCRIBER
#   extra   key_broadcast_event = "state_msg_received"
#   bundle  key_broadcast_bundle { key_topic_name, key_msg_payload, key_from_device }
#   (DbsConstants: KEY_BROADCAST_BUNDLE/KEY_BROADCAST_EVENT/KEY_TOPIC_NAME/KEY_MSG_PAYLOAD/KEY_FROM_DEVICE, STATE_MSG_RECEIVED)
payload générique = DataBusMessage JSON { key, value, type, deviceId, ratioX, ratioY }

Oplus_Cast:
  { "key": "mirage_start"|"mirage_stop"|"key_events"|"input_service"|"pc_control"|"cast_ability_sync",
    "value": CastMessage JSON {msg_type,msg_cmd,msg_body,msg_value,client_id} }
  key_events (23)   : msg_body = texte à committer (IME)
  input_service (61): msg_body = {"event_type":"connect"|"window_switch","kms_socket_port":N,"local_ip":"","display_id":N,"randomPwd":"","testData":""}
  pc_control (60)   : bascule IME synergy (fallback)
Oplus_ExpandCast:
  { "key":"ex_ability_sync", "value": ExpandMessage JSON {msg_type,msg_cmd,msg_body,msg_value,client_id} }
  msg_cmd ∈ pc_device_info|pc_audio_mode|pc_display_config_changed|pc_general_track|pc_auth_ready|pc_close_extend_window|
            pc_windows_screen_locked|pc_windows_screen_unlock|android_device_info|connect_type|connect_type_info|type
Oplus_KeyMouseLink:  key ∈ {kms_ability_sync, pcCrossConnectInfo, pc_device_info, android_device_info, androidScreenInfo,
                             pcMonitorEnableInfo, pcEffectShowInfo/MoveInfo/HideInfo, screenOn, width, height, type}
Oplus_PcConnect:  key ∈ {clipboard_data, clipboard_data_state, clipboard_state_active, clipboard_state_first_time,
                          MaterialFlow, MaterialFlow_Quick, MaterialFlow_DeleteFile, MaterialFlow_InitIcdf,
                          VerificationCode, IcdfStatus, Init, Ready, Init_File, Ready_File, Init_P2P_CONNECT, Ready_P2P_CONNECT,
                          Failed_P2P_CONNECT, DISCONNECT_P2P, QueryPcVersion/ResPcVersion, ResP2pOccupyStatus,
                          ResScreenOperationStatus, OneSpacePcStartMirror, OneSpacePcStopRelay,
                          phoneUserNoticeStatus, phone_notice_status, cast_status_for_card, share_network*, ...}
Canal B (SynergyCmd JSON, PCSynergyConnection/PCSynergyService):
  { type: <SynergyCmd.TYPE_CMD_*>, body: <SynergyCmdBody|string>, value: int }  (réponse: SynergyInfo {type: TYPE_INFO_*})
  ex. file_transfer + FileTransferCmdBody, key_events + KeyEventCmdBody{mType,mKeyName}, start_mirror,
      open_mirage_window[-by_phone] (value=port, body=pkg), vdc_audio_enable/disable, clipboardstatus, screen_status, disconnect
Socket KMS (tcp, défaut 36931, params dans input_service): messages MessageProtocol chiffrés MessageCrypto (mot de passe session)
Sink/UIBC (natif com.oplus.sink) : createSinkClient/startClient(ip,port,...) ; send{Key,Mouse,Touch,Pen,Scroll}Event(id, ...)
```

## 4. Vérifications réelles effectuées (lecture seule, tél branché)
- `aapt dump badging` des 4 APK → packages/versions ci-dessus.
- `dumpsys activity services` → services listés en tête (OPSynergy + AF).
- `dumpsys package com.oplus.linker` → résolveurs de services : `PcCastEngineService` (perm `com.oplus.synergy.permission.ENGINE`),
  `CastEngineService`, `ExpandCoreService`, `CastCoreService`, `KmsCoreService` (action `com.oplus.linker.keymouselink.action.KmsCoreService`),
  `PcSynergyService` (action `com.oplus.synergy.action.PcSynergyService`), `FileShareEngineService`, `SynergyCoreService`,
  `InterconnectService`, `TapShareAgentService`, `OneTapService`, `HealthConnectService`, `RelayService`, `HandOffEngineService`,
  `DeepConnectCoreService`, `DragCoreService`, `SynapticTrustAgentService` (mac), `IosNotificationListenerService`,
  `NfcUIService`, `TVService`, `TVTileService`, `SynergyTileService`, `SdkSwitchCastService`, `ShortCutCastService`.
- `settings get secure enabled_notification_listeners` → aucun `com.oplus.linker` / `com.heytap.accessory` (cf. 2.7).
- `pm list packages` → `com.coloros.note`, `com.coloros.oshare`, `com.oplus.cast`, `com.oplus.linker`, `com.heytap.accessory`,
  `com.heytap.mydevices` présents ; `com.oplus.remotecontrol` **absent**.
- `ps -A` → `com.oplus.linker` (3427) + `:app` (4537), `com.heytap.accessory` (11804) + `.Plugin` (21973), `com.oplus.cast` (1839),
  `com.heytap.mydevices` (+ `:cards`).
- Note : logcat récent ne contient pas de trafic databus (pas de session PC active lors de l'analyse) — pas de session live rejouée
  (interdiction de piloter l'UI/les services dans cette tâche).

## 5. Points d'incertitude / à confronter avec T21 (Windows) et T23 (pile Linux)
1. **Notifications tél→PC** : rien côté tél (pas de listener). Vérifier côté Windows si l'app 16.0.33 affiche des notifications
   et par quel canal (probablement inexistant pour PC, ou via `VerificationCode` seulement).
2. **Port/canal B** : le port "8080" est une constante mais le transport réel (WebSocket/TCP) est ouvert par AF ; à corréler avec
   ce que le PC Windows 16.0.33 attend (`PCSynergyService` / `com.oplus.synergy.action.PcSynergyService`).
3. **Format exact des messages KMS socket** (`MessageProtocol`/`MessageCrypto`) : non extrait en détail ici (classes localisées,
   offsets 0x2b19b4+ ; à décompiler si le PC Linux doit parler KMS).
4. **Oplus_Wifi_ApConnect / Oplus_Wifi_NetShare** : aucune trace d'usage dans OPSynergy → à chercher dans `com.oplus.sau` / framework.
5. **Audio cast** : le proto `AudioProtos` n'est pas utilisé par du code Java OPSynergy → géré par HeyCast natif
   (`com.oplus.cast.engine.impl.odmf.audio.capture`) ; l'implémentation réelle est dans les `.so` du module HeyCast/AF.
