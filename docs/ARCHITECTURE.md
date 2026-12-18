# Architecture — O+ Connect Linux (portage 1:1)

Décision d'architecture du 2026-11-13. Remplace l'approche « réécriture libre » qui a dérivé.

## Principe

> Le back-end est 1:1 avec la version Windows : **même découpage en services**, **même
> contrat IPC** entre l'orchestrateur et les services, **même protocole** sur le réseau.
> Seule l'implémentation interne des services est Linux.

L'interface graphique n'entre pas dans le contrat : elle peut être la nôtre ou l'UI
officielle Electron (cf. §Harnais).

## Découpage officiel (prouvé, `docs/NATIFS-CONTRATS.md`)

```
Electron main (JS officiel, portable)
  ├─ neon-bridge (Rust N-API, win32)            -> remplacer (shim Linux)
  ├─ HTTP sur \\.\pipe\castipc + \\.\pipe\castevent  -> cast-service   (nostre)
  └─ HTTP sur \\.\pipe\dspipc  + \\.\pipe\dspevent   -> dsp-service    (nostre)
```

Sur macOS l'officiel utilise déjà des sockets Unix (`/tmp/oplus-*-ipc`) : le contrat
n'est pas spécifique à Windows, seul le transport change (pipe nommé → socket Unix).

## Ce que nous construisons

| Service | Remplace | Contrat | Protocole vers le téléphone |
|---|---|---|---|
| `cast-service` | `app_process/phoneCast.exe` + `odmf.dll` | HTTP sur socket Unix + flux d'événements | ODMF (`docs/ODMF-SINK-SPEC.md`) |
| `dsp-service` | `daemon/devicespace.exe` | idem | Panta / SCP (à spécifier) |
| `rc-service` | `daemon/oplus_remote_service.exe` + `oplus_remote_ui.exe` | HTTP `/tmp/dsprc-ipc` + `/tmp/dsprcui-ipc`, événements `/tmp/dsprc-event` + `/tmp/dsprcui-event` (`docs/RC-SERVICE.md`) | aucun (WS cloud OPPO indisponible sans compte) — actions hôte locales |

Priorité : `cast-service` (miroir d'écran = le besoin n°1).

## cast-service — modules

```
cast-service/
  main.py                  point d'entrée (argv compatible phoneCast.exe)
  ipc/http_server.py       serveur HTTP sur socket Unix (équivalent \\.\pipe\castipc)
  ipc/events.py            événements (équivalent \\.\pipe\castevent)
  ipc/routes.py            /start_mirror, /stop_mirror, /change_image_quality, …
  odmf/framing.py          préfixe 16 bits BE, JSON clair/chiffré
  odmf/auth.py             ECDH P-256 + AES-256-GCM
  odmf/signaling.py        serveur TCP, appairage des 2 sockets (bus audio/vidéo)
  odmf/commands.py         SET_PARAMETER, RECONFIG, PC_HARDWARE_INFO, …
  media/session.py         cycle de vie d'une session média (interface, cf. §Contrat média)
  media/sdp.py             offer/answer, recvonly, plages de débit
  media/pipeline.py        GStreamer webrtcbin -> depay -> parse -> decode -> sink
  media/quality.py         tables de débit officielles, paliers GetMaxCastFrameRate
  quality.py / config.py
```

## Contrat média (frontière entre plan de contrôle et plan média)

Le plan de contrôle (ODMF) ne connaît ni GStreamer ni les codecs. Il parle à
`media.session.MediaSession` :

```python
class MediaSession:
    def create_offer(self) -> str          # SDP offer (text)
    def set_remote_description(self, sdp: str, typ: str) -> None   # "offer" | "answer"
    def add_remote_candidate(self, mid: str, index: int, candidate: str) -> None
    def close(self) -> None
    # callbacks injectés à la construction :
    #   on_local_description(sdp, typ)
    #   on_local_candidate(mid, index, candidate)
    #   on_stats(dict)  -> {"fps": float, "bitrate_kbps": float, "width": int,
    #                        "height": int, "codec": str, "frames": int}
```

Toute la logique de qualité (plage de débit imposée au téléphone) vit dans
`media/sdp.py` et `media/quality.py`, jamais dans le plan de contrôle — c'est
exactement la répartition de l'officiel.

## Plan média Linux (remplace libwebrtc + D3D11)

```
webrtcbin  (ICE via libnice + DTLS-SRTP)
  ├─ video: rtph265depay/rtph264depay/rtpvp8depay/rtpvp9depay
  │         -> h265parse/h264parse -> libde265dec | openh264dec | vp8dec | vp9dec
  │         -> glcolorconvert -> glimagesink        (zéro copie Python)
  ├─ audio: rtpopusdepay -> opusdec -> autoaudiosink (PipeWire)
  └─ datachannel: OdmfDataChannel (fichiers, analytics)
```

Aucun pixel ne traverse Python. Python ne fait que : signalisation ODMF, SDP, commandes.

### Décodage matériel : bloqué par l'empaquetage Fedora 44 (constaté)

* `mesa-va-drivers-freeworld` expose bien `VAProfileH264High` / `VAProfileHEVCMain` (vainfo).
* Mais `gst-plugins-bad` 1.28.9 (paquet Fedora) **n'enregistre pas** `vah264dec`/`vah265dec`
  (les symboles existent dans `libgstva.so`, l'enregistrement est désactivé à la compilation), et
  RPM Fusion ne fournit **aucun** remplacement de `libgstva.so`
  (`gstreamer1-plugins-bad-freeworld` = de265 + x265 + svthevcenc seulement).
* Conséquence : décodage **logiciel** `libde265dec` (mesuré 64 fps à 1272×2772, soit 2× le temps
  réel d'un flux 30 fps) — suffisant et sans commune mesure avec le pipe ffplay actuel.
* Si le décodage matériel devient nécessaire (cast 60/120 fps), la voie est
  ffmpeg RPM Fusion + VA-API, ou un décodeur Vulkan Video H.264/HEVC (absent de RADV ici).

## Harnais Electron (UI officielle)

Objectif : faire tourner l'app Electron officielle sur Linux en ne remplaçant que le natif.

1. Overlay (jamais de modification de `official/asar/`) : branche `linux` dans les
   chemins IPC (`/tmp/oplus-*-ipc`) là où l'officiel ne gère que `win32`/`darwin`.
2. `neon-bridge` : shim des ~20 méthodes réellement utilisées, sur sockets Unix.
3. Les services ci-dessus exposent le contrat officiel sur ces sockets.

## Règles de non-dérive

1. Aucune valeur de protocole inventée : chaque constante vient d'un document de
   `docs/` (avec citation) ou d'une mesure.
2. Toute nouvelle fonctionnalité passe par la question : « où est-ce dans l'officiel ? ».
   Si la réponse n'existe pas, elle ne va pas dans le chemin 1:1.
3. Chaque étape se valide par une mesure (fps, débit, résolution, latence) ou une capture.
