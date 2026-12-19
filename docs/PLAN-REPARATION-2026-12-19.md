# Plan de réparation — O+ Connect Linux × téléphone ColorOS 17.x (état 19/12 00:20)

## 1. Ce qui marche déjà (validé en réel sur CPH2791)

| Brique | État | Commit |
|---|---|---|
| Découverte LAN (SDP), SCP/UKEY2/SYNC, hello, EPI/TL, databus | OK | session en cours |
| Miroir H265 1272×2772 dans fenêtre 330×720 | OK par phases | T45/T46 |
| Clavier PC→tél (KMS cast, VK → uinput : texte, BackSpace, Entrée…) | OK | 8c10bf7 |
| Ré-armement du canal clavier KMS quand le tél le coupe | OK | 6d5f5a6 / 39db28f |
| Tactile/souris : pointeur KMS refusé par le tél (verrou « pliant ») → repli adb USB (tap/swipe/scroll) | OK | b4d1ddf / f20802b |
| Audio tél→PC (bus OPUS séparé T48, 50 trames/s) | OK | 2a6e8b1 |
| Plafond de débit 500..2000 kbps (calcul comme l'officiel : fenêtre, pas résolution native) | OK | de28f55 / 0d48943 |
| UI officielle sans fermeture/relance toutes les 3 min (`HARNESS_EXIT_MS=0`) | OK | 9543425 |

## 2. Problèmes ouverts (ce qui reste à réparer)

### P1 — L'ICE n'est pas stable (cause n°1 des glitchs et des arrêts)
- Mesures : `ice-connection-state` oscille `connected ↔ checking` toutes les ~2 s et tombe en `failed` (état 4) après 8-10 bascules ; STUN public coupé n'a rien changé (`stun=`). Candidats encore annoncés : IPv6, TCP, srflx.
- Conséquences : pertes de paquets à chaque bascule → artefacts, puis arrêt complet du flux (frames figées, `fps=0`).
- À faire :
  1. Instrumenter une session réelle avec `GST_DEBUG=webrtcbin:6,libnice:6` → identifier ce qui déclenche `checking`/`failed` (consent freshness ? STUN auxquels le tél ne répond pas ? bascule de pair ?).
  2. **Filtrer les candidats locaux à l'offre** : ne garder que l'IPv4 LAN UDP (supprimer IPv6/TCP/relay) — un candidat inutile qui « passe » puis échoue suffit à faire basculer l'ICE. Vérifier ce que l'UI/le binaire officiel annonce.
  3. Comparer les propriétés webrtcbin avec l'officiel : `ice-transport-policy`, keepalive/consent, `bundle-policy` (déjà `max-bundle`).
  4. Option de repli : forcer/figer la paire ICE retenue (ou couper les checks de consentement côté libnice) si le tél ne répond pas aux STUN.
- Validation : session 10 min → bascules ICE ≤ 1, aucune `failed`, `dropped=0`.

### P2 — Latence qui grandit (10 → 17 → 30 s en une session)
- Le retard suit la durée : c'est un tampon qui s'accumule, pas un délai fixe.
- À faire :
  1. Outil de mesure automatique : afficher l'heure/seconde sur le tél (ou photo) et comparer capture tél (adb) vs capture de la fenêtre miroir (xwd) → chiffrer le retard à T+10s / T+30s / T+60s.
  2. Mettre des compteurs par étage : paquets reçus (RTP) vs buffers décodés (vah265dec) vs affichés (glimagesink) → localiser l'étage qui enfle.
  3. Candidats à examiner : tampon interne webrtcbin (propriété `latency`), absence de `rtpjitterbuffer` (réordonnancement/retransmission), `vah265dec` (surface pool / output delay), resynchronisation PTS sur des rafales post-bascule ICE.
  4. Correctif selon le résultat : `webrtcbin latency` basse, `rtpjitterbuffer latency=0`, vah265dec low-latency, éventuellement demander 30 i/s au lieu de 60.
  5. Test A/B : `SET_PARAMETER` 720×1568@30 au lieu de 1272×2772@60 → si la latence chute, c'est le décodeur/le débit ; sinon c'est le tampon transport.

### P3 — Glitchs visuels (artefacts, images corrompues)
- Lié à P1 (paquets perdus) + absence de réparation : vérifier l'offre SDP → si elle ne contient pas `a=rtcp-fb:96 nack` / `nack pli` / `ccm fir` (retransmission + demande d'image clé), les pertes ne sont jamais réparées.
- À faire :
  1. Ajouter `rtcp-fb nack/pli` (et RTX si supporté) à l'offre ; activer NACK sur webrtcbin.
  2. Demander une keyframe (`request_keyframe`) dès qu'une perte est détectée / après une bascule ICE.
  3. Tester un décodage logiciel (libde265 / avdec_h265) vs VAAPI pour discriminer décodeur vs transport.
  4. Vérifier le format couleur (NV12/P010) et `glcolorconvert` (l'utilisateur a vu des zones vertes parfois).
- Validation : 5 min de mouvement (vidéo TikTok) sans artefact.

### P4 — Le flux s'arrête quand l'app O+ Connect n'est plus au premier plan
- Observé : app → arrière-plan → `fps` tombe à 1 puis 0, `bitrate=0`, l'image reste figée sur la dernière vue.
- À faire :
  1. Déterminer si c'est un comportement du tél (capture liée à l'activité de l'app) ou du PC. Si le tél : documenter (limite), ou chercher une capture « écran » indépendante de l'app (VirtualDisplay / service).
  2. Si côté PC : maintenir la session/capture active (rien à changer côté tél).
- Validation : miroir en direct sur l'écran d'accueil puis dans une app vidéo (TikTok) au premier plan ; et hors app si possible.

### P5 — Audio : revalidation après P1/P2
- T48 validé (3572 trames) mais coupé avec le transport. Après P1 : vérifier continuité 10 min, latence audio, volume, et que le miroir ne coupe pas le son.
- Réglages : `audio_output_source=0` (REMOTE) — garder l'offre audio séparée (bus ONLY_AUDIO).

### P6 — Robustesse et exploitation
- Ré-armement KMS cast : passer de 5 essais à un réarmement illimité avec backoff (1 s → 5 s → 15 s), + watchdog périodique (si session active et cast non connecté).
- Auto-accept : sortir du script `/tmp/autoaccept.py` et l'intégrer à la pile (service) pour qu'une session ne dépende plus d'un job manuel.
- Lancer « normal » en un script : pile + UI sans timeout (`HARNESS_EXIT_MS=0`) + auto-accept, au lieu du mode harnais de test.
- Repli pointeur adb : détecter `adb` absent/débranché proprement ; le documenter (USB seulement).
- Vérifier la reconnexion après `ICE failed` : redémarrer le miroir automatiquement quand le transport tombe.

### P7 — Qualité d'image et réglages utilisateur
- L'UI officielle envoie `image_quality` (`auto`/HD/SD) — notre cast-service l'ignore : le prendre en compte (choisir la résolution cible / fps).
- Exposer un réglage simple « basse définition / fluidité » (720p, 30 i/s) pour les liens Wi-Fi lents.
- `SET_PARAMETER` fps : 60 par défaut aujourd'hui ; envisager 30 si P2 reste sensible.

### P8 — Documentation & non-régression
- Mettre à jour `docs/CONTROLE-PC-TEL-17.md`, `docs/CAST-E2E.md`, `docs/ODMF-SINK-SPEC.md` avec : filtre de candidats, plage de débit par fenêtre, audio 2 bus, ré-armements.
- Tests : odmf (91), e2e (58), média, engine (255), dsp (156) à chaque lot ; test réel de 10 min en fin de chaque lot.

## 3. Ordre conseillé et critères de sortie

1. **Lot A — ICE stable** (P1, P3) : c'est le prérequis. Sortie : 10 min, 0 bascule, 0 `failed`, 0 artefact.
2. **Lot B — Latence** (P2) : sortie : retard < 500 ms sur 10 min (mesure horloge), débit 2 Mbps, dropped=0.
3. **Lot C — Transformations d'arrière-plan** (P4) : sortie : le miroir suit l'écran quelle que soit l'app au premier plan (ou limite documentée).
4. **Lot D — Audio + robustesse** (P5, P6) : sortie : audio continu 10 min, ré-armement/reprise auto après coupure, lancement « normal » documenté.
5. **Lot E — Qualité/réglages + doc** (P7, P8) : sortie : réglage fluidité utilisable, doc à jour, tous les tests verts.

## 4. Ce qu'il faut pour démarrer le lot A
- Le tél branché (adb `DEMO000000000001`) + une session miroir active (app O+ Connect au premier plan).
- Un log GStreamer debug de 3-4 minutes : `GST_DEBUG=webrtcbin:6,libnice:6` sur le cast-service, + `docs/` pour comparer avec les captures officielles.
- Rien à faire côté utilisateur pendant ce temps (l'auto-accept est armé, le tél peut rester branché).

## 5. Reprise (état au 19/12 ~00:25)

- Code : master = `075f0ba` (ce plan) ; commits de la veille : `8c10bf7`, `b4d1ddf`, `f20802b`, `6d5f5a6`, `39db28f`, `de28f55`, `0d48943`, `2a6e8b1` (T48 audio), `d737ccd` (STUN param).
- Pile PC lancée en daemon (mode stable) :
  `CAST_STUN_SERVER= HARNESS_EXIT_MS=0 OC_LAN_HOST_IP=192.168.1.29 OC_LAN_PHONE_IP=192.168.1.18 ./scripts/run-lan.sh --daemon`
  `./scripts/run-lan.sh --stop` pour arrêter.
- Auto-accept manuel (à relancer si expiré) : `python3 -u /tmp/autoaccept.py 3600` en fond.
- Tél : CPH2791 brancé USB, série `DEMO000000000001` ; app `com.oplus.linker` (Connexion d'appareils / O+ Connect) à rouvrir sur le tél → page PC → Connecter.
- Test à lancer en premier (lot A) : session active + `GST_DEBUG=webrtcbin:6,libnice:6` sur le cast-service, 3-4 min, puis analyser les bascules `ice-connection-state` / `failed`.
- Tâches : Lots A..H enregistrés dans le todo de la session (statut pending).

## 6. Avancement 19/12 (reprise 15:30)

### Fait — Lot A, étape 1 : plus de bascules ICE (commit c9ec06f)
- Cause mesurée : le téléphone 17.x annonce 5 candidats ICE (192.168.1.18 ×2, 172.30.193.167, 172.18.11.218, 127.0.0.1, + IPv6) ; le PC (controlling) testait toutes ces paires → timeouts et bascules `connected ↔ completed` (13-14 en 30 s).
- Correctif : `sdp.is_useful_remote_candidate()` + filtre dans `GstMediaSession._add_remote_candidate` (IPv4 UDP host/srflx, même /24 que `CAST_SERVER_IP`/`DSP_LOCAL_IP`).
- Mesure après correctif (session 15:51-15:54) : `ice_bascules = 3` au démarrage (checking→connected→completed) puis **plus aucune bascule** ; selftests 52/52 + 58/58 + média OK.
- Découverte annexe : le téléphone coupe le Wi-Fi seul (`Wi-Fi is disabled` constaté à 15:49) → plus aucune QUERY SDP, `DeepPurple` « hors ligne » dans l'app ; réactivé par `adb shell svc wifi enable`.

### Reste — la vidéo s'arrête ~60-70 s après la connexion (session 15:54)
- 15:54:46 `onConnected` ; vidéo OK jusqu'à ~15:55:55 (734 frames), puis **plus aucun paquet vidéo** (les logs libnice ne montrent que des paquets ~40 o = audio) alors que l'ICE reste `completed` (aucun `failed`) et que l'audio continue (50 trames/s).
- `GStreamer-CRITICAL gst_event_new_gap: assertion GST_CLOCK_TIME_IS_VALID (timestamp) failed` au moment de l'arrêt (à corriger, mais pas la cause).
- Après fermeture du panneau O+ Connect (retour page PC) et swipes sur le tél : la vidéo ne reprend pas.
- Piste suivante : côté tél (logcat app 17.x / ScreenRecord) voir si c'est l'app qui arrête la capture vidéo après ~60 s d'écran immobile ou quand on quitte l'onglet Multi-Screen Connect ; sinon vérifier le pipeline vidéo (gap/rtpjitterbuffer) après reprise.
- Logs utiles : `/tmp/oc-lan/cast-service.log` (à `NICE_DEBUG=all G_MESSAGES_DEBUG=all` pour libnice — très volumineux, ~2 Mo/s, ne pas laisser tourner).

### Constat 16:23 (session 16:21, avec filtre candidats + srflx écarté)
- ICE stable : 3 bascules au démarrage, aucun `failed` sur 2 min (le filtre distant a bien réglé le transport).
- Vidéo : ~780 frames décodées (~17 i/s, `dropped=0`), puis **arrêt du décodage à ~50 s** alors que le téléphone continue d'émettre ~3500-5000 paquets/s (~700 Ko/s, ~200 o/paquet, ~5,6 Mbps — bien au-dessus du `b=AS:2000`).
- Le socket ICE vidéo du PC **drop 400-900 paquets/s** (`RcvbufErrors` cumulés > 819k) ; le PC n'émet presque rien (12 p/s : ni NACK massif, ni PLI demandant une image clé).
- `bitrate=0kbps` dans MEDIA STATS (calcul à revoir), `SET_PARAMETER 1272x2772@60` toujours envoyé (repli), `audio_frames` continu (50/s).
- Pistes : (a) pourquoi le tél sur-émet (~5,6 Mbps) malgré `b=AS:2000` ; (b) pourquoi le socket lit moins vite qu'il ne reçoit (drops) ; (c) demander une keyframe (PLI) quand le décodage s'arrête ; (d) `gst_event_new_gap` GStreamer-CRITICAL au moment de l'arrêt.

### Résolu 16:42 — cause racine du gel vidéo = résolution/fps demandés trop hauts
- `SET_PARAMETER` partait sur la résolution native **1272x2772@60** (repli) → le tél encodait **~5,6 Mbps** (il ne respecte pas `b=AS:2000`), socket ICE du PC saturé (`RcvbufErrors` 400-900/s), décodage figé après ~50 s.
- Correctif (commit `3f14421`) : repli par défaut **720x1568@30** (même ratio portrait, palier « 720p- ») ; `CAST_FALLBACK_WIDTH/HEIGHT` et `CAST_DEFAULT_FPS` restent surchargeables.
- Mesures après correctif (pile relancée, tél reconnecté par adb) :
  - 720x1568@30 : ~1 470-1 610 kbps, 30 i/s, `dropped` 0-1, audio 50 trames/s, **6 min sans gel** ; `udp` 232 p/s, `RcvbufErrors` 0.
  - 900x1960@30 (test) : ~1 660-1 860 kbps, 30 i/s, `dropped` 1, stable 2 min+, `RcvbufErrors` 0 → exploitable via `CAST_FALLBACK_WIDTH=900 CAST_FALLBACK_HEIGHT=1960`.
  - ICE : 2-3 bascules au démarrage puis plus aucune sur toute la session ; aucun `failed`.
  - Latence : le changement d'onglet sur le tél apparaît dans la fenêtre miroir en < 0,3 s (mesure capture X11, biaisée en faveur du haut par le temps de lancement d'`adb`).
- Tests : media OK, IPC 52/52, odmf 91/91, e2e 58/58.
- Reste : Lot D (l'app tél doit rester au premier plan — comportement du tél), `bitrate=0kbps` intermittent dans MEDIA STATS, `gst_event_new_gap` GStreamer-CRITICAL, Lot F (robustesse/auto-accept dans la pile), image_quality (Lot G).

## 7. Bilan final 19/12 17:05

| Lot | État | Preuve |
|---|---|---|
| A — ICE stable | ✅ | filtre candidats distants + srflx écarté : 2-3 bascules au démarrage, 0 `failed`, sessions de 2 à 10 min |
| B — latence | ✅ | 720x1568@30 → ~1,5 Mbps, aucun tampon ; changement d'écran visible < 0,3 s |
| C — glitchs | ✅ | 0 drop (`dropped=0`, `RcvbufErrors=0`) ; `gst_event_new_gap` disparu avec la saturation |
| D — arrière-plan | ⚠️ limite tél | l'app tél réduit à 1 i/s hors premier plan et ne rétablit pas (SET_PARAMETER à chaud inefficace) — documenté (CONTROLE-PC-TEL-17 §9) |
| E — audio T48 | ✅ | 50 trames/s continu sur toutes les sessions stables |
| F — robustesse | ✅ | auto-accept intégré à run-lan (`--stop`), ré-armement KMS illimité + backoff, `HARNESS_EXIT_MS=0` défaut ; reprise ICE auto non implémentée (reconnexion manuelle côté app) |
| G — qualité | ✅ | cible 720x1568@30 par défaut, `image_quality` plafonne (auto/720→720, 1080→1080x2354, 1440→1440x3136) ; 1080 testé : ~2,9 Mbps → drops (plage 2000), garder 720 en LAN |
| H — doc & non-régression | ✅ | `CONTROLE-PC-TEL-17.md` §9 ; tests : media OK, IPC 52/52, odmf 91/91, e2e 58/58, engine 255/255, dsp 156/156, rc 68/68 |

Commits du jour : `c9ec06f` (filtre ICE distant), `5ca53f3` (srflx), `3f14421`
(cible 720x1568@30), `6e5110f` (lot F+G), `d4db4a7`/`5a7d59a`/`5dbbfa3` (docs).

## 8. Correctifs du 19/12 soir (audit)

Audit du 19/12 (pile cast-service encore active, log `/tmp/oc-lan/cast-service.log`) : la session média ne se fermait pas réellement sur erreur, le miroir ne reprenait pas seul après échec ICE, la plage de débit retombait à 10 000 kbps quand la fenêtre était inconnue (17:11:40), `bitrate=0kbps` apparaissait par intermittence dans MEDIA STATS, le log TIMESYNC était noyé (21 065 lignes) et l'échec `adb code 1` (17:29:39) ne disait pas pourquoi.

- **Fermeture réelle de la session média sur erreur** : `_handle_error` ferme désormais le média (`close_media=True`) ; `_handle_audio_error` ferme la seule session média audio (le bus vidéo reste intact).
- **Reprise auto du miroir** après échec ICE, lien perdu ou `MediaSession` impossible : `SignalingServer.schedule_restart` — 3 tentatives espacées de 3 s / 10 s / 30 s, ré-échelonnées après chaque essai (replanification depuis `_fire_restart`) puis abandon. Le compteur est conservé à travers une reconnexion (un échec rapide enchaîne sur la tentative suivante) et remis à zéro sur la première trame décodée (`onCastSuccess`) ou un `/start_mirror` manuel ; une nouvelle session annule l'essai en attente. Elle est annulée par `/stop_mirror`, `/stop_all_cast`, `REMOTE_DISCONNECT`, `/start_mirror` ou l'arrêt du service. Le trigger de relance passe par `synergy_trigger.notify_start_mirror`, injecté depuis `main.py`. Désactivation : `CAST_AUTO_RESTART=0` ; délais surchargeables : `CAST_RESTART_DELAYS="3,10,30"`.
- **Plage de débit** : dérivée du palier de la largeur cible (`quality.tier_window_for_width` : cible 720 → 1280x720 → 500..2000 kbps ; cible 1080 → palier 1080p), et `1280x720` dès que `main_window_bounds` est inconnue — corrige le `10 000 kbps` du 17:11:40 ainsi que le cas fenêtre 1920x1080 + cible 720.
- **Qualité** : la largeur cible est plafonnée par le palier de la fenêtre (`quality.window_width_cap`) en plus d'`image_quality` (`auto`/720 → 720 ; 1080 → 1080 seulement si la fenêtre le soutient, sinon 720).
- **Mesure bitrate** : max `bytes-received` agrégé, horodatage à la réception, intervalle < 0,25 s ignoré — fin du `bitrate=0kbps` intermittent.
- **Bruit** : log TIMESYNC limité à 1 ligne / 5 s (UDP et trames TCP ; erreurs toujours journalisées) ; `emulator_trigger` remonte le code et la dernière ligne stderr d'`adb` en cas d'échec (timeout inchangé, non bloquant).

Relecture indépendante (`verifier`) : 2 défauts corrigés dans T55 `d5731b7` (escalade réelle de la reprise, plage de débit dérivée de la cible) + points mineurs ; odmf 118/118, ipc 52/52, e2e 58/58, trigger 35/35, engine 255/255, dsp 156/156, filetransfer 96/96, rc 68/68, shim 215/215, media VERDICT OK.

Ces correctifs sont couverts par les selftests mais **n'ont pas encore été rejoués sur le téléphone** : validation réelle à refaire (session 10 min, coupure volontaire → reprise auto du miroir).

---

## 9. Cycle de vie de l'app PC (19/12 soir)

L'app PC officielle 16.0.33 tourne sous Electron/harnais (`harness/harness-main.js`) ; le cycle de vie est traité côté harnais, sans patcher le bundle officiel :

- **Fermer la fenêtre (X)** = arrière-plan : le handler officiel fait `preventDefault()+hide()` (conservé), l'app reste vivante, le miroir en cours continue ; une icône tray « O+ Connect » (`resources/assets/icon/iconNew.png`) porte un menu **Ouvrir O+ Connect** (réaffiche la fenêtre) / **Quitter O+ Connect** et un clic sur l'icône réaffiche la fenêtre.
- **Quitter** (menu tray, ou bouton Quitter de l'UI qui envoie déjà `close_and_quit_program`) = nettoyage officiel puis sortie : le harnais émet `ipc_main_event` `close_and_quit_program` (sender = `webContents` de la fenêtre principale, à défaut un sender factice), garde un watchdog de 8 s (sortie directe + enfants tués) et écrit le marqueur `OC_QUIT_MARKER` (`quit pid=<pid> code=<code> <ISO>`). `run-lan.sh` lit ce marqueur et fait l'**arrêt groupé** de la pile (cast-service, dsp-service, rc-service, auto-accept, Electron, sockets), au premier plan comme en `--daemon`.
- **Garde boucle `before-quit`** : ≥ 2 `before-quit` en 1,5 s (`app.quit()` officiel qui boucle quand le hash vaut `#/`) → sortie directe (`app.exit(0)` + `process.exit(0)` après 1 s).
- **`--show`** (`./scripts/run-lan.sh --show`) : si l'UI vivante est cachée, lance une 2e instance bornée (12 s) ; l'app officielle single-instance réaffiche la fenêtre via `second-instance`.
- **Env** : `OC_TRAY=0` désactive l'icône tray ; `OC_QUIT_MARKER` surcharge le chemin du marqueur (défaut `$LOG_DIR/ui-quit`, supprimé par `stop_all`) ; `OC_TEST_CLOSE_MS` / `OC_TEST_QUIT_MS` sont des hooks de test (fermeture / Quitter programmés).
- **Cadre natif Linux** : le bundle officiel crée la fenêtre principale sans cadre (`frame: false`, `titleBarStyle: hiddenInset`) → aucun bouton réduire/agrandir/fermer. Le harnais force `frame: true` + `useContentSize` sur la seule option marquée `--window-type=main` (proxy `electron`/`BrowserWindow` via `Module._load`) : barre de titre native avec boutons du WM (réduire = minimise, agrandir = maximise/restaure + double-clic barre, fermer = arrière-plan/tray), zone cliente 1252×710 conservée, fenêtres auxiliaires toujours sans cadre, `OC_NATIVE_FRAME=0` pour revenir à l'ancien rendu. Validé en isolé sur profil connecté (maximize 1920×1134, minimize Iconic, close → process vivant + fenêtre cachée, `_MOTIF_WM_HINTS` décorations=1, `_NET_FRAME_EXTENTS` haut=37).
- **Test isolé** : `bash harness/lifecycle-selftest.sh` (5 tests, sans téléphone ni services : fermer → hide+tray puis Quitter → marqueur code 0 ; Quitter seul ; `OC_TRAY=0` ; second-instance réaffiche le primaire caché ; cadre natif `_MOTIF_WM_HINTS`) — 25 vérifications vertes.
- **Limites** : l'icône tray dépend du DE (GNOME avec `ubuntu-appindicators` : OK ici ; sans indicateur, fermer la fenêtre laisse l'app sans icône → utiliser `OC_TRAY=0` et `--show`, ou le bouton Quitter de l'UI) ; le `TypeError` de la mini-fenêtre au nettoyage officiel reste journalisé sans effet ; à revalider sur la pile live après redémarrage `./scripts/run-lan.sh --stop && ./scripts/run-lan.sh --daemon`.
