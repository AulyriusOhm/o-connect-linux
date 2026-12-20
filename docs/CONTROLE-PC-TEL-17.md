# Contrôle PC → téléphone 17.x depuis la fenêtre miroir (T46)

Statut : **implémenté et testé hors téléphone** (branche
`plasma/swarm-kms-t28-sw-kms-t28`). Aucun adb ni pile réelle lancés par l'agent ;
la validation réelle reste à faire avec le téléphone branché (procédure §6).

Périmètre : `src/dsp-service/engine/kms.py` (API de contrôle),
`src/dsp-service/engine/mirror_input.py` (capture X11 de la fenêtre miroir),
`src/dsp-service/engine/__init__.py` (câblage + ordonnancement),
`src/dsp-service/ipc/routes.py` + `src/dsp-service/main.py` (12 routes IPC),
`src/dsp-service/selftest.py` et `engine/selftest.py` (preuves).
Aucune route ni événement existant supprimé ; `EVENTS` reste à 13 entrées.

---

## 1. Reverse du canal PC → tél 17.x (rappel vérifié OPSynergy 17.20.11)

Les preuves détaillées sont dans `docs/KMS-PROTO.md` (§1–§7) ; ce qu'il faut
retenir pour le contrôle depuis le miroir :

* **Deux sockets TCP**, même trame `0xAB12` (24 octets, gros-boutiste), le PC
  écoute et le téléphone est **client** :
  * **cast / clavier** (`port 36931`, armé par `Oplus_Cast`/`input_service`
    `CastMessage 61`) : `CastSocketInputHost` →
    `CastHandlePcInject.handlePcInputMessage` n'accepte que `type` **3 / 7 / 8**
    (touches VK, modificateur Mac, caps Mac). **Pas de tactile** ici.
  * **pointeur KMS** (`port 36932`, armé par `Oplus_KeyMouseLink`/
    `kms_ability_sync` `KmsLinkSync`) : `KmsInputManager` →
    `KmsHandlePcInject` accepte `INJECT type` **0/1/2/3/4/5/7/8/9** et l'événement
    **2 `MOVE_IN_REQ`** (`{"pctX":…,"pctY":…}` en fractions 0..1). C'est le seul
    canal tactile : tap, glisser, appui long, molette, pincement, 3 doigts.
* **Coordonnées** : `MOVE_IN` est en fractions de l'écran téléphone
  (`1272×2772` par défaut, `density 3.5`) ; `adjustMoveInPosition` épingle
  l'axe perpendiculaire à l'arête après le `SYN_INFO arrange direction=3`
  (`y = 13`), le reste du trajet se fait en relatif (`type 0`, `delta = px /
  gain`). `gain` mesuré ~2.0 en live (`DSP_KMS_MOUSE_GAIN`, surchargeable).
* **Clic** : `INJECT type 1 {"buttonType":0|1|2,"pressed":true|false}`
  (0 gauche, 1 droit, 2 milieu). Un tap = `MOVE_IN` + relatif `type 0` + down/up.
  Un glisser tenu utilise `type 2` (`MOUSE_DRAG`) entre down et up.
* **Clavier** : `INJECT type 3 {"type":3,"keyCode":<VK Windows>,"platform":2,
  "pressed":true|false,"modifier":0}` (le canal cast accepte en plus
  `displayId`). Touches Android pures (`recents`/3 doigts) via `type 9`.
* **Texte** : deux chemins selon le contenu :
  * ASCII encodable VK : touches `INJECT type 3` (comme le clavier physique) ;
  * texte libre / accents / IME : databus `Oplus_Cast` clé `key_events`
    (`CastMessage` `msg_type=23`, `msg_body=<texte>`) →
    `InputServiceManager.execute(23)` → `CastInputService.commitText`.
* **Chiffrement** : optionnel, validé par `randomPwd` + `testData` dans
  l'armement ; `INJECT`, `MOVE_IN`, `CAST_APP_MESSAGE` passent alors avec
  `flags & 1` (AES-128-GCM, clé SHA-256(pwd)[:16], IV 12 préfixé, tag 16).

Le produit officiel Windows pilote depuis **sa fenêtre de cast native** (pas
depuis le renderer Electron : la vue `/screen` 16.0.33 est un panneau de
contrôle sans `<video>`). Côté Linux, la fenêtre miroir 17.x est la fenêtre X11
créée par `glimagesink` (`OpenGL renderer`) ; T45 peut la remplacer par un
conteneur Gtk (`O+ Connect mirror`) ou réutiliser `Lecteur vidéo`.

---

## 2. API moteur ajoutée (`KmsInputServer` / `DspEngine`)

`KmsInputServer` (inchangé sur les trames existantes) expose en plus :

| méthode | effet |
|---|---|
| `point_px(x,y,fx,fy)` | convertit pixels ou fractions 0..1 en pixels téléphone clampés |
| `button(button_type, pressed)` | `INJECT type 1` down/up |
| `click(x/y/fx/fy, button_type, pressed=None)` | place le curseur si un point est fourni, puis clic complet ou appui/relâchement tenu |
| `long_press(x/y/fx/fy, duration_ms, button_type)` | curseur + bouton tenu + relâche |
| `drag(x1,y1,x2,y2, duration_ms, hold_ms, button_type, steps)` | curseur + bouton tenu + `type 2` + relâche |
| `move_by(dx,dy, drag=False)` | relatif `type 0`, ou `type 2` si `drag=True` |
| `move_to(x,y, drag=False)` | ancre `MOVE_IN` si besoin puis relatif |

`DspEngine` expose : `kms_point`, `kms_move`, `kms_click`, `kms_tap`,
`kms_swipe`, `kms_scroll`, `kms_drag`, `kms_long_press`, `kms_pinch`,
`kms_three_finger`, `kms_key`, `kms_input_text(text, mode="auto"|"keys"|"commit")`.

`kms_input_text` :
* `keys` : `INJECT type 3` (échoue en `KmsDialectError` si un caractère sort du
  jeu VK) ;
* `commit` : publie `Oplus_Cast`/`key_events` (dispatch 23 ; exige une session
  databus ouverte, sinon `KmsNotConnected`) ;
* `auto` : `keys` si tout le texte est encodable VK et qu'un canal KMS est
  connecté, sinon `commit`.

---

## 3. Routes IPC dsp-service (`/tmp/oplus-dsp-ipc`)

Toutes les routes acceptent `POST` JSON ou `GET ?scope=1&params=<base64(JSON)>`
(comme les autres routes dspipc) et répondent `{status, data, msg}`.
Erreurs : `400` paramètres/dialecte (`KmsDialectError`), `501` canal KMS non
connecté (`KmsNotConnected`) ou moteur sans KMS, `404` route inconnue.

| route | params | effet / réponse |
|---|---|---|
| `GET /kms_status` | — | état `KmsInputServer.state()` : `cast`/`pointer` (connected, peer, rx, tx, rx_types…), `port`, `pointer_port`, `codec`, `cursor`, `gain`, `display_id`, `events` |
| `POST /kms_move` | `{"fx":0.5,"fy":0.5}` ou `{"x":636,"y":1386}`, ou `{"dx":20,"dy":-10}` (+ `"drag":true`) | place le curseur (absolu) ou déplacement relatif (`type 0`, ou `type 2` si `drag`) ; réponse `{x,y,cursor}` ou `{cursor,delta}` |
| `POST /kms_click` | `{"fx":0.5,"fy":0.5,"button":0,"pressed":true}` ; `pressed` omis = clic complet ; `button` 0/1/2 | clic / appui / relâchement ; réponse `{x,y,button,action}` |
| `POST /kms_tap` | `{"fx":…,"fy":…}` ou `{"x":…,"y":…}` (+ `"display_id"`) | tap complet (ancre + clic gauche) ; réponse `{x,y,display_id}` |
| `POST /kms_swipe` | `{"fx1":…,"fy1":…,"fx2":…,"fy2":…,"ms":250}` ou pixels `x1/y1/x2/y2` | glisser tenu entre deux points ; réponse `{from,to,ms}` |
| `POST /kms_scroll` | `{"dx":0,"dy":-30,"continuous":false,"scrollPhase":2,"momentumPhase":0}` | molette `INJECT type 5` (dy négatif = descend) |
| `POST /kms_drag` | `{"fx1":…,"fy1":…,"fx2":…,"fy2":…,"ms":600,"hold_ms":400,"button":0}` | glisser bouton tenu avec maintien initial |
| `POST /kms_long_press` | `{"fx":…,"fy":…,"ms":800,"button":0}` | appui long |
| `POST /kms_pinch` | `{"magnification":1.5,"steps":5,"fx":0.5,"fy":0.5,"gap_ms":80}` | pincement 2 doigts `type 4` (place le curseur d'abord si point fourni) |
| `POST /kms_three_finger` | `{"action":"home"\|"recents"\|"back","ms":200}` | geste 3 doigts `type 9` |
| `POST /kms_key` | `{"name":"enter"}` / `{"key":"back"}` / `{"keycode":"0x24"}` (+ `"pressed"`, `"modifier"`, `"display_id"`, `"platform"`) | `INJECT type 3` ; `pressed` omis = down+up ; `recents`/`app_switch` → geste 3 doigts `recents` ; réponse `{key,keyCode,pressed}` |
| `POST /kms_text` | `{"text":"bonjour","mode":"auto"\|"keys"\|"commit","gap":0,"device_id":null}` | texte : `mode` voir §2 ; réponse `{text,mode,keys}` ou `{text,mode,recipients}` |

Exemples :

```bash
IPC=/tmp/oplus-dsp-ipc
curl -s --unix-socket "$IPC" http://localhost/kms_status | jq '{cast:.data.cast.connected,pointer:.data.pointer.connected}'
curl -s --unix-socket "$IPC" -XPOST http://localhost/kms_click -d '{"fx":0.5,"fy":0.5}'
curl -s --unix-socket "$IPC" -XPOST http://localhost/kms_swipe -d '{"fx1":0.5,"fy1":0.9,"fx2":0.5,"fy2":0.3,"ms":250}'
curl -s --unix-socket "$IPC" -XPOST http://localhost/kms_key   -d '{"name":"back"}'
curl -s --unix-socket "$IPC" -XPOST http://localhost/kms_text  -d '{"text":"bonjour"}'
```

Ces routes appellent le même `KmsInputServer` que l'armement T28 : elles ne
ré-arment pas les sockets et ne ré-émettent jamais `cast_ability_sync`/`input_service`
(correctif B15 respecté).

---

## 4. Capture des événements de la fenêtre miroir

`src/dsp-service/engine/mirror_input.py` ajoute `X11MirrorCapture`, démarré
automatiquement par `DspEngine.start()` quand un display est joignable
(`DISPLAY`) et que `DSP_MIRROR_INPUT` n'est pas à `0` (mettre
`DSP_MIRROR_INPUT=0` pour désactiver, y compris en tests).

* **Découverte** : toutes les 0.5 s, parcourt récursivement les fenêtres X11
  visibles et retient la plus profonde dont le titre correspond à
  `DSP_MIRROR_INPUT_TITLE` (défaut
  `(OpenGL renderer|O\+ Connect mirror|Lecteur vidéo)`). Sous mutter, le frame
  (`mutter-x11-frames`) et le client Gtk portent le même titre : le capteur
  choisit le **client** (enfant), pas le frame, pour ne pas décaler le repère
  de la barre de titre. Si T45 renomme la fenêtre, il suffit de poser
  `DSP_MIRROR_INPUT_TITLE` ; `DSP_MIRROR_INPUT_XID` (`0x…` ou décimal) force un
  XID précis (celui du client Gtk, logué par T45). Si le XID attaché disparaît
  (fin de session miroir, T45 recrée une fenêtre avec un nouvel XID), le capteur
  le détache et réattache automatiquement le nouveau client au poll suivant ;
  un redimensionnement/déplacement met à jour la géométrie sans réattachement.
* **Sans modifier la fenêtre** : aucune modification de `glimagesink` ni de
  T45 ; le capteur interroge X11 (`XQueryPointer`, `XQueryKeymap`,
  `XGetInputFocus`, `XGetGeometry`/`XTranslateCoordinates`) et n'agit que si la
  fenêtre est visible. Il ne bloque pas le rendu vidéo.
* **Souris** : `XQueryPointer` (60 Hz par défaut, `DSP_MIRROR_INPUT_FPS`), géométrie
  de la fenêtre relue à chaque poll (déplacement/redimensionnement suivi en
  direct) → position relative au client → fractions `fx/fy` → `/kms_move` ; passages
  bouton gauche/droit/milieu → `/kms_click` down/up ; déplacement bouton gauche
  tenu → `drag=true` (`INJECT type 2`). La molette utilise une saisie passive
  X11 des boutons 4/5 sur la fenêtre (`dy = ±30`).
* **Clavier** : uniquement quand la fenêtre miroir (ou un enfant) a le focus
  X11 ; les changements de `XQueryKeymap` sont différenciés en appuis/relâches ;
  `XkbKeycodeToKeysym` (niveau Shift) donne soit un caractère (`a`, `A`, `é`…)
  → `/kms_text` en mode `commit` (fidèle à la casse/accents), soit une touche
  spéciale (`enter`, `tab`, `backspace`, `escape`, `delete`, flèches,
  `home/end/pageup/pagedown`) → `/kms_key` down/up. Un fallback VK est tenté si
  la session databus n'est pas disponible pour un caractère.
* **Ordonnancement** : les événements du thread X11 sont poussés dans une
  `asyncio.Queue` (256 max) et consommés séquentiellement par un worker du
  moteur, pour qu'un `press` ne double pas un `move` en cours.

Raccourcis et répétition automatique (capture physique) :
* **Modificateurs** : les keysyms Ctrl/Alt/Meta sont émis comme événements
  `key` down/up (`{"kind":"key","name":"ctrl|alt|meta","pressed":bool}`)
  et suivis par le moteur (`_mirror_mods`) ; les touches physiques d'un même
  modificateur sont comptées par keycode X11 (Ctrl gauche+droit → un seul
  release après le dernier keycode). `shift` n'entre pas dans `_mirror_mods` :
  il est porté par le drapeau `shift` des événements texte ; le moteur
  n'envoie la touche `shift` (VK 160) down avant puis up après les taps VK
  que pour les majuscules ASCII (`A`–`Z`), car les chiffres et la ponctuation
  atteints avec Shift sur une disposition non QWERTY (AZERTY) sont déjà
  résolus par le keysym. Quand Ctrl/Alt/Meta est tenu, un
  caractère est converti en raccourci VK (`kms.text_vk` puis `INJECT type 3`
  down/up) **sans commit texte** ; un caractère hors jeu VK est ignoré
  (`KmsDialectError`). Sans modificateur, le chemin habituel
  (`kms_input_text` mode `keys` puis repli `commit`) reste inchangé.
* **Répétition automatique** : `KeyRepeater` dans `mirror_input.py` (pur, sans
  X11) répète la touche tenue après un délai `DSP_MIRROR_REPEAT_DELAY`
  (défaut 0.5 s) puis toutes les `DSP_MIRROR_REPEAT_INTERVAL` (défaut 0.05 s) :
  texte → `{"kind":"text","text":…,"repeat":true}`, touche spéciale →
  `{"kind":"key","name":…,"pressed":true,"repeat":true}`. Les
  modificateurs ne sont jamais répétés ; l'état est indexé par keycode X11
  (un changement de Shift entre l'appui et le relâchement n'empêche pas
  l'arrêt de la répétition ; le drapeau shift est conservé pour la répétition
  d'un texte sous Shift). L'état de répétition est remis à zéro sur perte
  de focus, perte de fenêtre (`_release_window`, `stop`) et sortie du pointeur
  hors fenêtre ; les modificateurs ctrl/alt/meta tenus sont alors relâchés
  (`pressed:false` émis via `release_held_modifiers`) avant reset. À l'arrêt
  de la capture, le moteur envoie réellement les releases au téléphone
  (`kms_key(name, pressed=False)`) avant de vider `_mirror_mods`.
* **Molette** : dépend de la saisie X11 passive (à vérifier en réel ;
  `/kms_scroll` reste disponible pour un appel direct).

Limite téléphone 17.20.11 (T47) : le pointeur KMS (socket 36932) n'est armé par
`KmsDbsReceiver` que si `CommonUtils.isLocalDeviceSupportKMShare()` est vrai,
c.-à-d. un appareil **pliant** (`oplus.hardware.type.fold`) sous Oplus OS > 37.
Sur CPH2791 non pliant, `kms_ability_sync` est bien reçu puis ignoré :
`pointer.connected` reste `false`, les routes tactiles renvoient 501 ; le
clavier/texte via `input_service` (socket 36931) fonctionne. `dbs_msg_payload`
est sérialisé en chaîne JSON (format natif) depuis T47.

---

## 5. Tests

* `python3 src/dsp-service/engine/selftest.py` : **285/285 OK** (dont +18 T1
  saisie miroir, +9 T4 revue, +2 T5 AZERTY/sans shift et +1 autostart cast off) — `kms_click` bouton 2 down/up, `kms_long_press`,
  `kms_drag` (type 1/2/1), `kms_move` relatif type 0 vs `drag=True` type 2,
  `kms_input_text("café")` → `key_events` commitText, `dbs_msg_payload` en
  chaîne JSON (T47), `mirror_input` pur (fractions/pixels, masque boutons X11,
  keysyms texte/spécial/mod, arêtes clavier, Ctrl gauche+droit), `KeyRepeater`
  pur (délai 0.5 s / intervalle 0.05 s, env borné >= 0.001 s, release par
  keycode dont Shift changé, drapeau shift répété, reset, modificateurs jamais
  répétés), `release_held_modifiers` + `X11MirrorCapture._release_window`
  (releases émis, état vidé) et raccourcis moteur (ctrl down `keyCode 162`,
  texte `c` sous ctrl → `keyCode 67` down/up sans `key_events`, Shift+t →
  `160`/`84`/`84`/`160`, Ctrl+Shift+t, AZERTY Shift+« 2 » sans `160`, caractère non VK sous shift en commit,
  ctrl up `162 false`, texte après relâchement → chemin VK/commit habituel,
  repeat key/text, reset et releases `162/164/91 false` à l'arrêt/démarrage,
  échec `kms_key` sans effet sur `_mirror_mods`, file pleine conservant `key`).
* `python3 src/dsp-service/selftest.py` : **156/156 OK** (+20 T46) — 56 routes
  au contrat (44 + 12 KMS), toutes les routes `/kms_*` via HTTP Unix (params
  fractions/pixels/hex, `mode=commit`, 400 paramètres, 501 canal déconnecté,
  404 inconnue).
* Suites inchangées à relancer dans la même passe : `selftest_filetransfer.py`,
  `cast-service/ipc/selftest.py`, `cast-service/odmf/selftest.py`,
  `cast-service/selftest_e2e.py`, `rc-service/selftest.py`,
  `harness/shims/neon-bridge/selftest.js`.

---

## 6. Validation réelle à faire (téléphone branché, @lead)

1. Lancer la pile (`./scripts/run-lan.sh` ou équivalent), connecter le tél
   17.x, ouvrir le miroir (tél→PC ou `/start_mirror`) et vérifier
   `[mirror-input] fenêtre miroir attachée xid=…` dans `dsp-service.log`
   (sinon `xwininfo -root -tree` pour le titre et poser
   `DSP_MIRROR_INPUT_TITLE`/`DSP_MIRROR_INPUT_XID`).
2. Depuis la fenêtre miroir : clic simple (doit ouvrir l'app visée), glisser
   (défilement), clavier (champ texte), texte accentué (`é` → `key_events`),
   clic droit/milieu et molette. Vérifier aussi les routes directes avec `curl
   --unix-socket /tmp/oplus-dsp-ipc` (§3) : `kms_status` doit montrer
   `cast.connected=true`, `pointer.connected=true`.
3. Si le pointeur dérive : calibrer `DSP_KMS_MOUSE_GAIN` (défaut 2.0 ; mesuré
   à 3.5 sur un run 17.7.30), ou re-ancrer avec `/kms_move {"fx":0.5,"fy":0.5}`.
   Si le tactile tombe sur une arête, vérifier que l'armement KMS pointeur a
   bien envoyé `SYN_INFO arrange direction=3` (le hello pointeur T43).
4. Si la fenêtre miroir est déplacée/redimensionnée (T45 GtkWindow
   `O+ Connect mirror`) : la capture relit sa géométrie à chaque poll (60 Hz) et
   cible le client Gtk (pas le frame mutter) ; vérifier `[mirror-input] fenêtre
   miroir attachée xid=0x…` = XID client logué par T45, et non le frame.
5. Vérifier au passage la non-régression T44 (miroir vidéo seule) et T45
   (taille/ratio) — la capture ne touche pas au pipeline GStreamer.

---

## 7. Validation réelle du 2026-12-18 (CPH2791, tél non pliant) — clavier OK, pointeur verrouillé tél

- **Clavier PC→tél opérationnel dans la fenêtre miroir** : taper au clavier
  (souris dans `O+ Connect mirror`, fenêtre focus) écrit sur le téléphone :
  « qcd » puis `BackSpace` → « qc » dans la barre de recherche, via
  `INJECT type 3` (VK) sur le socket KMS **cast** (36931) → `CastHandlePcInject`
  → `injectKey via uinput` → `KEYLOG` (`KEY_1`…). Les touches nommées
  (`backspace`, `enter`, `tab`, flèches…) passent par le même canal
  (`kms.key`).
  - **Capture clavier** : `X11MirrorCapture` ne lit `XQueryKeymap` que si la
    souris est **dans** la fenêtre (`inside`) **et** que la fenêtre a le focus X
    (`_is_focused`) — cliquer dans la fenêtre pour lui donner le focus puis
    taper ; garder le curseur dessus.
  - **Ordre des modes** : le worker mirror-input essaie désormais `keys` (VK,
    `INJECT type 3`) d'abord et ne retombe sur `key_events` (IME commitText)
    que pour les caractères non encodables (`é`). Mesuré : `key_events` sur
    `Oplus_Cast` reçoit `recipients=1` mais n'écrit rien sur ce tél ; les
    touches VK écrivent (uinput).
- **Pointeur (souris/tactile) verrouillé côté tél (non corrigeable PC)** :
  `isLocalDeviceSupportKMShare()` false sur CPH2791 non pliant
  (`hasFeature("oplus.hardware.type.fold")` false) → aucun socket pointeur
  (36932) ; `move`/`click`/`scroll` dans le miroir sont ignorés silencieusement
  (`KmsNotConnected`), `/kms_tap`/`/kms_key` pointeur → 501. Clavier/texte
  reste OK par le cast.
- **T47 (payload databus)** confirmé en réel : `CastDbsReceiver` logue
  `payload "{\"key\":\"cast_ability_sync\",\"value\":\"…\"}"` (chaîne JSON) et
  aucune `JsonSyntaxException` depuis.

## 8. Repli souris/tactile par adb USB (pointeur KMS refusé par le tél)

- `engine/adb_input.py` (`AdbTouch`) : quand `KmsInputServer.connected("pointer")`
  est faux (cas CPH2791 non pliant, garde `isLocalDeviceSupportKMShare`), les
  événements pointeur de la fenêtre miroir sont rejoués par
  `adb [-s serial] shell input` : `press`+`release` bouton gauche → `tap`
  (ou `swipe` si déplacement ≥ 24 px), `scroll` → `swipe` court.
  - Binaire : `DSP_ADB_BIN`, sinon `adb` du PATH, sinon
    `~/Android/Sdk/platform-tools/adb` (recherché à la construction de l'objet).
  - Désactivable avec `DSP_ADB_INPUT=0` ; serial forcé par `DSP_ADB_SERIAL`.
  - Échec adb → inhibé 10 s (log `[adb-input] adb échoue …`).
- Validé en réel (21:49–21:50, tél branché USB) : clic sur la flèche retour
  dans le miroir → `EntranceHomeActivity` ; clic sur la carte « PC » →
  `ComputerLinkActivity` ; glissement vers le haut → la page défile
  (Screencast, notifications, presse-papiers…). Le clavier reste sur le canal
  KMS cast (VK/uinput) — tester avec `xdotool mousedown 1; sleep 0.15;
  mouseup 1` (la capture poll à 60 Hz : un clic < 30 ms peut être manqué).
- Sans câble USB/débogage, seul le clavier (cast) reste disponible ; le
  pointeur dépend du verrou tél (pliant).

## 9. Réglages validés le 2026-12-19 (CPH2791 en Wi-Fi, cast-service webrtcbin)

- **Candidats ICE** : le tél 17.x annonce 5 candidats (2 × 192.168.1.18, 172.30.193.167,
  172.18.11.218, 127.0.0.1) + IPv6/TCP ; le PC ne garde que l'IPv4 UDP du même /24
  (`is_useful_remote_candidate`) et n'annonce que son IPv4 LAN host (pas de `srflx`
  en LAN, `is_useful_ice_candidate(candidate, local_ip)`). Sans ce filtre :
  bascules `connected ↔ completed` en boucle puis `ICE failed` à ~67 s.
- **Cible d'encodage** : `720x1568@30` par défaut (`CAST_FALLBACK_WIDTH/HEIGHT=720/1568`,
  `CAST_DEFAULT_FPS=30`). À 1272x2772@60 le tél encodait ~5,6 Mbps (il ne respecte
  pas `b=AS:2000`) : socket ICE saturé (`RcvbufErrors` 400-900/s), vidéo figée ~50 s.
  À 720x1568@30 : ~1,5 Mbps, 30 i/s, `dropped` 0, session stable > 10 min.
- **`image_quality`** (`auto`/`720`/`1080`/`1440`) plafonne la largeur demandée :
  `auto`/`720` → 720 ; `1080` → 1080x2354 ; `1440` → 1440x3136. Mesuré : 1080x2354@30
  → ~2,9 Mbps et drops (~600/s) car la plage SDP reste 500..2000 kbps (fenêtre
  1280x720 → palier 720p-) : garder `auto`/`720` en Wi-Fi LAN.
- **Audio** : bus séparé (T48), 50 trames/s continu, non affecté par la vidéo.
- **Latence** : changement d'écran visible dans la fenêtre miroir en < 0,3 s.
- **Limite tél** (Lot D) : quand l'app O+ Connect n'est plus au premier plan, le tél
  réduit la capture à ~1 i/s et ne la rétablit pas au retour (un SET_PARAMETER à
  chaud ne la réveille pas) → rester sur l'app ou reconnecter.
- **Découverte** : le Wi-Fi du tél peut se couper seul (`Wi-Fi is disabled`) → plus
  de QUERY SDP, appareil « hors ligne » dans l'app ; réactiver le Wi-Fi.
  `svc power stayon true` évite que l'écran s'éteigne (60 s) pendant les tests.
- **Auto-accept** : `scripts/auto-accept.py` est lancé par `scripts/run-lan.sh`
  (pidfile `auto-accept.pid`, coupé par `--stop`), `HARNESS_EXIT_MS=0` par défaut.
- **Ré-armement KMS cast** : illimité avec backoff (1 s → 5 s → 10 s plafonné).

### Correctifs du 19/12 soir (audit)

- **Fermeture réelle sur erreur** : `_handle_error` ferme le média (`close_media=True`) ;
  `_handle_audio_error` ferme la seule session média audio.
- **Reprise auto du miroir** (échec ICE, lien perdu, `MediaSession` impossible) :
  `SignalingServer.schedule_restart` relance le miroir à 3 s / 10 s / 30 s (3 tentatives,
  ré-échelonnées puis abandon ; compteur conservé à la reconnexion, remis à zéro sur la 1re
  trame décodée ou un `/start_mirror` manuel), annulée par `/stop_mirror`, `/stop_all_cast`,
  `REMOTE_DISCONNECT`, `/start_mirror` ou l'arrêt du service ; trigger via
  `synergy_trigger.notify_start_mirror` (injecté par `main.py`).
  `CAST_AUTO_RESTART=0` désactive, `CAST_RESTART_DELAYS="3,10,30"` surcharge les délais.
- **Plage de débit** : dérivée du palier de la largeur cible (cible 720 → 1280x720 → 500..2000 kbps ;
  cible 1080 → palier 1080p) ; `1280x720` dès que `main_window_bounds` est inconnue (plus de 10 000 kbps).
- **Qualité** : largeur cible plafonnée par le palier de la fenêtre (`quality.window_width_cap`)
  en plus d'`image_quality` (auto/720 → 720 ; 1080 → 1080 si la fenêtre le soutient, sinon 720).
- **Bitrate** : max `bytes-received` agrégé, horodatage à la réception, intervalle < 0,25 s
  ignoré (fin du `bitrate=0kbps` intermittent).
- **Logs** : TIMESYNC limité à 1 ligne / 5 s ; `emulator_trigger` remonte stderr adb en échec.

La limite tél (app en arrière-plan / écran verrouillé → capture à ~1 i/s) reste côté téléphone :
l'auto-reprise relance le miroir quand le tél est de nouveau capturable, bornée à 3 tentatives.
Ces correctifs restent à rejouer sur le téléphone (session 10 min + coupure volontaire → reprise auto).
