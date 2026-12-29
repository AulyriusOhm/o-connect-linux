# Reste à faire — O+ Connect Linux

## Suite locale après les essais du 22/12

- [x] Consentement LAN : décision explicite Zenity et identifiant unique par demande. Le mode automatique est désormais un choix explicite, pas la valeur par défaut.
- [x] [FileService ICDF](ICDF-104.md) : aller-retour HTTP/2 gRPC en mémoire, avec droits limités à un fichier. Les 5 tests locaux ne prouvent pas la compatibilité avec le téléphone.
- [x] Décodage logiciel sélectionnable (`CAST_SOFTWARE_DECODE=1`) et activé dans les deux tests WebRTC. Le chemin matériel AMD reste à diagnostiquer.
- [x] [Tests locaux et CI](PAQUETAGE.md), signature RPM facultative et [signature du manifeste](MISE-A-JOUR.md) avec vérification si un trousseau système est configuré.
- [ ] Connecter le fournisseur à la session authentifiée 17.x, vérifier sur téléphone les transferts, les notifications, les appels et la reprise WebRTC. Voir §3.
- [ ] Avant publication : déployer les clés de confiance, vérifier les signatures de production, les droits de redistribution et l’installation sur systèmes vierges.

## Historique : validations du 22/12/2026

Coche `[x]` = fait et vérifié (selftests dépôt, sauf mention « réel » = téléphone).

## 1. Validé (pour mémoire)

- [x] EPI v10 / Capex : découverte, `AF ServiceConnection` accepté, canal ICDF établi
- [x] PTC `BLOCK-ACK` (frameType 1) : le téléphone passe `WAITING_FOR_BLOCK_ACK` → `IDLE`
- [x] Presse-papiers texte **tél → PC** et **PC → tél** (databus `Oplus_MacConnect` +
  `clipboard_state_first_time` / `clipboard_state_active` publiés sur `IcdfStatus Init`)
- [x] Connexion LAN 17.x de bout en bout (WLAN/SCP)
- [x] `engine.selftest` 307/307 après les correctifs (dont `DSP_KMS_LAYOUT`)
- [x] **Validation réelle 22/12 (OPPO 192.168.42.16)** :
  - presse-papiers sans `IcdfStatus Init` : états publiés à la connexion et au topic
    sync ; PC→tél `clipboard_data` `OC-CLIP-PC2PHONE-1514` collé dans Keep ;
    tél→PC copie Keep complète reçue en `clipboard_data` (`source=phone`) et
    relayée (`databus <- … Oplus_MacConnect -> 1 abonné`) ;
  - batterie `DataSyncMessage 15001` : `batteryInfo` 100 % rejoué sur databus et
    `/get_remote_device` (`batteryInfo.batteryLevel=100`) ;
  - clavier KMS : `DSP_KMS_LAYOUT=fr` (AZERTY), `/kms_text` `OK:AZZ123;,.!-=` exact
    dans Keep (majuscules/digits/ponctuation corrigés via touches physiques + Maj) ;
  - arrêt du cast `/stop_mirror` : 1 lien KMS fermé, clavier rendu au tél ;
    cast relancé → KMS cast reconnecté ;
  - C1 : `/stop_all_cast?params=IiI=` → 200 `closed=1` (avant 400) ;
  - M7 : `~/.local/state/oconnect/synergy_cert.pem` présent, wss 8080 à l'écoute ;
  - cast actif 2 min 21 s : 1re trame décodée après interaction tél, aucun
    `connection-state FAILED` / faux échec WebRTC ;
  - multi-device : second pair simulé `B2C3D4E5F607` (127.0.0.1) connecté en même
    temps que le téléphone réel ; `publish_message_to_device` ciblé livré à 1 seul
    destinataire ; fermeture du second laisse le téléphone réel connecté.

## 2. Déploiement / robustesse

- [x] **`DSP_CAPEX_PROFILES` par défaut dans le lanceur et le paquet** :
  `scripts/run-lan.sh` exporte `OC_CAPEX_PROFILES_DEFAULT` si la variable est absente
  (8 agents OAF : fileservice, clipboardservice, clipboardfileservice, inputservice,
  discovery) et `packaging/env` est installé en `/etc/oconnect/env`
  (conffile DEB / `%config(noreplace)` RPM). Plus besoin de `/tmp/oc_env.sh`.
- [x] **Correctifs reportés sous `/opt/oconnect`** (patch temporaire) : scripts, src,
  harness + shims, bin/oconnect-update, `/etc/oconnect/env`,
  `tools/oc_gst_bootstrap.sh` (désormais livré par le paquet) et
  `harness/app/cast-service/output/` (m13). `scripts/oc_gst_env.sh` retombe sur
  GStreamer système si le bootstrap est absent. Pile relancée avec les correctifs
  (0 traceback, 7236/8080 en écoute, sockets recréées).
- [x] **RPM reconstruit** : base 16.0.33 restaurée (`official/asar` reconstruit depuis
  l'app 16.0.33 de `/opt` par inversion des patches — `verify.js` OK ; base 17.100.10
  conservée dans `official/asar-17.100.10` ; `harness/app` 16.0.33). Bug du chemin
  avec espace corrigé dans le spec (`cp -a "%{oc_root}/."`).
  `bash packaging/build.sh --no-deb` → `dist/oconnect-16.0.33-1.x86_64.rpm`.
  DEB non reconstruit : `dpkg-deb` absent de cette machine (build `--no-deb`).
- [x] **Commiter** : fichiers modifiés (`src/**`, `scripts/**`, `packaging/**`,
  `harness/**`) + `docs/REVISION-BOGUES.md`, `docs/ghidra-17/`, ce fichier.
- [x] **Cas « base téléphone vierge »** : `clipboard_state_first_time` et
  `clipboard_state_active` sont publiés dès la connexion (`_on_session_ready`), à
  l'abonnement databus du téléphone (`on_topic_sync`) et sur `IcdfStatus Init`
  (`DspEngine._publish_clipboard_state`). Selftest engine +2 (307/307 avec DSP_KMS_LAYOUT).
  → revalidé en réel le 22/12 sans `IcdfStatus Init` (états publiés à la connexion
  et au topic sync ; PC→tél et tél→PC opérationnels).
- [x] **Test multi-device** : validé sur la pile vivante avec le téléphone réel
  (192.168.42.16) + second pair simulé `B2C3D4E5F607` (127.0.0.1) : deux sessions
  simultanées, publication ciblée isolée (1 destinataire), déconnexion du second
  sans impact sur le premier.

## 3. Fonctionnalités 17.x non implémentées — À FAIRE PLUS TARD

- [ ] **PRIORITÉ — ICDF gRPC canal 104 et `file_transfer` wss 8080** (à reprendre
  plus tard ; le téléphone 17.x n'ouvre ni le canal B wss 8080 ni de `1004`) :
  1. décoder/implémenter le **transport EPI `msgType 15`** (canal de service OAF :
     session/chiffrement/décompression, guidé par `docs/ghidra-17/README.md` §7
     et `docs/REVISION-BOGUES.md` — frames types 8/15 observées) ;
  2. raccorder le [fournisseur HTTP/2 gRPC local](ICDF-104.md) à ce canal + messages protobuf `Fileservice`
     (`FileInfo`, `FileData`, `FileResult`, `FileStatus`) et `ClipboardFileService`
     (`getUriContent`) sur le **canal 104** (`docs/livrables-2026-12-18/icdf_proto.md`) ;
  3. exposeur/provider PC `FileService` (`createFile`, `openFile`, `readFile`,
     `writeFile`, `deleteFile`) et `ClipboardFileService` ;
  4. tester le **transfert réel de fichiers** tél → PC (`1004`/écriture) et
     PC → tél (`2001`/lecture/écriture) sur l'OPPO 17.x ;
  5. sinon, débloquer `file_transfer` via le canal B `wss://<PC>:8080` (ouverture
     par le tél 17.x : découverte ONet/OAF/TLS) — ou basculer définitivement sur ICDF.
  Voir `docs/FILE-TRANSFER.md`, `docs/RESTE-A-FAIRE.md` §3.
- [x] **Explorateur de fichiers de l'UI** : `sendMsg` du shim n'est plus un no-op
  (`file.root`, `file.path.list`/`file.select.path`, `file.category.query`,
  `file.recently.list`, `app.permissions`, `init.capability.sync`, `file.list.search`
  → réponse `onMsg` au format CrossFile attendu par le main 16.0.33). Il expose
  l'arborescence locale du PC (`$HOME` par défaut, `NEON_BRIDGE_CROSSFILE_ROOT`),
  pas les fichiers du téléphone (ICDF requis). 8 vérifications shim (226/226).
  → rendu dans l'UI réelle à confirmer.
- [ ] `file_transfer` via canal B `wss://<PC>:8080` (le 17.x ne l'ouvre pas :
  découverte ONet/OAF/TLS) — ou basculer sur ICDF (voir priorité ci-dessus).
- [ ] **`oshareDownload` (1004)** : plus d'échec immédiat — le shim attend un `1004`
  entrant (résolution `TASK_SUCCESS`), annulable (`oshareCancelTask`) ou timeout typé
  (`TASK_FAILED`). Aucun flux 1004 réel tant qu'ICDF n'est pas implémenté.
- [x] **Miroir / cast** : C1 (`/stop_all_cast` params `IiI=`) → 200 `closed=1` ;
  M7 cert wss dans `~/.local/state/oconnect/` + wss 8080 à l'écoute ; cast actif
  2 min 21 s sans `connection-state FAILED` ni faux échec WebRTC (C2.1 vérifié en
  réel et selftest) ; C2.2 `_handle_error` journalise entrée + sortie sur
  `disconnected` (aucune erreur ICE déclenchée pendant la session réelle).
- [x] **KMS / clavier** : `DSP_KMS_LAYOUT=fr` + touches physiques/Maj ; frappe réelle
  `OK:AZZ123;,.!-=` exacte dans Keep ; `/stop_mirror` ferme le lien KMS et rend le
  clavier au tél ; relance cast → KMS reconnecté (re-armement).
- [x] **Batterie** : `DataSyncMessage 15001` rejoué (`batteryInfo` 100 %) →
  `/get_remote_device` à jour.
- [ ] `incallui_info` 17.x (dépend du canal B), notifications `SYNERGY_NOTIFICATION_ADD`
  (inscriptions rejouées après connexion, voir `CLIPBOARD-NOTIFS.md`), `VerificationCode` à vérifier sur flux réel.
- [ ] C2.2 : reproduire une vraie erreur ICE (`connection-state FAILED`) pour
  déclencher `_handle_error` en réel (instrumentation en place, selftest OK).
- [x] DEB 16.0.33-2 reconstruit avec `dpkg-deb` temporaire. Sous Electron 45.8.2 avec sandbox, `lifecycle-selftest.sh` (25/25, `wmctrl` temporaire) et `ui-cleanup-selftest.sh` (22/22) passent depuis les sources. Ces tests ne remplacent pas une installation sur système vierge.

## 4. Bogues mineurs (revue du 20/12, `docs/REVISION-BOGUES.md`)

- [x] **m1** `uncaughtException` : journalise puis sortie propre (`app.exit(1)` + filet
  `process.exit(1)` 200 ms), marqueur `ui-quit` écrit.
- [x] **m2** `HARNESS_REAL_NATIVE=1` : charge le vrai `.node` sans repli shim ;
  échec/absence → erreur explicite. Résolution `*.node` absent → shim JS
  (`Module._resolveFilename`) pour les paquets sans addon Windows.
- [x] **m3** `webRequest.onBeforeRequest` : chaînage des écouteurs (le blocage cloud
  n'est plus écrasé par un enregistrement ultérieur de l'app).
- [x] **m4** captures PNG : opt-in `OC_SHOTS=1` uniquement (plus de capture en
  production).
- [x] **m10** `run-lan.sh` : `--stop` avec `kill -KILL` après 5 s ; `--daemon` attend
  le pidfile réel (plus de course sur 3 s) ; trap `EXIT`/`TERM` limité au
  propriétaire du pidfile (l'ancien daemon ne tue plus la nouvelle pile).
- [x] **m11** `kill_scoped_electrons` : `SIGTERM` puis `SIGKILL` + nettoyage des
  keepalives orphelins `/bin/sleep 2147483647` ; keepalive harnais = boucle `sh`
  qui s'arrête avec Electron ; `phoneCast.exe` (shim) idem.
- [x] **m12** `DISPLAY` : plus de `:0` forcé sur session Wayland ; socket X11
  existante détectée, sinon avertissement si aucun DISPLAY.
- [x] **m13** dossier `harness/app/cast-service/output` créé (paquet, reset.sh,
  best-effort au démarrage du harnais).
- [x] **m15** `blockedRequest` : émet `'error'` (si écouteur) et respecte
  `opts.signal` / `abort()` / `destroy()`.
- [x] **m16** `uiCleanupInPage` : debounce 250 ms (au lieu de 80 ms), intervalle 5 s
  (au lieu de 1,2 s), pause si fenêtre cachée (`document.hidden`).
- [x] **m17** bruit `GUPnP / libnice` : filtre GLib dans cast-service
  (`silence_gupnp_noise`) qui retire les messages « Error creating GUPnP context /
  Failed to find IP of interface » et relaie les autres.
- [x] **M6 auto-accept** : décision = comportement conservé par défaut (nécessaire
  au flux 17.x `onConnectRequested`) mais plus silencieux : notification
  `notify-send` (+ journal nom/adresse) à chaque acceptation ; désactivable par
  `OC_LAN_AUTO_ACCEPT=0`, notification par `OC_AUTO_ACCEPT_NOTIFY=0`.

## 5. Hygiène / vérifications

- [x] Selftests rejoués (22/12) : engine 307/307, dsp 156/156, filetransfer 96/96,
  rc 68/68, odmf 118/118, cast ipc 54/54, media OK, e2e 58/58, trigger 35/35,
  update 297/297, shim 226/226, ui-cleanup 22/22, `verify.js` OK.
  `lifecycle-selftest.sh` non exécutable ici (`wmctrl` absent).
- [x] Selftest presse-papiers ajouté : publication `clipboard_state_first_time` /
  `clipboard_state_active` dès la connexion (sans `IcdfStatus Init`) puis
  republication sur `IcdfStatus Init` (`engine/selftest.py`, +2).
- [x] `/tmp` nettoyé : `oaf_clip_test*`, `oaf_auto*`, `ui_link*.xml`, `pcclip.txt`,
  `linker.apk`, `AF17.apk`, `OPSynergy17.apk`, `apk_scan/`, `af17_jadx/`,
  `opsyn_jadx/`, `main_connect4.log`, `oc_env.sh`, sockets/identités morts,
  dossiers `dsp-engine-selftest-*`.
- [x] Téléphone nettoyé après validation (23/12) : `stay_on_while_plugged_in`
  remis à 0, note de test Keep supprimée, `/sdcard/ui.xml` et
  `/data/local/tmp/phone_usb_ui.xml` supprimés, pile PC arrêtée (`oconnect stop`).
