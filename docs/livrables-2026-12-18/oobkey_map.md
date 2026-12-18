# OOBKEY / SCP handshake — OPSynergy 17.20.11 (AccessoryFramework.apk du téléphone)

Source : `/tmp/phone17apks/AccessoryFramework.apk` (4 dex), décompilé jadx 1.5.0 dans
`/tmp/decomp/af17/sources` (+ mode `-m simple` : `/tmp/decomp/af17s/{c,m,e,e2,csi}.java`).
Le stack SCP 17.x vit dans **AccessoryFramework** (`com.oplus.pantaconnect.pair.scp.*`,
`com.oplus.pantaconnect.connection.scp.*`) ; OPSynergy.apk / HeyCast.apk / MyDevices.apk
ne contiennent AUCUNE classe `pair.scp` / `connection.scp`.

## 0. Réponse courte (actionnable)

1. **En 17.x, l'OOBKEY du SCP n'est PAS le JSON salt/tpk.** Les chaînes `salt`/`tpk`/`pks`
   n'existent plus dans AccessoryFramework 17.x ; `ScpOobKey` (17.x = `pair/scp/k.java`)
   délègue tout à **`com.oplus.ndsf`** (compte O+ / cloud) via AIDL `IAccountUtil`
   (`build/process/getSessionResult`). Payload 5/6/7 = données opaques d'attestation de
   compte : **non rejouables par le PC** (pas de compte O+, pas de service ndsf).
2. **Le client 17.x accepte UKEY2 même s'il a envoyé keyType=2 (OOBKEY).** Dans
   `pair/scp/c.java::b()` (`RealScpClient.handshakeInternal`, bytecode vérifié) :
   si `serverKeyType != clientKeyType` et que ni l'un ni l'autre n'est `BOTH(3)`, le
   téléphone **bascule sur UKEY2** (log `key type not match， change to ukey2`, virgule
   pleine chasse) et lance le handshake UKEY2 standard.
3. Donc côté PC : **répondre au SYNC avec `keyType = 1` (UKEY2) TOUJOURS** (et pas
   `3 if key_type == 2 else key_type` comme dans le wip `a12e3b5`). Avec BOTH(3), le
   client garde SON keyType = OOBKEY(2) → envoie msgType 5 → attend msgType 6 pendant
   **10 000 ms** (`e.g()` → `z.J(10000, …)`) → timeout → close (ça explique le close
   ~10 s observé à 10:15:19→10:15:30 sur `192.168.42.16` « OPPO Demo »).
4. Table de décision exacte du client (voir §4) :
   | envoyé par tél | réponse PC | keyType retenu |
   |---|---|---|
   | 2 OOBKEY | **1 UKEY2** | **UKEY2** (fallback) ✔ |
   | 2 OOBKEY | 3 BOTH | OOBKEY (échec, aucune réponse 6) ✘ |
   | 2 OOBKEY | 2 OOBKEY | OOBKEY ✘ |
   | 3 BOTH | 1 UKEY2 | UKEY2 (car client==BOTH → adopte celui du serveur) ✔ |
   | 1 UKEY2 | 1 UKEY2 | UKEY2 ✔ |
   | 2 OOBKEY | 0 EMPTY | UKEY2 par fallback (mais renvoie keyType=0 local, à éviter) |

## 1. Correspondance 16.12.30 → 17.20.11

| 16.12.30 (ws/ag/s2) | 17.20.11 |
|---|---|
| `ws/g` RealScpProtocol | `com.oplus.pantaconnect.pair.scp.e` |
| `ws/c` RealScpClient | `com.oplus.pantaconnect.pair.scp.c` |
| `ws/r` RealScpServer | `com.oplus.pantaconnect.pair.scp.f` |
| `ws/c0` ScpOobKey | `com.oplus.pantaconnect.pair.scp.k` (devenu 100% `ol.*`/ndsf) |
| `ws/i0` ScpUKey2 | `com.oplus.pantaconnect.pair.scp.m` (+ `sp.b` serveur, `rp.b` client, `qp.a` résultat) |
| `ws/e0` framing | `com.oplus.pantaconnect.pair.scp.d` (body) + `ii.b.M(x)` (header) |
| `ag/*` protos SCP | `com.oplus.pantaconnect.connection.scp.*` (noms réels restaurés : `ScpSyncData`, `ScpHelloData=r`, `ScpSyncSecure=d0`, `ScpWrapData=f0`, `l`=ScpDisconnect, `ScpKeyType`, `ScpMessageType`, `ScpVersion`, `PayloadType`, `ServiceType`, `StructType`) |
| `ws/b` createSessionInternal | `com.oplus.pantaconnect.pair.scp.c.b` (`RealScpClient$createSessionInternal$1`) |
| Ukey2 handshake | `com.google.security.cryptauth.lib.securegcm.a` (Google Ukey2Handshake standard) |
| AES-GCM | `gp.a.b(connection.pair.u, bytes)` / `gp.a.v(n)` (nonce aléatoire) |
| clé de canal (`connection.pair.u`) | `com.oplus.pantaconnect.connection.pair.u{key, iv}` |

## 2. Trame & protos 17.x (identiques à 16.x, 2 précisions)

- Header 12 o. (`ii.b.M(x)`): `b0=(version<<4)|serviceType` (V4=4 → 0x40 tel),
  `b1=(encrypted<<3)|(payloadType<<4)|(isServer<<2)|structType` (PayloadType.PROTOBUF=3,
  StructType 0=SCP_PROTOCOL / 1=BUSINESS ; PC: 0x34 clair / 0x3C chiffré),
  `b2..3`=payloadLength BE16, `b4`=headerNumber (0 END/1 FRAGMENT), `b5`=flags
  (bit0 crc, bit1 isHello), `b6..9`=crc BE32, `b10..11`=agentAddress (2 o.).
- `ScpWrapData(f0){1 msgType, 2 data}` ; `ScpKeyType` EMPTY=0 UKEY2=1 OOBKEY=2 BOTH=3 ;
  `ScpMessageType` HELLO=0 SYNC=1 SYNC_SECURE=2 UKEY2_INIT=3 UKEY2_FINISHED=4
  OOBKEY_BUILD=5 OOBKEY_PROCESS=6 OOBKEY_FINISHED=7 DISCONNECT=65535.
- `ScpSyncData{1 deviceName, 2 keyType, 3 customData, 4 deviceType, 5 activeTriggerMode,
  6 modelId, 7 linkType(P2P=0,WLAN=1,CLOUD=2,USB=3,SPP=4)}` — inchangé.
- `ScpHelloData(r){1 sequenceNo, 2 channel, 3 namespace, 4 serviceName, 5 info}` —
  **nouveau champ 5 `info` (string, optionnel)**, ignorer côté PC.
- `ScpSyncSecure(d0){1 deviceId, 2 ksc(16 o.), 3 kscAlias(6 o.)}`; Disconnect(l){1 seq,
  2 code, 3 reason} — inchangés.
- Builders : `e`=deviceName, `g`=keyType, `d`=customData, `f`=deviceType,
  `c`=activeTriggerMode, `i`=modelId, `h`=linkType (utile pour lire le bytecode).

## 3. Séquence SCP client 17.x (téléphone = client, PC = serveur)

`pair/scp/c.b()` :
1. HELLO (0) envoyé par `e.j()` : `{1 seq=aléatoire, 2 channel, 3 namespace, 4 serviceName,
   5 info}`. Attend msgType 0 (`waiting4Hello`, cf. `e.a`) : **exige
   `server.sequenceNo == sent.sequenceNo + 1`**, sinon ignore. Timeout 5000 ms → 2544.
   Ensuite header version = min(version PC, V4).
2. SYNC (1) envoyé par `e.m()` : `{1 deviceName(revise_device_name/device_name),
   2 keyType=w.keyType, 3 customData, 4 deviceType, 5 activeTriggerMode=1, 6 modelId,
   7 linkType}`. Attend msgType 1 dans `e.h()` : timeout 5000 ms → 2545 « syn ack null ».
   `hasLinkType()` faux → force WLAN(1).
3. **Arbitrage keyType** (§4) puis `createSessionInternal(b6)` → `e.c(b6)` :
   - UKEY2 (1) **ou** BOTH (3) → `pair/scp/m.a()` (`ScpUKey2`)
   - OOBKEY (2) → `pair/scp/k.a()` (client) / `k.d()` (serveur)
   - EMPTY (0) → log « the key type is empty », pas de clés.
4. UKEY2 `m.a()` côté client (téléphone) :
   - `rp.b.b()` → `Ukey2Handshake.c()` : `Ukey2Message{1 type=CLIENT_INIT(2),
     2 Ukey2ClientInit{1 version=1, 2 random(32), 3 cipher_commitments=[{1
     handshake_cipher=100 P256_SHA512, 2 commitment=SHA-512(raw CLIENT_FINISH)}],
     4 next_protocol="AES_256_CBC-HMAC_SHA256"}}` → envoyé en **msgType 3
     UKEY2_INIT** (data = ce Ukey2Message brut).
   - Attend **msgType 3** (réponse PC) = `Ukey2Message{type=SERVER_INIT(3),
     Ukey2ServerInit{1 version=1, 2 random(32), 3 cipher=100, 4
     generic_public_key}}` ; `rp.b.a()` génère CLIENT_FINISH :
     `Ukey2Message{type=CLIENT_FINISH(4), Ukey2ClientFinished{1 public_key,
     2 random(16) = ivSpec}}` → envoyé en **msgType 4 UKEY2_FINISHED**.
   - Attend **msgType 4** (data vide) du PC. Timeout des 2 attentes : 10 000 ms
     (`e.g()`).
   - Clés (`rp.b.a()` / `sp.b.a()` / `securegcm.a.m()`) :
     `ECDH P-256 → master = HKDF_custom(secret, "UKEY2 v1 next", transcript)` ;
     `client_key = HKDF_custom(master, SALT, "client")`, `server_key = …"server"`
     (SALT standard Ukey2 82aa55a0…5510) ; **les DEUX côtés prennent `client_key`**
     (`Ukey2ClientImpl` lit `m().f5049b`, `Ukey2ServerImpl` lit `m().f5050c` = client_key
     dans les 2 rôles) ; **IV = ivSpec[:12]** (16 o. aléatoires du CLIENT_FINISH,
     `k.y0(authString, K(0,12))` = copie des 12 premiers octets de `this.g` = ivSpec) ;
     AES-256-GCM, tag 128 bits, AAD vide (`gp.a.b`). → **identique à 16.12.30**.
5. SYNC_SECURE (2) : `c.c()` tire ksc(16 al.) + kscAlias(6 al.), `e.n(g,g10)` envoie
   `{1 deviceId, 2 ksc, 3 kscAlias}` **chiffré** (header 0x38), puis `e.i()` attend
   msgType 2 chiffré du PC (5000 ms) ; `h.d()` persiste le KSC du PC puis callback
   `onSyncSecureReceived`. Rien ne re-vérifie keyType après §4.
   (`RealScpClient$createSessionInternal$1` → `e.c(keyType)` → `c.c()` → `e.i()`.)

## 4. Arbitrage keyType côté client — bytecode exact (`pair/scp/c.java::b`, mode simple)

```
sync      = e.h()                    // ScpSyncData reçu du PC
if sync == null -> ScpException(2545,"syn ack null, maybe timeout")
serverKT  = y.b(sync.getKeyType())   // null si valeur hors 0..3
if serverKT == null -> ScpException(2560,"server key type parse failed")
clientKT  = w.f7215h                 // keyType que le téléphone a envoyé
if clientKT == null -> ScpException(..., "client key type is null")
b6 = serverKT
if (serverKT != clientKT) {
    if (clientKT == BOTH)        b6 = serverKT        // adopte celui du PC
    else if (serverKT == BOTH)   b6 = clientKT        // garde OOBKEY -> échec PC
    else { log("key type not match， change to ukey2"); b6 = UKEY2; }
}
reply = ScpSyncData{1 sync.deviceName, 2 b6.value, 3 sync.customData,
                    4 sync.deviceType, 5 sync.activeTriggerMode, 6 sync.modelId,
                    7 w.linkType}      // objet LOCAL, PAS envoyé sur le fil
callback.onSyncDataReceived(reply)     // t.f() : lit customData->port, modelId(hex->3 o.)
launch { createSessionInternal(b6) }
```
`y.b(int)` = recherche dans l'enum (0..3). Un keyType inconnu (4+) → erreur 2560.
Le callback lit `customData` comme proto `v{1 port}` (vide = OK) et `modelId` via
`pc.g.y(str)` (paires hex → doit faire 3 octets, ex. "000000" ou "2B1488"), sinon
`DiscoveryException(DiscoveryError.d)`.

**Conséquence PC** : `_build_sync_reply` de `src/dsp-service/engine/scp.py` doit mettre
`key_type_out = 1` dans tous les cas (garder le reste : deviceType=6, deviceName,
customData écho, activeTriggerMode écho, modelId 6 chiffres hex, linkType=1).

## 5. Ce que fait le téléphone s'il reste en OOBKEY (keyType=2) — types 5/6/7

`pair/scp/k.java` + `ol/{g,h,i,b}` + `com/oplus/ndsf/*`. Client (`k.a()`), envoyé **en
clair** (pas encore de clé) :
1. `build = com.oplus.pantaconnect.account.i.k(sessionId)` →
   `ol.g.a(ctx)` = proxy `com.oplus.ndsf.client.b` → `IAccountUtil.build(sessionId, 0)`
   → `Result.msg`. `sessionId` = chaîne aléatoire de 32 car. générée localement par
   `ol.c.a()` (exposée via `account.i.j().a()` ; `ol.c` vaut null hors compte O+ →
   `ScpException(2550,"sessionId is null")`), consommée par le service ndsf qui la
   rattache au compte O+ connecté.
   ⚠ Ce n'est **pas** un JSON salt/tpk : octets opaques du service ndsf.
2. Envoie **msgType 5 (OOBKEY_BUILD)** avec ces octets (`e.k(g, bytes)`).
3. Boucle : `e.g(msgType 6, 10 000 ms)` attend **msgType 6 (OOBKEY_PROCESS)** du PC →
   `c(data)` = `ol.g.c(sessionId,data)` → `IAccountUtil.process(sessionId, 0, data)` →
   `Result{errorNum, msg}` :
   - `errorNum == 255` (`AUTHSUCCESS`) → terminé ;
   - `errorNum == 256` (`AUTHFAILED`) → `ScpException(2508,"errorNum is 256 when
     processNegotiationData")` ;
   - sinon : si `msg != null` → **renvoie msgType 6 avec `msg`** (côté client, toujours ;
     côté serveur seulement si `errorNum == 257` `ERROR_AUTHCONTINUE`), puis attend le
     6 suivant (ping-pong 6 tant que != 255).
4. Terminé : `b()` = `ol.g.b(sessionId)` → `IAccountUtil.getSessionResult(sessionId)` →
   `SessionResult{errorNum, peerAccountType, sessionKey}` (exige `errorNum ==
   peerAccountType` local (255) et `sessionKey` non vide, erreurs 2551/2552/2553/2554).
   - client : attend **msgType 7 (OOBKEY_FINISHED)** du PC ; `u(key=sessionKey,
     iv=octets reçus 12 o.)`.
   - serveur (PC dans ce rôle) : tire 12 o. aléatoires (`gp.a.v(12)`), envoie msgType 7,
     `u(key=sessionKey, iv=ces 12 o.)`.
   Constantes (`com.oplus.ndsf.common.Constant`) : `AUTHSUCCESS=255`,
   `ERROR_AUTHFAILED=256`, `ERROR_AUTHCONTINUE=257`, `PEER_SAME_ACCOUNT=2`,
   `PEER_DIFFERENT_ACCOUNT=1`, `PEER_FAMILY_GROUP_ACCOUNT=3`,
   `PEER_ACCOUNT_NOT_READY=0`, `LENGTH_SALT_MIN=16`.
5. Puis SYNC_SECURE chiffré AES-GCM(key=sessionKey, iv=12 o. du type 7).

**Faisabilité PC : nulle.** Les messages 5/6 sont produits/vérifiés par le service
`com.oplus.ndsf` du téléphone avec le compte O+ des deux appareils (matching de compte,
attestation, éventuel aller-retour cloud). Le PC n'a ni compte O+, ni ndsf, ni les
secrets ; aucune variante locale/JSON n'existe dans 17.x. Seule porte de sortie : UKEY2
par le fallback du §4.

## 6. Différences vs doc 16.12.30 (§7 REVERSE-LAN-16.md)

- `ScpHelloData` : champ 5 `info` ajouté (ignorer).
- `ScpOobKey` : 16.x déjà basé compte (`fc.b` account manager, `sessionId`) — pas de JSON
  salt/tpk non plus ; 17.x = `ndsf` AIDC `IAccountUtil.build/process/getSessionResult`.
- Clé/IV de canal : identiques (client_key, ivSpec[:12], AES-256-GCM sans AAD).
- Timeouts client : HELLO 5 s (2544), SYNC 5 s (2545), key agreement 10 s (`e.g()`),
  SYNC_SECURE 5 s ; codes : 2508 process, 2510 msgType mismatch, 2543 not setup,
  2560 server keyType illisible, 2550-2555 session compte.
- `ScpVersion.V4 = 4` toujours ; header 12 o. inchangé.

## 7. Vérif attendue après fix PC (keyType=1)

- `dsp-service.log` : `SCP SYNC keyType=2 -> réponse ... keyType=1` puis
  `SCP UKEY2_INIT (…) -> SERVER_INIT (…)` → `SCP UKEY2 terminé key=…` →
  `SCP SYNC_SECURE de '…' ksc=… -> réponse` → business `interact hello`.
- logcat téléphone : `ScpClient … key type not match， change to ukey2` puis plus de
  close à 10 s ; `scp_stage` passe `Authenticate` → `ReadSyncSecure` → `Interact`.

## 8. ADDENDUM (T20) — pile native cpbus + levier AD

Complément important (détail dans `/tmp/oobkey_client17.md`) :
- La connexion PC d'OPSynergy 17.20.11 part du client **cpbus** de l'app
  (`com.oplus.interconnect.cpbus.impl.NetworkingImpl.connect` → `NativeBridge.connectV2(
  …, scpKeyType=-1, …)` → `nativeConnectV2` dans **libcpkit.so**, SCP natif Rust).
  L'app ne règle jamais `scpKeyType` ; le natif choisit la keyPolicy (UKEY2=1 ou OOBKEY=2,
  jamais BOTH : `requireResolvedKeyPolicy`). La pile Kotlin `pair/scp/*` décrite ci-dessus
  est celle du SDK/Agent (helper ptc-trigger / émulateur 16.x).
- Le choix OOBKEY(2) du vrai tél s'explique très probablement par le **même digest de
  compte** : PC `AD: 2fe175` (sdp.py, `DSP_ACCOUNT_DIGEST`) == digest du tél (`AD=2FE175`
  dans son QUERY, log 10:15:17) → « même compte O+ » → clé hors-bande → OOBKEY.
- Leviers PC (par ordre de coût) :
  1. `DSP_ACCOUNT_DIGEST=<3 octets hex ≠ 2fe175>` → le tél devrait annoncer keyType=1
     dans son SYNC → UKEY2 existant. (Le filtre d'AD ne bloque que SENSELESS d'après le
     reverse 16.x §6.4 ; si la découverte casse, revenir à 2fe175.)
  2. Répondre au SYNC `keyType=1` (fallback UKEY2 garanti sur la pile Kotlin 17.x,
     `pair/scp/c.b` : « key type not match， change to ukey2 » ; à tester sur le natif).
  3. Répondre `3 (BOTH)` : inutile (Kotlin garde OOBKEY ; rien observé sur le vrai tél).
- OOBKEY 5/6/7 côté PC : impossible (compte O+ + `com.oplus.ndsf`/`IAccountUtil` +
  cloud) ; le natif n'a même rien envoyé après le Sync ack keyType=2 (≠ pile Kotlin qui
  aurait envoyé msgType 5 immédiatement).
