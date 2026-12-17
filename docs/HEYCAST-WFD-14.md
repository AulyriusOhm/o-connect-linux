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

Séquence observée en live (relevé @apk-reverse #120 : **le source parle en premier**,
le sink doit répondre par des **valeurs**, pas par une liste de noms) :

1. `source -> sink` `OPTIONS * RTSP/1.0` (`Require: org.wfa.wfd1.0`) — le sink répond
   `200` avec `Public`
2. `source -> sink` `GET_PARAMETER rtsp://localhost/wfd1.0` dont le corps liste les
   **noms** `wfd_video_formats`, `wfd_audio_codecs`, `wfd_client_rtp_ports`,
   `wfd_uibc_capability` — le sink répond `200 Content-Type: text/parameters` avec
   ses **valeurs** (capacités). Toute fermeture/erreur ici = `onDisplayError 2` /
   tear-down côté téléphone (`com.oplus.cast` meurt).
3. `sink -> source` `GET_PARAMETER rtsp://localhost/wfd1.0` (mêmes noms) → 200
   `wfd_video_formats`, `wfd_audio_codecs`, `wfd_presentation_URL`, modes fork…
4. `sink -> source` `SET_PARAMETER rtsp://localhost/wfd1.0` (M4, `Content-Type:
   text/parameters`) → choix du sink + `wfd_presentation_URL` +
   `wfd_trigger_method: SETUP`
5. `source -> sink` `SET_PARAMETER` `wfd_trigger_method: SETUP` (trigger, acquitté)
6. `sink -> source` `SETUP <wfd_presentation_URL>` avec
   `Transport: RTP/AVP/UDP;unicast;client_port=P-P+1`
7. `sink -> source` `PLAY <wfd_presentation_URL>` → RTP/MPEG-TS (`video/mp2ts`)
   vers `P`
8. `GET_PARAMETER` périodiques (keepalive) ; `TEARDOWN` à la fin

Le sink ne renvoie pas `OPTIONS` si le source a déjà parlé (fallback M1 sortant si le
source reste silencieux > 1 s).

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
  répond d'abord à `OPTIONS` + `GET_PARAMETER` du source (capacités en valeurs),
  puis `GET_PARAMETER(M3) → SET_PARAMETER(M4) → SETUP → PLAY`, puis
  `udpsrc caps=application/x-rtp,media=video,clock-rate=90000,encoding-name=MP2T`
  `! rtpmp2tdepay ! tsdemux` → branche élémentaire (`h265parse`/`h264parse` →
  `libde265dec`/`openh264dec` → `glupload ! glcolorconvert ! glimagesink`, ou
  `fakesink` sans affichage via `media.pipeline.sink_chain`). Journalise chaque
  échange RTSP et les paramètres M3 du source ; `--video-format`, `--audio-codecs`,
  `--extra CLE:VALEUR` permettent d'ajuster le M4 sans redéployer.
* `src/cast-service/heycast/wfd_source.py` — faux source WFD local pour les tests
  (parle en premier : `OPTIONS` + `GET_PARAMETER` noms, trigger SETUP, exigence des
  modes fork en M4, RTP/MP2T d'une capture H.265).
* `src/cast-service/heycast/selftest.py` — **14/14** : ordre exact du source réel,
  capacités sink en valeurs, M4 avec les choix exigés, port UDP annoncé,
  `SETUP client_port`, H.265 1272x2772 décodé.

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

## 4. Reste à valider en réel

1. Obtenir un `:1C44` en écoute sur le tél (cast 14.x sans double `startMirror` ni
   mort de `com.oplus.cast`) puis lancer `wfd_sink.py` ; le log M3 donne les valeurs
   exactes (`wfd_video_formats`, modes fork) à réémettre en M4 si le fork diffère.
2. Intégration : lancer le sink depuis `dsp-service` (ou un sidecar) sur `start_mirror`
   du wss ; il n'y a pas de lien avec le `cast-service` ODMF 17.x (7236 local).
3. Audio non traité (piste vidéo seule pour l'instant) ; transport TCP interleaved non
   implémenté (UDP attendu par défaut).
