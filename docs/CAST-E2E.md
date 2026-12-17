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
python3 src/cast-service/odmf/selftest.py     # 66/66
python3 src/cast-service/ipc/selftest.py      # 42/42
python3 src/cast-service/media/selftest.py    # VERDICT: OK (glimagesink + autoaudiosink)
python3 src/cast-service/selftest_e2e.py      # 31/31, faux téléphone complet
cd src/dsp-service && python3 -m engine.selftest && python3 selftest.py
```

`src/cast-service/selftest_e2e.py` lance le vrai `cast-service` (`python3 -m main 1 0`)
avec des sockets dans un dossier temporaire et joue le téléphone : `cast_service_enable`
(t avec identité déjà publiée), `/start_mirror` (forme officielle `?scope=1&params=<b64>}}`),
deux sockets ODMF loopback (bus vidéo 8 chiffres, bus audio 13 chiffres), auth ECDH,
`PairRequest`/`PairSuccess`, contrôle de l'offre (`a=group:BUNDLE`, `m=video` seul,
`recvonly`, `H265`, `b=AS:10000` + `x-google-min/max-bitrate`, pas de `rtcp-mux-only`),
`SET_PARAMETER 1272x2772@60`, `TimeSyncServer`, candidats ICE (dont un host IPv4
LAN, et `192.168.42.1` s'il est porté par l'hôte), réponse WebRTC du faux téléphone
(webrtcbin `sendonly`, VRAI flux H.265 de capture), décodage PC
(`première trame décodée (1272x2772)`), branche vidéo montée sur `glimagesink`
(sink `auto` ; `--sink fake` pour un runner sans écran), événement `onCastSuccess`
sur la socket d'événements, `REMOTE_DISCONNECT` -> `onCastEnd`, `/stop_all_cast`
-> 0 session, arrêt SIGTERM code 0.

Port de signalisation : 7236 sur `127.0.0.1` s'il est libre, sinon port éphémère
(la pile réelle n'est jamais perturbée ; forçable par `E2E_FAKE_PHONE_PORT`, ex.
`E2E_FAKE_PHONE_PORT=17236` si la pile de @pc-run tourne et peut lancer un cast
pendant le test).

## 4. Reste à faire en réel (hors périmètre T9)

1. @pc-run : démarrer la pile (dsp-service `DSP_LOCAL_IP=192.168.42.1` + UI officielle)
   et déclencher le cast depuis l'UI PC (spawn `phoneCast.exe` → cast-service) ou
   avec `CAST_IDENTITY_WAIT` augmenté si le téléphone déclenche en premier.
2. Vérifier côté téléphone : consentement MediaProjection accordé, `virtualDisplay`
   non nul, puis réception du flux (cf. `docs/ETAT-CAST.md`).
