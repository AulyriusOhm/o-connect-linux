# Socket KMS « entrée PC → téléphone » 17.x — protocole, crypto et câblage Linux (T28, revérifié T43)

Statut : **protocole et cryptographie confirmés sur l'APK réel OPSynergy 17.20.11**
(T43, 2026-12-18) — `com.oplus.linker.pc.cast.*` et
`com.oplus.linker.keymouselink.*` décompilés depuis
`/home/user/Documents/perso/developpement/oconnect_emulator/apks17/OPSynergy.apk`
(classes2/5/6/7 ; les APK AccessoryFramework 17.101.13, HeyCast 17.0.020 et
MyDevices 17.25.15 ne contiennent **aucune** classe KMS : 0 occurrence de
`MessageCrypto`, `MessageProtocol`, `CastHandlePcInject`, `kms_ability_sync`,
`randomPwd`, `kms_socket_port`, `1234abcd`, `keymouselink`,
`InputServiceManager`, `CastSocketInputHost` dans leurs dex).

Le format de trame, les deux canaux TCP, les corps `INJECT`, l'armement databus
et **`MessageCrypto`** sont établis par le code du téléphone ; les preuves live
antérieures (17.7.30, `../../oconnect-linux/captures/input_kms_*.txt|json`,
`docs/INPUT.md`) restent la référence pour les enchaînements observés.

Implémentation Linux : `src/dsp-service/engine/kms.py` + câblage
`src/dsp-service/engine/__init__.py` (`DspEngine._arm_kms`, `kms_*`) et
`src/dsp-service/main.py` (`on_event("kms")` → `onLogBroadcast`).

---

## 1. Deux sockets, une même trame

| canal | armement databus | socket (défaut) | récepteur tél | `INJECT` acceptés |
|---|---|---|---|---|
| **cast / clavier** | `Oplus_Cast` clé `input_service` (dispatch 61) → `InputServiceManager.parseKmsSocketInfo` → `CastSocketInputHost.start` | TCP **36931** (`CastSocketConstants.DEFAULT_KMS_SOCKET_PORT`, `DSP_KMS_PORT` / `OCONNECT_INPUT_PORT`) | `CastHandlePcInject.handlePcInputMessage` | `type` 3 / 7 / 8 seulement |
| **pointeur KMS** | `Oplus_KeyMouseLink` clé `kms_ability_sync`, `KmsMessage{msg_cmd:"pc_device_info", msg_body:<KmsLinkSync>}` | TCP **36932** (`KmsLinkSync.socket_port` ; `DSP_KMS_POINTER_PORT` / `OCONNECT_INPUT_KMS_PORT`) | `KmsHandlePcInject.handlePcInputMessage` + `KmsInputManager.handleMoveInMessage` | `type` 0/1/2/3/4/5/7/8/9 + event 2 `MOVE_IN` |

**Le téléphone est client TCP** dans les deux cas (`CastSocketInputHost.start` :
`new ClientSocket(remotePcIp, port, 5000, 1, …)` ; `KmsInputManager` :
`shouldBeSocketServer(peer PC)` rend `false` quand le pair est un PC (type
`convertToKmsDeviceType` 10/11) → `new ClientSocket(peerIp, socket_port, 5000,
1, …)`). Le PC écoute. Un corps du mauvais dialecte n'est pas rejeté avec
erreur : le téléphone logue `Unknown message type: N` et jette.

Constantes de socket (`ClientSocket`, `CastSocketConstants`, `KmsDeviceInfo`) :
`CLIENT_CONNECT_TIMEOUT_MS = 5000`, `CLIENT_CONNECT_RETRY_COUNT = 1`,
`READ_TIMEOUT_MS = 30000`, `MAX_MESSAGE_SIZE = 1048576`, `KMS_SERVER_TEST_PORT
= 36931` (port de repli si `socket_port <= 0` dans `KmsLinkSync`).

Le canal cast **ne fait pas de tactile** (`CastHandlePcInject` n'a que 3/7/8 :
touche, modificateur Mac, caps Mac) : tap/swipe/molette/zoom/3 doigts passent
par le socket pointeur (canal `Oplus_KeyMouseLink`).

## 2. Trame `MessageProtocol` (24 octets, gros-boutiste)

```
off  0  u16 magic = 0xAB12 (-21742)      off 12  i32 sequence
off  2  u8  version = 1                  off 16  i64 timestamp (ms)
off  3  u8  event_type                   off 24  body (JSON UTF-8)
off  4  u16 flags (bit0 = chiffré)       off  6  i32 length du body
off 10  u16 reserved (0)
```

`MAX_MESSAGE_LENGTH = 1048576` ; `MessageHeader.fromBytes` exige 24 octets et
magic `-21742` (`ProtocolException("Invalid magic number")`).

Événements (`MessageProtocol.EVENT_TYPE_*`) :

| valeur | nom | sens | corps |
|---|---|---|---|
| 1 | `SYN_INFO` | les deux | `{"sync_t":"resolution","width":1272,"height":2772,"density":3.5}` ; `{"sync_t":"arrange","count":1,"direction":3}` |
| 2 | `MOVE_IN_REQ` | les deux | `{"pctX":0.5,"pctY":0.5}` — **fractions 0..1** (malgré le nom, pas des pixels) |
| 3 | `INJECT_REQ` | les deux | `{"type":…}` (§4) ; tél → PC = `KmsMotionEvent` / `KmsKeyEvent` |
| 4 / 5 | `HEARTBEAT_REQ` / `RESP` | les deux | `{"heartbeat_id":<long>}` — la réponse **réémet le même id** (son timestamp de trame sert au calcul d'offset) |
| 6 | `DEVICE_ID_SYNC` | les deux | `{"deviceid":"android_cast_phone","supportEncrypt":0\|1}` |
| 7 | `CAST_APP_MESSAGE` | tél → PC (cast) | `CastMessage` JSON (`enable_key_event`, `synergy_pc_update_cursor_position`, `synergy_pc_input_mode_start\|stop`) |
| 100 | `KEEP_ALIVE` | les deux | `"alive"` |

Traitement côté téléphone (`onMessageReceived`) :

* **cast** (`CastSocketInputHost`) : 3 → `CastHandlePcInject.handlePcInputMessage` ;
  7 → log seulement ; 4/5 → noop (« by design, not encrypted ») ; 1/6/2/100 →
  `ignored eventType=N`.
* **pointeur** (`KmsInputManager`, serveur ou client) : 1 → `handleSyncMessage`
  (resolution : met à jour `width`/`height` du pair ; arrange : `direction` 0→1,
  1→2, 2→4, 3→3, autre→1) ; 2 → `handleMoveInMessage` ; 3 →
  `handleInjectMessage` ; 4 → `handleHeartbeatRequest` ; 5 →
  `handleHeartbeatResponse` ; **6/7/100 → `message type error: N`** (logués,
  pas traités). Le canal pointeur ne doit donc pas recevoir de
  `DEVICE_ID_SYNC` du PC.

### Handshake (`send_hellos` dans `kms.py`)

1. Le téléphone se connecte et envoie immédiatement `DEVICE_ID_SYNC` (event 6)
   (cast : `sendInfoSyncMessageLocked` ; pointeur : `sendDeviceIdSyncMessage` +
   `sendResolutionChangeMessage`). Le PC n'émet rien avant cette première trame
   (une trame non sollicitée peut provoquer un RST côté téléphone).
2. **Cast** : le PC répond `SYN_INFO` (1272×2772, densité 3.5) puis
   `DEVICE_ID_SYNC` (`supportEncrypt` 0 en clair, 1 si chiffrement validé).
   `CastSocketInputHost` ignore 1 et 6 (simple log) mais c'est le format
   observé sur la capture 17.7.30.
3. **Pointeur** : le PC envoie `SYN_INFO` résolution (1272×2772, 3.5) puis
   `SYN_INFO` `arrange` (`count:1`, `direction:3`). Sans arrange,
   `adjustMoveInPosition` épingle l'axe perpendiculaire (x=13 ou y=13) et un
   tap tombe sur une arête. Le PC ne doit **pas** envoyer `DEVICE_ID_SYNC` (6)
   sur ce canal (non traité par `KmsInputManager`, cf. ci-dessus).
4. Heartbeats : `HEARTBEAT_REQ` → `HEARTBEAT_RESP` avec le **même**
   `heartbeat_id`, en clair ; le timestamp de la réponse (ms) permet à
   `KmsHeartbeatManager.handleHeartbeatResponse` de calculer
   `mTimeOffset` (si RTT <= 40 ms). Timeout téléphone : 5000 ms, 3 essais.
5. Le silence n'est pas une mort (`ClientSocket` a un timeout de lecture 30 s
   seulement pour les read bloquants) : le téléphone ne bat pas sur ce socket
   entre deux reconnexions. Seul EOF/RST ferme le lien. Ne pas rejouer
   `kms_ability_sync` pour une session déjà armée (chaque `pc_device_info` fait
   ouvrir un nouveau `ClientSocket`).

## 3. `MessageCrypto` — algorithme exact (APK 17.20.11)

Preuves : `com.oplus.linker.pc.cast.socket.MessageCrypto` (classes6) et
`com.oplus.linker.keymouselink.socket.MessageCrypto` (classes2), copies
identiques (seul le logger diffère ; `GCMParameterSpec(CastEngineKitManager.
CAST_TV_SUPPORT, iv)` avec `CAST_TV_SUPPORT = 128`).

| élément | valeur réelle |
|---|---|
| transformation | `AES/GCM/NoPadding`, clé `AES` 128 bits (`KEY_LENGTH = 16`) |
| tag | 128 bits (`GCMParameterSpec(128, iv)`), en **fin** du chiffré (sortie JCE) |
| IV / nonce | **12 octets aléatoires** (`SecureRandom.nextBytes`), **préfixés** au corps |
| AAD | aucune (`cipher.doFinal(body)` sans `updateAAD`) |
| constante `GCM_OVERHEAD` | 28 = IV 12 + tag 16 ; `encryptBody` n'accepte de rendre le chiffré que si `length > 28` (corps clair non vide) |
| dérivation de clé | `generateKeyFromPassword(pwd)` = `Arrays.copyOf(SHA-256(pwd UTF-8), 16)` (`KEY_DERIVATION_ALGORITHM = "SHA-256"`) — pas de sel, pas de PBKDF2 |
| `encryptBody(plain, key)` | `iv(12) ‖ AES-GCM(plain)` |
| `encryptBodyWithIV(plain, key, iv)` | même chose avec IV imposé (12 o.) |
| `decryptBody(enc, key)` | `enc` >= 28 o. ; `iv = enc[:12]`, `AES-GCM(enc[12:])` ; si échec ou clair vide, rend **le corps original** (non déchiffré) |
| `validatePeerEncryption(dataB64, key, "1234abcd")` | `PeerEncryptionValidationResult{success, encryptionMatch, decryptionMatch, errorMessage}` : `encryptionMatch = Arrays.equals(data, encryptBodyWithIV("1234abcd", key, iv_extrait))` ET `decryptionMatch = Arrays.equals(decryptBody(data), "1234abcd")` ; `success` = les deux |
| `testData` | base64 de `encryptBody("1234abcd", key)` (`SOCKET_ENCRYPTION_TEST_DATA = "1234abcd"` dans `CastSocketInputHost` et `KmsInputManager`) |
| bit de chiffrement | `flags & 1` (`FLAG_ENCRYPTED = 1`) ; `Message.isEncrypted()` = `(flags & 1) != 0` |

Activation (`setSessionEncryptionParams(randomPwd, testData)` côté cast,
`extractPeerEncryptInfo(KmsLinkSync)` côté pointeur) : clé calculée dès que
`randomPwd` est non vide, mais `mEncryptionValid`/`mEncryptionValid` ne passe à
`true` **que si** `randomPwd` ET `testData` sont non vides et que
`validatePeerEncryption` réussit ; sinon le téléphone reste en **clair**
(`supportEncrypt = 0` dans `DEVICE_ID_SYNC`).

Événements chiffrés en session validée : `INJECT` (3) et `MOVE_IN` (2) côté PC
(téléphone : `sendMsgToPeer(msg, true)` pour les events 3 ; `MOVE_IN` est émis
par le PC) ; `CAST_APP_MESSAGE` (7) sur le canal cast
(`sendInputServiceJson` chiffre si `mEncryptionValid`). Restent **en clair** :
`SYN_INFO` (1), `HEARTBEAT_REQ/RESP` (4/5, « not encrypted by design »),
`DEVICE_ID_SYNC` (6), `KEEP_ALIVE` (100). Un message chiffré reçu alors que
`mEncryptionValid == false` est **jeté** (le log dit « still encrypted ») ;
un échec de déchiffrement laisse le corps chiffré et le message est jeté.

`engine/kms.py` implémente exactement ceci :

* `key_from_password(pwd)` = SHA-256(pwd)[:16] ;
* `AesGcmCodec(name="aes-gcm")` : `encrypt_body` = IV12 aléatoire ‖ AESGCM
  (tag 16), `encrypt_body_with_iv`, `decrypt_body` (>= 28 o., clair non vide),
  `make_test_data()`, `validate_peer_encryption(testData)` (déchiffrement +
  rechiffrement avec l'IV extrait) ;
* `codec_from_env` : défaut `plaintext` ; `DSP_KMS_CRYPTO=aes-gcm` (ou
  `aes-gcm-candidate`/`candidate`/`verified`) exige `DSP_KMS_PASSWORD` **et**
  `DSP_KMS_TEST_DATA` valide (sinon `KmsCryptoError` explicite) ;
* `_KmsPeer.send` chiffre par défaut `INJECT`, `MOVE_IN` et
  `CAST_APP_MESSAGE` dès que le codec est validé ; heartbeat/hello restent en
  clair.

## 4. Corps `INJECT` (`MessageProtocol` event 3)

### 4.1 Canal cast — clavier seulement (`CastHandlePcInject`)

`handlePcInputMessage` lit `type` ; seuls **3**, **7**, **8** sont traités
(tout autre type est jeté par `handlePcInputMessage` / log « unknown »).

| `type` | JSON | effet |
|---|---|---|
| 3 | `{"type":3,"pressed":true,"keyCode":27,"platform":2,"modifier":0}` (+ `"displayId":N` optionnel) | touche ; `keyCode` = code VK Windows (`platform` 2) ou code Mac (`platform` 1) ; `pressed` inversé en `action` (`!pressed ? 1 : 0`). `pressed`, `keyCode`, `platform`, `modifier` sont **tous exigés** (`handleKeyEvent` jette sinon). |
| 7 | `{"type":7,"flags":131072}` | modificateur Mac (`handleMacModifier`) : bits `131072`→42 (Shift), `1048576`→29 (Ctrl Linux), `524288`→56 (Alt Linux), `262144`→29 (Ctrl Linux) — table identique dans `KeyCodeMapper.convertMacModifiersToLinux` |
| 8 | `{"type":8}` | caps lock Mac (`handleMacCaps`) : down/up linux 58 (KEY_CAPSLOCK) ; côté cast, `Ctrl+Space` (29/57) à la place si l'IME actif est Google |

`displayId` (`resolveTargetDisplayId`) : absent ou `-1` → display cible du
`CastInputInjectHelper` (réglé par `input_service`/`window_switch`) ; `> 0` →
cet écran ; `0` → écran principal. Touches spéciales Android
(`getSpecialAndroidKeyCode`) : `platform 2` `106→17`, `27→4` (BACK) ;
`platform 1` `67→17`, `53→4` (BACK) — donc **VK 27 = BACK Android** (jamais
mappé par `KeyCodeMapper`). Les autres VK passent par
`KeyCodeMapper.windowsToLinux` / `macToLinux` (`KeyCodeMapper` identique dans
`pc.cast.inputmanager` et `keymouselink.inputmanager`) ; les touches Android
pures sans VK (HOME 3, APP_SWITCH 187, volume, power) sont jetées : HOME /
APP_SWITCH passent par le geste 3 doigts du canal pointeur (`type` 9).

Codes VK retenus (`engine/kms.py` `WINDOWS_VK`, vérifiés contre
`KeyCodeMapper.WindowsKeyCode`) : `back`/`escape` 27 (→ BACK), `enter` 13,
`tab` 9, `space` 32, `del`/`backspace` 8, `delete` 46, `insert` 45, `home` 36,
`end` 35, `pageup` 33, `pagedown` 34, flèches 37–40, modificateurs
160/162/164/91, `caps` 20.

### 4.2 Canal pointeur KMS (`KmsHandlePcInject`)

`handlePcInputMessage(j, peer, my)` lit `type` et route :

| `type` | JSON | effet |
|---|---|---|
| 0 / 2 | `{"type":0,"deltaX":12,"deltaY":-4}` | souris relative (`handleMouseMove`) : 0 et 2 ont le même handler ; `deltaX/deltaY` arrondis, **divisés par 2 si < 5 ms** depuis le précédent (`MIN_INJECT_INTERVAL = 5`, `DIVISION_INJECT_INPUT_WHEN_TOO_QUICK = 2`) |
| 1 | `{"type":1,"buttonType":0,"pressed":true}` | clic (`handleMouseClick`) : `buttonType` 0/1/2 = gauche/droit/milieu ; `pressed` inversé en action |
| 3 | `{"type":3,"keyCode":36,"platform":2,"pressed":true,"modifier":0}` | touche (`handleKeyEvent`, `pressed`/`keyCode`/`modifier` exigés, même table `KeyCodeMapper` ; pas de `displayId`) |
| 4 | `{"type":4,"magnification":0.3,"phase":4}` | pincement 2 doigts (`handleZoom`) ; `magnification` incrémental ; `phase` 1 DOWN, 4 MOVE, 8 UP ; exige un curseur placé (`getCurrentMousePosition`) |
| 5 | `{"type":5,"deltaX":0,"deltaY":-3,"platform":2,"isContinuous":false,"scrollPhase":2,"momentumPhase":0}` | molette (`handleMouseScroll`) ; `deltaX/deltaY`/`platform`/`scrollPhase`/`isContinuous` exigés (`momentumPhase` optionnel, 0) ; `isContinuous=false` = roue (kind 0, `deltaY*30` si Mac) ; `true` = piste tactile (kind 1 si `scrollPhase==0 && momentumPhase==0`, sinon 2, exige un curseur placé) |
| 6 | — | **rejeté** (`Unknown message type: 6`) ; l'absolu est l'event 2 `MOVE_IN` |
| 7 / 8 | `{"type":7,"flags":…}` / `{"type":8}` | modificateurs / caps Mac (mêmes codes que cast) |
| 9 | `{"type":9,"touches":[{"x":0.4,"y":0.3,"phase":1},…]}` | geste 3 doigts (`handleMultiGesture`) : `touches` ⊂ 3 éléments minimum (→ `handleEmptyTouchesArray` sinon) ; `x`,`y` = fractions 0..1, `y` inversé (`(1-y)*height`) ; `phase` 1 = contact/actif, 0 = move ; `length == 3` incrémente `mThreeFingerTouchCount` ; tableau vide = fin : tap 3 doigts (≤ 500 ms) → BACK (4), glissement haut ≤ 500 ms → HOME (3), > 500 ms → APP_SWITCH (187) |

`MOVE_IN` (event 2) : `pctX` × largeur, `pctY` × hauteur, puis
`adjustMoveInPosition(percentX, percentY, peerDirection)` épingle l'axe
perpendiculaire à l'arête selon la direction du pair (arrange 3 reçu ⇒ y=13,
x = `clamp(pctX*w, 13, w-13)`) ; clamp `[13, w-13] × [13, h-13]`. Le curseur
est ensuite déplacé en relatif (`type` 0, `delta = pixels / gain`) ; le gain
mesuré en live 17.7.30 est ~2.0 (`DSP_KMS_MOUSE_GAIN` /
`OCONNECT_INPUT_MOUSE_GAIN`) — non déduit de l'APK (le téléphone arrondit
directement `deltaX/deltaY`), c'est un calibrage empirique. Le pont espace les
trames de 8 ms minimum (`MIN_MOVE_INTERVAL_MS = 8`) pour rester au-dessus du
seuil téléphone de 5 ms.

Un **tap** = `MOVE_IN` + `type 0` (reste du trajet) + `type 1` down + `type 1`
up. Un **appui long** = `type 1` down, pause, `type 1` up. Un **glisser** =
`type 1` down + `type 2` + `type 1` up.

### 4.3 Texte

Deux voies dans le code, selon ce que le téléphone attend :

1. **Touches VK par le socket** (`KmsInputServer.text`) : caractères envoyés un
   par un en `INJECT type 3` down/up sur le canal cast s'il est connecté, sinon
   pointeur — chemin éprouvé 17.7.30 (`/type` du pont). Le téléphone applique sa
   carte clavier au code Linux injecté : `DSP_KMS_LAYOUT` choisit la disposition
   du téléphone (`fr` = AZERTY, `us` = QWERTY par défaut ; `layout` par requête
   `/kms_text`). Chaque caractère est traduit en touche *physique* QWERTY
   (`text_vk_events`) et les majuscules/digits/ponctuations qui l'exigent sont
   encadrés par `VK_LSHIFT` (160) down/up. En `fr` : `A` → VK 81 (`Q` physique)
   + Maj, `z` → VK 87 (`W`), `m` → VK 186 (`;`), `,` → VK 77 (`M`), `;` → VK 188,
   `-` → VK 54, `.` → VK 188 + Maj, `1` → VK 49 + Maj ; hors jeu → `KmsDialectError`.
   Frappe réelle validée sur OPPO 17.x fr-FR (`DSP_KMS_LAYOUT=fr`, `/kms_text`
   `OK:AZZ123;,.!-=` collé exact dans Keep).
2. **Databus `Oplus_Cast` clé `key_events`** (dispatch 23, `TYPE_COMMIT_TEXT`) :
   `CastDbsReceiver` route par la clé databus (`CastDispatchMessage` :
   `input_service` 61, `key_events` 23, `pc_control` 60, `cast_ability_sync`
   50, `mirage_start` 6, `mirage_stop` 7) → `InputServiceManager.execute(23,
   msg)` poste `CastMessage(23, null, msg.getMsgBody(), 0, 0)` sur l'EventBus →
   `CastInputService.onReceiveMsg(msgType 23)` fait `commitText(msg_body)`.
   `CastMessage` 17.20.11 (`pc.cast.protocol.CastMessage`) = 5 champs
   `@SerializedName` : `msg_type`, `msg_cmd`, `msg_body`, `msg_value`,
   `client_id` (`msg_desc` des anciens exemples est ignoré par Gson).
   Exposé par `DspEngine.kms_publish_text()` / `kms.key_events_payload()`.

### 4.4 `CAST_APP_MESSAGE` (event 7, tél → PC, canal cast)

`CastInputService.sendInputCmdToPC` (17.20.11) émet sur le socket
(`CastSocketInputHost.sendInputServiceJson`, chiffré si validé) un `CastMessage`
`{"msg_type":0,"msg_cmd":<cmd>,"msg_body":"<valeur en chaîne>","msg_value":
<displayId>,"client_id":<InputServiceUtil.getClientId(displayId)>}` avec
`msg_cmd` ∈ `enable_key_event` (body `"1"`),
`synergy_pc_update_cursor_position` (body = position encodée,
`curPosTransformation`), `synergy_pc_input_mode_start|stop` (body `"3168"`).
Si le canal KMS n'est pas actif, le tél bascule sur le databus `Oplus_Cast`
clé `input_service` (même JSON CastMessage en `value`). Côté PC, `kms.py`
décode via `decode_cast_app_message` et émet
`on_event("kms", {"event":"cast_app_message", "message", "decoded"})`.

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
`randomPwd`, `testData`, et `event_type` (`"connect"` ou `"window_switch"` ;
`parseEventType` = `optString("event_type", "connect")`).
`event_type="window_switch"` avec le **même port** déjà actif ne reconnecte pas :
`setTargetDisplayId(display_id)` seulement (si `display_id >= 0` ; les touches
tenues et l'uinput `pc_cast` survivent). Un port différent est traité comme un
nouveau `connect` avec `setSessionEncryptionParams(randomPwd, testData)`.
`pc_control` (60) déclenche un repli IME (`handlePcControlFallback`).

### 5.2 `Oplus_KeyMouseLink` / `kms_ability_sync`

Enveloppe `KmsMessage` **snake_case obligatoire** (`@SerializedName` :
`client_id`, `msg_cmd`, `msg_body`, `msg_type`, `msg_value`) :
`{"client_id":0,"msg_body":"<KmsLinkSync JSON>","msg_cmd":"pc_device_info","msg_type":0,"msg_value":0}`.
`KmsDbsReceiver` lit `{"key":"kms_ability_sync","value":"<KmsMessage JSON>"}`
sur `Oplus_KeyMouseLink`, parse `KmsMessage` et route par `msg_cmd`
(`pc_device_info` → `KmsMsgSyncImpl.handleSyncData`). Un seul `pc_device_info`
par session (sinon le téléphone ouvre un socket de plus).

`KmsLinkSync` (`@SerializedName` vérifiés : `connection_type`, `testData`,
`local_device_id`, `local_device_name`, `local_device_type`, `local_ip`,
`mode`, `randomPwd`, `remote_device_id`, `remote_device_ip`,
`remote_device_name`, `remote_device_type`, `socket_port`, `version`) —
**rôles** : `remote_*` = téléphone (son IP, son id, type 8), `local_*` = PC
(IP/id/nom du PC, `local_device_type` = type Panta du PC) ; `version` en
**chaîne** (`"1"`).

* `KmsInputManager.convertToKmsDeviceType` (type Panta → type KMS interne) :
  `0 → 11 (PC_MAC)`, `1 → 10 (PC_WIN)`, `8 → 1 (PHONE)`, `10 → 2 (PAD)`,
  autre → `-1` (échec). `remote_device_type` doit donc être **8** (le tél se
  reconnaît PHONE 1) et `local_device_type` **1** pour un PC Windows/Linux
  (`→ PC_WIN 10`) ou **0** pour un Mac (`→ PC_MAC 11`). Un `remote_device_type`
  erroné (ex. 1) ferait croire au tél qu'il est un PC (il deviendrait serveur).
* `onKmsConnected` exige `local_ip` non vide **et** une IP numérique
  (`InetAddress.parseNumericAddress(local_ip)` et `remote_device_ip`),
  `local_device_id`/`remote_device_id` non nuls (`trim()`), `socket_port` > 0
  (sinon repli 36931) et `remote_device_type`/`local_device_type` valides ;
  sinon `onKmsLinkConnectError` et pas de socket.
* `shouldBeSocketServer(peer PC type 10/11)` = `false` ⇒ le téléphone est
  client TCP vers `local_ip:socket_port` (`KmsInputManager.createSocketWithPeer`).
* `extractPeerEncryptInfo` lit `randomPwd` + `testData` (base64 du chiffré de
  `"1234abcd"`) et n'active le chiffrement que si `validatePeerEncryption`
  réussit (§3).

```json
{"remote_device_type":8,"local_device_type":1,"remote_device_ip":"<tél>",
 "local_ip":"<PC>","version":"1","mode":0,
 "local_device_id":"<id PC>","remote_device_id":"<id tél>",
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
  `DSP_KMS_ENABLE=0` désactive ; `DSP_KMS_LAYOUT=fr|us` (défaut `us`) ;
  `DSP_KMS_PORT=0` / `DSP_KMS_POINTER_PORT=0`
  = ports éphémères (tests).
* API `KmsInputServer` (et enveloppes `DspEngine.kms_*`) : `tap(x, y,
  display_id=None)`, `swipe`, `scroll(delta_x, delta_y)`, `key`, `text`,
  `move`, `pinch`, `three_finger`, `kms_publish_text`, `kms_switch_display`,
  `kms_state()`. `KmsNotConnected` si le canal requis n'est pas connecté.
* Événements : `on_event("kms", {"event": connected|hello|device_id_sync|
  move_in|heartbeat|cast_app_message|inject|armed|disconnected|…})` ; le socle
  `main.py` les relaie sur le flux IPC existant `onLogBroadcast`
  (`{"event":"kms","data":…}`) sans ajouter d'événement hors vocabulaire.
  `move_in` (event 2 entrant) et `cast_app_message` (`decoded` =
  `decode_cast_app_message`) sont remontés.
* Codec exact `PlaintextCodec` / `AesGcmCodec` (§3) ; trame isolée
  (`frame`/`parse_header`/`parse_frame`/`read_frame`).

## 7. Vérifié sur les APK réels 17.x (T43, 2026-12-18)

Sources : `/home/user/Documents/perso/developpement/oconnect_emulator/apks17/`
(OPSynergy.apk 17.20.11, `~/jadx/bin/jadx --single-class`). AccessoryFramework
17.101.13, HeyCast 17.0.020, MyDevices 17.25.15 : aucune classe KMS.

| élément | classe(s) 17.20.11 | fait vérifié |
|---|---|---|
| crypto | `pc.cast.socket.MessageCrypto`, `keymouselink.socket.MessageCrypto` | §3 : SHA-256(pwd)[:16], AES/GCM/NoPadding tag 128, IV 12 préfixé, pas d'AAD, `testData`="1234abcd" |
| trame | `pc.cast.socket.MessageProtocol`, `keymouselink.socket.MessageProtocol` | 24 o. BE, magic 0xAB12, version 1, events 1..7/100, `MAX_MESSAGE_LENGTH=1048576` |
| cast | `pc.cast.socket.CastSocketInputHost`, `CastHandlePcInject`, `CastSocketConstants` | types 3/7/8, `pressed/keyCode/platform/modifier` exigés, `displayId` (`-1` = cible), mapping VK (`KeyCodeMapper`), port défaut 36931, timeout 5000/retry 1, réception 3/7/4-5 |
| cast armement | `pc.cast.inputservice.scene.InputServiceManager`, `protocol.CastMessage`, `constants.CastDispatchMessage`, `dbs.CastDbsReceiver`, `inputservice.CastInputService` | `input_service` champs `kms_socket_port/local_ip/display_id/event_type/randomPwd/testData`, `window_switch` même port, `key_events`→23, `CastMessage` 5 champs, `enable_key_event`/`synergy_pc_update_cursor_position`/`synergy_pc_input_mode_start\|stop` |
| pointeur | `keymouselink.inputmanager.KmsInputManager`, `KmsHandlePcInject`, `KmsInputTransProtocol`, `KmsSyncMsgProtocol`, `PopulateMessageHelper`, `MultiTouchGestureHandler`, `KmsHeartbeatManager`, `KeyCodeMapper` | types 0/1/2/3/4/5/7/8/9 (+6 rejeté), seuil 5 ms/÷2, zoom phases 1/4/8, scroll `isContinuous/scrollPhase/momentumPhase`, 3 doigts `x/y/phase` (y inversé) + seuils 500 ms, `MOVE_IN` fractions + `adjustMoveInPosition` arête 13, heartbeat `heartbeat_id` timeout 5000×3, `SYN_INFO` `sync_t/width/height/density` + arrange mapping 0→1,1→2,2→4,3→3, réception events 1..5 seulement |
| pointeur armement | `keymouselink.core.KmsMsgSyncImpl` (+ `KmsLinkSync`), `dbs.KmsMessage`, `dbs.KmsDbsReceiver`, `dbs.KmsDataBusManager`, `devicemanager.KmsDeviceInfo` | `KmsMessage` 5 champs snake_case, `KmsLinkSync` 14 champs/`@SerializedName`, `convertToKmsDeviceType` (0→Mac/1→Win/8→Phone/10→Pad), `shouldBeSocketServer`, `extractPeerEncryptInfo`, `KmsMessageManager.sendAndroidDeviceInfo` (`kms_ability_sync`/`android_device_info` `{type:0,width,height}`), `androidScreenInfo {screenOn}` |
| corbeille / autre | `pc.cast.dbs.CastDbsReceiver`, `tencent`-libs | `CastDbsReceiver` : Gson `CastMessage` sur `Oplus_Cast`, dispatch par clé (`CastDispatchMessage`) |

### Ce qui reste à valider avec le téléphone rebranché

1. Connexions réelles après armement : les 2 sockets TCP entrantes (port cast
   et port du `KmsLinkSync`) avec `kms_ability_sync` `local_device_type=1`
   (PC vu `PC_WIN`, `shouldBeSocketServer=false`), en vérifiant que le tél ne
   journalise plus `message type error: 6` sur le canal pointeur.
2. `input_service` + `kms_ability_sync` : logs `CastDbsReceiver`,
   `KmsDbsReceiver`, `KmsMsgSyncImpl.handleSyncData` ; `onKmsConnected` OK
   (`local_ip`/`remote_device_ip` numériques, `remote_device_id` non nul).
3. Entrées effectives : `CastHandlePcInject` type 3 (touches VK mappées),
   `KmsHandlePcInject` tap/swipe/scroll/zoom/3 doigts (calibrer
   `DSP_KMS_MOUSE_GAIN` si dérive ; vérifier `getCurrentMousePosition` non nul
   après `MOVE_IN`).
4. Texte : touches VK vs `key_events` (CastMessage 23 → `CastInputService`
   `commitText`), `enable_key_event` / cursor pos en retour (`event 7`).
5. Chiffrement réel : `DSP_KMS_CRYPTO=aes-gcm` +
   `DSP_KMS_PASSWORD`/`DSP_KMS_TEST_DATA` (testData = base64(AES-GCM("1234abcd"))
   calculé avec ce mot de passe, ex. via `AesGcmCodec(pwd).make_test_data()`),
   vérifier `supportEncrypt=1` dans les deux `DEVICE_ID_SYNC`, trames
   `INJECT`/`MOVE_IN` avec `flags&1` et `randomPwd`/`testData` identiques dans
   `input_service` et `KmsLinkSync` (le PC doit alors chiffrer aussi ses
   trames, déjà fait par défaut).
6. Multi-écran : `window_switch` (`kms_switch_display`) + `display_id`, et
   `synergy_pc_input_mode_start` (actuellement remonté génériquement par
   `parse_input_service` dans `cast.py`, hors T43).

## 8. Tests (`src/dsp-service/engine/selftest.py`, section « KMS (T28) »)

Section KMS mise à jour T43 et étendue T46/T47 ; total moteur **285/285** (255 à T46/T47, +18 T1, +9 T4, +2 T5, +1 T7) :

* `dbs_msg_payload` sérialisé en chaîne JSON (format natif 17.x, T47) ;

* armement `input_service` (CastMessage 61, `kms_socket_port/local_ip/
  display_id/event_type`) et `kms_ability_sync` (KmsMessage snake_case 5
  champs, KmsLinkSync 14 champs, `remote_device_type=8`, `local_device_type=1`,
  port pointeur) ;
* faux client KMS cast : silence avant la 1re trame, `DEVICE_ID_SYNC`,
  réception hello `SYN_INFO` + `DEVICE_ID_SYNC`, heartbeat id réémis,
  `kms_key("home")` (type 3 keyCode 36 down/up), `kms_text("hi")` (72/73),
  `kms_publish_text` (`key_events` CastMessage 23) ;
* faux client KMS pointeur : hello `SYN_INFO` résolution + `arrange
  direction=3` (2 frames, pas de `DEVICE_ID_SYNC`), `kms_tap(636,1386)`
  (`MOVE_IN` fractions + type 0 relatif + clic type 1 down/up), `kms_scroll`
  (type 5), `kms_swipe` (type 0 + clic tenu + type 2 + relâche) ;
* trames entrantes tél→PC : `MOVE_IN` (event 2) → `on_event("kms", move_in,
  pctX/pctY)`, `CAST_APP_MESSAGE` (event 7) → `cast_app_message` décodé
  (`msg_cmd/msg_body/msg_value/client_id`), `decode_inject` motion/key ;
* état/événements, fermeture des liens (`kms` disconnected), `KmsNotConnected` ;
* trame 0xAB12 (encode/décode, magic invalide), `PlaintextCodec`,
  `AesGcmCodec` 17.20.11 : clé = SHA-256(pwd)[:16], `testData` =
  base64(IV12‖AES-128-GCM("1234abcd")) déchiffré hors codec, corps =
  IV12‖ciphertext‖tag16, validation par rechiffrement même IV, tag altéré
  refusé, `codec_from_env` (aes-gcm exige testData valide sinon échec
  explicite ; défaut plaintext) ;
* session chiffrée de bout en bout sur `KmsInputServer` dédié : hello
  `SYN_INFO`/`DEVICE_ID_SYNC` en clair avec `supportEncrypt=1`, `INJECT` type 3
  chiffré (flags=1) déchiffré en clair type 3 Home, heartbeat en clair (event
  5), pointeur : hello clair (resolution+arrange), `MOVE_IN` chiffré,
  `INJECT` relatif type 0 chiffré.

Autres suites (inchangées par T43) : `selftest.py` dsp **156/156** (T46),
`selftest_filetransfer.py` 96/96, `cast-service/ipc/selftest.py` 52/52,
`cast-service/selftest_e2e.py` 47/47 (`source scripts/oc_gst_env.sh`).

`src/dsp-service/selftest.py` — 1 check : `on_event("kms")` relayé sur
`onLogBroadcast`.

## 9. API de contrôle et capture de la fenêtre miroir (T46)

Les routes IPC `/kms_*` (`kms_move`, `kms_click`, `kms_tap`, `kms_swipe`,
`kms_scroll`, `kms_drag`, `kms_long_press`, `kms_pinch`, `kms_three_finger`,
`kms_key`, `kms_text`, `kms_status`) et la capture X11 de la fenêtre miroir
(`src/dsp-service/engine/mirror_input.py`, activée par `DSP_MIRROR_INPUT=1` si
un `DISPLAY` existe) sont décrits dans [`docs/CONTROLE-PC-TEL-17.md`](CONTROLE-PC-TEL-17.md).
L'armement et le format des trames restent ceux des §1–§7 ; T46 ajoute
`INJECT type 1` (clic/appui), `type 2` (glisser), `long_press`/`drag`, le texte
`mode=commit` (`key_events`) et les conversions fractions/pixels.

## 10. T47 — pointeur KMS bloqué sur CPH2791 non pliant

Preuve réelle (CPH2791, Android 17 / OPSynergy 17.20.11, 2026-12-18) :

* `KmsDbsReceiver` est bien un receiver statique exporté
  `com.oplus.onet.DBS_STATIC_SUBSCRIBER` dans le processus principal
  `com.oplus.linker` (pas de `:multiscreen` en 17.20.11). Il s'exécute à la
  réception de `Oplus_KeyMouseLink` (log debug `KmsDbsReceiver:` + `payload`),
  mais s'arrête aussitôt : aucun `message_key`, aucun
  `KmsDataBusImpl.dispatch`, aucun `KmsMsgSyncImpl.handleReceiveData`.
* Cause côté téléphone : `KmsDbsReceiver` (et `KmsMsgSyncImpl.handleReceiveData`)
  exige `CommonUtils.isLocalDeviceSupportKMShare()`. Dans 17.20.11,
  `s00.l(ctx)` renvoie false si `!zw0.g() || t()` ; `zw0.g()` =
  `OplusFeatureConfigManager.hasFeature("oplus.hardware.type.fold") &&
  !hasFeature("oplus.software.fold_remap_display_disabled")`. CPH2791 n'est pas
  pliant (`cmd package has-feature oplus.hardware.type.fold` → `false`), donc
  la garde renvoie false et le message est ignoré (seul le 1er message logge
  en debug « ignore Oplus_KeyMouseLink, device does not support KM share »,
  `OPLog.dd` filtré par `log.tag`).
* Correctif PC T47 : `dbs_msg_payload` est désormais une **chaîne JSON** (comme
  les messages natifs du téléphone, ex. `batteryInfo`), et non un objet JSON.
  `DbsMessage.payload` reste alors une `String` ; `l.a` met un JSON valide dans
  `key_msg_payload` et `DataBusSubscriberBroadcastReceiver` (Gson
  `value:String`) ne lève plus `JsonSyntaxException: Expected a string but was
  BEGIN_OBJECT at line 1 column 31 path $.value`. Cette correction ne lève pas
  la garde pliante : le pointeur KMS restera `connected=false` sur un
  téléphone non pliant ; le clavier/texte via `input_service` (socket 36931)
  reste fonctionnel.
