# CAST-E2E — chaîne cast-service bout-en-bout (T9)

Validation de la chaîne réelle `cast-service` côté PC sans téléphone physique :

```
/start_mirror (castipc) -> SET_PARAMETER 1272x2772@60 -> auth ECDH -> PairSuccess
  -> offre WebRTC (max-bundle) -> réponse du téléphone -> décodage H265
  -> glimagesink + autoaudiosink -> onCastSuccess / onCastEnd (cast_callback)
```

## 1. Correctif course d'identité (cast-service ↔ dsp-service)

Constat : `cast-service` n'est spawné par le harnais (`phoneCast.exe`) qu'au moment
du cast ; `dsp-service` publie `rsp_odmf_key` (qui porte `odmf_auth_info` lu dans
`/tmp/oplus-cast-identity.json`) dès `phone_start_mirror`. Si le fichier n'est pas
encore écrit, `cast_sequence` abandonnait (`CastConfigError`) et le cast ne démarrait
jamais.

Correctifs (complémentaires, sans changer le protocole) :

| Où | Quoi |
|---|---|
| `src/cast-service/main.py` | `publish_identity()` écrit **atomiquement** (`tmp` + `os.replace`, 0600) et n'est appelée qu'**après** `server.start()` (port 7236 lié) et **avant** `cast_service_enable` : la présence du fichier garantit que la signalisation accepte déjà le téléphone. Si une nouvelle paire de clés est créée (`.pem` absent), l'ancienne publication est supprimée avant le bind. |
| `src/dsp-service/engine/cast.py` | `wait_identity()` : `cast_sequence` attend le fichier jusqu'à `CAST_IDENTITY_WAIT` (défaut **2 s**, `0` = aucune attente), polling 50 ms, puis échoue comme avant (`CAST ABANDONNE ... introuvable`, rien n'est publié). |

Conséquence pour le lancement réel (@pc-run) : si le téléphone déclenche le cast
(`phone_start_mirror`) avant que l'UI PC n'ait lancé `cast-service` (elle ne le
spawné qu'au clic « cast » via `phoneCast.exe`), augmenter `CAST_IDENTITY_WAIT`
(ex. `10`) dans l'environnement de `dsp-service` : la séquence attend alors le
démarrage de `cast-service` au lieu d'abandonner. Rien à pré-lancer côté pile PC
(un `cast-service` pré-lancé entrerait en conflit avec le `spawn` officiel : le
second échouerait et l'UI verrait `PROCESS_EXIT`).

## 2. Bind / sockets / affichage

* Défauts vérifiés par test : `CAST_SIGNALING_HOST=0.0.0.0`, `CAST_SIGNALING_PORT=7236`,
  identité publiée `/tmp/oplus-cast-identity.json`, IPC `/tmp/oplus-cast-ipc`,
  événements `/tmp/oplus-cast-event` (aucun bind `127.0.0.1` en production).
* `server_ip` de `CastParams` = `CAST_SERVER_IP` sinon l'IP locale de `dsp-service`
  (`DSP_LOCAL_IP`) : sur la LAN d'émulation, forcer `DSP_LOCAL_IP=192.168.42.1`
  (la détection par route par défaut peut choisir une autre interface).
* Affichage : `media.pipeline._display_available()` sonde maintenant le **serveur**
  (`$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY` ou `/tmp/.X11-unix/X<n>` déduit de `DISPLAY`)
  au lieu de la seule variable d'environnement : un `DISPLAY` mort retombe sur
  `fakesink` (le miroir reste valide, pas de `onCastFailed`). `CAST_MEDIA_SINK`
  (`auto|gl|wayland|fake`) règle le choix dans `cast-service`.
* Audio : `rtpopusdepay ! opusdec ! audioconvert ! audioresample ! autoaudiosink`.
* Validé en réel sur l'hôte (`DISPLAY=:0`, PipeWire/Pulse) :
  `glimagesink` (chaîne `glupload ! glcolorconvert ! glimagesink`) et
  `autoaudiosink` décodent respectivement H265 1272x2772 et OPUS, sans crash.

## 3. Preuves reproductibles

```
source scripts/oc_gst_env.sh
python3 src/cast-service/odmf/selftest.py     # 91/91
python3 src/cast-service/ipc/selftest.py      # 52/52
python3 src/cast-service/media/selftest.py    # VERDICT: OK (glimagesink + autoaudiosink)
python3 src/cast-service/selftest_e2e.py      # 58/58, faux téléphone complet (2 bus)
cd src/dsp-service && python3 -m engine.selftest && python3 selftest.py
```

`src/cast-service/selftest_e2e.py` lance le vrai `cast-service` (`python3 -m main 1 0`)
avec des sockets dans un dossier temporaire et joue le téléphone : `cast_service_enable`
(t avec identité déjà publiée), `/start_mirror` (forme officielle `?scope=1&params=<b64>}}`,
24 clés dont les 11 auparavant ignorées), deux sockets ODMF loopback (bus vidéo 8 chiffres,
bus audio 13 chiffres), auth ECDH, `PairRequest`/`PairSuccess`, contrôle de l'offre
(`a=group:BUNDLE video0`, `m=video` à l'écoute port 9, `recvonly`, `H265`, `b=AS:10000` +
`x-google-min/max-bitrate`, pas de `m=audio` ni de `rtcp-mux-only`), **seconde offre audio
seule sur le bus audio** (`a=group:BUNDLE audio0`, `m=audio 9`, `recvonly`, `OPUS/48000/2`,
sans plage vidéo), `SET_PARAMETER` 1272x2772@60,
`TimeSyncServer`, candidats ICE (host IPv4 LAN + srflx seulement : IPv6/TCP filtrés et
journalisés, `192.168.42.1` s'il est porté par l'hôte), réponses WebRTC du faux téléphone
sur les deux bus (webrtcbin `sendonly`, VRAI flux H.265 de capture sur le bus vidéo + OPUS
sur le bus audio), décodage PC (`première trame décodée (1272x2772)` + `première trame audio
décodée (OPUS -> PCM)`), branches vidéo et audio (`glimagesink` et `autoaudiosink`, sink
`auto` ; `--sink fake` pour un runner sans écran), lignes `MEDIA STATS` (frames/fps/bitrate
et `audio_frames > 0`), compteurs de bascules ICE, événement `onCastSuccess` sur la
socket d'événements, routes chaudes `/change_welt_auto_hide`, `/change_show_front_windows` ->
`onShowFrontWindows`, `/change_audio_output` -> `onAudioOutputChanged`, `REMOTE_DISCONNECT`
-> `onCastEnd`, `/stop_all_cast` -> 0 session, arrêt SIGTERM code 0.

L'audio OPUS réel côté PC est couvert par `selftest_e2e.py` (offre audio seule + décodage
OPUS sur le bus audio) et par `media/selftest.py` (mode combiné opt-in). Le téléphone 17.x
refuse `m=audio` sur le bus vidéo (`REMOTE_DISCONNECT` « Source Release » ~100 ms après
ON_ALLOW, §8) : depuis T48, l'audio passe par le second bus ODMF (`ONLY_AUDIO`) et non plus
par un `m=audio` ajouté à l'offre vidéo.

Port de signalisation : 7236 sur `127.0.0.1` s'il est libre, sinon port éphémère
(la pile réelle n'est jamais perturbée ; forçable par `E2E_FAKE_PHONE_PORT`, ex.
`E2E_FAKE_PHONE_PORT=17236` si la pile de @pc-run tourne et peut lancer un cast
pendant le test).

## 4. Déclenchement automatique du cast côté PC (vérifié dans l'officiel 16.0.33)

Aucun clic dans l'UI PC n'est nécessaire : `phone_start_mirror` publié par le téléphone
suffit. Chaîne prouvée dans `official/asar/background.js` :

1. `DatabusManager.topicMacReceived` (≈ offset 632716) : `on_topic_received` sur
   `Oplus_MacConnect` avec `key = phone_start_mirror` → `emit(PHONE_START_MIRROR, value)`
   (le shim `neon-bridge` déballe déjà `databus_callback` en `on_topic_received`
   `{topic_name, topic_message}`).
2. Handler `PHONE_START_MIRROR` (≈ 186061) : garde `CastAbility >= 1000` puis `ge(e)`
   (log `phoneStartMirror start params = …`) → `I.a(t)` où `I = n(83)` et le module 83
   exporte `a → z` (son handler `castStart`) → `z(t)` (log `castStart obj:…`).
3. `z` → `G(e, Y)` : `O.start("cast")` spawne `phoneCast.exe` (cast-service), s'abonne à
   `cast_callback`, attend `cast_service_enable` (20 × 500 ms), puis `Y(e)` :
   `GET /start_mirror?scope=1&params=<base64>}}` sur `/tmp/oplus-cast-ipc`.
4. En parallèle `dsp-service` (même message reçu en TL) publie `rsp_odmf_key`
   (`cast_sequence`) ; le téléphone ouvre 7236 après son consentement MediaProjection.

Points à vérifier dans les logs pendant le run réel : `on_topic_received callback`
(key `phone_start_mirror`), `phoneStartMirror have common cast ability`,
`castStart obj:`, `processPath info = …/phoneCast.exe`, `cast_service_enable`,
`start http request: startMirror`, puis côté cast-service `/start_mirror`, `New
connection` ×2, `AUTH SUCCESS`, `PAIRED`, `SET_PARAMETER 1272x2772@60`, `SDP offer`,
`première trame décodée (1272x2772) -> onCastSuccess`.

## 5. Câblage UI officielle ↔ dsp-service : `connect_callback` manquant (constat 15:20)

Pour que l'UI 16.0.33 affiche « connecté » et accepte le cast, elle attend un
événement **`connect_callback`** sur `/tmp/oplus-dsp-event` (pas seulement
`databus_callback`/`onAgentFound`). Preuve dans `official/asar/background.js` :

* `BRIDGE_EVENT.CONNECT_CALLBACK = "connect_callback"` (≈ offset 50515) ;
* main : `subscribe(CONNECT_CALLBACK, async n => { t=JSON.parse(n); Ne(t,e); ... })`
  (≈ 176013), log `connect callback success message111` ;
* `Ne(e)` (≈ 186650, log `callbackRes is: …`) attend `{event, data}` avec
  `event ∈ {onConnectRequested, onConnected, onDisconnected, onError}` ; champs lus :
  `data.device_id`, `data.device_name`, `data.device_type`, `data.device_address`,
  `data.is_same_account`, `data.connect_type`. `onConnected` remplit
  `ae.connectCallbackInfo = e.data` et `G.set("CurrentConnectedDevice", device_id)`.

Conséquence si absent (état actuel) : `ae.connectCallbackInfo` reste `undefined` ;
`ge(e)` (handler `PHONE_START_MIRROR`) fait `ae.connectCallbackInfo.device_type` →
TypeError, et l'UI n'affiche jamais la carte « connecté ».

Côté shim `harness/shims/neon-bridge/events.js` : `connect_callback` est déjà dans
`DSP_IDS` et un événement `{"event":"connect_callback","msg":"{…}"}` est transmis
sans transformation au `subscribe('connect_callback')` officiel (le `msg` peut être
l'objet `{event,data}` sérialisé). Il ne manque que l'émission côté `dsp-service` :
`engine/__init__.py` n'émet aujourd'hui que `databus`, `agent_found`, `agent_lost`,
`peer_info` (et `main.py:handle_engine_event` ne connaît que ces quatre noms).

Implémentation (intégrée à master `eecf991`, cherry-pick de `a4f7f42`) :
* `engine/epi.py` `_notify_session_ready` appelé quand la session TL/databus est prête
  (`qcqs` + `peer_id` + topic sync) → `engine/__init__.py` `_on_session_ready` émet
  `on_event("connect", {"event": "onConnected", "data": {"device_id": <mOnetId TL>,
  "device_name": <mDeviceName TL>, "device_type": 1, "device_address": peer_ip,
  "is_same_account": DSP_SAME_ACCOUNT, "connect_type": 8, "lan_ip": peer_ip}})` ;
* `ipc/events.py` : `connect_callback` ajouté au vocabulaire (`EVENTS`, 11) +
  `connect_callback(event, data)` validé (`CONNECT_EVENTS`) ; `main.py:handle_engine_event`
  route `connect` → `events.connect_callback` (ligne `{"event":"connect_callback",
  "msg":"{\"event\":\"onConnected\",\"data\":{…}}"}`) ;
* fermeture de session → `onDisconnected` (mêmes champs) ;
* testé : dsp 85/85 (`connect_callback` de bout en bout via la socket d'événements),
  engine 76/76 (`onConnected` à la session TL + `onDisconnected` à la fermeture),
  shim neon-bridge 75/75 (chaîne JSON livrée au main).

Second prérequis UI du chemin cast : `SWITCH_STATUS` (`Oplus_MacConnect` key
`switchStatus`) alimente `ae.CastAbility` ; le handler `PHONE_START_MIRROR` exige
`ae.CastAbility >= 1000` (sinon `phoneStartMirror have no cast ability`). Dans le run
réel 15:09–15:11 le téléphone n'a envoyé aucun message databus (`0` ligne
`CAST RECV`, pas de `switchStatus`) ; hors téléphone 17.x, pour un test on peut
émettre ce `databus_callback` (`Oplus_MacConnect`, `switchStatus`) depuis dsp-service.

## 6. cast-service permanent + connexion directe du téléphone (`f0f65be`)

Quand `run-lan.sh` laisse le cast-service d'amorçage actif (0.0.0.0:7236 en permanence)
et qu'un téléphone se connecte directement après `rsp_odmf_key` sans `/start_mirror` :

* `CAST_DEFAULT_WIDTH` / `CAST_DEFAULT_HEIGHT` (défaut `0`) donnent la cible
  `SET_PARAMETER` + la plage de débit quand `/start_mirror` n'a pas été appelé
  (ex. `CAST_DEFAULT_WIDTH=1272 CAST_DEFAULT_HEIGHT=2772` dans l'env de run-lan.sh).
  Sans cible, `SET_PARAMETER 0x0` n'est **pas** envoyé (log « SET_PARAMETER non envoyé :
  résolution inconnue »), la plage de débit n'est pas imposée et l'offre part quand même.

⚠️ Double instance avec l'UI officielle 16.0.33 : sur `phone_start_mirror`, `z()` →
`G()` → `O.start("cast")` spawne `phoneCast.exe` ; si l'instance permanente tient déjà
`/tmp/oplus-cast-event`, la 2e instance échoue (`EventBus._unlink_stale` → RuntimeError,
code 1) et l'officiel voit son processus enfant sortir :
`wacthEvent` `on exit` → `U(0)` (`castScreenStatusChanged(0)`) + `emit(PROCESS_EXIT)` →
`DatabusManager` publie `cast_exit` au téléphone sur `Oplus_MacConnect` (`process.exit`).
Le flux UI-driven (téléphone 17.x qui publie `phone_start_mirror`) peut donc être cassé
par l'instance permanente. Contournement proposé pour le lanceur `phoneCast.exe`
généré par run-lan.sh : si un cast-service répond déjà sur la socket IPC, rester vivant
au lieu de lancer une 2e instance (l'UI recevra `cast_service_enable` rejoué par
`EventBus._on_subscriber` et enverra `/start_mirror` à l'instance existante) :

```bash
#!/usr/bin/env bash
if [ -S /tmp/oplus-cast-ipc ] && python3 -c 'import socket,sys;\
 s=socket.socket(socket.AF_UNIX);s.settimeout(0.2);s.connect("/tmp/oplus-cast-ipc")' 2>/dev/null; then
  exec sleep infinity   # instance déjà active : processus vivant pour l'UI
fi
cd "$(dirname "$0")/../../../../src/cast-service" && exec python3 -m main "$@"
```

## 7. Reste à faire en réel (hors périmètre T9)

1. @pc-run : une fois la découverte LAN PTC + la connexion SCP/EPI/TL établies, il
   suffit que le téléphone publie `phone_start_mirror` (tuile/panneau) : le PC spawne
   cast-service et appelle `/start_mirror` tout seul (§4). `DSP_LOCAL_IP=192.168.42.1`
   et `DSP_DEVICE_TYPE=6` déjà posés par `scripts/run-lan.sh`.
2. Vérifier côté téléphone : consentement MediaProjection accordé, `virtualDisplay`
   non nul, puis réception du flux (cf. `docs/ETAT-CAST.md`).
3. Chemin 14.x (téléphone serveur RTSP WFD après wss `start_mirror`) :
   `docs/HEYCAST-WFD-14.md` + `src/cast-service/heycast/wfd_sink.py` (sink RTSP +
   décodage, selftest 10/10). Au 15:5x le téléphone n'a aucun `:1C44`/7236 en
   écoute : le processus `com.oplus.cast` s'arrête après `startMirror` (à corriger
   côté tél) ; lancer `wfd_sink.py --host 192.168.42.10 --port 7236` dès qu'il écoute.

## 8. T44 — offre vidéo seule par défaut (le téléphone 17.x refuse `m=audio`)

Run réel du 2026-12-18 19:21 (tél CPH2791 17.20.11, `RecordVideoPermissionActivity`
accepté → `screen_record_authorize allow_value=2` → PC répond `0` → 2 sockets ODMF
7236, `AUTH SUCCESS` ×2, `PAIRED`, `SET_PARAMETER 1272x2772@60`, offre SDP avec
`a=group:BUNDLE audio0 video1`, `m=audio` OPUS + `m=video` `bundle-only`, candidats
ICE) : le téléphone envoie `REMOTE_DISCONNECT {"error":"Source Release"}` ~25–45 ms
après l'offre, sans `SDP answer`. Même résultat aux tentatives 19:16 (avec/sans
`/start_mirror`) ; le run 10:48 qui avait produit `SDP answer reçu (929 o)` et
`première trame décodée` était en offre **vidéo seule** (`make_media_session` forçait
`video_only=True` avant `ed33177`).

Cause : le moteur ODMF/libortc du téléphone refuse `m=audio` sur le chemin PC_CAST
(et, la vidéo étant `bundle-only`, le transport RTCP mux casse : `MEDIA_FAILED` /
`SIG_LOCAL_LOST` → `OdmfManager.b0` envoie « Source Release »). Correctif :
`ControlConfig.wants_video_only()` et `config.make_media_session` repassent à
**vidéo seule par défaut** (`a=group:BUNDLE video0`, `m=video 9`, pas de `m=audio`,
vidéo non `bundle-only`). `CAST_VIDEO_ONLY=0` réactive `m=audio` + `m=video` pour un
futur téléphone qui l'accepterait (hors Extended Display et hors sortie téléphone).
`media/selftest.py` garde la preuve du décodage OPUS dans ce mode opt-in ;
`selftest_e2e.py` vérifie l'offre et la réponse **vidéo seule** par défaut.


## 9. T45 — fenêtre du miroir 17.x : portrait, redimensionnable, non étirée

Constat de départ : la fenêtre X nommée `Lecteur vidéo` (1130x709) n'est **pas** le
miroir. Preuve dans `official/asar/background.js` : `m("preload_video","",null)` crée
au démarrage de l'UI une `BrowserWindow` cachée (`show:false`, `#/prewindows`,
`FM_VIDEO_WINDOW_TITLE` = « Lecteur vidéo ») ; `startOpenVideo` avec `ratio:null`
fixe `p=1130`, `C=709`. Elle n'est jamais montrée par le cast. Le miroir 17.x réel
était la fenêtre X11 autonome créée par `glimagesink` (titre `OpenGL renderer`,
1920x1134, maximisée par le WM) : `force-aspect-ratio=true` y letterboxait le flux
1272x2772 dans un cadre paysage immense.

Correctif (`src/cast-service/media/window.py`, `media/session.py`, `config.py`,
`odmf/signaling.py`) :

* `GstMediaSession` reçoit la cible `/start_mirror` (`window_size` = `phone_width`x
  `phone_height`, sinon repli 1272x2772) et, au premier pad vidéo, crée une
  `MirrorWindow` Gtk3 X11 : titre exact **`O+ Connect mirror`** (ASCII, classe
  `oplus-cast-mirror`/`O+ Connect`), taille initiale portrait (1272x2772 -> 330x720,
  hauteur 720 plafonnée à 80 % de la zone de travail), `WM_NORMAL_HINTS` aspect
  min=max = ratio vidéo + taille mini, redimensionnable par le WM.
* L'XID de cette fenêtre est passé au `glimagesink` via
  `GstVideo.VideoOverlay.set_window_handle` (+ `handle_events`) **avant** l'ajout de
  la branche au pipeline ; `force-aspect-ratio=true` reste actif (aucune déformation
  même si un outil force une taille hors ratio). Le ratio est recalé sur les
  dimensions réelles de la première trame décodée si elles diffèrent de la cible.
* `GST_GL_WINDOW=x11` est posé avant `Gst.init` quand `DISPLAY` existe sans override
  (le handle XID exige le backend GL X11 ; `scripts/run-lan.sh` le force déjà).
* La fenêtre est détruite à `media.close()` (`session média fermée`) ; plus de
  fenêtre `OpenGL renderer` résiduelle. Si Gtk/X11 est indisponible, le sink garde
  son repli autonome sans tuer la session.
* `GstMediaSession(..., window_size=(w,h))` est optionnel ; `CastSession` transmet
  la cible courante de `/start_mirror`, `FakeMediaSession` ignore le paramètre.

Vérifié sans téléphone (capture H265 réelle) : `media/selftest.py` crée la fenêtre
`O+ Connect mirror` (`xid=…`, 330x719, `WM_NORMAL_HINTS` aspect 30072/65536 =
1272/2772, `WM_CLASS` `oplus-cast-mirror`/`O+ Connect`), la redimensionne via le WM
(300x600 demandé -> 279x609, ratio conservé, enfant GstGL `OpenGL renderer` redimensionné
avec elle), puis la détruit à la fermeture (`xwininfo` sans résidu) ; `selftest_e2e.py`
reste 47/47 avec les mêmes événements. À valider sur la pile réelle (@lead) : lancer
un miroir 17.x, vérifier dans `xwininfo -root -tree` la fenêtre `O+ Connect mirror`
330x720 environ pour 1272x2772, la redimensionner à la souris (ratio conservé, image
non étirée), puis fermer le miroir (fenêtre disparue, pas de résidu).


## 10. T48 — audio tél→PC sur le 17.x réel : second bus ODMF `ONLY_AUDIO`

Reverse du moteur réel (`HeyCast.apk`, `k2.g.R` + `com.oplus.odmf.impl.OdmfEngineImpl` +
`com.oplus.cast.engine.impl.odmf.a/audio`) : sur le chemin PC_CAST, le téléphone crée
**deux** `NearTransportBus` (`hostFlag=false`) :

* le bus principal `createTransportBus(true)` est forcé `ONLY_VIDEO`
  (`createTransportBus` → `odmfbVar.odmfb(OdmfParams.MediaType.ONLY_VIDEO)`), d'où le refus
  d'un `m=audio` sur cette offre (§8) ;
* dès `PC_FACTORY_CREATED`, `createTransportBusForAudioAndConnect()` crée un second bus
  d'id `00000…` (`AUDIO_TRANSPORT_USER_ID`) en `ONLY_AUDIO`, se connecte au même serveur
  7236 et, comme le téléphone est non-host, **attend une offre SDP sur sa propre socket** ;
* `OdmfManager.D()` (après `MEDIA_CONNECTED` vidéo + consult) appelle
  `setExternalAudioSource` (redirigé vers `mAudioTransportBusId` en PC_CAST) puis
  `AudioCapture`/`PCCastAudioCapture` ; `pushAudioFrame` pousse l'OPUS de capture système
  sur le bus audio.

Constat PC : `CastSession` appariait bien les deux sockets (`pairing_is_audio: 1`, bus
`00000…`) mais n'offrait que sur le bus vidéo ; le bus audio restait sans SDP, donc
`audio_frames=0` alors que la vidéo fonctionnait.

Correctif (`src/cast-service/odmf/signaling.py`, `media/session.py`, `media/sdp.py`,
`media/fake.py`, `config.py`) :

* `CastSession` crée une `MediaSession` par bus : vidéo (`video_only=True`, offre
  `BUNDLE video0` / `m=video recvonly`) et audio (`audio_only=True`, offre
  `BUNDLE audio0` / `m=audio recvonly` OPUS `a=rtpmap:111 OPUS/48000/2` via
  `encoding-params=2`). Les offres sont mises en file sur chaque socket, donc émises après
  le `PairSuccess` de leur bus ; SDP/candidats entrants sont routés vers la session du bus
  qui les porte. `ControlConfig.wants_audio()` active le bus audio par défaut (sortie PC,
  hors Extended Display) ; `audio_output_source=1` / `cast_mode=3` / `CAST_VIDEO_ONLY=1`
  ne créent pas de session audio. `CAST_VIDEO_ONLY=0` garde l'ancien mode combiné opt-in.
* `GstMediaSession(audio_only=True)` n'ajoute que le transceiver audio ; la branche
  `rtpopusdepay ! opusdec ! audioconvert ! audioresample ! autoaudiosink` se monte sur le
  pad OPUS du bus audio ; `validate_local_description` accepte audio seul, vidéo seule et
  audio puis vidéo.
* `MEDIA STATS` additionne les `audio_frames` des deux sessions ; `onCastSuccess` reste
  déclenché par la première trame vidéo.

Vérifié sans téléphone : `odmf/selftest.py` 91/91 (deux `MediaSession`, offres distinctes
chiffrées, réponses/candidats routés par bus, clôture des deux), `selftest_e2e.py` 58/58
(faux téléphone à deux `webrtcbin`, décodage H265 + OPUS réel, `audio_frames > 0`),
`media/selftest.py` VERDICT OK, `ipc/selftest.py` 52/52, engine 255/255, dsp 156/156,
filetransfer 96/96, rc 68/68, shim 215/215.

À valider en réel (tél CPH2791 branché, pile relancée avec ce code) : logs cast-service
attendus `SESSION … offres vidéo + audio`, `SDP answer reçu` sur le socket du bus audio,
puis `branche audio: rtpopusdepay ! opusdec ! … ! autoaudiosink`,
`première trame audio décodée (OPUS -> PCM)` et `MEDIA STATS … audio_frames > 0` ; vérifier
que le son sort sur la sortie PC par défaut et qu'aucun `REMOTE_DISCONNECT` n'est envoyé
après l'offre audio.
