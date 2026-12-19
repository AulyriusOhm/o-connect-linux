# HEYCAST-WFD-14 — récepteur 14.x (téléphone = source RTSP WFD, PC = sink)

Reverse de `Screencast.apk` (com.oplus.cast 14.0.004) et client PC associé, pour le
chemin cast de la génération 14.x (O+ Connect 14.10.90 / HeyCast) : quand le
téléphone ouvre son serveur RTSP après `start_mirror` (wss Synergy 8080).

## 1. Côté téléphone (preuves)

* `lib/arm64-v8a/libheycastcore.so` = fork de `android::WifiDisplaySource`
  (`WifiDisplaySource.cpp`, `PlaybackSession.cpp`, `VideoFormats.cpp`,
  `ANetworkSession`), JNI `RemoteDisplayNative` ; `com/oplus/cast/engine/impl/synergy/h.java`
  (`SynergyEngine`) construit `rtsp://<ip>:<port>` (port 7236, plage 7236..7238,
  log `New SynergyManager by port: 7236` / `createSgyMgrToStartMirror, DeviceType:
  SYNERGY_PC, Port: 7236`).
* Le serveur RTSP du téléphone est un **source WFD** : le PC est le **sink** (client
  RTSP), le téléphone écoute sur 7236 et pousse RTP/MPEG-TS.
* Chaîne déclenchante (côté téléphone) : wss `start_mirror` → `HeycastSdkWrapper:
  HeyCast startMirror` → `com.oplus.cast` `CastService.onAllowVideoRecord` →
  `SynergyEngine.startMirror` → `SynergyManager 7236` → RTSP.
* Constat 15:5x : le processus `com.oplus.cast` meurt/est arrêté après `startMirror`
  (aucun socket `:1C44`/7236 dans `/proc/net/tcp`), à débloquer côté tél (dialogue
  `RecordVideoPermissionActivity`, double `startMirror`) pour que 7236 reste en écoute.

## 2. Protocole RTSP WFD (chaînes du binaire)

Méthodes annoncées (`Public`) : `org.wfa.wfd1.0, SETUP, TEARDOWN, PLAY, PAUSE,
GET_PARAMETER, SET_PARAMETER, RECONFIG, SET_INPUT_FPS` ; `Require: org.wfa.wfd1.0`.

Séquence observée en live (fenêtres 16:05/16:09, logs tél #130 + sink `/tmp/wfd_armed_sink*.log`)
— **le source pilote tout**, le sink ne doit envoyer NI `GET_PARAMETER` NI `SET_PARAMETER`
(le téléphone répond `454 Session Not Found`, puis `onDisplayError 2` / teardown) :

1. `source -> sink` `OPTIONS * RTSP/1.0` (`CSeq: 1`, `Require: org.wfa.wfd1.0`) →
   sink `200` avec `Public` (sans `Session`)
2. `sink -> source` `OPTIONS * RTSP/1.0` (`CSeq: 1000`, `Require: org.wfa.wfd1.0`)
   → `200` : **half source-first**, la source reste muette 14 s (puis
   `-104 Connection reset by peer` / `onDisplayError 2`) tant qu'elle n'a pas reçu
   l'`OPTIONS *` du sink
3. `source -> sink` `GET_PARAMETER rtsp://localhost/wfd1.0` (`CSeq: 2`) dont le corps
   liste les **noms** `wfd_video_formats`, `wfd_audio_codecs`, `wfd_client_rtp_ports`,
   `wfd_uibc_capability` → sink `200 Content-Type: text/parameters` avec ses
   **valeurs** :
   `wfd_video_formats: 00 00 01 01 00000040 00000000 00000000 00 0000 0000 00 none none`,
   `wfd_audio_codecs: AAC 0000000F 00`, `wfd_client_rtp_ports: RTP/AVP/UDP;unicast <P> 0 mode=play`,
   `wfd_uibc_capability: input_category_list=GENERIC;generic_cap_list=Keyboard, Mouse, SingleTouch;hidc_cap_list=none;port=none`,
   `wfd_content_protection: none` (sinon `Sink doesn't report its aes key and iv`),
   `osc_rotates_with_content: true` (sinon `Sink doesn't report OSC ROTATES`),
   `osc_display_mode: mode=0;display=1080:2400;dpi=560;fps=30`,
   `wfd_videosize_capability: true;`, `wfd_standby_resume_capability: supported`.
   ⚠️ Le source réclame ces champs dans le log même s'il ne les liste pas dans le
   corps de son `GET_PARAMETER` → renvoyer **toutes** les capacités (pas de filtre par
   noms demandés). Corps vide ou absence de `wfd_client_rtp_ports` →
   `Sink doesn't report its choice of …` puis `onDisplayError 2`.
4. `source -> sink` `SET_PARAMETER rtsp://localhost/wfd1.0` (`CSeq: 3`) : le source
   renvoie les paramètres **négociés** (formats/audio/port RTP du sink renvoyés),
   `wfd_presentation_URL: rtsp://192.168.42.10/wfd1.0/streamid=0 none` (sans port :
   on reste sur la **même connexion TCP** 7236), sa propre `wfd_uibc_capability`
   (`input_category_list=GENERIC,HIDC;…;port=4321`) et `Rotation: 0` → sink `200`.
5. `source -> sink` `SET_PARAMETER` `CSeq: 4` `wfd_trigger_method: SETUP` → sink `200`
6. `sink -> source` `SETUP <wfd_presentation_URL>` avec
   `Transport: RTP/AVP/UDP;unicast;client_port=P-P+1` → `200` (`Transport:
   RTP/AVP/UDP;unicast;client_port=P-P+1;server_port=S-S+1`, `Session`)
7. `sink -> source` `PLAY <wfd_presentation_URL>` → `200`, RTP/MPEG-TS vers `P`

⚠️ Ne **jamais** envoyer `GET_PARAMETER`/`SET_PARAMETER`/`TEARDOWN` depuis le sink :
`GET_PARAMETER` → `454 Session Not Found` + `onDisplayError 2` (c'est ce qui tuait la
session) ; toute fermeture de socket ou exception côté sink → `onDisplayDisconnected`
→ `release rtsp port:7236` (fenêtre perdue). Le sink ne se ferme plus sur erreur.
CSeq du sink à partir de **1000** (le tél utilise 1/2/3/4) ; pas de `Session:` dans
les réponses M1/M2.

Paramètres vus dans le binaire :

| Paramètre | Rôle / exemple |
|---|---|
| `wfd_video_formats` | format WFD sink : `%02x 00 %02x %02x %08x %08x %08x 00 0000 0000 00 none none` (défaut utilisé par le sink : `00 00 01 01 00000040 00000000 00000000 00 0000 0000 00 none none`) |
| `wfd_audio_codecs` | `LPCM 00000002 00`, `AAC 00000001 00` |
| `wfd_client_rtp_ports` | `RTP/AVP/UDP;unicast <port> 0 mode=play` (le port du sink) |
| `wfd_presentation_URL` | `rtsp://<tel>/wfd1.0/streamid=0 none` |
| `wfd_uibc_capability` | `input_category_list=GENERIC,HIDC;generic_cap_list=SingleTouch, MultiTouch;hidc_cap_list=Keyboard/USB, Keyboard/BT;port=4321` |
| `wfd_codec_type` | `hevc` (HEVC supporté : `iccoa_support_hevc`, `reconfig codectype(0 avc 1 hevc)`) |
| `wfd_idr_request`, `wfd_trigger_method` | demandes de keyframe / trigger source |
| **fork** `wfd_pc_display_mode`, `wfd_car_display_mode`, `osc_display_mode`, `wfd_videosize_capability` | le source exige que le sink les rapporte en M4 (logs « Sink doesn't report … ») ; valeurs du M3 du source réémises telles quelles par le sink |

Transports acceptés : `RTP/AVP/UDP;unicast;client_port=%d-%d;server_port=%d-%d`
(et TCP interleaved, non implémenté ici). Média : RTP/MPEG-TS (H.264/HEVC).

## 3. Implémentation PC (sink)

* `src/cast-service/heycast/wfd_sink.py` — client RTSP (asyncio) + décodage :
  répond à `OPTIONS` + `GET_PARAMETER` du source (capacités en valeurs), attend le
  `SET_PARAMETER` négocié du source (`wfd_presentation_URL`), attend le trigger
  `SET_PARAMETER wfd_trigger_method: SETUP`, puis `SETUP → PLAY` sur la même
  connexion (jamais de `TEARDOWN`/fermeture sur erreur), puis
  `--transport udp|tcp|auto` : UDP (`RTP/AVP/UDP;unicast;client_port=P-P+1`) ou
  **TCP interleaved** (`RTP/AVP/TCP;interleaved=0-1`, trames `$ <ch> <len16> <RTP>`
  poussées dans `appsrc ! rtpmp2tdepay` ; le mode TCP évite `createUDPSession` de
  `RTPSender`), `auto` = UDP puis interleaved si SETUP non 200 ; `--request-idr SEC`
  envoie `SET_PARAMETER wfd_idr_request: 1` après PLAY (source :
  `onSetParameterRequest` → `PlaybackSession::requestIDRFrame`).
* **Flux réel capturé** (16:27, `SETUP` UDP 200 : `session=1804289383;timeout=30`,
  `server_port=26466-26467`, `rotation=0` ; `PLAY` 200) : RTP/MPEG-TS pt=33,
  **H.264 (+ AAC ADTS)**, PAT/PMT PID 0x1000, vidéo 0x1011, audio 0x1100.
  Le segment de 2,5 s capturé ne porte **ni SPS ni PPS** (IDR `65` sans config) :
  l'encodeur logiciel de l'émulateur n'applique pas `prepend-sps-pps-to-idr-frames`
  → demander un IDR (`wfd_idr_request`) ou attendre l'IDR suivant avant de décoder.
  GStreamer :
  `udpsrc caps=application/x-rtp,media=video,clock-rate=90000,encoding-name=MP2T`
  `! rtpmp2tdepay ! tsdemux` → branche élémentaire (`h265parse`/`h264parse` →
  `libde265dec`/`openh264dec` → `glupload ! glcolorconvert ! glimagesink`, ou
  `fakesink` sans affichage via `media.pipeline.sink_chain`). CSeq base 1000,
  `--connect-timeout` pour un sink pré-armé (retry TCP, jamais de connect+close),
  `--video-format`/`--audio-codecs` règlent les capacités annoncées en M2.
* **Preuve hors ligne que le flux réel décode avec SPS/PPS** : ES réel extrait de
  `/tmp/wfd_stream.ts` (PID 0x1011 : 1 IDR + 9 slices = 1 image 1280x720 à ~0,3 fps
  en TCG) + SPS/PPS Baseline injectés (`67 42 c0 20 8c 68 05 00 5b a0 1e 11 08 d4` /
  `68 ce 3c 80`, IDR `65 b8 00 04…` identique à celui du tél) →
  `tsdemux → build_elementary_branch("H264","fake")` (vah264dec matériel) décode
  **4 buffers 1280x720** ; `avdec_h264`/`openh264dec`/`vah264dec` acceptent tous.
  Côté tél `Converter::initEncoder` (0x94150–0x94194) : `AMediaCodec_configure` OK →
  `cbz w21, 0x941d4` saute le flag `[Converter+0x88]` « prepend SPS/PPS manuel » ;
  NOP sur ce `cbz` (APK castfix, offset 10727796) force le préfixe CSD aux IDR.
* **Audio AAC** : le sink monte aussi la piste AAC-ADTS (PID 0x1100) :
  `aacparse ! avdec_aac ! audioconvert ! audioresample ! <sink>` (`--audio auto|fake|none`,
  gain par défaut `pulsesink`/`pipewiresink`/`autoaudiosink`, `fakesink` en `--sink fake` ;
  `WFD_SINK_AUDIO=0` dans l'env du spawn équivaut à `--audio none`).
  Sinks ajoutés dynamiquement (`pad-added`) sur pipeline déjà PLAYING : `async=false`
  obligatoire (dans `media.pipeline.build_elementary_branch` et `build_audio_branch`),
  sinon le préroll d'un second pad bloque le muxage (`tsdemux` stall).
* **Fin de session** : `run()` rend la main dès que la connexion RTSP du source se
  ferme (`_closed`) ou que le bus émet EOS (`_eos`) — le sink auto-lancé par
  dsp-service sort donc aussitôt (log `[wfd] session terminée (eos=…, rtsp_ferme=…,
  N trames vidéo, M trames audio)`), ce qui permet au `start_mirror` suivant de
  relancer un récepteur neuf (sinon `_launch_wfd_sink` verrait « déjà en cours »
  jusqu'à l'expiration du `--timeout` 3600 s).
* `src/cast-service/heycast/ts_inspect.py` : inspecte une capture MPEG-TS
  (`python3 src/cast-service/heycast/ts_inspect.py /tmp/wfd_stream.ts --decode`) :
  PMT/flux (H264/H265/AAC), comptage NAL (IDR/slice/SPS/PPS), présence SPS/PPS,
  décodage par les branches du sink (vidéo : frames + résolution + décodeur ;
  audio : `audio_frames`, `audio_codec`). Sur la capture réelle 16:42 :
  `decode: {frames: 14, 1080x2400, audio_frames: 56, audio_codec: AAC}`.
* `src/cast-service/heycast/wfd_source.py` — faux source WFD local pour les tests
  (pilote tout : `OPTIONS`, `GET_PARAMETER` noms, `SET_PARAMETER` négocié + URL +
  `Rotation: 0`, trigger `wfd_trigger_method: SETUP`, répond `454` à tout
  `GET_PARAMETER`/`SET_PARAMETER` du sink, RTP/MP2T d'une capture H.265, modes UDP
  et TCP interleaved).
* `src/cast-service/heycast/selftest.py` — **33/33** (transports UDP et TCP
  interleaved, vidéo H.265 + audio AAC) : ordre exact du source réel, capacités sink complètes en M2 (dont
  `wfd_content_protection: none`, `osc_rotates_with_content: true`), pas de Session
  en M1/M2, CSeq ≥ 1000, aucun GET_PARAMETER/SET_PARAMETER/TEARDOWN du sink,
  `SETUP client_port` / `interleaved`, H.265 1272x2772 et AAC décodés ; faux source
  H.265 + AAC (`audiotestsrc ! avenc_aac`).

Usage contre le vrai téléphone (dès que 7236 écoute sur le tél) :

```console
$ source scripts/oc_gst_env.sh
$ python3 src/cast-service/heycast/wfd_sink.py --host 192.168.42.10 --port 7236
[wfd] connecté 192.168.42.10:7236, port RTP local 44004
[wfd] << OPTIONS cseq=1
[wfd] << GET_PARAMETER cseq=2 noms=[…] -> capacités sink (4)
[wfd] >> GET_PARAMETER rtsp://localhost/wfd1.0 -> 200
[wfd] SET_PARAMETER (M4) : …
[wfd] >> SET_PARAMETER rtsp://localhost/wfd1.0 -> 200
[wfd] trigger SETUP reçu du source
[wfd] >> SETUP rtsp://192.168.42.10:7236/wfd1.0/streamid=0 -> 200
[wfd] >> PLAY … -> 200
[wfd] branche H265 montée
[wfd] PREMIÈRE TRAME DÉCODÉE 1272x2772 (H265)
```

**SETUP → 403 Forbidden** (reverse `onSetupRequest` / `PlaybackSession::init` /
`RTPSender::initAsync`, 0xac3c0 / 0x9a18c / 0x8ff70) : l'URL (`rtsp://…/wfd1.0/streamid=0`
attendue `startsWith("rtsp://")` + `endsWith("/wfd1.0/streamid=0")`) invalide → 404 ; un
Transport invalide → 461 ; sinon échec de `PlaybackSession::init` → **403** (404 si -2). `init` = `setupPacketizer` puis `MediaSender::initAsync` → `RTPSender::initAsync(
client-ip, client_port, mode)` (mode 2 = UDP → `ANetworkSession::createUDPSession(
port local aléatoire 1024..65536, client-ip, client_port)`, 100 tentatives puis
`E/RTPSender: create rtp Session 100 times failed.` → -38). Le logcat tél (tags
`RTPSender`, `MediaSender`, `NetworkSession`, `PlaybackSession`, `WifiDisplaySource`)
donne la cause exacte à l'instant du 403.

## 4. Intégration et reste à valider

1. **Réel validé (16:27 et 16:39)** : le téléphone patché SPS/PPS (deux NOPs : `cbz`
   0x94174 et garde `tbz bit1` 0x95e5c) envoie `SET_PARAMETER` puis répond `200` au
   `SETUP` UDP (`session=1804289383;timeout=30`, `rotation=0`) et au `PLAY` ; flux
   RTP/MPEG-TS pt=33, **H.264 1080x2400 (SPS/PPS + IDR) + AAC-ADTS**. Captures :
   `/tmp/wfd_stream.ts` (625 852 o, 1003 paquets RTP) → `ts_inspect.py --decode` :
   `nal: {SPS:1, PPS:1, IDR:1, slice:15}` `sps_pps: True`
   `decode: {frames: 16, width: 1080, height: 2400, decoder: vah264dec, errors: []}`.
2. **Lancement automatique** : `dsp-service` (`engine/wfd.py` + `DspEngine`
   `_on_wss_start_mirror`) lance `heycast/wfd_sink.py` dès le `start_mirror` du wss
   Synergy : `WFD_SINK_HOST` (défaut 1re entrée de `DSP_ANNOUNCE_TARGETS`), `WFD_SINK_PORT`
   (7236), `WFD_SINK_RENDER` (auto|gl|wayland|fake), `WFD_SINK_TRANSPORT` (auto),
   `WFD_SINK_CONNECT_TIMEOUT` (60 s, pré-armé), `WFD_SINK_TIMEOUT` (3600 s),
   `WFD_SINK_ENABLE=0` pour désactiver ; un seul récepteur à la fois (`stop()` le
   termine). `engine.selftest` : **87/87**.
3. Reste : audio (AAC ADTS du PID 0x1100 non traité, vidéo seule) ; affichage dans
   l'UI officielle 16.0.33 (le rendu passe par `glimagesink` du sink, pas par le
   `cast-service` ODMF 17.x qui garde son 7236 local) ; cadence réelle ~0,3 fps en TCG
   (encodeur logiciel de l'émulateur).

## 5. Relance tout-en-un (`scripts/oc-emulator-up.sh`) — script retiré du dépôt (19/12)

> **Nettoyage du 19/12** : `scripts/oc-emulator-up.sh` et les APK `tools/emulator/*`
> (`AccessoryFramework-eth0-signed.apk`, `ptctrigger.apk`, `debug.keystore`, ~63 Mo) ont été
> retirés du dépôt. Section conservée pour mémoire (procédure émulateur 14.x) ; la pile PC se
> lance désormais par `./scripts/run-lan.sh` (ou `oconnect` avec les paquets).

Émulateur ColorOS 16 (`192.168.42.10:5555`) + pile PC, de zéro jusqu'au miroir affiché :

```console
$ ./scripts/oc-emulator-up.sh              # répare l'émulateur si besoin, démarre la pile PC
                                           # si absente, trigger PTC + cast, attend la 1re trame
$ ./scripts/oc-emulator-up.sh --check      # diagnostic seul (AF patché-eth0/STOCK/ABSENT, versions, patchs, helper)
$ ./scripts/oc-emulator-up.sh --restart-cast   # tue le récepteur WFD et refait une session
$ ./scripts/run-lan.sh --stop              # arrêt de la pile PC
```

Idempotent : si un miroir est déjà actif (`wfd_sink` + fenêtre « OpenGL renderer » > 1x1),
le script sort 0 sans rien toucher. La preuve attendue est `[wfd] PREMIÈRE TRAME DÉCODÉE
1080x2400 (H264)` dans `/tmp/oc-lan/dsp-service.log` et la fenêtre 1920x1134.

État 14.x que le script vérifie/restaure (validé 2026-12-17 20:07 ; **AF patché eth0 signé +
retry PTC validés en réel à 23:57** : SCP → EPI AUTH_CONFIRM → CAPEX → TL →
`SESSION-CONNECTEE` → `connect_callback onConnected` → l'UI O+ Connect affiche 一加 15T
connecté) :

| Élément | Valeur attendue | Panne / réparation |
|---|---|---|
| `com.heytap.accessory` | AF **patché eth0 signé v3** (AndroidMultiLanServer/LanDiscover sur eth0), md5 `99158fb877cbf9667879841f4cb78240`, 65 680 211 o, `tools/emulator/AccessoryFramework-eth0-signed.apk` (**APK retiré du dépôt le 19/12**) monté en bind `/data/local/tmp/AF-eth0.apk` → `/my_stock/priv-app/AccessoryFramework/AccessoryFramework.apk` (`chmod 644`, `chcon u:object_r:system_file:s0`), scanné par PMS | le script compare le md5 du fichier **visible** à `99158fb8…` ; si absent/stock/corrompu : `umount -l`, push (si md5 tél ≠), `mount --bind`, `chmod 644`, `chcon u:object_r:system_file:s0`, `rm -f /data/system/package_cache/*/AccessoryFramework-*`, `kill -9 $(pidof system_server)`, attendre `pm path com.heytap.accessory` puis re-vérifier le md5. **Ne plus jamais restaurer l'AF stock GSI** (16.12.30, md5 `5435393718850a7b982bb2fa4fa56dfc`) : sans le patch eth0, `LanDiscover` émet le `QUERY` sur `wlan0` `10.99.0.2` et le PC ne reçoit rien (LAN PTC cassé). Le bind ne survit pas au reboot de l'émulateur → le script le repose. Une install en `/data/app` (signée debug) crashe `PantaConnectApplication` (`SecurityException`) : ne pas le faire. |
| `com.oplus.linker` | 14.10.90 (OPSynergy) | un bind 17.x sur `/system/system_ext/priv-app/OPSynergy/OPSynergy.apk` → `--check` échoue avec le message explicite |
| `com.oplus.cast` | 14.0.004 | idem |
| `Screencast.apk` | patché SPS/PPS, md5 `31860f3c9e87dcbda9e2cde6af8d6e25`, monté en bind sur `/system/system_ext/priv-app/Screencast/Screencast.apk` | mount bind **perdu au reboot de l'émulateur** → le script le repose (`/data/local/tmp/castfix/Screencast_patched.apk`) |
| plugin pcc | patché tour 18 (`dev.trigger.near`), md5 `b08805ed4c59c390b222a756dcfcb016`, dans `ShadowPluginManager/.../plugin-pcconnection...apk` (`/data/local/tmp/pcc_plugin_patched4.apk`) | persiste en `/data` ; remplacement + purge `oat/` si diff |
| helper `dev.swarm.ptc.trig` | installé (`tools/emulator/ptctrigger.apk`, **APK retiré du dépôt le 19/12**) | `pm install -r` si absent ; `settings put secure authentication_state 1` |
| `PROJECT_MEDIA` | `appops set com.oplus.cast|com.oplus.linker|com.android.shell PROJECT_MEDIA allow` | consentement MediaProjection auto-accepté |
| pile PC | `dsp-service` (10150/10152/8080), `cast-service` (7236), Electron 16.0.33 | `./scripts/run-lan.sh --daemon` si le pidfile `/tmp/oc-lan/dsp-service.pid` est mort |

Trigger utilisé par le script (extras historiques, `tools/phone-trigger/run.sh` absent du dépôt) : broadcast
`dev.swarm.ptc.trig.TRIGGER` (`--ei duration 15000 --ei holdMs 3600000 --es connect global
--es connectType WLAN`), **relancé avec retry** tant qu'aucune ligne `SESSION-CONNECTEE` /
`connect_callback onConnected` n'apparaît dans `/tmp/oc-lan/dsp-service.log` depuis le début
du script (max `OC_PTC_TRIES=4` essais, `OC_PTC_WAIT=18` s d'attente chacun) — la 1re
tentative échoue en auth EPI (`-2110` côté téléphone), la 2e réussit. Une fois PTC connecté,
~8 s après (`OC_CAST_DELAY`) : `am startservice -n
com.oplus.linker/.synergy.castengine.engine.pc.PcCastEngineService -a dev.trigger.near
--es OAFBackGroundScanRemoteIP 192.168.42.1 --es OAFBackGroundScanRemoteMAC
AABBCCDDEEFF --es OAFBackGroundScanDeviceID 9F0928687F48 --ei OAFBackGroundScanDeviceType 6
--es OAFBackGroundScanKSCDeviceName DeepPurple`, puis attente de la `PREMIÈRE TRAME
DÉCODÉE` (60 s max, `OC_WAIT`).

Note : la session miroir survit à la fin du hold du helper (la connexion RTSP est tenue par
`com.oplus.cast`/`com.oplus.linker`) ; si un `start_mirror` arrive alors que le récepteur est
encore engagé, dsp-service journalise `[wfd] récepteur déjà en cours, pas de relance` —
c'est normal (utiliser `--restart-cast` pour repartir d'une session neuve).
