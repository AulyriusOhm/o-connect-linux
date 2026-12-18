# T21 — Inventaire fonctionnel exhaustif et priorisé de l'app Windows O+ Connect 16.0.33

Sources (lecture seule, rien modifié dans le dépôt, ni adb ni service lancé) :
`/tmp/ui16_src/src` = renderer Vue + common 16.0.33 désassemblé (`main.js`, `App.vue`, `render/**`,
`common/**`, `main/**`), `docs/REVERSE-LAN-16.md`, `docs/ARCHITECTURE.md`, `docs/CONTRATS-DSP.md`,
complété par les livrables déjà sur disque : `/tmp/ui_map.md` (T11 accueil/cast), `/tmp/cast_map.md`
(T12 miroir), `/tmp/oobkey_map.md` + `/tmp/oobkey_client17.md` (T17/T20 SCP/OOBKEY 17.x).

Note de nommage : dans tout ce document, `R:` = `/tmp/ui16_src/src/render`, `C:` = `/tmp/ui16_src/src/common`,
`S:` = `/tmp/ui16_src/src`. Les chemins `background.js@…` (main process) viennent de T11/T12 et
`docs/REVERSE-LAN-16.md` (le main n'est pas dans `/tmp/ui16_src`, seul le renderer/common l'est).

---

## 0. Vue d'ensemble : processus, canaux, services locaux

L'app Windows 16.0.33 = **1 main Electron (background.js)** + **N fenêtres renderer** (Vue 3 + Vuex +
Element/gcommon-ui) + **4 back-ends locaux** joints par HTTP sur pipe/socket Unix et par flux
d'événements (voir `docs/ARCHITECTURE.md` §« Découpage officiel ») :

| Back-end | URL pipe (win) | URL socket (mac/linux) | Scope HTTP | Rôle |
|---|---|---|---|---|
| `dsp-service` (`daemon/devicespace.exe`) | `\\.\pipe\dspipc` → `/dspipc` | `/tmp/oplus-dsp-ipc` | `scope=1`, `2`, `9`, `10` | découverte, connexion EPI/SCP, databus, comptes, notif/perm |
| `dsp-service` événements | `\\.\pipe\dspevent` → `/dspevent` | `/tmp/oplus-dsp-event` | — | `connect_callback`, `databus_callback`, `onAgentFound/Lost`, `onPeerDeviceInfoChanged`, `bind_service`, `account_status`, `child_process_callback`… |
| `cast-service` (`app_process/cast_service/phoneCast.exe`) | `\\.\pipe\castipc` → `/castipc` | `/tmp/oplus-cast-ipc` | `scope=1` | session ODMF/WebRTC, fenêtre de miroir, `/start_mirror`, `/change_*`, `/stop_mirror` |
| `cast-service` événements | `\\.\pipe\castevent` → `/castevent` | `/tmp/oplus-cast-event` | — | `cast_callback` (`cast_service_enable`, `onCastSuccess`, `onImageQualityChanged`, `onAudioOutputChanged`, `onShowFrontWindows`, `onFailed`, `onCastEnd`…) |
| **`rc-service` (contrôle à distance PC)** | `\\.\pipe\dsprcipc` → `/dsprcipc` ; `\\.\pipe\dsprcuiipc` → `/dsprcuiipc` | `/tmp/dsprc-ipc` ; `''` | **`scope=5`** | téléphone→PC (remote control), historique, transferts RC, audio RC, lock screen |
| serveur HTTP local du main | `http://localhost:<port>/thumbnail/...` | idem | — | miniatures images/vidéos (port poussé au renderer) |

Citations : `C:common/appinfo/index.js:251-257` (`getDspUrl`), `:262-268` (`getRcUrl`),
`:272-280` (`getCastUrl`), `:284-290` (`getRcUiUrl`), `:305-325` (flag env test compte) ;
`docs/ARCHITECTURE.md` §Découpage, `docs/REVERSE-LAN-16.md` §4.1-4.4.

**Côté renderer**, deux familles de canaux coexistent :
1. `ipcManager` (bridge `R:render/bridge/ipcmanager/index.js` → `C:common/ipcmanager/IpcRender.js`,
   table d'événements `C:common/ipcmanager/IpcChannel.js` 668 l. : `IpcSystemType`, `PartitionName`,
   `MiniWindowEventType` L24-57, `LoginEventType` L60-76, `PermissionEventType` L79-89,
   `settingsEventType` L92-124, `PicturePreviewWindowEventType` L127-136,
   `VideoPreviewWindowEventType` L139-145, `CrossFileChannelType` L148-179, `CrossFileServerType` L182-184,
   `AiSearchServerType` L187-196, `Disconnect` L199-201, `UpdatedFileStatus` L204-221,
   `PathSettingEventType` L224-231, `RemoteControlOpenMiniWindowEventType` L234-241, `RightClickType` L244-246,
   `RemoteControlDeviceEventType` L248-257, `RemoteControlConnectEventType` L260-279,
   `ConnectionEventType` L282-337, `LatestFilesType` L339-346, `RECENT_FILE_METHODS` L348-355,
   `RemoteControlSettingsEventType` L357-360, `DragDropClipboardEventType` L363-374, `UpdateEventType` L377-388,
   `FmTransferEvents` L390-447, `QuitEventType` L449-454, `NoteEventType` L456-479, `TabEventType` L481-483,
   `processEventType` L485-504, `PublicEventType` L506-521, `XiaobuEventType` L523-538,
   `FloatingBallEventType` L541-569, `httpserverType` L571-574, `AudioDriverEventType` L577-580,
   `MockEventType` L582-586, `DeviceEventType` L587-590, `SDKDeviceEventType` L593-602,
   `PhoneDataEventType` L605-612, `MessageBody` L616-648, `ScreenCastType` L650-654,
   `NotificationType` L656-669).
2. Les canaux « fenêtre » de `C:common/ipc/IpcChannel.js:4-13` : `main_login`, `render_welcome`,
   `mini_window`, `file_operation`, `picture_preview_window`, `drag_drop_clipboard`,
   `permission_guidance_window` + `MessageBody` (L63-95) + enums associés (L17-60).

**Répertoire exhaustif des endpoints HTTP appelés directement par le renderer** (aucun ne passe par le main) :

*`dsp-service` (via `getDspUrl()`)* : `/init` (scope 1), `/request_connection` (1),
`/cancel_connection` (1), `/accept_connection` (1), `/reject_connection` (1), `/stop_connection` (1),
`/discovery_query` (1), `/probe_devices` (1), `/enable_senseless_discovery` (1), `/get_qr_info` (1),
`/get_remote_device` (1), `/get_usb_device_list` (1), `/check_local_network_permission` (1),
`/publish_message` (1), `/update_senseless_toggle_status` (9), `/update_device_status` (9),
`/get_local_device` (2), `/statistics_record` (10), `/statistics_record_raw` (10).
Sources : `R:render/components/popup/connect/ConnectMainDialog.vue:317,556,659,857,953,1007,1033,1265,1378,1630,1777`,
`R:render/components/popup/connect/ConnectConfirm.vue:69,95`,
`R:render/components/popup/connect/ConnectErrorRetry.vue:90,122`,
`R:render/components/popup/connect/ConnectWaitPermission.vue:152`,
`R:render/components/popup/connect/usbCableConnection/UsbInfo.vue:49,154,206`, `Usbaffirm.vue:113,362`,
`UsbConnectWaitPermission.vue:42`, `R:render/views/interconnection/mydevice/index.vue:373,465,795,810,835`,
`R:render/views/home/index.vue:1861,2387,2645`, `R:render/util/registerDevicesHelper.js:107`,
`R:render/views/remotecontrol/index.vue:1010`, `R:render/views/remotecontrol/errorCode.js:59`,
`R:render/components/SettingSubpages/CastScreenSettings.vue:224`, `FunctionSettings.vue:131`, `RemoteControlSettings.vue:83`, `WinCrossScreenInterconnection.vue:131`,
`R:render/store/modules/castScreenState.js:645`, `R:render/util/KPIManager.js:15,76`,
`C:common/dcsreport/index.js`.

*`rc-service` (via `getRcUrl()`)* : `/rc_and_rf_event` (5), `/prevent_sleep_event` (5), `/set_audio` (5),
`/client_set_mute` (5), `/lock_screen` (5), `/get_system_version` (5), `/get_history_list` (5),
`/delete_history_list` (5), `/set_file_path` (1 sur le pipe rc), `/send_file` (5), `/retry_send_file` (5),
`/cancel_file_task` (5), `/check_file_task_status` (5), `/get_file_task_info` (5), `/ping_file_task` (5),
`/data_trans_session` (5), `/data_trans_session_encode` (5).
Sources : `R:render/views/home/index.vue:315,2249,2267,2281,2340`,
`R:render/views/remotecontrol/index.vue:564,917,959`,
`R:render/views/home/components/QuitConfirmDialog.vue:65`,
`R:render/views/remotecontrol/components/checkwindow.vue:98`,
`R:render/components/HistoricalConnection/index.vue:153,194`,
`R:render/components/MiniWindows/DragWindowRMC/index.vue:97,240,613,759,807,838,904,971,1052,1249,1728,2173,2646,2788,2855,3072,3109,3142,3211`,
`R:render/components/MiniWindows/RMCProgressor/download.vue:679,957,963`, `upload.vue:1627,1650,1819,1827`,
`R:render/components/RCConnectionFunction/PasswordConnection.vue:471`, `PasswordConnectionEurope.vue:217`,
`R:render/store/modules/remoteControl.js:146,158`.

*`cast-service`* : **jamais appelé par le renderer** — seul le main appelle `/start_mirror`, `/stop_mirror`,
`/stop_all_cast`, `/change_*` (voir §F06 et `docs/REVERSE-LAN-16.md` §4.3).

**Table des fenêtres Electron (routes hash, `R:render/router/index.js:12-147`)** :

| Route | Nom | Composant | Rôle |
|---|---|---|---|
| `/` | `welcome` | `R:render/views/welcome/index.vue` | 1er lancement / connexion |
| `/home` (enfant ``) | `interconnection` | `R:render/views/interconnection` | accueil « Mes appareils » |
| `/home/crossfile/list/:pageName/:folder?` | `crossfileList` | `R:render/views/crossFile/list.vue` | explorateur de fichiers du téléphone |
| `/home/crossfile/search/searchPage` | `searchPage` | `R:render/views/crossFile/search/SearchPage.vue` | résultats de recherche fichiers |
| `/home/aiSearch` | `aiSearch` | `R:render/views/aiSearch/index.vue` | recherche IA/fichiers multi-source |
| `/home/searchDetail` | `aiSearchDetail` | `R:render/views/aiSearchDetail/index.vue` | détail d'un résultat IA |
| `/home/note` | `note` | `R:render/views/note/index.vue` (non monté par le routeur, voir F10) | notes (webview) |
| `/home/screen` | `screen` | `R:render/views/screen/index.vue` | projection d'écran |
| `/home/remotecontrol` | `remotecontrol` | `R:render/views/remotecontrol/index.vue` | contrôle à distance du PC |
| `/home/settings` | `settings` | `R:render/views/settings/index.vue` | paramètres (dialogue) |
| `/home/uploaddownload` | `uploaddownload` | `R:render/views/uploaddownload/index.vue` | page **debug** (mock transfert, `Cmd/Ctrl+T`) |
| `/prewindows` | `prewindows` | `R:render/views/videopreviewwindow/video_preview_window.vue` | fenêtre de prévisualisation vidéo |
| `/picture_preview_window` | idem | `R:render/views/picturepreviewwindow/picture_preview_window.vue` | fenêtre d'aperçu image |
| `/minwindows` | `minwindows` | `R:render/views/miniwindow/index.vue` | mini-fenêtre flottante |
| `/hover_menu`, `/context_menu` | | `R:render/views/floatingball/components/*` | menus du floating ball (Xiaobu) |
| `/miniTips` | `UserElminiminiTipsTipsDialog` | `R:render/views/recentfilepromptswindow/mini_tips.vue` | toast « nouveaux fichiers » |
| `/xiaobuAssistant` | `xiaobu` | `R:render/views/xiaobuAssistant/index.vue` | assistant Breeno (webview) |
| `/Exitpopup`, `/UserElDialog` | | `R:render/components/popup/*` | popups fenêtre dédiée (déconnexion, logout) |
| `/test` | `test` | `R:render/views/test/index.vue` | page debug |
| `/about` | — | `R:render/views/about/index.vue` | fenêtre « À propos » (créée par le main) |

Garde de navigation : `R:render/router/index.js:155-185` (pas de `/crossfile` sans `currentConnectedId`,
redirection `/`→`/home` si `firstpath`+`checkagreement` ou si Windows).

---

## 1. Fonctionnalités, une par une

Chaque fiche : **Écrans/boutons** → **IPC renderer↔main** → **HTTP services** → **Databus/protocole** →
**Cast ?**.

### F01 — Premier lancement : bienvenue, contrat de licence, choix de marque, login
- **Écrans** : `/welcome` (`R:render/views/welcome/index.vue`) : « O+ Connect », « Interconnect across
  platforms », bouton « Get started » / « Sign in to HeyTap Account » (`WEL_LOGIN`), lien
  « Skip for now » (`MS_TMP_NOT_LOGIN`), « Back », et dialogue « Select your device brand »
  (`LOGIN_EXPROT_BRAND_TIP`). `R:render/components/Welcome` + `Welcomeagreement/index.vue` +
  `Welcomeagreement/checkagreement.vue` (case « User Experience Program », liens accord de licence /
  politique de confidentialité / open source). `R:render/components/popup/SelectBrandDialog/index.vue`
  (5 marques : oneplus_oversea, oppo, realme, oneplus, heytap → `login.html?brand=<index>`).
- **IPC** (renderer→main) : `settingsEventType.SETTINGS_EXPERIENCE_STATUS`
  (`checkagreement.vue:92,96,209`), `SETTINGS_OPEN_BROWSER` (`checkagreement.vue:169,197`,
  `Welcomeagreement/index.vue:80` — CGU), `SETTINGS_OPEN_DOCX` (`checkagreement.vue:166,191` — texte du
  contrat), `LoginEventType.LOGIN_PAGE_OPEN` (`SelectBrandDialog:55`, `NoNetworkDialog:81`,
  `interconnection/index.vue:252`). Main→renderer : `settingsEventType.SETTINGS_TEXTCONTENT`
  (`Welcomeagreement/index.vue:25`, `GeneralSettings.vue:175`, `RegardingInternet.vue:175`).
- **Persistance** : `electron-store` `checkagreement`, `firstpath` lus par le routeur
  (`R:render/router/index.js:176`). `Main.js:74` supprime `firstOpen` à chaque démarrage.
- **HTTP** : aucun (sauf liens externes via `SETTINGS_OPEN_BROWSER`).

### F02 — Compte HeyTap / login (fenêtre dédiée, SDK web)
- **Écran** : fenêtre séparée `.../login.html?brand=&lang=&test=` (`R:render/views/login/index.vue:1-110`)
  qui charge dynamiquement le **HeyTap account web SDK** :
  `https://id.heytap.com/packages/account_web_sdk/index.umd.js` (ou
  `https://accounts.oneplus.com/...`, ou `https://uc-heytap-web-test.wanyol.com/...` si `?test`),
  `bizAppKey` = `8Bn4FenJAasH23ziynsS2u` (OnePlus : `PpGBVhay64GC2iBajrsDfU`), `callbackUrl` =
  `https://pcassistant-account-gl.oppo.com/html/logonBack.html` (OnePlus :
  `https://pcassistant-opacc-gl.oppo.com/html/logonBack.html`), `loginPopper({brand, environment:'prod',
  language, timeout:20000})`. Dialogue « no network » (`R:render/components/popup/NoNetworkDialog/index.vue`).
- **IPC** : renderer→main `LoginEventType.LOGIN_STATE_CHANGE {state, msg:code, countryCode}`
  (`login/index.vue:86-150`), `LOGIN_PAGE_OPEN`, `LOGIN_PAGE_SHOW`, `LOGIN_REFRESH_USER_INFO`
  (`ExpandSidebar.vue:721`), `LOGIN_GET_USER_INFO` (`home/index.vue:2911`),
  `LOGIN_USER_LOGOUT` (`Exitpopup/index.vue:73`), `LOGIN_CHANGE_TEST_ENV`
  (`GeneralSettings.vue:422`, `interconnection/index.vue:200,222,227`). Main→renderer :
  `LOGIN_USER_INFO_UPDATE`, `LOGIN_ACCOUNT_INVALID`, `LOGIN_NO_NETWORK_DIALOG_SHOW`, `LOGIN_SHOW_BRAND`,
  `LOGIN_GET_FAKE_USER_INFO`, `LOGIN_CLEAR_EXPIRED_FLAG` (`home/index.vue:2906-2911,3060,3113,3121`,
  `ExpandSidebar.vue:300`, `note/index.vue:164`, `xiaobuAssistant/index.vue:233`).
- **Login requis pour** : connexion auto même compte (`MS_CONNECT_AUTO`), Notes (F10), Remote control
  méthode 1 (F16), AI Search notes, Xiaobu. Dialogues d'erreur : `AccountInvalidDialog`
  (« Session timed out. Sign in again. »), `Exitpopup` (« Sign out of your account? » avec la liste de ce
  qui est perdu localement).
- **HTTP** : SDK externe HeyTap ; échange du code côté main (non visible ici).

### F03 — Accueil « Mes appareils » (route `interconnection`)
- **Écrans** : `R:render/views/interconnection/index.vue` :
  - si pas d'historique : « Multi-Screen Connect », « Seamless connections, endless possibilities »,
    boutons **« Sign in to connect automatically »** (`MS_CONNECT_AUTO`, `login`) et
    **« Connect manually »** (`MS_CONNECT_HAND`, `checkout` → `setShowConnectMainDialog(true)`),
    liens « Connection help » / « Supported devices » (`SETTINGS_OPEN_BROWSER`).
  - si historique présent : `devicefound/FoundDevice.vue` ou `devicefound/NoDevicesFound.vue`
    (« Add device », même popup) — cartes : `mydevice/index.vue` (`DeviceItem.vue`,
    `SingleDeviceCard.vue`, `MultipleDeviceCard.vue`) : nom, badge « Connected » / « Recently connected »,
    badge réseau mobile (`MS_MOBILE_NETWORK`), bouton **Connecter / View / Disconnect**, et les 3 tuiles
    d'action de la carte : **Screencast** (`goCast` → `/screen`, gardée par `isHaveCastButton`),
    **Files** (`/crossfile/list/2048`), **Content sync** (panneau `MoreFeatures`, voir F12).
    Dialogue de suppression (`MS_DELETE_THIS_DEVICE`), dialogue de déconnexion
    (`DisconnectConfirm.vue` : « Disconnect this device? It won't automatically connect again until
    tomorrow. »), popup « Transfer files without using mobile data » (`DataFreePopUp.vue`,
    `ConnectionEventType.MAC_PHONE_IS_SAME_SSID`).
- **IPC** (renderer→main) : `GET_APP_CONFIG_PATH_TO_CONTENTS`
  (`interconnection/index.vue` / `home/index.vue:289`), `PathSettingEventType.PATH_MODIFY_DEVICE_UPDATA_FOLDER`
  (`mydevice:1145`), `MINI_WINDOW`/`SHOW_MINI_ICON_CHECKED` (`mydevice:2581`),
  `SDKDeviceEventType.SDK_DEVICE_DELETED` (`mydevice:763`),
  `ConnectionEventType.RENDER_DISCONNECT_NOTIFY` (`mydevice:666`),
  `NotificationType.ONDISCONNECTED_CLEAR_NOTIFICATION` + `processEventType.ONDISCONNECTED_CLOSE_CAST_PROCESS`
  (`mydevice:651-652`).
- **Main→renderer** : `PUSH_SEARCH_DEVICES_TO_DEVICE_LIST_EVENT` (`mydevice:1124`, payload = **chaîne JSON**
  `{protcol_device_id, device_name, is_same_account, connect_address, device_type}`),
  `PUSH_SEARCH_DEVICES_EVENT`, `ON_AGENT_LOST` (`mydevice:1140`), `MAIN_WINDOW_STATUS_CHANGE`,
  `HIBERNATION_EVENT_SUSPEND_SEARCH`, `START_DISCOVERY_AFTER_RESUME`,
  `RESTART_DISCOVERY_AFTER_INIT_SUCCESS`, `TRANSPORT_ENABLE_FINISH` (`mydevice:1130-1169`),
  `GET_CONNECT_CB_EVENT` (`home/index.vue:3129`), `DeviceEventType.HAVE_CAST_ABILITY` (`home:1008`),
  `DeviceEventType.DEVICEINFO_UPDATE` / `MiniWindowEventType.GET_AND_UPDATE_DEVICEINFO` (`home:1000`),
  `UPDATE_IS_SAME_ACCOUNT_STATUS`, `REMOTE_DEVICE_NAME_CHANGE_CB`, `SERVICE_DISCONNECTED_TO_RENDER`
  (`home:3117-3133,3241`), `DBS_STATUS_IS_READY`, `UPDATE_PEER_CELLULAR_STATE`, `POWER_MONITOR_CHANGE`.
  Détail complet : `/tmp/ui_map.md` §2-4.
- **HTTP dsp** : `/probe_devices?scope=1` (`mydevice:373`), `/discovery_query?scope=1` (`mydevice:465`),
  `/request_connection?scope=1` (`mydevice:810`), `/stop_connection?scope=1` (`mydevice:795`),
  `/cancel_connection?scope=1` (`mydevice:835`), `/get_local_device?scope=2`
  (`registerDevicesHelper.js:107`).
- **Databus** : `switchStatus` (→ `HAVE_CAST_ABILITY`), `batteryInfo` (→ `deviceInfo_update`),
  `apInfo`, `incallui_info`. Voir `docs/REVERSE-LAN-16.md` §4.4 et `/tmp/ui_map.md` §6 (blocage n°1 :
  sans `switchStatus` la tuile Screencast est masquée).

### F04 — Ajout / connexion d'un appareil (popup QR + USB + découverte)
- **Écrans** : `R:render/components/popup/connect/ConnectMainDialog.vue` (toujours monté dans
  `home/index.vue`), onglets `MS_CONNECT_SCAN` (**Scan QR code**, étapes 1/2, QR) et `MS_CONNECT_USB`
  (**Connect via USB** : `usbCableConnection/CablePage.vue`, `UsbConnecting.vue`, `UsbInfo.vue`,
  `Usbaffirm.vue` « Connect to {0} via USB? » avec compte à rebours `Cancel ({0} s)`,
  `UsbConnectWaitPermission.vue`, `UsbConnectErrorRetry.vue`), panneaux internes :
  `DeviceConnect.vue`, `ConnectWaitPermission.vue`, `ConnectConfirm.vue`
  (« Allow this device to connect to "{0}"? »), `ConnectErrorRetry.vue` (« Connection failed »,
  « Try again », « Connection help », « Scan QR code »), `ConnectFailedPopup.vue`,
  `DeviceConnectAnimation.vue`, `SearchAnimation.vue`, `NoDevice.vue`, `NoNetwork.vue`,
  `screenPopupDialog.vue` (« Screencast is currently unavailable… Connect with a USB cable instead »),
  `FileTransferExceptionPopup.vue`, `loadingSearch/LoadingStatus.vue`.
- **IPC renderer→main** : `GET_CONNECT_CB_EVENT` (abonnement `ConnectMainDialog:296`,
  `ConnectWaitPermission:77`), `CONNECTED_MESSAGE_POP_UP`
  (`ConnectMainDialog:1022`, `home:2545`), `CONNECTED_ACCEPT_CLEAR_MESSAGE` /
  `CONNECTED_REFUSE_CLEAR_MESSAGE` (`ConnectConfirm:54,87` → réponse HTTP `accept_connection` /
  `reject_connection`), `USB_CONNECTION_NOTIFICATION`, `USB_OPEN_NOTIFICATION`,
  `USB_CLOSE_NOTIFICATION`, `USB_NOTIFICATION_CONNECTION`, `USB_NOTIFYCONNECTION`, `USB_ACCEPT_NOTIFICATION`,
  `USB_NOTIFICATION_WINDOW_RECOVERY`, `USB_SAME_DEVICE`, `USB_CONNECTED_ACCEPT_CLEAR_MESSAGE`,
  `USB_DISCONNECT_CURRENT_CONNECTION` (`home:1825`), `USB_FEATURE_NOTIFICATION`,
  `HIBERNATION_EVENT_SUSPEND_SEARCH`, `ON_AGENT_LOST`, `START_DISCOVERY_AFTER_RESUME`,
  `CHECK_IF_EXIST_REMOTE_DEVICE` (`home:2535`), `MINI_WINDOW` (`SHOW_MINI_ICON_CHECKED`,
  `SHOW_MINI_ICON_DISCONNECT_CHECKED`), `CrossFileChannelType.CHANNLE_CROSS_FILE_AGENT_CONNECT_START`
  (`ConnectMainDialog:1170`), `PathSettingEventType.PATH_MODIFY_DEVICE_UPDATA_FOLDER` (`:1145`),
  `SDKDeviceEventType.SDK_DEVICE_CONNECTED` (`:1125`), `ConnectionEventType.SDK_START_DISCOVERY`
  (`home:3005`), `DISCONNECT_MESSAGE_POP_UP` (`home:2071,2747`).
- **HTTP dsp** : `/get_qr_info?scope=1` (`ConnectMainDialog:1265,1777`),
  `/discovery_query?scope=1` (`:1630`), `/enable_senseless_discovery?scope=1` (`:1777`),
  `/get_remote_device?scope=1` (`:953`), `/get_usb_device_list?scope=1` (`:659`, `UsbInfo:49,154,206`),
  `/request_connection?scope=1` (`:1033`, `UsbInfo:206`, `Usbaffirm:362`) — corps
  `btoa(JSON.stringify({connect_type, device_id, device_address, is_same_account, usb_serial, device_type}))`
  avec `connect_type=128` pour USB ; `/cancel_connection?scope=1` (`:1007,1378`, `ConnectWaitPermission:152`,
  `UsbConnectWaitPermission:42`, `UsbInfo:154`, `Usbaffirm:113`), `/accept_connection?scope=1`,
  `/reject_connection?scope=1` (`ConnectConfirm:69,95`).
- **Payload `GET_CONNECT_CB_EVENT`** : `{event, data}` avec
  `event ∈ onConnectRequested | onConnected | onDisconnected | onError | permissionEvent`, `data = {device_id,
  device_name, device_type, device_address, is_same_account, connect_type, usb_serial?}` — consommé par
  `ConnectMainDialog.handleConnectCallback` (≈L379-496), `home/index.vue:2060`, `device.hook.js:29-30`.
  Voir `/tmp/ui_map.md` §2 pour le détail des champs et les manques côté dsp-service.

### F05 — Coque de l'application : barre latérale, onglets, titre, toasts
- **Écrans** : `R:render/views/home/index.vue` (3601 l., shell) + `home/components/ExpandSidebar.vue`
  (2090 l.) + `home/components/Headpiece.vue`. La sidebar (`ExpandSidebar.vue:405-452,742-743,866-867,
  1004-1005,1022`) contient :
  - entrée fixe **Devices** (`MS_DEVICETYPE` → `/home`), et **par appareil connecté** (liste
    `datalist[0].connectdevice`) : **Files** (`MS_NAME_FILE` → `/crossfile/list/2048`) et
    **Screencast** (`MS_NAME_PROJECTION` → `/screen`, masqué si `!isHaveCastButton`,
    `ExpandSidebar.vue:1880`), plus entrée **Remote control** (`RM_CONTROL` → `/remotecontrol`),
    entrée **Notes** (`/note`, index `noteTabIndex` `:1022,1034`), et **champ de recherche IA**
    (`aiSearchInput`, `:1119-1215`) avec bulle « New features: Search for files across your PC and
    connected devices / Search with AI » (`FM_AI_SEARCH_*`, `:1187-1197`) ; bas de sidebar : engrenage
    Paramètres, pastille « New »/« Install new version » (`SET_HASNEW`, `SET_INSTALL_NEW`), compte
    utilisateur (`user`), bouton quitter.
  - **Titre de fenêtre / contrôles** : min / max / mini-fenêtre / fermer (icônes `win_mini.svg`,
    `win_max.svg`), comportement « Minimize to tray » ou « Close app » paramétrable (§F17),
    dialogues `QuitConfirmDialog.vue` (« Exit O+ Connect? Active connections will be terminated. »,
    « Don't show this again »), `CloseDialog/index.vue` (« Minimize » / « Close app » / « Exit »),
    `ExitClient.vue` (« Exit Multi-Screen Connect », quand un ancien client tourne),
    `MINI_WINDOW.OLD_CLIENT_EXISTS` / `CLOSE_THE_NEW_CLIENT` (`home:3182`, `ExitClient:23`).
  - **Toasts & popups globaux** : `components/Toast/index.vue`, `CommonToast`, `MessageBox`,
    `CanvasAnimate`, `ContextMenu`, `AISearchContextMenu`, `AISearchDetailContextMenu`, `Filemove`,
    `Detailedfile`, `DeleteFile`, `AISearchDeleteFile`, `addFolder`, `DownloadModal`, et les popups
    réseau/système : `NoNetworkDialog`, `CheckNetworkDialog`, `ReNetwork`, `NetworkToBad`,
    `ShutDownFileTrans` (« files are being transferred, quit? »), `SystemToLow`, `PleaseAfterLink`,
    `ConfrimDialog`, `FileTransferErrorDialog`, `DisconnectNetWorkIcon`, `DataFreePopUp`,
    `OpenLocalNetworkPermissionDialog`.
- **IPC clés** : `TabEventType.TAB_CLICK` (`ExpandSidebar:1026`),
  `QuitEventType.CHECK_IF_SHOW_QUIT_DIALOG` (`home:3148`), `QuitEventType.SHOW_AND_FOCUS_MAIN_WINDOW`
  (`home:2121`), `QuitEventType.CLOSE_AND_QUIT_PROGRAM` (`QuitConfirmDialog:72`, `home:2127,2133`),
  `processEventType.PROCESS_EXIT` (main→cast sur quit), `settingsEventType.SETTINGS_ISDIALOG` /
  `SETTINGS_CLOSE_DIALOG` / `SETTINGS_ISDIALOG_CROSS` (`home:393,1392,1534,1756-1804`),
  `settingsEventType.SETTINGS_GET_PC_CONNECT_RUNNING` (`home:2662`, détection ancien client),
  `httpserverType.SENDPROT` (App.vue:30) et `httpserverType.SEND_TOPIC_MESSAGE` (`home:1336`),
  `MiniWindowEventType.*` (voir F14), `ConnectionEventType.GET_REGISTER_APPID` (`home:1274`),
  `ConnectionEventType.GET_BATTERY_IN_WINDOWS` (`home:1288`),
  `ConnectionEventType.LOCAL_NETWORK_STATE_CHANGED` (`home:2942`).
- **Main→renderer** (inventaire « home ») : `ConnectionEventType.GET_CONNECT_CB_EVENT`,
  `EXPOSED_TO_DIFFERENT_WINDOWS_CONNECT_STATUS`, `PUSH_SEARCH_DEVICES_TO_DEVICE_LIST_EVENT`,
  `MAIN_WINDOW_STATUS_CHANGE`, `ON_AGENT_LOST`, `SDK_*`, `UPDATE_PEER_CELLULAR_STATE`,
  `POWER_MONITOR_CHANGE`, `DBS_STATUS_IS_READY`, `SERVICE_DISCONNECTED_TO_RENDER`,
  `Launch/Update/Login/MiniWindow/Permission/Path/Secret*` : liste complète
  `R:render/views/home/index.vue:247,393-924,1000-1336,1619-2133,2906-3257`.
- **Canaux « bruts »** (hors énum, consommés par le shell) : `castScreenStatusChanged`,
  `appCastScreenStatusChanged`, `esportsCastScreenStatusChanged`, `NoticeCastScreenStateUpate`,
  `onImageQualityChanged`, `onAudioOutputChanged`, `onShowFrontWindows`, `notificationPermissions`,
  `onInitPhoneWallpaperData`, `onInitPhoneScreenData`, `app_cast_fail`, `CastModeMutuallyExclusive`,
  `ConnectSendOpSwitchStatus`, `open-privacy-window` — `home/index.vue:498-510,578-585,772-819,929-960`,
  `/tmp/ui_map.md` §2.

### F06 — Miroir d'écran (Screencast) + panneau de contrôle
- **Écrans** : `/screen` (`R:render/views/screen/index.vue`) :
  - titre « Screencast » ; onglets **phoneCast** et **gameCast** (« Cast games », onglet affiché
    seulement si `isHaveGameCastAbility`, `screen/index.vue:131-160`) ;
  - `MobileScreenMirroring.vue` (panneau, **pas de `<video>`**) : fond = fond d'écran du téléphone
    (`store.state.phoneScreenState.wallpaper`), horloge du téléphone, liste d'apps (`appList`) et apps
    récentes (`recentList`) cliquables pour **lancer l'app sur le téléphone** (`appScreen`,
    `:284-313`), bouton central **projeter / arrêter** (`changeScreen`, `:250-278`), bouton réglages
    (engrenage → `SettingDialog.vue`), texte « Control your phone screen from your PC: {0} »
    (`PC_CONTROL_PHONE_FORMAT`, `:460`).
  - `SettingDialog.vue` (menu latéral « Settings » / « Shortcut keys ») : **qualité d'image**
    (Auto / Smooth 720 / HD 1080 / UHD 1440, `:74-83`), **sortie audio** (`PC`=0 / `Phone`=1, `:84-90`),
    **« Auto unlock phone »** (`lockOptions` `auto`/`every`, forcé à `every` si pas même compte, `:106-124`),
    section **« Settings »** ou `Set` (`SET_PHONE_CAST_SCREEN`).
  - `ShortcutKeySettings.vue` : 5 raccourcis globaux éditables (par défaut Windows Alt+W / Alt+= /
    Alt+- / Alt+A / Alt+H) : `screen_control` « Show/Hide all cast windows » (`MS_SCREEN_VIEW_VISIBLE`),
    `zoom_in`, `zoom_out`, `screen_shot`, `screen_home` (constantes `C:common/enums/index.js:34-41`) ;
    validation (au moins un modérateur, 2-3 touches, pas Esc/PrintScreen/Pause/Insert, pas de conflit
    système/interne), sauvegarde debouncée → IPC (§ ci-dessous).
  - `EsportsScreenCasting.vue` (jeu) : bouton quitter (« End the current game casting session. »),
    `SHOW_ESPORTS_SETTING_DIALOG` ; `ClearIcon.vue`, `ClearIcon`.
  - Popup d'incompatibilité de cast : `screenPopupDialog.vue` (voir F04).
- **IPC renderer→main** : `processEventType.CAST_START` (`MobileScreenMirroring:277` pour l'écran,
  `:311` pour une app, `EsportsScreenCasting:88,114` pour le jeu, `crossFile/index.vue:843`,
  `MiniWindows/CrossFileConnect:147`) avec `item = {deviceName, deviceType, ip, isSameAccount, deviceId,
  action:'start'|'close', cast_soure, castType: castType.mirrorScreen(1)|appScreenCast(2)|esportsScreenCast(3),
  castMode: 0|1, componentName?, application_name?}` (`C:/../main/screencast/castEvent.js:12-23`) ;
  `processEventType.ONDISCONNECTED_CLOSE_CAST_PROCESS` (`MobileScreenMirroring:315`, `mydevice:652`) ;
  `processEventType.CHANGE_IMAGE_QUALITY` (`SettingDialog:98`),
  `CHANGE_PHONE_VIEW_VOICE` (`:104`), `CHANGE_PHONE_LOCK` (`:112,121`),
  `CHANGE_SHORTCUTKEY_SETTING` (`ShortcutKeySettings:602`), `SHOW_ESPORTS_SETTING_DIALOG`
  (`EsportsScreenCasting:122`), `ScreenCastType.castTabChangeEvent` (`screen/index.vue:115,124`),
  `ScreenCastType.OPEN_SCREEN_CAST`/`CLOSE_SCREEN_CAST` (définis, inutilisés).
- **Main→renderer** : `castScreenStatusChanged` (0/1 → `home:791`), `appCastScreenStatusChanged`,
  `esportsCastScreenStatusChanged`, `onImageQualityChanged`, `onAudioOutputChanged`,
  `onShowFrontWindows`, `NoticeCastScreenStateUpate`, `DeviceEventType.HAVE_CAST_ABILITY`
  (`home:1008`), `PhoneDataEventType.APP_SCREEN_UPDATE` (`MobileScreenMirroring:216`),
  `PhoneDataEventType.GET_RECENT_APP`/`GET_INSTALL_APP`/`GET_UNINSTALL_APP`
  (`home:552-570`), `onInitPhoneWallpaperData`/`onInitPhoneScreenData` (`home:577+`).
- **Main → cast-service** (rappel `/tmp/cast_map.md` §2 et `docs/REVERSE-LAN-16.md` §3-4.3) :
  `O.start("cast")` → `phoneCast.exe ["1","0"]`, abonnement `cast_callback`, attend
  `cast_service_enable` (20 × 500 ms) puis
  `GET /tmp/oplus-cast-ipc/start_mirror?scope=1&params=<b64>}}` (le `}}` final est **littéral**),
  params `{remote_device_type, local_device_type, component_name, remote_device_ip, is_same_account,
  version, deviceId, phone_name, local_ip, image_quality, welt_auto_hide, show_front_windows,
  current_language, audio_output_source, main_window_bounds{x,y,width,height,is_focus}, application_name,
  cast_mode, mirage_from, shortcut_key, phone_width, phone_height, phone_model}` ; puis
  `/change_image_quality`, `/change_welt_auto_hide`, `/change_show_front_windows`, `/change_audio_output`,
  `/change_set_short_cut_key`, `/change_theme`, `/start_gamecast_setting`, `/change_hardware_acceleration`,
  `/stop_mirror {component_name}`, `/stop_all_cast`.
  `phone_start_mirror` (databus `Oplus_MacConnect`) déclenche aussi la séquence (garde
  `CastAbility >= 1000`).
- **Cast ?** Oui : **toute la vidéo/audio/l'input transitent par la fenêtre native du cast-service**
  (GStreamer `glimagesink`), jamais par Electron (`/tmp/cast_map.md` §1-3).
- **Databus** : `switchStatus` (obligatoire : `isHaveCastButton`, `Resolution` → phone_width/height,
  `PhoneModel`), `phone_start_mirror`, `castExit` (PC→tel sur `PROCESS_EXIT`),
  `Synergy_CastUnlock_Version` / `Synergy_CastUnlock_Mode`, `pcAbility`, `MacClientVersion`,
  `all_recent_app`, `install_app`, `uninstall_app` (liste d'apps du panneau).

### F07 — Contrôle tactile / clavier du téléphone (dans la fenêtre de cast)
- **Constat (vérifié dans le renderer)** : **aucun code de capture souris/clavier ni d'injection
  d'input** dans `R:render/views/screen/**` (seules occurrences : `onMousedown` d'un bouton `ClearIcon`,
  `ShortcutKeySettings` qui capture les touches pour éditer les raccourcis). Le renderer ne fait que
  fournir le **panneau** (apps, wallpaper, états) et les **réglages** : géométrie du téléphone
  (`phone_width/height` issus de `switchStatus.Resolution`), `shortcut_key`, `image_quality`,
  `audio_output_source`, `phoneLock` (auto unlock).
- **Où se fait le contrôle réel** : dans le processus de cast (fenêtre native) → mapping souris/clavier
  → téléphone (ODMF/WebRTC data channel ou protocole 14.x côté cast-service). C'est donc du **domaine
  cast-service**, pas du renderer ; rien à réimplémenter côté UI Electron au-delà des réglages.
- **Raccourcis** : `DEFAULT_SHORTCUTKEY` (`C:common/enums/index.js:34-41`) : `screen_control`
  (afficher/masquer toutes les fenêtres de cast), `zoom_in`, `zoom_out`, `screen_shot`, `screen_home` ;
  édités dans `ShortcutKeySettings.vue` et poussés au cast-service par
  `CHANGE_SHORTCUTKEY_SETTING` → `/change_set_short_cut_key` (main). `screen_popup` / zoom ⇒ le
  cast-service applique (`zoom`, screenshot, retour accueil).
- **Drag depuis l'écran du téléphone vers le PC (glisser un fichier du miroir vers le bureau)** :
  `CrossFileChannelType.DRAG_ACROSS_SCREENS` (`home/index.vue:780-789`, api
  `screen.mirroring.addfiles` → `FILE_PROVIDER_ADD_FILES`, et `screen.mirroring.startdragremote` →
  `createdDrag` → `DragDropClipboardEventType.CAST_SCREEN_DRAG {files, tag:'10001'}`,
  `home:773`). C'est le cast-service qui pousse ces messages via le canal cross-file.
- **Audio** : voir F13 (`/change_audio_output`, `onAudioOutputChanged`).

### F08 — Fichiers (CrossFile) : explorateur, upload/download, drag-drop, recherche
- **Écrans** :
  - `/crossfile` (`R:render/views/crossFile/index.vue`) : navigation par catégories
    (`constant.js:4-312` + i18n `FM_MAIN_LABEL_*`) — **2048 Recent files**, **`sn` Device storage**,
    groupe « Type » : **1 Images**, **4 Videos**, **2 Audio**, **3 Documents**, **16 APKs**,
    **32 Archives**, **512 WeChat**, **256 Bluetooth**, **64 Downloads**, **1001 Recently deleted** ;
    boutons de groupe (`GroupBtns.vue` : Details, Rename, tri par **Name/Size/Type/Date modified/Time
    remaining**), `GroupItem.vue`/`GroupItemLately.vue`, `dragArea.vue` (« Drag files here to send them
    to "{0}" »), écrans de garde « Turn on the required permissions on your phone to manage your phone
    files » / « My Files has been uninstalled » (`FM_GUIDE_*`, `FM_UNINSTALL_TEXT1/2`,
    `crossFile/index.vue`).
  - `/crossfile/list/:pageName/:folder?` (`list.vue`, 1783 l.) : liste/grille, fil d'Ariane
    (`breads`), sélection multiple, menu contextuel (`ContextMenu/index.vue`, `Filemove`, `DeleteFile`,
    `AISearchDeleteFile`, `Detailedfile`, `addFolder`), renommer, supprimer, déplacer, copier/coller,
    nouvelle dossier, tri, ouvrir/aperçu, télécharger, envoyer, « Previous/Next ».
  - Recherche fichiers : `/crossfile/search/searchPage` (`search/SearchPage.vue`, `Search.vue`).
  - Modales : `UploadDownloadModal/index.vue` (991 l.) : onglets **Sent** (`FM_TRANSFER_UPLOAD`) /
    **Received** (`FM_TRANSFER_DOWNLOAD`), items avec progression, « Stop », « Delete record »,
    « Clear all history? », « Go to folder », « View files locally on your PC » ; `FIleItem.vue`,
    `FileIcon.vue`, `TimeStamp.vue`, `UploadDownloadModalWrapper.vue` (monté globalement dans
    `App.vue:258-260` quand `--window-type=main`), `MiniUploadDownload/*` (version mini-fenêtre).
  - Zone de dépôt utilisateur (`dragArea.vue`) + drag externe Explorer→fenêtre :
    `DragDropClipboardEventType.EXTERNAL_DRAG_EVENT` (`dragArea.vue:65,75,152`),
    `FmTransferEvents.LISTEN_SYSTEM_DRAG` (`dragArea.vue:227`, `miniwindow:323`),
    `FILE_PROVIDER_ADD_FILES` (`list.vue:531,608`, `min_llately.vue:228`, `ai_search.js:1098,1530`).
- **Protocole cross-file (renderer↔main : requête/réponse JSON à `sessionId`)** :
  `CrossFileChannelType.CHANNLE_CROSS_FILE_REQUEST` (`'fetch_file_request'`) /
  `CHANNLE_CROSS_FILE_RESPONSE` (`'fetch_file_response'`) —
  `R:render/views/crossFile/service/fetch.js:71-72`, `R:render/util/ipcHelper.js:315-316`,
  `R:render/util/fileApi.js:31-32` ; timeout 20 s (retry sur code 530 pour `file.category.query` /
  `album.set`), 5 min pour les recherches ; `statusCode==1001` ⇒ « My Files » désinstallé
  (`fetch.js:43-49`).
  **APIs oshare appelées** (`service/index.js` + stores) :
  `file.root` (menu latéral, `:4-15`), `file.category.query` (liste, `:17-29`),
  `file.select.path` (`:32-43`), `file.path.list` (dossiers+fichiers, `:45-57`),
  `album.list` (`:61-73`), `album.set` (`:75-87`), `fuse.file.search` (recherche fichiers),
  `fuse.album.search` (recherche albums), `sync.file.state` (retour de fichier, `:120-132`),
  `app.permissions` (demande/vérif permissions, `:135-144`), `file.recently.list` (nouveaux fichiers,
  `:147-156`), `file.info.search` (infos fichier, `:159-167`), `ask.query` (IA, F09),
  `dmp.file.search` / `dmp.gallery.search` (interne Chine) / `media.file.search` / `album.search`
  (export) (`:89-105`). En-têtes communs `{clientVersion:'1.0.0', apilevel:'1'}`.
- **Init / agent** : `CrossFileServerType.INIT` (`crossFile.js:487`),
  `CHANNLE_CROSS_FILE_FETCH_LIST`/`CHANNLE_CROSS_FILE_FETCH`
  (`crossFile.js:474`), `FETCH_AGENT_INIT_DATA` (`crossFile/index.vue:343`),
  `UPDATE_AGENT_INIT_DATA`, `AGENT_RECONNECT` (`home:1935`),
  `CHANNLE_CROSS_FILE_AGENT_CONNECT` (`home:2775`, `miniwindow:633`),
  `CHANNLE_CROSS_FILE_AGENT_CONNECT_START`, `GET_AGENT_CONNECT_STATUS`, `MONITORSTATE`
  (`crossFile/index.vue:515`, `home:2803`), `CHANNLE_CROSS_FILE_INIT` (`:474`),
  `CHANNLE_CROSS_FILE_OSHARE_INIT_DATA` (`App.vue:162-175` : `aiSearchEnable`, `permissions`),
  `WINDOW_TOGGLE_STATUS`, `CHANNEL_STATUS_CHANGE`, `CHANNEL_GET_STATUS`,
  `CHANNLE_CROSS_FILE_OPENFILE`, `CHANNLE_CROSS_FILE_DRAG`/`DROP`,
  `START_DOWNLOAD_ANIMATION` (`crossFile/index.vue:511`),
  `RECORD_FILE_TRANSFER_OR_SYNC_EVENT` (`home:2839`), `GET_OPEN_STYLE_LIST_MAC`
  (`interactive.js:363`), `DRAG_ACROSS_SCREENS`, `CHANNLE_CROSS_FILE_ALL_FILE_PERMISSION` /
  `CHANNLE_CROSS_FILE_TRANSMISSION_PERMISSION` / `CHANNLE_CROSS_FILE_CHECK_PERMISSION`
  (`home:3137,3144-3145`, `crossFile/permission/ipcPermissionCheck.js:17`).
- **Transferts (upload/download) — canal `FmTransferEvents` (neon-bridge / agent, pas le cast)** :
  `UPLOAD_FILE2_PHONE` (`ipcHelper.js:83`), `DOWNLOAD_FILE_FROM_PHONE` (`:95`),
  `DOWNLOAD_FILE_WITH_CACHE` (`:107`), `REGISTER_RECEIVE` (fichier poussé par le téléphone, `:112`),
  `GET_THUMBNAIL` (`:119`), `INIT_QUEUE` / `QUEUE_EXEC` / `QUEUE_UPDATE` / `QUEUE_EXEC_RUN` /
  `FILE_QUEUE_AVAILABLE` / `GLOBAL_QUEUE_UPDATE` / `FORWARD_QUEUE_UPDATE` / `GET_QUEUE_INFO` /
  `RECEIVE_FILE_FROM_PHONE` / `TRANSFER_STATUS_CHANGE` / `NOTICE_ADD`/`NOTICE_READ`/`NOTICE_INFO` /
  `OPEN_FILE_IN_DIR` / `OPEN_DIR` / `OPEN_SELECT_FILES` / `OPEN_SELECT_DIR` /
  `OPEN_FILE_BY_SYSTEM_APP` / `EDIT_UPLOAD` / `EDIT_DOWNLOAD` / `DEEP_GET_ALL_FILE_PATH` /
  `LISTEN_WINDOW_BROADCAST` / `WINDOW_BROADCAST` / `STORE_TASK_LIST` / `CONNECTION_CHANGE` /
  `MAIN_WIN_FOCUS|BLUR` / `IS_MAIN_WIN` / `SHOW_MINI_WINDOW` / `HIDE_MINI_WINDOW` / `MOCK_PHONE_SEND`
  (`ipcHelper.js:26-108,173-208`, `UploadDownloadModal/index.vue:386-814`,
  `UploadDownloadModalWrapper.vue:41-269`, `hooks/upload-download.hook.js:40-80`).
  Concurrence : 1 upload + 1 download à la fois, 3 pour edit (`ipcHelper.js:37-42`).
- **Statut fichier / édition** (`UpdatedFileStatus`) : `UPDATED_FILE` (ouvrir+surveiller, `fileOperation.js:867`),
  `OPEN_FILE` (`crossFile/index.vue:485`), `OPEN_LOADING` (`:495`, `aiSearch/index.vue:150`),
  `OPEN_DOWNLOAD_MINI` (`miniwindow:327`), `OPEN_NOTICE`, `DOWNLOAD_FILE` (`DownloadModal:45`),
  `DOWN_FILE` (`crossFile/index.vue:376,549`), `RECONNECT_DOWN_FILE`, `DOWNLOAD_REFRESH`
  (`GroupBtns.vue:341`, `aiSearch/components/searchBtns.vue:595`), `SEARCH_FILE_INFO`,
  `DELETE_DOWNLOAD` (`crossFile/index.vue:621`), `FILE_EDIT_SUCCESS`, `DOWNLOAD_FILE_SEND`
  (progression, `fileOperation.js:1433`), `EDIT_FILENAME`, `MINI_SEND`
  (`picture_preview_window.vue:1309`), `MINI_ON` (`crossFile/index.vue:560`).
- **Miniatures** : URL `http://localhost:<port>/thumbnail/<fileId|'thum'>/<b64(path)>` pour
  images/vidéos, et `http://localhost:<port>/thumbnail/?path=<b64>` pour la recherche/IA
  (`ipcHelper.js:389-399`, `fileOperation.js:1067`, `fileOperationCom/index.js:173`,
  `UploadDownloadModal/FileIcon.vue:176`, `ai_search.js:910`, `aiSearchDetail.js:190`,
  `localSearch.worker.js:77`, `crossFile/utils/index.js:522`, `min_llately.vue:404`).
  Port reçu par `httpserverType.SENDPROT` (`App.vue:30-33`), sinon `localStorage.thumbnail_server_port`
  / `eleStore('localPort')`.
- **Drag & drop inter-fenêtres** : `DragDropClipboardEventType` = `FILE_PROVIDER_ADD_FILES`, `DRAG`,
  `DROP`, `COPY`, `PASTE`, `CLEAR_CLIPBOARD`, `DROP_PASTE_CALLBACK`, `FILE_STATE_UPDATE`,
  `EXTERNAL_DRAG_EVENT`, `CAST_SCREEN_DRAG` (canal Electron `drag_drop_clipboard`,
  `C:common/ipc/IpcChannel.js:11`, modèle `S:main/dragdropclipboardhandle/DragDropClipboardFile.js`).
- **Ouverture de fichiers** : images → fenêtre d'aperçu (`cmdType:'createPicturePreviewWindow'` via
  `RECENT_FILE_METHODS.CLICK_ON_THE_EVENT`, `ipcHelper.js:226`), vidéos → `openVideoPREVIEW` +
  `get_video_url` (`ipcHelper.js:238-247`, F20), autres → téléchargement cache puis
  `OPEN_FILE_BY_SYSTEM_APP` (`ipcHelper.js:144-149,255-266`).

### F09 — Recherche IA + recherche multi-source (PC local / téléphone / notes)
- **Écrans** : `R:render/views/aiSearch/index.vue` (297 l., coque) + `aiSearchDetail/` (détail) :
  champ de recherche dans la sidebar (`ExpandSidebar.vue:1119-1215`), `landingPage.vue`,
  `AiSearchHistoryModal.vue` (« Clear search history? », « Search for files across your PC and
  connected devices »), onglets `BigTabMenu` = **phone | local | note**
  (`aiSearch/utils/constants.js:82-99`), filtres de type (`tabListMenu`, `:12-80` : all, image, video,
  audio, document, installer, archive, files, other, note, attachment), filtres de date
  (`FM_AI_SEARCH_WEEK/MONTH/HALF_A_YEAR/A_YEAR/ALL_TIME`, `searchBtns.vue`), panneau IA
  (`AiSearchCol.vue` « Search with AI » / réponse IA, 829 l.), `AiSearchCardItem.vue`,
  `AiSearchCardSlot.vue` (calendrier/évènements), cartes fichiers `searchItem.vue`, `AiSearchCol`,
  aperçu `PreviewModal.vue`, menu contextuel `RightClickMenu.vue` (Details, Rename, Move, Copy, Open,
  Preview note, drag), `AttachmentContent.vue` (pièces jointes des notes), `NoteContent.vue`
  (résultats dans les notes), `PaginationLoader.vue` (scroll infini), `AiSearchNoteDownload` (mini-fenêtre).
- **Sources** (`R:render/store/modules/ai_search.js` `doSearch` L935-968) :
  1. **téléphone** → `phoneSearch` (L970-1100) : oshare `fuse.file.search` + `fuse.album.search` via
     `getSearchList` (`views/crossFile/service/index.js:93-105`) ;
  2. **IA (téléphone)** → `getAIListAction` (L1428+) : oshare `ask.query`
     (`views/aiSearch/service/index.js:3-12`), ignoré si `< 4` caractères ; streaming via
     `AiSearchServerType.AI_SEARCH_PRONOUNCE` (`views/aiSearch/index.vue:142`) ;
  3. **PC local** → `localSearch` (L1110-1180) : IPC `AiSearchServerType.LOCAL_SEARCH` (main/neon-bridge
     renvoie `{id, files[]}`, >20 000 résultats → Web Worker
     `views/aiSearch/worker/localSearch.worker.js`), miniatures `LOCAL_THUMBNAIL`
     (`aiSearch/utils/index.js:103`), opérations `LOCAL_FILE_OPERATE`
     (`AISearchContextMenu/index.vue:152,162,328,339`, `fileOperationLocal/index.js:57-360`),
     `CHECK_FILE_STATUS`, `FILE_SEARCH_INIT`/`FILE_SEARCH_UNINIT` (`home:3245`), `AI_SEARCH_SWITCH`
     (`home:3231`) ;
  4. **notes** → `noteSearch` / `loadMoreNotes` / `loadMoreAttachments` (L963, L1374-1426) via la
     webview Notes (`NoteEventType.NOTE_START_LISTEN_SEARCH_DATA` / `NOTE_SEARCH_RESULT`,
     `NOTE_WEBVIEW_PREVIEW`, `NOTE_PREVIEW_OPEN_NOTE_PAGE`, `AISearchNoteDownload/*`).
- **IPC** : `DragDropClipboardEventType.DRAG` sur les résultats (`highLightGroupItem.vue:373`),
  `FILE_PROVIDER_ADD_FILES` (`ai_search.js:1098,1530`), `UpdatedFileStatus.OPEN_LOADING`
  (`aiSearchDetail/index.vue:62`), `NOTE_*` (F10).
- **Aucun cast** ; pas de service dédié : téléphone via oshare (`fetch_file_request`), PC via
  `AiSearchServerType` (main).

### F10 — Notes (webview cloud OPPO)
- **Écran** : `R:render/views/note/index.vue` (273 l.) : titre « Notes », écran d'accueil
  « Turn on cloud sync for Notes on your device and sign in to the same account… » + bouton
  « Sign in » (`NOTE_INTRO_PRO_NEW`, `NOTE_LOGIN`), états `loadFail.vue` / `noNetwork.vue` ; le contenu
  est une **webview** pointant sur le service OPPO DeskNote :
  `https://owork-api-cn.oppo.com/desknote/index.html?version=<versionCode>` (prod) /
  `https://preowork-api-cn.oppo.com/...` / `https://owork-test.wanyol.com/...` si compte test
  (`C:common/appinfo/index.js:443-462`, URL surchargeable par `noteSetUrl`).
  La route `/note` existe dans le routeur (`R:render/router/index.js:96-99`) mais **sans composant**
  (défaut `note/index.vue` via `home`/`ExpandSidebar` `:1022,1034`).
- **IPC** : `NoteEventType.NOTE_SET_HAS_PRELOAD` (`note/index.vue:110`), `NOTE_HAS_PRELOAD` (`:122`),
  `NOTE_WEBVIEW_READY` (`:99`), `NOTE_GET_TOKEN` / `NOTE_GET_LANG` / `NOTE_UPDATE_TOKEN`
  (`note/index.vue:165`), `NOTE_TOKEN_INVALID`, `NOTE_PREVIEW_IMG` (`:156`),
  `NOTE_SHOW_MASKED` (`:159`), `NOTE_OPEN_URL`, `NOTE_RENDER_CHANGE_LANGUAGE`,
  `NOTE_CHANGE_LANGUAGE`, `NOTE_GET_SIDEBAR_WIDTH` (`home:1688,2912`), `NOTE_SET_STORE` /
  `NOTE_GET_STORE`, `NOTE_SET_URL` (`home:3257`), `NOTE_SET_HAS_PRELOAD`, `NOTE_WEBVIEW_PREVIEW`
  (`NoteContent.vue:485`, `RightClickMenu.vue:62`), `NOTE_PREVIEW_OPEN_NOTE_PAGE`
  (`home:306` via `ExpandSidebar`, `NoteContent.vue:285,301`, `AttachmentContent.vue:664,675`,
  `PreviewModal.vue:20`, `openNoteUtil.js:31`), `NOTE_START_LISTEN_SEARCH_DATA`,
  `NOTE_SEARCH_RESULT`, `NOTE_RELEASE_WEBVIEW`, `LOG_PRINT_EVENT`.
- **Cast ?** Non. Réseau : cloud OPPO (login requis).

### F11 — Synchronisation des notifications du téléphone
- **Écrans / boutons** : `R:render/components/morefeatures/MoreFeatures.vue` (panneau « content sync ») :
  **Sync notifications** (`SET_NOTIFICATION_SYNC`, « Receive phone notifications in real time. »),
  **Hide notification details** (`HIDE_NOTIFICATION_CONTENT` / `HIDE_NOTIFICATION_DESC`),
  **Sync clipboards** (`CLIPBOARD_SYNC`), **New file reminders** (`SET_NEWESTFILE_TIP`), **App relay**
  (`SET_APP_RELAY`), + alerte « Tap "Turn on" on your phone » (`MF_OP_SWITCH_STATUS_OPEN`) ;
  `SettingSubpages/CastScreenSettings.vue:117-310` (mêmes interrupteurs + « Turn on the Notifications
  permission » `MF_ON_NOTIFICATION_PERMISSIONS`, `SETTINGS_OPEN_BROWSER`),
  `SettingSubpages/WinCrossScreenInterconnection.vue:101-141`,
  `components/popup/connect/…`, et le **bouton « notification center »** de la mini-fenêtre
  (`MiniWindows/CrossFileConnect/index.vue:158` `ACTION_OPEN_NOTIFICATION_CENTER`).
  La **fenêtre « centre de notifications »** est créée par le main (aucune route renderer).
- **IPC** : `NotificationType.CHECK_NOTIFICATION_PERMISSION` (`MoreFeatures.vue:132`,
  `castScreenState.js:523`), `NOTIFICATION_SYNC_ABILITY_CHANGED` (`castScreenState.js:292,389`),
  `TURN_ON_SYSTEM_NOTIFICATION_CHANGED` (`CrossFileConnect:81`),
  `GET_SYSTEM_NOTIFICATION_SWITCH_STATUS` / `SYSTEM_NOTIFICATION_SWITCH_STATUS`
  (`MoreFeatures.vue:213-217`, `CastScreenSettings.vue:117-121`, `CrossFileConnect:86`),
  `OPEN_NOTIFICATION_PREFERENCES` (`MoreFeatures.vue:200`, `CastScreenSettings.vue:310`),
  `ONDISCONNECTED_CLEAR_NOTIFICATION` (`mydevice:651`), `ACTION_OPEN_NOTIFICATION_CENTER` /
  `GET_NOTIFICATION_CENTER_STATUS` / `SHOW_PHONE_NOTIFICATION_DETAILS` (`CrossFileConnect:90,158`),
  `OPEN_ACCESSIBILITY_SETTINGS_WIDGET` / `OPEN_ACCESSIBILITY_SETTINGS` (`home:909-924` — permission
  « Accessibilité » pour les notifications ColorOS), canaux bruts `notificationPermissions`
  (`home:572-575`), `ConnectSendOpSwitchStatus` (`MoreFeatures.vue:139-140` → `source: 'phone'|…`).
- **Databus** : topics `Oplus_HeySynergy_PcConnect_SyncNotification` (+ `_Subscriber` / `_Publisher`,
  `docs/REVERSE-LAN-16.md` §4.4) + clé `Notice_CrossDevice` / `Notice_AppRelay` /
  `Notice_MaterialFlow` / `Notice_ClipBoard` publiées PC→tel sur `Oplus_MacConnect` via
  `GET /publish_message?scope=1&params=btoa({app_id, topic_name:'Oplus_MacConnect', topic_tag:0,
  msg:'{"key":"Notice_CrossDevice","value":"1"}'})` (`castScreenState.js:633-652`,
  `MoreFeatures.vue:165-186`). Le téléphone pousse `switchStatus`, `CrossNotifyAbility`, notifs.
- **Cast ?** Non (le main affiche les notifs en natif / dans son centre de notifications).

### F12 — Presse-papiers (clipboard) & « content sync »
- **Écrans** : interrupteur **Sync clipboards** dans `MoreFeatures.vue:104-106`,
  `CastScreenSettings.vue:266`, `WinCrossScreenInterconnection.vue:111` (i18n
  `CLIPBOARD_SYNC`, `CLIPBOARD_TEXT_SYNC_CROSS_DEVICE`, `MF_CLIPBOARD_SYNC_REMARK`,
  `CLIPBOARD_AUTO_COPY_WORD_PC_AND_PAD`), section « Content sync » des cartes appareil
  (`CA_CONTENT_SYNC`, `SingleDeviceCard.vue`/`MultipleDeviceCard.vue`).
  Le presse-papiers système lui-même est lu/écrit par le **main** (module Electron `clipboard`) — le
  renderer n'utilise `clipboard` que pour le menu contextuel « Copier chemin » des fichiers
  (`ContextMenu/index.vue`, `AISearchContextMenu/index.vue:85`, `fileOperation.js:301`).
- **IPC** : `settingsEventType.SETTINGS_CLIPBOARD_SYNCHRONIZATION` (`CastScreenSettings:266`,
  `WinCrossScreenInterconnection:111`), `NOTIFICATION_SYNC_ABILITY_CHANGED` (même mécanique d'abilité
  `functionAbility` dans `castScreenState.js:459-462,554-563`),
  `DragDropClipboardEventType.COPY` / `CLEAR_CLIPBOARD` (`fileOperation.js:284,301`,
  `fileOperationLocal/index.js:86,101` — presse-papiers de **fichiers** pour coller dans l'explorateur).
- **Databus** : clé `Notice_ClipBoard` (PC→tel, `openContentSyncAbility`, `key`, `value:'1'`) ;
  téléphone→PC `clipboard_state_*` et `clipboard_data` (`docs/REVERSE-LAN-16.md` §4.4) ;
  `crossdeviceClipboardVersion: 2000` (riche ; 1000 = texte seul, `C:common/appinfo/index.js:14`,
  état `store.state.crossdeviceClipboardVersion`, `R:render/store/index.js:105,388-391`).
- **Cast ?** Non (échange databus via dsp-service + presse-papiers du main). Le clipboard de fichiers
  Electron est le canal `drag_drop_clipboard` (F08).

### F13 — Audio
- **Audio du miroir (téléphone→PC / PC→téléphone)** : réglage **PC / Phone** dans
  `SettingDialog.vue:84-90` (`phoneVoiceOptions` : `voiceByPC` code 0, `voiceByPhone` code 1),
  poussé par `processEventType.CHANGE_PHONE_VIEW_VOICE` (`:104`) → main →
  `/change_audio_output {audio_output_source}` (cast-service) ; valeur initiale dans les params
  `/start_mirror` (`audio_output_source`) ; retour `onAudioOutputChanged` (canal brut,
  `home/index.vue:584-588`). Rendu audio effectif : **cast-service** (GStreamer
  `rtpopusdepay ! opusdec ! autoaudiosink`, `docs/ARCHITECTURE.md`).
- **Audio du contrôle à distance (PC→téléphone)** : `GET /set_audio?scope=5&params=btoa(...)`
  (`home/index.vue:2249`), `GET /client_set_mute?scope=5&params=btoa(...)` (`home:2267`),
  `AudioDriverEventType.INSTALL_AUDIO_DRIVER` / `UNINSTALL_AUDIO_DRIVER`
  (`remotecontrol/index.vue:970`, émise si macOS pour le pilote audio virtuel), permissions micro
  (`RM_GUIDE_MICROPHONE`, `PermissionGuideModal.vue`).
- **Cast ?** Oui pour le miroir ; `rc-service` pour le contrôle à distance.

### F14 — Mini-fenêtre flottante (`/minwindows`)
- **Écrans** : `R:render/views/miniwindow/index.vue` (766 l.) + variantes :
  `MiniWindows/WelcomeMini` (onboarding 3 pages « Next/Previous/Got it », `MINI_COMPUTER_DRAG_SEND`,
  `MINI_COMPUTER_CLICK_VIEW`, `RM_HAND_INPUT_FILE`), `MiniWindows/UnconnectedWindows`
  (« Connect device », `MINI_USE_ACEOSS_THE_END_OF_FILE`), `MiniWindows/CrossFileConnect`
  (nom appareil + `Battery`, bouton **union** → `ACTION_OPEN_NOTIFICATION_CENTER` ou réglages,
  bouton cast `opencastScreen` → `CAST_START` avec `cast_soure:'mini'`, `mirage_from:1`,
  bouton quitter masquer), `MiniWindows/Drag2UploadBoard` (« Drag files here to send them to "{0}" »),
  `DragWindowLittle`, `Draglittle`, `DragConnectTip`, `MiniWindowHeader` (titre `UTILS_NAME` + bouton
  retour fenêtre principale), `MiniUploadDownload/*` (TransmissionItem, progression, « View »,
  « Copied »), `MiniWindows/RMCProgressor/upload.vue` & `download.vue` (transferts du contrôle à
  distance : progression, « Locate file »/« View in Finder », stop), `MiniWindows/RemoteControl/*`
  (« is controlling this PC » + bouton Disconnect ; `remoteDifDev.vue`, `remoteSameDev.vue`,
  `indexNew.vue`), `MiniWindows/DragWindowRMC` (fenêtre mini en session RC),
  `MiniWindows/AiSearchNoteDownload` (« Search results - Notes - Attachments »), `Triangle*`
  (flèche d'ancrage), `../recentfilepromptswindow/{mini_tips,mini_tips_mb,min_llately}.vue`
  (toast « nouveaux fichiers », liste des fichiers récents avec miniature, `LatestFilesType`,
  `RECENT_FILE_METHODS`).
- **IPC** : `MiniWindowEventType` complet (L24-57) :
  `BACK_TO_MAIN_WINDOW`, `SHOW_MINI_WINDOW`/`SHOW_MINI_WINDOWS`, `SHOW_MINI_ICON_CHECKED` /
  `SHOW_MINI_ICON_DISCONNECT_CHECKED`, `MINI_WINDOW_GET_CONNECTED_NOTICE` /
  `MINI_WINDOW_GET_DISCONNECT_NOTICE`, `MINI_WINDOW_TRAY_ICON_UPDATE`,
  `MINI_WINDOW_BOUNDS_CHANGED`, `MINI_WINDOW_TOGGLE_BODY_VISIBILITY`, `GET_MINI_BOUNDS` /
  `SEND_MINI_BOUNDS` / `GET_MINI_WORK_AREA` / `GET_MINI_WINDOW_POSITION`, `HIDE_MINI_WINDOW`,
  `IS_MINI_WIN`, `TOGGLE_MINI_WINDOW_VISIBLE_BY_OPACITY`, `GET_MAIN_WINDOW_FOCUS_STATUS`,
  `SET_TRANSFER_FINALIZING`, `FOCUS_MINI_WINDOW`, `FLOATING_BALL_STATUS_CHANGED`,
  `SHOW_DIALOG_TO_CONNECT`, `SHOW_CHANGE_MAIN_WINDOW`, `OPEN_SCREEN_PATH`, `OPEN_GENERAL_SETTING`,
  `OPEN_XIAOBU_SETTING`, `OPEN_FEEDBACK_SETTING(_EXT)`, `OLD_CLIENT_EXISTS`, `CLOSE_THE_NEW_CLIENT`
  (voir regroupement `miniwindow/index.vue:154-633`, `useRcDrag.js:120,144,250`).
  Canal `mini_window` (`C:common/ipc/IpcChannel.js:8,17-20`). `FmTransferEvents.SHOW_MINI_WINDOW` /
  `HIDE_MINI_WINDOW` / `LISTEN_SYSTEM_DRAG` / `SET_MINI_ALWAYS_VISIBLE` (`uploaddownload:74,177`).
- **Fonctions UX** : drag&drop fichiers PC→téléphone depuis la mini-fenêtre (zone de dépôt),
  opacité/épinglage (« always visible »), masquer jusqu'au redémarrage, click-through,
  `PULL_PHONE_DATA` (nom appareil), `GET_AND_UPDATE_DEVICEINFO` (batterie).
- **Cast ?** Indirect (le bouton cast de la mini-fenêtre émet `CAST_START`).

### F15 — Floating ball + assistant Xiaobu (Breeno)
- **Écrans** : `R:render/views/floatingball/index.vue` + `components/HoverMenuView.vue`
  (« Ask Breeno » `XB_ASK_XIAOBU`) et `ContextMenuView.vue` (Settings / « Hide until next launch » /
  « Disable Floating Ball ») ; `R:render/views/xiaobuAssistant/index.vue` (webview Xiaobu, états
  `loadFail.vue` / `noNetwork.vue`), `Headpiece.vue`/`HeadpieceWin.vue`,
  `SettingSubpages/XiaobuAssistant.vue` (interrupteur « Floating Ball », `SET_ENABLED` / `GET_ENABLED` /
  `STATUS_CHANGED` / `READY`).
- **IPC** : `FloatingBallEventType` (L541-569) : `SHOW_MENU`, `HIDE_MENU`, `MOVE_WINDOW`,
  `START_DRAG`/`END_DRAG`, `FOCUS_WINDOW`, `SET_IGNORE_MOUSE`, `SET_IGNORE_MOUSE_EVENTS`,
  `START_GLOBAL_MOUSE_LISTENER`/`STOP_GLOBAL_MOUSE_LISTENER`, `XIAOBU_CLICK`, `HIDE_UNTIL_RESTART`,
  `DISABLE_ASSISTANT`, `OPEN_SETTINGS`, `GET_BALL_MENU_POSITION`, `GET_SCREEN_INFO`,
  `GET_ALL_DISPLAYS`, `SET_ENABLED`/`GET_ENABLED`, `STATUS_CHANGED`, `WINDOW_SHOW`/`WINDOW_HIDE`,
  `GET_PENETRATION_GUARD_STATUS`, `EMERGENCY_DISABLE_PENETRATION`, `RESUME_NORMAL_PENETRATION`,
  `SET_MENUS_FOCUS`, `READY` ; `XiaobuEventType` (L523-538) : `XIAOBU_CLICK`, `XIAOBU_WINID`,
  `XIAOBU_CREATWIN`, `XIAOBU_OPENWIN`, `XIAOBU_HAS_PRELOAD`/`SET_HAS_PRELOAD`,
  `NEED_OPEN_XIAOBU`, `XIAOBU_SET_STORE`/`GET_STORE`, `XIAOBU_UPDATE_TOKEN` (`xiaobuAssistant:234`),
  `XIAOBU_TOKEN_INVALID`, `XIAOBU_WEBVIEW_READY` (`:98`), `XIAOBU_GET_SIDEBAR_WIDTH`,
  `XIAOBU_CLOSE_WINDOW` ; `PublicEventType.*` (aperçu image / stop drag dans la webview,
  `xiaobuAssistant:221-225`).
- **Cast ?** Non. Alimenté par une webview Xiaobu (cloud Breeno, Chine) + une BrowserWindow flottante
  gérée par le main (click-through, multi-écrans).

### F16 — Contrôle à distance du PC depuis le téléphone (`/remotecontrol`, service `rc`, scope 5)
- **Écrans** : `R:render/views/remotecontrol/index.vue` (2504 l.) :
  - page d'accueil : état (« Remote control turned off », « Connecting to server… », « Available »,
    « Remote control unavailable », « Connected », « Offline », « No internet connection »),
    données d'appareil (`RM_DEVICE_NAME`, « Device online »), bouton **Allow remote control**
    (`RM_ALLOW`), bannière d'autorisations (`RM_AUTHORIZE_TIP`, « Authorize now » →
    `PermissionGuideModal.vue` : Screen Recording / Accessibility / Microphone / Full Disk Access /
    Automation — noms macOS), section « Remote control instructions » (`RM_HOW_CONTROL`) avec les
    étapes par type de machine (MacBook 13+/12-, Mac desktop, Windows), « Prevent automatic sleeping »
    (`RM_NO_AUTOMATIC_SLEEP`), **historique de connexion** (`RM_HISTORY`,
    `HistoricalConnection/index.vue` : `get_history_list` / `delete_history_list`),
    méta « Control this device ({0}) » + chrono + bouton **Disconnect**.
  - **méthodes de connexion** (`RCConnectionFunction/`): `TheMethodCard.vue` (« Method 1 / Method 2 »,
    « Recommended », « Settings »), `AccountConnection.vue` (**même compte** : « Sign in to the same
    account on your phone… », bouton Sign in), `PasswordConnection.vue` /
    `PasswordConnectionEurope.vue` (**mot de passe** : « Device code » + « Connection password » +
    bouton Copy, type de mot de passe — aléatoire manuel / à chaque connexion / quotidien à minuit /
    personnalisé / désactivé `RM_NOTALLOW_PASSWORD` —, `PasswordChangeDialog.vue` : nouveau + confirmation,
    « Last updated: {0} »), erreurs (`RM_WRONG_PASSWORD`, `RM_DEVICE_EXIST`, `RM_INIT_EXCEPTION`,
    `RM_DEVICE_ERROR_STATE` → codes `5202-5205`, `4200-4204`, `remotecontrol/errorCode.js:16-52`).
  - **fenêtres/menus RC** : `components/checkwindow.vue` (« Disconnect this device? » / « One or more
    files are being downloaded. Disconnect? »), `specialwindow.vue` (caractères interdits),
    `dragAreaRMC.vue` (drag fichiers vers le téléphone), `name_bar.vue`, `specialwindow`.
  - **mini-fenêtres RC** : `MiniWindows/DragWindowRMC`, `MiniWindows/RemoteControl/*`
    (`SHOW_REMOTE_MINI_WINDOW` / `CLOSE_REMOTE_MINI_WINDOW` / `COMFIRM_DISCONNECT_REMOTE_CONTROL` /
    `LOCK_DEVICE` / `DISCONNECT_REMOTE_CONTROL_FROM_MINI_WINDOW` / `SHOW_DISCONNECT_CHECK_WINDOW`,
    L234-241), `MiniWindows/RMCProgressor/{upload,download}.vue`, `useFileDiff.js`.
- **IPC** (renderer→main) : `RemoteControlDeviceEventType.UPDATE_DEVICE` (déclare/modifie le device
  RC : `remotecontrol/index.vue:702`, `PasswordConnection.vue:404`,
  `PasswordConnectionEurope.vue:145`, `registerDevicesHelper.js:73`, `errorCode.js:149`),
  `RemoteControlConnectEventType.CONNECT_INIT` (`remotecontrol/index.vue:1834`),
  `CONNECT_START`/`CONNECT_STOP` (abonnements), `DELETE_CACHES`, `DELETE_ICON`,
  `RECORD_SCREEN_PERMISSION_CALLBACK`, `RESTART_SESSION_CALL`, `DATA_TRANSFER_CALLBACK`,
  `REMOTE_CONTROL_CALLBACK(_STOP)`, `REMOTE_FILE_CALLBACK(_STOP)`, `REMOTE_ALL_CALLBACK(_STOP)`,
  `FILE_TRANSFER_CALLBACK`, `FILE_TASK_TRANSFER_CALLBACK`, `AUXILIARY_PERMISSION_CALLBACK`,
  `CONNECT_TIMEOUT` (`home:856`).
  Main→renderer : `PULL_PHONE_DATA` (`remotecontrol:1508`, `home:895`, `miniwindow:619`,
  `Draglittle:23`, `DragWindowRMC:411,1237`, `RMCProgressor/*`), `DEVICE_ID_CODE`
  (`PasswordConnection:781`, `remotecontrol:888`), `WS_STATE` / `GET_WS_STATE`
  (`remotecontrol:391,1540`, `home:864,1208`), `CONTROL_STATE` (`home:883`), `PC_DEVICE_NAME`
  (`home:878`), `GET_CONNECT_METHOD` (`FunctionSettings:385`),
  `RemoteControlSettingsEventType.LOCK_SCREEN_AFTER_END_SWITCH` / `LOCAL_CONNECT_STOP_STATE`
  (`remotecontrol:536`, `checkwindow:74`), `RightClickType.GET_REMOTE_CONNECTION_STATE`
  (`App.vue:109,133`, `home:461,814`), `UserStateEventType.REGISTER_REQUIRED`
  (`remotecontrol:590`, `PasswordConnection:268`, `home:1014`).
- **HTTP rc (`scope=5`)** : `GET /rc_and_rf_event?scope=5&params=btoa(encodeURIComponent(JSON))`
  (contrôle du mode remote-file/remote-control ; `remotecontrol:564,917`, `checkwindow:98`,
  `QuitConfirmDialog:65`), `/prevent_sleep_event?scope=5` (`remotecontrol:959`),
  `/set_audio`, `/client_set_mute`, `/lock_screen`, `/get_system_version` (`home:2249-2340`),
  `/get_history_list` / `/delete_history_list` (`HistoricalConnection:153,194`),
  `/set_file_path?scope=1` (`remoteControl.js:158`),
  transferts RC : `/send_file`, `/retry_send_file`, `/cancel_file_task`, `/check_file_task_status`,
  `/get_file_task_info`, `/ping_file_task`, `/data_trans_session`, `/data_trans_session_encode`
  (`DragWindowRMC`, `RMCProgressor/*`). Dsp : `/get_local_device?scope=2`
  (`remotecontrol:1010`, `errorCode.js:59` → `local_device_id`, `local_module_id`, `client_device_id`).
- **Réseau / cloud** : le `rc-service` ouvre un **WebSocket de signalisation** avec le cloud
  `https://remotedesktop-api-gl.allawntech.com` (prod) / `https://remotedesktop-api-gl.wanyol.com`
  (test) (`C:common/appinfo/index.js:240-246`) — d'où `WS_STATE`/`GET_WS_STATE`, et l'enregistrement
  du device (`UPDATE_DEVICE` : `oafDeviceId`, `moduleId`, `password`, `deviceClientId`,
  `remoteControlSwitch`, `allowPasswordConnect`).
- **Cast ?** Non — flux vidéo/clavier du contrôle à distance passent par `rc-service` (WebRTC/cloud),
  pas par `cast-service`.

### F17 — Paramètres (`/home/settings`, dialogue)
- **Écran** : `R:render/views/settings/index.vue` — menu latéral : **General** (`SET_GENERAL`),
  **Multi-Screen Connect** (`MS_NAME`), **Remote control** (`RM_CONTROL`), **Help & feedback**
  (`SET_HELP`, masqué si GDPR/export), (`SET_FUNCTION`, `SET_REMOTE`, `SHORTCUT_KEY` commentés)
  (`settings/index.vue:76-100`). Le panneau « Multi-Screen Connect » est
  `CastScreenSettings.vue` (mac/linux) ou `WinCrossScreenInterconnection.vue` (Windows) ; `RemoteSettings.vue`.
- **GeneralSettings.vue** (849 l.) : **Device name** (`SET_LOCAL_NAME`),
  **Launch at startup** (`SET_AUTO_START`, `OPEN_LAUNCH_STATUS`/`CLOSE_LAUNCH_STATUS`),
  **When closing window** (`WIN_SET_CLOSE_MAINWINDOW` : *Minimize to tray* / *Close app*,
  `SETTINGS_CLOSE_MAIN_WINDOW_EXECUTION`), **Alert sound** (`SET_TIP_SOUND`,
  `SETTINGS_PROMPT_SOUND`), **File storage location** (`SET_STORE_PATH`, boutons **Open folder**
  `SET_VIEW_PATH` → `PATH_OPEN_DEFAULT_FOLDER`, **Change location** `SET_ALTERNATE_PATH` →
  `PATH_UPDATA_MODIFY_FOLDER` + `PATH_CHECK_DEFAULT_FOLDER`, retours `SETTINGS_TEXTCONTENT` /
  `PATH_UPDATA_MODIFY_FOLDER` / `LOCAL_DEVICE_NAME_CHANGE_CB`), **App version** + **Check for updates**
  (`SET_DETECTION`, `UPDATE_GET_UPDATE_INFO`, `UpdateDialog`), **User Experience Program** (`SET_PLAN`,
  `SETTINGS_EXPERIENCE_STATUS`), **About O+ Connect** (`SET_ABOUT` → `RegardingInternet.vue` :
  User Agreement / Privacy Notice / Open Source Statement, `SETTINGS_OPEN_DOCX` / `SETTINGS_OPEN_BROWSER`),
  options de debug : niveau de log (`SETTINGS_LOGLEVEL`), devtools (`SETTINGS_OPEN_DEVTOOLS`),
  bascule d'env de compte (`LOGIN_CHANGE_TEST_ENV`), `CHANGE_OPEN_DEVICE_NAME`,
  `GET_GENERAL_CONFIG` (`settings/index.vue:231`), `GET_APP_CONFIG_PATH_TO_CONTENTS` (`:222`).
- **CastScreenSettings.vue / WinCrossScreenInterconnection.vue** :
  **qualité d'image** (`SET_IMAGE_QUALITY_AUTO|LOW|HIGHT|SUPER`,
  `SETTINGS_IMAGR_QUAILTY` → `/update_senseless_toggle_status?scope=9`),
  **Auto connect** (`SET_AUTO_CONNECT`, `SETTINGS_AUTOMATIC_STATUS`),
  **Content sync** (`SET_CONTENT_SYNC`) : Sync notifications / Hide notification details /
  Sync clipboards / New file reminders / App relay (`SETTINGS_NOTIFICATION_SYNCHRONIZATION`,
  `SETTINGS_CLIPBOARD_SYNCHRONIZATION`, `SETTINGS_FILE_STATUS`, `SETTINGS_APPLICATION_RELAY`),
  **edge auto-hide** (`SETTING_EDGE_AUTOMATIC_HIDING`), **always on top** 
  (`SETTINGS_ALWAYS_DISPLAY_FRONT_OTHER_WINDOWS`), permissions notifications
  (`GET_SYSTEM_NOTIFICATION_SWITCH_STATUS`, `OPEN_NOTIFICATION_PREFERENCES`,
  `CHANNEL_PERMISSION_GUIDANCE_WINDOW`) ; chaque toggle fait aussi
  `GET /update_senseless_toggle_status?scope=9&params=btoa(JSON)`
  (`CastScreenSettings.vue:224`, `WinCrossScreenInterconnection.vue:131`, `FunctionSettings.vue:131`, `RemoteControlSettings.vue:83`).
- **RemoteControlSettings.vue** : « Disable password » (`RM_NOTALLOW_PASSWORD`) et
  « Lock PC screen after session ends » (`SET_LOCK_SCREEN`,
  `RemoteControlSettingsEventType.*`), même endpoint `update_senseless_toggle_status`.
- **HelpAndFeedback.vue** (497 l.) : FAQ par catégories + **Send feedback** (formulaire :
  `FeedbackInformation.vue` — catégorie, description, contact, pièces jointes ≤ {0} fichiers / JPG-PNG-BMP
  max 5 Mo, **Send error report** = upload des logs `SETTINGS_UPLOAD_CLOSE` / `SETTINGS_UPLOAD_ERROR`,
  `UPLOAD_LOGGER_FILE` ; `FeedbackSubmit`/`FeedbackCompleted`/`FeedbackFail`, `SETTINGS_PASTE` /
  `SETTINGS_AFFIX` pour coller une capture). Back-end : `httpService.js` + `helpFeedback.js` →
  base `https://rest-cn-feedback.heytapmobi.com` (prod) : `feedback-app/faqcateType/queryAppFaqcateTypeList`,
  `/feedback-app/faq/queryAppFaqList`, `/feedback-app/hotFaq/queryHotFaqById`,
  `/feedback-app/feedbackfirsttype/querytypelist`, `/feedback-app/feedback/v1/uploadFeedback`
  (`S:main/settings/helpandfeedback/helpFeedback.js:6-51`, `httpService.js:16-52`).
- **XiaobuAssistant.vue** (§F15).

### F18 — Mise à jour
- **Écrans** : `SettingSubpages/components/UpdateDialog.vue` + `home/components/UpdateNewToast.vue` +
  pastille sidebar (`SET_HASNEW`, `SET_INSTALL_NEW`). Textes : « Update available », « About {0} MB »,
  « Updating… {0} », « Restart O+ Connect », « Continue in background », « Later », « Cancel update »,
  « Failed to update » (codes : pas de réseau / pas d'espace / autre).
- **IPC** : `UpdateEventType` (L377-388) : `UPDATE_GET_VERSION`, `UPDATE_GET_UPDATE_INFO`
  (`home:1697,1805,2901,3109`, `GeneralSettings:438`, `UpdateDialog:145`, `ExpandSidebar:316`),
  `UPDATE_DOWNLOAD_START` / `UPDATE_DOWNLOAD_CANCEL` / `UPDATE_DOWNLOAD_PROGRESS` /
  `UPDATE_DOWNLOAD_FINISH` / `UPDATE_DOWNLOAD_FAIL` / `UPDATE_INSTALL_RESTART` / `UPDATE_QUIT`,
  `UPDATE_OPEN_SETTING_AND_CHECK_UPDATE` (`home:3019`).
- **Réseau** : serveur de mise à jour (main). Non cast.

### F19 — Aperçus image / vidéo (fenêtres dédiées) + miniatures
- **Fenêtre image** (`/picture_preview_window`,
  `R:render/views/picturepreviewwindow/picture_preview_window.vue`, 1300+ l.) : barre d'outils
  **Zoom in / Zoom out** (`FM_OPERA_MINI_PREVIEW_ENLARGE/NARROW`), **Rotate left/right**
  (`FM_OPERA_LEFT_ROTATION`/`RIGHT_ROTATION`), **Copy**, **Save** (`FM_TRANSFER_OPEN_DIRECTORY_LABEL`),
  **Delete** (`UTILS_DELETE`), succès « Saved to PC » / « Copied » ; navigation précédent/suivant.
  Ouverte par le main sur `RECENT_FILE_METHODS.CLICK_ON_THE_EVENT`
  `{cmdType:'createPicturePreviewWindow', cmdBody:{data:{fileList:'<json>', fileListIndex}}}`
  (`ipcHelper.js:220-233`, `fileOperation.js:1023…1308`). IPC dédié
  `PicturePreviewWindowEventType` (L127-136) : `CLOSE_PREVIEW_WINDOW`,
  `PREVIEW_WINDOW_SIZE_CHANGED`, `SHORTCUT_ENLARGE`, `SHORTCUT_NARROW`,
  `SHORTCUT_ROTATE_ANTI_CLOCK`, `SHORTCUT_ROTATE_CLOCK`, `SHORTCUT_PREVIOUS`, `SHORTCUT_NEXT`
  (+ `DOWNLOAD_FINISHED` dans la version `C:common/ipc/IpcChannel.js:49`), canal
  `picture_preview_window` (`IpcChannel.js:10`). Autres IPC :
  `AiSearchServerType.LOCAL_FILE_OPERATE` (`:1305`), `UpdatedFileStatus.MINI_SEND` (`:1309`).
- **Fenêtre vidéo** (`/prewindows`, `video_preview_window.vue` + `SystemBtn.vue` + `videopre.js`) :
  lecteur embarqué (flux HTTP local), bandeau « Save this video to your PC for smoother playback. »
  (`FM_SUGGESTION_SAVE_PLAY`). Ouverte par `openVideoPREVIEW` puis `get_video_url`
  (`ipcHelper.js:236-247`) ; `VideoPreviewWindowEventType` (L139-145) :
  `CLOSE_PREVIEW_WINDOW`, `OPEN_PREVIEW_WINDOW`, `PREVIEW_WINDOW_SIZE_CHANGED`, `SEND_VIDEO_URL`,
  `CHECK_VIDEO_HEVC_ENVIRONMENT` (`fileOperation.js:852`, décide HEVC vs QuickTime/lecteur système),
  format supportés `video/avc|hevc|av01|vp9|vp8|webm` (`fileOperation.js:846-848`).
- **Miniatures** : serveur HTTP local (F08) — `thumbnail` par `fileId` ou par `?path=` b64.

### F20 — Fichiers : « nouveaux fichiers » (toasts) et centre de transfert
- **Écrans** : `/miniTips` (`recentfilepromptswindow/mini_tips.vue`, `mini_tips_mb.vue`),
  `min_llately.vue` (« Recent files » avec vignettes et drag), `MiniWindows/Drag2UploadBoard`,
  `UploadDownloadModal` (F08), `NotificationType`/`FmTransferEvents.NOTICE_*`.
- **IPC** : `LatestFilesType` (L339-346) : `OPEN_THE_PROMPT_BOX`, `GET_FILE`, `GET_FILE_BACK`,
  `SENT_LATEST_FILE_LIST_W_MAIN` (`home:2782`), `LATEST_FILE_LIST` (`min_llately:282`),
  `WIN_RESTORE` ; `RECENT_FILE_METHODS` (L348-355) : `GET_LATELY_LIST` (`min_llately:303`),
  `CLICK_ON_THE_EVENT`, `OPEN_THE_PROMPT_BOX`, `RECENT_FILE_CLICK`, `OPEN_ECENT_FILES`
  (`crossFile/index.vue:459`, `home:3176`), `SHORTCUTKEYS` (`interactive.js:676`).
  Oshare `file.recently.list` (`{type:1}`, `crossFile/service/index.js:147-156`).
- **Réglage** : « New file reminders » (`settingsEventType.SETTINGS_FILE_STATUS`, `NOTICE_ADD`,
  `SETTINGS_FILE_STATUS`).

### F21 — Menus contextuels et opérations locales
- `R:render/components/ContextMenu/index.vue` (menu fichiers : Open, Copy, Copy path, Rename, Delete,
  Details, Paste, drag), `AISearchContextMenu`, `AISearchDetailContextMenu`, `Filemove`, `DeleteFile`,
  `Detailedfile`, `addFolder`, `ConfrimDialog`.
- `AiSearchServerType.LOCAL_FILE_OPERATE` porte les actions sur les fichiers **locaux** (PC)
  (`ContextMenu:86,113`, `AISearchContextMenu:152-339`, `fileOperationLocal:57-360`,
  `Toast/index.vue:94`), `fileOperation.js` pour les fichiers **du téléphone** (`RECENT_FILE_METHODS.CLICK_ON_THE_EVENT`
  avec `cmdType` : `openNewfile`, `openVideoPREVIEW`, `createPicturePreviewWindow`…),
  `DragDropClipboardEventType.FILE_STATE_UPDATE` (`fileOperation.js:774`).
- `FmTransferEvents.OPEN_FILE_IN_DIR` / `OPEN_DIR` / `OPEN_SELECT_FILES` / `OPEN_SELECT_DIR`
  (`fileOperationCom/index.js`, `useFileDiff.js`), `PathSettingEventType.GET_STORE_PATH`
  (`useFileDiff.js:82`).

### F22 — Autorisations & permissions locales
- **Local Network** (macOS 15) : `OpenLocalNetworkPermissionDialog.vue` /
  `interconnection` (`MS_PERMISSION_TEXT`, `MS_OPEN_PERMISSION_NOW`),
  `ConnectionEventType.OPEN_LOCAL_NETWORK_PERMISSION_PANEL` (`home:2654`),
  `GET /check_local_network_permission?scope=1` (`home:2645`, sauté sous Windows),
  `PermissionEventType.CHECK_PERMISSION_BY_RENDERER` / `PERMISSION_STATUS_UPDATE`
  (`home:1377,1619,3174`), `LOCAL_PERMISSION_CALLBACK` / `CHECK_PERMISSION` /
  `LOCAL_PERMISSION_RESULT` (`crossFile/index.vue:406-409`),
  `PermissionEventType.PERMISSION_GUIDANCE_WINDOW_OPEN` / `PERMISSION_STATE` /
  `PERMISSION_APPLICATION` / `PERMISSION_GET_STATUS`, canal `permission_guidance_window`
  (`C:common/ipc/IpcChannel.js:12,29-37`), `PermissionGuideModal.vue:87,97`,
  `remotecontrol/index.vue:338,1793`.
- **Permissions téléphone** : `app.permissions` (oshare, `crossFile/service/index.js:135-144`),
  `CHANNLE_CROSS_FILE_ALL_FILE_PERMISSION` / `TRANSMISSION_PERMISSION` / `CHECK_PERMISSION`
  (`home:3137-3145`, `ipcPermissionCheck.js:17`), écrans `FM_GUIDE_ENABLE_TRANSFER_PERMISSION`.
- **Notifications PC** : `CHECK_NOTIFICATION_PERMISSION`, `OPEN_NOTIFICATION_PREFERENCES`,
  `OPEN_ACCESSIBILITY_SETTINGS(_WIDGET)` (F11).
- **Rosetta (macOS ARM)** : `processEventType.NEED_ROSETTA_INSTALL` / `CONFIRM_ROSETTA_INSTALL` /
  `CANCEL_ROSETTA_INSTALL` / `ROSETTA_INSTALL_START` / `SUCCESS` / `FAILED` / `ROSETTA_CHECK_PASSED`
  (`home:2718-2724,2915-2935`). N'existe pas sous Linux/Windows.

### F23 — Quitter / fermer / installeur / cohabitation
- `CloseDialog` (minimize/close/exit), `QuitConfirmDialog` (exit), `ExitClient` (ancien client O+),
  `ShutDownFileTrans` (transferts en cours au moment de quitter).
- `QuitEventType` (L449-454), `MiniWindowEventType.OLD_CLIENT_EXISTS` / `CLOSE_THE_NEW_CLIENT`,
  `settingsEventType.SETTINGS_GET_PC_CONNECT_RUNNING` (`home:2662`),
  `Disconnect.CONNECT_INTERRUPT` (`home:3199-3201`), `connectionState` (store),
  `FmTransferEvents.STORE_TASK_LIST` (`home:2122`), `processEventType.PROCESS_EXIT`.
- Unicité/nouvelle instance : `MiniWindowEventType.CLOSE_THE_NEW_CLIENT`, `ExitClient.vue`.

### F24 — Diagnostics / debug (hors produit, utile pour tests)
- `/test` (`R:render/views/test/index.vue` : appels `getDspUrl` bruts, listeners génériques),
  `/home/uploaddownload` (`views/uploaddownload/index.vue` : `MOCK模式`, logs de progression,
  `TOGGLE_MOCK_MODE`, `PERMISSION_MOCK`, `UPDATE_MAIN_UPLOADDOWNLOAD_CONFIG`,
  `GET_MAIN_UPLOADDOWNLOAD_CONFIG`, `IS_ADD_BY_TRANSFER`, `IS_MAIN_WIN`,
  `SET_MINI_ALWAYS_VISIBLE`, `LOCALE_CHANGE`, `AUTO_LOCALE_CAPTURE` ; accessible par
  `Cmd/Ctrl+T` en dev, `App.vue:179-186`), mode `--window-type=main` (`App.vue:151-153`).

### F25 — Internationalisation
- 89 fichiers `R:render/i18n/lang/*.js` (824 clés `en-US`), `en-US.js`/`fr-FR.js` : 878/894 l.
  `utils/encryptDecryptAES.js`, `LocalMultilingualism.vue` (changement de langue dans les paramètres,
  `SETTINGS_OPEN_BROWSER`), `FmTransferEvents.LOCALE_CHANGE` (`uploaddownload:132`),
  `GLOBAL_LANGUAGE_CHANGE` (outil de capture de mots, `main.js:52-69`, `miniwindow:141-148`),
  RTL (`isRTLLayout`, `aiSearch/hooks/useBreakpoint.js`).

### F26 — Télémétrie / stats (KPIs)
- `C:common/dcsreport/index.js`, `C:common/dcsreport/search_note_dcs.js`, `R:render/util/KPIManager.js`
  → `GET /statistics_record?scope=10` et `/statistics_record_raw?scope=10` sur `dsp-service`
  (`KPIManager.js:15,76`), événements `FM_*` d'eventTracking (`aiSearch/utils/eventTracking.js`,
  `aiSearchDetail/utils/eventTracking.js`, `KPIManager.updateDcsData*`).
- `R:render/util/KPIManager.js` et `R:render/util/printLog.js` (logs renderer→main via
  `R:render/bridge/logger/index.js`, `C:common/logkit/*`).

---

## 2. Flux transverses résumés (qui parle à qui)

```
Renderer ──IPC(ipcManager)──► main (background.js)
   │                              │
   ├─ HTTP GET pipe dspipc (scope 1/2/9/10)  ──► dsp-service ──► (EPI/SCP/SDP) téléphone
   ├─ HTTP GET pipe dsprcipc (scope 5)       ──► rc-service  ──► (WebSocket cloud) téléphone
   └─ HTTP GET localhost:<port>/thumbnail/*  ──► main (serveur fichiers local)
main ──HTTP /start_mirror, /change_*, /stop_mirror (pipe castipc)──► cast-service ──► (ODMF/WebRTC) téléphone
main ──spawn phoneCast.exe ["1","0"]──► cast-service
main ──neon-bridge (Rust N-API)──► transferts fichiers (FmTransferEvents), index local (AiSearch LOCAL_*)
dsp-service ──/dspevent──► main ──ipcManager──► renderer  (connect_callback, databus_callback, agent_found…)
cast-service ──/castevent──► main ──ipcManager──► renderer (cast_callback → castScreenStatusChanged…)
```

**Topics databus (dsp-service, topic `Oplus_MacConnect`)** — `docs/REVERSE-LAN-16.md` §4.4 :
- PC→tel : `pcAbility` (`{PCVersion, CastAbility, GameCastAbility, Synergy_CastUnlock_Version,
  crossdeviceClipboardVersion, Notice_ClipBoard, Notice_CrossDevice, Notice_MaterialFlow,
  Synergy_CastUnlock_Mode}`), `MacClientVersion`, `Synergy_CastUnlock_Version/Mode`, `castExit`,
  `pcSsid`, `Notice_AppRelay`, `Notice_CrossDevice`, `Notice_MaterialFlow`, `Notice_ClipBoard`
  (`MoreFeatures.vue:165-186`, `castScreenState.js:633-652`).
- Tel→PC : `switchStatus`, `phone_start_mirror`, `batteryInfo`, `apInfo`, `http_msg`,
  `VerificationCode`, `DeleteVerificationCode`, `PcClickVerificationCode`, `all_recent_app`,
  `install_app`, `uninstall_app`, `Notice_*`, `clipboard_state_*`, `clipboard_data`, `incallui_info`.
- Topics notifications : `Oplus_HeySynergy_PcConnect_SyncNotification`, `…_Subscriber` (publisher PC),
  `…_Publisher` (subscribe PC) (module 18).
- Topic cast (cast-service 17.x) : `Oplus_Cast` (`cast_ability_sync`, `rsp_odmf_key`) — pas le main.

**Ports/protocoles téléphone** (rappel `docs/REVERSE-LAN-16.md` §1-3) : UDP/TCP **10150** (SDP
QUERY/ANNOUNCE + TCP), **SCP 10152** (téléphone client), **EPI 46888/47888/48888**, ODMF/WebRTC
(signalisation TCP), WFD/HeyCast 14.x : **7236-7238** RTSP + RTP/MPEG-TS (hors 16.0.33 ODMF).

---

## 3. Priorisation 1:1 pour un utilisateur Windows (ce qui est nécessaire, dans l'ordre)

### P0 — Sans ça l'app ne fait rien (à valider en premier sur le téléphone branché)
1. **Découverte LAN** (UDP 10150 multicast + réponse ANNOUNCE + TCP 10150) →
   `onAgentFound` → `PUSH_SEARCH_DEVICES_TO_DEVICE_LIST_EVENT` / `PUSH_SEARCH_DEVICES_EVENT`
   (`mydevice/index.vue:1124`, `docs/REVERSE-LAN-16.md` §1).
2. **Connexion EPI/SCP** (téléphone client) → `connect_callback onConnected` avec `device_id,
   device_name, device_type=8, device_address, is_same_account, connect_type` + `/get_remote_device`
   avec `lan_ip` (`ConnectMainDialog:379-496`, `home:2060`, `/tmp/ui_map.md` §2-6). **C'est ce qui
   ferme la popup QR/USB et crée la carte.**
3. **`switchStatus` databus** (key `value` = JSON `{OPverionCode, Synergy_CastUnlock_Version,
   crossdeviceClipboardVersion, CastAbility>=1000, GameCastAbility, CrossNotifyAbility,
   Resolution:"WxH", BigResolution, PhoneModel}`) → `HAVE_CAST_ABILITY` →
   `isHaveCastButton=true` : **sinon la tuile Screencast, l'entrée sidebar et `/screen` sont
   masqués** et `phone_width/height` = 0 (`background.js@185174`, `/tmp/ui_map.md` §6, `/tmp/cast_map.md` §2).
4. **Route `/request_connection` (dsp)** + `/stop_connection` + `/cancel_connection` +
   `/get_qr_info` + `/get_usb_device_list` (absentes de `src/dsp-service/ipc/routes.py` d'après
   `/tmp/ui_map.md` §5) — pour que le clic « Connecter »/« Déconnecter » et les QR/USB ne tombent pas
   en 404.
5. **Miroir** : main → `/start_mirror?...}}` + `cast_callback` `cast_service_enable` puis
   `onCastSuccess` (`docs/REVERSE-LAN-16.md` §4.3, `/tmp/cast_map.md` §2) ; **rendu vidéo dans la
   fenêtre de l'app** (reparentage XID/GstVideoOverlay, `/tmp/cast_map.md` §3) : sans ça
   « projection » n'affiche rien dans l'app.
6. **`/get_channel_local_ip` → `{"ip":…}`** (sinon `local_ip` vide dans `/start_mirror`) et
   `publish_message` fonctionnel (dsp-service) — nécessaires aux toggles et au cast.

### P1 — Cœur de l'expérience quotidienne (miroir + fichiers)
7. **Contrôle du téléphone depuis la fenêtre de cast** (souris/clavier + raccourcis
   `screen_control/zoom_in/zoom_out/screen_shot/screen_home`, `/change_set_short_cut_key`) —
   côté cast-service, réglages déjà exposés par l'UI (`ShortcutKeySettings.vue`, `SettingDialog.vue`).
8. **Qualité d'image** (`/change_image_quality` : auto/720/1080/1440) et **sortie audio**
   (`/change_audio_output` : PC=0 / téléphone=1, `onAudioOutputChanged`) + **déverrouillage auto**
   (`/change_phone_lock`, `lockOptions`) — réglages du `SettingDialog` du miroir.
9. **Explorateur de fichiers (CrossFile)** : oshare `file.root`, `file.category.query`,
   `file.path.list`, `file.select.path`, `album.list`, `app.permissions`, `fuse.file.search`,
   `fuse.album.search` via `fetch_file_request`/`fetch_file_response` (sessionId, 20 s, 1001 =
   My Files absent) ; les 12 catégories de la sidebar ; opérations renommer/supprimer/déplacer/
   nouveau dossier ; liste des apps du panneau `/screen` (`all_recent_app`/`install_app`/
   `uninstall_app`, wallpaper via `http_msg`).
10. **Upload/download** (`FmTransferEvents.UPLOAD_FILE2_PHONE` / `DOWNLOAD_FILE_FROM_PHONE` /
    `DOWNLOAD_FILE_WITH_CACHE` / `GET_THUMBNAIL` / `QUEUE_*` / `REGISTER_RECEIVE`) + **modal
    transferts** (Sent/Received, progression, Stop, Go to folder) + **mini-fenêtre** avec zone de
    dépôt (drag&drop PC→téléphone, `LISTEN_SYSTEM_DRAG`).
11. **Miniatures** : serveur HTTP local + `sendprot` (port) + `/thumbnail/<fileId>/<b64>` et
    `/thumbnail/?path=` (sinon grilles sans images et aperçus cassés).
12. **Aperçus** : image (`createPicturePreviewWindow` + raccourcis zoom/rotation/précédent/suivant +
    save/delete/copy) et vidéo (`openVideoPREVIEW` + `get_video_url` + `CHECK_VIDEO_HEVC_ENVIRONMENT`).
13. **Mini-fenêtre flottante** (`/minwindows`) : états déconnecté/connecté/en transfert/en RC,
    hide/show, opacité, always-on-top, `GET_MINI_BOUNDS`/`SEND_MINI_BOUNDS`, bouton cast, bouton
    notifications, drag&drop.

### P2 — Fonctions très visibles mais secondaires
14. **Synchronisation des notifications** : topics `Oplus_HeySynergy_PcConnect_SyncNotification`
    (+ `_Subscriber`/`_Publisher`), toggles `Notice_CrossDevice` / `Notice_MaterialFlow` (et `Notice_AppRelay`, `Notice_ClipBoard`), centre de notifications du main, `OPEN_NOTIFICATION_PREFERENCES`,
    `CHECK_NOTIFICATION_PERMISSION`, `notificationPermissions` (`home:582`),
    `ConnectSendOpSwitchStatus`.
15. **Presse-papiers synchronisé** : `Notice_ClipBoard`, `clipboard_data`/`clipboard_state_*`,
    `crossdeviceClipboardVersion=2000`, presse-papiers main (texte riche) + clipboard de fichiers
    (`drag_drop_clipboard`).
16. **Nouveaux fichiers** (`file.recently.list`, `mini_tips*`, `LatestFilesType`,
    `Notice_MaterialFlow`).
17. **Recherche** : fichiers téléphone (`fuse.file.search`/`fuse.album.search`), données locales PC
    (`AiSearchServerType.LOCAL_SEARCH`/`LOCAL_THUMBNAIL`/`LOCAL_FILE_OPERATE`/`CHECK_FILE_STATUS`,
    `FILE_SEARCH_INIT`), IA téléphone (`ask.query`, `AI_SEARCH_PRONOUNCE`, `AI_SEARCH_SWITCH`).
    Les **notes** (webview cloud OPPO + `owork`) peuvent être désactivées/grisées si pas de compte.
18. **Paramètres** : général (nom appareil, démarrage auto, fermeture → tray, son, dossier de
    réception, MAJ, UX program), multi-écran (qualité, auto-connect, content sync),
    `update_senseless_toggle_status?scope=9` (persistance côté dsp), `get_general_config`.
19. **Drag depuis l'écran du téléphone** (`DRAG_ACROSS_SCREENS`,
    `screen.mirroring.addfiles`/`startdragremote`, `CAST_SCREEN_DRAG`).
20. **À propos / aide & feedback / mise à jour** : `SETTINGS_OPEN_DOCX`/`OPEN_BROWSER`,
    `UPDATE_*`, feedback HTTP (hors ligne = dégradation acceptable, mais prévoir le message).

### P3 — Nécessite le cloud OPPO ou un service séparé (peut être « visible mais inactif »)
21. **Compte HeyTap** (`login.html` + SDK web, `LOGIN_*`) : nécessaire seulement pour la connexion
    auto même compte, les Notes, la méthode 1 du contrôle à distance et Xiaobu.
22. **Contrôle à distance (rc-service, scope 5)** : `/rc_and_rf_event`,
    `/prevent_sleep_event`, `/set_audio`, `/client_set_mute`, `/lock_screen`, `/get_system_version`,
    `/get_history_list`, `/delete_history_list`, `/set_file_path`, `/send_file` / `/retry_send_file` /
    `/cancel_file_task` / `/check_file_task_status` / `/get_file_task_info` / `/ping_file_task` /
    `/data_trans_session(_encode)`, enregistrement device (`UPDATE_DEVICE` → `oafDeviceId`,
    `moduleId`, `password`, `deviceClientId`), WebSocket cloud
    `remotedesktop-api-gl.allawntech.com`, `WS_STATE`/`CONTROL_STATE`/`PULL_PHONE_DATA`,
    mini-fenêtre RC et `RMCProgressor`.
23. **Notes** (webview `owork/desknote` + `NoteEventType` complet + recherche dans les notes).
24. **Xiaobu / floating ball** (`FloatingBallEventType`, `XiaobuEventType`, webviews Breeno).
25. **Projection de jeu (Esports)** : uniquement si `GameCastAbility >= 1000` (Windows) et
    `/start_gamecast_setting`, `SHOW_ESPORTS_SETTING_DIALOG`.
26. **Télémétrie / KPIs** (`statistics_record?scope=10`), `dcsreport`.

### P4 — Non fonctionnel / spécifique Windows-macOS
- Rosetta, Full Disk Access/Automation/Screen Recording (macOS), `check_local_network_permission`
  (macOS), `LOCAL_NETWORK_PERMISSION_PANEL`, `AudioDriverEventType` (macOS).
- `SETTINGS_OPEN_DEVTOOLS`, `SETTINGS_LOGLEVEL`, `LOGIN_CHANGE_TEST_ENV`, page `/uploaddownload`
  (mock), `/test`.
- Mise à jour auto (serveur OPPO), télémétrie.

---

## 4. Points à vérifier / risques identifiés pendant l'inventaire

1. **`switchStatus` est le verrou universel** : sans lui, pas de cast, pas de `Resolution`
   (`phone_width/height`), pas de `PhoneModel`, pas de liste d'apps exploitable. Un `switchStatus`
   avec `CastAbility < 1000` masque aussi tout (garde `getNewKey().dev.CastAbility >= 1000`).
2. **Le renderer n'implémente aucun contrôle d'entrée** (F07) : tout le tactile/clavier du téléphone
   est dans le cast-service ; l'UI n'offre que raccourcis + réglages → à prévoir côté `cast-service`
   (fenêtre native ou intégrée par XID, `/tmp/cast_map.md` §3).
3. **La vidéo n'est jamais peinte par Electron** (aucun `<video>` dans `views/screen`) : le 1:1
   « miroir dans la fenêtre » est un problème d'intégration de fenêtre X11 (GstVideoOverlay/XID),
   pas de renderer.
4. **Deux canaux « fichiers » distincts** : oshare (`fetch_file_request`/`fetch_file_response`, JSON
   avec `api`, `header{clientVersion,apilevel}`, `body`, `sessionId`) pour l'explorateur/recherche VS
   `FmTransferEvents` (neon-bridge) pour les transferts/monitorage. Ne pas les confondre : les
   miniatures passent par le serveur HTTP du main, pas par ces canaux.
5. **Codes d'erreur oshare à respecter** : `statusCode 1001` ⇒ écran « My Files uninstalled »
   (`fetch.js:43-49`), `result.statusCode 530` ⇒ retry (catégorie/album), timeout 20 s (5 min pour
   les recherches), `result.api == 'file.monitor'` = réponse non corrélée au `sessionId`.
6. **Endpoints dsp manquants côté Linux** (à confirmer sur le code actuel) : `/request_connection`,
   `/stop_connection`, `/cancel_connection`, `/get_qr_info`, `/get_usb_device_list`,
   `/discovery_query`, `/probe_devices`, `/enable_senseless_discovery`,
   `/check_local_network_permission`, `/update_senseless_toggle_status`, `/statistics_record(_raw)`,
   `/init`. Cf. `/tmp/ui_map.md` §5 (liste `routes.py:20-53`).
7. **`cast_callback` : `msg` non parsé pour `cast_service_enable`**, mais JSON obligatoire pour
   `onCastSuccess`/`onFailed`/`onCastEnd` (sinon la promesse du `registerIpcEventCallback` échoue et
   le service est arrêté) ; `/start_mirror` doit accepter le suffixe `}}` littéral
   (`docs/REVERSE-LAN-16.md` §4.5).
8. **Port du serveur de miniatures** : poussé par `sendprot` (canal `httpserver`), sinon
   `localStorage.thumbnail_server_port` / `eleStore('localPort')` — si le main Linux ne pousse pas ce
   port, toutes les vignettes tombent sur l'icône par défaut (`getDefaultIconUrl`).
9. **`PUSH_SEARCH_DEVICES_TO_DEVICE_LIST_EVENT` ne crée pas la carte** si le device n'est pas déjà
   dans `eStore('devicesList')` (`/tmp/ui_map.md` §2) : c'est `onConnected` qui crée l'entrée.
10. **`device_type`** : le renderer attend `8` (PHONE) / `10` (PAD) (`C:common/enums/index.js:7-10`) ;
    le shim actuel met `1` par défaut (`/tmp/ui_map.md` §5 point 6).
11. **`publish_message` (databus) est aussi utilisé par le renderer** (toggles `Notice_*`,
    `castScreenState.js:633-652`) et par le main (`pcAbility`, `MacClientVersion`, `castExit`,
    `pcSsid`) : la route doit être disponible et le topic `Oplus_MacConnect` publié/souscrit.
12. **Traces de versions antérieures** : `CrossFileChannelType.CHANNLE_CROSS_FILE_FETCH_LIST`/`FETCH`/
    `BACK_LIST`/`BACK_MENU`/`BACK` (socket direct) coexistent avec le modèle requête/réponse actuel ;
    `ScreenCastType.OPEN_SCREEN_CAST` et `MiniWindowEventType.OPEN_SCREEN_PATH` sont définis mais
    émis par personne côté main (cf. `/tmp/cast_map.md` §1).
13. **`NEW_YEAR`/dates** : aucun point bloquant.
14. **Alertes i18n incomplètes** : quelques clés vides dans `en-US.js` (`SET_IMAGE_QUALITY_ULTRA_CLEAR`,
    `EMOVE_ALL_TITLE`…, `MS_` divers) → ne pas s'en étonner à l'exécution.
15. **Hors périmètre UI mais nécessaire au 1:1** : unicité d'instance (`OLD_CLIENT_EXISTS`),
    tray/minimize-to-tray, `--window-type=main`, arrêt propre (`PROCESS_EXIT` → `castExit`), son
    d'alerte de connexion, dossier de réception par défaut + changement de dossier.
