# MATRICE 1:1 — Windows O+ Connect 16.0.33 ↔ pile Linux

État consolidé au **2026-12-18 (soir)**, complété le **2026-12-19 (soir)** : master **`d5731b7`** (correctifs cast du 19/12 soir : T53/T54 `25cca91` + relecture T55 `d5731b7` ; blocs T35 `3f3b27e`, T37 `d11cab9`, T39 `f78dcee` intégrés depuis `dead6bc`). Remplace l'audit initial
`docs/livrables-2026-12-18/matrice_1to1.md` (qui reste la photo du run réel de référence du
2026-12-18 10:47:03 → 11:12:38, blocages B1–B15).

19/12 soir : cycle de vie app PC côté harnais (fermer → arrière-plan/tray, Quitter propre →
nettoyage officiel + arrêt groupé de la pile via `OC_QUIT_MARKER`, `./scripts/run-lan.sh --show`,
cadre natif Linux de la fenêtre principale : boutons réduire/agrandir/fermer ;
selftest `harness/lifecycle-selftest.sh` 25/25).

19/12 nuit : paquetage DEB/RPM + maj auto (Gitea/`oconnect-update`) + retrait UI compte OPPO/cloud
(notes, IA, maj cloud, feedback/télémétrie) + nettoyage dépôt (evidence/emulateur/stubs/outils reverse).

Légende des états :

| Symbole | Signification |
|---|---|
| ✅ | **validé en réel** sur le téléphone CPH2791 (Android 17 / OPSynergy 17.20.11) le 2026-12-18 |
| 🟡 | **implémenté / intégré hors téléphone** (tests unitaires/simulateur verts) — **à confirmer** au rebranchement |
| 🔧 | partiel ou bloqué par un autre point (voir §5) |
| ⛔ | non couvert / retiré (cloud OPPO non supporté ; entrées cloud retirées de l'UI le 19/12) |
| — | non applicable |

Références transverses : `docs/PAUSE-2026-12-18.md` (relance), `docs/VALIDATION-REELLE.md`
(checklist de validation réelle + `tools/real-smoke.sh`), `docs/HARNESS-REPORT-16.md` (patchs
P01–P11), `docs/START-MIRROR-17.md` (reverse + correctif miroir 17.x), `docs/KMS-PROTO.md`,
`docs/FILE-TRANSFER.md`, `docs/RC-SERVICE.md`,
`docs/livrables-2026-12-18/{win16_features,phone17_features,matrice_1to1}.md`.

---

## 1. Vue d'ensemble

| Élément | Valeur au 2026-12-18 soir |
|---|---|
| Master | `d5731b7` (correctifs cast du 19/12 soir : T53/T54 `25cca91`, relecture T55 `d5731b7` ; docs 19/12 `2c5789c`) ; blocs `3f3b27e` (T35), `d11cab9` (T37), `f78dcee` (T39) intégrés après `dead6bc` (`8aca11f` T32, `2e5a635` doc KMS, `60ca5fd` T36, `482c7c5` T34, `9d36951` T33, `2ad64db` T29, `6234501`+`84cb0a5` T28) |
| Services Linux | `src/dsp-service` (moteur protocole + IPC + databus + KMS + filetransfer), `src/cast-service` (ODMF 7236, média, IPC), `src/rc-service` (RC local), `src/orchestrator` (outils cast) |
| Interfaces IPC | `dspipc` **44 routes** + flux d'événements **13 événements** ; `castipc` **11 routes** ; `dsprc-ipc` **35 routes** + `dsprcui-ipc` **2 routes** |
| Moteur protocole (`src/dsp-service/engine/`) | `sdp`, `scp`, `ukey2`, `epi`, `tl`, `cast`, `synergy` (canal B wss 8080), `filetransfer`, `kms`, `wfd` |
| Shim natif | `harness/shims/neon-bridge` (notifications natives, presse-papiers réel, agent connecté, presse-papiers/système/audio/registre — 215/215) |
| Harnais UI 16.0.33 | `harness/` : 10 micro-patchs (P01, P04–P11 sur 4 fichiers), `verify.js` OK, `reset.sh` reproductible |
| Validation réelle | `tools/real-smoke.sh` (17 jalons OK/FAIL, `--dry-run` faux adb) + `docs/VALIDATION-REELLE.md` |
| Outillage tél | `tools/phone-usb/` (`connect_pc.sh`, `watch_scp.sh`, `pc_stack_wifi.sh`, `lib` + 16+ tests uiauto) |

---

## 2. Matrice fonctionnelle (fonctionnalités Windows 16.0.33, réf. `win16_features.md`)

| # | Fonctionnalité | État | Preuve / implémentation | Tests | Reste à valider / écarts |
|---|---|---|---|---|---|
| 1 | **Découverte / agent SDP** (F04) | ✅ | QUERY SDP tél → ANNOUNCE PC (`SDP 10150/TCP+UDP`, SCP 10152) ; `engine/sdp.py` ; sonde `/probe_devices`, `/discovery_query` (T24) | engine 255/255, dsp 156/156 | — |
| 2 | **Connexion PTC 17.x** (SCP keyType=2 → UKEY2(1) → SYNC_SECURE → EPI → TL) | ✅ | `SCP-CONNECTED` → `SCP SYNC keyType=2` → `SCP UKEY2 terminé` → `SYNC_SECURE` → `EPI-CONNECTED` → `auth EPI/ksc CONFIRMÉE` → `CAPEX` → `TL SEND HELLO` → `SESSION-CONNECTEE` ; `engine/{scp,ukey2,epi,tl}.py` ; commits `0b19fc0`, `4a5d5da` | engine 255/255 | — |
| 3 | **Session EPI/TL + databus** | ✅ (+ ⛔ type EPI 2) | heartbeat TL 2 s, databus bidirectionnel (`on_event("databus")` → `databus_callback`) ; `engine/epi.py`, `main.py` | engine 255/255, dsp 156/156 | **B12** : `msg type=2` EPI du tél non décodé (`type EPI inconnu 2`) — ⛔ tant qu'APK 17.x indisponible |
| 4 | **Carte / Mes appareils** (F03/F04, IPC dsp 16.0.33) | ✅ (routes de base) / 🟡 (ajouts T33) | Run 12:02 : `callbackRes is: {"event":"onConnected",…}`, `switchStatus callback`, `getHaveShowCastButton … result:true`, batterie, apps, wallpaper ; **44 routes** `dspipc` (T24 42 + T33 `/file_transfer_list`, `/file_transfer_send`), `status:0`/`200` conformes, `/get_remote_device`, `/get_qr_info`, `/get_usb_device_list`, `/get_feature_enable` OK | dsp 156/156, e2e 58/58 | Routes T33 : à appeler en réel (nécessite canal B, cf. ligne 10) |
| 5 | **Miroir vidéo tél→PC** (F06, déclenché par le tél) | ✅ | tap « Activer Screencast » → `CAST RECV phone_start_mirror` → ODMF 7236 `AUTH SUCCESS`/`PAIRED`/`SET_PARAMETER 1272x2772@60` → `première trame décodée (1272x2772)` → UI `setCastMirrorScreenStatus: 1` ; `cast-service/{odmf,media,heycast}` ; commits T27 `ed33177` (B6/B7/B11/B13), **T44** offre vidéo seule par défaut (`m=audio` refusé par le tél 17.x → `Source Release`, `docs/CAST-E2E.md` §8) | odmf 118/118, media VERDICT OK, e2e 58/58 | — |
| 6 | **Miroir vidéo PC→tél** (F06, clic « Projeter ») | 🟡 | **T32 `8aca11f`** (reverse + correctif, `docs/START-MIRROR-17.md`) : la pile active en réel est `pc.cast.scene`, déclenchée par le **databus `Oplus_Cast`** (`cast_ability_sync`, `msg_cmd=rsp_odmf_key`, `CastParams` port 7236 + `odmf_auth_info`) → le tél ouvre 2 sockets ODMF 7236 ; le trigger `/start_mirror` de cast-service émet désormais la séquence `cast_sequence` (`pc_devicetype_supportodmf` → `resolution` → `screen_record_authorize` → `rsp_odmf_key` → `pc_control`) sur les sessions TL **même sans client WS canal B** (switch `DSP_PC_START_MIRROR`, défaut `1` ; `0/false/off/no` = ancien comportement) ; `cast_sequence` réinitialise `cast_sent`/`record_authorized_reply` par tentative ; canal B `wisecast` = plugin activé par ONet/OAF (`start_mirror` = scène 42 `restartCast` seulement, exige `reqksc`→`rspksc` + cert `server.cer`) | engine **255/255** (+8 : faux tél 17.x sans WS → `rsp_odmf_key`, garde auth par tentative, `DSP_PC_START_MIRROR=0`), dsp 156/156, cast ipc 52/52, odmf 118/118 | **À valider tél branché** : `/start_mirror` sans tap tél → logs dsp `trigger /start_mirror` + `CAST SEND rsp_odmf_key`, cast-service 2 connexions ODMF `tél:* → 7236`, `AUTH SUCCESS`, `PAIRED`, `première trame décodée` (accepter le dialogue MediaProjection s'il s'affiche) ; si rien, logcat pour savoir quelle pile est active (si plugin `wisecast` : découverte ONet/OAF non implémentée) ; effets de bord §6 START-MIRROR-17 (`_on_wss_start_mirror`→`wfd_sink`, clé `ScreenRecordAuthorize` majuscules sur `Oplus_PcConnect` non traitée) |
| 7 | **Audio** (F13) | 🟡 | `media/selftest.py` VERDICT OK (H265 + OPUS décodé, ICE filtré, PLI=1) ; routes `castipc` `/change_audio_output`, `/change_image_quality`, `/change_theme`, `/change_hardware_acceleration`, `/change_show_front_windows`, `/change_welt_auto_hide`, `/change_set_short_cut_key`, `/start_gamecast_setting`, `/stop_mirror`, `/stop_all_cast`, `/start_mirror` (11, T27) ; `audio_output_path` 0/1/2 (cast.py) ; **T44** bus vidéo toujours vidéo seule (le tél 17.x refuse `m=audio`) ; **T48** second bus ODMF `ONLY_AUDIO` : offre audio seule (`BUNDLE audio0`, OPUS `recvonly`) + `autoaudiosink` | media VERDICT OK, cast ipc 52/52, odmf 118/118, e2e 58/58 | **validé sans tél, reste réel** : lancer un miroir 17.x avec `audio_output_source=0` (sortie PC), attendre `offres vidéo + audio`, `première trame audio décodée (OPUS -> PCM)` et `audio_frames > 0` ; `1` = sortie téléphone (`/change_audio_output`, pas de session audio) |
| 8 | **Input PC→tél — socket KMS** (F07, T28 `6234501`) | 🟡 | `engine/kms.py` : trame `0xAB12` 24 o. BE, serveurs TCP **cast 36931** + **pointeur 36932**, handshake `DEVICE_ID_SYNC`/`SYN_INFO` (+ `arrange direction=3`), heartbeat, `INJECT` tap/swipe/scroll/key/text/3 doigts, `CAST_APP_MESSAGE`, codec crypto isolé (`PlaintextCodec` défaut, `AesGcmCodec` candidat opt-in) ; `_arm_kms` publie `input_service` (Oplus_Cast, 61) puis +10 ms `kms_ability_sync` (Oplus_KeyMouseLink) ; API `DspEngine.kms_*` ; `on_event("kms")` → `onLogBroadcast` | engine 255/255, dsp 156/156 ; `docs/KMS-PROTO.md` | APK 17.x à revérifier (§7 KMS-PROTO) : `MessageCrypto` (KDF/layout nonce/tag), `CastHandlePcInject`/`KmsHandlePcInject`, 2 connexions TCP entrantes après armement, calibrage `DSP_KMS_MOUSE_GAIN`, `displayId`/`window_switch`. Pas de route IPC dédiée (choix : ne pas toucher les 44 routes) |
| 9 | **Input tél→PC — `input_service`** (B15, T34 `482c7c5`) | 🟡 | `engine/cast.py` `parse_input_service` : `enable_key_event` → `{enabled}`, `synergy_pc_update_cursor_position` → `{x,y}` si décodable sinon `{position}`, `synergy_pc_input_mode_stop` → `{enabled:false}` ; hook `on_input` → `on_event("input")` → événement IPC **`input_service`** | engine 255/255, dsp 156/156 | Aucune souris pilotée (pas de XTest/uinput — choix) ; format réel `msg_body` du curseur (`4120196` non décodé en 2026-12-18) à confirmer |
| 10 | **Fichiers CrossFile** (F08/F19/F20 ; T30 `a6452de`, T33 `9d36951`) | 🟡 | `engine/filetransfer.py` : `FileTransferCmdBody`/`TransferFileInfo` 1001→1002, 1003, 1004/1005/1006, 2001/2002/2003, 3001–3003 ; `FileTransferService` raccordé au canal B (`DspEngine.send_file_transfer`, routage entrant `cmd_type="file_transfer"`), API `request_file_list`/`send_file_to_phone`/`push_file_to_phone`/…, routes `/file_transfer_list`, `/file_transfer_send`, événement `synergy_file_transfer_callback` (`docs/FILE-TRANSFER.md`) | filetransfer 96/96, engine 255/255, dsp 156/156 | Le canal `file_transfer` passe par le WS canal B : en réel le tél 17.x ne l'ouvre pas (plugin `wisecast` activé par ONet/OAF, cf. `docs/START-MIRROR-17.md` §2) — le miroir PC→tél est indépendant (databus `Oplus_Cast`). **T35 intégré** (`3f3b27e` : shim CrossFile, serveur HTTP miniatures `sendprot`, remplacement des proxys `oshare*`/`searchRemote*`/`fileSearch*`/`fileMovement`/`StartCopyFile`, agent) et **T39 intégré** (`f78dcee` : serveur HTTP de fichiers PC, download/upload, MD5, cancel, intégrés aux corps 2001/1004) — implémenté + selftests verts, validation réelle toujours à faire ; canal B `file_transfer` toujours non ouvert par le tél 17.x |
| 11 | **Notifications tél→PC** (F11, B8) | 🟡 / 🔧 | Shim T29 (`2ad64db`) : `notificationShowToast`/`notificationSilentShowToast`/`createNotification`/`createVerificationCodenotification`/`createIncallNotification`/`appNotificationMessage` → toast réel **gdbus** (repli `notify-send`), remplacement/suppression (`CloseNotification`), callbacks `ActionInvoked`/`NotificationClosed`, `hasUnreadNotification`, `openNotificationCenter`, `requestNotificationPermission` ; côté dsp le databus du tél est relayé à l'UI (`on_topic_received`, B14 rejoue `switchStatus`) | shim 215/215 | **Aucun flux notification réel** observé : le firmware 17.x n'a pas de `NotificationListenerService` O+ Connect — seul `VerificationCode` existe côté tél (et `Notice_*`). **T37 intégré** (`d11cab9` : côté dsp `VerificationCode`, `incallui_info`, états `clipboard_data`) — implémenté + selftests verts, validation réelle toujours à faire. À valider : toast réel + action + fermeture |
| 12 | **Presse-papiers** (F12, B8) | 🟡 | Shim T29 : `startClipboardListening` réel (`wl-paste --watch` / polling `xclip`/`xsel`), `setClipboardData` (`wl-copy`/`xclip`/`xsel`) avec anti-écho, `ClipboardBean` `{crossdeviceClipboardVersion, source, data.text{content,encoding}}`, `getClipboardCopyFilePaths` (`text/uri-list`), `stopClipboardListening` ; côté dsp : les messages databus du tél (ex. `Oplus_MacConnect`) sont remis aux abonnés locaux (`on_topic_received`) | shim 215/215 | Aucun échange réel observé (`0 clipboard data:` en 2026-12-18) ; **T37 intégré** (`d11cab9` : émission/états côté dsp) — implémenté + selftests verts, validation réelle toujours à faire ; action réelle : copier tél→PC et PC→tél |
| 13 | **Notes** (F10) | ⛔ | **Entrée retirée de l'UI (19/12)** : ouvrait une `<webview>` sur le cloud OPPO (`owork-api-cn.oppo.com`) ; aucun compte O+ local | — | Retiré (cloud OPPO non supporté) |
| 14 | **Paramètres** (F17) | 🟡 | 100 % local/Electron : `settingsInit`, toggles publiés databus (`Notice_*`), `/set_log_mode`, `/statistics_*`, `/auto_upload_log_feedback`, `/set_websocket_status`, `/set_file_path`, `/update_device_status`… ; patchs **P09/P09b** (`getWifiSSID` Linux), **P10** (IndexedDB sans `deviceId`), **P11** (FM_MINI) | dsp 156/156, verify 4×OK, `real-smoke --dry-run` | `updateWebApi` cloud ⛔ (`getUpdateInfo` échoue), `autoLaunch` non fonctionnel sous Linux, `getWifiSSID` vide sans Wi-Fi gérée (sans erreur) |
| 15 | **Mini-fenêtre** (F14) | ✅ (affichage) / 🟡 (rejeu B14) | Deux fenêtres réelles `win#1`/`win#2` (`#/minwindows`) ; **B14** (T34) rejoue à tout nouvel abonné `connect_callback onConnected`, `switchStatus`, `onAgentFound`, `on_dbs_status/enable`, avec oubli sur `onDisconnected`/`onAgentLost` ; **P11** garde `connectCallbackInfo` | dsp 156/156, shim 215/215 | Relancer l'UI/mini-fenêtre pendant session active → `[miniwindow] 获取到了数据` avec `connectCallbackInfo` non nul et `isHaveCastAbility:true` (à confirmer en réel) |
| 16 | **Contrôle PC à distance / RC** (F16, B10 ; T31 `8e9e91d`) | 🟡 | `src/rc-service` : `/tmp/dsprc-ipc` (**35 routes**) + `/tmp/dsprcui-ipc` (**2**), événements `/tmp/dsprc-event` + `/tmp/dsprcui-event` (rejeu `rc_service_connected`), hôte réel (`loginctl`, `systemd-inhibit`, `wpctl`/`pactl`, `/etc/os-release`, historique/queue persistés), stubs typés pour le cloud ; lancé par `scripts/run-lan.sh` | rc 68/68 | Valider en réel : plus d'`ECONNREFUSED`/ENOENT sur scope 5, historique, verrouillage/mute/veille réels ; cloud WS OPPO ⛔ (pas de compte) |
| 17 | **Multi-écran / pad / écran étendu** (F06 variantes, `Oplus_ExpandCast`) | ⛔ | Non implémenté (Sink/UIBC, `pc_device_info`, `ExpandSceneManager`) | — | Hors périmètre de la reprise |
| 18 | **Appels / SMS / VerificationCode** (F11) | 🟡 / 🔧 | Shim T29 : `createVerificationCodenotification`, `createIncallNotification` (décrocher/raccrocher/réponse SMS), `notificationShowToast` ; UI : `incallui_info`, `VerificationCode`, `reject_connection`/`accept_connection`… ; dsp : relais databus générique + `onLogBroadcast` | shim 215/215, dsp 156/156 | Aucun appel/VerificationCode réel ; **T37 intégré** (`d11cab9`) côté dsp — implémenté + selftests verts, validation réelle toujours à faire ; réponse SMS passe par l'UI tél, pas de service SMS PC |
| 19 | **Fenêtres de prévisualisation / miniatures** (F19) | 🔧 | shim : `getSystemFileThumbnail` → `''` (pas de génération native) ; miniatures/aperçus portés par T35 (serveur HTTP local `/thumbnail/<id>/<b64>` + `sendprot`, port poussé au renderer) | — | **T35 intégré** (`3f3b27e`) — implémenté + selftests verts, validation réelle toujours à faire (URLs `http://localhost:<port>/thumbnail/...`) |
| 20 | **Recherche IA / multi-source** (F09) | ⛔ | **Entrée retirée de l'UI (19/12)** : cloud OPPO / pas de route locale | — | Retiré (cloud OPPO non supporté) |
| 21 | **Floating ball / Xiaobu** (F15) | — | Non traité (UI local) | — | Hors périmètre de la reprise |
| 22 | **Mise à jour** (F18) | ⛔ | **Entrée cloud retirée de l'UI (19/12)** (`updateWebApi`/`getUpdateInfo` en erreur) ; `/get_system_version` servi par rc-service ; mises à jour assurées par `oconnect-update check\|install` (Gitea, timer systemd, `/etc/oconnect/update.conf`, `docs/MISE-A-JOUR.md`) | rc 68/68 | Retiré (cloud OPPO non supporté) ; maj locale via `oconnect-update` |
| 23 | **Permissions locales** (F22) | 🟡 | `check_local_network_permission` (`dspipc`) ; `get_screen_capture_permission` (`"true"`), `get_auxiliary_permission` (`rc-service`) ; `requestNotificationPermission` (shim) ; fenêtres Electron Linux | dsp 156/156, rc 68/68, shim 215/215 | Valider en réel que l'UI ne redemande plus (renderer) |
| 24 | **Télémétrie / stats** (F26) | ⛔ (routes locales) | **Entrée feedback/télémétrie retirée de l'UI (19/12)** ; les routes `/statistics_setting`, `/statistics_record`, `/statistics_record_raw`, `/set_log_mode`, `/auto_upload_log_feedback` restent servies localement (journalisées, non envoyées au cloud) | dsp 156/156 | Retiré (cloud OPPO non supporté) |
| 25 | **Quitter / cohabitation / installeur** (F23) | 🟡 | Propriétaire unique cast-service (`flock`, stand-in `phoneCast.exe`, T26) ; `SIGTERM` propre sur tous les services ; `__shutdown` shim ; cycle de vie app PC (harnais, sans patch du bundle) : fermer → arrière-plan/tray (icône + menu Ouvrir/Quitter, clic tray), Quitter propre (nettoyage officiel `close_and_quit_program` → marqueur `OC_QUIT_MARKER` → arrêt groupé de la pile par `run-lan.sh`), garde boucle `before-quit`, `./scripts/run-lan.sh --show`, `OC_TRAY=0`, cadre natif Linux de la fenêtre principale (boutons réduire/agrandir/fermer, `OC_NATIVE_FRAME=0` pour désactiver, auxiliaires sans cadre) ; paquetage DEB/RPM (`packaging/`, `dist/oconnect_16.0.33-1_amd64.deb`, `dist/oconnect-16.0.33-1.x86_64.rpm`, lanceur `oconnect`, `docs/PAQUETAGE.md`) ; mise à jour auto (`oconnect-update check\|install`, timer systemd, `/etc/oconnect/update.conf`, `docs/MISE-A-JOUR.md`) | e2e 58/58, shim 215/215, rc 68/68, lifecycle 25/25 | Installation réelle des paquets DEB/RPM à valider ; tray dépend du DE (KDE/Plasma et GNOME `ubuntu-appindicators` OK ici) ; `--show`/`OC_TRAY=0` en repli |
| 26 | **Harnais UI 16.0.33 sous Linux** | 🟡 | 10 patchs P01/P04–P11 (`docs/HARNESS-REPORT-16.md`), `reset.sh`/`verify.js` OK, shim `neon-bridge` réel et services Python à la place des stubs (retirés du dépôt le 19/12), UI nettoyée (entrées compte OPPO/cloud retirées, `harness/ui-cleanup-selftest.sh`), `README.md` racine, nettoyage du dépôt (artefacts reverse/émulateur) ; `Harness-` logs, `node_modules` Electron | verify 4×OK, `reset.sh`, lifecycle 25/25, ui-cleanup | Valider le run réel avec P09–P11 (0 `getWifiSSID`/`IDB`/`FM_MINI`) |
| 27 | **Outillage & validation** | 🟡 | `tools/phone-usb/` (connect_pc, watch_scp, pc_stack_wifi, selftests), `tools/real-smoke.sh` (17 jalons, `--dry-run`), `docs/VALIDATION-REELLE.md` | uiauto 16/16, phone-usb selftest OK, dry-run OK | Lancer `tools/real-smoke.sh` tél branché |

---

## 3. Blocages historiques B1–B15 (audit du 2026-12-18) — devenus quoi

| Blocage | Statut | Correctif (commit) | Preuve / test | Reste |
|---|---|---|---|---|
| **B1** renderer sans socket Unix (ECONNREFUSED 127.0.0.1:80) | ✅ | **P08** (`76879da`) | `render.log` 12:02 : 0 ECONNREFUSED | — |
| **B2** 13 routes `dspipc` manquantes | ✅ | **T24** (`677ab8d`) | 44 routes, dsp 156/156 | routes T33 à exercer en réel |
| **B3** doublon cast-service / perte du cast UI | ✅ | **T26** (`76879da`) `flock`, stand-in `phoneCast.exe` | cast ipc 52/52, e2e 58/58 | — |
| **B4** `batteryInfo` absent de `onPeerDeviceInfoChanged` | ✅ | `1d70ec7` | dsp 156/156 | — |
| **B5** `status` 200 vs 0 | ✅ | **T24** | dsp 156/156 (`/get_remote_device` status 0 en réel 12:02) | — |
| **B6** 1re paire ODMF avant résolution | ✅ | **T27** (`ed33177`) | odmf 118/118, miroir réel 10:48 | — |
| **B7** ICE instable / pas de compteurs | 🟡 | **T27** (stats ICE + filtre candidats) | media VERDICT OK, e2e 58/58 | stabilité ICE en session longue à réobserver |
| **B8** notifications / appels / presse-papiers sans émetteur natif | 🟡 | **T29** shim (`2ad64db`) ; **T37** (`d11cab9`, intégré) côté dsp | shim 215/215 | flux réels tél→PC à valider |
| **B9** fichiers CrossFile (oShare + agent absents) | 🟡 | **T30** (`a6452de`), **T33** (`9d36951`) ; **T35** (`3f3b27e`) et **T39** (`f78dcee`) intégrés | filetransfer 96/96, engine 255/255, dsp 156/156 | canal B 17.x (T32) toujours non ouvert par le tél + validation réelle T35/T39 |
| **B10** aucun service `dsprc-ipc` | 🟡 | **T31** (`8e9e91d`) | rc 68/68 | validation réelle (§4) |
| **B11** `/change_show_front_windows`, `/change_welt_auto_hide` | ✅ | **T27** | cast ipc 52/52 | — |
| **B12** `msg type=2` EPI non décodé | ⛔ | — | — | nécessite l'APK 17.x |
| **B13** 11 clés `start_mirror` ignorées | ✅ | **T27** | cast ipc 52/52, e2e 58/58 | — |
| **B14** mini-fenêtre : état non rejoué | ✅ (hors tél) | **T34** (`482c7c5`) | dsp 156/156 (abonné tardif, oubli à `onDisconnected`) | confirmer en réel (relance UI pendant session) |
| **B15** `input_service` tél→PC ignoré | ✅ (parse) | **T34** | engine 255/255, dsp 156/156 | réel : format du curseur ; pas d'injection souris |
| UI-1 `getWifiSSID` (`undefined.ssid`) | ✅ | **P09/P09b** (`60ca5fd`) | verify 4×OK, `real-smoke` jalon `NO_UI_MINOR_ERRORS` | — |
| UI-2 `IDBObjectStore put` (`deviceId` absent) | ✅ | **P10** (`60ca5fd`) | idem | persistance wallpaper/apps tant que `deviceId` absent (re-téléchargé) |
| UI-3 `FM_MINI_FailureMessage` (`device_name` null) | ✅ | **B14** + **P11** (`60ca5fd`) | idem | — |

---

## 4. Interfaces IPC, événements, databus

### 4.1 `dspipc` — `/tmp/oplus-dsp-ipc` (44 routes, `src/dsp-service/ipc/routes.py`)

44 = 42 (T24) + `/file_transfer_list`, `/file_transfer_send` (T33). Familles :
- **Base / device** : `ping`, `init`, `get_local_device`, `get_remote_device`, `get_channel_local_ip_with_device_id` (+ alias `get_channel_local_ip`), `get_feature_enable`, `get_qr_info`, `get_usb_device_list`, `check_local_network_permission`, `register_app`, `logout`, `login_and_get_user_info` ;
- **Databus** : `create_publisher`, `create_subscribe`, `publish_message`, `publish_message_to_device` ;
- **Connexion** : `request_connection`, `accept_connection`, `reject_connection`, `cancel_connection`, `cancel_all_connection`, `stop_connection`, `discovery_query`, `probe_devices`, `enable_senseless_discovery`, `update_senseless_toggle_status` ;
- **Divers / télémétrie** : `update_device_status`, `start_child_process`, `kill_child_process`, `set_log_mode`, `set_file_path`, `statistics_setting`, `statistics_record`, `statistics_record_raw`, `set_websocket_status`, `file_transfer_status`, `auto_upload_log_feedback` ;
- **no-op journalisés** : `notify_process_restart`, `ui_process_exit`, `cleanup_committed_backup`, `prepare_app_update`, `commit_app_update` ;
- **Fichiers (T33)** : `file_transfer_list`, `file_transfer_send`.

### 4.2 Flux d'événements `dsp` — `/tmp/oplus-dsp-event` (13 événements, `ipc/events.py`)

`databus_callback`, `child_process_callback`, `onAgentFound`, `onAgentLost`, `onPeerDeviceInfoChanged`,
`onNetworkChange`, `account_status`, `bind_service`, `ptc_exit`, `onLogBroadcast`, `connect_callback`,
`synergy_file_transfer_callback` (T33), `input_service` (T34).

**Rejeu B14** à chaque nouvel abonné, dans l'ordre : `bind_service` (`service_connected`, `transport_enable`)
→ `connect_callback onConnected` (par device) → `databus_callback` (`on_dbs_status_result`, `databus_callback_enable`,
`on_topic_received` `switchStatus` par device) et `onAgentFound` (par device) ; oubli à
`onDisconnected`/`onAgentLost`.

### 4.3 `castipc` — `/tmp/oplus-cast-ipc` (11 routes, `src/cast-service/ipc/routes.py`)

`start_mirror`, `stop_mirror`, `stop_all_cast`, `change_image_quality`, `change_welt_auto_hide`,
`change_audio_output`, `change_show_front_windows`, `change_set_short_cut_key`,
`change_theme`, `change_hardware_acceleration`, `start_gamecast_setting`.

### 4.4 RC — `/tmp/dsprc-ipc` (35) + `/tmp/dsprcui-ipc` (2)

Voir `docs/RC-SERVICE.md` (table complète). Familles : lock/veille/audio (`loginctl`,
`systemd-inhibit`, `wpctl`/`pactl`), session RC (`rc_and_rf_event`, `data_trans_session*`,
`clear_state`), historique (`get_history_list`, `delete_history_list`), permissions
(`get_screen_capture_permission`, `get_auxiliary_permission`), file d'attente `/send_file*`, stubs cloud.

### 4.5 Databus (topic → clés) côté PC

| Topic | Sens | Clés / usage | Implémentation |
|---|---|---|---|
| `Oplus_Cast` | PC→tél | `cast_ability_sync` (50 : `rsp_odmf_key`, `pc_devicetype_supportodmf`, extras `resolution`/`screen_record_authorize`/`pc_control`…), `pc_control` (60), `input_service` (61, armement KMS : `kms_socket_port`, `local_ip`, `display_id`, `event_type`), `key_events` (23, texte IME) | `engine/cast.py`, `_arm_kms` + `kms_publish_text` (`engine/__init__.py`) |
| `Oplus_Cast` | tél→PC | `cast_ability_sync` (`phone_supportodmf_screenresolution`, `continue_conflict_cast`, `not_in_whitelist`, `stop_mirage_cast`, `close_all_window`, `quality_tier_change`, `screen_record_authorize`, `pc_vdc_audio_event`, `phone_start_mirror`), `input_service` (tél→PC : `enable_key_event`, `synergy_pc_update_cursor_position`, `synergy_pc_input_mode_stop`), `pc_control` | `cast.handle_phone_message` (B15 → `on_event("input")` → IPC `input_service`) |
| `Oplus_MacConnect` | PC→tél / tél→PC | `switchStatus` (émis PC à la session + ré-émis si résolution/modèle change ; rejoué B14), `batteryInfo`, `apInfo`, `phone_start_mirror` (tél→PC : déclenche le cast), `clipboard_data`/`clipboard_state_*` (T37), `VerificationCode`, `incallui_info`, `Notice_*` | `engine/__init__.py` (`_emit_switch_status`), `main.py` (rejeu `switchStatus`) |
| `Oplus_KeyMouseLink` | PC→tél | `kms_ability_sync` (pointeur KMS, `pc_device_info` + `KmsLinkSync`, port 36932) | `engine/kms.py` (`kms_ability_payload`) |
| `Oplus_HeySynergy_PcConnect_SyncNotification*` | UI↔tél | notifications (`SYNERGY_NOTIFICATION_ADD/DELETE`, `receiveNotificationAdd`) | UI main (databus socle) + shim T29 |

Note (T32, `docs/START-MIRROR-17.md` §6) : le plugin 17.x peut publier `Oplus_PcConnect` /
`ScreenRecordAuthorize` (majuscules, entier) — non traité par `engine/cast.py` (qui gère
`screen_record_authorize` minuscule sur `Oplus_Cast`). Sans effet sur le chemin `rsp_odmf_key`.

### 4.6 `neon-bridge` (shim Linux)

- **Réel** : notifications natives (gdbus/notify-send + callbacks), presse-papiers écoute+écriture+anti-écho,
  agent `getAgentState`/`registerAgentCallback`, système/audio `pactl`/registre JSON/`/proc`/disque/volume,
  `getClipboardCopyFilePaths`, `setFileTimestamps`.
- **Proxy journalisé** (encore, T35 intégré `3f3b27e` — remplacement des proxys livré, validation réelle à faire) : `oshare*`, `searchRemote*`, `fileSearch*`, `filedetails`,
  `fileMovement`, `StartCopyFile`/`StartDrag*`, `searchThumbnails`, drag & drop, File Provider.
- **Agent** : `sendMsg` journalise seulement (transport CrossFile hors T29/T35).

---

## 5. Écarts restants ordonnés par impact (soir 2026-12-18, master `dead6bc`)

1. **Validation réelle complète** (P0) : téléphone rebranché → `tools/real-smoke.sh` + `docs/VALIDATION-REELLE.md`
   §4. Inclut le **miroir PC→tél** nouvellement intégré (T32 : `/start_mirror` → `rsp_odmf_key` → 2 connexions
   ODMF 7236, cf. ligne 6), B14/B15 (T34), presse-papiers/notifications (T29), rc-service (T31) et B12.
2. **T35 — Shim CrossFile** (P1, intégré `3f3b27e`) : serveur HTTP de miniatures local `sendprot`,
   remplacement des proxys `oshare*`/`searchRemote*`/`fileSearch*`/`fileMovement`/`StartCopyFile`, agent
   `sendMsg`/callback. Implémenté + selftests verts, **validation réelle toujours à faire** (UI fichiers F08/F19).
3. **T37 — Presse-papiers / notifications / VerificationCode / appels côté dsp** (P1, intégré `d11cab9`) :
   implémenté dans `src/dsp-service/**` (`docs/CLIPBOARD-NOTIFS.md`), selftests verts, **validation réelle
   toujours à faire**. Côté shim déjà fait (T29).
4. **T39 — Serveur HTTP de fichiers PC** (P1, intégré `f78dcee`) : PC→tél (2001 : `file_server_ip`/`file_server_port`,
   GET/HEAD/Range, progression, 2002 coupe) et tél→PC (1004 : endpoint d'upload, dossier configurable,
   vérification taille+MD5, anti-collision, 1005/1006), intégration `DspEngine` ; implémenté + selftests verts,
   **validation réelle toujours à faire** ; le transfert effectif dépend par ailleurs du canal B (toujours non
   ouvert par le 17.x en réel, cf. ligne 10 et `START-MIRROR-17.md` §2).
5. **T28 KMS** (P2) : codec crypto établi partiellement (`AesGcmCodec` candidat opt-in), classes
   `CastSocketInputHost`/`KmsInputManager`/`CastHandlePcInject` à revérifier sur APK 17.20.11, calibrage
   pointeur, `displayId`.
6. **Audio OPUS réel** (P2) : validé en simulateur seulement (344 trames), à déclencher en réel.
7. **B12 `msg type=2` EPI** (P3) : non décodé ; nécessite l'APK 17.x.
8. **Points cloud OPPO** (P4, hors portée) : notes (F10), IA (F09), mise à jour (F18), remote control cloud
   (F16 en local seulement), compte HeyTap (F02), télémétrie distante. Les entrées correspondantes
   sont retirées de l'UI le 19/12 ; la mise à jour passe par `oconnect-update` (Gitea).
9. **Multi-écran / pad / écran étendu** (F06 variantes, `Oplus_ExpandCast`) : non implémenté.
10. **Installeur / packaging Linux** : paquets DEB/RPM (`packaging/build.sh`, `docs/PAQUETAGE.md`) et
    mise à jour auto (`oconnect-update`, `docs/MISE-A-JOUR.md`) livrés le 19/12 ; installation réelle à valider.

---

## 6. Points nécessitant le téléphone branché

- `tools/real-smoke.sh` (jalons connexion + UI + `syncStatus` + zéro erreur).
- Relance UI/mini-fenêtre pendant session (B14).
- `input_service` tél→PC réel (format curseur) et input PC→tél KMS (2 sockets entrantes, crypto, tap/key/text).
- Miroir tél→PC (déjà validé) et **PC→tél (T32)** : `/start_mirror` → `rsp_odmf_key` → 2 connexions ODMF 7236 (consentement MediaProjection éventuel) ; logcat pour distinguer pile `pc.cast.scene` / plugin `wisecast`.
- Fichiers : 1001→1002 avec point réel + `fileUri`, 1004/3001, push 2001 (serveur HTTP PC), miniatures.
- Presse-papiers tél→PC et PC→tél (contenu réel), notifications (`VerificationCode`), appels (`incallui_info`).
- Audio OPUS réel (`/change_audio_output`).
- rc-service en réel (plus d'ECONNREFUSED scope 5, verrouillage/mute/veille).
- Déconnexion/reconnexion pilotées depuis l'UI (`/stop_connection`).
- APK 17.20.11 pour revérifier : `MessageCrypto`, `CastHandlePcInject`, `KmsHandlePcInject`,
  ouverture du canal B (`start_mirror`), `msg type=2` EPI.

---

## 7. Tableau des tests (master `d5731b7`, relancés le 2026-12-19 soir)

| Suite | Commande | Résultat | Ce qu'elle prouve |
|---|---|---|---|
| Moteur dsp | `python3 src/dsp-service/engine/selftest.py` | **255/255** | SDP/SCP/UKEY2/EPI/TL, cast + conflit + authorize, canal B (`synergy`) + filetransfer routé, KMS (handshake, heartbeat, inject, codecs), switchStatus/onConnected, publish, input_service, **T32** (faux tél 17.x sans WS → `/start_mirror` → `rsp_odmf_key` CastParams, garde auth par tentative, `DSP_PC_START_MIRROR=0`) |
| Socle dsp | `python3 src/dsp-service/selftest.py` | **156/156** | 44 routes HTTP socket Unix, databus local, events 13, rejeu B14 (abonné tardif + oubli), `input_service`, `onLogBroadcast` kms/filetransfer, device, enfants |
| Filetransfer | `python3 src/dsp-service/selftest_filetransfer.py` | **96/96** | `FileTransferCmdBody` 1001→1002/1003/1004/1005/1006/2001/2002/2003/3001-3003 |
| RC | `python3 src/rc-service/selftest.py` | **68/68** | 35 routes rc + 2 rcui, événements, hôte dry-run, sous-processus |
| cast IPC | `source scripts/oc_gst_env.sh && python3 src/cast-service/ipc/selftest.py` | **52/52** | 11 routes, événements cast (`cast_service_enable`…), validation |
| ODMF | `source scripts/oc_gst_env.sh && python3 src/cast-service/odmf/selftest.py` | **118/118** | signaling 7236, auth, commands, fermeture média sur erreur, reprise auto (escalade 3/10/30, reset succès), plage de débit/cap qualité |
| Trigger émulateur | `python3 src/cast-service/selftest_emulator_trigger.py` | **35/35** | trigger adb 14.x non bloquant, timeout, stderr adb remonté en échec, hook `/start_mirror` |
| Média | `source scripts/oc_gst_env.sh && python3 src/cast-service/media/selftest.py` | **VERDICT OK** | H265 1272x2772, 344 trames OPUS, ICE filtré, PLI=1 |
| E2E cast | `source scripts/oc_gst_env.sh && python3 src/cast-service/selftest_e2e.py` | **58/58** | chaîne cast de bout en bout (faux tél/source), arrêt propre |
| Shim | `node harness/shims/neon-bridge/selftest.js` | **215/215** | notifications natives (gdbus/notify-send, actions, close), presse-papiers, agent, API |
| Harnais | `node harness/patches/verify.js` | **4 × OK** | `harness/app` = official + P01/P04–P11 uniquement (shas dans HARNESS-REPORT-16) |
| Harnais rebuild | `./harness/reset.sh` | 10 APPLY/10 SKIP | reconstruction reproductible |
| Phone-usb | `tools/phone-usb/selftest.sh` (`test_uiauto.py` 16 tests) | **OK** | uiautomator, lib adb, connect_pc, watch_scp |
| Smoke réel (dry) | `bash -n tools/real-smoke.sh && ./tools/real-smoke.sh --dry-run` | **OK (17/17 + détection échec)** | script de validation réelle sur faux adb |

---

## 8. Commandes utiles (sans tél puis avec tél)

```bash
# tests unitaires (sans tél, sans pile)
python3 src/dsp-service/engine/selftest.py
python3 src/dsp-service/selftest.py
python3 src/dsp-service/selftest_filetransfer.py
python3 src/rc-service/selftest.py
source scripts/oc_gst_env.sh
python3 src/cast-service/ipc/selftest.py
python3 src/cast-service/odmf/selftest.py
python3 src/cast-service/media/selftest.py
python3 src/cast-service/selftest_e2e.py
node harness/shims/neon-bridge/selftest.js
node harness/patches/verify.js
tools/phone-usb/selftest.sh
./tools/real-smoke.sh --dry-run

# avec le téléphone rebranché (voir docs/VALIDATION-REELLE.md)
./tools/real-smoke.sh                 # reset + pile + connect_pc + 17 jalons + stop
./tools/real-smoke.sh --keep          # laisse la pile pour explorer l'UI
./scripts/run-lan.sh --status
tools/phone-usb/watch_scp.sh 25
tools/phone-usb/connect_pc.sh
./scripts/run-lan.sh --stop

# logs
/tmp/oc-lan/{dsp-service,cast-service,rc-service,harness,harness-internal,run-lan}.log
~/.config/O+Connect/devicespace/<AAAA-MM-JJ>_{main,render}.log
```

---

## 9. Historique des livrables (ordre chronologique, branche master)

| Commit | Bloc | Résumé |
|---|---|---|
| `a6452de` | T30 | `filetransfer.py` (FileTransferCmdBody, FileTransferService injectable), docs/FILE-TRANSFER.md, reverse ICDF |
| `07e7b38` | pause | `docs/PAUSE-2026-12-18.md`, sauvegarde bundle/tag, `docs/livrables-2026-12-18/` |
| `2ad64db` | T29 | shim neon-bridge : notifications natives (gdbus/notify-send), presse-papiers réel, agent connecté, shutdown |
| `9d36951` | T33 | filetransfer ↔ canal B (`DspEngine`), routes `/file_transfer_*`, événement `synergy_file_transfer_callback` |
| `482c7c5` | T34 | B14 rejeu d'état, B15 `input_service` → IPC, diagnostic erreurs UI |
| `6234501` + `84cb0a5` | T28 | KMS (0xAB12, cast/pointeur, armement `input_service`+`kms_ability_sync`, API tap/key/text), `docs/KMS-PROTO.md` |
| `60ca5fd` | T36 | patchs P09/P09b/P10/P11, `docs/VALIDATION-REELLE.md`, `tools/real-smoke.sh` |
| `8aca11f` | T32 | miroir PC→tél 17.x : trigger `/start_mirror` → `cast_sequence` `Oplus_Cast` (`rsp_odmf_key`) même sans client WS canal B (switch `DSP_PC_START_MIRROR`), garde auth par tentative, `docs/START-MIRROR-17.md` ; engine selftest 209/209 |
| `2e5a635` | doc | `docs/KMS-PROTO.md` compteur engine aligné (201 checks à l'époque) |
| `dead6bc` | T38 | `docs/MATRICE-1TO1.md` (cette matrice) + consolidation `docs/PAUSE-2026-12-18.md` |
| `3f3b27e` | T35 | shim CrossFile : serveur HTTP miniatures local + `sendprot`, CrossFile/oshare via adaptateur dsp IPC, agent lié au dsp-service |
| `d11cab9` | T37 | dsp-service : pont databus 17.x→16.0.33 (`PcConnect`, VerificationCode/clipboard, notifications) + relais canal B `incallui_info` |
| `f78dcee` | T39 | serveur HTTP de fichiers PC (`engine/filehttp.py`) : 2001 download Range/HEAD, 1004 upload taille+MD5/anti-collision, 1006/1005, 2002/1005 annulation, intégration `DspEngine` + `docs/FILE-TRANSFER.md` |
| `2c5789c` | docs 19/12 | réglages validés 19/12 (ICE, 720x1568@30, image_quality, limite arrière-plan, auto-accept) + bilan final des lots A-H |
| `25cca91` | T53/T54 | correctifs cast du 19/12 soir : fermeture réelle de la session média sur erreur (`close_media=True`), auto-reprise miroir (3 s/10 s/30 s), plage de débit 1280x720 si fenêtre inconnue, cap qualité par palier (`window_width_cap`), mesure bitrate fiable, bruit logs (TIMESYNC 1 ligne/5 s, stderr adb) + docs |
| `d5731b7` | T55 | relecture vérificateur : escalade réelle 3/10/30 s (replanifiée après chaque essai, abandon après 3, compteur conservé à la reconnexion, reset sur 1re trame ou `/start_mirror`), plage de débit dérivée du palier de la cible (fenêtre 1920x1080 + cible 720 → 500..2000), `_handle_error` dédupliqué, `onCastEnd` supprimé si une autre session vit, `_shutdown` sur échec `_setup`, stop ciblé, logs TCP/UDP séparés ; odmf 118/118 |
| — | cycle de vie app PC (harnais 19/12 soir) | fermer la fenêtre → arrière-plan (tray + menu Ouvrir/Quitter), Quitter = `close_and_quit_program` → marqueur `OC_QUIT_MARKER` → arrêt groupé `run-lan.sh`, garde boucle `before-quit`, `--show`, `OC_TRAY=0`, cadre natif Linux (réduire/agrandir/fermer), `harness/lifecycle-selftest.sh` (25/25) |
| — | 19/12 nuit | paquetage DEB/RPM (`packaging/`), maj auto Gitea (`oconnect-update` + timer systemd), UI nettoyée (compte OPPO/cloud retirés), nettoyage dépôt (evidence/emulateur/stubs/outils reverse) + `README.md` racine |
| — | T31 | `src/rc-service` (35+2 routes) ; T27/T25/T26/T24 dans les commits antérieurs |
| — | T35 / T37 / T39 | intégrés (`3f3b27e` / `d11cab9` / `f78dcee`) — implémentés + selftests verts, validation réelle toujours à faire ; canal B 17.x toujours non ouvert par le tél pour `file_transfer` |

---

## 10. Renvois

- Relance et état de pause : `docs/PAUSE-2026-12-18.md` (section « État consolidé au soir »).
- Checklist de validation réelle + `tools/real-smoke.sh` : `docs/VALIDATION-REELLE.md`.
- Paquetage et mises à jour : `docs/PAQUETAGE.md`, `docs/MISE-A-JOUR.md`, `README.md` racine.
- Patchs harness et shas : `docs/HARNESS-REPORT-16.md`.
- Protocoles : `docs/KMS-PROTO.md`, `docs/FILE-TRANSFER.md`, `docs/RC-SERVICE.md`, `docs/START-MIRROR-17.md`,
  `docs/CAST-E2E.md`, `docs/ODMF-SINK-SPEC.md`, `docs/CONTRATS-DSP.md`.
- Reverse & livrables initiaux : `docs/livrables-2026-12-18/{matrice_1to1,win16_features,phone17_features,ui_map,cast_map,icdf_proto,oobkey_map,oobkey_client17,cast_e2e}.md`.
