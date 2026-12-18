# VALIDATION-RÉELLE — O+ Connect Linux ↔ téléphone OnePlus Android 17 (OPSynergy 17.x)

État au 2026-12-18 (master `482c7c5` + T36). Ce document est la **checklist exhaustive** de ce qui a
déjà été validé en réel sur le téléphone, de ce qui a été intégré **hors téléphone** depuis et reste à
confirmer au rebranchement, et des commandes/jalons attendus.

Aucune commande de ce document n'est lancée sans le téléphone branché (sauf `tools/real-smoke.sh
--dry-run` et les selftests, qui n'utilisent ni adb réel ni pile live).

Matériel de référence (session réelle du 2026-12-18) :

| Élément | Valeur |
|---|---|
| Téléphone | OnePlus CPH2791, Android 17, OPSynergy 17.20.11, série adb `DEMO000000000001` |
| Wi-Fi téléphone | `192.168.42.16` |
| PC Linux (Wi-Fi) | `192.168.42.71` |
| Logs pile | `/tmp/oc-lan/{dsp-service,cast-service,rc-service,harness,harness-internal,run-lan}.log` |
| Logs officiels UI 16.0.33 | `~/.config/O+Connect/devicespace/<AAAA-MM-JJ>_{main,render}.log` |
| Sockets IPC | `/tmp/oplus-dsp-ipc`, `/tmp/oplus-cast-ipc`, `/tmp/dsprc-ipc`, `/tmp/dsprcui-ipc` |
| Événements | `/tmp/oplus-dsp-event`, `/tmp/oplus-cast-event`, `/tmp/dsprc-event`, `/tmp/dsprcui-event` |

---

## 1. Commande unique (smoke réel)

```bash
# quand le téléphone est rebranché en USB (débogage USB activé) et sur le même Wi-Fi que le PC :
./tools/real-smoke.sh                 # reset.sh + run-lan --daemon + connect_pc.sh + jalons + stop
./tools/real-smoke.sh --keep          # laisse la pile en route pour explorer l'UI
./tools/real-smoke.sh --skip-reset    # patchs déjà appliqués (reset.sh sauté)
./tools/real-smoke.sh --skip-stack    # pile déjà lancée (ex. pc_stack_wifi.sh restart à la main)
./tools/real-smoke.sh --no-connect    # ne pilote pas le téléphone (déjà connecté à la main)
./tools/real-smoke.sh --dry-run       # AUCUN adb réel, AUCUNE pile : faux adb + logs synthétiques
```

`--dry-run` exécute réellement `tools/phone-usb/connect_pc.sh` sur le faux adb
(`tools/phone-usb/tests/fake_adb.sh`), évalue les 17 jalons sur des journaux synthétiques sains (tous
OK) puis vérifie qu'un `ECONNREFUSED` injecté est bien signalé `FAIL`.

Options utiles : `--pc-ip`, `--phone-ip`, `--serial`, `--log-dir`, `--ui-log-dir`, `--timeout S`
(attente des jalons, défaut 90 s), `--settle S` (re-évaluation après tout OK, défaut 3 s).

Codes de sortie : `0` tous les jalons OK ; `1` échec (jalon, pile, prérequis) ; `2` argument ;
`3` feuille « Instructions » affichée sur le téléphone (PC non découvert → relancer la découverte).

---

## 2. Déjà validé en réel (session du 2026-12-18, base `07e7b38` + patchs P01–P08)

Preuves : `docs/PAUSE-2026-12-18.md`, `docs/livrables-2026-12-18/matrice_1to1.md`,
`docs/livrables-2026-12-18/cast_e2e.md`, logs `2026-12-18_{main,render}.log` (session
10:47:03 → 11:12:38 et test 12:02–12:04).

| Bloc | Résultat réel | Preuve attendue / observée |
|---|---|---|
| Découverte LAN | OK | `SDP QUERY` du tél → `SDP ANNOUNCE envoyé` (SDP 10150/TCP+UDP, SCP 10152) |
| Connexion PTC (17.x, tél initiateur) | OK | `SCP-CONNECTED` → `SCP SYNC keyType=2` → PC répond UKEY2(1) → `SCP UKEY2 terminé` → `SYNC_SECURE` → `interact hello/accept` → sonde 10153 → `EPI-CONNECTED` → `AUTH_CONFIRM … auth EPI/ksc CONFIRMÉE` → `CAPEX` → `TL SEND HELLO` → `SESSION-CONNECTEE` |
| UI carte / Mes appareils | OK (`07e7b38` + P08) | `[CONNECTION_MAIN] callbackRes is: {"event":"onConnected",…}` ; `switchStatus callback {…"CastAbility":1000…}` ; `getHaveShowCastButton … result:true` ; `batteryInfo` ; apps, wallpaper (`[PHONE_HTTP] … 200`) ; `0 ECONNREFUSED` renderer après P08 (test 12:02) |
| Miroir tél→PC (déclenché **par le tél**) | OK | tap « Activer Screencast » → `[dsp] CAST RECV phone_start_mirror (Oplus_MacConnect) -> cast` → ODMF 7236 `AUTH SUCCESS`/`PAIRED`/`SET_PARAMETER 1272x2772@60` → `première trame décodée (1272x2772) -> onCastSuccess` → UI `setCastMirrorScreenStatus: 1` |
| Miroir PC→tél (clic « Projeter ») | **NON** — bloquant B/T32 | le tél 17.x n'ouvre pas le ws 8080 : `[wss] start_mirror non envoyé : aucun téléphone connecté sur le canal B (wss)` (voir `docs/STARTMIRROR-17.md` quand livré) |
| Stabilité session | OK | heartbeat TL 2 s, session tenue > 25 min |
| cast-service / UI | OK (avec P05/P08, flock propriétaire unique) | une seule instance cast-service, stand-in `phoneCast.exe`, et la session média continue après fermeture de la fenêtre |
| Erreurs UI mineures du run | identifiées | `getWifiSSID error` (P09/P09b), `FM_MINI_FailureMessage device_name null` (B14 + P11), `IDBObjectStore put` (P10), cf. §6 |

Non validé en réel au 2026-12-18 : audio OPUS (aucune trame décodée en réel ; validé en simulateur
`media/selftest.py` VERDICT OK), fichiers (aucun transfert réel), presse-papiers effectif,
notifications, input PC→tél, appels/SMS, déconnexion/reconnexion pilotée depuis l'UI.

---

## 3. Intégré depuis (hors téléphone) — à confirmer au rebranchement

| Bloc | Ce qui a changé | Ce que le run réel doit montrer |
|---|---|---|
| **T29 shim neon-bridge** (master `2ad64db`) | notifications natives (gdbus/notify-send, remplacement, fermeture, callbacks), presse-papiers Wayland/X11 (`wl-paste --watch`/`xclip`) + anti-écho, `getAgentState → 'connected'` + `registerAgentCallback` quand le socket dsp existe, `shutdown()` propre | `[FM_MAIN] bridge getAgentState status:connected` ; plus de `Agent disconnected, skipping queue-info` ; toast réel + action ; `[clipboard] clipboard data:` si le tél publie |
| **T33 filetransfer canal B** (master `9d36951`) | `FileTransferService` raccordé au `DspEngine` (canal B `ws` 8080), routes IPC `/file_transfer_list` (44 routes) et `/file_transfer_send`, événement `synergy_file_transfer_callback`, `filetransfer` remonté sur le flux IPC | nécessite que le tél ouvre le canal B (voir T32/T35) ; à défaut, vérifier les routes via `curl --unix-socket /tmp/oplus-dsp-ipc` |
| **T34 B14/B15** (master `482c7c5`) | B14 : rejeu `connect_callback onConnected` + `switchStatus` + `onAgentFound` à tout nouvel abonné du flux d'événements ; oubli à `onDisconnected`/`onAgentLost`. B15 : `input_service` du tél parsé (`enable_key_event`, `synergy_pc_update_cursor_position`, `synergy_pc_input_mode_stop`) → événement IPC `input_service` (aucune souris pilotée) | B14 : relancer l'UI/mini-fenêtre pendant que le tél reste connecté → `[miniwindow] 获取到了数据` avec `connectCallbackInfo` **non nul** et `isHaveCastAbility:true` / `isCastButton:true`. B15 : abonné `/tmp/oplus-dsp-event` → événements `input_service` quand le tél envoie |
| **T36 patchs P09/P09b/P10/P11** (ce lot) | P09/P09b `getWifiSSID` tolérant Linux (`[]` → `""`) ; P10 garde IndexedDB si `deviceId` absent ; P11 garde `connectCallbackInfo` miniwindow | `render.log` : **0** `getWifiSSID error`, **0** `FM_MINI_FailureMessage`, **0** `IDBObjectStore` (jalons `NO_UI_MINOR_ERRORS`) |
| **T31 rc-service** (master `8e9e91d`) | 35+1 routes RC locales, actions hôte | plus d'`ECONNREFUSED`/ENOENT sur `/tmp/dsprc-ipc` et `/tmp/dsprcui-ipc` dans `render.log` |
| **T30 fichiers** (master `a6452de`) | `FileTransferCmdBody` + `FileTransferService` (module) | couvert par T33/T35 côté transport |
| **T32 / T28** (non intégrés à la rédaction) | déclenchement miroir PC→tél 17.x ; input PC→tél KMS + `input_service` sortant | voir `docs/STARTMIRROR-17.md` / les rapports T28 ; à rejouer après intégration |

---

## 4. Checklist de validation réelle (dans l'ordre)

### 4.1 Pré-flight PC

```bash
cd /home/user/Documents/perso/developpement/oconnect_linux
./harness/reset.sh                # doit afficher 10 APPLY (ou 10 SKIP) puis verify OK sur 4 fichiers
node harness/patches/verify.js    # 4 × "OK: <fichier> == official + patches only"
./tools/real-smoke.sh --dry-run   # DRY-RUN OK (aucun adb réel)
```

Attendu : `harness/reset.sh` sans erreur, `official/asar` lié (jamais modifié), `harness/app` reconstruit.

### 4.2 Pile PC

```bash
OC_LAN_HOST_IP=192.168.42.71 OC_LAN_PHONE_IP=192.168.42.16 ./scripts/run-lan.sh --daemon
./scripts/run-lan.sh --status
```

Attendu (`--status`) :
- `dsp-service`, `rc-service`, `cast-service` vivants ; `electron` vivant ;
- ports `10150` (TCP+UDP), `10152`, `46888`, `47888`, `48888`, `7236`, `8080` en écoute ;
- cast-service : port 7236 tenu par un seul processus, verrou `flock` TENU, identité ODMF
  `{id, public_key, timestamp, auth_version}` ;
- `SDP ANNOUNCE envoyé à 192.168.42.16:10150` dans `dsp-service.log` ;
- `moteur protocole prêt` dans `dsp-service.log`.

### 4.3 Téléphone → connexion

Option A (recommandée, pilotée par le script) : `tools/real-smoke.sh` (fait 4.1 → 4.5).
Option B (à la main) : sur le téléphone
**Paramètres → Connexion d'appareils → PC → « Se connecter »** (`ComputerLinkActivity`), ou
`tools/phone-usb/connect_pc.sh` (Mes appareils → carte `DeepPurple` → `Connecter`).

### 4.4 Jalons de connexion (dsp-service.log)

| # | Jalon | Motif attendu (grep -E) |
|---|---|---|
| 1 | Découverte | `SDP QUERY` puis `SDP ANNOUNCE envoyé` |
| 2 | SCP établi | `SCP-CONNECTED` |
| 3 | Synchro SCP 17.x | `SCP SYNC keyType=2` |
| 4 | Bascule UKEY2 | `SCP UKEY2 terminé` (après `UKEY2_INIT … SERVER_INIT`) |
| 5 | Canal sécurisé | `SYNC_SECURE` |
| 6 | EPI | `EPI-CONNECTED` puis `auth EPI/ksc CONFIRM` |
| 7 | TL | `TL SEND HELLO` |
| 8 | Session | `SESSION-CONNECTEE device=… name='…'` |
| 9 | Callback socle | `connect_callback onConnected device=… addr=…` |

### 4.5 Jalons UI (logs officiels `*_main.log` / `*_render.log`)

| # | Jalon | Motif attendu |
|---|---|---|
| 10 | UI reçoit onConnected | `callbackRes is: {"event":"onConnected",…}` (main) |
| 11 | switchStatus | `switchStatus callback {… "CastAbility":1000 …}` (main) |
| 12 | Bouton cast | `getHaveShowCastButton … result:true` (main) |
| 13 | Zéro RPC refusée | `0` occurrence de `ECONNREFUSED` dans main+render depuis le lancement de la pile |
| 14 | Zéro erreur UI mineure | `0` `getWifiSSID error`, `0` `FM_MINI_FailureMessage`, `0` `IDBObjectStore` dans render |
| 15 | Zéro crash harnais | `0` `UNCAUGHT`/`REJECTION` dans `/tmp/oc-lan/harness-internal.log` |

### 4.6 B14 — rejeu à l'UI/mini-fenêtre relancée (T34)

Pendant que la session EPI tient (jalons 1–9 OK), **relancer l'UI** (quitter la fenêtre puis la
rouvrir, ou `./scripts/run-lan.sh --daemon` seulement si l'UI a été fermée proprement — ne pas
arrêter dsp-service). Attendu sans reconnexion du téléphone :
- `[CONNECTION_MAIN] callbackRes is: {"event":"onConnected",…}` dans `main.log` (rejeu) ;
- `[CONNECTION_MAIN] switchStatus callback {…}` ;
- `[miniwindow] 获取到了数据{"connectCallbackInfo":{"device_id":…},…,"isHaveCastAbility":true,…}` ;
- `onAgentFound` rejoué dans `dsp-service.log` / UI liste des devices.

Puis **déconnecter** le téléphone (ou `curl --unix-socket /tmp/oplus-dsp-ipc -X POST
http://localhost/stop_connection -H 'Content-Type: application/json' -d '{}'` selon la route) :
vérifier `connect_callback onDisconnected` et qu'un nouvel abonné ne reçoit plus le rejeu
`onConnected`/`switchStatus`.

### 4.7 B15 — `input_service` tél→PC (T34)

```bash
python3 - <<'PY'
import socket
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect("/tmp/oplus-dsp-event")
while True:
    line = s.recv(65536)
    if not line: break
    if b"input_service" in line:
        print(line.decode("utf-8", "replace").strip())
PY
```
Attendu quand le téléphone pilote le PC (mode « souris/clavier du PC ») : événements `input_service`
`{"msg_cmd":"enable_key_event","enabled":…,"device_id":…}`,
`{"msg_cmd":"synergy_pc_update_cursor_position","x":…,"y":…|"position":…,"device_id":…}`,
`{"msg_cmd":"synergy_pc_input_mode_stop","enabled":false,…}`. Aucune souris PC ne bouge (pas de
pilote XTest/uinput).

### 4.8 Miroir

- **Tél→PC (validé)** : tap « Activer Screencast » sur le tél → attendu `CAST RECV phone_start_mirror`
  puis `serveur ODMF`/`AUTH SUCCESS`/`PAIRED`/`première trame décodée` et UI `setCastMirrorScreenStatus: 1`.
- **PC→tél (T32, bloqué)** : clic « Projeter » dans l'UI → aujourd'hui
  `start_mirror non envoyé : aucun téléphone connecté sur le canal B (wss)`. Suivre
  `docs/STARTMIRROR-17.md` (message/alternative à confirmer) quand T32 est intégré.

### 4.9 Features 1:1 (à rejouer après T29/T33/T35)

| Feature | Commande / action | Preuve attendue |
|---|---|---|
| Presse-papiers tél→PC | copier un texte sur le tél | `[clipboard] clipboard data:` dans `main.log` ; contenu posé via `wl-copy`/`xclip` |
| Presse-papiers PC→tél | copier un texte sur le PC | publication databus `clipboard_data` côté PC ; pas de boucle (anti-écho) |
| Notification | `VerificationCode` ou `SYNERGY_NOTIFICATION_ADD` | `receiveNotificationAdd` / toast natif (`gdbus`/`notify-send`) + clic/fermeture |
| Fichiers | demander la liste (1001) puis envoyer/recevoir | `FileTransferCmdBody` 1001→1002, 1004, 2001, 2003 dans les logs dsp/canal B |
| Input PC→tél | (T28) taper/cliquer côté PC | publication `input_service` sur `Oplus_Cast` (dispatch 61) / socket KMS 36931 |
| Audio | `curl --unix-socket /tmp/oplus-cast-ipc -X POST http://localhost/change_audio_output -d '{"audio_output_source":1}'` | `première trame audio décodée (OPUS -> PCM)` dans `cast-service.log` |
| Appels | appel entrant sur le téléphone | `incallui_info` (databus) + notification d'appel |
| Déconnexion UI | bouton Déconnecter ou `/stop_connection` | `connect_callback onDisconnected`, `onAgentLost`, carte retirée, session EPI fermée |

### 4.10 Fin

```bash
./scripts/run-lan.sh --stop
./scripts/run-lan.sh --status   # tout arrêté, sockets supprimées
```

---

## 5. Tests unitaires / simulateurs (avant et après validation réelle)

```bash
python3 src/dsp-service/engine/selftest.py        # 177/177
python3 src/dsp-service/selftest.py               # 129/129
python3 src/dsp-service/selftest_filetransfer.py  # 53/53
python3 src/rc-service/selftest.py                # 68/68
source scripts/oc_gst_env.sh
python3 src/cast-service/ipc/selftest.py          # 52/52
python3 src/cast-service/odmf/selftest.py         # 77/77
python3 src/cast-service/media/selftest.py        # VERDICT OK
python3 src/cast-service/selftest_e2e.py          # 47/47
node harness/shims/neon-bridge/selftest.js        # 147/147
node harness/patches/verify.js                    # 4 × OK
python3 tools/phone-usb/tests/test_uiauto.py      # OK
bash -n tools/real-smoke.sh && ./tools/real-smoke.sh --dry-run   # DRY-RUN OK
tools/phone-usb/selftest.sh                       # OK (test_lib, connect_pc, watch_scp, uiauto)
```

---

## 6. Erreurs UI mineures du 2026-12-18 et correctifs

| Erreur (`render.log`) | Cause | Correctif | Attendu après correctif |
|---|---|---|---|
| `getWifiSSID error: Cannot read properties of undefined (reading 'ssid')` | `(await systeminformation.wifiConnections())[0].ssid` avec `[]` sur Linux sans Wi-Fi gérée (main **et** renderer) | **P09** (main) + **P09b** (renderer) : sur Linux, liste vide → `""` (pas de repli `networksetup`) | 0 erreur ; `currentDeviceWlan` vide |
| `FM_MINI_FailureMessage: Cannot read properties of null (reading 'device_name')` | renderer `miniwindow` lit `connectCallbackInfo.device_name` sans garde | **B14** (rejeu `onConnected` → l'objet existe quand le tél est connecté) + **P11** (garde `(e||{}).connectCallbackInfo||{}`) | 0 erreur, connecté comme déconnecté |
| `Unhandled Rejection: DataError: Failed to execute 'put' on 'IDBObjectStore'` | `mergeData(Ke.get("deviceId"), …)` avec `deviceId` absent de l'e-store du renderer → clé `undefined` | **P10** : ne pas appeler `mergeData` si `deviceId` est vide | 0 rejet |

---

## 7. Ce qui restera hors de portée / à confirmer côté téléphone

- **Miroir PC→tél sur 17.x** : bloquant tant que T32 n'a pas livré le mécanisme (le tél n'ouvre pas
  le ws 8080 ; canal B/filetransfer en dépendent aussi).
- **Notes / IA / contrôle PC à distance** : cloud OPPO (compte requis), hors pile locale.
- **Notifications** : le firmware 17.x n'a pas de `NotificationListenerService` O+ Connect (seul
  `VerificationCode` côté tél) ; un vrai flux notification reste à confirmer.
- **Audio OPUS réel** : jamais vu en réel (validé en simulateur uniquement) — dépend du flux ODMF.
- **Input PC→tél (KMS)** : T28 ; **type EPI 2** inconnu (tél→PC, non décodé).
- **getWifiSSID** : le PC de test n'a pas d'interface Wi-Fi gérée par `systeminformation` ; sur une
  machine avec Wi-Fi, P09/P09b renvoient le vrai SSID quand `wifiConnections()` n'est pas vide.
- **IDB** : P10 saute la persistance wallpaper/apps tant que `deviceId` n'est pas dans
  l'electron-store du renderer (les données sont re-téléchargées à chaque connexion) ; pour une
  persistance complète il faudrait propager `deviceId` du main au renderer (hors périmètre).

---

## 8. Preuves de référence

- `docs/PAUSE-2026-12-18.md` (état au 12:25, reste à faire, relance).
- `docs/livrables-2026-12-18/matrice_1to1.md` (matrice 1:1, blocages B1–B15).
- `docs/livrables-2026-12-18/win16_features.md`, `phone17_features.md`, `cast_e2e.md`,
  `icdf_proto.md`, `ui_map.md`, `cast_map.md`.
- `docs/HARNESS-REPORT-16.md` (patchs P01–P11, shas, run de référence).
- `docs/FILE-TRANSFER.md`, `docs/RC-SERVICE.md`, `docs/STARTMIRROR-17.md` (T32).
- Logs réels du 2026-12-18 : `~/.config/O+Connect/devicespace/2026-12-18_{main,render}.log`
  (session retenue 10:47:03 → 11:12:38, test 12:02–12:04).
