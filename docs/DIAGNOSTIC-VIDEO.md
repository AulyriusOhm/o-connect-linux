# Diagnostic — pourquoi le miroir était dégradé

Constat établi le 2026-11-13 sur le code de `~/Documents/local/oconnect-linux`
(implémentation précédente) et sur l'implémentation officielle.

## 1. La contrainte de débit n'atteignait jamais l'encodeur (cause racine)

**Officiel** — `PeerConnectionClient::SetVideoResolutionAndBitrate` @`18044fd50` calcule
une plage de débit par paliers de pixels, puis `SetVideoBitrate` @`180451810` l'écrit
dans les `encodings` du **sender vidéo** (`min_bitrate_bps` / `max_bitrate_bps`, ×1000).
La contrainte est donc négociée **dans le SDP**, avant que le téléphone n'encode.

**Ancienne implémentation** — `protocol/odmf_server.py:450` (`announce`) :

> « Ici le PC est `recvonly` (il n'a pas de sender) : la plage part au téléphone, qui
> est l'encodeur, par `VIDEO_BITRATE_ANALYTICS` — le message prévu pour ça. »

Or `VIDEO_BITRATE_ANALYTICS` est un message **d'analyse** (le nom le dit), émis **à la
première trame reçue**, donc **après** que l'encodeur a choisi son débit. La plage
n'était jamais appliquée.

Effet mesurable : pour un téléphone 1272×2772 (3 526 000 px → palier `2K`), l'officiel
impose **10 000 kbps min et max** ; l'ancienne implémentation laissait WebRTC choisir
(typiquement 1–2 Mbit/s à cette résolution).

**Correctif** — la plage est écrite dans la section `m=video` du SDP :
`b=AS:` + `x-google-min-bitrate` + `x-google-max-bitrate` (voir `media/sdp.py`).

## 2. Le rendu passait par un sous-processus et un plafond de 900 px

`media/player.py` alimentait `ffplay -f rawvideo` par un tube à **10,6 Mo/image**
(1272×2772 en RGB24), avec `OCONNECT_MIRROR_H=900` : le flux était réduit à
413×900 px puis ré-agrandi à l'affichage.

Mesures sur `captures/flux_20261111_live.mp4` (le vrai flux du téléphone) :

| Étage | Débit | Verdict |
|---|---|---|
| décodage PyAV HEVC (logiciel) | 138 fps | suffisant |
| conversion yuv420 → RGB24 | 267 fps | suffisant |
| tube RGB24 vers `ffplay` + plafond 900 px | hors processus, non mesurable | **goulot** |

**Correctif** — pipeline GStreamer natif, aucun pixel dans Python :
`webrtcbin` → `rtph265depay`/`rtph264depay` → `libde265dec`/`openh264dec` → `glimagesink`.

## 3. Ce qui était déjà correct (ne pas « réparer »)

* La table de débit par paliers (`protocol/odmf_proto.py:339`) : conforme à l'officiel.
* `SET_PARAMETER`, `RECONFIG`, `PC_HARDWARE_INFO`, `EXTENDED_VIDEO_CONFIG`,
  `VIDEO_BITRATE_ANALYTICS` : corps JSON conformes.
* Le protocole ODMF (port 7236, framing 16 bits BE, ECDH, AES-GCM, appairage des deux
  sockets) : conforme au reverse.

## 4. Matériel — décodage

`mesa-va-drivers-freeworld` expose H.264 et HEVC en VA-API, mais GStreamer (Fedora 44)
n'enregistre pas `vah264dec`/`vah265dec` et RPM Fusion ne remplace pas `libgstva.so`.
Décodage retenu : `libde265dec` (mesuré **64 fps** à 1272×2772, soit 2× le temps réel
d'un flux 30 fps) et `openh264dec` pour H.264.
