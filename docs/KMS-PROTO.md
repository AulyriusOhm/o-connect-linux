# Socket KMS « entrée PC → téléphone » 17.x — protocole, crypto et câblage Linux (T28)

Statut : **reverse partiel honnête**. Le format de trame, les deux canaux TCP et les
corps `INJECT` sont établis (sources téléphone 17.x extraites avant purge + preuves
live du 11–12/11 dans `../../oconnect-linux/docs/INPUT.md`). Le **format exact de
`MessageCrypto`** (dérivation de clé + layout nonce/tag) **n'a pas pu être revérifié
sur l'APK 17.x dans cette passe** : les APK 17.x n'étaient plus disponibles
(`/tmp` purgé) et les APK de l'émulateur (AccessoryFramework 16.12.30,
OPSynergy 14.10.90, MyDevices 16.7.5, Screencast) ne contiennent **aucune** des
classes KMS (jadx complet : 0 occurrence de `MessageProtocol`, `MessageCrypto`,
`CastSocketInputHost`, `InputServiceManager`, `HandlePcInject`, `KmsInput`,
`keymouselink` dans les 4 sources décompilées).

Sources encore disponibles et utilisées ici :

* extraits verbatim 17.7.30 versionnés dans le dépôt
  `oconnect-linux/docs/reverse/apk/extraits/opsynergy/` :
  `p054pc/cast/socket/{CastSocketInputHost,MessageProtocol}.java`,
  `p054pc/cast/inputservice/scene/InputServiceManager.java`,
  `p054pc/cast/inputmanager/CastHandlePcInject.java`,
  `p054pc/cast/constants/CastDispatchMessage.java`,
  `p054pc/cast/protocol/CastMessage.java`,
  `keymouselink/inputmanager/{KmsInputManager,KmsHandlePcInject}.java` ;
* relevé 17.20.11 (CPH2791) `docs/livrables-2026-12-18/phone17_features.md`
  (§0 canal D, §2.1–2.2, §3, §5.3) ;
* preuves live 17.7.30 `oconnect-linux/captures/input_kms_*.txt|json|png` et
  `docs/INPUT.md` §2, §3, §7 (armement databus, `MOVE_IN`, dialectes séparés) ;
* `docs/PAUSE-2026-12-18.md`, `docs/livrables-2026-12-18/matrice_1to1.md`.

Implémentation Linux : `src/dsp-service/engine/kms.py` + câblage
`src/dsp-service/engine/__init__.py` (`DspEngine._arm_kms`, `kms_*`) et
`src/dsp-service/main.py` (`on_event("kms")` → `onLogBroadcast`).

---

## 1. Deux sockets, une même trame

| canal | armement databus | socket (défaut) | récepteur tél | `INJECT` acceptés |
|---|---|---|---|---|
| **cast / clavier** | `Oplus_Cast` clé `input_service` (dispatch 61) → `InputServiceManager.parseKmsSocketInfo` → `CastSocketInputHost.start` | TCP **36931** (`DSP_KMS_PORT` / `OCONNECT_INPUT_PORT`) | `CastHandlePcInject.handlePcInputMessage` | `type` 3 / 7 / 8 seulement |
| **pointeur KMS** | `Oplus_KeyMouseLink` clé `kms_ability_sync`, `KmsMessage{msg_cmd:"pc_device_info", msg_body:<KmsLinkSync>}` | TCP **36932** (`DSP_KMS_POINTER_PORT` / `OCONNECT_INPUT_KMS_PORT`) | `KmsHandlePcInject.handlePcInputMessage` + `KmsInputManager.handleMoveInMessage` | `type` 0/1/2/3/4/5/7/8/9 + event 2 `MOVE_IN` |

Dans les deux cas **le téléphone est client TCP** et se connecte au PC ; le PC
écoute. C'est le PC qui pousse les entrées. Un corps du mauvais dialecte n'est
pas rejeté avec erreur : le téléphone logue `Unknown message type: N` et jette.

Le canal cast **ne fait pas de tactile** (`CastHandlePcInject` n'a que 3/7/8) :
tap/swipe/molette passent par le socket pointeur (canal `Oplus_KeyMouseLink`).

## 2. Trame `MessageProtocol` (24 octets, gros-boutiste)

```
off  0  u16 magic = 0xAB12 (-21742)      off 12  i32 sequence
off  2  u8  version = 1                  off 16  i64 timestamp (ms)
off  3  u8  event_type                   off 24  body (JSON UTF-8)
off  4  u16 flags (bit0 = chiffré)       off 6   i32 length du body
off 10  u16 reserved (0)
```

`MAX_MESSAGE_LENGTH = 1048576`. `MessageProtocol.MessageHeader.fromBytes` refuse
un magic ≠ `-21742` (`ProtocolException("Invalid magic number")`).

Événements (`MessageProtocol.EVENT_TYPE_*`) :

| valeur | nom | sens | corps |
|---|---|---|---|
| 1 | `SYN_INFO` | les deux | `{"sync_t":"resolution","width":1272,"height":2772,"density":3.5}` ; `{"sync_t":"arrange","count":1,"direction":3}` |
| 2 | `MOVE_IN_REQ` | PC → tél | `{"pctX":0.5,"pctY":0.5}` — **fractions 0..1** (malgré le nom, pas des pixels) |
| 3 | `INJECT_REQ` | PC → tél | `{"type":…}` (§4) ; tél → PC = `KmsMotionEvent` / `KmsKeyEvent` |
| 4 / 5 | `HEARTBEAT_REQ` / `RESP` | les deux | `{"heartbeat_id":<ms>}` — la réponse **réémet le même id** |
| 6 | `DEVICE_ID_SYNC` | les deux | `{"deviceid":"android_cast_phone","supportEncrypt":0\|1}` |
| 7 | `CAST_APP_MESSAGE` | les deux | `CastMessage` JSON (ex. `enable_key_event`, `synergy_pc_update_cursor_position`, `synergy_pc_input_mode_stop`) |
| 100 | `KEEP_ALIVE` | les deux | `alive` |

### Handshake observé (implémenté dans `kms.py`)

1. Le téléphone se connecte et envoie immédiatement `DEVICE_ID_SYNC` (event 6).
   Le PC n'émet rien avant cette première trame (une trame non sollicitée peut
   provoquer un RST côté téléphone).
2. Le PC répond `SYN_INFO` (résolution 1272×2772, densité 3.5) puis
   `DEVICE_ID_SYNC` (`supportEncrypt` 0 en clair, 1 si chiffrement validé).
   Sur le canal **pointeur**, il envoie en plus `SYN_INFO arrange direction=3`
   (« pair au-dessus ») : sans ça `adjustMoveInPosition` épingle l'axe
   perpendiculaire (x=13 ou y=13) et un tap tombe sur une arête.
3. Heartbeats : `HEARTBEAT_REQ` → `HEARTBEAT_RESP` avec le **même** `heartbeat_id`.
4. Le silence n'est pas une mort : le téléphone ne bat pas sur ce socket entre
   deux reconnexions. Seul EOF/RST ferme le lien. Ne pas rejouer
   `kms_ability_sync` pour une session déjà armée (chaque `pc_device_info` fait
   ouvrir un nouveau `ClientSocket`).

## 3. `MessageCrypto` — établi / hypothèse / à revérifier

**Établi (verbatim `CastSocketInputHost` / `KmsInputManager` 17.7.30)** :

* clé dérivée du mot de passe de session (`randomPwd` porté par `input_service` /
  `KmsLinkSync`) : `MessageCrypto.generateKeyFromPassword(password)` rend **16
  octets** (garde `length == 16`) ;
* `MessageCrypto.encryptBody(body, clé)` / `decryptBody(body, clé)` par corps ;
* validation croisée par `testData` (base64) :
  `validatePeerEncryption(base64decode(testData), clé, "1234abcd")` — le clair
  attendu est la constante `SOCKET_ENCRYPTION_TEST_DATA = "1234abcd"` ; si
  `randomPwd` ou `testData` est vide / la validation échoue, le téléphone reste
  en **clair** (`run plaintext`) ;
* `flags & 1` = corps chiffré ; `CastSocketInputHost.decryptIfNeeded` jette une
  trame chiffrée si `mEncryptionValid == false` ;
* `sendInfoSyncMessageLocked` envoie `DEVICE_ID_SYNC` en clair avec
  `supportEncrypt = 1|0` ; les heartbeats ne sont pas chiffrés.

**Inconnu (non déterminable sans l'APK 17.x)** :

* algorithme exact de `generateKeyFromPassword` (MD5 ? SHA-256 tronqué 16 o. ?
  PBKDF2 ? sel fixe ?) ;
* layout du corps chiffré (nonce 12 o. préfixé ? IV dérivé ? tag GCM 16 o. en fin
  ou séparé ? AAD éventuelle ?), mode exact (AES/GCM/NoPadding probable, clé 16 o.
  ⇒ AES-128-GCM) ;
* format de `DecryptResult` / `PeerEncryptionValidationResult` (succès, message).

`engine/kms.py` isole cette couche derrière un codec :

* `PlaintextCodec` — défaut, chemin **établi** (`randomPwd`/`testData` vides) ;
* `AesGcmCodec` — **hypothèse candidate**, opt-in uniquement via
  `DSP_KMS_CRYPTO=aes-gcm-candidate` (+ `DSP_KMS_PASSWORD`, `DSP_KMS_TEST_DATA`) :
  clé = SHA-256(mot de passe)[:16], corps = `nonce(12) || AES-128-GCM(plain)`,
  pas d'AAD ; `make_test_data()` = base64(encryptBody("1234abcd")) ;
  `validate_peer_encryption(testData)`.

⚠️ Ne pas activer le codec candidat contre le vrai téléphone avant d'avoir
revérifié `MessageCrypto` sur l'APK 17.20.11. En clair (défaut), le canal est
celui qui a été prouvé en live.

## 4. Corps `INJECT` (`MessageProtocol` event 3)

### 4.1 Canal cast — clavier seulement (`CastHandlePcInject`)

| `type` | JSON | effet |
|---|---|---|
| 3 | `{"type":3,"pressed":true,"keyCode":27,"platform":2,"modifier":0}` (+ `"displayId":N` optionnel) | touche ; `keyCode` = **code Windows VK** (`platform` 2 = Windows, 1 = macOS) ; `pressed` est inversé en `action` (`!pressed ? 1 : 0`) |
| 7 | `{"type":7,"flags":131072}` | modificateur Mac (`handleMacModifier`) |
| 8 | `{"type":8}` | caps lock Mac (`handleMacCaps`) |

`handleKeyEvent` exige `pressed`, `keyCode` et `modifier` ; `platform` 2 lit un VK
Windows (`KeyCodeMapper.windowsToLinux`). Touches spéciales Android
(`getSpecialAndroidKeyCode` : platform 2 `106→17`, `27→4` BACK ; platform 1
`67→17`, `53→4` BACK). `resolveTargetDisplayId` lit `displayId` (défaut 0 ;
`-1` = fenêtre app ciblée). Les touches Android pures (HOME 3, APP_SWITCH 187,
volume, power) n'ont pas de VK et sont jetées ; HOME/APP_SWITCH passent par le
geste 3 doigts du canal pointeur (`type` 9).

Codes VK retenus (`engine/kms.py` `WINDOWS_VK`) : `back`/`escape` 27, `enter` 13,
`tab` 9, `space` 32, `del`/`backspace` 8, `home` 36, `end` 35, `pageup` 33,
`pagedown` 34, flèches 37–40, modificateurs 160/162/164/91, `caps` 20.

### 4.2 Canal pointeur KMS (`KmsHandlePcInject`)

| `type` | JSON | effet |
|---|---|---|
| 0 / 2 | `{"type":0,"deltaX":12,"deltaY":-4}` | souris relative (`handleMouseMove`) ; 0 et 2 ont le même handler |
| 1 | `{"type":1,"buttonType":0,"pressed":true}` | clic 0/1/2 = gauche/droit/milieu |
| 3 | `{"type":3,"keyCode":4,"platform":2,"pressed":true,"modifier":0}` | touche (même corps que cast, sans `displayId`) |
| 4 | `{"type":4,"magnification":0.3,"phase":4}` | pincement 2 doigts ; `magnification` incrémental ; `phase` 1 DOWN, 4 MOVE, 8 UP |
| 5 | `{"type":5,"deltaX":0,"deltaY":-3,"platform":2,"isContinuous":false,"scrollPhase":2,"momentumPhase":0}` | molette ; `isContinuous=false` = roue (kind 0) ; `true` = piste tactile (exige un curseur déjà placé) |
| 6 | — | **rejeté** (`Unknown message type: 6`) ; l'absolu est l'event 2 `MOVE_IN` |
| 7 / 8 | `{"type":7,"flags":…}` / `{"type":8}` | modificateurs / caps Mac |
| 9 | `{"type":9,"touches":[{"x":0.4,"y":0.3,"phase":1},…]}` | geste 3 doigts ; `x` × largeur, `(1-y)` × hauteur ; tableau vide = fin (fourchette = BACK ; glissement haut ≤ 500 ms = HOME, > 500 ms = APP_SWITCH) |

`MOVE_IN` (event 2) : `pctX` × largeur, `pctY` × hauteur, puis
`adjustMoveInPosition(percentX, percentY, mDirection)` épingle l'axe
perpendiculaire à l'arête selon la direction (`arrange` 3 = pair au-dessus ⇒
`y=13`, `x` conservé ; clamp `[13, w-13] × [13, h-13]`). Le curseur est ensuite
déplacé en relatif (`type` 0, `delta = pixels / gain`) ; le gain mesuré est
~2.0 (`DSP_KMS_MOUSE_GAIN` / `OCONNECT_INPUT_MOUSE_GAIN`). Les `MOUSE_MOVE` à
moins de 5 ms d'écart voient leurs deltas divisés par deux côté téléphone : le
pont espace les trames de 8 ms minimum.

Un **tap** = `MOVE_IN` + `type 0` (reste du trajet) + `type 1` down + `type 1` up.
Un **appui long** = `type 1` down, pause, `type 1` up. Un **glisser** =
`type 1` down + `type 2` (ou `type 0`) + `type 1` up.

### 4.3 Texte

Deux voies dans le code, selon ce que le téléphone attend :

1. **Touches VK par le socket** (`KmsInputServer.text`) : caractères envoyés un
   par un en `INJECT type 3` down/up (codes VK ASCII, `text_vk`) sur le canal
   cast s'il est connecté, sinon pointeur — chemin éprouvé 17.7.30
   (`/type` du pont). Jeu supporté : alphanumériques ASCII, espace et
   `.,-=/;\'[]\\\`` + `\n\t` ; hors jeu → `KmsDialectError`.
2. **Databus `Oplus_Cast` clé `key_events`** (dispatch 23, `TYPE_COMMIT_TEXT`) :
   `CastMessage{msg_type:23, msg_body:<texte>, msg_value:0, client_id:0}` ; le
   téléphone `InputServiceManager.execute(23, msg)` poste
   `CastMessage(23, null, msg_body, 0, 0)` sur l'EventBus de l'IME synergy.
   Exposé par `DspEngine.kms_publish_text()` / `kms.key_events_payload()`.
   Voie IME 17.20.11 (`CastInputService`), à valider avec le tél branché.

## 5. Armement databus (publié par `DspEngine._arm_kms` à la session prête)

### 5.1 `Oplus_Cast` / `input_service` (61)

`{"key":"input_service","value":"<CastMessage JSON>"}` où :

```json
{"msg_type":61,"msg_desc":null,
 "msg_body":"{\"kms_socket_port\":36931,\"local_ip\":\"192.168.42.75\",\"display_id\":-1,\"event_type\":\"connect\"}",
 "msg_value":0,"client_id":0}
```

`InputServiceManager.parseKmsSocketInfo` lit `kms_socket_port` (> 0),
`local_ip` (non vide), `display_id` (≥ 0 cible un écran ; -1 = défaut),
`randomPwd`, `testData`, et `event_type` (`"connect"` ou `"window_switch"`).
`event_type="window_switch"` avec le **même port** déjà actif ne reconnecte pas :
`setTargetDisplayId(display_id)` seulement (les touches tenues et l'uinput
`pc_cast` survivent). Un port différent est traité comme un nouveau `connect`.
Le champ `msg_desc` est ignoré par Gson mais présent dans le payload observé.

### 5.2 `Oplus_KeyMouseLink` / `kms_ability_sync`

Enveloppe `KmsMessage` **snake_case obligatoire** :
`{"client_id":0,"msg_body":"<KmsLinkSync JSON>","msg_cmd":"pc_device_info","msg_type":0,"msg_value":0}`.
Un seul `pc_device_info` par session (sinon le téléphone ouvre un socket de plus).

`KmsLinkSync` **snake_case**, `version` en **chaîne**, rôles inversés :
`remote_*` = téléphone, `local_*` = PC ; `remote_device_type:8`,
`local_device_type:0` ⇒ `shouldBeSocketServer=false` ⇒ le téléphone est client
vers `local_ip:socket_port` :

```json
{"remote_device_type":8,"local_device_type":0,"remote_device_ip":"<tél>",
 "local_ip":"<PC>","version":"1","mode":0,
 "local_device_id":"<id PC 6 o. hex>","remote_device_id":"<id tél>",
 "local_device_name":"<nom PC>","remote_device_name":"<nom tél>",
 "connection_type":0,"socket_port":36932,"randomPwd":"","testData":""}
```

Ordre d'émission : `input_service` puis `kms_ability_sync` **séparés > 1 ms**
(`await asyncio.sleep(0.01)` dans `_arm_kms`) : le DBR du datatrans déduplique
par `(source, seq)` et `seq` vaut l'horloge en millisecondes.

## 6. Implémentation Linux (`src/dsp-service/engine/kms.py`)

* `KmsInputServer` : deux serveurs TCP asyncio (`cast` + `pointer`), un lien
  courant par canal ; anciennes connexions laissées ouvertes jusqu'à EOF (le
  téléphone jette son état KMS si on ferme un vieux lien).
* `DspEngine.start()` démarre les deux écouteurs et expose
  `ports["kms"]` / `ports["kms_pointer"]` ; `_on_session_ready` publie
  l'armement via `cast_mod.send_first_rank` (`input_service`) puis
  `session.send_dbs("Oplus_KeyMouseLink", …)`.
  `DSP_KMS_ENABLE=0` désactive ; `DSP_KMS_PORT=0` / `DSP_KMS_POINTER_PORT=0`
  = ports éphémères (tests).
* API `KmsInputServer` (et enveloppes `DspEngine.kms_*`) : `tap(x, y,
  display_id=None)`, `swipe`, `scroll(delta_x, delta_y)`, `key`, `text`,
  `move`, `pinch`, `three_finger`, `kms_publish_text`, `kms_switch_display`,
  `kms_state()`. `KmsNotConnected` si le canal requis n'est pas connecté.
* Événements : `on_event("kms", {"event": connected|hello|device_id_sync|
  heartbeat|cast_app_message|inject|armed|disconnected|…})` ; le socle
  `main.py` les relaie sur le flux IPC existant `onLogBroadcast`
  (`{"event":"kms","data":…}`) sans ajouter d'événement hors vocabulaire.
* Codec isolé (`PlaintextCodec` / `AesGcmCodec`), trame isolée
  (`frame`/`parse_header`/`parse_frame`/`read_frame`).

## 7. Ce qui reste à vérifier avec le téléphone rebranché (APK 17.20.11)

1. Décompiler l'APK 17.20.11 (OPSynergy `pcconnection`/AccessoryFramework) et
   confirmer / relever :
   * `com.oplus.linker.pc.cast.socket.MessageProtocol` (magic `-21742`, layout
     24 o., `EVENT_TYPE_*`) et `MessageCrypto` :
     `generateKeyFromPassword`, `encryptBody`, `decryptBody`,
     `validatePeerEncryption`, `DecryptResult`, `PeerEncryptionValidationResult` ;
   * `CastSocketInputHost` : `start`, `stop`, `setSessionEncryptParams`,
     `setSessionEncryptionParams`, `sendInfoSyncMessageLocked`,
     `sendInputServiceJson`, `setTargetDisplayId`, `scheduleUnregisterSynergyIme`,
     `ClientSocket` (direction, timeout 5000 ms, retry 1) ;
   * `CastHandlePcInject.handlePcInputMessage` / `handleKeyEvent` /
     `handleMacModifier` / `handleMacCaps` / `platformToLinuxCode` /
     `getSpecialAndroidKeyCode` (tables VK → Linux) ;
   * `InputServiceManager.execute(61)` / `parseKmsSocketInfo` /
     `parseEventType` et `InputServiceUtil.getDisplayIdByClientId` ;
   * `com.oplus.linker.keymouselink.socket.MessageCrypto` ;
     `KmsInputManager.onKmsConnected` / `handleSyncData` /
     `handleMoveInMessage` / `extractPeerEncryptInfo` ;
     `KmsHandlePcInject.handlePcInputMessage` (types 0/1/2/3/4/5/7/8/9,
     `handleMouseMove`, `handleMouseClick`, `handleKeyEvent`, `handleZoom`,
     `handleMouseScroll`, `handleMultiGesture`, seuils 5 ms / 10 ms / 500 ms) ;
     `KmsMsgSyncImpl.KmsLinkSync` / `KmsMessage` (noms `@SerializedName`) ;
     `MultiTouchGestureHandler`, `PopulateMessageHelper` (`KmsMotionEvent` /
     `KmsKeyEvent`) ;
   * `com.oplus.linker.pc.cast.inputservice.CastInputService` et le traitement
     EventBus de `CastMessage.TYPE_COMMIT_TEXT=23` (texte IME) ;
   * constantes `CastSocketConstants.DEFAULT_KMS_SOCKET_PORT`,
     `CLIENT_CONNECT_TIMEOUT_MS`, `CLIENT_CONNECT_RETRY_COUNT`.
2. Preuves live à refaire (aucune n'a été lancée dans T28) :
   * recevoir `input_service` + `kms_ability_sync` (logs `CastDbsReceiver`,
     `KmsDbsReceiver`, `KmsMsgSyncImpl`) et voir les deux connexions TCP entrantes
     (ports 36931/36932 ou ceux de `DSP_KMS_PORT`/`DSP_KMS_POINTER_PORT`) ;
   * vérifier `CastSocketInputHost.onMessageReceived` type 3 + `injectKeyWithUinput`
     pour `kms_key("home")` / `kms_text("bonjour")` ;
   * vérifier `KmsInputManager` / `KmsHandlePcInject` pour `tap`, `swipe`,
     `scroll` (et calibrer `DSP_KMS_MOUSE_GAIN` si le curseur dérive) ;
   * vérifier le chemin texte `key_events` (`DSP_KMS`/`kms_publish_text`) vs
     touches VK, et le multi-écran (`window_switch` + `displayId`) ;
   * si `randomPwd`/`testData` sont utilisés : relever l'algo exact dans
     `MessageCrypto`, remplacer `AesGcmCodec` (classe isolée) et valider le
     `supportEncrypt=1` + trames chiffrées dans les deux sens.

## 8. Tests ajoutés (sans adb ni pile live)

`src/dsp-service/engine/selftest.py` — section « KMS (T28) » (159 → 201 checks sur master après T33/T34/T28) :

* publication `input_service` (Oplus_Cast, CastMessage 61, champs
  `kms_socket_port`/`local_ip`/`display_id`/`event_type`) et
  `kms_ability_sync` (Oplus_KeyMouseLink, KmsMessage/KmsLinkSync snake_case,
  rôles inversés, port pointeur) à l'ouverture de session ;
* faux client KMS cast : silence avant la 1re trame, envoi `DEVICE_ID_SYNC`,
  réception du hello `SYN_INFO`+`DEVICE_ID_SYNC`, heartbeat à id réémis,
  `kms_key("home")` (type 3 keyCode 36 down/up), `kms_text("hi")` (72/73),
  `kms_publish_text` (`key_events` CastMessage 23) ;
* faux client KMS pointeur : hello + `arrange direction=3`, `kms_tap(636,1386)`
  (`MOVE_IN` fractions + type 0 relatif + clic type 1 down/up), `kms_scroll`
  (type 5), `kms_swipe` (type 0 + clic tenu + type 2 + relâche) ;
* état/événements, fermeture des liens (`kms` disconnected), `KmsNotConnected` ;
* trame 0xAB12 (encode/décode, magic invalide), `PlaintextCodec` et
  `AesGcmCodec` candidat (round-trip, `testData` valide/invalide, tag altéré).

`src/dsp-service/selftest.py` — 1 check : `on_event("kms")` relayé sur
`onLogBroadcast`.
