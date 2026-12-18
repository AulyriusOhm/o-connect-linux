# MATRICE 1:1 — pile Linux O+ Connect ↔ Windows O+ Connect 16.0.33

Audit T23 (scout lecture seule, aucun dépôt modifié, aucun adb / service lancé).
Sources de vérité utilisées :

| Source | Chemin | Portée |
|---|---|---|
| Logs stack Linux (dernier run réel, 2026-12-18) | `/tmp/oc-lan/dsp-service.log`, `cast-service.log`, `harness.log`, `harness-internal.log`, `run-lan.log` | protocole + shim |
| Logs **officiels** UI 16.0.33 (electron-log du main et du renderer) | `~/.config/O+Connect/devicespace/2026-12-18_main.log` (64 939 l.), `2026-12-18_render.log` (42 561 l.) | ce que l'UI a réellement vu/fait |
| Code Linux | `src/dsp-service/**`, `src/cast-service/**`, `harness/shims/neon-bridge/**`, `harness/patches/patches.js`, `scripts/run-lan.sh` | ce qui est câblé |
| UI officielle 16.0.33 | `harness/app/resources/app/background.js` (10 408 973 o), `harness/app/resources/app/js/*.js`, `/tmp/ui16_src/src/**` | routes/appels attendus |

Session réelle retenue = **2026-12-18 10:47:03 → 11:12:38**, PC `192.168.42.71` ↔ téléphone ColorOS 17.x
`CPH2791` (SDP `DN=OPPO Demo`, `PDID=AA0000000001`, `AD=2FE175`, `DT=8`,
`VIRTUAL_IP=172.30.193.167`, `OPverionCode=170200011`).
Distinct de la session émulateur 14.x/15.x du même jour (192.168.42.10, `一加 15T`, `AA0000000002`,
6 topics au lieu de 15) — utilisée seulement comme point de comparaison.

---

## 1. Matrice fonctionnalité × état réel

| # | Fonctionnalité | État | Preuve |
|---|---|---|---|
| 1 | **Découverte / agent** (SDP) | **fait** | `dsp-service.log:49115` (et 49117-49170, 1 QUERY/s) : `SDP QUERY UDP de 192.168.42.16:10151 (NS=scp.device DSP=10151 PDID=AA0000000001 AD=2FE175 DT=8 DN=OPPO Demo VIRTUAL_IP=172.30.193.167)` → `ANNOUNCE vers 192.168.42.16:10151,10150`. Côté UI : `2026-12-18_main.log 10:47:03 [search connect] callback: onAgentFound {"deviceId":"AA0000000001","deviceName":"OPPO Demo","deviceType":8,…}` ; `render 10:47:03 [DEVICE_LIST] receive callback: discovery devices: …`. Code : `src/dsp-service/engine/sdp.py`, `engine/__init__.py:325 _on_sdp_query → _touch_device → _emit("agent_found")`, `ipc/events.py` `agent_found`. |
| 2 | **Connexion PTC** (SCP + UKEY2 + `interact hello`) | **fait** | `dsp-service.log:49551-49558` : `SCP-CONNECTED ('192.168.42.16',35558)` → `SCP sonde LAN 192.168.42.16:10153 connectée (CloudProbe)` → `SCP fiche {'name':'OPPO Demo','model':'2B1488'}` → `SCP SYNC keyType=2 -> réponse` → `UKEY2_INIT (136 o.) -> SERVER_INIT (116 o.)` → `SCP UKEY2 terminé key=949359af7512493c…` → `SYNC_SECURE de 'AA0000000001' ksc=… alias=… -> réponse (id 9F0928687F48)` → `SCP << business b'interact hello' (op reçu 0x39) >> accept (op 0x3d)`. Code : `engine/scp.py` (682 l.), `engine/ukey2.py`. |
| 3 | **Session EPI/TL + databus** | **fait** (+ 1 message ignoré) | `dsp-service.log:49560-49584` : `EPI-CONNECTED 192.168.42.16:46888` → `AUTH_REQUEST ver=2 … dev=AA0000000001` → `AUTH_RESPONSE` → `AUTH_CONFIRM … auth EPI/ksc CONFIRMÉE` → `CAPEX-PROBE / CAPEX-REPONSE` → `TL RECV hdr=20040001 …` → `TL SEND HELLO (179B JSON) t=2` → `SESSION-CONNECTEE device=AA0000000001 name='OPPO Demo' ip=192.168.42.16`, puis heartbeat 16005 toutes les 2 s jusqu'à 11:11:57. **Trou** : `dsp-service.log:49561` `msg type=2 body=000a4f4146505f4246… len=101` → `type EPI inconnu 2` (message du téléphone non décodé, sans réponse). |
| 4 | **Carte / Mes appareils** | **partiel** | Marche : `onConnected` (`main.log 10:47:06 [CONNECTION_MAIN] callbackRes is: {"event":"onConnected","data":{…}}`), `switchStatus` PC puis téléphone (`main.log 10:47:07 [CONNECTION_MAIN] switchStatus callback {"Notice_AppRelay":1,…,"OPverionCode":170200011,…}`), calcul du bouton cast `[FM_TRANSFORM_COMMON] common getHaveShowCastButton … result:true`, batterie `[CONNECTION_MAIN] get batteryInfo :{"type_from":100,"batteryLevel":85,…}`, liste d'apps `get allRecentApp`, fond d'écran + apps (`[PHONE_HTTP] http request url: http://192.168.42.16:8080/data/get_wallpaper` → 200, `/data/all_white_app` → 200). Casse : (a) `main.log 10:47:06 [CONNECTION_MAIN] onPeerDeviceInfoChanged callback errorSyntaxError: "undefined" is not valid JSON` (l'UI fait `JSON.parse(t.batteryInfo)`, absent du corps — `src/dsp-service/device.py:67 peer_event_body` n'ajoute `batteryInfo` que s'il existe déjà) ; (b) **toutes** les requêtes de la carte partent dans le vide : `render.log` 2 656×`/probe_devices`, 2 662×`/discovery_query`, 976×`/check_local_network_permission`, 26×`/enable_senseless_discovery`, 20×`/get_qr_info`, 8×`/get_remote_device`, 4×`/get_usb_device_list` en `Error: connect ECONNREFUSED 127.0.0.1:80` → `getDspUrl()` du **renderer** non patché (`harness/app/resources/app/js/chunk-common.c5d81261.js:1@9379` : `getDspUrl(){return i.A.isMac()?"/tmp/oplus-dsp-ipc":i.A.isWin()?…:void 0}`) ; (c) `main.log 10:48:59 Bulk feature status query failed: TypeError: (intermediate value) is not iterable` (`/get_feature_enable` : l'UI teste `0===n.status`, le socle répond `200` — `main.py:341 feature_enable_data`) ; (d) 5 endpoints de connexion absents (voir §3.1). |
| 5 | **Miroir vidéo (cast écran)** | **partiel (démarre et 1re trame OK, puis perdu côté UI)** | Déclenchement téléphone → PC : `dsp-service.log:49801` `CAST RECV phone_start_mirror (Oplus_MacConnect) -> cast` ; UI : `main.log 10:48:32 [CONNECTION_MAIN] phoneStartMirror have common cast ability` → `[CastManager] process start success, pid = 456180` → `cast_service_enable` → `[screenCast_event] http request: startMirror success {"status":200,"data":{"device_id":"AA0000000001","image_quality":"auto","width":1272,"height":2772,"fps":60}}`. ODMF : `cast-service.log:583-654` `New connection 192.168.42.16:57958/57970` → `AUTH SUCCESS` ×2 → `PAIRED` → `SET_PARAMETER 1272x2772@60` → `SetVideoResolutionAndBitrate: 2K … min=10000 max=10000 kbps` → 21 candidats locaux + srflx → `SDP answer reçu (929 o)` → `branche vidéo H265: rtph265depay0 ! h265parse0 ! dec ! gluploadelement0 ! glcolorconvertelement0 ! videosink` → **`cast-service.log:654 première trame décodée (1272x2772) -> onCastSuccess`** → UI `main.log 10:48:35 [screenCast_event] setCastMirrorScreenStatus: 1`. **Puis perdu** : `main.log 10:48:46 [CastManager] Process exited with code null` / `[screenCast_event] setCastMirrorScreenStatus: 0` / `[FM_SERVER] videoPreviewWindow closed`, alors que `cast-service.log` continue la session jusqu'à 11:12:38. Cause : le `phoneCast.exe` lancé par l'UI (pid 456180) **n'écrit rien** dans `cast-service.log` (aucun `cast-service démarrage` après 10:36:34,016) et meurt à 10:48:46 ; le `/start_mirror` et la session média sont servis par l'instance lancée à 10:36:34 (doublon d'instance, socket d'événements perdu : `cast-service.log:662 événements : abonné déconnecté (0)` à 10:48:46,716). Autres défauts : 1re tentative ODMF à 10:47:07 avortée (`cast-service.log:576 SESSION FIN … commande GStreamer: SDP local: ligne vide dans le corps (attribut hors section)`, car `/start_mirror` n'avait pas encore fixé la résolution → 0x0) ; ICE instable toute la session (`412` `ice-connection-state` en 24 min, alternance 2↔3). Paramètres `/start_mirror` : seuls `deviceId`, `phone_width/height`, `image_quality`, `audio_output_source`, `theme` sont lus (`src/cast-service/odmf/signaling.py:793-814`) — `component_name/application_name` (app cast), `cast_mode`, `welt_auto_hide`, `show_front_windows`, `shortcut_key`, `notify_key`, `mirage_from`, `main_window_bounds`, `current_language`, `is_same_account`, `version` ignorés. |
| 6 | **Audio** | **stub / non validé** | Aucune preuve de flux audio : `cast-service.log:590-600` paire bien le bus audio (`pairing_is_audio: 1` bus `0000096255195`), mais **0** occurrence de `première trame audio décodée` (`media/session.py:440`) ; `audio_output_path=0 (REMOTE)` par défaut (`dsp-service.log:49718 CAST ENVOYE (session) : rsp_odmf_key + pc_control audio_output_path=0 (REMOTE)`, `engine/cast.py:94 audio_output_path()`), donc le son reste sur le téléphone. `/change_audio_output` n'a **jamais** été appelé (1 seul appel cast sur tout le run : `/start_mirror`, `cast-service.log` comptage IPC). La route existe (`ipc/routes.py:103`), la branche OPUS aussi (`media/pipeline.py:165 build_audio_branch`, `media/session.py:403`) : jamais exercées. |
| 7 | **Input PC→tél** | **manquant** | Aucun code d'injection : recherche `input_service`, `touch`, `mouse_event`, `key_events` dans `harness/app/resources/app/background.js` → 0/1 occurrence sans rapport (constante `floating_ball_*`) ; `engine/synergy.py` ne traite que `reqksc`→`rspksc` et `info_type=start_mirror` (prompt WS 8080 : rien d'autre) ; `engine/cast.py` n'expose que `send_pc_control`, `send_mirage_start/stop`, `send_ability`, `send_cast` (`cast.py:300-330`). Le PC ne publie **jamais** `input_service` (dispatch 61) ni `key_events` (23) alors que `docs/REVERSE-LAN-16.md:443` liste ces clés comme routées par le téléphone. |
| 8 | **Input tél→PC** (le téléphone pilote la souris/clavier du PC) | **stub (loggé, ignoré)** | Le téléphone **envoie** : `dsp-service.log:49655-49680` `CAST RECV clé 'input_service' (hors cast_ability_sync) msg_cmd='enable_key_event'`, `msg_cmd='synergy_pc_update_cursor_position'` (`msg_body=4120196`), `msg_cmd='synergy_pc_input_mode_stop'` (×4). Traitement : `engine/cast.py:391` → simple `log(...)`, aucune reprise vers le serveur WS/`uinput`. Aucun handler `input_service` côté PC. |
| 9 | **Fichiers (CrossFile / oShare)** | **stub / manquant** | Aucun transfert réel (0 `receiveNotificationAdd`/0 « file transfer » dans `main.log`). Les transports PC→tél/tél→PC sont des natives absents du shim : **51 des 129** API `neon-bridge` (`harness/shims/neon-bridge/index.js:8`) tombent dans `makeSafeProxy` (liste complète §5), dont tout oShare (`oshareConfig`, `oshareInitSocket`, `oshareRegisterReceive`, `oshareUpload`, `oshareDownload`, `oshareGetThumbnail`) et `StartCopyFile`/`StartFileDragOut`/`CancelFileDragOut`/`searchRemoteFiles`/`fileSearch*`. Preuve d'usage : `harness.log:12-41` (1er run) `BRIDGE_ACCESS oshareSetDebugLog / oshareConfig / oshareInitSocket / oshareRegisterReceive / oshareGetThumbnail / searchRemoteFiles / fileSearch / fileMovement / filedetails …` = 30 API touchées, toutes en proxy muet. De plus l'agent est déclaré **déconnecté** en dur : `harness/shims/neon-bridge/linux.js:555 getAgentState → 'disconnected'` + `createAgent/connectAgent/reSetAgent` = `noopTrue` (`linux.js:700-702`) → `render.log [TransmissionItem] Agent disconnected, skipping queue-info for agentState: 0`, `main.log [FM_MAIN] bridge getAgentState status:disconnected`. Enfin `/send_file`, `/get_file_task_info`, `/cancel_file_task`, `/retry_send_file`, `/check_file_task_status`, `/ping_file_task`, `/data_trans_session*` sont sur `dsprc-ipc` (§3.3) → service inexistant. |
| 10 | **Notifications** (tél→PC) | **stub** | Le socle publie bien côté PC (`main.log 10:48:59 [notification_sync] http request: publish_message success type: SYNERGY_NOTIFICATION_ADD ,response:{"status":200,"data":{"recipients":1,"subscribers":0}}`) mais **aucune** notification n'est jamais arrivée du téléphone (0 `receiveNotificationAdd` / `receiveNotificationDelete` / `receiveNotificationError` dans tout le `main.log` du 2026-12-18). Même si elle arrivait, l'affichage est un no-op : `harness/shims/neon-bridge/linux.js:682-696` `notificationShowToast / notificationSilentShowToast / notificationDeleteToast / createNotification / createVerificationCodenotification / createIncallNotification / removeSingleNotification / clearAllNotification` = `noopTrue`, `hasUnreadNotification → false`, `openNotificationCenter → Promise.resolve('error')` (`linux.js:543,691`). Handlers UI attendus : `background.js@219253` `notificationShowToast(l.a.Common, …)`. |
| 11 | **Presse-papiers** | **stub** | Côté UI : `main.log 10:47:06 [clipboard] connected device:…` → `[clipboard] Connection successfully clipboard:truetrue` → `[clipboard] init clipboard:` puis `[clipboard] syncPhoneClipboard.enabledtrue` — et **plus rien** : 0 ligne `clipboard data:` / `set clipboard data` dans tout le `main.log` (la synchro s'arrête sur `startClipboardListening(cb)`), parce que `linux.js:704-706 initclipboard/startClipboardListening/stopClipboardListening = noopTrue` (le `cb` n'est jamais appelé) ; seul `setClipboardData` est réel (écriture X via `wl-copy`/`xclip`/`xsel`, `linux.js:573-637`) et `getClipboardCopyFilePaths` renvoie `'{"filename":""}'` (`linux.js:639`). Côté protocole, la clé databus `CLIPBOARD_DATA`/`clipboard_state_first_time` existe dans `background.js@140807` mais aucun message `CSDP`/`MaterialFlowTopic` n'a été reçu (`dsp-service.log` 2026-12-18 : 0). |
| 12 | **Notes** | **manquant (hors protocole)** | Aucune route locale : la vue est un `<webview>` sur le cloud OPPO — `background.js noteGetUrl() → https://owork-api-cn.oppo.com/desknote/index.html?version=…` (variante test `owork-test.wanyol.com`). Dépend du login compte OPPO, or `main.log 10:48:51 [login] get fake user info` / `[login] current user is null` → aucun utilisateur. Rien à porter dans la pile locale ; à traiter côté login cloud si le 1:1 l'exige. |
| 13 | **Paramètres** | **partiel** | Marche (100 % local/Electron) : `main.log 10:48:58 [generalSettings.js] current config autoLaunch: true … Initial status for Connectionprompt: true … DCSReportSwitch: false` ; `[MODULE_INIT] modInit: settingsInit end!` ; `[CONNECTION_MAIN] init result: {"status":200,"data":{},"msg":""}` ; toggles publiés au téléphone via databus (`background.js@576209` : `Notice_ClipBoard/Notice_CrossDevice/Notice_MaterialFlow`) → `publish_message` OK (`recipients:1`). Routes existantes et exercées : `/set_log_mode` (`main.log` `changelogmode:`), `/statistics_setting`, `/auto_upload_log_feedback`, `/statistics_record`. Casse/absent : `/get_system_version`, `/lock_screen`, `/set_privacy_screen`, `/prevent_sleep_event`, `/get_screen_capture_permission`, `/apply_auxiliary_permission`, `/get_auxiliary_permission`, `/restart_session_opt` = `dsprc-ipc` (§3.3) ; `shell.setLoginItemSettings`/autoLaunch non fonctionnel sous Linux (pas d'erreur visible mais `app fullPath … O+Connect` inexistant `main.log 10:48:58 [generalSettings.js] app fullPath: …/resources/app/O+Connect`) ; `updateWebApi` échoue (`main.log 10:49:04 [update] getUpdateInfo error:TypeError: Cannot read properties of undefined (reading 'toString')`). |
| 14 | **Mini-fenêtre** | **fait (affichage) / partiel (contenu)** | Deux fenêtres réelles : `harness-internal.log WINDOW created win#2 {370×190} → did-finish-load …#/minwindows title=O+Connect`, captures `harness/logs/shots/win-2.png`. Données : `main.log 10:47:06 [miniwindow] 获取到了数据{"connectCallbackInfo":{"device_id":"AA0000000001","device_name":"OPPO Demo",…},"batteryLevel":85,…}`, `10:47:13 [miniwindow_GETHEIGHT] 313`, `10:48:51 [miniwindow] MiniWindow ready run` + icônes tray (`[MINI_TRAY_ANIMATION] all animation icons have been loaded`). Limites : `isCastButton/isHaveCastAbility` redescendent à `false` après relance (`10:48:59 [miniwindow] 获取到了数据{"connectCallbackInfo":null,…,"isHaveCastAbility":false,…}`) car l'état de connexion n'est pas rejoué à l'UI relancée (le socle ne rejoue que `bind_service`/`databus_callback_enable`, `ipc/events.py:_replay`) ; le bouton « miroir » de la mini-fenêtre passe par `MINI_CAST_START_REQUEST` → non testé. |
| 15 | **Contrôle PC à distance (remote control)** | **manquant** | Service `dsprc` inexistant : aucun serveur sur `/tmp/dsprc-ipc` ni `/tmp/dsprcui-ipc` (dépôt : `src/` ne contient que `dsp-service` et `cast-service` ; `docs/HARNESS-REPORT-16.md:146` « pas de service RC/EX Linux (hors périmètre) »). 27 routes RC appelées par l'UI (`§3.3`) + `WsClientManager` (WS cloud `background.js@494921`) : les appels locaux échouent en `ECONNREFUSED`/ENOENT (même famille d'erreur que `render.log`), le WS n'a pas de serveur RC local à joindre. Le pont « téléphone pilote le PC » via databus `input_service` est de plus ignoré (ligne 8 du tableau §1). |
| 16 | **Multi-écran** (pad / écran étendu / 2e écran) | **manquant** | Le téléphone s'abonne à `Oplus_ExpandCast`, `Oplus_HeySynergy_PadConnect_CheckAbility`, `Oplus_HeySynergy_PadConnect_CastMaterial`, `Oplus_LinkerToPadConnect`, `PcOneSpaceTopic`, `Oplus_KeyMouseLink`, `Oplus_HeySynergy_ApplicationRelay_00`, `DEVICEMGR_TOPIC` (`dsp-service.log:49616` « abonné à 15 topics … publie sur 6 ») mais : le main 16.0.33 ne référence **aucune** de ces chaînes (`background.js` : `ExpandCast` 0, `PadConnect` 0, `PcOneSpace` 0, `CastMaterial` 0) et le moteur ne déclare que `SUBSCRIBE = (NOTIFY_IN, Oplus_PcConnect, Oplus_MacConnect, MaterialFlowTopic, PcOneSpaceTopic, …CastMaterial, Oplus_PadConnect, Oplus_Cast)` / `PUBLISH = (NOTIFY_OUT, Oplus_LinkerConnect, Oplus_Cast)` (`engine/epi.py:48-50`) sans handler derrière. Aucun message reçu sur ces topics le 2026-12-18. |
| 17 | **Appels** (notification d'appel entrant, réponse/SMS) | **stub** | Chemin identifié : clé databus `incallui_info` (`background.js@140807`), UI `createIncallNotification`/`notificationShowToast(l.a.InCallui,…)` (`background.js@224448`). Jamais reçu (0 `receiveIncalluiInfo` dans `main.log`) et l'affichage est `noopTrue` (`linux.js:695,682`). Le callback `createIncallNotification` n'existe que pour macOS/Windows dans l'officiel. |

Légende : **fait** = vérifié sur le vrai téléphone (log réel) ; **partiel** = une partie marche, un maillon casse ; **stub** = code présent mais sans effet (no-op / constante / non exercé) ; **manquant** = aucun code.

---

## 2. Chronologie du run réel (2026-12-18) — pour re-vérifier chaque ligne

| Heure | Événement | Fichier:ligne |
|---|---|---|
| 10:36:34 | démarrage pile : SDP 10150, SCP 10152, EPI 46888/47888/48888, wss 8080 | `dsp-service.log:49063+` |
| 10:37:24 → 10:37:55 | `SDP QUERY` du vrai téléphone (~1/s) → `ANNOUNCE` | `dsp-service.log:49115+` |
| 10:47:03,617 | `SCP-CONNECTED ('192.168.42.16',35558)` + sonde 10153 | `dsp-service.log:49551` |
| 10:47:03,726 | `SCP UKEY2 terminé` | `dsp-service.log:49556` |
| 10:47:03,751 | `interact hello` accept → **PTC** | `dsp-service.log:49558` |
| 10:47:04,768 | `EPI-CONNECTED 192.168.42.16:46888` (+ `type EPI inconnu 2` juste après) | `dsp-service.log:49561-49562` |
| 10:47:04,836 | `AUTH_REQUEST` → `AUTH_RESPONSE` → `AUTH_CONFIRM` OK | `dsp-service.log:49564-49570` |
| 10:47:06,054 | `TL RECV` (HELLO du tél) → `TL SEND HELLO` → **`SESSION-CONNECTEE`** | `dsp-service.log:49574-49584` |
| 10:47:06,069 | tél : abonné à **15** topics, publie sur 4 puis 5 puis **6** | `dsp-service.log:49591`, `:49616` |
| 10:47:06,159 | UI `GET /get_remote_device -> 200` | `dsp-service.log:49600` |
| 10:47:06,371 | `CAST CONFIG port=7236 … audio_output_path=0 (REMOTE)` + `DBS SEND pc_devicetype_supportodm` | `dsp-service.log:49610` |
| 10:47:07,013 | `CAST RECV input_service msg_cmd='enable_key_event'` | `dsp-service.log:49630` |
| 10:47:07,527 | cast-service : 2 sockets ODMF, `AUTH SUCCESS`, `PAIRED`, `START_PLAY` | `cast-service.log:553-570` |
| 10:47:07,760 | **échec** : `SDP local: ligne vide dans le corps` → `SESSION FIN` | `cast-service.log:576` |
| 10:47:09,282 | `CAST ENVOYE (session) : rsp_odmf_key + pc_control` | `dsp-service.log:49718` |
| 10:48:32,930 | `CAST RECV phone_start_mirror (Oplus_MacConnect) -> cast` | `dsp-service.log:49801` |
| 10:48:32,991 | `/start_mirror device=AA0000000001 target=1272x2772@60 image_quality=auto` → 200 | `cast-service.log:580` |
| 10:48:35,190 | **`première trame décodée (1272x2772) -> onCastSuccess`** | `cast-service.log:654` |
| 10:48:46,716 | `événements : abonné déconnecté (0)` ; UI `setCastMirrorScreenStatus: 0` | `cast-service.log:662`, `main.log 10:48:46` |
| 11:12:38 | fin du log `cast-service` (session média toujours vivante, ICE 2↔3) | `cast-service.log` (fin) |

---

## 3. Routes IPC — implémentées vs appelées

### 3.1 `dspipc` (`/tmp/oplus-dsp-ipc`, `src/dsp-service/ipc/routes.py`)

Implémentées : **28** (`routes.py:18-48` `ENDPOINTS`) + 1 alias `get_channel_local_ip → get_channel_local_ip_with_device_id` (`routes.py:50`).
Appelées par l'UI 16.0.33 (main `background.js` + renderer `js/*.js`, relevé par regex + contexte `getDspUrl()`), **31 + `ping` + `logout` = 33**.

| Route | UI 16.0.33 | Socle Linux | Remarque |
|---|---|---|---|
| `/init` | oui (`background.js@175322`) | `main.py:228` | OK, 431 appels / 200 |
| `/ping` | oui (`background.js@879833` `daemonPing`) | `main.py:235` | OK |
| `/get_local_device` | oui (scope=2, `background.js@717874`, `14.e4f20ab5.js`, `636…`) | `main.py:167` | jamais appelée dans les logs (0) |
| `/get_remote_device` | oui (main + `671…`, `942…`) | `main.py:178` | OK (3 appels) mais l'UI teste `0===e.status` → branche sautée |
| `/register_app` | oui | `main.py:239` | OK, 825 appels |
| `/create_publisher` | oui | `main.py:262` | OK, 1 650 |
| `/create_subscribe` | oui | `main.py:267` | OK, 1 650 |
| `/publish_message` | oui | `main.py:293` | OK, 3 299 (`recipients:1` après connexion) |
| `/get_channel_local_ip` | oui (`background.js@138356`) | alias `routes.py:50` → `main.py:334` | OK (1 appel, 10:48:32) |
| `/get_feature_enable` | oui (`background.js@198473`) | `main.py:341` | 431 appels ; l'UI teste `0===n.status` → `TypeError: not iterable` |
| `/update_device_status` | oui (`background.js@193671`,`960…`) | `main.py:357` | OK (2 appels : suspend/resume) |
| `/cancel_all_connection` | oui (`background.js@192834`) | `main.py:364` | OK (14 appels) |
| `/reject_connection` | oui (`background.js@190391`, `671…`) | `main.py:369` | OK |
| `/notify_process_restart` | oui (`background.js@902199`, branche `isMac()`) | `routes.py:136 record_noop` | stub assumé |
| `/set_log_mode` | oui (`background.js@872351`) | `main.py:428` | OK |
| `/auto_upload_log_feedback` | oui (`background.js@862938`) | `main.py:438` | OK (mémorisé) |
| `/statistics_setting` | oui (2 sites) | `main.py:444` | OK (3 appels) |
| `/statistics_record` | oui (`background.js@163243`, `427…`, `index…`, `floatingball…`) | `main.py:450` | 860 appels main OK ; **12 échecs renderer** (ECONNREFUSED) |
| `/file_transfer_status` | oui (`background.js@134859`) | `main.py:456` | OK |
| `/set_websocket_status` | oui (`background.js@493997`) | `main.py:461` | OK |
| `/login_and_get_user_info` | oui (`background.js@994806`) | **absent → 404** | login cloud ; non atteint en réel |
| `/logout` | oui | **absent → 404** | **prouvé** : `harness-internal.log:24 path=/logout?scope=0&params=` → 404, `dsp-service.log IPC GET /logout -> 404` |
| `/probe_devices` | oui (`942.d623458f.js`) | **absent → 404** | 2 656 échecs renderer le 2026-12-18 |
| `/discovery_query` | oui (`942…`, `671…`) | **absent → 404** | 2 662 échecs |
| `/check_local_network_permission` | oui (`671…`) | **absent → 404** | 976 échecs |
| `/enable_senseless_discovery` | oui (`671…`) | **absent → 404** | 26 échecs |
| `/update_senseless_toggle_status` | oui (`960.e822c634.js`) | **absent → 404** | non exercé |
| `/get_qr_info` | oui (`671…`) | **absent → 404** | 20 échecs |
| `/get_usb_device_list` | oui (`671…`) | **absent → 404** | 4 échecs |
| `/request_connection` | oui (`671…`, `942…`) | **absent → 404** | connexion déclenchée par le PC (jamais exercé : le tél s'est connecté seul) |
| `/accept_connection` | oui (`671…`) | **absent → 404** | idem |
| `/stop_connection` | oui (`671…`, `942…`) | **absent → 404** | déconnexion demandée depuis l'UI : non câblée |
| `/cancel_connection` | oui (`671…`, `942…`) | **absent → 404** | non câblé |
| `/publish_message_to_device` | **non** (0 occurrence) | `main.py:297` | implémenté, inutile en 16.0.33 |
| `/get_channel_local_ip_with_device_id` | **non** (l'UI n'appelle que l'alias) | `main.py:334` | alias couvre |
| `/start_child_process` `/kill_child_process` | **non** (0) | `main.py:375/405` | implémenté (processus enfants) |
| `/ui_process_exit` | **non** (0) | `routes.py:139 record_noop` | stub |
| `/set_file_path` | **non** en 16.0.33 (appelé par le renderer sur **`dsprc-ipc`**, `index.185d3f9c.js`) | `main.py:433` | route dsp inutile ici |
| `/cleanup_committed_backup` `/prepare_app_update` `/commit_app_update` | **non** (0) | `routes.py:163-170 record_noop` | stubs |

**Handlers câblés vs stubs (dsp)** : câblés réellement = 19 sur 28 (init, ping, get_local_device, get_remote_device, register_app, create_publisher, create_subscribe, publish_message, publish_message_to_device, get_channel_local_ip, get_feature_enable, update_device_status, cancel_all_connection, reject_connection, start_child_process, kill_child_process, set_log_mode, set_file_path, auto_upload_log_feedback, statistics_setting, statistics_record, file_transfer_status, set_websocket_status) ; stubs = 5 (`notify_process_restart`, `ui_process_exit`, `cleanup_committed_backup`, `prepare_app_update`, `commit_app_update` → `record_noop`, `routes.py:136-170`) ; `cancel_all_connection`/`reject_connection` = mémorisation locale seule (`main.py:364-373`), aucune action réseau.

### 3.2 `castipc` (`/tmp/oplus-cast-ipc`, `src/cast-service/ipc/routes.py`)

Implémentées : **9** (`routes.py:26-36`). Appelées par l'UI : **9** aussi, mais pas les mêmes.

| Route | UI 16.0.33 | cast-service | Effet réel |
|---|---|---|---|
| `/start_mirror` | oui | `routes.py:70` → `signaling.py:793` | câblé (deviceId, phone_width/height, image_quality, audio_output_source, theme) |
| `/stop_mirror` | oui (`background.js@606196`) | `signaling.py:816` | câblé |
| `/stop_all_cast` | oui (`background.js@613971`) | `signaling.py:827` | câblé |
| `/change_image_quality` | oui (`background.js@603127`) | `signaling.py:834` | câblé (`cfg.image_quality` seulement, aucun effet encodeur) |
| `/change_audio_output` | oui (`background.js@604045`) | `signaling.py:843` | câblé (`cfg` + event `onAudioOutputChanged`) |
| `/change_set_short_cut_key` | oui (`background.js@605350`) | `signaling.py:857` | mémorisé, jamais transmit au téléphone |
| `/start_gamecast_setting` | oui (`background.js@615132`) | `signaling.py:872` | stub (log seul, pas de fenêtre réglages) |
| **`/change_show_front_windows`** | **oui** (`background.js@604559`) | **absent → 404** | manquant |
| **`/change_welt_auto_hide`** | **oui** (`background.js@603583`) | **absent → 404** | manquant |
| `/change_theme` | non (0 occurrence) | `signaling.py:852` | implémenté, inutile en 16.0.33 |
| `/change_hardware_acceleration` | non (0) | `signaling.py:864` | implémenté, inutile en 16.0.33 |

Un seul appel cast dans tout le run : `/start_mirror` (200). Les 8 autres routes n'ont **jamais** été exercées en réel → soit non vérifiées, soit non atteintes.

### 3.3 `dsprc-ipc` / `dsprcui-ipc` — **service inexistant (0 route Linux)**

27 routes appelées par l'UI sur `getRcUrl()` + 1 sur `getRcUiUrl()` ; aucun serveur n'écoute `/tmp/dsprc-ipc` → `ECONNREFUSED`/ENOENT (même famille que les 6 372 erreurs renderer du 2026-12-18).

- connexion/contrôle : `/init`, `/lock_screen`, `/rc_and_rf_event`, `/data_trans_session`, `/data_trans_session_encode`, `/clear_state`, `/silent_clear_state`, `/restart_session_opt`, `/accept_oppo_addr_session`, `/prevent_sleep_event`, `/client_set_mute`, `/get_system_version`
- audio distant : `/set_audio`, `/set_audio_by_type`
- permissions/confidentialité : `/get_screen_capture_permission`, `/get_auxiliary_permission`, `/apply_auxiliary_permission`, `/set_privacy_screen` (+ `/set_privacy_screen_user` sur `dsprcui-ipc`)
- historique : `/get_history_list`, `/delete_history_list`
- transfert de fichiers (chemin RC) : `/send_file`, `/cancel_file_task`, `/check_file_task_status`, `/get_file_task_info`, `/retry_send_file`, `/ping_file_task`
- `/set_file_path`

### 3.4 Table des statuts HTTP : à trancher

L'UI compare `status` à **200** dans ~12 sites (`200===e.status`) et à **0** dans ~12 autres (`0===e.status`, dont `/get_remote_device`, `/get_feature_enable`, `/get_qr_info`). Le socle répond **toujours 200** (`routes.py:75`, `docs/CONTRATS-DSP.md:26`). Conséquence mesurée le 2026-12-18 : `onPeerDeviceInfoChanged`/`get_remote_device` → branche `0===e.status` sautée ; `Bulk feature status query failed: TypeError: (intermediate value) is not iterable`. À vérifier contre le démon Windows (quel code par endpoint) avant de fixer.

---

## 4. Databus : émis / reçus vs attendus

### 4.1 Déclaré par le PC (moteur)
`engine/epi.py:48-50` :
- `SUBSCRIBE` (PC écoute) = `Oplus_HeySynergy_PcConnect_SyncNotification_Publisher`, `Oplus_PcConnect`, `Oplus_MacConnect`, `MaterialFlowTopic`, `PcOneSpaceTopic`, `Oplus_HeySynergy_PadConnect_CastMaterial`, `Oplus_PadConnect`, `Oplus_Cast`
- `PUBLISH` (PC publie) = `Oplus_HeySynergy_PcConnect_SyncNotification_Subscriber`, `Oplus_LinkerConnect`, `Oplus_Cast`

### 4.2 Déclaré par le téléphone (réel 10:47:06,069 — `dsp-service.log:49591` et `:49616`)
- abonné à **15** : `…_SyncNotification_Subscriber`, `Oplus_HeySynergy_ApplicationRelay_00`, `…PadConnect_CheckAbility`, `Oplus_ExpandCast`, `Oplus_Cast`, `Oplus_LinkerToPadConnect`, `PcOneSpaceTopic`, `MaterialFlowTopic`, `CSDP`, `Oplus_MacConnect`, `Oplus_KeyMouseLink`, `Oplus_LinkerConnect`, `DEVICEMGR_TOPIC`, `…PadConnect_CastMaterial`, `…PCConnect_Relay`
- publie sur **6** : `Oplus_PcConnect`, `Oplus_MacConnect`, `Oplus_LinkerConnect`, `DEVICEMGR_TOPIC`, `Oplus_Cast`, `Oplus_PadConnect`

### 4.3 Réellement échangé le 2026-12-18

| Sens | Topic | Contenu (clé/valeur) | Traitement PC |
|---|---|---|---|
| tél→PC | `Oplus_PcConnect` | `{"key":"QueryPcVersion","type":0}` | forward UI seul (`_on_phone_databus`) |
| tél→PC | `Oplus_MacConnect` | `batteryInfo`, `switchStatus` (vrai, `OPverionCode=170200011`, `GameCastAbility="0"`), `http_msg` (`192.0.0.4:8080`), `all_recent_app`, `phone_start_mirror` | forward UI (l'UI consomme tout : batterie, http_msg, apps, phone_start_mirror) |
| tél→PC | `Oplus_Cast` | `cast_ability_sync` : `phone_supportodmf_screenresolution`, `navigationbar_state`, `deviceInfo` (dpi 560), `screen_record_authorize` (0/2), `pc_vdc_audio_event` ; `input_service` : `enable_key_event`, `synergy_pc_update_cursor_position`, `synergy_pc_input_mode_stop` | `engine/cast.py:360 handle_phone_message` : gère `cast_ability_sync` + `screen_record_authorize` (+garde), **logge seulement** `input_service` |
| PC→tél | `Oplus_Cast` | `pc_devicetype_supportodmf`, `resolution` (12722772), `screen_record_authorize` (1), `rsp_odmf_key` (475 o.), `pc_control` | émis (`CAST ENVOYE (session)`) |
| PC→tél | `Oplus_MacConnect` | `switchStatus` (PC, puis tél) | émis (`_emit_switch_status`) |
| PC→tél | `…SyncNotification_Subscriber` | `HeySynergy_Notification_Add/Delete/Error` | émis par l'UI via `/publish_message` → `recipients:1` |

**Jamais vu un seul message** (donc jamais validés) : `MaterialFlowTopic`, `CSDP` (presse-papiers), `PcOneSpaceTopic`, `Oplus_ExpandCast`, `Oplus_KeyMouseLink`, `DEVICEMGR_TOPIC`, `Oplus_LinkerConnect`, `Oplus_PadConnect`, `…ApplicationRelay_00`, `…CastMaterial`, `…PCConnect_Relay`, `…SyncNotification_Publisher` (notifications tél→PC), `incallui_info`, `VerificationCode`, `clipboard_data`.

Différence génération (émulateur 09:58, `AA0000000002`) : le téléphone n'annonçait que 6 abonnements (`MaterialFlowTopic`, `…SyncNotification_Subscriber`, `CSDP`, `Oplus_LinkerConnect`, `DEVICEMGR_TOPIC`, `PcOneSpaceTopic`) et 1 publication (`DEVICEMGR_TOPIC`) → `DEVICEMGR_TOPIC` est la seule clé jamais vue en réception (à traiter pour la compat 14.x/17.x).

---

## 5. `neon-bridge` (shim `harness/shims/neon-bridge/`) — 129 API, 76 implémentées, 51 en proxy muet

- `index.js:8-40` : `KNOWN_API` = **129** noms. `index.js:199-205` : 10 abonnements (`subscribe*`) + `linux.methods` (`linux.js:651-722`, **66** entrées) → **76** implémentées, **51** non couvertes → `makeSafeProxy` (`index.js:47-124`) : tout appel rend un Proxy muet, aucune erreur.
- **51 proxies (fonctionnalité morte silencieuse)** : `CancelFileDragOut`, `CancleFilePaste`, `CopyFIleDowndloadFinish`, `CreateSystemLocalDrag`, `DragFileFromMobile`, `DragOutFileDownloadFinish`, `StartCopyFile`, `StartFileDragOut`, `copyFilesToClipboard`, `copyFilesToCustomClipboard`, `copyLocalFilesToClipboard`, `createFileProviderManager`, `dragLocalRollback`, `dragPeerToLocal`, `executeWithMacAdminAuthorization`, `fileHighlighting`, `fileManagerAddDragListening`, `fileManagerImageCorrectFormatter`, `fileManagerRemoveDragListening`, `fileMovement`, `fileProviderCheckExtensionAuthorization`, `fileProviderManagerSignalEnumerator`, `fileProviderManagerSignalEnumeratorForFile`, `fileSearch`, `fileSearchGetThumbnails`, `fileSearchInit`, `fileSearchUnInit`, `filedetails`, `installMountedAppWithAdminAuthorization`, `oshareCancelFileTask`, `oshareCancelTask`, `oshareConfig`, `oshareDownload`, `oshareGetThumbnail`, `oshareInitSocket`, `oshareRegisterReceive`, `oshareSetDebugLog`, `oshareUpload`, `releaseRemoteFileSearchSession`, `searchBigthumbnails`, `searchFilesByName`, `searchRecentDirectoris`, `searchRemoteFiles`, `searchRemoteFolders`, `searchRemoteRecentFiles`, `searchThumbnails`, `setProgrammaticDragCallback`, `showExtensionSystemSettingsPage`, `startAllTypeDragListen`, `startDrag`, `stopAllTypeDragListen`.
  Preuve d'appel réel : `harness.log:12-41` — 30 d'entre elles sont touchées au démarrage (`BRIDGE_ACCESS oshare*`, `searchRemote*`, `fileSearch*`, `fileMovement`, `filedetails`, `startDrag`, `copyFilesToClipboard`…).
- **Implémentées mais no-op / constantes** (`linux.js`) : `noopTrue` (l.553) pour `stopAudio`(679), `notificationShowToast`(682), `notificationSilentShowToast`(683), `notificationDeleteToast`(684), `openAuxiliaryPermissions`(688), `openNotificationPerferences`(689), `appNotificationMessage`(690), `clearAllNotification`(692), `removeSingleNotification`(693), `createNotification`(694), `createIncallNotification`(695), `createVerificationCodenotification`(696), `createAgent`(700), `connectAgent`(701), `reSetAgent`(702), `sendMsg`(703), `initclipboard`(704), `startClipboardListening`(705), `stopClipboardListening`(706), `syncSystemCertificatesForElectronHttps`(710), `triggerLocalNetworkPrivacyAlert`(711), `setPreventSleepMode`(712), `wakeDisplay`(713), `removeTrayListener`(720) ; constantes : `hasUnreadNotification → false`(691), `getAgentState → 'disconnected'`(555), `registerAgentCallback → true` sans jamais rappeler(559), `getSystemFileThumbnail → ''`(715), `getOpenAppsByPath → []`, `openFileBySpecificApp → false`, `getDesktopWallpaper → {code:0,data:''}`(709), `getClipboardCopyFilePaths → '{"filename":""}'`(639).
- **Vraiment implémentées et utiles** : `GetSystemInfo`, `GetSystemPowerInfo`, `wifiInformation`, `checkLocalNetwork`, `ReadRegistry/WriteRegistry` (fichier JSON, `linux.js:214-297`), `find_processes_by_name`, `ShellExecuteEx`, `get_volume_free_space`, `play_mp3/playAudioFile` (son `connected.mp3`, `main.log 10:47:06`), `get/setSystemVolume|Mute`, `listAudioDevices`, `copyTextToClipboard`+`setClipboardData` (wl-copy/xclip/xsel), `uploadLoggerFile`, `initLog`.
- Abonnements d'événements (`events.js:5-11`) : `dsp → /tmp/oplus-dsp-event` (OK), `cast → /tmp/oplus-cast-event` (OK), `ex → /tmp/oplus-ex-event`, `rc → /tmp/dsprc-event`, `rcui → /tmp/dsprcui-event` (les 3 derniers : socket absent, toléré — et 16.0.33 n'a plus d'IPC `ex`).

---

## 6. Points de blocage concrets (ordonnés par impact)

| # | Blocage | Preuve | Correctif (fichier) |
|---|---|---|---|
| B1 | **Le renderer n'a pas le patch socket Unix** : `getDspUrl()/getRcUrl()/getCastUrl()` de `chunk-common.c5d81261.js` ne connaissent que mac/win → toutes les RPC renderer vers `127.0.0.1:80`. 6 372 échecs le 2026-12-18 (carte, découverte, QR, USB, permissions réseau). | `harness/app/resources/app/js/chunk-common.c5d81261.js:1@9379` ; `render.log` 2 662×`/discovery_query`, 2 656×`/probe_devices`, 976×`/check_local_network_permission` `ECONNREFUSED 127.0.0.1:80` | ajouter le même `\|"linux"===process.platform` que P04 (`harness/patches/patches.js:11`) mais sur `js/chunk-common.c5d81261.js` (+ `verify.js`), ou patcher le shim (intercepter `http.request` sans `socketPath` quand le chemin est une route IPC connue) |
| B2 | **13 routes `dspipc` utilisées par l'UI n'existent pas** (`/discovery_query`, `/probe_devices`, `/request_connection`, `/accept_connection`, `/stop_connection`, `/cancel_connection`, `/check_local_network_permission`, `/enable_senseless_discovery`, `/update_senseless_toggle_status`, `/get_qr_info`, `/get_usb_device_list`, `/login_and_get_user_info`, `/logout`) | §3.1 ; `harness-internal.log:24 /logout → 404` | ajouter au `ENDPOINTS` de `src/dsp-service/ipc/routes.py:18` + handlers : découverte = état du `DeviceModel` (`discovery_query`/`probe_devices` → relance SDP/renvoie la liste), connexion/déconnexion = piloter `engine.publish`/`scp` (`request_connection`), QR/USB = réponses vides typées, permissions = `{granted:true}` |
| B3 | **Doublon cast-service / perte du cast côté UI** : l'UI lance son `phoneCast.exe` (pid 456180) qui ne loggue rien et meurt à 10:48:46 ; la session média continue dans l'instance précédente, mais l'UI a perdu son abonnement d'événements → `setCastMirrorScreenStatus: 0`, `videoPreviewWindow closed`. | `main.log 10:48:32/10:48:46` ; `cast-service.log:662` `abonné déconnecté (0)` ; aucun `cast-service démarrage` après 10:36:34,016 | un seul propriétaire du socket (queue/verrou sur `/tmp/oplus-cast-ipc` + `/tmp/oplus-cast-event`) ; journaliser stdout/stderr de l'instance lancée par `phoneCast.exe` (le lanceur redirige déjà vers `OC_CAST_LOG`) ; vérifier avec `ps` qui détient 7236 |
| B4 | **`onPeerDeviceInfoChanged` sans `batteryInfo`** → `SyntaxError: "undefined" is not valid JSON` (l'UI fait `JSON.parse(t.batteryInfo)`) | `main.log 10:47:06` ; `background.js@181594` ; `src/dsp-service/device.py:67 peer_event_body` | toujours sérialiser `batteryInfo` (défaut `{"batteryLevel":0,"batteryCharging":false}`) dans `peer_event_body` |
| B5 | **`status` 200 vs 0** : 12 sites UI attendent `0`, le socle répond toujours `200` → `/get_feature_enable` cassé (`not iterable`), `/get_remote_device` ignoré | `main.log 10:48:59` ; `background.js@198473` ; `routes.py:75` | relever par endpoint le code attendu (doc `NATIFS-CONTRATS.md:255` dit 200) et/ou renvoyer 0 sur `get_feature_enable`, `get_remote_device`, `get_qr_info` |
| B6 | **`start_mirror` avant ODMF** : la 1re paire ODMF (10:47:07) meurt sur `SDP local: ligne vide dans le corps (attribut hors section)` (résolution 0x0 → SDP invalide). Le miroir ne marche qu'après `phone_start_mirror` (2e paire). | `cast-service.log:576` ; `dsp-service.log:49718` | ne pas émettre `rsp_odmf_key` tant que la résolution est inconnue, ou fournir un SDP de repli (1272×2772) dans `media/sdp.py` |
| B7 | **ICE instable** : 412 changements `ice-connection-state` en 24 min (2↔3), 21 candidats locaux dont 12 IPv6 + srflx. Aucun compteur de trames loggé → impossible de dire si le flux vidéo a continué après la 1re trame. | `cast-service.log` (grep `ice-connection-state`) | logguer les `MediaStats` (fps/frames/bitrate) à chaque consult ; filtrer les candidats (IPv4 LAN + srflx seulement) |
| B8 | **Notifications / appels / presse-papiers : aucun émetteur natif** côté PC | `linux.js:682-706` (noops) ; 0 `receiveNotificationAdd`/`clipboard data:`/`receiveIncalluiInfo` dans `main.log` | implémenter dans le shim : toast Linux (`notify-send`/libnotify) pour `notificationShowToast`/`notificationSilentShowToast`/`createIncallNotification` + suppression (`notificationDeleteToast`), et un vrai listener presse-papiers (`xclip -o -selection clipboard` en boucle / `wl-paste -w`) qui rappelle le `cb` de `startClipboardListening` |
| B9 | **Fichiers (CrossFile) : couche native absente** (oShare + agent) | 51 proxys §5 ; `linux.js:555 getAgentState → 'disconnected'` ; `render.log [TransmissionItem] Agent disconnected` | soit implémenter le sous-ensemble utile (`oshareConfig/InitSocket/RegisterReceive/Upload/Download` via TCP/WebSocket vers l'agent du téléphone), soit remplacer le transport par le databus (`MaterialFlowTopic`) et exposer `getAgentState → 'connected'` + `registerAgentCallback` qui rappelle |
| B10 | **Aucun service `dsprc-ipc`** (27 routes) : contrôle PC à distance, verrouillage, audio distant, historique, transferts RC | §3.3 | créer `src/rc-service` (HTTP sur `/tmp/dsprc-ipc`) ou aiguiller ces routes vers `dsp-service` avec des réponses typées |
| B11 | **`/change_show_front_windows` et `/change_welt_auto_hide` absents** de `castipc` (appelés par l'UI) | §3.2 ; `background.js@604559`, `@603583` | ajouter 2 routes + champs `ControlConfig` |
| B12 | **`msg type=2` EPI du téléphone non décodé** (`type EPI inconnu 2`, 101 o. commençant par `OAFP_BF09E06EA9147E6141C587E1B1B3F32`) | `dsp-service.log:49562` | identifier ce message (probable annonce de service / OAFP) et répondre ou l'ignorer explicitement |
| B13 | **`start_mirror` ignore 11 clés** (app cast `component_name`/`application_name`, `cast_mode` esport, `welt_auto_hide`, `show_front_windows`, `shortcut_key`, `notify_key`, `mirage_from`, `main_window_bounds`, `current_language`, `is_same_account`) | `signaling.py:793-814` vs `NATIFS-CONTRATS.md` §4.3 | au minimum `component_name`/`application_name` (app cast) et `welt_auto_hide`/`show_front_windows` |
| B14 | **Mini-fenêtre : état non rejoué** après relance UI (`connectCallbackInfo:null`, `isHaveCastAbility:false`) alors que le téléphone est toujours connecté (session EPI 10:47→11:11) | `main.log 10:48:59 [miniwindow] 获取到了数据{…null…}` ; `ipc/events.py:_replay` | rejouer `connect_callback` + `switchStatus` (dernier état par device) à chaque nouvel abonné au flux d'événements |
| B15 | **Entrées `input_service` du téléphone ignorées** (téléphone → souris PC) | `dsp-service.log:49655-49680` ; `cast.py:391` | si le 1:1 les exige : consommer `synergy_pc_update_cursor_position` / `enable_key_event` et piloter le curseur (X11 XTest) |

---

## 7. Ce qui n'a JAMAIS été vérifié en réel (à faire, avec preuve attendue)

1. **Audio PC** : appeler `/change_audio_output {"audio_output_source":1}` puis vérifier `première trame audio décodée (OPUS -> PCM)` (`media/session.py:440`).
2. **Contrôle du miroir** : clic/clavier sur la fenêtre de cast → rien n'est implémenté (ligne 7 du tableau §1) ; vérifier d'abord le format attendu par le téléphone (`input_service` / `key_events`, `docs/REVERSE-LAN-16.md:443`).
3. **Fichiers** : envoyer un fichier PC→tél et tél→PC ; attendre aujourd'hui un échec silencieux (B9).
4. **Presse-papiers** : copier sur le téléphone → attendre `[clipboard] clipboard data:` dans `main.log` (absent aujourd'hui, B8).
5. **Notifications** : déclencher une notification téléphone → `receiveNotificationAdd` dans `main.log` (0 aujourd'hui) + toast natif (no-op aujourd'hui).
6. **Appel entrant** : `incallui_info` + `createIncallNotification` (0 aujourd'hui).
7. **Déconnexion / reconnexion** depuis l'UI (`/stop_connection`, `/cancel_connection`) : routes inexistantes (B2).
8. **Connexion déclenchée par le PC** (`/request_connection`) : le téléphone s'est connecté seul dans les deux runs.
9. **Multi-écran / pad / 2e écran** : aucun trafic, aucun code (ligne 16 de la matrice).
10. **App cast** (`component_name` non vide) et **mode esport** (`cast_mode=1`, `start_gamecast_setting`) : jamais testés, paramètres ignorés (B13).
11. **Routes cast** `/stop_mirror`, `/stop_all_cast`, `/change_image_quality`, `/change_audio_output`, `/change_set_short_cut_key` : jamais appelées (1 seul appel cast = `/start_mirror`).
12. **`/ping`, `/get_local_device`, `/set_log_mode`, `/auto_upload_log_feedback`, `/file_transfer_status`, `/set_websocket_status`, `/notify_process_restart`** : présents/implémentés mais 0 appel dans les logs du 2026-12-18.
