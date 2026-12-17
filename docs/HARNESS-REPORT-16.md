# HARNESS-REPORT-16 — main process O+ Connect **16.0.33** sous Linux

Portage 1:1 : le **main process officiel** (`official/asar/background.js`, 10 408 627 o,
8 628 779 caractères, 1 557 modules webpack, non modifié) est exécuté par Electron 26.6.10
sous Linux après **5 micro-patchs** sur la **copie** `harness/app/resources/app/background.js`
(`verify.js` prouve que la copie = officiel + patchs uniquement, sha256(16) `bb14ce96a17f73da`).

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
| **P04** | `getDspUrl/getRcUrl/getCastUrl()` | 4 | seuls `\\.\pipe\*` (win) et `/tmp/oplus-*-ipc` (mac) → `undefined` sur linux → `http.request` sans `socketPath` = `localhost:80` (`ECONNREFUSED ::1:80`). Ajout `\|"linux"===process.platform` sur les 3 (transport socket Unix déjà géré) | S | **résolu** |
| **P05** | `CastManager.getDevProcessPath/getProdProcessPath()` | 83 | `""` sur linux → `spawn("")` ENOENT, cast impossible. Branches linux → `harness/app/app_process/cast_service/phoneCast.exe` (lanceur `exec python3 -m main "$@"` dans `src/cast-service`) | S | **résolu** (lanceur testé : cast-service démarre, sockets `/tmp/oplus-cast-ipc` + `/tmp/oplus-cast-event` en écoute) |
| **P06** | `WsClientManager.initNetworkListener()` | 878/`WsClientManager` | `setTimeout(…,0)` avant `initLog()` : `i.logger` est `null` au boot → `TypeError: Cannot read properties of null (reading 'info')` **non capturé** (Electron afficherait sa boîte d'erreur). Garde `i.logger&&i.logger.info(…)` | S | **résolu** |
| **P07** | `handleNotificationInit()` | 878/`databusManager` | bug officiel 16.0.33 : appelle `Object(c.getLoclIp)()` alors que le module 15 n'exporte plus `getLoclIp` → `TypeError: Object(...) is not a function` (rejet non géré) dès `on_dbs_status_result`. Garde `"function"==typeof c.getLoclIp&&await Object(c.getLoclIp)()` | S | **résolu** |

Vérification : `node harness/patches/apply.js` → 5 APPLY (idempotent : SKIP ensuite) ;
`node harness/patches/verify.js` → `REVERT … occurrences=1` ×5, sha256 identiques →
`OK: copy == official + patches only`.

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
| `harness/reset.sh` | **déplacé** depuis `harness/patches/reset.sh` ; chemins locaux (`official/asar`, Wine `O+Connect`), idempotent : copie l'asar, `index.node` (trace), `assets/`, réécrit `main=harness-main.js`, copie `harness-main.js`, crée `harness/app/app_process/cast_service/phoneCast.exe` (bash → `cd …/src/cast-service && exec python3 -m main "$@"`), applique + vérifie les patchs. |
| `harness/patches/patches.js` | P01, P04, P05, P06, P07 (ci-dessus). |
| `harness/patches/apply.js` / `verify.js` | inchangés (idempotence + preuve copie = officiel + patchs). |
| `harness/harness-main.js` | intercepte `Module._extensions['.node']` **et** `process.dlopen` (16.0.33 utilise `dlopen`) : `index.node` → `harness/shims/neon-bridge/index.js` si présent, sinon `harness/stubs/neon-bridge/index.js` (Proxy journalisant) ; `network-interface.node` → `harness/shims/network-interface.js` / `harness/stubs/network-interface.js` / proxy ; spawne `python3 -m main` dans `src/dsp-service` (log `harness/logs/dsp-service.log`) si `src/dsp-service/main.py` existe, sinon repli `harness/stubs/dsp-stub.js` ; trace et **tue** tous les enfants spawnés à la sortie ; logs `[HARNESS]`, captures, auto-exit. |
| `harness/run.sh` | borné : `timeout` dur, auto-exit, `pkill` Electron avant/après, purge des sockets `/tmp/oplus-{dsp,cast}-{ipc,event}`, arrêt des `python3 -m main` dont le cwd est dans **ce** worktree (`src/cast-service|src/dsp-service`), `--no-sandbox` par défaut. |
| `package.json` | `harness:rebuild` → `./harness/reset.sh`. |
| `docs/HARNESS-REPORT-16.md` | ce document. |

Non touché (T3/T2/T1/T5) : `harness/shims/neon-bridge/**`, `src/dsp-service/**`,
`src/cast-service/**`, `harness/stubs/neon-bridge/**`.

---

## 4. Run de référence (reproductible)

```console
$ ./harness/reset.sh            # ~10 s
APPLY P01-getAppExePath-linux -> background.js
APPLY P04-ipc-socket-paths-linux -> background.js
APPLY P05-phonecast-service-linux -> background.js
APPLY P06-network-listener-logger-guard -> background.js
APPLY P07-notification-init-getloclip-guard -> background.js
5 patch(es) applied, 0 skipped
REVERT … occurrences=1 (×5)
official sha256(16) = bb14ce96a17f73da len=8628779
reverted sha256(16) = bb14ce96a17f73da len=8628779
OK: copy == official + patches only
harness/app rebuilt

$ RUN_TAG=run-2 HARNESS_EXIT_MS=10000 HARNESS_TIMEOUT=45 ./harness/run.sh
EXIT=0 (124 = hard timeout, 0 = app self-exited) … leftover-electron=0
```

Extraits de `harness/logs/run-2.log` :

```
[HARNESS] resourcesPath(after) = …/harness/app/resources applied=true
[HARNESS] process.dlopen intercepted
[HARNESS] INTERCEPT process.dlopen …/harness/app/resources/app/index.node
[HARNESS]   -> shim …/harness/shims/neon-bridge/index.js        (ou stubs/neon-bridge/index.js)
[HARNESS] official background.js require() returned
[HARNESS] dsp stub (src/dsp-service/main.py absent) pid=126609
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

## 5. Ce qui ne marche pas encore / limites connues

| Sujet | Constat | Traitement |
|---|---|---|
| **Quitter proprement** | `app.quit()` déclenche `before-quit` (`background.js:2:379956`) : si le hash vaut `#/` il rappelle `app.quit()` en boucle ; et le `close` de `win#2` fait `j.window=null, j.window.blur()` → `TypeError: Cannot set property window … has only a getter`. Sur non-win, `close` de la fenêtre principale fait `preventDefault()+hide()` (comportement macOS). | **harnais** : auto-exit par `app.exit(0)` (sortie immédiate propre, enfants tués). Le chemin de fermeture officiel n'est pas patché (hors chemin de boot, ~4 ko minifiés, comportement tray à redéfinir). |
| **dsp-service réel** | `src/dsp-service/main.py` est livré par T1 (branche `plasma/swarm-dsp-ipc-sw-dsp-ipc`, commit `47c3aff`) mais pas encore mergé ici. | `harness-main.js` le détecte et lance `python3 -m main` (cwd `src/dsp-service`, log `harness/logs/dsp-service.log`) ; sinon repli `harness/stubs/dsp-stub.js`. **Testé** en copiant temporairement `src/dsp-service` de T1 : `dsp-service (real, …) pid=…`, `dsp-service prêt : IPC /tmp/oplus-dsp-ipc, événements /tmp/oplus-dsp-event`, `IPC GET /logout -> 404`, fenêtres chargées, 0 `UNCAUGHT`/`REJECTION`, exit 0 (`harness/logs/run-dsp*.log`). |
| **shim neon-bridge (T3)** | `harness/shims/neon-bridge/index.js` pas encore livré ; repli Proxy `harness/stubs/neon-bridge/index.js`. | chemin surveillé : `process.dlopen` charge le shim s'il existe (vérifié avec un shim temporaire : `-> shim …/harness/shims/neon-bridge/index.js`). |
| **cast / phoneCast** | `cast-service` n'est lancé par l'app qu'à `phoneStartMirror` ; pas déclenché pendant un run de boot. | lanceur testé isolément : `harness/app/app_process/cast_service/phoneCast.exe 1 0` → cast-service démarre (`odmf_id=…`, signalisation `0.0.0.0:7236`, sockets IPC/événements), arrêt SIGTERM propre. |
| **B07 cast-service/output** | `读取目录失败: ENOENT … /cast-service/output` au constructeur `CastManager` : bruit non bloquant (fenêtre d'erreur). | laissé tel quel (ne pas créer le dossier). |
| **Xvfb absent** | pas de `xvfb-run`/`Xvfb`, `--ozone-platform=headless` segfaultait sur 17.x. | runs bornés sur `DISPLAY=:0` (`HARNESS_EXIT_MS`, `timeout`, `--no-sandbox`). |
| **`getRcUrl`/RC/EX** | pas de service RC/EX Linux (hors périmètre) ; les appels échouent proprement (ENOENT socket). | — |

---

## 6. Prochaine action

1. Quand `harness/shims/neon-bridge/index.js` (T3) est livré : rejouer `./harness/run.sh`, vérifier
   que les `subscribe*` consomment `/tmp/oplus-dsp-event` et `/tmp/oplus-cast-event` (plus de
   `STUB access neon-bridge.subscribe`).
2. Quand `src/dsp-service/main.py` (T1/T2) est mergé : rejouer, vérifier `dsp-service (real …) pid=`
   (déjà validé avec `47c3aff`), puis avec le moteur `engine/` de T2 (découverte téléphone,
   `onAgentFound` → `subscribe` du shim T3).
3. Optionnel : patch de sortie propre (`before-quit` idempotent + `close` miniwindow) si l'on veut
   tester le chemin `app.quit()` plutôt que `app.exit(0)`.
4. Optionnel : installer `Xvfb` pour des runs 100 % headless en CI.
