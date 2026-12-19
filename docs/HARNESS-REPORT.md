# HARNESS-REPORT — main process O+ Connect 17.100.10 sous Linux

> **Note (19/12)** : rapport **historique** du 2026-12-18. Les stubs `harness/stubs/**` cités
> ci-dessous ont été **retirés du dépôt** le 19/12 : ils sont remplacés par le shim Linux réel
> `harness/shims/neon-bridge` et les services Python `src/dsp-service` / `src/cast-service`
> (voir `docs/HARNESS-REPORT-16.md`). Ces mentions sont conservées pour mémoire.

Portage 1:1 : le **main process officiel** (`official/asar/background.js`, 12 455 580 o,
non modifié) est exécuté **tel quel** par Electron 26.6.10 sous Linux, après 5 micro-patchs
byte-exacts sur la **copie** `harness/app/resources/app/background.js`.

**Résultat : la première fenêtre s'ouvre.** Ce n'est pas une fenêtre vide : le routeur
Vue démarre, `index.html#/home` est chargé, l'UI complète est rendue (sidebar *Appareils* /
*Contrôle à distance*, écran « Recherche d'appareils… », bouton *Ajouter un appareil*,
version `V 17.100.10`), et une seconde fenêtre (`miniwindow`) est créée.

Preuves : `harness/logs/shots/run-24-win1.png` (960×672), `harness/logs/shots/run-24-win2.png`
(328×190), `harness/logs/run-24-final.log` (210 lignes, dernier run), `harness/logs/run-24-final-internal.log`
(126 lignes, journal `[HARNESS]`).

Rejouer en une commande bornée : `./harness/run.sh` (jamais de processus graphique au premier plan
sans `timeout`, jamais de `&`).

---

## 1. Version d'Electron retenue : **26.6.10** (Chromium 116.0.5845.228)

Déduite des **chaînes du binaire officiel** (pas d'une supposition) :

```console
$ timeout 60 strings -a /home/user/oplus-wine/O+Connect.exe | grep -E "^Chrome/"
Chrome/116.0.5845.228
$ timeout 90 strings -a -n 8 /home/user/oplus-wine/O+Connect.exe | grep -iE "electron.*[0-9]+\.[0-9]+\.[0-9]+"
Electron v26.6.10
Chrome/116.0.5845.228 Electron/26.6.10
%s/%s Chrome/%s Electron/26.6.10
```

Corroboré par `/home/user/oplus-wine/LICENSE.electron.txt` (présent = Electron embarqué) et
`LICENSES.chromium.html` (Crédits Chromium 116). `electron.exe.config`, les DLL
(`ffmpeg.dll`, `libEGL.dll`, `libGLESv2.dll`, `vk_swiftshader.dll`) n'apportent pas de numéro de
version exploitables ; `O+Connect.exe` est la source qui tranche.

Installation locale (déjà faite, `node_modules/electron/dist/version` = `26.6.10`) :

```console
timeout 600 npm i -D electron@26.6.10
npx electron --version   # v26.6.10
```

`package.json` : `"electron": "^26.6.10"`.

---

## 2. Jusqu'où l'app démarre

Chaîne complète vérifiée sur `run-24-final` (même résultat que `run-19-fresh`, obtenu après une
reconstruction complète par `harness/patches/reset.sh` puis relance — reproductible) :

| Étape | Journal | Ligne |
|---|---|---|
| loader harness chargé | `harness-main start pid=128702 platform=linux` | 1 |
| `process.resourcesPath` réécrit | `resourcesPath(after) = .../harness/app/resources applied=true` | 5 |
| `require(*.node)` intercepté | `INTERCEPT require(*.node) .../neon-bridge/index.node` → `-> stub .../harness/stubs/neon-bridge/index.js` (stub historique, retiré du dépôt le 19/12) | 7-8 |
| main officiel évalué en entier | `official background.js require() returned` | 57 |
| stub DSP (socket Unix) lancé | `dsp stub pid=128732` | 59 |
| `app.ready` | `app ready, windows=0` | 60 |
| fenêtre principale | `WINDOW created win#1 bounds={"x":1240,"y":198,"width":960,"height":672}` | 61 |
| fenêtre mini | `WINDOW created win#2 bounds={"x":1556,"y":439,"width":328,"height":190}` | 63 |
| mini chargée | `did-finish-load win#2 url=file:///…/miniwindow/index.html#/ title=O+Connect` | 68 |
| **fenêtre principale chargée** | `did-finish-load win#1 url=file:///…/index.html#/home title=O+ Connect` | 70 |
| capture | `screenshot .../win-1.png size={"width":960,"height":672}` | 83 |
| sortie propre auto | `SELF-EXIT after 35000ms windows=2` → `PROCESS exit code=0` | 111/125 |

**Dernières lignes verbatim** de `harness/logs/run-24-final.log` :

```
[HARNESS] STUB access neon-bridge.StopMonitorPackagesRegistry
[ListenerManager] Cleaned up 36 listeners
[HARNESS] APP call exit() from     at app.<computed> [as exit] (.../harness-main.js:183:26) |     at Array.<anonymous> (.../background.js:2:422755) |     at process.processTicksAndRejections (node:internal/process/task_queues:95:5)
[HARNESS] WINDOW closed win#1
[HARNESS] PROCESS exit code=0
[HARNESS] APP event quit windows=0
```

Réseau réel atteint (donc pas de blocage réseau) : `remotedesktop-api-gl.allawntech.com`,
`pc-assistant-eu.allawnos.com`, `owork-api-cn.oppo.com`, `iucf-oppomobile-com-eu.s3.eu-west-3.amazonaws.com`.
Un token de compte en cache dans `~/.config/O+Connect` explique l'état « connecté ».

Ce qui **ne** marche pas encore (attendu) : aucun appareil n'est découvert (le bridge natif est un
stub), donc les vues *Appareils*/*Contrôle à distance* restent sur « Recherche d'appareils… ».

---

## 3. Tableau des blocages

Effort : **S** ≤ ½ j, **M** 1-3 j, **L** > 3 j. « État » = *résolu* (patch testé, run vert),
*documenté* (identifié, non corrigé, sans effet bloquant).

| # | Message verbatim (extrait) | Module webpack | Cause | Correctif testé | Effort | État |
|---|---|---|---|---|---|---|
| **B01** | `ERR_DLOPEN_FAILED \| /…/harness/app/resources/neon-bridge/index.node: en-tête ELF invalide` | **8** (loader), requis par **40** | `index.node` = PE32+ win32-x64 (8 027 160 o) chargé par `require()` au niveau module : `r=a.join(process.resourcesPath,"neon-bridge","index.node");const o=i(r)` (offset 62940) | interception de `Module._extensions['.node']` dans le loader → `harness/stubs/neon-bridge/index.js` (Proxy journalisant ; stub retiré du dépôt le 19/12, remplacé par `harness/shims/neon-bridge/index.js`). Vérifié aussi le chemin « natif réel » : `HARNESS_REAL_NATIVE=1` → `-> real native load FAILED: ERR_DLOPEN_FAILED \| … en-tête ELF invalide` | S (démarrer) / L (sémantique réelle) | **résolu** |
| **B02** | `App threw an error during load / Error: Cannot find module '/…/node_modules/electron/dist/resources/neon-bridge/index.node'` | **8** | `process.resourcesPath` pointe sur `node_modules/electron/dist/resources` (app non packagée) | `Object.defineProperty(process,'resourcesPath',{value: harness/app/resources})` avant le `require` du main officiel | S | **résolu** |
| **B03** | `TypeError [ERR_INVALID_ARG_TYPE]: The "path" argument must be of type string. Received undefined / at Object.dirname (node:path:1276:5) / at Object.<anonymous> (…background.js:2:1393158)` | **5** (`getAppExePath`) | `if("win32"…)return t;if("darwin"…)return r.a.dirname(t)` — aucune branche linux → `undefined` → `path.dirname(undefined)` à l'init | **P01** : ajout de `;if("linux"===process.platform)return t` | S | **résolu** |
| **B04** | `Reason: Error: connect ECONNREFUSED ::1:80` (client HTTP local sur `socketPath=undefined`) | **5** (`getDspUrl/getRcUrl/getCastUrl`) | les 3 URLs ne connaissent que `\\.\pipe\*` (win) et `/tmp/oplus-*-ipc` (mac) → `void 0` sur linux → `http.request` sans `socketPath` = TCP localhost:80 | **P04** : `"darwin"===process.platform\|\|"linux"===process.platform` sur les 3 getters (transport socket Unix, déjà supporté par le module 11) | S | **résolu** |
| **B05** | *aucun message* — sortie **code 0** en ~1 s, zéro fenêtre ; seul signe : `APP call exit() … background.js:2:381910`, et `~/.config/O+Connect/SingletonLock -> fedora-PurpleDeep-109748` | **40** | `if(mn&&process.once("exit",mn),$t?Boolean(mn):a.app.requestSingleInstanceLock()){…}else a.app.exit();` → le verrou mono-instance est **déjà tenu** : une instance Electron orpheline du run bloqué précédent (pid 109748) tournait encore 37 min plus tard | `harness/run.sh` : `pkill -9 -f "[n]ode_modules/electron/dist/electron"` **avant et après** chaque run. C'était **la** cause de l'échec précédent (échec silencieux, pas un crash). Corollaire : les helpers `--type=zygote/utility` d'Electron survivent à la mort du navigateur et s'accumulaient (36 processus mesurés) → le sweep de fin de run les ramène à 0 | S | **résolu** |
| **B06** | `ERROR:ozone_platform_x11.cc(241)] Missing X server or $DISPLAY` / `ERROR:env.cc(255)] The platform failed to initialize.  Exiting.` puis `exited with signal SIGSEGV` | — (Chromium) | Electron 26 exige un serveur X/Wayland ; `--ozone-platform=headless` n'est **pas** supporté par ce build (segfault) ; `xvfb-run`/`Xvfb` **absents** de la machine | runs bornés sur l'affichage existant (`DISPLAY=:0`) : `timeout 90 npx electron …` + auto-exit interne `HARNESS_EXIT_MS`. `HARNESS_HEADLESS=1` (appendSwitch) n'aide pas non plus sans X | S | **documenté** (installer `Xvfb` pour du vrai headless) |
| **B07** | `读取目录失败: Error: ENOENT: no such file or directory, scandir '/…/harness/app/cast-service/output'` | **68** (`CastManager` ctor) | `let e=path.join(__dirname,"../../cast-service/output")` lu par `getCastfileName()` au constructeur ; le dossier n'existe pas hors install Windows | rien à corriger : `catch` renvoie `""` (bruit de log). **Ne pas** créer ce dossier (service de cast construit en parallèle dans `src/cast-service/`) | S | **documenté** |
| **B08** | `[ListenerManager] Invalid parameters: { emitter: r {…}, event: undefined, handler: [Function (anonymous)], stack: … }` (×2) | **385** (`register`), sites appelants **92**, **207** | enregistrement d'un listener avec un **canal d'événement undefined** (enum `ConnectionEventType`/`UpdateEventType` non résolu sur ce chemin) ; le gestionnaire renvoie un no-op, donc **non bloquant** | **P03** (diagnostic) : ajout de `stack:new Error().stack` → site fautif identifié (`background.js:5:151501` ← module 92 ← module 207). Correctif réel = retrouver le canal attendu (M) | S (diag) / M (fond) | **documenté** |
| **B09** | `REJECTION SyntaxError: "undefined" is not valid JSON / at JSON.parse (<anonymous>) / at …background.js:2:1065880` puis `unhandledRejection Promise: [object Promise]` | **129** (`getRegionInfo`) | `JSON.parse(t.data)` sur une réponse DSP vide : le stub DSP répond `{"code":0}` sans `client_device_id`, et certains appels n'ont pas de `data` | bruit non bloquant. Correctif réel : implémenter `/get_local_device`, `/login_and_get_user_info`, `/statistics_record` dans `harness/stubs/dsp-stub.js` (stub retiré du dépôt le 19/12, remplacé par `src/dsp-service`) avec les champs attendus (le stub répond déjà `get_local_device` correctement) | S | **documenté** |
| **B10** | `SPAWN exec cmd=launchctl stop com.oplus.dsp.rc` / `launchctl unload /home/user/Library/LaunchAgents/com.oplus.dsp.rc.plist` / `killall -9 "oplus_remote_service"` | **40** (`async function Ra()`) | `if(!qt){…launchctl/killall…}` avec `qt=isWin()` : **le chemin macOS s'exécute sur linux** (au quit) | laissé tel quel : 3 exec qui échouent en ENOENT au moment de la fermeture. Correctif = `if(!qt&&!isLinux())` ou ajouter une branche linux (arrêt du service) — patch minifié de ~4 ko, risque > bénéfice | S | **documenté** |
| **B11** | `SPAWN spawn cmd=/…/app_process/screenshare.app/Contents/MacOS/screenshare argv=[null]` | **133** (`class p` screenshare launcher) | `getProdProcessPath(){return d.a.join(__dirname,"..","/app_process/screenshare.app/Contents/MacOS/screenshare")}` — **aucune garde de plateforme** : chemin macOS en dur | spawn d'un bundle macOS inexistant → ENOENT avalé par la classe de base (module 374). Le vrai `screenshare.exe` Windows passera par le pipe `castipc` ; hors périmètre (service de cast en parallèle) | M | **documenté** |
| **B12** | `getProdProcessPath()` = `""` sur linux (cast) | **68** (`CastManager`) | `…:s.a.isWin()?…:""` → `spawn("")` lève ENOENT, le cast ne démarre jamais | **P05** : branche linux → `harness/app/app_process/phoneCast.exe` = **shim shebang** (logue `argv`, `cwd`, `execArgv`, sort 0 : `harness/stubs/phoneCast.js` — stub retiré du dépôt le 19/12). Testé isolément : `argv=["1","1","X"]`, exit 0 | S | **résolu** (stub) |
| **B13** | (latent) `http://undefined:80` sur l'*ex-service* | **5** (`getEXUrl`) + **261** | `getEXUrl()` mac-only → `undefined` sur linux, utilisé par `screenshareStart`/HDR | **P06** : branche linux → `/tmp/oplus-ex-ipc` (miroir macOS) ; le service n'existe pas encore sous Linux → ENOENT explicite au lieu d'un TCP bidon | S | **résolu** (transport) |

### Journal des runs (chaque blocage = un run)

| Run | Premier symptôme observé | Traité par |
|---|---|---|
| `run-1` | `App threw an error during load / Cannot find module '…/electron/dist/resources/neon-bridge/index.node'` puis `exited with signal SIGTERM` (EXIT=124, lancement non borné) | B02, garde-fous §7 |
| `run-2` | `TypeError [ERR_INVALID_ARG_TYPE]: The "path" argument must be of type string. Received undefined / at Object.dirname (node:path:1276:5)` | B03 → **P01** |
| `run-3/4/5` | `Reason: Error: connect ECONNREFUSED ::1:80` ; `TypeError: Cannot read properties of null (reading 'error')` (stub DSP trop pauvre) | B04 → **P04** ; stub DSP enrichi |
| `run-6-cast`, `run-16-cast` | `cast test: manager=p prod=…/app_process/screenshare.app/Contents/MacOS/screenshare` → le « cast » exposé n'était pas `CastManager` mais le launcher macOS | B11 ; sonde P02 **retirée** (elle produisait `UNCAUGHT TypeError: Cannot read properties of undefined (reading 'then')`) |
| `run-7`, `run-8` | `WINDOW did-finish-load win#1 url=…index.html#/home title=O+ Connect` + captures | première fenêtre (non bornée → SIGTERM) |
| `run-9/10/11` | **EXIT=0 en 1 s, zéro fenêtre, aucun message** ; `APP call exit() … background.js:2:381910` | B05 (verrou tenu par le pid 109748 orphelin) → sweep |
| `run-12/13` | fenêtres + captures, auto-exit propre | B05 résolu |
| `run-14-nodisplay` | `ERROR:ozone_platform_x11.cc(241)] Missing X server or $DISPLAY` + `exited with signal SIGSEGV` | B06 |
| `run-15-ozone` | idem avec `--ozone-platform=headless` → SIGSEGV | B06 documenté |
| `run-17`, `run-19-fresh` | run vert ; `run-19` après reconstruction complète par `reset.sh` | reproductibilité |
| `run-18-native` | `-> real native load FAILED: ERR_DLOPEN_FAILED \| …/index.node: en-tête ELF invalide` | B01 (verbatim) |
| `run-20-final`, `run-24-final` | référence : 2 fenêtres + 2 captures, `PROCESS exit code=0`, `leftover-electron=0` | état actuel |
| `run-23` | sweep de fin : `leftover-electron=0` (36 avant) | B05 corollaire |

---

## 4. Surface `neon-bridge` réellement utilisée

**55 méthodes distinctes** touchées au démarrage (59 accès) sur les **82** exportées par
`index.node` — mesuré par le Proxy journalisant, `harness/logs/run-24-final-internal.log` :

```
checkLocalNetwork completeFilePromise copyFilesToClipboard copyFilesToCustomClipboard
copyLocalFilesToClipboard createFileProviderManager EnumerateRegistrySubkeys filedetails
fileHighlighting fileManagerAddDragListening fileManagerImageCorrectFormatter
fileManagerRemoveDragListening fileProviderAddDomain fileProviderCheckExtensionAuthorization
fileProviderManagerSignalEnumerator fileProviderManagerSignalEnumeratorForFile
fileProviderRemoveDomain fileSearch fileSearchGetThumbnails fileSearchInit fileSearchUnInit
find_processes_by_name getDesktopWallpaper getOpenAppsByPath initLog notificationDeleteToast
notificationRegisterCallback notificationShowToast openFileBySpecificApp oshareConfig
oshareGetThumbnail oshareGetThumbnailBuffer oshareInitSocket oshareRegisterReceive
oshareSetDebugLog registerAgentCallback registerNetworkPermissionCallback
requestNotificationPermission searchBigthumbnails searchFilesByName searchRecentDirectoris
searchRemoteFiles searchRemoteFolders searchRemoteRecentFiles searchThumbnails
searchWindowsDrives setPreventSleepMode showExtensionSystemSettingsPage startDrag
startDragWithCallbacks StartMonitorPackagesRegistry StopMonitorPackagesRegistry subscribe
uploadLoggerFile wifiInformation
```

Contrats de **forme** observés (ce qu'un vrai shim doit renvoyer, sinon crash) :

| Appel | Ce que le JS consomme | Stub actuel |
|---|---|---|
| `find_processes_by_name(name)` | `.length` (tableau ; puis `.forEach`/`.pid`) | Proxy → `NaN` → branche « dead instances » sautée, OK |
| `EnumerateRegistrySubkeys(...)` | `.length` | Proxy → `NaN`, OK |
| `getDesktopWallpaper()` | `.code`, `.data` | Proxy, OK |
| `subscribe/subscribeEx/subscribeRc/subscribeCast` | flux d'événements (chaîne déjà décodée) | Proxy : **aucun événement** → pas de découverte d'appareil |
| `setPreventSleepMode`, `wifiInformation`, `uploadLoggerFile`, `initLog` | fire-and-forget | Proxy, OK |

---

## 5. Un shim JS de `neon-bridge` suffit-il ?

**Oui pour démarrer et rendre l'UI (prouvé) ; non pour la fonctionnalité.**

- Le main process n'utilise le natif que par **appels de méthodes** sur l'objet exporté ; aucune
  structure binaire n'est échangée côté JS (le décodage des trames de pipe est **dans** le module
  natif). Un Proxy qui répond « objet » à tout suffit donc à l'évaluation complète du bundle
  (12,4 Mo, 1 726 modules) et à l'ouverture des fenêtres.
- Ce qui exige du **code réel** (JS ou natif), par ordre de nécessité :
  1. **Transport d'événements** : `subscribe`/`subscribeEx`/`subscribeRc` doivent livrer les
     messages du bus. Côté Linux la cible naturelle est un **socket Unix** : l'officiel macOS
     utilise déjà `/tmp/oplus-*-ipc` et le client HTTP-sur-pipe du module 11 est du
     `http.request({socketPath})` standard → **réimplémentable en JS pur** (pas besoin de N-API).
     C'est le vrai « chaînon manquant » pour la découverte d'appareils.
  2. **RPC locaux** : `dspipc`/`dsprcipc`/`castipc`/`exipc` sont des serveurs HTTP sur socket Unix
     → un serveur Node les remplace (amorcé alors par `harness/stubs/dsp-stub.js`, stub retiré du dépôt le 19/12 ; remplacé par `src/dsp-service`).
  3. **Spécifique Windows, non portable** : `find_processes_by_name`, `GetSystemInfo`,
     `ReadRegistry`/`WriteRegistry`/`EnumerateRegistrySubkeys`, `ShellExecuteEx` (UAC),
     `QueryServiceStatus`, `wifiInformation` (WLAN API), `startDrag`/`copyFilesToClipboard`
     (drag-and-drop natif OS), `fileProvider*` (File Provider macOS). Ceux-là demandent du code
     natif **ou** une voie Linux équivalente (D-Bus/portal XDG pour le presse-papier et le drag,
     `/proc` pour les processus, iwd/NetworkManager pour le Wi-Fi).
- Verdict : **shim JS = suffisant et suffisant pour aller à la première fenêtre** ; pour un portage
  fonctionnel, il faut un **daemon Rust/N-API Linux** (ou un module JS + `net`/`http` sur sockets
  Unix) exposant la même surface, en commençant par les 3 `subscribe*` et les 4 RPC locaux.

---

## 6. Fichiers créés / modifiés

Créés (tous sous `harness/` sauf mention) :

| Chemin | Rôle |
|---|---|
| `harness/harness-main.js` | **source** du loader : réécrit `process.resourcesPath`, intercepte `Module._extensions['.node']`, journalise spawn/http/net, crée les captures, auto-exit (`HARNESS_EXIT_MS`), lance le stub DSP. Copié dans la copie de travail par `reset.sh`. |
| `harness/app/` | **copie de travail** (jamais `official/`) : `resources/app/` (asar extrait), `resources/neon-bridge/index.node` (binaire Windows, conservé pour la preuve B01), `resources/assets/`, `app_process/phoneCast.exe` (shim). |
| `harness/patches/patches.js` | liste des **5 patchs** (P01, P03, P04, P05, P06 + notes), `find`/`replace` byte-exacts sur le minifié. |
| `harness/patches/apply.js` | applique idempotemment (refuse si l'occurrence ≠ 1). |
| `harness/patches/verify.js` | **preuve** : annule les 5 patchs → SHA-256 identique à `official/asar/background.js` (`13a24470d5cc003d`, 10 289 851 car.). |
| `harness/patches/reset.sh` | reconstruit `harness/app` depuis `official/asar` + `~/.local/…/oplus-wine/resources` puis ré-applique et vérifie. |
| `harness/run.sh` | lancement **borné** : `pkill` des instances orphelines avant/après, sync du loader, `timeout` (90 s), auto-exit (45 s), redirection log, résumé des events fenêtre, compteur de processus restants. |
| ~~`harness/stubs/neon-bridge/index.js`~~ | remplacement JS de `index.node` (Proxy journalisant). **Retiré du dépôt le 19/12** (remplacé par `harness/shims/neon-bridge/index.js`). |
| ~~`harness/stubs/proxy-stub.js`~~ | fabrique de Proxy + logger `[HARNESS]` partagé. **Retiré du dépôt le 19/12**. |
| ~~`harness/stubs/dsp-stub.js`~~ | serveur HTTP sur socket Unix `/tmp/oplus-dsp-ipc` (remplace `bin/dsp.exe`/pipe `dspipc`). **Retiré du dépôt le 19/12** (remplacé par `src/dsp-service`). |
| `harness/stubs/phoneCast.js` (**retiré du dépôt le 19/12**) + `harness/app/app_process/phoneCast.exe` | stub de `phoneCast.exe` : logue `argv`/`cwd` dans `harness/logs/phonecast-stub.log`, sort 0. |
| `docs/HARNESS-REPORT.md` | ce document. |

Modifiés : `package.json` (scripts `harness`, `harness:rebuild`, `harness:verify` ;
`devDependencies.electron ^26.6.10`, créé par l'étape 2) et `.gitignore` (`harness/app/`, copie
dérivée de ~180 Mo). `official/` n'est **jamais** modifié (`verify.js` le prouve).

Non touchés (travail d'un autre agent) : `src/cast-service/**`.

---

## 7. Reproduction & garde-fous anti-blocage

```console
# reconstruire la copie + patchs + vérification d'intégrité  (~40 s)
timeout 240 ./harness/patches/reset.sh

# lancer, borné de bout en bout  (auto-exit 40 s, timeout dur 90 s)
RUN_TAG=run-25 HARNESS_EXIT_MS=35000 HARNESS_TIMEOUT=70 timeout 100 ./harness/run.sh
```

Règles appliquées (cause de l'échec précédent) :

1. **`timeout` obligatoire** sur tout ce qui peut ne pas rendre la main (`npm`, `npx electron`) +
   redirection `> harness/logs/<tag>.log 2>&1` ; jamais de `&`, jamais de GUI au premier plan nu.
2. **Auto-exit interne** (`HARNESS_EXIT_MS`) : l'app se ferme elle-même (`app.quit()`, puis
   `process.exit(0)` de secours) → le shell rend la main même si `timeout` n'était pas là.
3. **`pkill` des instances orphelines avant *et* après chaque run** : sans ça, le verrou
   mono-instance (B05) fait sortir la nouvelle instance avec **code 0 et aucun message** — c'est
   exactement ce qui a produit le blocage de 30 min (une instance GUI laissée en vie, puis des
   runs « muets »). Le sweep de fin ramène les helpers zygote/utility à 0 (36 traînaient).
4. Pas de `xvfb-run` (absent) : `--ozone-platform=headless` **segfault** ici (B06) → on utilise
   l'affichage X existant, mais **toujours** borné.

Variables utiles : `HARNESS_EXIT_MS`, `HARNESS_TIMEOUT`, `HARNESS_LOG` (journal interne),
`HARNESS_HEADLESS=1`, `HARNESS_REAL_NATIVE=1` (tente le vrai `.node`), `HARNESS_NO_DSP=1`,
`RUN_TAG`.

---

## 8. Blocages restants, dans l'ordre

1. **Transport d'événements `neon-bridge.subscribe*`** (B01 côté sémantique) — sans lui : pas de
   découverte d'appareil, pas de cast. Cible : socket Unix + réimplémentation JS du framing.
   Effort **L** (c'est le gros morceau, cf. `docs/NATIFS-CONTRATS.md` §6).
2. **Services locaux** `dspipc` / `dsprcipc` / `castipc` / `exipc` (B04/B13) : serveurs HTTP sur
   socket Unix à écrire (le service de cast est en cours dans `src/cast-service/`, non touché ici).
   Effort **M** pour DSP/RC, **M** pour cast.
3. **`screenshare` launcher** (B11) : chemin macOS en dur, aucune branche linux ; le partage
   d'écran PC→téléphone n'a pas d'équivalent Linux. Effort **M**.
4. **Arrêt du service RC** (B10) : `launchctl`/`killall` macOS exécutés sous Linux au quit.
   Effort **S**, purement cosmétique.
5. **`ListenerManager` canal `undefined`** (B08) : 2 enregistrements sans effet. Effort **M**
   (retrouver le canal attendu) — aucun impact visuel constaté.
6. **`getRegionInfo` JSON vide** (B09) : dépend du vrai DSP. Effort **S** une fois le DSP écrit.
7. **`Xvfb` absent** (B06) : installer `Xvfb` pour des runs 100 % headless en CI. Effort **S**.

Le main process officiel **n'a besoin d'aucune réécriture** pour démarrer sous Linux : 5 patchs
localisés suffisent — 4 fonctionnels (**P01** `getAppExePath`, **P04** dsp/rc/cast URLs, **P06**
ex URL : « ajouter la branche linux », **P05** chemin du binaire de cast) et 1 purement
diagnostic (**P03**). Tout le reste est du **remplacement de dépendances Windows** (bridge natif,
services locaux, binaires annexes).
