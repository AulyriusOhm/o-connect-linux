# OOBKEY / SCP client 17.x — OPSynergy 17.20.11 (téléphone OnePlus Android 17)

APK source : `/tmp/phone17apks/AccessoryFramework.apk` (4 dex, contient le stack
`com.oplus.pantaconnect.*` ; OPSynergy.apk / HeyCast / MyDevices n'ont que le SDK
`com.oplus.pantaconnect.sdk.*`, les protos et `com.oplus.interconnect.*`, **aucune**
classe `pair.scp`). Décompilation/jadx : `/tmp/af17_jadx/sources` + disasm
`/tmp/af17_classes*.dexdump` ; vérifications bytecode dans `/tmp/dump_*.txt`.
Contexte PC : `src/dsp-service/engine/scp.py` (serveur SCP/UKY2), log réel
`/tmp/oc-lan/dsp-service.log` (run 10:15:19, tél 192.168.42.16 « OPPO Demo »).

## 0. Réponse actionnable (côté PC)

**Répondre au SYNC avec `keyType = 1` (UKEY2) dans tous les cas.**
- Client local `OOBKEY(2)` + réponse PC `1` -> le client logue
  `key type not match， change to ukey2` et **bascule sur UKEY2** : il envoie
  msgType 3 (UKEY2_INIT), puis 4, puis SYNC_SECURE. Aucun compte O+/ndsf requis.
- Réponse PC `2` (écho) **ou `3` (BOTH)** -> le client garde OOBKEY(2), entre dans
  `ScpOobKey.a()` et attend un OOBKEY_PROCESS (msgType 6) du PC : le PC n'en envoie
  pas -> timeout **10 000 ms** -> close (~10,4 s observé : 10:15:19.948 -> 10:15:30.408).
- OOBKEY(2) côté téléphone 17.x = négociation opaque déléguée au service compte
  `com.oplus.ndsf` (IAccountUtil) : **non rejouable par un PC Linux sans compte O+**.

## 1. Classes 17.x (vs 16.12.30) et trames

| 16.12.30 (ws/ag/s2, AccessoryFramework) | 17.20.11 (AccessoryFramework) |
|---|---|
| `ws/g` RealScpProtocol | `com.oplus.pantaconnect.pair.scp.e` |
| `ws/c` RealScpClient | `...pair.scp.c` (+ `RealScpClient$createSessionInternal$1`) |
| `ws/r` RealScpServer | `...pair.scp.f` |
| `ws/c0` ScpOobKey | `...pair.scp.k` |
| `ws/i0` ScpUKey2 | `...pair.scp.m` (+ `sp.b` serveur, `rp.b` client, `qp.a` résultat) |
| `ws/e0` / `ws/b` framing+body | `...pair.scp.d`, `ii.b.M(x)` |
| `ag/x0` ScpSyncData, `ag/f0` ScpHelloData | `connection.scp.ScpSyncData`, `connection.scp.r` |
| `ag/h0` keyType, `ag/m0` msgType | `connection.scp.ScpKeyType`, `ScpMessageType` |

- `ScpKeyType`: EMPTY=0, UKEY2=1, OOBKEY=2, BOTH=3.
- `ScpMessageType`: HELLO=0, SYNC=1, SYNC_SECURE=2, UKEY2_INIT=3, UKEY2_FINISHED=4,
  OOBKEY_BUILD=5, OOBKEY_PROCESS=6, OOBKEY_FINISHED=7, DISCONNECT=65535.
- Trame 12 o. identique ; téléphone client clair `0x30` / chiffré `0x38`.
- `ScpSyncData{1 deviceName, 2 keyType, 3 customData, 4 deviceType, 5 activeTriggerMode,
  6 modelId, 7 linkType}` inchangé.
- `ScpHelloData` (`connection.scp.r`) : **nouveau champ 5 `info` (string)** en plus de
  1 sequenceNo / 2 channel / 3 namespace / 4 serviceName (ignorer côté PC).

## 2. Ce que fait le client après le Sync ack, selon le keyType reçu

`RealScpClient.handshakeInternal` (`pair/scp/c.b`, bytecode offsets 00c3→0140) :
```
clientKT = w.f7215h                       // keyType envoyé par le tél dans SYNC
serverKT = y.b(sync.getKeyType())         // null -> ScpException(2560)
if (serverKT == null) throw 2560 "server key type parse failed"
if (clientKT == null) throw 2562 "client key type is null"
chosen = serverKT
if (serverKT != clientKT) {
    if (clientKT == BOTH)        chosen = serverKT      // le tél adopte le choix PC
    else if (serverKT == BOTH)   chosen = clientKT      // le tél GARDE son keyType (OOBKEY!)
    else { log("key type not match， change to ukey2"); chosen = UKEY2 }
}
// objet LOCAL (pas renvoyé sur le fil) :
sync2 = ScpSyncData{deviceName, keyType=chosen, customData, deviceType,
                    activeTriggerMode, modelId, linkType=w.l}
j.f(sync2)                                // callback onSyncDataReceived (lit customData/modelId)
launch(createSessionInternal(chosen))     // scope c.f11620a, UNDISPATCHED
```
Puis `RealScpClient$createSessionInternal$1` :
1. si transport `instanceof connector.channel.a` -> log `skip scps if scp based on
   exited channel` et saute le key agreement (cas canal existant, pas le TCP LAN) ;
2. `e.c(chosen)` = `createScps` (`pair/scp/e.c`) :
   - UKEY2(1) **ou BOTH(3)** -> `new m(e).a()` (ScpUKey2) ;
   - OOBKEY(2) -> `new k(e, log).a()` client / `.d()` serveur (ScpOobKey) ;
   - EMPTY(0) -> log `the key type is empty`, aucune clé ;
3. succès -> `j.e()` (onSecureEnabled) puis `c.c()` : SYNC_SECURE (msgType 2) :
   ksc 16 o. + kscAlias 6 o. aléatoires, envoi chiffré si clé de canal, attente
   msgType 2 (5 s), persistance du KSC distant, `j.d(d0)` onSyncSecureReceived.

Table de décision effective (client tél) :
| envoyé SYNC | réponse PC | keyType retenu | conséquence |
|---|---|---|---|
| 2 OOBKEY | **1 UKEY2** | **UKEY2** (fallback) | msgType 3 UKEY2_INIT -> handshake OK |
| 2 OOBKEY | 2 OOBKEY | OOBKEY | attend msgType 6 (10 s) -> échec |
| 2 OOBKEY | 3 BOTH | OOBKEY | attend msgType 6 (10 s) -> échec |
| 2 OOBKEY | 0 EMPTY | UKEY2 (fallback) | UKEY2 (mais éviter) |
| 3 BOTH | 1 UKEY2 | UKEY2 | OK |
| 1 UKEY2 | 1 UKEY2 | UKEY2 | OK |
| 1 UKEY2 | 3 BOTH | UKEY2 (garde local) | OK |

UKEY2 client (`pair/scp/m.a`, branche client à 00be) : `rp.b.b()` construit
`Ukey2Message{CLIENT_INIT(2), Ukey2ClientInit{version=1, random 32, commitment
SHA-512 CLIENT_FINISH, next_protocol AES_256_CBC-HMAC_SHA256}}`, l'envoie en
**msgType 3**, attend msgType 3 (SERVER_INIT), `rp.b.a()` calcule CLIENT_FINISH +
ivSpec(16 o.), envoie **msgType 4**, attend msgType 4 (data vide), clé =
client_key (HKDF UKEY2 standard) ; IV canal = ivSpec[:12] ; AES-256-GCM sans AAD.
C'est exactement le chemin déjà implémenté dans `scp.py` (`_on_ukey2_init/finished`).

## 3. OOBKEY 17.x : qui parle, ce qu'il attend, pourquoi rien ne vient

`ScpOobKey` (`pair/scp/k`) :
- constructeur : `sessionId = account.b.a()` (= `account.i.j().a()` via `ol.c.a()`,
  chaîne aléatoire 32 car. si le proxy compte existe) ; si null ->
  `ScpException(2550, "sessionId is null")` (17.x ; 2508 en 16.x).
- **Client** (`k.a`, c'est le téléphone) : log `oobkey build`, puis
  `build = account.i.k(sessionId)` -> `ol.g.a(ctx)` = binder `com.oplus.ndsf.client.b`
  `IAccountUtil.build(sessionId, 0)` -> `Result.msg` ; null/erreur -> `byte[0]`.
  **Envoie msgType 5 (OOBKEY_BUILD)** avec ces octets en clair (pas encore de clé).
  Puis boucle : attend **msgType 6 (OOBKEY_PROCESS)** avec timeout **10 000 ms**
  (`e.g()` -> `z.J(10000, ...)`). À chaque 6 reçu : `processNegotiationData` =
  `IAccountUtil.process(sessionId, 0, data)` -> `ol.h{errorNum, msg}` :
  - 255 (AUTHSUCCESS) -> fin de boucle ;
  - 256 -> `ScpException(2508)` ;
  - autre (257 ERROR_AUTH_CONTINUE) -> renvoie msgType 6 avec `msg` puis attend le 6
    suivant (côté serveur seulement si 257 ; côté client toujours).
  Ensuite `b()` = `IAccountUtil.getSessionResult(sessionId)` -> sessionKey (exige
  errorNum=255, peerAccountType, sessionKey non vide ; erreurs 2551-2554), puis attend
  **msgType 7 (OOBKEY_FINISHED)** du serveur (12 o. = IV), crée la clé de canal, et
  seulement après passe à SYNC_SECURE (msgType 2 chiffré).
- **Serveur** (PC dans ce rôle, `k.d`) : attend msgType 5, process, renvoie 6, tire
  12 o. aléatoires, envoie msgType 7, etc. Tout est adossé au service compte
  `com.oplus.ndsf` (IAccountUtil build/process/getSessionResult) et à l'identité
  O+ des deux appareils : **impossible à jouer sans compte O+ / service ndsf**.

Pourquoi le tél n'enchaîne rien avec le PC actuel :
- Avec réponse `2` ou `3` (BOTH), `chosen=OOBKEY` : le client entre dans `k.a` et
  **attend le msgType 6 du PC** ; le PC ne fait pas de serveur OOBKEY -> timeout 10 s
  -> close. C'est le délai ~10,4 s observé (10:15:19.948 → 10:15:30.408).
- Aucun message 3/4/5/6/7 n'est utile à attendre côté PC : si un msgType 5 arrive
  (données opaques ndsf ou vide), l'ancien parseur PC `scp.py` le prenait pour le
  JSON legacy « ver » (`body.startswith(b"\x08\x05\x12") -> _build_ver_reply`) ; sur
  données 17.x non JSON il logue `SCP message 0x30 illisible` (absent du run 10:15,
  donc soit msg5 non émis — échec/attente avant envoi : `sessionId null` 2550 ou
  binder ndsf bloqué — soit émis et non loggé par la version alors en cours).
  Dans tous les cas, **ne jamais entrer dans OOBKEY** : répondre UKEY2(1).

## 4. Pourquoi keyType=2 (OOBKEY) est choisi, et comment le ramener à UKEY2

Ce n'est **pas** lié au KSC local ni à un réglage utilisateur : c'est le flag
« même compte O+ » (`sameAccount` / `AccountState.SAME_ACCOUNT`) de la découverte,
utilisé à 3 endroits du framework 17.x pour construire `w.f7215h` :
1. `appcore/devicediscovery/interact/f.c` (ScpConnectProcessor.startConnect) :
   `if (iVar.l /* sameAccount */) ScpKeyType.d (OOBKEY) else ScpKeyType.c (UKEY2)`.
2. `connectionservice/active/l` (LanConnectProcessor.openConnection) :
   `if (displayDevice.f == AccountState.d /* SAME_ACCOUNT */) OOBKEY else UKEY2`.
3. `connection/processor/DeviceConnectionServerImpl$openConnection$task$1` :
   `if (t.L /* sameAccount */ && service != TAP_SHARE) OOBKEY else UKEY2`.
`AccountState` est calculé par `connectionservice/disc/q.c` / `connectionservice/n.h,j`
à partir du digest de compte du pair vs compte local (`account.b.e()`), avec repli
`gVar.f <= 1` -> SAME_ACCOUNT ; `AccountState` = SAME_ACCOUNT / DIFFERENT_ACCOUNT /
NO_ACCOUNT. Côté app OPSynergy, `com.oplus.interconnect.cpbus.models.ConnectionOptions`
porte un `scpKeyType` optionnel (sérialisé par `NetworkingImpl.connect`), mais aucun
appel applicatif ne le fixe dans le décompilé (c'est le framework qui décide).

Moyens de forcer UKEY2 :
- **Recommandé, sans toucher au téléphone** : le PC répond `keyType=1` au SYNC.
  Le client 17.x bascule de lui-même (`key type not match， change to ukey2`) —
  fonctionne pour local OOBKEY(2), BOTH(3), UKEY2(1) ou EMPTY(0).
- Condition compte (non nécessaire) : un téléphone sans compte O+ / compte différent
  -> `sameAccount=false` -> le client enverrait déjà keyType=1 (UKEY2). Pas de flag
  ou réglage trouvé dans le framework pour forcer UKEY2 autrement.

## 5. Diff 16.12.30 -> 17.20.11 (résumé)

- **Arbitrage keyType** : 16.12.30 rejetait un keyType ≠ local (et ≠ BOTH) par
  `ScpException(2509,"key type not match")` ; 17.x ne lève plus d'erreur : règle
  silencieuse ci-dessus (fallback UKEY2 si aucun des deux n'est BOTH, conserve le
  local si la réponse est BOTH, adopte le serveur si le client est BOTH).
- **BOTH** n'est pas OOBKEY : dans `createScps`, BOTH(3) et UKEY2(1) vont tous deux
  vers `m` (ScpUKey2) ; seul OOBKEY(2) va vers `k` (ScpOobKey).
- **OOBKEY** : 16.x `ws.c0` utilisait déjà un sessionId/compte (`fc.b`, `fc.m`,
  IAccountUtil) avec le même échange 5/6/7 et les mêmes erreurs 2508 ; 17.x passe par
  `com.oplus.pantaconnect.account.b` + NDSF (`ol.g`, `com.oplus.ndsf.client.b`,
  `IAccountUtil.{build,process,getSessionResult}`), erreur sessionId null 2550,
  codes 255/256/257, timeouts key agreement 10 s (`e.g`) / SYNC 5 s / SYNC_SECURE 5 s.
- **ScpHelloData** : champ 5 `info` ajouté en 17.x. **ScpSyncData** et crypto UKEY2 /
  AES-GCM inchangés (Ukey2 standard P-256 P256_SHA512, AES_256_CBC-HMAC_SHA256,
  transcript, SALT, client_key des deux côtés, IV=ivSpec[:12]).
- **Noms de classes** : voir tableau §1 (ws.*/ag.* -> com.oplus.pantaconnect.pair.scp.*
  / connection.scp.* ; noms Kotlin restaurés dans le dex 17.x).

## 6. Vérif attendue après `key_type_out = 1` (scp.py)

Log PC : `SCP SYNC keyType=2 -> réponse (keyType=1)` puis
`SCP UKEY2_INIT (...) -> SERVER_INIT (...)`, `SCP UKEY2 terminé key=...`,
`SCP SYNC_SECURE de '...' -> réponse`, puis business `interact hello`.
Log tél (si accessible) : `ScpClient ... key type not match， change to ukey2`.

## 7. ADDENDUM T20 — deux piles SCP en 17.20.11 (Kotlin pair/scp vs natif cpbus/libcpkit)

Point important après le reverse complémentaire (cf. `/tmp/oobkey_map.md` §8) :
- Le stack Kotlin `pair/scp/*` décrit ci-dessus est celui du **SDK PantaConnect/Agent**
  (helper ptc-trigger, émulateur 16.x). Sur le vrai téléphone 17.20.11, la connexion
  PC d'OPSynergy passe par **cpbus** : `com.oplus.interconnect.cpbus.impl.NetworkingImpl
  .connect(ConnectionOptions)` (l'app ne renseigne jamais `scpKeyType` -> absent) ->
  proto `ConnectProto.ConnectionOptions` -> `NativeBridge.connectV2(..., scpKeyType=-1,
  ...)` -> `nativeConnectV2` dans `libcpkit.so` (SCP natif, JNI `nativeScpAccept`,
  `nativeScpClose`, `nativeScpPayloadSend`, `nativeLanConnect`, `nativeNdsf*`).
- `NativeBridge` n'accepte que `KEY_POLICY_UKEY2=1` ou `KEY_POLICY_OOBKEY=2`
  (`requireResolvedKeyPolicy` : « BOTH(3) must be resolved before JNI ») ; le choix se
  fait sur le digest de compte (`account_digest`, `is_same_account`, `nativeNdsfGetAccountHash`).
- Conséquence : le vrai tél n'exécute pas `ScpOobKey.a()` Kotlin et n'envoie donc
  **aucun msgType 3/4/5/6/7** après le SYNC ack (cohérent avec le run 10:15 : ni msg5
  ni « illisible » côté PC, close ~10,4 s). Raison du keyType=2 : même digest de compte
  que le PC (`AD=2FE175` dans le QUERY SDP du tél == `DSP_ACCOUNT_DIGEST` PC `2fe175`,
  `sdp.py`) -> « même compte O+ » -> clé hors-bande OOBKEY(2).
- Leviers PC :
  1. `DSP_ACCOUNT_DIGEST` ≠ `2fe175` (3 octets hex) dans `sdp.py` -> le tél devrait
     annoncer keyType=1 (UKEY2) dès le SYNC (voir si le filtre d'AD casse la découverte ;
     revenir à 2fe175 sinon).
  2. Répondre `keyType=1` au SYNC (T19, déjà fait) : fallback garanti sur la pile
     Kotlin `pair/scp/c.b` (« key type not match， change to ukey2 ») ; **à vérifier sur
     la pile native** (le natif applique peut-être sa propre règle keyPolicy).
  3. `BOTH(3)` : inutile (le Kotlin garde OOBKEY ; natif refuse BOTH avant JNI).
- OOBKEY 5/6/7 côté PC reste impossible (compte O+ + com.oplus.ndsf/IAccountUtil/cloud).
