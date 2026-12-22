# neon-bridge — shim Linux (JS pur)

Remplace `resources/neon-bridge/index.node` (N-API Windows, PE32+) sous Linux.
Contrat : `docs/CONTRATS-DSP.md` §1 et §3, `docs/NATIFS-CONTRATS.md` §2.3.

Câblage (`harness-main.js`) : `Module._extensions['.node']` et `process.dlopen` résolvent
uniquement dans `harness/shims/` ; pour `neon-bridge/index.node`, ils chargent
`harness/shims/neon-bridge/index.js` (résolution uniquement dans `harness/shims/`). Si le shim
manque, le harnais journalise `SHIM MANQUANT <fichier>` (un proxy générique reste utilisé pour
les `.node` inconnus comme `network-interface.node`).
Le module exporte directement l'objet API (`require(...)` → objet méthode),
comme le `.node` d'origine (module webpack 1024 → module 8 `default`).

## Fichiers

| Fichier | Rôle |
|---|---|
| `index.js` | API : `subscribe*`, `unsubscribe*`, méthodes Linux réelles, Proxy de repli |
| `events.js` | clients Unix ligne-JSON (`{event, msg}`), parsing, routage, reconnexion backoff + ré-abonnement |
| `linux.js` | implémentations Linux (système, pactl, registre JSON, notifications natives, presse-papiers réel, agent, nmcli/iw, `/proc`, disque, CrossFile/oshare + adaptateur dsp IPC) |
| `thumbnails.js` | serveur HTTP local de miniatures (`/thumbnail/<fileId>/<b64>`, `/thumbnail/?path=`) + génération JPEG + push `sendprot` au renderer |
| `selftest.js` | faux serveurs Unix + vérifications (`node harness/shims/neon-bridge/selftest.js`) |

## Sockets d'événements

Chemins lus dynamiquement dans l'environnement à chaque connexion (défauts du contrat) :

| Kind | Variable | Défaut | `subscribe*` |
|---|---|---|---|
| dsp | `DSP_EVENT_SOCKET` | `/tmp/oplus-dsp-event` | `subscribe(id, cb)` |
| cast | `CAST_EVENT_SOCKET` | `/tmp/oplus-cast-event` | `subscribeCast(id, cb)` |
| ex | `EX_EVENT_SOCKET` | `/tmp/oplus-ex-event` | `subscribeEx(id, cb)` |
| rc | `RC_EVENT_SOCKET` | `/tmp/dsprc-event` | `subscribeRc(id, cb)` |
| rcui | `RCUI_EVENT_SOCKET` | `/tmp/dsprcui-event` | `subscribeRcUi(id, cb)` |

Une seule connexion par socket, partagée par tous les abonnements. Socket absent =
tentatives silencieuses avec backoff exponentiel (200 ms → 5 s max, timers/sockets
`unref()`), jamais de crash. Les abonnements restent en mémoire : après reconnexion,
les callbacks sont immédiatement réactifs. Un serveur qui attendrait une ligne
d'abonnement explicite peut être servi avec `NEON_BRIDGE_SEND_SUBSCRIBE=1`
(`{"action":"subscribe","event_id":id}\n`).

## Format délivré aux callbacks (dérivé de `official/asar/background.js` 16.0.33)

Ligne socket : `{"event":"<nom>","msg":"<JSON en chaîne>"}` (double encodage).
Le shim adapte pour que chaque callback officiel reçoive **ce qu'il parse** :

- `subscribeCast("cast_callback", cb)` : `cb` reçoit la **ligne complète** (chaîne),
  `JSON.parse(s)` → `{event: "onCastSuccess", msg: "<json>"}` puis `JSON.parse(msg)`.
- `subscribe(...)` (dsp) : `cb` reçoit le **payload** (chaîne JSON) :
  - `databus_callback` → `{"event":"on_topic_received","topic_name":…,"topic_message":"<json>"}`
    (ou `on_register_app_result`, `on_dbs_status_result`, `databus_callback_enable`).
    Tolérance : un corps `{"topic":…,"msg":…}` ou un événement interne
    `on_topic_received` est normalisé de la même façon ; alias `databus` accepté.
  - `onAgentFound` : device normalisé pour le renderer
    (`protcol_device_id`, `device_name`, `is_same_account`, `connect_address`,
    `device_type`) à partir de `deviceId/deviceName/isSameAccount/ip/deviceType`.
    Alias `agent_found` accepté.
  - `onAgentLost` : `{protcol_device_id,…}` (depuis `deviceId`/`device_id`). Alias `agent_lost`.
  - `onPeerDeviceInfoChanged` : `{batteryInfo:"<json>",…}` (synthétisé depuis
    `batteryLevel`/`batteryCharging` si absent). Alias `peer_info`.
  - `onNetworkChange` : `{network_status:…}` (depuis `status`/`state` si besoin).
  - `bind_service` : `{status:…}`.
  - `child_process_callback` : accepte `{event:"child_process_callback",msg:"{\"event\":\"OnChildProcessExit\",\"data\":{…}}"}`
    **et** la forme non double-encodée `{event:"OnChildProcessExit",data:{status,pid}}`
    (ligne brute livrée).
  - `onLogBroadcast`, `account_status`, `ptc_exit`, `connect_callback`,
    `usb_state_callback`, `*_device_name_change_callback`, `onPeer*StateChanged` :
    payload JSON livré tel quel.
- `subscribeRc` / `subscribeRcUi` : si l'événement est l'id abonné, `msg` est livré
  (ex. `"[remote_control] message"` ou `{"event":"OnRCStateChange",…}`) ; sinon
  l'événement interne est normalisé en `{"event":<ev>,…}` et diffusé aux abonnés.
- `subscribeEx` : même logique que `cast`.

## Méthodes

- Réelles : `initLog`, `GetSystemInfo` (`/etc/os-release`, `/sys/class/dmi/id`,
  `/etc/machine-id`), `isSupportedWindows` (`false`), `GetSystemPowerInfo`
  (`/sys/class/power_supply`), `wifiInformation` (`nmcli`/`iwgetid`/`iw`),
  `checkLocalNetwork` / `registerNetworkPermissionCallback` (accordé),
  `ReadRegistry`/`WriteRegistry`/`EnumerateRegistrySubkeys` (fichier JSON
  `~/.config/O+Connect/neon-bridge-registry.json`, surchargeable
  `NEON_BRIDGE_REGISTRY_PATH` ; `MachineGuid` → `/etc/machine-id`),
  `StartMonitorPackagesRegistry`/`StopMonitorPackagesRegistry`,
  `DeleteCurrentUserRegistAutoRun`, `find_processes_by_name` (`/proc`),
  `checkProcessesRunning`, `ShellExecuteEx` (`-1223`), `QueryServiceStatus`
  (`{state:"running"}`), `get_volume_free_space` (`statfsSync`/`df`),
  audio `pactl` (`get/setSystemVolume`, `get/setSystemMute`,
  `store/restoreVolumeSnapshot`, `listAudioDevices`), `play_mp3`/`playAudioFile`
  (ffplay/mpg123/paplay),
  `uploadLoggerFile` (Promise), `initLog`, `setFileTimestamps`,
  `getDesktopWallpaper` (`{code:0,data:''}`), `getSystemFileThumbnail` (`''`),
  `getOpenAppsByPath` (`[]`), `openFileBySpecificApp` (`false`).
- **Notifications natives** (plus de no-op) :
  backend `gdbus` (`org.freedesktop.Notifications.Notify`/`CloseNotification`,
  arguments positionnels précédés de `--` pour que `expire_timeout=-1` ne soit
  pas lu comme une option ; `replace_id` uint32 et `expire_timeout` int32 borné),
  repli `notify-send -p` (`-u`, `-t`, `-r`, `-a`, `-i`), détection par présence
  des binaires. `notificationShowToast`/`notificationSilentShowToast` (urgence
  basse)/`createNotification`/`createVerificationCodenotification` (actions
  default + copier)/`createIncallNotification` (raccrocher + réponses SMS)/
  `appNotificationMessage` (bouton) envoient un toast réel, conservent l'id de
  remplacement par clé/alias et le ferment via `CloseNotification` sur
  `notificationDeleteToast`/`removeSingleNotification`/`clearAllNotification`.
  `hasUnreadNotification` reflète les notifications actives (`"true"`/`"false"`).
  `requestNotificationPermission[Realtime]` → cb(booléen, accordé ssi un backend
  existe). `openNotificationCenter` → `"success"` si backend présent (ou
  `NEON_BRIDGE_NOTIFICATION_CENTER_CMD`), `"error"` sinon ;
  `openNotificationPerferences` lance `gnome-control-center notifications`
  (repli `systemsettings5 kcm_notifications`). `notificationRegisterCallback`
  arme un `gdbus monitor` sur le service : les signaux `ActionInvoked` et
  `NotificationClosed` déclenchent les callbacks (par notification :
  `click`/`action`/`hangup`/`reply`/`close` ; global : `{NotificationType,
  ActionType, key[, msg]}`).
- **Presse-papiers réel** : écoute `wl-paste --type text --watch` (Wayland) ou
  polling `xclip -selection clipboard -o` / `xsel --clipboard --output` (X11,
  période `NEON_BRIDGE_CLIPBOARD_POLL_MS`, 250 ms par défaut) ; chaque
  changement réel rappelle le cb de `startClipboardListening` avec un
  `ClipboardBean` JSON `{crossdeviceClipboardVersion:"1000", source, data:{text:
  {content, encoding:"utf-8"}}}` (`source` par défaut `"windows"`,
  `NEON_BRIDGE_CLIPBOARD_SOURCE`). Anti-écho du texte écrit par le PC
  (`setClipboardData`, qui accepte chaîne ou `ClipboardBean` et écrit via
  `wl-copy`/`xclip`/`xsel`). `getClipboardCopyFilePaths` lit `text/uri-list`
  (repli `x-special/gnome-copied-files`) et renvoie `{"filename":"a;b"}`.
  `stopClipboardListening` arrête le timer/processus. `initclipboard`
  réinitialise l'état. Backend sans binaire/display → `startClipboardListening`
  renvoie `false` et journalise.
- **Agent** : `createAgent`/`connectAgent(deviceId[, type, address])` établit
  l'état connecté (`getAgentState` → `"connected"`, sinon `"disconnected"`),
  `reSetAgent` le repasse à `"disconnected"` ; `registerAgentCallback`
  enregistre `onConnect(deviceId)`/`onDisconnect(deviceId)`/`onMsg`, rejoue
  `onConnect` si déjà connecté et est rappelé à chaque transition.
  `sendMsg(json)` / `sendMsg(deviceId, json)` implémente le CrossFile local
  (`file.root`, `file.path.list`/`file.select.path`, `file.category.query`,
  `file.recently.list`, `app.permissions`, `init.capability.sync`, `file.list.search`…)
  et répond via `onMsg` au format `{api, sessionId, deviceId, statusCode:0, result}` ;
  racine locale `NEON_BRIDGE_CROSSFILE_ROOT` ou `$HOME` (chemin virtuel
  `/storage/emulated/0`).
- **Nettoyage** : `__shutdown()` (et `process.once('exit')`) ferme le moniteur
  D-Bus et le processus d'écoute presse-papiers ; plus de processus orphelin.
- Le reste des méthodes connues (drag & drop, File Provider, oshare, recherche
  de fichiers…) : Proxy de repli qui journalise `BRIDGE_ACCESS <nom>` sur stderr
  (une fois par nom) et renvoie une valeur inoffensive appelable/awaitable.
  Aucune méthode ne lève : chaque implémentation est ceinturée.

## Miniatures & CrossFile (T35)

### Serveur HTTP local de miniatures (`thumbnails.js`)

Démarré automatiquement dans le processus main Electron (bind `127.0.0.1`, port
éphémère ; `NEON_BRIDGE_THUMBNAIL_SERVER=0` pour le désactiver), ou à la demande via
`_startThumbnailServer()` (tests). Routes :

| Requête | Effet |
|---|---|
| `GET /thumbnail/<fileId ou 'thum'>/<b64(path sans '/' ou complet)>` | miniatures des fichiers téléphone/aperçus vidéo (`FileIcon.vue`, `video_preview_window` : `btoa(unescape(encodeURIComponent(path.slice(1))))`) |
| `GET /thumbnail/?path=<b64url(path)>` (+ `&width=`/`&height=`) | miniatures fichiers locaux (`fileSearchGetThumbnails`, recherche IA : `rp(path)` base64url sans padding) |
| `HEAD` | mêmes en-têtes sans corps |

Réponses : `200` (octets image, `Content-Type` réel de l'image servie, `Cache-Control:
public, max-age=86400`, `Access-Control-Allow-Origin: *`), `400` (path manquant/base64
invalide), `404` JSON `{error}` (fichier absent, type non média, vidéo sans vignette),
`405` (méthode autre que GET/HEAD).

- **Images** : vignette JPEG générée par `magick`/`convert`, `ffmpeg` ou
  `gst-launch-1.0` (`decodebin ! videoscale ! jpegenc ! multifilesink max-files=1`,
  cache `os.tmpdir()/neon-bridge-thumbs` surchargeable `NEON_BRIDGE_THUMBNAIL_DIR`) ;
  sans outil de conversion, le fichier d'origine est servi avec son vrai type MIME.
- **Vidéos** : première image extraite par `ffmpeg`, `ffmpegthumbnailer` ou
  `gst-launch-1.0` ; sans outil ou échec ⇒ `404` propre.
- **Port poussé au renderer** : `ipc_renderer_event` `{event:"sendprot", data:<port>}`
  (`webContents.send`, sans `callbackId`) — c'est exactement `httpserverType.SENDPROT`
  attendu par `App.vue` du renderer 16.0.33 qui fait `toast/update {key:"prop",
  value:port}` + `localStorage.setItem("thumbnail_server_port", port)`. Le hook
  ré-émet à chaque `web-contents-created` / `did-finish-load`, après
  `app.whenReady()` (+1500 ms) et répond à `ipc_main_event {name:"ipc_event_init",
  data:"sendprot"}` (enregistrement `C.A.on("sendprot")` côté renderer) en renvoyant
  le port au `event.sender`. En complément,
  `localPort` est fusionné dans `<userData>/config.json` (clé lue par `FileIcon.vue`
  via `electron-store`, `NEON_BRIDGE_LOCALPORT_STORE=0` pour désactiver) ; le serveur
  officiel `LOCAL_THUMBNAIL` (module 1547/1552) reste fonctionnel car
  `fileSearchGetThumbnails` est implémenté.

### API CrossFile / oshare

Adaptateur HTTP sur socket Unix dsp (`DSP_IPC_SOCKET` ou `NEON_BRIDGE_DSP_IPC`,
défaut `/tmp/oplus-dsp-ipc`), corps JSON en POST, réponses `{status, data, msg}` :

| Méthode(s) neon-bridge | Adaptateur |
|---|---|
| `searchRemoteFiles`/`searchRemoteFolders`/`searchRemoteRecentFiles`/`searchRecentDirectoris`/`searchFilesByName`/`fileSearch` | `POST $NEON_BRIDGE_FILE_LIST_ROUTE` (défaut `/file_transfer_list`, T33) avec `{x, y, cast_width, cast_height, file_type, session_code, left_num, timeout}` → `files[]` mappés `{id, fileId, name, path, filePath, fileUri, size, fileSize, md5, isDirectory:false, …}` ; `keyWord`/`keyword`/`searchValue` filtre le nom ; callback `cb(JSON.stringify(list))` si fourni, sinon Promise |
| `oshareUpload(taskId, transferParamsJson, progressCb, resultCb)` | `POST $NEON_BRIDGE_FILE_SEND_ROUTE` (défaut `/file_transfer_send`, 2001) avec `files[]` `TransferFileInfo` (stat local pour `fileSize`), `file_server_ip`/`file_server_port` (`NEON_BRIDGE_FILE_SERVER_IP/PORT`), `file_type`, `session_code` ; `progressCb(taskId, 100)` + `resultCb(taskId, 'TASK_SUCCESS'|'TASK_FAILED', msg)` |
| `oshareDownload(taskId, …)` | attente d'un `1004` entrant : `progressCb(taskId, 0)` puis `resultCb(taskId, 'TASK_SUCCESS', '')` si un événement dsp 1004 correspondant arrive, sinon `TASK_FAILED` (annulation, `1003`/`1005`, ou timeout `NEON_BRIDGE_DOWNLOAD_TIMEOUT_MS` défaut 30 s) |
| `oshareRegisterReceive(onProgress, onResult)` | mémorise les callbacks et s'abonne à l'événement dsp `synergy_file_transfer_callback` : `cmd 1004` → `onProgress(<fileName>, 100)` + `onResult(<fileName>, 'TASK_SUCCESS', '')` par fichier ; `1003`/`1005` → `onResult(sessionCode, 'TASK_FAILED', reason)` |
| `oshareCancelTask`/`oshareCancelFileTask` | `onResult(taskId, 'TASK_FAILED', 'cancelled')` si callback enregistré, `true` |
| `oshareConfig`/`oshareSetDebugLog`/`oshareInitSocket` | mémorisés (config, niveau, drapeau), `true` |
| `fileSearchGetThumbnails`/`searchThumbnails`/`searchBigthumbnails` | vignettes locales `[{filePath, thumbnailPath, width, height, mime}]` (Promise ou `cb(JSON.stringify(...))`) ; utilisé par le serveur officiel `LOCAL_THUMBNAIL` (module 1552) et la recherche IA |
| `oshareGetThumbnail(filePath, width, type)` | Promise `data:image/(png|jpeg);base64,…` (miniature) ou `""` |
| `fileSearchInit`/`fileSearchUnInit`/`releaseRemoteFileSearchSession` | drapeau local / `true` |
| `filedetails(path)` | `{path, exists, size, isDirectory:false, lastModifiedDate}` (stat local) |
| `fileHighlighting(paths)` | journalisé, `true` |
| `copyFilesToClipboard`/`copyFilesToCustomClipboard`/`copyLocalFilesToClipboard` | `text/uri-list` (`file://` URI) via `xclip -selection clipboard -t text/uri-list` ou `wl-copy --type text/uri-list` (dry-run journalisé), `true`/`false` |
| `fileManagerAddDragListening`/`fileManagerRemoveDragListening`/`startAllTypeDragListen`/`stopAllTypeDragListen`/`setProgrammaticDragCallback` | callbacks mémorisés (pas de drag natif Electron sous Linux), `true` |
| `fileManagerImageCorrectFormatter` | identité |
| `fileMovement` | valeur typée `{moved:false, supported:false, error:'fileMovement hors périmètre Linux (opération dossier téléphone)'}` (ou `cb(JSON)`), ne lève pas |
| `StartCopyFile`/`StartFileDragOut`/`CancelFileDragOut`/`DragFileFromMobile`/`CancleFilePaste`/`CreateSystemLocalDrag`/`startDrag`/`dragLocalRollback`/`dragPeerToLocal` | hors périmètre Windows : `cb(JSON {"supported":false,"state":"FAILED","message":"<nom> hors périmètre Linux (glisser-déposer / copie native Windows)"})` si callback, sinon `false` |
| `DragOutFileDownloadFinish`/`CopyFIleDowndloadFinish` | `true` |
| `createFileProviderManager`/`fileProviderManagerSignalEnumerator*`/`fileProviderCheckExtensionAuthorization`/`showExtensionSystemSettingsPage`/`installMountedAppWithAdminAuthorization` | `false` (File Provider Windows hors périmètre) |

Plus aucun Proxy muet pour ces API : chaque appel renvoie une valeur typée
(objet/JSON/false) documentée ci-dessus.

### Agent lié au dsp-service

`getAgentState()` renvoie `"connected"` si `connectAgent()` a été appelé **ou** si le
dsp-service répond sur son socket (`GET $NEON_BRIDGE_DSP_PING_ROUTE`, défaut `/ping`,
sonde asynchrone mise en cache 1 s, timeout 800 ms), sinon `"disconnected"`.
`registerAgentCallback(onConnect, onDisconnect, onMsg)` mémorise les callbacks et
rejoue `onConnect(agentDevice || 'dsp-service')` si déjà connecté ; chaque transition
de la sonde dsp appelle `onConnect('dsp-service')` / `onDisconnect('dsp-service')`
(si aucun agent explicite).

## Variables d'environnement utiles

| Variable | Effet |
|---|---|
| `NEON_BRIDGE_DRY_RUN=1` | mode test/mock : aucune commande externe réelle, journal dans `NEON_BRIDGE_DRY_RUN_LOG` (fichier JSONL) ou stderr |
| `NEON_BRIDGE_NOTIFY_BACKEND` | force `gdbus` / `notify-send` / `none` |
| `NEON_BRIDGE_NOTIFY_APP` | nom d'application affiché (défaut `O+ Connect`) |
| `NEON_BRIDGE_GDBUS_BIN` / `NEON_BRIDGE_NOTIFY_SEND_BIN` | chemins des binaires |
| `NEON_BRIDGE_NOTIFICATION_CENTER_CMD` | commande shell lancée par `openNotificationCenter` |
| `NEON_BRIDGE_CLIPBOARD_BACKEND` | force `wayland` / `x11` / `none` |
| `NEON_BRIDGE_CLIPBOARD_SOURCE` | champ `source` du `ClipboardBean` (défaut `windows`) |
| `NEON_BRIDGE_CLIPBOARD_POLL_MS` | période de polling X11 (défaut 250) |
| `NEON_BRIDGE_WL_PASTE_BIN` / `NEON_BRIDGE_WL_COPY_BIN` / `NEON_BRIDGE_XCLIP_BIN` / `NEON_BRIDGE_XSEL_BIN` | chemins des outils presse-papiers |
| `DSP_IPC_SOCKET` / `NEON_BRIDGE_DSP_IPC` | socket HTTP dsp (défaut `/tmp/oplus-dsp-ipc`) |
| `NEON_BRIDGE_FILE_LIST_ROUTE` / `NEON_BRIDGE_FILE_SEND_ROUTE` / `NEON_BRIDGE_DSP_PING_ROUTE` | noms de routes dsp paramétrables (défauts `/file_transfer_list`, `/file_transfer_send`, `/ping`) |
| `NEON_BRIDGE_FILE_SERVER_IP` / `NEON_BRIDGE_FILE_SERVER_PORT` | serveur fichier PC annoncé dans 2001 par `oshareUpload` (sinon `TASK_FAILED` explicite) |
| `NEON_BRIDGE_THUMBNAIL_SERVER` | `0` pour ne pas démarrer le serveur HTTP de miniatures en Electron main |
| `NEON_BRIDGE_THUMBNAIL_DIR` | cache des vignettes JPEG (défaut `os.tmpdir()/neon-bridge-thumbs`) |
| `NEON_BRIDGE_LOCALPORT_STORE` | `0` pour ne pas écrire `localPort` dans `<userData>/config.json` |
| `NEON_BRIDGE_CONVERT_BIN` / `NEON_BRIDGE_FFMPEG_BIN` / `NEON_BRIDGE_FFTHUMBNAILER_BIN` / `NEON_BRIDGE_GST_BIN` | binaires de vignettes forcés |
| `NEON_BRIDGE_CROSSFILE_ROOT` | racine locale exposée par `sendMsg` (défaut `$HOME`) |
| `NEON_BRIDGE_DOWNLOAD_TIMEOUT_MS` | délai d'attente de `oshareDownload` avant `TASK_FAILED` (défaut 30000) |

## Vérification

```console
node harness/shims/neon-bridge/selftest.js   # SELFTEST OK (226 vérifications, 226 ok)
```

Le selftest s'exécute en `NEON_BRIDGE_DRY_RUN=1` (aucun serveur X/Wayland/D-Bus
réel requis). Un toast réel non intrusif (gdbus) + fermeture immédiate a aussi
été vérifié manuellement sur la session GNOME Wayland. Le selftest T35 couvre :
serveur miniatures (GET `/thumbnail/thum/<b64>`, `/thumbnail/<fileId>/<b64>`,
`/thumbnail/?path=<b64url>`, HEAD, 404/400/405, `fileSearchGetThumbnails`,
`searchThumbnails` cb, `oshareGetThumbnail` data URL), payload `sendprot` et push
`ipc_renderer_event` + réponse `ipc_event_init` (faux Electron), faux serveur dsp IPC unix (`/ping`,
`/file_transfer_list`, `/file_transfer_send`) : `searchRemoteFiles`/`fileSearch`,
route paramétrable, `oshareUpload` 2001 + TASK_SUCCESS/TASK_FAILED, événement dsp
1004 → `oshareRegisterReceive`, `getAgentState` connecté/déconnecté selon dsp +
callbacks, classement typé des API hors périmètre.

Reste à valider avec l'UI 16.0.33 réelle et le téléphone : réception effective par
le renderer du `sendprot` (vignettes non remplacées par l'icône par défaut,
`localPort` lu par `FileIcon.vue`), vignettes de vrais fichiers téléphone
(nécessite le téléchargement du fichier côté PC), toast/action/notifications,
presse-papiers bidirectionnel, et push 2001 avec un serveur fichier PC réel.
