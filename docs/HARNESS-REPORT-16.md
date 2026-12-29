# HARNESS-REPORT-16 — main process O+ Connect **16.0.33** sous Linux

Portage 1:1 : le **main process officiel** (`official/asar/background.js`, 10 408 627 o,
8 628 779 caractères, 1 557 modules webpack, non modifié) est exécuté par Electron 26.6.10
sous Linux après **10 micro-patchs** sur la **copie** `harness/app/resources/app/`
(`verify.js` prouve que chaque copie patchée = officiel + patchs uniquement :
`background.js` sha256(16) `69bcbea16ec00980`, `js/chunk-common.c5d81261.js` `89c25cf7c67119f8`,
`js/index.185d3f9c.js` `4eaa590c584b7edc`, `js/851.1d268360.js` `4d48a5066c7f9bb5`).

**Résultat : les deux fenêtres s'ouvrent et chargent l'UI officielle.**
`win#1` (`index.html#/`, titre `O+ Connect`, 452×619 à la création) affiche l'écran
d'accueil *Multi-Screen Connect* ; `win#2` (`index.html#/minwindows`, titre `O+Connect`,
370×190) affiche la mini-fenêtre réelle (logo O+ Connect, barre d'icônes). Sortie propre
`code=0`, aucun `UNCAUGHT`/`REJECTION`, 0 processus Electron résiduel.

Preuves : `harness/logs/run-2.log` (81 lignes internes), `harness/logs/run-2-internal.log`,
`harness/logs/shots/win-1.png`, `harness/logs/shots/win-2.png`.

Rejouer en une commande bornée : `./harness/run.sh` (jamais de GUI non bornée).

---

## 1. Ce qui change par rapport au harnais 17.100.10 (`docs/HARNESS-REPORT.md`)

| Point | 17.100.10 | 16.0.33 |
|---|---|---|
| `background.js` | 12 455 580 o | 10 408 627 o (`main` = `background.js`) |
| chargement du natif | `require(path.join(resourcesPath,"neon-bridge","index.node"))` → interception `Module._extensions['.node']` | **`global.process.dlopen(module, path.resolve(__dirname,"index.node"))`** depuis les modules webpack **1024** (utilisé par module 8) et **1287** (module 81) → interception de **`process.dlopen`** |
| binaire natif | `resources/neon-bridge/index.node` | `official/asar/index.node` (7 016 280 o) + `network-interface.node` (aucun appelant trouvé) |
| `getEXUrl` / IPC `ex` | présent (module 5) | **absent** (plus d'EX IPC dans 16.0.33) |
| `getRcUiUrl` | patché | présent mais utilisé seulement si `win32` → laissé tel quel |
| `ListenerManager` (P03 diag) | présent | **absent** |
| `getAppExePath` | module 5, `r.a.dirname` | module 4 (`C.a`), `o.a.dirname` — même forme |
| `getDspUrl/getRcUrl/getCastUrl` | module 5 | module 4, texte identique |
| `CastManager` chemins | `app_process/phoneCast.exe` | `getProdProcessPath` win = `app_process/cast_service/phoneCast.exe` |
| binôme cast | `phoneCast.exe` = stub node | `phoneCast.exe` = **lanceur du vrai cast-service** (`src/cast-service`, `python3 -m main "$@"`) |

Installation Wine de référence sur cette machine :
`/home/user/.wine/drive_c/Program Files/O+Connect/` (`resources/app.asar.unpacked/index.node`,
`resources/assets/`, `app_process/cast_service/phoneCast.exe`).
`official/asar` est gitignoré : dans un worktree, `harness/reset.sh` crée le lien
`official/asar -> /home/user/Documents/perso/developpement/oconnect_linux/official/asar`
s'il manque (jamais commité).

---

## 2. Patchs re-dérivés pour 16.0.33 (`harness/patches/patches.js`)

| # | Fonction | Module | Motif | Effort | État |
|---|---|---|---|---|---|
| **P01** | `getAppExePath()` | 4 (`C.a`) | `if("win32"…)return t;if("darwin"…)return o.a.dirname(t)` sans branche linux → `undefined` → `path.dirname(undefined)` à l'init. Ajout `;if("linux"===process.platform)return t` | S | **résolu** |
| **P04** | `getDspUrl/getRcUrl/getCastUrl()` | 4 | seuls `\\.\pipe\*` (win) et `/tmp/oplus-*-ipc` (mac) → `undefined` sur linux → `http.request` sans `socketPath` = `localhost:80` (`ECONNREFUSED ::1:80`). Branche linux avec surcharge env `DSP_IPC_SOCKET`/`RC_IPC_SOCKET`/`CAST_IPC_SOCKET` (défauts `/tmp/oplus-*-ipc`, transport socket Unix déjà géré) | S | **résolu** |
| **P05** | `CastManager.getDevProcessPath/getProdProcessPath()` | 83 | `""` sur linux → `spawn("")` ENOENT, cast impossible. Branches linux → `harness/app/app_process/cast_service/phoneCast.exe` (lanceur `exec python3 -m main "$@"` dans `src/cast-service`) | S | **résolu** (lanceur testé : cast-service démarre, sockets `/tmp/oplus-cast-ipc` + `/tmp/oplus-cast-event` en écoute) |
| **P06** | `WsClientManager.initNetworkListener()` | 878/`WsClientManager` | `setTimeout(…,0)` avant `initLog()` : `i.logger` est `null` au boot → `TypeError: Cannot read properties of null (reading 'info')` **non capturé** (Electron afficherait sa boîte d'erreur). Garde `i.logger&&i.logger.info(…)` | S | **résolu** |
| **P07** | `handleNotificationInit()` | 878/`databusManager` | bug officiel 16.0.33 : appelle `Object(c.getLoclIp)()` alors que le module 15 n'exporte plus `getLoclIp` → `TypeError: Object(...) is not a function` (rejet non géré) dès `on_dbs_status_result`. Garde `"function"==typeof c.getLoclIp&&await Object(c.getLoclIp)()` | S | **résolu** |
| **P08** | `getDspUrl/getRcUrl/getCastUrl/getRcUiUrl()` du **renderer** | `js/chunk-common.c5d81261.js` (module 4) | copie renderer non patchée : seuls mac/win → `undefined` sur linux → toutes les RPC renderer (carte, découverte, QR, USB, permissions) partaient vers `http://127.0.0.1:80` (`ECONNREFUSED`, 6 372 erreurs `render.log` 2026-12-18). Branche linux + surcharges `DSP_IPC_SOCKET`/`RC_IPC_SOCKET`/`CAST_IPC_SOCKET`/`RCUI_IPC_SOCKET` | S | **résolu** |
| **P09** | `getWifiSSID()` du **main** | `background.js` (module 4) | `(await systeminformation.wifiConnections())[0].ssid` : sur ce Linux sans Wi-Fi gérée, `wifiConnections()` rend `[]` → `undefined.ssid` (`render.log 12:02:31 getWifiSSID error: Cannot read properties of undefined (reading 'ssid')`). Linux : liste vide tolérée → `""` (pas de repli `networksetup`, macOS seulement) | S | **résolu** (ce PC n'a pas de Wi-Fi gérée ; `currentDeviceWlan` reste vide, sans erreur) |
| **P09b** | `getWifiSSID()` du **renderer** | `js/chunk-common.c5d81261.js` (module 4) | même fonction dans le bundle renderer (`home/index.vue` appelle `Ma.A.getWifiSSID()` → cette copie) : même crash `render.log`. Même garde linux | S | **résolu** |
| **P10** | mutations Vuex `setWallpaper`/`setAppList`/`setRecentList` | `js/index.185d3f9c.js` | course officielle : `mergeData(Ke.get("deviceId"), …)` avec `deviceId` encore absent de l'electron-store du renderer (le main ne le pose qu'à `registerAgentCallback`) → enregistrement `{key: undefined}` → `DataError: Failed to execute 'put' on 'IDBObjectStore'` (rejet non géré du `throw` de `setAppList`), 1× par connexion/relance (`render.log 10:47:08`, `12:03:26`). Garde : ne pas appeler `mergeData` si `deviceId` est vide | S | **résolu** |
| **P12** | Fermeture de la mini-fenêtre classique | `background.js` | Après ouverture depuis le bureau Linux, le gestionnaire `close` écrit dans un getter sans setter, puis appelle `blur()` sur la référence annulée. Suppression de ce gestionnaire : Electron gère déjà la perte de focus. | S | **résolu** |
| **P11** | `miniwindow/index.vue` (`FM_MINI_FailureMessage`) | `js/851.1d268360.js` | le renderer lit `e.connectCallbackInfo.device_name` sans garde sur `GET_AND_UPDATE_DEVICEINFO` → `TypeError: Cannot read properties of null (reading 'device_name')` quand le tél est déconnecté. Le rejeu B14 du dsp-service fournit l'objet quand le tél est connecté ; garde `(e||{}).connectCallbackInfo||{}` en plus | S | **résolu** |

Vérification : `node harness/patches/apply.js` → 10 APPLY (idempotent : SKIP ensuite) ;
`node harness/patches/verify.js` → `REVERT … occurrences=1` par fichier (5 sur
`background.js`, 2 sur `js/chunk-common.c5d81261.js`, 1 sur `js/index.185d3f9c.js`, 1 sur
`js/851.1d268360.js`), sha256 patched/official/reverted imprimés par fichier :

| Fichier | sha256(16) officiel = réverté | sha256(16) patché |
|---|---|---|
| `background.js` | `bb14ce96a17f73da` (8 628 779 c.) | `69bcbea16ec00980` (8 629 316 c.) |
| `js/chunk-common.c5d81261.js` | `79d86d322e03308a` (4 220 823 c.) | `89c25cf7c67119f8` (4 221 229 c.) |
| `js/index.185d3f9c.js` | `451c387882534174` (652 729 c.) | `4eaa590c584b7edc` (652 744 c.) |
| `js/851.1d268360.js` | `5f2174751943a0fb` (473 341 c.) | `4d48a5066c7f9bb5` (473 337 c.) |

Tous les fichiers patchés passent `node --check`.

Notes :
- `getRcUiUrl()` (mac `""` / win `…\\.\pipe\dsprcuiipc` / linux `undefined`) n'est appelé que
  sous `E="win32"===process.platform` (`background.js:2:~997432`) → non bloquant, non patché.
- `getAccountTestEnvFlagFilePath()` renvoie `D:\oplus_test_flag.txt` sur linux mais
  `isAccountTestEnv()` est court-circuité par `isProduction()` → jamais évalué.
- `getDeviceType()` renvoie `"unknown"` sur linux (mac/windows seulement) : non bloquant.

---

## 3. Fichiers du harnais

| Chemin | Rôle |
|---|---|
| `harness/reset.sh` | **déplacé** depuis `harness/patches/reset.sh` ; chemins locaux (`official/asar`, Wine `O+Connect`), idempotent : copie l'asar, `index.node` (trace), `assets/`, réécrit `main=harness-main.js`, copie `harness-main.js`, crée `harness/app/app_process/cast_service/phoneCast.exe` (bash : verrou `flock` exclusif sur `${CAST_OWNER_LOCK:-$CAST_IPC_SOCKET.lock}` ; si le verrou est déjà tenu par le cast-service permanent, réutilise le socket IPC existant et reste en keepalive `sleep` pour l'UI ; sinon `exec python3 -m main "$@"` en journalisant stdout/stderr dans `${OC_CAST_LOG:-harness/logs/cast-service.log}`), applique + vérifie les patchs. |
| `harness/patches/patches.js` | P01, P04, P05, P06, P07, P08, P09, P09b, P10, P11, P12 (ci-dessus), 4 fichiers (`background.js`, `js/chunk-common.c5d81261.js`, `js/index.185d3f9c.js`, `js/851.1d268360.js`). |
| `harness/patches/apply.js` / `verify.js` | idempotence côte à côte ; `verify.js` vérifie **chaque** fichier patché (copie = officiel + patchs uniquement, sha256 par fichier). |
| `harness/harness-main.js` | intercepte `Module._extensions['.node']` **et** `process.dlopen` (résolution uniquement dans `harness/shims/` ; `SHIM MANQUANT` si `index.node` n'a pas de shim, proxy générique pour les `.node` inconnus) ; `HARNESS_USER_DATA` isole `userData`/`sessionData` (test sans toucher `~/.config/O+Connect`) ; spawn `phoneCast.exe` court-circuité si le socket IPC répond **ou** si le verrou `flock` est tenu (keepalive, pas de 2e instance) ; logs `[HARNESS]`, captures, auto-exit ; **cycle de vie** : tray (Ouvrir / **Mettre à jour O+ Connect** → `oconnect-update install` / Quitter), fermer → arrière-plan (`hide` officiel conservé), Quitter = `close_and_quit_program` + marqueur `OC_QUIT_MARKER`, garde boucle `before-quit`, hooks `OC_TEST_CLOSE_MS`/`OC_TEST_QUIT_MS`/`OC_TEST_UPDATE_MS` ; **cadre natif Linux** de la fenêtre principale (`frame: true`, `useContentSize`, `titleBarStyle`/`transparent`/`vibrancy` retirés) via wrapper `BrowserWindow` (`Module._load` → proxy `electron`) : boutons réduire/agrandir/fermer du WM, auxiliaires inchangées sans cadre, `OC_NATIVE_FRAME=0` désactive ; **nettoyage UI OPPO** injecté dans la fenêtre principale (compte/cloud/IA/notes/maj/feedback, route `#/login` → `#/home`, blocage réseau cloud, logs `UI cleanup …`) ; hooks `OC_TEST_UI_MS`/`OC_TEST_UI_FORCE_LOGIN` (§7). |
| `harness/lifecycle-selftest.sh` | selftest isolé du cycle de vie (5 tests, sans service ni téléphone) : fermer → arrière-plan + tray, Quitter → marqueur `OC_QUIT_MARKER`, `OC_TRAY=0`, second-instance réaffiche, cadre natif (`_MOTIF_WM_HINTS` décorations=1) ; ne tue que ses propres pids, ne lance jamais `run-lan.sh`. |
| `harness/ui-cleanup-selftest.sh` | selftest isolé du nettoyage UI + item tray mise à jour (2 tests, `config.json` minimal temp sans donnée réelle) : logs `UI cleanup`/`UI cleanup masqués=…`, contrôle DOM `UI SELFTEST` (route `#/home`, textes interdits absents, `#step1`/`.aiSearchInput`/`.xiaobuIcon` masqués, sidebar/Appareils/Connexion présents, `#/login` → `#/home`), 0 `UNCAUGHT`/`REJECTION`, `OC_UPDATE_BIN` + `OC_TEST_UPDATE_MS` → `UPDATE spawn <bin> install` et stub appelé avec `install` ; ne tue que ses propres pids, ne lance jamais `run-lan.sh`. |
| `harness/run.sh` | borné : `timeout` dur, auto-exit, `pkill` Electron avant/après **limité à ce worktree** (cmdline `$PWD/harness/app` ou cwd `$PWD`), purge des sockets **selon `DSP_IPC_SOCKET`/`DSP_EVENT_SOCKET`/`CAST_IPC_SOCKET`/`CAST_EVENT_SOCKET`** (défauts `/tmp/oplus-*`), arrêt des `python3 -m main` dont le cwd est dans **ce** worktree (`src/cast-service|src/dsp-service`), `--no-sandbox` par défaut. Un run isolé (`HARNESS_USER_DATA` + sockets + ports + `XDG_CONFIG_HOME`) ne touche pas une pile live. |
| `package.json` | `harness:rebuild` → `./harness/reset.sh`. |
| `docs/HARNESS-REPORT-16.md` | ce document. |

Non touché (T3/T2/T1/T5) : `harness/shims/neon-bridge/**`, `src/dsp-service/**`,
`src/cast-service/**` ; les stubs historiques ne sont plus référencés par `harness-main.js`
(T6) et leurs fichiers sont supprimés par T7.

---

## 4. Run de référence (reproductible)

```console
$ ./harness/reset.sh            # ~10 s
APPLY P01-getAppExePath-linux -> background.js
APPLY P04-ipc-socket-paths-linux -> background.js
APPLY P05-phonecast-service-linux -> background.js
APPLY P06-network-listener-logger-guard -> background.js
APPLY P07-notification-init-getloclip-guard -> background.js
APPLY P08-renderer-ipc-socket-paths-linux -> js/chunk-common.c5d81261.js
6 patch(es) applied, 0 skipped
REVERT … occurrences=1 (background.js ×5, js/chunk-common.c5d81261.js ×1)
background.js official sha256(16) = bb14ce96a17f73da len=8628779
OK: background.js == official + patches only
js/chunk-common.c5d81261.js official sha256(16) = 79d86d322e03308a len=4220823
OK: js/chunk-common.c5d81261.js == official + patches only
harness/app rebuilt

$ RUN_TAG=run-2 HARNESS_EXIT_MS=10000 HARNESS_TIMEOUT=45 ./harness/run.sh
EXIT=0 (124 = hard timeout, 0 = app self-exited) … leftover-electron=0
```

Extraits de `harness/logs/run-2.log` :

```
[HARNESS] resourcesPath(after) = …/harness/app/resources applied=true
[HARNESS] process.dlopen intercepted
[HARNESS] INTERCEPT process.dlopen …/harness/app/resources/app/index.node
[HARNESS]   -> shim …/harness/shims/neon-bridge/index.js
[HARNESS] official background.js require() returned
[HARNESS] DSP SERVICE MANQUANT (…/src/dsp-service/main.py)
[HARNESS] app ready, windows=0
[HARNESS] WINDOW created win#1 bounds={"x":734,"y":350,"width":452,"height":619} show=false
[HARNESS] WINDOW created win#2 bounds={"x":775,"y":565,"width":370,"height":190} show=false
[HARNESS] WINDOW did-finish-load win#1 url=file:///…/index.html#/ title=O+ Connect
[HARNESS] HTTP http.request GET … path=/logout?scope=0&params= socketPath=/tmp/oplus-dsp-ipc
[HARNESS] WINDOW did-finish-load win#2 url=file:///…/index.html#/minwindows title=O+Connect
[HARNESS] WINDOW screenshot …/win-1.png size={"width":452,"height":619}
[HARNESS] WINDOW screenshot …/win-2.png size={"width":370,"height":190}
[HARNESS] SELF-EXIT after 10000ms windows=2
[HARNESS] APP call exit(0) from … harness-main.js:268
[HARNESS] PROCESS exit code=0
```

- `index.html#/` : l'application n'est plus sur `#/home` comme en 17.100.10 mais sur l'écran
  d'accueil *Multi-Screen Connect* (tutoriel 1/3 avec *Ignorer*).
- `win#2` : la mini-fenêtre officielle (logo, maison, barre de vignettes) est rendue.
- `socketPath=/tmp/oplus-dsp-ipc` : les RPC locaux visent bien le socket Unix (P04).
- Ressources `assets/` copiées depuis Wine (icônes/fichiers), `index.node` PE conservé pour
  la trace (`HARNESS_REAL_NATIVE=1` prouve l'échec `ERR_DLOPEN_FAILED`).

---

## 4.1 Run isolé (B1/B3) sans toucher une pile live

Toutes les voies sont surchargeables par env : `DSP_IPC_SOCKET`, `DSP_EVENT_SOCKET`,
`CAST_IPC_SOCKET`, `CAST_EVENT_SOCKET`, `CAST_OWNER_LOCK`, `HARNESS_USER_DATA`,
`XDG_CONFIG_HOME`, ports `DSP_SDP_PORT`/`DSP_SCP_PORT`/`DSP_EPI_PORTS`/`SYNERGY_WSS_PORT`
(sous 32768 : la plage éphémère Linux 32768-60999 peut les voler), `CAST_SIGNALING_PORT`,
`CAST_TIMESYNC_PORT`, `CAST_PORT`, identités `CAST_IDENTITY_*`/`DSP_IDENTITY_PATH`.

```console
$ XDG_CONFIG_HOME=/tmp/oc-t26-iso/config HARNESS_USER_DATA=/tmp/oc-t26-iso/userdata \
  DSP_IPC_SOCKET=/tmp/oc-t26-iso/dsp-ipc DSP_EVENT_SOCKET=/tmp/oc-t26-iso/dsp-event \
  DSP_SDP_PORT=21050 DSP_SCP_PORT=21052 DSP_EPI_PORTS=26888,27888,28888 \
  SYNERGY_WSS_PORT=18080 CAST_SIGNALING_PORT=17236 CAST_TIMESYNC_PORT=17238 CAST_PORT=17236 \
  CAST_IDENTITY_PUBLISH=/tmp/oc-t26-iso/cast-identity.json \
  CAST_IDENTITY_KEY=/tmp/oc-t26-iso/cast-identity.pem CAST_IDENTITY_ID=/tmp/oc-t26-iso/cast-identity.id \
  DSP_IDENTITY_PATH=/tmp/oc-t26-iso/cast-identity.json \
  OCONNECT_SCP_IDENTITY_KEY=/tmp/oc-t26-iso/dsp-scp-identity.pem WFD_SINK_ENABLE=0 \
  RUN_TAG=t26-iso HARNESS_EXIT_MS=12000 HARNESS_TIMEOUT=45 ./harness/run.sh
```

Résultats observés (2026-12-18, pile live du lead laissée intacte : Electron `$PWD`-scopé,
sockets `$PWD` isolés) :
- `EXIT=0`, 0 `UNCAUGHT`/`REJECTION`, 0 Electron résiduel ;
- `render.log` : `{"socketPath":"/tmp/oc-t26-iso/dsp-ipc"}` pour `/statistics_record`,
  `/check_local_network_permission`, `/enable_senseless_discovery`, `/get_qr_info` —
  **0 `ECONNREFUSED`**, 0 `127.0.0.1:80` ;
- `dsp-service.log` : `/statistics_record -> 200` (dont 2 appels renderer déclenchés par
  clic CDP sur l'onglet Appareils), routes B2 encore `404` (§3.1 de la matrice) ;
- B3 (shim seul, ports 17336/17338) : 1er `phoneCast.exe 1 0` prend verrou+socket+port et
  journalise stdout/stderr ; 2e lancement → `propriétaire unique déjà actif … keepalive`,
  port toujours détenu par le 1er pid ; arrêt → verrou/socket/port libérés.

---

## 5. Ce qui ne marche pas encore / limites connues

| Sujet | Constat | Traitement |
|---|---|---|
| **Quitter proprement** | `app.quit()` déclenche `before-quit` (`background.js:2:379956`) : si le hash vaut `#/` il rappelle `app.quit()` en boucle ; et le `close` de `win#2` fait `j.window=null, j.window.blur()` → `TypeError: Cannot set property window … has only a getter`. Sur non-win, `close` de la fenêtre principale fait `preventDefault()+hide()` (comportement macOS). | **harnais** : fermer la fenêtre (X) = arrière-plan (hide officiel conservé, icône tray « O+ Connect » + menu **Ouvrir O+ Connect** / **Quitter O+ Connect**, clic tray = réafficher) ; **Quitter** = nettoyage officiel `close_and_quit_program` déclenché depuis le menu tray par `ipcMain.emit('ipc_main_event', …)` (le bouton Quitter de l'UI passe par le même chemin), marqueur `OC_QUIT_MARKER` (`quit pid=… code=… ISO`) écrit en sortie et lu par `run-lan.sh` qui **arrête la pile** (cast/dsp/rc/auto-accept/Electron) ; garde boucle `before-quit` (≥ 2 en 1,5 s → sortie directe + `process.exit(0)` après 1 s) ; watchdog 8 s ; `--show` réaffiche la fenêtre cachée (2e instance → `second-instance`) ; `OC_TRAY=0` désactive l'icône ; **cadre natif Linux** sur la fenêtre principale uniquement (le bundle passe `frame: false` + `titleBarStyle: hiddenInset` : le harnais force `frame: true` + `useContentSize` sur l'option marquée `--window-type=main` via un proxy `electron`/`BrowserWindow` dans `Module._load`, ce qui donne les boutons **réduire / agrandir / fermer** du WM ; X = arrière-plan comme avant, agrandir = maximise, réduire = minimise ; les fenêtres auxiliaires restent sans cadre ; `OC_NATIVE_FRAME=0` désactive) ; le `TypeError` de la mini-fenêtre au nettoyage officiel reste journalisé sans effet. Le chemin de fermeture officiel (`background.js`) n'est pas patché. Test : `bash harness/lifecycle-selftest.sh` (25 vérifications). |
| **dsp-service réel** | `src/dsp-service/main.py` est livré par T1 (branche `plasma/swarm-dsp-ipc-sw-dsp-ipc`, commit `47c3aff`) mais pas encore mergé ici. | `harness-main.js` le détecte et lance `python3 -m main` (cwd `src/dsp-service`, log `harness/logs/dsp-service.log`) ; s'il est absent : log `DSP SERVICE MANQUANT (<chemin>)` et rien n'est lancé (aucun repli). **Testé** en copiant temporairement `src/dsp-service` de T1 : `dsp-service (real, …) pid=…`, `dsp-service prêt : IPC /tmp/oplus-dsp-ipc, événements /tmp/oplus-dsp-event`, `IPC GET /logout -> 404`, fenêtres chargées, 0 `UNCAUGHT`/`REJECTION`, exit 0 (`harness/logs/run-dsp*.log`). |
| **shim neon-bridge (T3)** | `harness/shims/neon-bridge/index.js` livré ; résolution dans `harness/shims/` uniquement. | `process.dlopen`/`Module._extensions['.node']` résolvent uniquement dans `harness/shims/` : `-> shim …/harness/shims/neon-bridge/index.js` ; si `index.node` n'a pas de shim → log explicite `SHIM MANQUANT <fichier>` (proxy générique conservé pour les `.node` inconnus comme `network-interface.node`). |
| **cast / phoneCast** | `cast-service` n'est lancé par l'app qu'à `phoneStartMirror` ; pas déclenché pendant un run de boot. **Propriétaire unique** (B3) : verrou `flock` sur `${CAST_OWNER_LOCK:-$CAST_IPC_SOCKET.lock}` tenu par le propriétaire du socket/port 7236 ; le lanceur `phoneCast.exe` et `harness-main.js` réutilisent le socket existant (keepalive `sleep`, journalisé) au lieu d'ouvrir une 2e instance. `./scripts/run-lan.sh --status` affiche le pid qui tient le port et l'état du verrou. | lanceur testé isolément : `phoneCast.exe 1 0` prend verrou + socket + port, journalise stdout/stderr ; un 2e lancement reste keepalive et ne prend ni socket ni port ; arrêt → verrou/socket/port libérés. `harness-main.js` court-circuite le spawn si socket active ou verrou tenu. |
| **B1 renderer** | `js/chunk-common.c5d81261.js` patché (P08). Run isolé (`HARNESS_USER_DATA`, `XDG_CONFIG_HOME`, sockets `/tmp/oc-t26-iso/*`, ports 21050/21052/26888-28888/18080/17236) : le renderer émet `{\"socketPath\":\"/tmp/oc-t26-iso/dsp-ipc\"}` (0 `ECONNREFUSED`, 0 `127.0.0.1:80`), `/statistics_record` renderer → 200, 0 `UNCAUGHT`/`REJECTION`. Les routes renderer encore en 404 (`/check_local_network_permission`, `/enable_senseless_discovery`, `/get_qr_info`) sont les routes **B2** absentes du socle (T24). | P08 résolu ; B2 hors périmètre harnais. |
| **B07 cast-service/output** | `读取目录失败: ENOENT … /cast-service/output` au constructeur `CastManager` : bruit non bloquant (fenêtre d'erreur). | laissé tel quel (ne pas créer le dossier). |
| **Xvfb absent** | pas de `xvfb-run`/`Xvfb`, `--ozone-platform=headless` segfaultait sur 17.x. | runs bornés sur `DISPLAY=:0` (`HARNESS_EXIT_MS`, `timeout`, `--no-sandbox`). |
| **`getRcUrl`/RC/EX** | pas de service RC/EX Linux (hors périmètre) ; les appels échouent proprement (ENOENT socket). | — |

---

## 6. Prochaine action

1. Le shim `harness/shims/neon-bridge/index.js` (T3) est chargé par `process.dlopen` : rejouer
   `./harness/run.sh` et vérifier que les `subscribe*` consomment `/tmp/oplus-dsp-event` et
   `/tmp/oplus-cast-event` (plus de `SHIM MANQUANT`).
2. Quand `src/dsp-service/main.py` (T1/T2) est mergé : rejouer, vérifier `dsp-service (real …) pid=`
   (déjà validé avec `47c3aff`), puis avec le moteur `engine/` de T2 (découverte téléphone,
   `onAgentFound` → `subscribe` du shim T3).
3. Fait côté harnais (sans patcher le bundle officiel) : fermer → arrière-plan/tray, Quitter →
   nettoyage officiel `close_and_quit_program` + marqueur `OC_QUIT_MARKER` (arrêt groupé de la
   pile par `run-lan.sh`), garde boucle `before-quit`, `--show`, `OC_TRAY=0`. Rejouer
   `bash harness/lifecycle-selftest.sh` (5 tests isolés, 25 vérifications) et revalider sur la
   pile live après redémarrage `./scripts/run-lan.sh --stop && ./scripts/run-lan.sh --daemon`.
4. Optionnel : installer `Xvfb` pour des runs 100 % headless en CI.

---

## 7. Nettoyage UI OPPO + tray « Mettre à jour » + sans stubs (T6)

- **Injection renderer** dans la fenêtre principale uniquement, après `did-finish-load`,
  idempotente (`window.__ocUiCleanup`), robuste SPA (MutationObserver + réapplication
  `hashchange`/`popstate` + `setInterval` 1,2 s). CSS + balayage DOM masquent : compte OPPO
  (`.user_information`, `.usereldialog`, `.AccountInvalidDialog`, textes « Se connecter » /
  « Compte actuel » / « Se déconnecter »), recherche IA/xiaobu (`#step1`, `.aiSearchInput`,
  `.ai_tip`, `.xiaobuIcon`, `.xiaobuBoxout`, `.langdingTip`), notes/Remarques cloud
  (`[device_id]` `NOTE*`/`Remarques`/`Notes`/`Griffonnez…`, `.note-main`, route `#/note` → `#/home`),
  mise à jour cloud OPPO (`.newVersion`, `.update-popup`, `.edition`, textes « Mettre à jour » /
  « Installer la nouvelle version »), feedback/aide/télémétrie (menu `Aide…`, `.feedback`,
  `.experience`, lignes politique de confidentialité / contrat). Les réglages locaux (Général,
  Multi-Screen Connect, Contrôle à distance, chemins, son, « À propos ») et la sidebar
  (Appareils, Contrôle à distance) restent intacts ; route `#/login` redirigée vers `#/home`,
  vue login auxiliaire (`login/index.html`, `loginHome/index.html`) masquée.
- **Logs** : `UI cleanup installé win#N` puis `UI cleanup masqués=<n> compte=… ia=… notes=… maj=…
  feedback=… route_login=…` ; `UI cleanup screenshot …/win-<id>-clean.png`.
- **Réseau cloud** : les appels `http`/`https` du main vers `*.oppo.com`, `*.heytap.com`,
  `*.heytapmobi.com`, `*.allawntech.com`, `*.allawn.com`/`allawnos.com`/`allawnfs.com`,
  `*.wanyol.com`, `*.oppomobile.com`, `*.oneplus.com`, `*.realme.com` sont bloqués (réponse 403
  vide, log `NET block cloud host=…`) ; la session Electron bloque aussi ces hôtes via
  `webRequest` (`NET block cloud host=… via=webRequest`). Jamais les IP LAN/localhost/sockets Unix.
  Au boot, `pc-connect-gl.allawntech.com /v2/region` est bien bloqué sans erreur.
- **Tray** : menu `Ouvrir O+ Connect` / séparateur / **`Mettre à jour O+ Connect`** / séparateur /
  `Quitter O+ Connect` ; `runUpdate()` résout `OC_UPDATE_BIN`, `/usr/bin/oconnect-update`,
  puis `bin/oconnect-update` (installation `/opt/oconnect`) ou `scripts/oconnect-update`
  (dépôt dev), exécutable requis, et lance `spawn(bin, ['install'], {detached:true,
  stdio:'ignore'}).unref()` avec écouteur `error` (log `UPDATE spawn <bin> install`, sinon
  `UPDATE binaire absent (oconnect-update)`). Hook de test `OC_TEST_UPDATE_MS`.
- **Captures** : `SHOTS` = `OC_SHOTS_DIR` ou `shots/` à côté de `HARNESS_LOG` (écrit dans le
  dossier de logs XDG en paquet, pas sous `/opt/oconnect/harness/logs` en lecture seule).
- **Sans stubs** : `STUBS` retiré de `harness-main.js` (shims uniquement, cf. §5) ; lancement
  `dsp-service` réel uniquement, sinon `DSP SERVICE MANQUANT (...)` sans spawn.
- **Tests** : `bash harness/ui-cleanup-selftest.sh` → `SELF-CHECK UI CLEANUP OK (22 vérifications)`
  (fixture `config.json` minimale temp, `OC_TEST_UI_MS=1500 OC_TEST_UI_FORCE_LOGIN=1`,
  `OC_TEST_UPDATE_MS` + stub `oconnect-update`) ; `bash harness/lifecycle-selftest.sh` → 25/25 ;
  `node harness/patches/verify.js` OK ; boot isolé sur copie du profil live : `#/home`, sidebar
  `Appareils`/`Contrôle à distance`, réglages sans `Aide`/version-update/télémétrie, capture
  `win-1-clean.png`, 0 `UNCAUGHT`/`REJECTION`, code 0.
