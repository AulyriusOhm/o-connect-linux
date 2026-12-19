# NATIFS-CONTRATS — main process d'O+ Connect 17.100.10 (Windows)

Analyse du fichier **`official/asar/background.js`** (12 455 580 octets, 8 lignes,
10 240 114 caractères de code minifié, bundle webpack « tableau » de **1 726
modules**, 2 trous aux index 395 et 518).

Toutes les positions `@N` sont des **offsets en caractères** dans
`official/asar/background.js` (référence en lecture seule, non modifiée).
Toutes les citations sont **verbatim** (copiées du minifié, sans reformatage).

Aucune source map n'existe pour ce bundle : `background.js` est la seule
référence. Le renderer (`official/src-recovered/`) n'est cité que pour les
valeurs d'UI (choix de qualité, payloads émis).

---

## 0. Outils et artefacts produits

Note (19/12) : les quatre outils ci-dessous ont été **retirés du dépôt** lors du nettoyage ;
leurs sorties `official/main/*` restent régénérables depuis `official/asar/background.js`.

| Fichier (outil retiré du dépôt le 19/12) | Rôle |
|---|---|
| ~~`tools/beautify_main.sh`~~ | js-beautify de `background.js` → `official/main/beautified.js` (+ `chunk-0.beautified.js`), puis découpage webpack. `--with-modules` embellit aussi les modules. |
| ~~`tools/split_webpack.py`~~ | découpe le tableau webpack en `official/main/modules/NNNN.js` (index = **module id webpack**, donc `n(232)` → `modules/0232.js`) + `official/main/modules-index.tsv` (index, chemin, taille, offset, tête). Vérifie le réassemblage à l'identique. |
| ~~`tools/extract_ipc.py`~~ | résout les alias `X=n(id)` + les exports `n.d(t,"Nom",()=>var)` + les objets enum, et produit `official/main/ipc-channels.tsv` (373 canaux) et `official/main/enums.tsv` (1 190 entrées). |
| ~~`tools/main_grep.py`~~ | grep de `background.js` avec **offset + module webpack + contexte** ; `--module N` affiche un module. |

Sorties générées :

```
official/main/beautified.js            14 883 565 o  (js-beautify, indent 2, pas de wrap)
official/main/chunk-0.beautified.js        87 818 o  (chunk webpack 0 = définitions d'outils MCP)
official/main/modules/NNNN.js            1 726 fichiers (embellis)
official/main/modules-index.tsv
official/main/enums.tsv
official/main/ipc-channels.tsv
```

Rejeu (outils retirés du dépôt le 19/12) : js-beautify de `background.js` avec découpage des
modules (≈ 2 min 20 s, 16 cœurs), puis extraction des canaux IPC et enums, mêmes sorties
`official/main/*`.

---

## 1. (a) Binaires Windows lancés par le main process

### 1.1 Vue d'ensemble

| Binaire | Lancé par le JS ? | Mécanisme | Arguments | Élévation |
|---|---|---|---|---|
| `app_process/phoneCast.exe` | **oui** | `child_process.spawn` direct | `["1","0"]` ou `["1","1",<PhoneModel>]` | non |
| `app_process/screenshare.exe` | **oui** (indirect) | pipe `\\.\pipe\dspipc`, `GET /start_child_process` | `["0"]`/`["1"]`/`["2"]` | **oui** (`require_elevation:true`) |
| `daemon/devicespace.exe` (le « DSP ») | **oui** | `OplusConnectUtils.exe /repairService` (UAC) puis repli `spawn`/`execFile` | `[]` | via `OplusConnectUtils` |
| `daemon/oplus_remote_service.exe` | **oui** (indirect) | `sc.exe create/start "OplusRemoteService"` sous UAC ; `OplusConnectUtils.exe /repairRcService` en prod | — | **oui** |
| `daemon/oplus_remote_ui.exe` | **oui** | `spawn` avec repli `execFile` | `[]` | non |
| `OplusConnectUtils.exe` | **oui** | `ShellExecuteEx(..., "runas")` | `/repairService`, `/repairRcService`, `/stopRcDevAndRepair` | **oui** (UAC) |
| `daemon/generic-agent/node-runtime/bin/node.exe` | **oui** | `child_process.spawn` | `[<gaRoot>/dist/cli.js, "--ws"]` | non |
| `daemon/logupload.exe` | **non** (0 occurrence) | — | — | — |
| `daemon/pantaChannelService.exe` | **non** (1 occurrence = simple lecture de nom pour un rapport de diagnostic) | — | — | — |
| `daemon/SLDesktopAgent.exe`, `daemon/unlock_helper.exe` | **non** (0 occurrence) | — | — | — |
| `bin/dsp.exe` | **non** (0 occurrence de `dsp.exe` dans tout le bundle) | — | — | — |
| `childprocess/ChildProcess.exe`, `everything.exe`, `daemon/bin/adb.exe` | **non** (0 occurrence) | lancés par les binaires natifs | — | — |
| `sc.exe` | oui | `ShellExecuteEx` | `stop|create|start "<service>"`, `binPath="<exe>"` | oui |
| `taskkill` / `taskkill.exe` | oui | `ShellExecuteEx` + `execFile` | `/f /im "devicespace.exe"`, `/f /IM "oplus_remote_service.exe"`, `/F /IM "<nom>"` | oui / non |
| `powershell.exe` | oui | `execSync` | `-NoProfile -NonInteractive -Command/-EncodedCommand` | non |
| `wmic` | oui | `execSync` | `cpu get name`, `desktopmonitor get screenwidth|screenheight`, `computersystem get name`, `cpu get architecture` | non |
| `where.exe`, `ping.exe`, `powercfg` | oui | `execSync` | `where.exe node`, `ping`, `powercfg /getactivescheme` | non |

### 1.2 Classe de base (module webpack **374**) — contrat de spawn générique

`official/main/modules/0374.js` — la classe abstraite utilisée par CastManager :

```js
start(){if(this.isRunning)return void i.logger.info(E,"Process is already running");const e=a.default.isDev()?this.getDevProcessPath():this.getProdProcessPath();i.logger.info(E,"processPath info  = "+e);const t=this.getStartupArgs();i.logger.info(E,"getStartupArgs returned: "+JSON.stringify(t));try{this.process=Object(_.spawn)(e,t,this.getProcessConfig())}catch(e){i.logger.error(E,"process start fail, error: "+e)}
```

(`background.js@1874580`)

```js
getProcessConfig(){return{detached:!1}}getStartupArgs(){return["1"]}
```

(`background.js@1875804` et suivants)

Conséquences, identiques pour tous les sous-classes qui ne surchargent pas :

- **`cwd`** : non fourni → hérite du cwd du main process (électron).
- **`env`** : non fourni → hérite de `process.env` (donc `LOCALE`, `THEME_MODE`
  lus plus loin sont lus **dans le main**, pas passés à l'enfant).
- **stdio** : non fourni → `"pipe"` par défaut ; `wacthEvent()` attache
  `this.process.stdout.on("data",e=>{})` et `stderr.on("data",…)` avec des
  callbacks **vides** : les flux sont **vidés puis jetés** (aucune télémétrie
  sur stdout/stderr). `background.js@666917` (module 68) :
  `this.process.stdout.on("data",e=>{}),this.process.stderr.on("data",e=>{}),this.process.on("close",…`
- **stdin** : jamais écrit, jamais fermé explicitement.
- **échec** : si `process.pid` est indéfini, seul un log est écrit, aucune relance.

### 1.3 `phoneCast.exe` — module **68** (`CastManager extends processManager`)

```js
getDevProcessPath(){return s.a.isMac()?_.a.resolve(__dirname,`../../cast-service/output/${this.fileName}.app/Contents/MacOS/${this.fileName}`):s.a.isWin()?_.a.resolve(__dirname,"../../cast-service/output/win/phoneCast.exe"):""}getProdProcessPath(){return s.a.isMac()?_.a.join(__dirname,"..","/app_process/手机投屏.app/Contents/MacOS/手机投屏"):s.a.isWin()?_.a.join(__dirname,"../..","/app_process/phoneCast.exe"):""}getProcessConfig(){return{...super.getProcessConfig()}}
```

(`background.js@664716` dev, `@664943` prod)

```js
getStartupArgs(){if("cast"==this.action)return["1","0"];if("setting"==this.action){const e=c.deviceInfoManager.getDeviceInfo(this.deviceId);let t="";return e&&(t=e.connectionInfo.PhoneModel||""),["1","1",t]}}
```

(`background.js@667032`)

Résolution effective (prod, `__dirname` = `<install>/resources/app.asar`) :

| | Chemin |
|---|---|
| dev | `<repo>/cast-service/output/win/phoneCast.exe` |
| prod | `path.join(<install>/resources/app.asar, "../..", "/app_process/phoneCast.exe")` = **`<install>/app_process/phoneCast.exe`** (vérifié : `/home/user/oplus-wine/app_process/phoneCast.exe`, 15 510 560 o) |

`argv[0]` (« 1 ») est constant ; `argv[1]` = mode (`0` = cast, `1` = fenêtre de
réglages esport) ; `argv[2]` = `PhoneModel` en mode `setting`.

`start()` de la sous-classe est asynchrone (vérification de version macOS
`Object(u.a)(TAG,"11")`, no-op sur Windows) puis `super.start()`.

Arrêt : `stop()` → `this.process.kill()` (SIGTERM), plus un `stop_mirror` sur le
pipe. En fin de mise à jour, `Ae(z?"phoneCast.exe":"手机投屏")` où `z` = `isWin` et
`Ae` = `taskkill /F /IM "…"` (`background.js@1542223`, module 254).

### 1.4 `screenshare.exe` — module **133** (`screenshareManager`) via le DSP

Sur Windows, la sous-classe **n'appelle jamais `spawn`** : elle étend
`DspProcessManager` qui délègue au démon `devicespace.exe` par le pipe
`\\.\pipe\dspipc`.

```js
getProdProcessPath(){return d.a.join(__dirname,"../..","/app_process/screenshare.exe")}getRequireElevation(){return!0}
```

(`background.js@1082155`)

```js
getStartupArgs(){const e={PURE_LAUNCH:0,INPUT_DEVICE:1,EXTENDED_DISPLAY:2}[this.action];return[e]}
```

(`background.js@1081451`) → `argv` = `["0"]`, `["1"]` ou `["2"]`.

Chemin prod = **`<install>/app_process/screenshare.exe`** (4 053 528 o).
Sur macOS (même module) : `spawn` direct + `execSync('pkill -f "<path>" …')`.

### 1.5 `daemonServiceInit` — module **73**, services Windows

Prod (`background.js@691552`) :

```js
}else if(await C("O+Connect Service"),!h("devicespace.exe")){const e=o.a.join(a.default.getAppExePath(),"OplusConnectUtils.exe"),t=o.a.resolve(__dirname,"../../daemon/devicespace.exe"),n=await _.default.ShellExecuteEx(e,o.a.dirname(e),"/repairService","runas",!1,!0);
```

- `C(nom)` = `neon-bridge.QueryServiceStatus(nom)` (état `state === "running"`).
- `h(nom)` = `neon-bridge.find_processes_by_name(nom)` (liste vide ou non).
- `OplusConnectUtils.exe` = `getAppExePath() + "/OplusConnectUtils.exe"`
  (`getAppExePath` = `dirname(app.getPath("exe"))`) ; cwd = ce même dossier ;
  `runas` ; 6ᵉ argument `!0` = attente synchrone (le 5ᵉ `!1` est le flag
  « cacher »).
- codes de retour : `-1223` = **UAC refusé par l'utilisateur** (traité
  explicitement : `if(-1223===n)i.logger.info(l,"User cancelled UAC"),N(t);`).
- `devicespace.exe` prod = `resolve(__dirname,"../../daemon/devicespace.exe")` =
  **`<install>/daemon/devicespace.exe`**.
- repli si UAC refusé (`N(t)`) : `g(exe, [], {windowsHide:!0,detached:!1,stdio:"ignore"})`.

```js
function g(e,t=[],n={}){if(E.existsSync(e)){n.cwd||(n.cwd=o.a.dirname(e));let a=Object(s.spawn)(e,t,n);return a&&a.pid||(i.logger.error(l,"spawn failed cprocess:"+a),a=Object(s.execFile)(e,t,n),a&&a.pid||i.logger.error(l,"execFile failed cproce
```

(`background.js@695650`) — **contrat** : `cwd = dirname(exe)`,
`windowsHide:true, detached:false, stdio:"ignore"` (constante `S` du module),
aucun `env` explicite.

Service de contrôle à distance (même module) :

```js
await C("OplusRemoteService Dev") ? (n = await _.default.ShellExecuteEx(t, o.a.dirname(t), "/stopRcDevAndRepair", "runas", !1)) : (n = await _.default.ShellExecuteEx(t, o.a.dirname(t), "/repairRcService", "runas", !1))
```

`oplus_remote_service.exe` : jamais spawné directement → `sc.exe`
(`create|start "OplusRemoteService"`, `binPath="<install>/daemon/oplus_remote_service.exe"`)
et `taskkill.exe /f /IM "oplus_remote_service.exe"`.
`oplus_remote_ui.exe` (`background.js@694477`) : `g("<install>/daemon/oplus_remote_ui.exe", [], S)`.

Compteur anti-UAC : `TMIN`/`T` bloque après le 2ᵉ échec (`c>1 && (T=!0)`),
remis à zéro par `f()`.

### 1.6 `node.exe` du generic-agent (module **916**) — seul spawn avec `env`

```js
j=Object(E.spawn)(A.exe,[S,"--ws"],{cwd:r,env:W,stdio:["ignore",N,h,U?"pipe":"ignore"],windowsHide:!0})
```

(`background.js@3060557`)

| Élément | Valeur |
|---|---|
| `A.exe` | `process.env.GA_NODE_EXE` si défini, sinon `<install>/daemon/generic-agent/node-runtime/bin/node.exe`, sinon PATH (`node -v` ≥ 20), sinon en dev `process.execPath` avec `ELECTRON_RUN_AS_NODE=1` |
| `S` (argv[0]) | `path.join(gaRoot,"dist","cli.js")` (`background.js@3053797`) |
| argv[1] | `"--ws"` |
| `cwd` (`r`) | `gaRoot` = `<userData>/generic-agent/<ssoId>_<…>` (compte actif) |
| `env` | `{...process.env}` + `GA_ROOT`, `GA_CONFIG_PATH`, `GA_NODE_EXE?`, `GA_TOKENIZER_DIR?`, `GA_SECRETS_FD:"3"`, `GA_USER_DATA_DIR`, `GA_WRITABLE_ROOT`, `GA_MEMORY_DIR`, `GA_MEMORY_ROOTS`, `GA_SKILLS_ROOT`, `GA_OASSIST_SKILLS_ROOT`, `GA_WS_HOST`, `GA_WS_PORT`, `GA_WS_CONNECT`, `GA_WS_EMBED_SCHEDULER:"1"`, `GA_SCHEDULER_SCRIPT`, `GA_WS_LAN_PERMISSIVE_AUTH?`, `GA_WS_INSECURE?`, `GA_FILE_STORE_PATH?`, `GA_FILE_STORE_PATH_FILE`, `ELECTRON_RUN_AS_NODE` (si `electronAsNode`) |
| stdio | `["ignore", <log>, <errlog>, "pipe"]` — le **fd 3** reçoit une ligne JSON `{"version":3,wsToken,accountToken,ssoId,sessionCredentials}` puis est refermé |
| divers | `GA_WS_TOKEN` est explicitement **supprimé** de l'env (`delete W.GA_WS_TOKEN`), le secret passe par fd 3 |

---

## 2. (b) Canaux IPC locaux entre le main process et les binaires

**Il n'y a aucun TCP localhost dans le chemin natif.** Tout passe par deux
familles de **named pipes** Windows (sockets Unix `/tmp/oplus-*` sur macOS), plus
un WebSocket loopback pour le seul generic-agent.

### 2.1 Pipes requête/réponse : HTTP sur named pipe

`official/main/modules/0005.js` (`AppInfo`) :

```js
getDspUrl(){return s.a.isMac()?"/tmp/oplus-dsp-ipc":s.a.isWin()?String.raw`\\.\pipe\dspipc`:void 0}getRcUrl(){return s.a.isMac()?"/tmp/dsprc-ipc":s.a.isWin()?String.raw`\\.\pipe\dsprcipc`:void 0}getCastUrl(){return s.a.isMac()?"/tmp/oplus-cast-ipc":s.a.isWin()?String.raw`\\.\pipe\castipc`:void 0}getRcUiUrl(){return s.a.isMac()?"":s.a.isWin()?String.raw`\\.\pipe\dsprcuiipc`:void 0}getEXUrl(){return s.a.isMac()?"/tmp/oplus-ex-ipc":s.a.isWin()?String.raw`\\.\pipe\exipc`:void 0}
```

(`background.js@60479` à `@60729`)

| Pipe | Constante | Binaire derrière | Usage |
|---|---|---|---|
| `\\.\pipe\dspipc` | `getDspUrl()` | `daemon/devicespace.exe` (DSP) + `datatrans.dll` | databus (pub/sub), cycle de vie des enfants, `/init`, stats, get_local_device |
| `\\.\pipe\castipc` | `getCastUrl()` | `app_process/phoneCast.exe` | `/start_mirror`, `/stop_mirror`, qualité, thème, raccourcis |
| `\\.\pipe\exipc` | `getEXUrl()` | service « EX » (screen sharing / écran étendu) | `/start_screen_sharing`, HDR, cross-edge |
| `\\.\pipe\dsprcipc` | `getRcUrl()` | `daemon/oplus_remote_service.exe` | remote control : `/init`, `/lock_screen`, `/unlock_screen`, presse-papier, sessions |
| `\\.\pipe\dsprcuiipc` | `getRcUiUrl()` | `daemon/oplus_remote_ui.exe` | `/set_privacy_screen_user` |
| `\\.\pipe\devicespace_sdk_ipc` / `…_event` | module 32 (`background.js@232307`) | SDK externe | **définis mais jamais utilisés** par le bundle |

Le client est `http.request({socketPath})` — module **11** :

```js
const E={socketPath:e,path:Object.keys(r).length>0?`${a}?${new URLSearchParams(r).toString()}`:a,method:t.toUpperCase()},l=s?"string"==typeof s?s:JSON.stringify(s):null;l&&(E.headers={"Content-Type":"application/json","Content-Length":Buffer.byteLength(l)});
```

(`background.js@71757`) + `e.setTimeout(_,…,"Request timed out")`, retry
exponentiel `c*Math.pow(2,l-e-1)`, `ENOENT` non réessayé, et **masquage des
identifiants** : `if("string"==typeof e&&e.startsWith("/unlock_screen"))e.replace(/params=[^&]*/g,"params=[REDACTED]")` (`background.js@72690`).

**Encodage des paramètres** (deux variantes, non interchangeables) :

1. `scope=1|2|9|10` → `params=` + **base64 de `JSON.stringify(obj)`** :
   `"/create_publisher?scope=1&params="+btoa(JSON.stringify(t))` ;
   cas particulier `/start_mirror` : `btoa(unescape(encodeURIComponent(JSON.stringify(h))))`
   (UTF-8 safe) **et** l'URL se termine littéralement par `}}` :
   `` `/start_mirror?scope=1&params=${btoa(unescape(encodeURIComponent(JSON.stringify(h))))}}` ``
   (`background.js@681646`).
2. `scope=5` (remote control) → base64 de `encodeURIComponent(JSON)` :
   `"/rc_and_rf_event?scope=5&params="+btoa(encodeURIComponent(o))`.

Réponse : JSON `{status, data, msg}` ; `status` 200 attendu (comparé en nombre
**et** en chaîne selon les sites), sinon retry/erreur. Pour `/start_child_process`,
`data` = **pid** (nombre).

### 2.2 Endpoints exposés sur ces pipes (relevé exhaustif)

60 endpoints littéraux distincts (nom + `scope`), + `/start_mirror` (template) +
2 endpoints dynamiques (`/${nom}?scope=5` : `unlock_screen`, `query_lock_status` ;
`/${nom}?scope=1` sur `exipc`).

| Pipe | Endpoints |
|---|---|
| `castipc` | `/start_mirror`, `/stop_mirror`, `/stop_all_cast`, `/change_image_quality`, `/change_audio_output`, `/change_set_short_cut_key`, `/change_theme`, `/change_hardware_acceleration`, `/start_gamecast_setting` |
| `dspipc` | `/init`, `/ping`, `/get_remote_device`, `/get_local_device` (scope=2), `/register_app`, `/create_publisher`, `/create_subscribe`, `/publish_message` (GET+POST), `/publish_message_to_device` (GET+POST), `/cancel_all_connection`, `/reject_connection`, `/set_websocket_status`, `/update_device_status`, `/get_feature_enable`, `/start_child_process`, `/kill_child_process`, `/notify_process_restart`, `/ui_process_exit`, `/set_log_mode`, `/set_file_path`, `/auto_upload_log_feedback`, `/statistics_setting`, `/statistics_record`, `/file_transfer_status`, `/get_channel_local_ip_with_device_id`, `/cleanup_committed_backup`, `/prepare_app_update`, `/commit_app_update` |
| `exipc` | `/start_screen_sharing`, `/stop_screen_sharing`, `/change_screen_location`, `/sync_cast_state`, `/get_hdr_state`, `/change_hdr_state`, `/change_keymouse_cross_connect_switch`, `/change_extend_screen_settings`, `/change_mirror_screen_settings` |
| `dsprcipc` | `/init`, `/lock_screen`, `/unlock_screen`(dyn.), `/query_lock_status`(dyn.), `/rc_and_rf_event`, `/data_trans_session`, `/update_history_device_name`, `/restart_session_opt`, `/clear_state`, `/silent_clear_state`, `/get_screen_capture_permission`, `/apply_auxiliary_permission`, `/get_auxiliary_permission`, `/get_remote_control_active_state`, `/accept_oppo_addr_session`, `/set_audio`, `/set_audio_by_type`, `/set_privacy_screen`, `/set_file_path` |
| `dsprcuiipc` | `/set_privacy_screen_user` |

Schémas de messages (verbatim, offsets) :

```
/init (dsp)        {user_path:<home>}                          @905152
/create_publisher  {app_id, topic_name, topic_tag:0}            @441911   topic_name = "Oplus_MacConnect"
/create_subscribe  {app_id, topic_name, topic_tag:0}            (souscripteur = …_Publisher)
/publish_message   {app_id, topic_tag:0, topic_name, msg}       @445xxx   msg = JSON.stringify({key,value})
/publish_message_to_device  {app_id,topic_tag:0,topic_name,msg,device_ids:[…]}
/start_child_process {name, path, args:[…], require_elevation:Boolean}   @1076800
/kill_child_process  {pid}
/start_mirror      voir §4.3 (≈ 24 clés)
/stop_mirror       {component_name, device_id?}
/change_image_quality  {image_quality}                          @670494
/change_audio_output   {audio_output_source}
/change_theme          {theme:"LIGHT"|"DARK"}
/change_hardware_acceleration {isFirstLaunch, switch}           @683250
/change_set_short_cut_key  {<action>:<"Alt+…">, …}
/lock_screen           (aucun paramètre)
/unlock_screen         {username, password}   (timeout 50 000 ms, @783833)
/update_device_status  {…}
/rc_and_rf_event       {…}  (base64(encodeURIComponent(json)))
```

`/start_child_process` — corps exact (`background.js@1076800`) :

```js
const{pid:n}=await async function({name:e,path:t,args:n=[],requireElevation:a=!1}){const r={name:e,path:t,args:n,require_elevation:Boolean(a)};try{const e=await Object(s.a)(i.default.getDspUrl(),"GET","/start_child_process?scope=9&params="+c(r),{},1e4);
```

où `c(obj)` = `base64(JSON.stringify(obj))` via un pool de buffers
(`getGlobalBufferPool({securityLevel:"low"})`).

### 2.3 Pipes événement : serveur créé par `neon-bridge`, client JS

Les événements ne passent **pas** par les pipes requête/réponse : le module
natif `neon-bridge/index.node` ouvre ses propres pipes serveur et le JS s'y
abonne. Preuve dans le binaire natif
(`/home/user/oplus-wine/resources/neon-bridge/index.node`, PE32+ x86-64,
Rust, 8 027 160 o) :

```
\\.\pipe\dspevent        \\.\pipe\castevent      \\.\pipe\dsprcevent
\\.\pipe\dsprcuievent    \\.\pipe\exevent        \\.\pipe\exeventx
platform\src\windows\ipc_pipes_event.rs
platform\src\windows\ipc_pipes_event_subscribe.rs
```

Le JS ne connaît que des **identifiants d'événement** passés à
`neon-bridge.subscribe*` :

| Appel JS | id | Pipe (côté natif) | Où |
|---|---|---|---|
| `subscribe("child_process_callback", cb)` | `child_process_callback` | `dspevent` | `background.js@1079597` |
| `subscribe(BRIDGE_EVENT.DATABUS_CALLBACK)` | `databus_callback` | `dspevent` | module 8 `BRIDGE_EVENT` |
| `subscribe("account_status"|"bind_service"|"ptc_exit"|"onNetworkChange"|"onAgentFound"|"onAgentLost"|"onPeerDeviceInfoChanged"|"onLogBroadcast")` | idem | `dspevent` | modules 40/56/92/109/207 |
| `subscribeCast("cast_callback", cb)` | `cast_callback` | **`castevent`** | `background.js@674355` |
| `subscribeEx("ex_callback", cb)` | `ex_callback` | `exevent` | module 134 |
| `subscribeRc("remote_control_callback"|"remote_control_and_remote_file_callback"|"data_transfer_callback"|"file_transfer_callback"|"file_task_transfer_callback"|"record_screen_permission_callback"|"auxiliary_permission_callback"|"restart_session_call"|"rc_dir_updated"|"privacy_screen_callback"|"bind_service")` | idem | `dsprcevent` | modules 56/102/515 |
| `subscribeRcUi("privacy_screen_callback")` | idem | `dsprcuievent` | module 102 |

Format des messages d'événement (côté Rust `ipc_pipes_event_subscribe.rs`) :
chaîne JSON, `{event:<nom>, msg:<JSON **en chaîne**>}` — le JS fait
systématiquement `const _ = JSON.parse(s)` puis `JSON.parse(_.msg)` (double
encodage). Pour `child_process_callback` : `{event:"OnChildProcessExit",
data:{status,pid}}` (`background.js@1079597`).

Événements `cast_callback` reconnus (switch verbatim, `background.js@674400`) :

```
cast_service_unable, cast_service_enable, onImageQualityChanged,
onAudioOutputChanged, onShowFrontWindows, onCastSuccess,
onMirageNotInWhiteList, onWindowDestory, onCastFailed, onCastEnd,
firstUnlockToast, onAutoGameCasted, onHelpCallback
```

### 2.4 Autres transports locaux (hors binaires de cast)

| Transport | Détail | Verdict |
|---|---|---|
| WebSocket loopback `127.0.0.1:48765` (défaut) | generic-agent : `gaWSPort` = `process.env.GA_WS_PORT` ou config ou **48765** (`background.js@3033399`), `GA_WS_HOST` = `0.0.0.0` si `wsConnect==="lan"` sinon `127.0.0.1`. Le main **ne se connecte pas** : il renvoie `{wsHost,wsConnect,wsPort,wsToken,insecure,clientHtmlPath}` et le renderer ouvre le WS. Token = 32 octets `base64url`, ou `GA_WS_INSECURE=1` | **seul TCP local** |
| HTTP `127.0.0.1:45213` | serveur **express** du Windows File Provider (`/file_provider`, `/post_file_provider`), `background.js@615421` | win32-only |
| HTTP `127.0.0.1:49889` | serveur macOS FinderSync | macOS-only |
| shared memory | aucun (pas de `mmap`, pas de `SharedArrayBuffer`) | — |
| fichiers | electron-store `config.json` dans `app.getPath("userData")`, partagé main ↔ renderer (ex. `castScreenSettingMap`) | **oui** |
| databus (pub/sub) | implémenté dans `devicespace.exe`/`datatrans.dll`, exposé par `dspipc` : `create_publisher`/`create_subscribe` + `publish_message` | via pipe |

---

## 3. (c) Canaux `ipcMain` / `ipcRenderer`

Outil : `tools/extract_ipc.py` (**retiré du dépôt le 19/12** ; résolution des alias et des enums). Sortie
complète : **`official/main/ipc-channels.tsv`** — 373 canaux uniques :

```
198  bus.on (renderer->main)
140  bus.emit (main->renderer)
 12  ipcMain.on
 12  ipcMain.handle
  9  webContents.send
  2  ipcRenderer.send
```

### 3.1 Le bus multiplexé (99 % du trafic)

Module **1** (`background.js@2205`), un seul `ipcMain.on` :

```js
registerEventFromRenderCallback(){a.ipcMain.on(i.IpcSystemType.MAIN_EVENT,(e,{name:t,data:n,broadcast:a=!1,sync:i=!1,callbackId:r})=>{…}
```

| Canal | Sens | Payload | Rôle |
|---|---|---|---|
| `ipc_main_event` | renderer → main | `{name, data, broadcast, sync, callbackId}` | **unique** entrée ; `name` est l'un des 198 canaux `bus.on`. `sync:true` ⇒ `event.returnValue` ; `callbackId` ⇒ réponse via `ipc_renderer_event` avec `code` ∈ {`code_success`,`code_error`,`code_complete`} |
| `ipc_renderer_event` | main → renderer | `{event, data}` ou `{callbackId, code, data}` | diffusion (`clientMap` par `deviceId` de webContents) |
| `ipc_event_init` | renderer → main | `{sender,data}` | enregistrement du webContents dans une partition (1 seule : `"client"`) puis exécution de `<name>_init` |
| `ipc_event_destory` | renderer → main | `{sender,data}` | désenregistrement |

Correspondance côté renderer (`official/src-recovered/.../common/ipcmanager/IpcChannel.js`
lignes 1-20) : `IpcSystemType = {MAIN_EVENT:'ipc_main_event', RENDERER_EVENT:'ipc_renderer_event', EVENT_INIT:'ipc_event_init', EVENT_DESTORY:'ipc_event_destory'}`.
Le renderer `emit(nom, data)` ⇒ `ipcMain` reçoit `{name:nom,data}` ⇒ handler
`a.a.on(nom, …)`.

### 3.2 Canaux `ipcMain` directs (24)

| Type | Canal | Module | Rôle |
|---|---|---|---|
| on | `ipc_main_event` | 1 | bus (cf. 3.1) |
| on | `render_log_print` | 232 | `{type,tag,message}` → `global.logger[type](tag,message)` |
| on | `render_log_set_level` | 232 | niveau de log global |
| on | `toast-update` | 231 | hauteur des toasts dans la mini-fenêtre |
| on | `globalPopup-close` | 390 | ferme la popup globale |
| on | `public_main_window_ready` | 40 | la fenêtre principale est prête |
| on | `RENDER_CHANGE_LANGUAGE` | 207 | changement de langue demandé par le renderer |
| on | `RENDER_CHANGE_THEME` | 231 | changement de thème (`PublicEventType.PUBLIC_RENDER_CHANGE_THEME` = `"RENDER_CHANGE_THEME"`) |
| on | `settings_get_is_win_arm` | 207 | architecture ARM64 de Windows |
| on | `xiaobu_get_store` / `xiaobu_set_store` / `xiaobu_close_window` | 207 | page « Xiaobu » |
| handle | `get-latest-pids` | 40 | table PID (process principal, webContents, OS pid, route) |
| handle | `read-image` | 166 | lit un fichier image → base64 (aperçu) |
| handle | `get_qr_url` | 92 | URL du QR de connexion |
| handle | `get_current_connected_device_info_list` | 92 | liste des appareils connectés |
| handle | `settings_get_battery_info` | 207 | batterie |
| handle | `settings_get_host_name` | 207 | nom d'hôte |
| handle | `settings_get_pc_connect_running` | 207 | « PC Connect.exe » présent ? |
| handle | `xiaobu_get_sidebar_width` | 207 | largeur sidebar |
| handle | `get-cursor-position`, `get-floating-ball-window-bounds`, `get-floating-ball-screen-info`, `get-mouse-position-relative-to-floating-ball` | 256 | géométrie de la boule flottante (`screen.getCursorScreenPoint`, `getAllDisplays`) |

### 3.3 Canaux « fenêtre » legacy (`IpcService.registerIpcMainOn`)

Constante verbatim (`background.js@577979`) :

```js
{IpcChannelType:{CHANNLE_MAIN_LOGIN:"main_login",CHANNEL_RENDER_WELCOME:"render_welcome",CHANNEL_RENDER_HOME:"render_welcome",CHANNEL_MINI_WINDOW:"mini_window",CHANNLE_FILE:"file_operation",CHANNEL_PICTURE_PREVIEW_WINDOW:"picture_preview_window",CHANNEL_DRAG_DROP_CLIPBOARD:"drag_drop_clipboard",CHANNEL_PERMISSION_GUIDANCE_WINDOW:"permission_guidance_window"}
```

`registerIpcMainOn(canal, cb)` fait `ipcMain.on(canal, (e,msg) => cb(e, new MessageBody(msg)))`
avec `new MessageBody({cmdType,cmdBody,cmdValue,cmdReason})` (`background.js@1208425`).
Canaux effectivement enregistrés :

| Canal | Module | Rôle |
|---|---|---|
| `picture_preview_window` | 166 | aperçu image (fermeture, resize, liste) |
| `mini_window` | 40 | mini-fenêtre connectée (état, actions) |
| `RECENT_FILE_RETURNSGET` | 231 | fichiers récents |
| `drag_drop_clipboard` | 65/233 | presse-papier / glisser-déposer |

### 3.4 Canaux main → renderer hors bus

`webContents.send` littéraux (9) : `GLOBAL_LANGUAGE_CHANGE`,
`GLOBAL_LANGUAGE_CHANGE2`, `data-from-main`, `globalPopup-data`,
`sent-filelist`, `snap-animation-completed`, `updata-delete-filelist`,
`window-blur-close-menu`, `window-scaleFactor-changed`.

`ipcRenderer` côté main (2, utilisés par le logger du renderer) :
`render_log_print`, `render_log_set_level` (`background.js@1049024`).

### 3.5 Nature des 338 canaux du bus

Ils sont nommés par les enums du module **2** (`IpcSystemType`,
`processEventType`, `PhoneDataEventType`, `ConnectionEventType`,
`screenShareEventType`, `FmTransferEvents`, `MiniWindowEventType`,
`RemoteControlSettingsEventType`, `SDKDeviceEventType`, …). Liste exhaustive
résolue : `official/main/ipc-channels.tsv` (colonnes
`sens / canal / expression / module / offset`), table enum complète :
`official/main/enums.tsv`. Extraits critiques pour le natif :

| Canal | Sens | Module | Rôle natif |
|---|---|---|---|
| `process_cast_start` | R→M | 68 | déclenche le miroir (cf. §4) |
| `change_image_quality` | R→M | 68 | `/change_image_quality` sur `castipc` |
| `change_welt_auto_hide`, `change_show_front_windows` | R→M | 68 | persistance + `start_mirror` suivant |
| `onDisconnected_close_cast_process` | R→M | 68 | `/stop_all_cast` |
| `CHANGE_PHONE_VIEW_VOICE` | R→M | 68 | `/change_audio_output` |
| `CHANGE_PHONE_LOCK` | R→M | 68 | databus `Synergy_CastUnlock_Mode` |
| `CHANGE_SHORTCUTKEY_SETTING` → `CHANGE_SHORTCUTKEY_SUCCESS` | R→M → M→R | 68 | `/change_set_short_cut_key` |
| `CHANGE_HARDWARE_ACCELERATION` / `hardwareAccelerationStatusChanged` | R→M / M→R | 68 | `/change_hardware_acceleration` |
| `show_esports_setting_dialog` | R→M | 68 | `/start_gamecast_setting` |
| `screenshare_start` / `screenshare_stop` / `screenshare_cancel` / `screenshare_*` | R→M | 514 | `exipc` |
| `mini_cast_start_request` | M→R | 40 | la mini-fenêtre demande un miroir |
| `HaveCastAbility_update`, `sdk_open_screen_share_settings` | M→R | 92/40 | capacités |
| `dbs_status_is_ready`, `mainWindowSetting`, `TRANSFER_STATUS_CHANGE` | M→R | 74/179/38 | transferts |

---

## 4. (d) Chaîne complète du cast d'écran, du clic à `phoneCast.exe`

### 4.1 Renderer → main

`official/src-recovered/js/5806.648ff33d__/webpack:/OplusConnect/src/render/views/screen/components/MobileScreenMirroring.vue`
(lignes 536-568) :

```js
const {deviceName,deviceType, isSameAccount, deviceId} = resolveCastDevicePayload()
let item={
    deviceName, deviceType, ip: getDeviceIp(), isSameAccount, deviceId,
    action:action, cast_source:TAG,
    castType: castType.mirrorScreen,   // = 1
    castMode: 0,                       // = common
    mirage_from: 1,                    // 面板拉起投屏
};
ipcManager.emit(processEventType.CAST_START,item)
```

`castType` / `castMode` (constantes, `official/src-recovered/.../common/enums` +
minifié `background.js@429599`) : `{mirrorScreen:1,appScreenCast:2,esportsScreenCast:3}`
et `{common:0,esports:1}`.

Deux autres entrées :
- mini-fenêtre : `ipcManager.broadcast(MiniWindowEventType.MINI_CAST_START_REQUEST, item)`
  → main renvoie `mini_cast_start_request` (module 40, `background.js@320447`)
  au renderer principal qui réémet `CAST_START` ;
- **téléphone → PC** : databus, topic `phone_start_mirror`
  (`It.register(B.a,W.a.PHONE_START_MIRROR,…)`, `background.js@923835`) →
  `function Yt(e)` construit
  `{deviceType,ip,isSameAccount,deviceId,deviceName,castMode,castType,action:"start"}`
  (`background.js@941037`).

### 4.2 Main : handler

```js
a.a.on(i.processEventType.CAST_START,e=>{Ee(e.data)})
```

(`background.js@670132`)

`Ee` (export `a` du module 68) : `start_screen_mirroring cast_source:…` puis
`le(e, Te)` → `Ee(e.data)` → `N.start(n, deviceId)` : **`phoneCast.exe` est
lancé ici**, avant tout dialogue avec lui.

```js
async function le(e,t,n="cast"){N.start(n,e&&e.deviceId),ie=20;let r=!1;if(N.castServiceStatus)…
```

(`background.js@674380`) — `n` = `"cast"` (ou `"setting"` pour `/start_gamecast_setting`),
donc `argv = ["1","0"]`.

Puis : `I.default.subscribeCast("cast_callback", …)` (pipe `castevent`) et
attente de `cast_service_enable` ; si `cast_service_unable`, retry toutes les
500 ms (`ie=20` tentatives).

### 4.3 `/start_mirror` — paramètres exacts

```js
const M=C.abilityInfo||{},h={remote_device_type:e.deviceType,local_device_type:v,component_name:e.componentName||"",remote_device_ip:e.ip,is_same_account:e.isSameAccount,version:O.default.getAppVersion(),deviceId:e.deviceId,phone_name:e.deviceName,local_ip:t,image_quality:i,welt_auto_hide:r,show_front_windows:o,current_language:n,audio_output_source:_,main_window_bounds:I,application_name:e.application_name||"",cast_mode:k,mirage_from:e.mirage_from,shortcut_key:e.shortcutKey?ue(e.shortcutKey):ue(T),...e.notify_key&&{notify_key:e.notify_key},phone_width:M.Resolution&&M.Resolution.split("*").map(Number)[0]||0,phone_height:M.Resolution&&M.Resolution.split("*").map(Number)[1]||0,phone_model:M.PhoneModel,theme:(process.env.THEME_MODE||L.b.LIGHT)===L.b.DARK?L.b.DARK:L.b.LIGHT};
```

(`background.js@680350`)

| Clé | Valeur / origine |
|---|---|
| `remote_device_type` | `device_type` du téléphone |
| `local_device_type` | `1` sur Windows, `0` sur macOS (`let v=s.a.isMac()?0:1`) |
| `component_name`, `application_name` | app cast uniquement |
| `remote_device_ip`, `local_ip` | IP téléphone / `getLocalIp(deviceId)` (dsp `get_channel_local_ip_with_device_id`) |
| `is_same_account` | booléen |
| `version` | `"17.100.10"` |
| `image_quality` | **`"auto"` par défaut** ; `"720"`/`"1080"`/`"1440"` via l'UI (cf. 4.4) |
| `welt_auto_hide` | `true` par défaut |
| `show_front_windows` | `false` par défaut |
| `current_language` | `process.env.LOCALE` |
| `audio_output_source` | `0` = PC, `1` = téléphone |
| `main_window_bounds` | `{...win.getBounds(), x, y, is_focus}` ; **× `scaleFactor`** de l'écran principal sur Windows : `I.width=Math.round(I.width*e),I.height=Math.round(I.height*e)` (`background.js@679900`) |
| `cast_mode` | `0` commun / `1` esport (`Number(e.castMode)`) |
| `mirage_from` | `1` = panneau, `0` = notification |
| `shortcut_key` | map enrichie (`"⌘"→"Cmd"`, espaces → `+`) |
| `notify_key` | optionnel |
| `phone_width`/`phone_height` | `abilityInfo.Resolution.split("*")` |
| `phone_model` | `abilityInfo.PhoneModel` |
| `theme` | `process.env.THEME_MODE` sinon `LIGHT` |

Avant `/start_mirror`, au **premier** cast de la session, le main synchronise
l'accélération matérielle :

```js
if(N.isRunning&&!1!==m){D.set("isFirstCastAfterLaunch",!1),…await de({})}
```

`de({})` ⇒ `GET /change_hardware_acceleration?scope=1&params=btoa({isFirstLaunch,switch})`
(`background.js@683250`) ; le natif répond `{supported, switch, isFirstLaunch}`
et le main persiste `hardware_supported` / `screen_hardware_switch`.

### 4.4 Qualité : où sont les valeurs

| Paramètre | Transite en JS ? | Détail |
|---|---|---|
| `image_quality` | **oui**, seule clé de qualité | `"auto"` \| `"720"` \| `"1080"` \| `"1440"` |
| résolution (largeur/hauteur) | non (sauf `main_window_bounds`, taille de la fenêtre PC) | déduite côté natif : `phone_width/height` ne sont qu'indicatifs |
| fps, bitrate, `x264`, hardware accel (encodeur) | **non** | `bitrate` (2 hits) / `frame_rate` (0) / `fps` (0) / `x264` (0) dans tout le bundle ; seul `/change_hardware_acceleration` existe |
| `cast_scene_quality` | **non** (0 occurrence dans le main) | clé interne du natif (`NOTES.md` §6.1/6.3, `CastMessageManager`) ; le PC la reçoit, ne la fixe pas |
| `quality_tier_change`, `frameRate` | **non** | renvoyés par `phoneCast.exe` dans l'ability-sync |

Source de `image_quality` : **electron-store partagé**, pas IPC —

```js
a=(D.get("castScreenSettingMap")||{})[e.deviceId]||{},{imageQuality:i="auto",…}=a
```

(`background.js@679523`)

`D = new Store({cwd: getUserDataPath()})` côté main (`background.js@667364`) et
`const eleStore = new Store({ cwd: contentsPath })` avec
`contentsPath = appinfo.getUserDataPath()` côté renderer
(`castScreenState.js` lignes 19-20, commit `updateDeviceConfigAndSave` ligne 351)
→ même `config.json`. Le renderer n'envoie donc **que** le changement à chaud.

Valeurs UI (verbatim `SettingDialog.vue` lignes 78-86) :

```js
imageQualityOptions: computed(() => {
  const options = {
    autoQuality: { name: $t('SET_IMAGE_QUALITY_AUTO'), code: 'auto' },
    smoothQuality: { name: $t('IMAGE_QUALITY_SMOOTH'), code: '720' },
    hdQuality: { name: $t('IMAGE_QUALITY_HD'), code: '1080' },
    ultraClearQuality: { name: $t('IMAGE_QUALITY_ULTRA'), code: '1440' },
  }
  return Object.values(options)
})
```

Changement à chaud (`background.js@670494`) :

```js
const n={image_quality:e};…Object(A.a)(O.default.getCastUrl(),"GET","/change_image_quality?scope=1&params="+btoa(JSON.stringify(n)))
```

(appelé seulement si `N.isRunning`, sinon l'événement est ignoré : le prochain
`start_mirror` réappliquera la valeur lue dans le store).

Autres réglages chauds : `/change_audio_output {audio_output_source}`,
`/change_theme {theme}`, `/change_set_short_cut_key`, `/stop_mirror
{component_name,device_id}`, `/stop_all_cast ""`.

### 4.5 Retours natif → renderer

| Événement `cast_callback` | Action du main |
|---|---|
| `cast_service_enable` | `N.castServiceStatus=!0`, lance les casts en attente (`oe`/`_e`), puis `Te(e)` = `/start_mirror` |
| `cast_service_unable` | retry 20 × 500 ms puis `app_cast_fail` |
| `onImageQualityChanged` | `a.a.emit("onImageQualityChanged", _.msg)` (M→R) |
| `onAudioOutputChanged` | `a.a.emit("onAudioOutputChanged", _.msg)` |
| `onShowFrontWindows` | `a.a.emit("onShowFrontWindows", _.msg)` |
| `onCastSuccess` | `app_screen_update` + statut `castScreenStatusChanged` |
| `onCastFailed` | `app_cast_fail`, `esportsCastScreenStatusChanged=0`, databus `is_opened:false,is_failed:true` |
| `onCastEnd` | efface l'app, `castScreenStatusChanged=0`, `onAudioOutputChanged`, `Z(!0)` (arrêt différé 3 s) |
| `onMirageNotInWhiteList` / `onWindowDestory` / `firstUnlockToast` / `onAutoGameCasted` / `onHelpCallback` | notifications UI / `Synergy_CastUnlock_Mode` / `setAutoGameCast` / ouverture feedback |

Statut poussé au renderer : `castScreenStatusChanged` = `K("mirror",…)`,
`appCastScreenStatusChanged`, `esportsCastScreenStatusChanged`
(`background.js@669xxx`), plus `screenShareStatusChanged` pour
`screenshare.exe`.

### 4.6 Résumé de la chaîne

```
clic « Miroir » (MobileScreenMirroring.vue)
  → ipcRenderer.send("ipc_main_event", {name:"process_cast_start", data:{castType:1,castMode:0,mirage_from:1,ip,deviceId,deviceType,deviceName,isSameAccount,action:"start"}})
  → bus main (module 1) → handler module 68  @670132
  → Ee() → le() → N.start("cast", deviceId)
  → spawn("<install>/app_process/phoneCast.exe", ["1","0"], {detached:false, stdio:"pipe"})   @1874580
  → neon-bridge.subscribeCast("cast_callback")  →  pipe \\.\pipe\castevent
  → attend "cast_service_enable"
  → HTTP GET \\.\pipe\castipc  /start_mirror?scope=1&params=b64({…image_quality…})   @681646
  → phoneCast.exe capture l'écran, encode, pousse vers le téléphone, et renvoie
    onCastSuccess / onImageQualityChanged / onCastEnd sur castevent
  → main → bus emit castScreenStatusChanged / app_screen_update / onImageQualityChanged
```

---

## 5. (e) Dépendances win32-only à stubber sous Linux

Point central : **un seul module natif est chargé**, `neon-bridge/index.node`
(Rust/N-API, 8 Mo), via `official/main/modules/0008.js` :

```js
r=a.join(process.resourcesPath,"neon-bridge","index.node");const o=i(r);t.default=o;
```

(`background.js@62940`) — chargé **au moment de l'évaluation du module 8**, lui-même
requis par 45 modules, dont le module 40 atteint dès l'entrée
(`module 918 → n(40) → n(8)`).

Vérification directe :

```
$ node -e "require('/home/user/oplus-wine/resources/neon-bridge/index.node')"
require index.node -> ERR_DLOPEN_FAILED …: invalid ELF header
```

**API exposée et consommée en JS : 82 méthodes** (relevé automatique sur les
alias `X=n(8)`) :

```
CancelFileDragOut CreateSystemLocalDrag DeleteCurrentUserRegistAutoRun DragFileFromMobile
DragOutFileDownloadFinish EnumerateRegistrySubkeys GetSystemFileThumbnail GetSystemInfo
GetSystemPowerInfo QueryServiceStatus ReadRegistry ShellExecuteEx StartMonitorPackagesRegistry
StopMonitorPackagesRegistry WriteRegistry appNotificationMessage checkLocalNetwork
checkProcessesRunning clearAllNotification connectAgent createAgent
createIncallNotification createNotification createVerificationCodenotification
dragLocalRollback dragPeerToLocal executeWithMacAdminAuthorization find_processes_by_name
getAgentState getClipboardCopyFilePaths getDesktopWallpaper getSystemFileThumbnail
getSystemMute getSystemVolume get_volume_free_space hasUnreadNotification initclipboard
installMountedAppWithAdminAuthorization isSupportedWindows listAudioDevices
monitorAudioHardwareChanges notificationDeleteToast notificationRegisterCallback
notificationShowToast notificationSilentShowToast openAuxiliaryPermissions
openNotificationCenter openNotificationPerferences playAudioFile play_mp3 reSetAgent
registerAgentCallback registerNetworkPermissionCallback releaseRemoteFileSearchSession
removeSingleNotification removeTrayListener requestNotificationPermission
requestNotificationPermissionRealtime restoreVolumeSnapshot sendMsg setClipboardData
setFileTimestamps setPreventSleepMode setProgrammaticDragCallback setSystemMute
setSystemVolume startAllTypeDragListen startClipboardListening stopAllTypeDragListen
stopAudio stopClipboardListening storeVolumeSnapshot subscribe subscribeCast subscribeEx
subscribeRc subscribeRcUi syncSystemCertificatesForElectronHttps
triggerLocalNetworkPrivacyAlert uploadLoggerFile wakeDisplay wifiInformation
```

Table de correspondance « où c'est appelé → ce qu'un remplacement Linux doit
fournir » :

| Dépendance Windows | Où (module / offset) | Remplacement Linux minimal |
|---|---|---|
| **Named pipes + HTTP client** (`dspipc`, `castipc`, `exipc`, `dsprcipc`, `dsprcuiipc`) | module 11 (`http.request({socketPath})`) | inchangé si le binaire est réimplémenté en socket Unix : il suffit de changer `getDspUrl()/getCastUrl()/…` (module 5) en `/tmp/oplus-*-ipc` — le code macOS le fait déjà |
| **Pipes événement** (`subscribe`, `subscribeCast`, `subscribeEx`, `subscribeRc`, `subscribeRcUi`) | module 8 + 45 modules | réimplémenter un client de socket Unix ligne-JSON dans un `index.node` de remplacement (`subscribe(id, cb)`) |
| **ShellExecuteEx / UAC** (`ShellExecuteEx`) | modules 73 (`@691182`, `@691935`), 254 | `spawn` direct + `pkexec`/`sudo` optionnel ; renvoyer `-1223` pour « annulé » |
| **Service manager** (`QueryServiceStatus`, `sc.exe create/start/stop`, `taskkill`) | modules 73 (`@691026`…`@693253`), 207, 254 | systemd user unit (`systemctl --user start/status`) ou « le binaire est déjà lancé » → stub `QueryServiceStatus → {state:"running"}`, `sc.exe/taskkill` → no-op |
| **Registre** (`WriteRegistry`, `ReadRegistry`, `EnumerateRegistrySubkeys`, `StartMonitorPackagesRegistry`, `DeleteCurrentUserRegistAutoRun`) | modules 40, 55, 207 ; clés relevées : `HKCU\Software\OConnect`, `HKCU\…\CurrentVersion\Run`, `HKCU\Software\Classes\*\shell\OppoConnectShare`, `…\Directory\shell\…`, `HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Cryptography`, `HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion`, `AppModel\Repository\Packages` | fichier de config JSON par utilisateur + `.desktop` pour l'autostart + `xdg-mime` pour le menu contextuel ; `ReadRegistry("…Cryptography","MachineGuid")` → `/etc/machine-id` |
| **WMI / PowerShell** (`Get-CimInstance Win32_*`, `wmic`, `powercfg`, `Get-NetTCPConnection`) | modules 209 (`wmic cpu get name`, `wmic desktopmonitor`), 618, 916 (`@3057274`, `@1541262`), 207 | `/proc/cpuinfo`, `/sys/class/drm/*/modes`, `systeminformation` (déjà dépendant et portable), `ss -ltnp` |
| **Wifi / WLAN** (`wifiInformation`, `HasWirelessAdapter`, `checkLocalNetwork`) | `wifiInformation` → module 92 ; `checkLocalNetwork` / `registerNetworkPermissionCallback` → module 205 ; `netsh wlan show interfaces` → modules 92/618 ; `HasWirelessAdapter` = natif | `iw`/`nmcli` (le chemin Linux de `systeminformation` existe déjà), ioctl `AF_INET` |
| **Réglage audio système** (`listAudioDevices`, `playAudioFile`, `play_mp3`, `setSystemMute/Volume`, `storeVolumeSnapshot`, `monitorAudioHardwareChanges`) | module 514 | PulseAudio/PipeWire (`pactl`) ; natif Rust = `cpal`/WASAPI (IMMDevice) |
| **Notifications toast** (`createNotification`, `notificationShowToast`, `requestNotificationPermission`, `openNotificationCenter`, `notificationRegisterCallback`) | modules 48, 92, 207 | `org.freedesktop.Notifications` (D-Bus) + `libnotify` |
| **Presse-papier fichiers** (`initclipboard`, `setClipboardData`, `getClipboardCopyFilePaths`, `stopClipboardListening`) | modules 237, 140 | `wl-copy`/`xclip` + `text/uri-list` |
| **Drag & drop natif** (`startAllTypeDragListen`, `CreateSystemLocalDrag`, `DragFileFromMobile`, `setProgrammaticDragCallback`) | modules 233, 377, 378, 31 | X11 XDND / Wayland DnD ; sinon désactiver le drag sortant |
| **Thumbnails / wallpaper / disque** (`GetSystemFileThumbnail`, `getDesktopWallpaper`, `get_volume_free_space`) | modules 131, 514, 254 | `statvfs`, `gio`/`xdg-desktop-portal`, miniatures via `ffmpegthumbnailer` |
| **Job objects** (`createProcessJob`, `cleanupJobProcesses`, `isJobActive`, `addProcessToJob`, `createGaChildProcessJob`, `assignGaChildProcessToJob`, `closeGaChildProcessJob`) | module 916 (`@3059715`, `@3061002`) | cgroups v2 (`systemd-run --scope -p MemoryMax=…`) ou no-op (dégradation : pas de limite mémoire du generic-agent) |
| **`SetParent`** (rattachement de fenêtre) | natif uniquement | non porté (les fenêtres Qt de `phoneCast.exe` sont des fenêtres X11/Wayland indépendantes) |
| **Veille / écran** (`setPreventSleepMode`, `wakeDisplay`, `isScreensaverRunning`) | modules 210, 82 | `org.freedesktop.ScreenSaver` (D-Bus) / `xset s` |
| **File Provider Windows** (machine virtuelle `explorer.exe`, serveur express `45213`) | modules 254, 65, `@615421` | supprimer (mirroir `~/O+Connect` + `xdg-desktop-portal` si besoin) |
| **`koffi` + `user32.dll`** (`FindWindowExW`, `ShowWindow`, `IsWindowVisible`, `GetWindowTextLengthW` — masquage des tooltips vides) | module 231 (`background.js@1455193`) | déjà **tolérant** : `try{…load("user32.dll")…}catch(e){return N.logger.warn(w,"load user32/koffi failed: "+e),null}` → no-op sous Linux |
| **`macos-temperature-sensor`** (module requis en dur) | `require("macos-temperature-sensor")` | mac-only ; à ne pas charger (ou stub renvoyant `0`) |
| **`OplusConnectUtils.exe` / `devicespace.exe` / `oplus_remote_*.exe`** | module 73 | remplacer par le démon Linux équivalent (ou stub `start→ok`) |
| **`win32` de détection de plateforme** (`isSupportedWindows`, `isWindowsHome/Enterprise`, `GetSystemInfo`) | modules 45, 92, 34 | stub `{isWindowsHome:false}`, `GetSystemInfo` → `uname`/`/etc/os-release` |
| **UAC `installMountedAppWithAdminAuthorization`, `executeWithMacAdminAuthorization`** | module 254/208 | `pkexec` |

Sous Linux, `process.platform === "linux"` n'est **pas** géré : `isWin()`
retourne faux, `isMac()` retourne faux → `getDspUrl()` / `getCastUrl()` /
`getEXUrl()` retournent **`undefined`** (`void 0`), donc toute requête native
part avec `socketPath: undefined`. Le portage doit **ajouter** une branche
`isLinux()` (le code macOS `<-> /tmp/oplus-*-ipc` en est le modèle exact).

---

## 6. Le main process est-il instanciable sous Linux ?

**Non tel quel ; oui avec un stub de `neon-bridge`.**

Ce qui bloque au démarrage :

1. `require(<resources>/neon-bridge/index.node)` à l'évaluation du module 8
   (`background.js@62940`) → `ERR_DLOPEN_FAILED: invalid ELF header` (PE32+
   x86-64). Module 8 est requis par le module 40, lui-même chargé par le point
   d'entrée (`module 918 : const{tryHandleDmgInstallEarly:a}=n(919);a()||n(40)`).
2. Aucun autre `.node` n'est embarqué dans `app.asar` (0 fichier `*.node`), et
   les seuls `require()` externes non-bundlés sont : `koffi`,
   `macos-temperature-sensor` (lazy, protégés), plus les modules Node standards
   (`fs`, `http`, `child_process`, `original-fs`, `electron`, …).
3. `process.platform === "linux"` n'existe dans aucune branche → URLs de pipes
   `undefined` (§5).

Ce qui est **déjà portable** (aucune dépendance native) : tout le reste du main
process — bus IPC, événements, fenêtres Electron, `electron-store`, axios,
winston, `ws`, logique métier. Le client HTTP-sur-pipe (module 11) est du
`http.request({socketPath})` standard, donc **compatible socket Unix** sans
modification.

Stub minimal viable : un `index.node` N-API (ou un remplacement JS chargé à la
place) exportant les 82 méthodes, dont seules ~20 sont réellement nécessaires
pour le cast : `subscribeCast`, `subscribe`, `subscribeEx`, `subscribeRc`,
`ShellExecuteEx`, `QueryServiceStatus`, `find_processes_by_name`, `GetSystemInfo`,
`WriteRegistry`/`ReadRegistry`, `GetSystemPowerInfo`, `wifiInformation`,
`find_processes_by_name`, `uploadLoggerFile`, `isSupportedWindows`,
`get_volume_free_space`, `play_mp3`, `setPreventSleepMode`, `wakeDisplay`.

---

## 7. Incertitudes

1. **Sémantique d'`argv` de `phoneCast.exe`.** Le JS n'envoie que `["1","0"]` et
   `["1","1",<PhoneModel>]`. `NOTES.md` §6 ne documente pas la lecture de
   `argv` dans le binaire (Ghidra n'a pas décompilé la fonction d'entrée) : le
   sens exact de `argv[0]=1` et `argv[1]=1` (mode « setting ») est une
   **déduction du code JS**, pas une preuve côté binaire.
2. **Signature de `ShellExecuteEx`** (6 arguments positionnels :
   `exe, cwd, args, verb, bool, bool`) : les 5ᵉ/6ᵉ booléens sont déduits de leurs
   sites d'appel (`!1, !0` = attente) ; aucune source ne documente l'ordre.
   Idem `QueryServiceStatus` (champ `state`) et `find_processes_by_name`
   (tableau d'objets avec `pid`).
3. **Emplacement exact des sites d'appel natifs.** L'analyse de `index.node` est
   limitée aux chaînes (`ipc_pipes_event*.rs`, `NtCreateNamedPipeFile`,
   `ShellExecuteExW`, `RegOpenKeyExW`, `CreateJobObjectW`) : le format de
   tramage des messages d'événement (délimiteur, longueur) n'a pas été
   désassemblé. Le JS ne le voit pas (il reçoit une chaîne déjà décodée par le
   module natif).
4. **`pantaChannelService.exe`, `logupload.exe`, `SLDesktopAgent.exe`,
   `unlock_helper.exe`, `bin/dsp.exe`, `ChildProcess.exe`, `everything.exe`,
   `adb.exe`** : 0 (ou 1 occurrence purement diagnostique) dans le bundle. Ils
   sont lancés par des composants natifs (`devicespace.exe`, services) que
   cette analyse ne couvre pas. Non prouvé pour chacun.
5. **`\\.\pipe\devicespace_sdk_ipc` / `…_event`** : définis dans le module 32
   mais aucune utilisation dans le bundle → soit morts, soit utilisés par le SDK
   externe (non vérifiable ici).
6. **Les 338 canaux du bus** ne sont pas tous décrits fonctionnellement : la
   liste (nom résolu + module + offset) est exhaustive
   (`ipc-channels.tsv`), mais le rôle de certains canaux secondaires
   (`SDK…`, `Xiaobu…`, `Note…`) n'a pas été tracé jusqu'au handler.
7. **`cast_scene_quality` / `quality_tier_change` / `frameRate`** : absents du
   main process (0 occurrence) ; lus dans `phoneCast.exe` par `NOTES.md` §6.
   La correspondance exacte `image_quality → cast_scene_quality → resolution×fps`
   est interne au binaire : non établie ici.
8. **`/start_mirror` se termine par `}}`** dans l'URL construite
   (`background.js@681646`). Il n'est pas prouvé que le parseur HTTP du natif
   tolère ces deux caractères ; c'est reproduit tel quel dans le contrat.
9. **`wacthEvent()` vide stdout/stderr sans les lire côté log** : un binaire qui
   écrirait plus que la taille du buffer de pipe sans que Node ne draine
   (cas d'un `pause` du stream) pourrait bloquer. Non observé, mais non
   exclu.
10. **Chargement de `macos-temperature-sensor`** : le module est `require` au
    niveau module ; il n'a pas été vérifié si un chemin de code l'atteint au
    démarrage sous Linux (il est protégé par les tests `isMac()` en amont dans
    le code observable, mais le `require` lui-même n'est pas conditionnel).
