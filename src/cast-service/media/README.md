# `media/` — plan média (GStreamer / webrtcbin)

Réception du miroir d'écran ODMF : on ne produit **aucune** valeur de protocole,
on traduit `docs/ODMF-SINK-SPEC.md` §3 (établissement média), §4.4 (paliers de
débit) et §5 (réception/décodage) en GStreamer. Le plan de contrôle (ODMF) ne voit
que `media.base.MediaSession` : chaînes SDP, candidats ICE, `MediaStats`.

```
base.py       frontière plan de contrôle <-> plan média (NE PAS MODIFIER)
quality.py    tables de débit (SetVideoResolutionAndBitrate) et de fps (GetMaxCastFrameRate)
sdp.py        SDP local : vidéo seule, audio seul (bus audio 17.x) ou combiné opt-in, H265/H264 en tête, plage de débit
pipeline.py   webrtcbin + STUN officiel, branches de réception montées dynamiquement
session.py    GstMediaSession(MediaSession) : GStreamer isolé dans un thread GLib
window.py     MirrorWindow : fenêtre Gtk3 « O+ Connect mirror » (ratio portrait, redimensionnable)
selftest.py   preuve autonome : émetteur local -> GstMediaSession, sans téléphone
```

## Runtime GStreamer sur l'hôte (sans root)

L'hôte fournit `gst-launch-1.0`/`gst-inspect-1.0` (GStreamer 1.28.2) et
`python3-gi`, mais il manque deux choses au plan média :

* le typelib **`GstWebRTC-1.0`** (`gir1.2-gst-plugins-bad-1.0`) — sans lui
  `gi.require_version("GstWebRTC", "1.0")` échoue sur
  « Namespace GstWebRTC not available » ;
* le plugin **`nice`** (`gstreamer1.0-nice`, `libgstnice.so`) — sans lui
  `webrtcbin` émet sur le bus « libnice elements are not available » et ne
  produit jamais d'offre/réponse (le paquet `libnice10` seul ne suffit pas).

Les deux s'installent sans root dans un prefix local via `apt-get download` +
`dpkg-deb -x` :

```
tools/oc_gst_bootstrap.sh          # prefix par défaut : ~/.local/share/oconnect/gst-sysroot
source scripts/oc_gst_env.sh       # exporte GI_TYPELIB_PATH, GST_PLUGIN_PATH, LD_LIBRARY_PATH
```

`tools/oc_gst_bootstrap.sh` est idempotent : il ne télécharge que les typelibs
(absents du système **et** du prefix) et les paquets des éléments manquants
(`rtph265depay`, `h265parse`, `libde265dec`, `openh264dec`, `webrtcbin`,
`rtpvp8/9depay`, `vp8dec`/`vp9dec`, `rtpopusdepay`/`rtpopuspay`, `opusdec`,
`opusenc`, `qtdemux`, `glimagesink`, `waylandsink`, `nicesrc`…). Le prefix est
surchargeable par `OC_GST_PREFIX` (hors dépôt). `scripts/oc_gst_env.sh` lance le
bootstrap lui-même si `GstWebRTC-1.0.typelib` manque dans le prefix.

Vérification :

```
cd src/cast-service
bash -c 'source ../../scripts/oc_gst_env.sh && python3 media/selftest.py'
```

## Import

Paquet implicite (aucun `__init__.py`) : `src/cast-service` doit être dans
`sys.path`, puis `from media.session import GstMediaSession`. Les modules
s'importent entre eux en relatif, donc l'import se fait toujours par le paquet
`media`, jamais en important `session.py` directement.

## Qualité (le levier n°1, §4.4)

`quality.bitrate_range(w, h)` — seuils **stricts** (`>` sur le nombre de pixels) :

| `w*h` | palier | min | max |
|---|---|---|---|
| ≤ 921 600 (≤ 1280×720) | `720p-` | 500 kbps | 2 000 kbps |
| 921 601 … 2 073 600 | `1080p` | 10 000 kbps | 10 000 kbps |
| 2 073 601 … 8 294 400 | `2K` | 10 000 kbps | 10 000 kbps |
| > 8 294 400 | `4K+` | 3 000 kbps | 10 000 kbps |

`quality.max_cast_frame_rate(...)` reproduit `GetMaxCastFrameRate` puis son
décodage par l'appelant : codes 0..4 -> couples (120/120, 90/120, 120/90,
60/120, 120/60), résultat = `min` des deux limites.

L'encodeur distant est contraint par les attributs SDP de la section `m=video`
(`sdp.inject_bitrate`) : `b=AS:<max>` et `a=x-google-min-bitrate` /
`a=x-google-max-bitrate`. Côté officiel la même information passe par les
`RtpParameters.encodings` du sender libwebrtc (§4.4) ; en réception pure nous
n'avons pas de sender, l'attribut SDP est le seul canal disponible. Le plan de
contrôle doit appeler `set_bitrate_range()` **avant** `create_offer()` /
`create_answer()` : la plage est figée dans la description locale émise.

## SDP

* **Deux offres séparées pour le téléphone 17.x PC_CAST** : le téléphone ouvre
  deux `NearTransportBus` (`createTransportBus(true)` = `ONLY_VIDEO` + bus audio
  `00000…` = `ONLY_AUDIO`) et attend une offre sur chacun. Le bus vidéo reçoit une
  offre **vidéo seule** (`a=group:BUNDLE video0`, `m=video 9`, `a=recvonly`,
  `video_only=True`) : il refuse `m=audio` (`Source Release` ~100 ms après ON_ALLOW,
  mesuré 20/11 et 18/12 19:21). Le bus audio reçoit sa propre offre **audio seule**
  (`audio_only=True` : `a=group:BUNDLE audio0`, `m=audio 9`, `a=recvonly`,
  `a=rtpmap:111 OPUS/48000/2`) et le PC y monte `rtpopusdepay ! opusdec ! … !
  autoaudiosink`. `ControlConfig.wants_audio()` l'active par défaut (sortie PC,
  hors Extended Display) ; `audio_output_source=1` et `cast_mode=3` ne créent pas
  de session audio. `CAST_VIDEO_ONLY=0` conserve l'ancien mode combiné opt-in
  (`m=audio` OPUS puis `m=video`, tous deux `recvonly`, ordre des transceivers de
  `PCC/FUN_18044ebb0`) pour un pair qui l'accepterait.
  `sdp.validate_local_description()` accepte ces trois formes (audio seul, vidéo
  seule, audio puis vidéo) et refuse toute autre avant l'envoi.
* Codecs proposés : **H265, H264, VP8, VP9** (numéros de payload 96..99 fixés par
  les caps du transceiver ; `a=rtpmap`/`a=fmtp` restent ceux de GStreamer).
  H265 en tête : c'est le codec des captures réelles
  (`odmf_sdp_answer_10nov_1206_h265.txt` : `H265/104`, `H264/101`, `VP8/97`).
* `a=rtcp-fb:… nack pli` est émis par GStreamer : c'est ce qui autorise
  `request_keyframe()`.

## Threads

GStreamer exige une boucle GLib ; le plan de contrôle tourne en asyncio. Tout
GStreamer vit dans un thread dédié qui possède **son propre `GMainContext`** :

* les méthodes publiques (`create_offer`, `set_remote_description`,
  `add_remote_candidate`, `request_keyframe`, `set_bitrate_range`, `close`)
  sont appelables depuis n'importe quel thread et **ne bloquent jamais** : elles
  sont marshalées vers la boucle GLib par une source *idle* attachée au contexte
  de la session ;
* `on_local_description`, `on_local_candidate`, `on_stats`, `on_error` sont
  réexpédiés vers la boucle asyncio par `call_soon_threadsafe` ;
* `stats()` lit un instantané protégé par verrou (aucun appel GStreamer).

Exception assumée : `pad-added` est traité **dans** le signal. webrtcbin pousse
des données immédiatement après avoir émis `pad-added` ; monter la branche depuis
une source *idle* (un tour de boucle plus tard) fait échouer le transport interne
sur `not-linked` (mesuré). Le signal est émis par un thread GStreamer, donc la
règle « aucun appel Gst depuis le thread asyncio » reste respectée.

`close()` est non bloquant : il poste le démontage, change le pipeline à `NULL`,
puis libère les références dans un thread séparé (le `dispose` de `webrtcbin`
attend son thread interne : le faire depuis la boucle GLib la bloque).

## Pipeline (`pipeline.py`)

```
webrtcbin name=pc            STUN unique : aucun par défaut (LAN-only, `CAST_STUN_SERVER` pour en imposer un ; ex. stun://stun.l.google.com:19302), aucun TURN
 ├─ H265 : rtph265depay ! h265parse ! libde265dec
 ├─ H264 : rtph264depay ! h264parse ! openh264dec
 ├─ VP8  : rtpvp8depay  ! vp8dec
 ├─ VP9  : rtpvp9depay  ! vp9dec
 │        ! glupload ! glcolorconvert ! glimagesink (sync=false, force-aspect-ratio=true)
 └─ OPUS : rtpopusdepay ! opusdec ! audioconvert ! audioresample ! autoaudiosink
```

* `glupload` est **obligatoire** devant `glcolorconvert` : le décodeur sort en
  mémoire système, `glcolorconvert` n'accepte que des caps GL (sans lui :
  `impossible de connecter libde265dec0 à glcolorconvertelement0`, mesuré).
* Les décodeurs matériels sont préférés **s'ils existent**
  (`vah265dec`/`vah264dec` d'abord, puis `nvh265dec`/`nvh264dec`, puis
  `vaapih265dec`/`vaapih264dec`), puis repli logiciel `libde265dec` /
  `openh264dec` ou `avdec_h265` / `avdec_h264`. En cas de pilote instable,
  `CAST_SOFTWARE_DECODE=1` exclut les décodeurs matériels, même si aucun
  décodeur logiciel n'est installé (erreur explicite). C'est le défaut de
  `media/selftest.py` et `selftest_e2e.py` uniquement ; pour y tester le choix
  automatique de production, utiliser `CAST_SOFTWARE_DECODE=0`.
  Le rendu reste indépendant : utiliser `--sink fake` pour éviter l'affichage.
* Fenêtre du miroir (17.x) : `GstMediaSession` fournit au `glimagesink` un XID
  de `MirrorWindow` (`media/window.py`, `GstVideo.VideoOverlay.set_window_handle`)
  au lieu de laisser GstGL créer sa fenêtre « OpenGL renderer » maximisée par le
  WM. Titre `O+ Connect mirror`, taille initiale portrait calée sur la résolution
  vidéo (1272x2772 -> ~330x720, hauteur 720 plafonnée à 80 % de la zone de travail),
  `WM_NORMAL_HINTS` aspect min=max (redimensionnement proportionnel par le WM),
  taille mini 160×349, et `force-aspect-ratio=true` côté sink (jamais étirée si le
  WM ignore l'aspect). La fenêtre naît au premier pad vidéo et est détruite à
  `media.close()` ; si Gtk/X11 manque, le sink retombe sur sa fenêtre autonome.
  `GST_GL_WINDOW=x11` est posé avant `Gst.init` si `DISPLAY` existe sans override
  (le handle XID exige le backend GL X11).
* Repli de rendu : `sink="auto"` = GL si un serveur X11/Wayland joignable existe
  (socket `$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY` ou `/tmp/.X11-unix/X<n>` d'après
  `DISPLAY`), sinon `fakesink` (`--sink fake` pour forcer un test sans écran).
  `CAST_MEDIA_SINK` (`auto|gl|wayland|fake`) porte ce choix dans cast-service.
* La branche audio se monte sur le pad `OPUS` de la session du **bus audio**
  (offre audio seule par défaut, `CAST_VIDEO_ONLY=auto`) ; le bus vidéo reste
  vidéo seule. `CAST_VIDEO_ONLY=1`, `audio_output_source=1` ou `cast_mode=3`
  suppriment la session audio (`audio_frames=0` dans `MEDIA STATS`).
* Candidats ICE annoncés : IPv4 `UDP` `host` (hors loopback) et `srflx` seulement
  (`sdp.is_useful_ice_candidate`) ; les IPv6/TCP sont comptés et filtrés.
* Le SDP retouché (`strip_rtcp_mux_only`, `inject_bitrate`) garde un seul
  séparateur final : sans plage de débit, la description reste valide.

## `GstMediaSession` — écarts connus avec l'officiel

| Sujet | Officiel | Ici |
|---|---|---|
| Réponse à une offre | générée implicitement par libwebrtc dans `SetRemoteDescription` | le plan de contrôle appelle `set_remote_description()` **puis** `create_answer()` |
| Qui offre | `is_initiator` du bus (§3.3) | `on-negotiation-needed` est seulement tracé ; le plan de contrôle appelle `create_offer()` |
| Plage de débit | `RtpParameters.encodings` du sender | `b=AS:` + `x-google-min/max-bitrate` dans le SDP |
| Capacité matérielle | `support_h265_hardware_decoder` D3D11 | décodeur VA-API si présent, sinon logiciel ; `PC_HARDWARE_INFO.hardware_acceleration` doit être publié par le plan de contrôle |
| SRTP désactivable (`ODMF-Srtp/Disabled/`) | field trial | non implémenté (DTLS-SRTP toujours actif) |
| Extended Display (`cast_mode == 3`, vidéo seule) | pas de transceiver audio | `GstMediaSession(..., video_only=True)` et aucune session audio (`wants_audio() == False`) |
| Téléphone 17.x qui refuse `m=audio` sur le bus vidéo | deux bus ODMF séparés, vidéo seule + audio seule | offre vidéo seule sur le bus vidéo, offre audio seule sur le bus audio (T48) ; `CAST_VIDEO_ONLY=0` = ancien mode combiné opt-in |

## Autotest

```
source scripts/oc_gst_env.sh
python3 src/cast-service/media/selftest.py --duration 10
python3 src/cast-service/media/selftest.py --sink fake
python3 src/cast-service/media/selftest.py --codec h264 \
    --source .../captures/odmf_flux_10nov_1401_49trames.mp4
```

Sans `--source`, la capture est prise dans `$OCONNECT_MEDIA_CAPTURE`, sinon
cherchée dans `captures/` du dépôt puis dans les répertoires de captures connus
(`flux_20261111_live.mp4` pour H265, `odmf_flux_10nov_*.mp4` pour H264) ;
l'absence de capture est signalée explicitement.

Deux `webrtcbin` dans le même processus : l'émetteur (`filesrc ! qtdemux !
h26Xparse ! rtph26Xpay`, audio d'appoint `audiotestsrc ! opusenc ! rtpopuspay`)
offre, `GstMediaSession` répond en `recvonly`. La phase 1 imprime le SDP d'offre
de notre session (avec les attributs de débit) ; la phase 2 échange SDP et
candidats et mesure trames décodées / fps / résolution / codec, journalise la
première trame audio décodée et les PLI reçus par l'émetteur après
`request_keyframe()`. Un contrôle préalable vérifie le repli d'affichage
(`sinks auto` : sans affichage / `DISPLAY` mort -> `fakesink`, `DISPLAY=:0` -> GL).

La chaîne complète avec le **vrai cast-service** et un faux téléphone (sockets
ODMF, auth ECDH, offre/réponse, décodage, `onCastSuccess`) :

```
python3 src/cast-service/selftest_e2e.py
```
