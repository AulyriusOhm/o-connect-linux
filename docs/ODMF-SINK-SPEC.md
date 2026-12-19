# ODMF SINK — spécification d'implémentation du récepteur de cast (O+ Connect, PC)

Version analysée : O+ Connect Windows **17.100.10**, `odmf.dll` (SinkManager **4.0.2**,
chaîne `18149e058` + log `odmf version: ` @`SM/FUN_180013710`), PE32+ x86-64, ImageBase
`0x180000000`, linké MSVC 14.0, daté 2025-11-02.

Ce document est une **spécification de réécriture**, pas un journal. Chaque affirmation
porte sa source. Tout ce qui n'est pas prouvé par le binaire est marqué
**[NON PROUVÉ]** et repris en §8.

---

## 0. Notation des sources

| Préfixe | Fichier |
|---|---|
| `NOTES §x` | `~/Documents/local/oconnect-linux/docs/reverse/NOTES.md` |
| `SM/<F>` | `…/docs/reverse/odmf_exports/cross_platform/os_common/sdk_business/pc_cast/pccast/sink_manager.cc/<F>__<addr>.c` |
| `ENG/<F>` | `…/odmf_exports/cross_platform/os_common/sdk_odmf/odmf_engine.cc/<F>__<addr>.c` |
| `PCC/<F>` | `…/odmf_exports/…/sdk_odmf/pc/peer_connection_client.cc/<F>__<addr>.c` |
| `NB/<F>` | `…/odmf_exports/…/sdk_odmf/transportbus/near_transport_bus.cc/<F>__<addr>.c` |
| `SIG/<mod>/<F>` | `…/odmf_exports/…/sdk_odmf/signaling/<mod>.cc/<F>__<addr>.c` |
| `ENGX/<F>` | décompilation complémentaire `odmf_extra/<F>__<addr>.c` — **preuves de décompilation retirées du dépôt (19/12)** |
| `PCX/<F>` | décompilation `phoneCast.exe` `phonecast/<F>__<addr>.c` — **preuves de décompilation retirées du dépôt (19/12)** |
| `STR <va>` | constante `.rdata` de `odmf.dll`, vérifiée par lecture binaire (adresse VA) |
| `MOD/<x>` | attribution de module, `…/docs/reverse/bin/odmf/function_modules.tsv` |

`<F>` = nom Ghidra de la fonction ; `<addr>` = adresse VA (base incluse), identique au
suffixe de fichier.

---

## 1. Modèle de processus et de threads

### 1.1 Hébergement

`odmf.dll` n'est ni un service ni un démon : c'est une **DLL in-process** chargée par
`phoneCast.exe` (l'UI Qt du cast). Les 18 imports d'`odmf.dll` par `phoneCast.exe` sont
listés au §6.1. Le singleton est `SinkManager::getInstance()` (export #56).

Objets et threads créés (chacun nommé par sa chaîne de log) :

| Objet | Threads | Preuve |
|---|---|---|
| `SinkManager` | `sink_manager_operation_thread` ; log `Operation thread created` | `STR 18149e0c5`, `STR 18149e0e3`, `SM/SinkManager__1800013f0` |
| `OdmfEngine` | `engine_operation_thread`, `engine_callback_thread`, `pc_load_sampler` | `STR 1814ae742`, `STR 1814ae75a`, `STR 1814ae78a`, `ENG/FUN_180245b80` |
| `OdmfEngine` → `OdmfSignalingServer` | `server_listen_thread` (+ `Listen end...`) | `SIG/odmf_signaling_server.cc/FUN_1802f20e0`, `ENGX/FUN_1802f20e0` |
| `NearTransportBus` (1 par bus : vidéo, audio) | `transport_bus_operation_thread`, `transport_bus_callback_thread`, `screen_capture_thread` | `STR 1814bacac/baccb/bace9`, `NB/FUN_1802f7700` |
| `PeerConnectionClient` (1 par bus) | `network_thread`, `worker_thread`, `signaling_thread` (threads libwebrtc), `dump_video_sink` | `PCC/FUN_18044d9f0` (`STR 1814cf8dd/8ec/924/932/968/979`), `STR 1814d1150` |
| `TimeSyncHelper` | `time_sync_server_thread` | `NOTES §5.9`, `MOD/cross_platform/os_common/sdk_odmf/signaling/time_sync_helper.cc` (5 f.) |

Convention de threading côté OPPO : **toute méthode d'API est marshalée** sur
`<objet>_operation_thread` via un `TaskRunner` (`PostTask` + `Wait` avec timeout). Preuves :
`SM/SetParameters__180004900` (alloue un lambda de 24 o, appelle
`*(this+0x70)` = operation thread runner, puis attend), `SM/GetAuthInfo__180004a50`
(`FUN_18025a990`/`FUN_18025aa60(&ev, 500000, …)` = attente max **500 ms**), `SM/StartClient__1800033c0`
(idem, `FUN_18025aa60(&ev, 500000, 0x7fffffffffffffff)`). Les clés sont accédées sous
`std::mutex` `this+0x90` (`FUN_1812fbad8` = lock, `FUN_1812fbae0` = unlock).

Le repaint/décodage et la capture ne sont jamais sur le thread appelant : la capture écran
a son propre `screen_capture_thread` (`NB/FUN_1802f7700`).

### 1.2 Ports : qui les choisit, valeurs

**`odmf.dll` n'a aucun port par défaut.** Le port est un paramètre remonté depuis l'UI.

`OdmfEngine::StartSignalingServer(ip, port)` — `ENGX/FUN_180247440` :

```c
uVar13 = param_2[2];                 /* taille de la std::string ip */
if (uVar13 == 0)  log "StartSignalingServer failed, server ip is empty";
else if (0xffff < param_3) log "StartSignalingServer failed, port is invalid: %d";
/* sinon PostTask(FUN_180251610) sur engine_operation_thread */
```
→ contraintes : `ip` non vide et `port ≤ 65535` (`0` n'est pas explicitement rejeté).
Aucune constante de port dans le binaire.

Appelé **une seule fois par `SinkManager`**, depuis le premier `StartClient` :
`SM/FUN_18000d890__18000d890` :

```c
if (this[0xec] == 1) { FUN_180247440(engine, ip, port); this[0xec] = 0; }
...
cVar7 = FUN_180248250(engine, bus_id, port);   /* ConnectLocalSignalingServer */
```

`StartClient(int client_id, char const* ip, int port, int width, int height, int frame_rate)`
(export #45, `?StartClient@SinkManager@@QEAAHHPEBDHHHH@Z`, `SM/StartClient__1800033c0`,
log `StartClient, client_id: %d, width: %d, height: %d, frame_rate: %d`).

Chaîne de provenance du port, prouvée jusqu'à `phoneCast.exe` :

1. `SinkManager::StartClient` ← `CastService` (`PCX/FUN_1400c5470`, log
   `startSinkClient: {}, {}, {}`), qui reçoit `ip` (`param_5`, `std::string*`) et
   `port` (`param_6`) en arguments ;
2. l'appelant est `ScreenMirrorController` (`PCX/FUN_1400bf690`, `FUN_1400c5470(this, client_id, quality, 0)`)
   qui tire `ip/port` de l'objet contrôleur, rempli par `createAuthData` ;
3. `createAuthData` (`PCX/FUN_1400b61f0__1400b61f0`) écrit `*param_2 = param_4` (le port
   reçu), y joint `SinkManager::GetAuthInfo(true)` et logue
   `createAuthData: auth_info is: {}` puis `createAuthData: port is: {}`.

Conclusion : **le port est choisi par l'application PC (couche O+ Connect/Electron) et
transmis à `odmf`** ; `odmf` ne fait que vérifier `1..65535`. La valeur par défaut exacte est
**[NON PROUVÉ]** (§8.1) — elle n'existe sous forme de constante ni dans `odmf.dll` ni dans
les 18 fonctions de `phoneCast.exe` décompilées.

`OdmfEngine::ConnectLocalSignalingServer(bus_id, port)` (`ENG/FUN_180248250`) délègue à
`OdmfEngine::ConnectSignalingServer(bus_id, <constante globale DAT_18172cf40>, port)` :
le PC se connecte **à son propre serveur** avec le même port, l'adresse étant une constante
du moteur (contenu non résolu, §8.2).

Serveur de time-sync : socket TCP **séparé**, `TimeSyncHelper::StartTimeSyncServer(ip, port)`
(`NOTES §5.9`, logs `ip may be invalid` / `port is 0`), config `time_sync_server_ip` /
`time_sync_server_port` (clés vérifiées, `STR 1814ce8xx`).

### 1.3 Sockets par session

| Socket | Rôle | Preuve |
|---|---|---|
| 1 TCP **accepté** | canal *vidéo* | `SIG/odmf_signaling_server.cc/FUN_1802f2b80` (`New connection %d`, `Server listening on port: %d`) |
| 1 TCP **accepté** | canal *audio* | idem, distingué par `is_audio` (`TryToPairClients @1802f3660`, `, pairing_is_audio: %d`) |
| 1 TCP **sortant loopback** | client local du bus vidéo | `SM/FUN_18000d890` → `FUN_180248250` |
| 1 TCP **sortant loopback** | client local du bus audio | idem, sous condition `SinkManager[0xed]==1 && [0xee]==0` |
| 1 TCP écoute | time-sync | `NOTES §5.9` |
| 0..n UDP | média WebRTC (ICE) | `MOD/p2p/client/basic_port_allocator.cc` (26 f.), `pc/rtp_transport.cc` |
| 1 UDP sortant | STUN `stun:stun.l.google.com:19302` | `PCC/FUN_18044e550` |

Donc **par session de miroir : 4 sockets TCP de signalisation** (2 acceptés par le PC, 2
émis vers le serveur local) **+ le plan média UDP**. Le serveur d'appairage apparie un
socket entrant avec un socket local (`NOTES §5.8` : `, Paired is … and …`,
`skip candidate : already_paired=%d, same_initiator=%d`, `is_initiator` doit différer).

Encadrement TCP : préfixe **16 bits big-endian**, puis payload ; 1er octet du payload = `{`
(JSON clair) ou `0x01` (JSON chiffré), sinon `TryResync` (`NOTES §5.1`, `SIG/…/FUN_18044a0d0`,
`SIG/odmf_signaling_msg_helper.cc/FUN_1805bf910`).

### 1.4 Cycle de vie

```
UI ──CreateSinkClient(CastMode, single_audio)──► SinkManager        (client_id, bus_id)
UI ──RegisterSinkClientListener(l)────────────► SinkManager        (callbacks §6.2)
UI ──EnableHardwareAcceleration(enable,hw)────► SinkManager → OdmfEngine
UI ──GetMaxCastFrameRate(hw, model_name)──────► plafond fps (§4.8)
UI ──StartClient(cid, ip, port, w, h, fps)────► [1er appel seulement] OdmfEngine::StartSignalingServer(ip,port)
                                               OdmfEngine::ConnectLocalSignalingServer(bus_id,port)
                                               cache {w,h,fps} dans le client
                                               OdmfEngine::SetVideoResolutionAndBitrate(bus_id,w,h)
                                               SendExpectedMediaParams(cid)   → SET_PARAMETER
                                               (audio : ConnectLocalSignalingServer 2e bus)
téléphone ──TCP──► serveur local ──apparie──► socket local ──► OdmfSignalingClient
             OdmfAuthRequest / OdmfAuthResponse / (AES-GCM) / PairSuccess   (§2)
             send{type:offer|answer,sdp} + send{candidate}                   (§3.4)
             ──► ICE ──► média RTP (§3.6) + DataChannel « OdmfDataChannel »
DataChannel OPEN ──► PC_HARDWARE_INFO + EXTENDED_VIDEO_CONFIG + VIDEO_BITRATE_ANALYTICS (§4.7)
téléphone {"COMMAND":"interaction"} ──► SET_PARAMETER (rappel de la config courante)   (§4.2)
UI ──SetParameters(cid,w,h,fps)──► RECONFIG ──► téléphone ──► RECONFIG_ACK              (§4.5)
UI ──StopClient(cid) / SinkManager::Destroy()  (timeouts kDestroyEngineWaitMs/kDestroyOperationWaitMs)
```

Fin de vie : `Destroy` logue `SinkManager::Destroy: timed out waiting for teardown on
operation_thread` / `… abandoned odmf_engine` (`SM/Destroy__180001f20`,
`SM/DestroyEngineOnOperationThread__180002360`) ; deux constantes exportées bornent les
attentes : `SinkManager::kDestroyEngineWaitMs`, `kDestroyOperationWaitMs` (exports #57/#58).

---

## 2. Appairage / authentification

### 2.1 Matériel cryptographique

`signaling/auth_util.cc` (9 fonctions, `NOTES §5.3`) :

| Fonction | Preuve / détail |
|---|---|
| `GenerateEcdhKeypair` | `SIG/auth_util.cc/FUN_1802ed890` : `EC_GROUP_new_by_curve_name(0x19f=415=P-256)` (`FUN_18031f1a0(0x19f)`) puis `EC_KEY_generate_key` ; logs `GenerateEcdhKeypair create curve failed` / `generate key failed` |
| `ConvertAuthInfoToJson` | `FUN_1802ed970` : `i2d_EC_PUBKEY` (`FUN_180422960`) → DER, puis **base64** (`FUN_1804229c0`) de la clé **et** de l'`odmf_id` |
| `VerifyClientIdentity` | `FUN_1802ee100` |
| `GetOdmfId` / `GetOdmfKey` / `GetSharedKey` | `FUN_1802eeb20` / `FUN_1802eec50` / `FUN_1802eecf0` |
| `EncryptAes256Gcm` / `DecryptAes256Gcm` | `FUN_1802ef040` / `FUN_1802ee800` |

Stockage interne de l'objet `AuthUtil` (offsets stables, prouvés par les copies de 32 octets) :

| offset | contenu |
|---|---|
| `+0x00..0x1f` | `std::string` `odmf_id` |
| `+0x20..0x3f` | **clé de message** 32 o (`GetOdmfKey`) |
| `+0x40` | `EVP_PKEY*` clé EC locale |
| `+0x48..0x67` | **secret ECDH** 32 o (`GetSharedKey`) |

`GetOdmfKey` copie exactement 32 octets (`SM`-style : `*(u32)(lVar1+0x20..0x2c)` + `*(u64)(lVar1+0x30)` +
`*(u64)(lVar1+0x38)`), `GetSharedKey` fait de même depuis `+0x48`.

### 2.2 Ce que le PC publie hors bande (`GetAuthInfo`)

`SinkManager::GetAuthInfo(bool create_new)` (export #12) → `OdmfEngine::CreateNearFieldAuthInfo(regen)`
(`ENG/FUN_18024b300`, logs `CreateNearFieldAuthInfo regenerate: %d` / `… failed`) →
`ConvertAuthInfoToJson`. JSON produit (clés vérifiées dans `.rdata` :
`STR 1814b95f8` = `id\0public_key\0timestamp\0auth_version`, `STR 1814b9600` = `id`) :

```json
{"id":"<base64(odmf_id)>",
 "public_key":"<base64(DER SubjectPublicKeyInfo P-256)>",
 "timestamp":<int32>,
 "auth_version":1}
```

`auth_version` est écrit en dur à `1` (`FUN_180045ea0(&local_168,1)` avant
`json["auth_version"]`), `timestamp` vient de `*(u32*)(param_2+0x34)`.
`ConvertAuthInfoToJson` logue `ConvertAuthInfoToJson: <json>` (`STR 1814b94e4` = chemin source,
`STR 18149f278` = format de log).

C'est ce blob (avec le **port**, cf. §1.2) que `phoneCast.exe` remet au téléphone
(`createAuthData`). **[NON PROUVÉ]** : le canal de transport de ce blob (QR code / databus
`datatrans.dll` / affichage) — non tranché par le décompilé.

### 2.3 Handshake sur la socket

1. Téléphone → `{"cmd":"OdmfAuthRequest", …}` (`NOTES §5.4`).
2. PC → `OdmfAuthResponse` (`SIG/FUN_1804471d0`), verbatim :

```json
{"cmd":"OdmfAuthResponse",
 "local_user_name":"win_client",
 "local_user_id":"1234",
 "local_transportbus_id":"<bus id>",
 "local_application_id":"<app id>",
 "platform":"windows",
 "high_performance":"1",
 "x264":"1",
 "is_local_client":false}
```
   `x264:"1"` = capacité codec annoncée par le PC (`NOTES §5.5`).
3. Le téléphone renvoie son identité chiffrée : `{id, iv, data}` (les 3 champs sont des
   **chaînes base64** : `VerifyClientIdentity` fait `FUN_1802ee710` = base64-decode sur
   `param_3` (IV) et `param_4` (ciphertext)).
4. `VerifyClientIdentity(client_auth, iv_b64, ct_b64)` — `FUN_1802ee100` :

```c
/* clé publique du pair */
buf = base64_decode(local_78);                     /* FUN_1802ee710 */
if (buf.size() < 0x10) { /* SSO direct */ }
ECK  = d2i_EC_PUBKEY(NULL, &buf, len);             /* FUN_180422800 */
if (ECK == NULL) log "VerifyClientIdentity parse client public key failed";
bits = EVP_PKEY_bits(local_key->pkey);             /* FUN_180317fe0 + FUN_18031bf30 */
if (bits > 0x100) log "VerifyClientIdentity failed, secret len is too large";  /* > 256 bits */
ECDH_compute_key(secret, (bits+7)>>3 /*=32*/, ECK->pub_key, local_key);        /* FUN_180422b70 */
if (n <= 0) log "VerifyClientIdentity ECDH computation failed";
store secret -> AuthUtil+0x48..0x67;               /* 32 o */
iv  = base64_decode(param_3);
ct  = base64_decode(param_4);
plain = AES_256_GCM_decrypt(ct, secret /*32 o*/, iv /*longueur fournie par le tel*/);  /* FUN_1802ee800 */
if (plain == NULL) log "VerifyClientIdentity decrypt cipher failed, iv size: %d";
if (plain.size() != odmf_id.size() || memcmp(plain, odmf_id)) {
    log "VerifyClientIdentity failed, odmf_id: <plain>";  return false;
}
log "VerifyClientIdentity success";  return true;
```

Le « mot de passe » est donc **l'`odmf_id` lui-même**, chiffré en AES-256-GCM avec le secret
ECDH brut (pas de KDF, pas de hash) : c'est une **preuve de possession de la clé privée**.

`DecryptAes256Gcm` (`FUN_1802ee800`) : `EVP_CIPHER_CTX_new`, `EVP_DecryptInit_ex(ctx,
EVP_aes_256_gcm(), NULL, key, **32**)` (`FUN_180317960(...,0x20)`), `EVP_DecryptUpdate(ct)`,
tag 16 o vérifié (`apuStack_2d0[3] = 0x10`), logs `DecryptAes256Gcm failed, key is null`,
`DecryptAes256Gcm failed`.

### 2.4 Chiffrement des trames de signalisation

Actif **seulement** quand `*(this+0x1aa)==1 && *(this+0x1ab)==1` (`0x1ab` = `is_pair_success_`),
donc **à partir de `PairSuccess`** (`NOTES §5.2`, `SIG/…/FUN_180448630` =
`ParseEncryptedMessage`). Layout du payload (prouvé par les 3 `substr` de
`SIG/odmf_socket_local.cc/FUN_180436450`) :

```
offset 0        : 0x01                       (discriminant « chiffré »)
offset 1 .. 13  : 13 octets inutilisés au déchiffrement
offset 14 .. 25 : IV 12 octets
offset 26 ..    : ciphertext || tag GCM (16 o)  ->  JSON clair
```

```c
FUN_18002a810(msg, &s1, 1,    0xd);      /* ignoré  */
FUN_18002a810(msg, &iv, 0xe,  0xc);      /* IV      */
FUN_18002a810(msg, &ct, 0x1a, len-0x1a); /* ct+tag  */
FUN_1802eec50(param_1[4], &key);         /* GetOdmfKey : 32 o */
FUN_1802ee800(&plain, &iv, &key, &ct);   /* AES-256-GCM */
```

Clé = **`odmf_key`** (`+0x20`, `GetOdmfKey`), **pas** le secret ECDH. Elle est utilisée
symétriquement en émission (`SIG/…/FUN_180442260` → `GetOdmfKey` + `EncryptAes256Gcm`
`FUN_1802ef040`) et en réception. Son origine (dérivation depuis l'ECDH, aléa, valeur de
config) n'est **pas** déterminée : §8.3. IV = 12 octets aléatoires par message.

Après `PairSuccess`, `IsValidMessage` n'accepte plus que les `cmd` autorisés tant que
l'auth n'est pas validée (`SIG/odmf_socket.cc/FUN_180446270`, `NOTES §5.8`) ; les messages
`Abort`/`bye` sont traités par `SIG/odmf_socket_local.cc/FUN_180435fa0`.

---

## 3. Établissement média

### 3.1 Création du `PeerConnection` (une par bus)

`PeerConnectionClient::InitializePeerConnection` (`PCC/FUN_18044d9f0`) :

1. 3 threads libwebrtc : `network_thread` (avec socket server, `FUN_18025c710`),
   `worker_thread`, `signaling_thread` — logs d'échec fatals
   `Failed to start network thread` / `worker thread` / `signaling thread`.
2. `PeerConnectionFactory` (`FUN_1805d4470(network, worker, signaling, event, adm?, aenc, adec, venc, vdec, mixer)`)
   → `Error, Failed to initialize PeerConnectionFactory`.
3. Si `network_type < 5` et `ip` non vide : `SetPcCastNetworkType(type, ip)`
   (`FUN_1802e7770`, log `SetPcCastNetworkType: %d, ip: %s`) — force l'interface réseau.
4. `CreatePeerConnection` (`PCC/FUN_18044e550` / `ENGX/FUN_18044e550`) :
   `RTCConfiguration` zéroté (`FUN_181443da0(&cfg,0xaa,400)`) puis constructeur par défaut
   (`FUN_1805d6320`), champs forcés : `+0x18=3`, `+0x1c=1`, `+0x20=1`, `+0x40=2`, `+0x44=1`,
   `+0x58=1`, `+0x74=1`, `+0xe8=1` (sémantique de champ **[NON PROUVÉ]** : la disposition
   exacte de `webrtc::PeerConnectionInterface::RTCConfiguration` n'est pas reconstituée),
   puis **un seul serveur ICE** :

```c
FUN_180450200(&ice_server, "WEBRTC_CONNECT", "stun:stun.l.google.com:19302");
FUN_180454e40(&cfg, &cfg.servers.end, &ice_server);   /* push_back */
```
   → **STUN Google public, aucun TURN, aucun credential**. Log d'échec
   `CreatePeerConnection failed: <err>`.
5. Si `client+0x17b == 1` : ouvre un *dump sink* vidéo (`CreatePeerConnection open video dump`).
6. `AddTracks` puis `CreateOffer` conditionnel (§3.3).

Field trials WebRTC, construits par `PeerConnectionClient::InitFieldTrials`
(`PCC/FUN_18044b4b0`, 8 527 o) sous forme d'une chaîne
`"clé/valeur/clé/valeur/…"` passée à libwebrtc :

| Field trial | Flag source | Log |
|---|---|---|
| `ODMF-RsFEC/Enabled/` | `client+0xfc` | `Enable RSFEC field trial.` |
| `WebRTC-FlexFEC-03-Advertised/Enabled/WebRTC-FlexFEC-03/Enabled/` | `client+0xfd` | `Enable FlexFEC field trial.` |
| `WebRTC-IntelVP8/Enabled/` | toujours | — |
| `WebRTC-Audio-Red-For-Opus/Enabled/` | `client+0x172` | `Enable WebRTC red for opus field trial.` |
| **`ODMF-Srtp/Disabled/`** | `client+0x17d` | **`Disable srtp.`** |
| `ODMF-Heycast-Mode/Enabled/` | `client+0xe8` | `Enable Heycast mode` |
| `ODMF-Max-Paced-Queue-Time/time:%d/` | `client+0xe8` | `[SCK] Limit max paced queue time = %d for HeyCast.` |
| `WebRTC-Pacer-MinPacketLimitMs/%d/` | `client+0xe8` | `[SCK] Limit min paced packet = %d` |
| `ORTC-Audio-Dtx-For-Opus/Enabled/` | `client+0x174` | `Enable Dtx for Opus field trial.` |
| `ORTC-Audio-InBandFec-For-Opus/Enabled/` | `client+0x173` | `Enable InBandFec for Opus field trial.` |
| `WebRTC-ForcePlayoutDelay/min_ms:%d,max_ms:%d/` | — | — |
| `ODMF-AudioInputParameters/sr:%d,ch:%d/`, `ODMF-AudioOutputParameters/…` | — | — |
| `ODMF-Allowed-Media-Network/allowed:%d/` | — | `Set allowed media network field trial: %d` |
| `ODMF-Audio-Delay-Log`, `ODMF-Debug-Mode`, `ODMF-Video-Delay-Log`, `ODMF-Data-Channel-Log`, `ODMF-Audio-Dump`, `ODMF-Audio-AGC/Disabled/`, `ODMF-Audio-Pcm-Rec`, `ODMF-ExpDisp-Mode` | `+0x177/+0x176/+0x179/+0x17c/+0x194/…` | chacun son log |

Les flags viennent de la configuration globale (ex. `Global_Is_Enabled_RsFEC`,
`STR 1814b8ee0`, lu par `global_configs.cc` : `MOD/cross_platform/utils/global_config/global_configs.cc`).
`ODMF-Srtp` est aussi lu côté libwebrtc patché : `pc/srtp_transport.cc` contient la chaîne
`ODMF-Srtp` (`STR 18161d420`, fonction `FUN_180f17400`).

### 3.2 Pistes, transceivers, DataChannel

`PeerConnectionClient::AddTracks` (`PCC/FUN_18044ebb0`) :

1. Si des pistes existent déjà → `AddTracks abort, tracks have been added`.
2. Crée le DataChannel, label construit en clair dans le code :
   `0x666d644f` = `"Odmf"`, `0x61746144` = `"Data"`, `0x6c656e6e616843` + `'l'` = `"Channel"`
   → **label = `OdmfDataChannel`** ; `client+0x234 = 0` ; observer `client+0x10`.
3. Si `cast_mode == 3` (Extended Display) : **vidéo seulement** (`FUN_18044f340`).
4. Sinon, deux transceivers `RecvOnly` :
   `AddTransceiver(kAudio=0, nullptr, {direction=2 /*kRecvOnly*/})` puis
   `AddTransceiver(kVideo=1, nullptr, …)` (`FUN_1805d7400` = `RtpTransceiverInit`).
   Succès → log `, audio RecvOnly` / `, video RecvOnly` ; échec → repli
   `AddAudioTrack` (`FUN_18044f8c0`) / `AddVideoTrack` (`FUN_18044f340`, label
   `video_label`, `STR 1814cfbca`).

Conséquence SDP : le PC est **`a=recvonly`** sur l'audio et la vidéo, et **offre/answer avec
un seul `m=application`** (DataChannel) + `m=audio` + `m=video`.

### 3.3 Qui offre ?

`NearTransportBus::OnSocketConnected` (`NB/FUN_1802fe210`) :

```c
if (client+0x1b0 /* peer_connection_client_ */ != NULL) {
    ok = PeerConnectionClient::InitializePeerConnection(pcc, net_type, ip);
    if (!ok) log "Failed to initialize PeerConnection, bus_id: %s";
}
if (*(char*)(bus+0x38) == 1 && pcc)          /* is_initiator */
    PeerConnectionClient::CreateOffer(pcc);  /* PCC/FUN_180450300 */
if (bus+0x1d0 && bus+0x1b8)                  /* description distante en attente */
    FUN_1804452c0(signaling_client, remote_desc, port);
```

- `bus+0x38 == 1` (bus initiateur) : **le PC offre**. `CreateOffer` (`PCC/FUN_180450300`)
  construit des `RTCOfferAnswerOptions` **par défaut** avec un
  `offer_to_receive_video = -1` / `offer_to_receive_audio = -1`
  (`STR 1814cf6a0` = `ff ff ff ff ff ff ff ff 01 00 01 00 01 00 00 00`) et pose
  `client+0x1f0 = 1` avant l'appel.
- Sinon : le PC attend l'offre du téléphone (`NB/OnRemoteDescription @1802faae0` →
  `PCC/SetRemoteDescription @1804504f0`) et libwebrtc génère la réponse implicitement
  (`MOD/pc/sdp_offer_answer.cc`, 39 fonctions ; `SdpOfferAnswerHandler::DoSetRemoteDescription`
  `STR 1815e6403`).

L'appairage impose `is_initiator` **différent** entre les deux sockets d'un même device
(`NOTES §5.8`), donc **un bus offre, l'autre répond**.

### 3.4 Transport de la signalisation SDP/ICE

Tout passe dans un message `send`, `msg` étant une **chaîne** JSON (double encodage,
`NOTES §5.6`). `OdmfSignalingClient::SendDescription` (`ENGX/FUN_1804443a0`) :

```c
FUN_18004c6e0(&obj);                                   /* objet JSON vide            */
FUN_180045f60(&str, SdpTypeToString(desc->type()));    /* "offer" | "answer"         */
json["type"] = str;                                    /* clé STR 1814ce7c1 = "type" */
json["sdp"]  = desc->sdp;                              /* clé STR 1814ce835 = "sdp"  */
if (this[0x35] /* is_pair_success_ */ == 1) {
    log "… , sending SDP immediately, local_bus_id: %s";
    FUN_18004c740(&json_dump, &json_str, &obj);        /* json.dumps                 */
    FUN_180443f70(&wrapped, &json_str);                /* {"cmd":"send","msg":"<str>"} */
    FUN_180442260(this, "send", &wrapped);
} else {
    log "… , queuing SDP message, local_bus_id: %s";    /* file d'attente              */
}
```
`SendMessageInQueue` porte le log `SendMessageInQueue abort, still no make a pair`
(`NOTES §5.6`) : **aucun SDP n'est émis avant `PairSuccess`**.

`SendCandidate` (`ENGX/FUN_180444b70`) émet, sans enveloppe `msg` :
`{"cmd":"send","type":"candidate","id":"<sdpMid>","label":<mLineIndex>,"candidate":"<cand>"}`
(clés vérifiées `STR 1814ce889` = `candidate\0id\0label`). Réception :
`SIG/…/FUN_180447e60` lit `id`, `label`, `candidate` puis
`AddIceCandidate` ; log d'erreur `Can't parse received candidate message. SdpParseError was: …`.

`SendPCCodec` (`SIG/…/FUN_180441dc0`) : `{"cmd":"send","type":"pc_codec","codec":"<x264|…>"}`
(`STR 1814ce7c1`-bloc : `send\0cmd\0pc_codec\0type\0codec`), seul message **sans** `msg`.

### 3.5 Codecs : ce qui est prouvé, ce qui ne l'est pas

Ce qui est **prouvé** :

* `odmf.dll` ne contient **aucun texte SDP** : le SDP est produit par libwebrtc lié
  statiquement (`MOD/api/webrtc_sdp.cc` 7 f., `MOD/pc/sdp_offer_answer.cc` 39 f.,
  `MOD/pc/webrtc_session_description_factory.cc` 6 f.). `SendDescription` ne fait que
  transporter la chaîne.
* Tables de noms de codecs présentes :
  `STR 18156de56` = `VP8\0VP9\0AV1\0H264\0H265\0profile-level-id\0…` (avec
  `x-google-per-layer-pli`, `CN` juste avant) et
  `STR 1815867a0` = `VP8\0VP9\0AV1\0H264\0Generic\0H265\0AV1X\0`.
  → l'ensemble décodable est **{VP8, VP9, AV1, H264, H265}**.
* **H.265 est un ajout OPPO complet** (libwebrtc patché) :
  `MOD/modules/video_coding/codecs/h265/h265.cc` (`Creating H265DecoderImpl.`
  `STR 1815865ca`), `h265_decoder_impl.cc` (7 f.),
  `MOD/modules/rtp_rtcp/source/rtp_packetizer_h265.cc`,
  `MOD/modules/rtp_rtcp/source/video_rtp_depacketizer_h265.cc`,
  `MOD/modules/video_coding/h265_vps_sps_pps_tracker.cc`,
  `MOD/common_video/h265/{h265_sps_parser,h265_pps_parser,h265_bitstream_parser}.cc` ;
  logs `Using D3D11 hardware acceleration for HEVC` (`STR 18159c123`),
  `No suitable pixel format found for HEVC D3D11 decoding` (`STR 18159c14e`),
  `FFmpeg HEVC` (`STR 18159c1d9`), `WebRTC.Video.H265DecoderImpl.Event` (`STR 18159c2a9`).
* H.264 : `MOD/modules/video_coding/codecs/h264/{h264_decoder_impl,h264_encoder_impl2,h264}.cc`,
  `rtp_format_h264`, `h264_sps_pps_tracker`, message
  `Using D3D11 hardware acceleration for H264` (`STR 18159d0f5`).
* H.265 est aussi annoncé hors SDP : `SinkManager::IsHardwareAccelerationSupported` renvoie
  `support_h265_hardware_decoder` (`this[0x139]`, `SM/IsHardwareAccelerationSupported__180003ee0`)
  et le SDP `pc_codec`/`x264` du `OdmfAuthResponse` porte la capacité d'encodage du PC.

Ce qui n'est **pas prouvé** : les lignes `m=video`, les `a=rtpmap`/`a=fmtp` exactes, les
**numéros de payload** (libwebrtc les attribue dynamiquement :
`MOD/call/payload_type_picker.cc`), l'ordre des codecs offerts, la présence effective de
chaque codec dans l'`answer`. → §8.4. À trancher par capture.

### 3.6 Quel transport porte réellement la vidéo après ICE

Prouvé :

1. La vidéo est une piste WebRTC ordinaire, `recvonly`, sur le transport ICE
   (`MOD/p2p/base/*`, `MOD/pc/rtp_transport.cc`), RTP/RTCP muxé
   (`MOD/pc/rtcp_mux_filter.cc`), BUNDLE géré par `jsep_transport_controller`.
2. DTLS est présent et actif : `MOD/p2p/dtls/dtls_transport.cc` (15 f.),
   `MOD/pc/dtls_srtp_transport.cc` (4 f.), certificats
   (`MOD/rtc_base/boringssl_certificate.cc`, `rtc_base/ssl_fingerprint.cc`),
   logs `DTLS-SRTP enabled; sending DTLS identity request (key type: …)`
   (`STR 1815eaab2`), `DTLS-SRTP key installation for RTP failed` (`STR 18161d1e3`).
3. **Mais SRTP peut être désactivé** : le field trial `ODMF-Srtp/Disabled/`
   (commentaire `Disable srtp.`, `PCC/FUN_18044b4b0`) est lu dans `pc/srtp_transport.cc`
   (`STR 18161d420` = `ODMF-Srtp`, `FUN_180f17400`). Quand il est actif, la pile patchée
   court-circuite le chiffrement des paquets RTP/RTCP.
4. FEC : RS-FEC maison (`MOD/modules/rtp_rtcp/source/rsfec_{sender,receiver,generator,header_reader_writer}.cc`,
   `call/rsfec_receive_stream_impl.cc` — Reed-Solomon, cf. `openfec` lié statiquement,
   `NOTES §4`), FlexFEC-03 (`flexfec_*`, `flexfec_03_header_reader_writer.cc`) et ULPFEC
   (`ulpfec_*`), tous **advertisables** (field trials §3.1). Logs
   `Duplicate FLEXFEC codec: ignoring PT=`, `Duplicate RSFEC codec: ignoring PT=`,
   `Multiple FlexFEC streams in local SDP, but our implementation only supports a single
   FlexFEC stream…`.
5. Contrôle de congestion : **deux** contrôleurs dans le binaire, Google CC classique
   (`goog_cc/*`) **et** SCReAM v2 (`modules/congestion_controller/scream/scream_v2.cc`) ;
   retours `transport-cc` (`transport_feedback_adapter.cc`,
   `transport_sequence_number_feedback_generator.cc`) et REMB (`rtcp_packet/remb.cc`).
   Le choix est fait par configuration/field trial **[NON PROUVÉ]** (§8.5).
6. Pacing : `pacing/pacing_controller.cc`, `bitrate_prober.cc`, plus les réglages
   `ODMF-Max-Paced-Queue-Time` / `WebRTC-Pacer-MinPacketLimitMs` (§3.1).

Réponse synthétique : **RTP sur la paire ICE sélectionnée (UDP en général, TCP possible),
protégé par DTLS-SRTP — sauf si `ODMF-Srtp/Disabled` est actif, auquel cas RTP circule en
clair.** La vidéo n'est jamais transportée par la socket de signalisation. La valeur par
défaut du flag `client+0x17d` n'est pas prouvée (§8.6).

---

## 4. Négociation de qualité — **section critique**

### 4.1 Les trois entiers de référence

À `StartClient(cid, ip, port, **w, h, fps**)`, le PC mémorise la cible dans
l'enregistrement client (`SM/FUN_18000d890`) :

```
client+0x50 = width      (log "StartClient: Setting video resolution and bitrate for client_id=%d, resolution=%dx%d")
client+0x54 = height
client+0x58 = frame_rate
client+0x68 / +0x6c      = résolution réelle du flux (remplie par HandleVideoResolutionChanged)
client+0x70              = rotation (degrés, = rotation*90)
client+0x60/+0x61        = rotatesWithContent / foldRotatesWithContent
```

C'est **ce triplet {w,h,fps}** que le PC renégocie ensuite en permanence.

### 4.2 `SET_PARAMETER` — la commande de cadrage (PC → téléphone)

`SinkManager::SendExpectedMediaParams(client_id, bool via_engine)` —
`SM/SendExpectedMediaParams__1800087d0` (verbatim) :

```c
json["COMMAND"]                 = "SET_PARAMETER";
json["width"]                   = client->w;      /* u32 @client+0x50 */
json["height"]                  = client->h;      /* u32 @client+0x54 */
json["fps"]                     = client->fps;    /* u32 @client+0x58, clé STR 18149effb */
json["rotatesWithContent"]      = client->r0;     /* u8  @client+0x60 */
json["foldRotatesWithContent"]  = client->r1;     /* u8  @client+0x61 */
/* envoi : soit FUN_1802489a0 (OdmfEngine::SendViaSignaling), soit un appel indirect
   (this+0x68 = engine) ; clés vérifiées STR 18149e851="COMMAND",
   STR 18149efed="SET_PARAMETER", STR 18149f000="rotatesWithContent",
   STR 18149f020="foldRotatesWithContent" */
```

Émis **deux fois** dans le cycle de vie :

1. juste après `ConnectLocalSignalingServer` réussi, si `cast_mode != 3`
   (`SM/FUN_18000d890` : `if (result==0 && this[0x184]!=3) SendExpectedMediaParams(this, client_id, true);`) ;
2. à chaque `{"COMMAND":"interaction"}` reçu du téléphone
   (`SM/FUN_180013df0` : `if (cmd == "interaction" && len == 11) SendExpectedMediaParams(this, client_id, false)`).

`interaction` est donc la **sonde d'état** du téléphone : il redemande la configuration
d'encodage courante. Toute réécriture doit répondre immédiatement, avec les valeurs
courantes, sans quoi le téléphone encode à l'ancienne résolution.

### 4.3 `RECONFIG` — la renégociation (PC → téléphone → ACK)

`SinkManager::SetParameters(client_id, w, h, fps)` (export #41) =
`SM/SetParameters__180004900` (maréchalise sur le thread) → `SM/FUN_180010600` :

```c
/* 1. mise à jour du cache AVANT l'envoi */
if (w  >= 0) client->w   = w;      /* +0x50 */
if (h  >= 0) client->h   = h;      /* +0x54 */
if (fps>= 0) client->fps = fps;    /* +0x58 */
/* 2. si les 3 sont < 0 -> "SetParameters abort, invalid argument" + ReportSetParamsResult(id,false) */
/* 3. sinon envoi */
json["COMMAND"] = "RECONFIG";
json["width"]   = max(w,   0);
json["height"]  = max(h,   0);
json["fps"]     = (fps > 0) ? fps : 0;
```
Le téléphone répond `RECONFIG_ACK` → `SM/ParseReceivedData` → `OnSetParamsResult(client_id,
true)` (`SM/FUN_180013df0`, log `OnSetParamsResult, client_id: %d, result: true`), et
`SinkManager::ReportSetParamsResult(id, bool)` (export #36,
`SM/ReportSetParamsResult__180008430`, log `ReportSetParamsResult, id: %d, result: %d`)
remonte vers l'UI. En cas d'échec (client inconnu, argument invalide) le PC émet
**immédiatement** `ReportSetParamsResult(id,false)`.

### 4.4 Débit : les paliers exacts (le levier n°1)

`PeerConnectionClient::SetVideoResolutionAndBitrate(w, h)` —
`PCC/FUN_18044fd50` (verbatim, valeurs décimales rétablies) :

```c
if (w < 1 || h < 1) { log "[SCK] … failed: invalid resolution %dx%d"; return; }
client->w = w; client->h = h;                    /* +0xf0 / +0xf4 */
uVar5 = w * h;                                    /* pixels, u32 */
if (uVar5 >= 0x7e9001 /* 8 294 401 */) {          /*  > 3840x2160  */
    min_kbps = 3000; max_kbps = 10000;
    log "[SCK] …: 4K+ resolution (%dx%d, %u pixels), min=3000 kbps, max=10000 kbps";
} else if (uVar5 >= 0x1fa401 /* 2 073 601 */) {    /*  > 1920x1080  */
    min_kbps = 10000; max_kbps = 10000;
    log "… : 2K resolution (…)";
} else if (uVar5 >= 0xe1001 /* 921 601 */) {       /*  > 1280x720   */
    min_kbps = 10000; max_kbps = 10000;
    log "… : 1080p resolution (…)";
} else {
    min_kbps = 500;  max_kbps = 2000;
    log "… : 720p- resolution (…)";
}
log "[SCK] … : Calculated bitrate range: min=%d kbps, max=%d kbps";
SetVideoBitrate(client, min_kbps, max_kbps);      /* FUN_180451810 */
if (client+0xb0) observer->OnVideoBitrateChanged(min, max);
```

Table consolidée (bornes **strictes**, `>` et non `>=`) :

| `w*h` (pixels) | palier | min | max |
|---|---|---|---|
| ≤ 921 600 (≤ 1280×720) | `720p-` | **500 kbps** | **2 000 kbps** |
| 921 601 … 2 073 600 (1080p) | `1080p` | **10 000 kbps** | **10 000 kbps** |
| 2 073 601 … 8 294 400 (>1080p, ≤ 4K) | `2K` | **10 000 kbps** | **10 000 kbps** |
| ≥ 8 294 401 (> 3840×2160) | `4K+` | **3 000 kbps** | **10 000 kbps** |

⚠ Conséquence à recopier telle quelle : **1280×720 pile tombe dans `720p-` (500–2000 kbps)**
et **1920×1080 / 2560×1440 / 3840×2160 pile tombent dans 10 000/10 000 kbps constant**.

Application des bornes — `PeerConnectionClient::SetVideoBitrate(min_kbps, max_kbps)` =
`PCC/FUN_180451810` : récupère les `RtpParameters` du **sender vidéo** (`client+0x60`),
itère les `encodings` (stride `0x148`) et écrit

```c
enc->max_bitrate_bps = max_kbps * 1000;   /* @+0x3c, flag "set" @+0x40 */
enc->min_bitrate_bps = min_kbps * 1000;   /* @+0x44, flag "set" @+0x48 */
... sender->SetParameters(params);
```
Logs : `: local_video_sender_ is null, bitrate will be set later when sender is created`,
`: RtpParameters.encodings is empty, bitrate will be set later after SDP negotiation`,
`: Encoding[%d] before update: max_bitrate_bps=%d, min_bitrate_bps=%d`,
`] after update: …`, ` failed: SetParameters error - <err>`,
` SUCCESS: Video bitrate configured to (%d ~ %d) kbps`.
Si la résolution est connue mais que le sender n'existe pas encore, le réglage est rejoué
après création de la SDP : `CreateSessionDescriptionObserver OnSuccess` →
`OnSuccess: Setting bitrate after SDP creation, resolution=%dx%d`
(`PCC/FUN_1804523a0`).

Le débit est donc **imposé côté PC par les paramètres d'encodage RTP reçus (target/REMB)**,
pas par un message applicatif. C'est ce qui pilote l'encodeur du téléphone.

### 4.5 Résolution réelle, rotation, pli

| Message | Sens | Corps exact | Source |
|---|---|---|---|
| `DISPLAY_RESOLUTION` | PC → tel | `{"COMMAND":"DISPLAY_RESOLUTION","width":w,"height":h,"rotation":r}` | `SM/NotifyDisplayResolution__180006980` (`STR 18149e9a0`, `STR 18149e9b3/9b9/9c0`) |
| `ROTATION` | tel → PC | `{"COMMAND":"ROTATION","rotation":0..3}` → `rot_deg = rotation*90` | `SM/FUN_180013df0` (`iVar18 = rotation * 0x5a`) |
| `SUB_MODE` | les 2 | `{"COMMAND":"SUB_MODE","subMode":<enum>,"force":<bool>}` | `SM/NotifySubModeChanged__180006320` (`STR 18149e848/859/861`) |
| `SOURCE_STATUS` | tel → PC | `{"COMMAND":"SOURCE_STATUS","fold":<bool>}` → `OnFoldChanged` si changé | `SM/FUN_180013df0` (`STR 1814a0194`, `Phone fold status, client_id: %d, new fold: %d, old fold: %d`) |
| `REMOTE_DISCONNECT` | les 2 | `{"COMMAND":"REMOTE_DISCONNECT","error":…}` dédupliqué par `client+0x9c` | `SM/FUN_180013df0` (`REMOTE_DISCONNECT skip, already notified, client_id: %d` → `OnErrorNotify`) |

Chemin de la résolution réelle :

```
libwebrtc OnVideoResolutionChanged (bus)      NB/FUN_1802fbb30
  → SinkManager::HandleVideoResolutionChanged(bus_id, w, h, rotation)   SM/HandleVideoResolutionChanged__180007a20
        client->w(+0x68)=w ; client->h(+0x6c)=h ;
        listener->OnVideoResolutionChanged(client_id, w, h, rotation >= 0 ? rotation : client->rot)
```
Sur `ROTATION`, `ParseReceivedData` enchaîne : `OdmfEngine::OnSourceRotation(bus,1,rot)`
(`ENG/FUN_18024d630`) puis, si la résolution est déjà connue, un `OnVideoResolutionChanged`
immédiat (`OnVideoResolutionChanged from Source, rotation: %d`) ; la rotation est
mémorisée ×90 dans `client+0x70`, et un `DISPLAY_RESOLUTION` est émis quand la résolution
change réellement (`FlushPendingDisplayResolutionNotify`, `… not pending.`).

### 4.6 Les trois messages « analytics » — état de l'encodeur (hors signalisation)

Émis sur le **DataChannel `OdmfDataChannel`** (`(*(bus+0x40 vtable))(json)`, avec pour chacun
le log `… Sent via analytics DataChannel` / `… Sent PC hardware info via analytics DataChannel`),
**jamais** par la socket de signalisation.

**a) `PC_HARDWARE_INFO`** — `ENGX/FUN_18024f990` (déclenché par `OnDataChannelOpen`,
`ENG/FUN_180253530` : `PC analytics DataChannel OPEN, sending PC hardware info`) :

```json
{"COMMAND":"PC_HARDWARE_INFO",
 "data":{"pc_memory":"…","pc_graphics_card":"…","pc_cpu":"…",
         "pc_screen_max_refresh_rate":"…","mac_system_version":"…","mac_chip":"…",
         "pc_sdk_version":"…","windows_os_version":"…","windows_version_number":"…",
         "connection_type":"…","hardware_acceleration":<0|1>}}
```
Clés vérifiées une à une (`STR 1814afcf9…1814afd9b`), `hardware_acceleration` =
`*(u8*)(engine+0x56)`, `connection_type` = chaîne `engine+0x60` (renseignée par
`SetPcCastNetworkType`, log `SetPcCastNetworkType: analytics connection_type= %s`,
`ENG/FUN_180252760`).

**b) `EXTENDED_VIDEO_CONFIG`** — `ENGX/FUN_180250320`, déclenché par la résolution de
capture (`ENG/FUN_180253c40`, `OnVideoCaptureResolutionReadyForAnalytics: … dc_open=%d,
already_sent=%d`, `… cached, wait for analytics DataChannel open`) :

```json
{"COMMAND":"EXTENDED_VIDEO_CONFIG",
 "data":{"video_width":w,"video_height":h,"video_framerate":fps,"video_codec":"<codec>"}}
```
Clés `STR 1814aff60/6c/79/89`; le log de succès expose aussi `codec_source` (`local_sdp` ou
`params_enum`) et `hardware_encoder_enabled` (`STR 1814b003b/61`).

**c) `VIDEO_BITRATE_ANALYTICS`** — `ENGX/FUN_1802508d0`, déclenché par
`OnVideoEncoderBitrateReadyForAnalytics(min,max)` (`ENG/FUN_180253e90`) :

```json
{"COMMAND":"VIDEO_BITRATE_ANALYTICS","data":{"min_video_bitrate":m,"max_video_bitrate":M}}
```
entiers **kbps** (`ENG+0x58`/`ENG+0x5c`), log `SendVideoBitrateAnalyticsInternal: sent,
min_kbps=%d, max_kbps=%d`. Si `max <= 0` → `… no encoder bitrate in params` (rien envoyé).

Ces trois messages **informent** le téléphone ; ils ne changent pas l'encodage. Ils sont
néanmoins indispensables au comportement observé (le téléphone adapte son mode
d'encodage/qualité d'après `PC_HARDWARE_INFO.hardware_acceleration` et
`EXTENDED_VIDEO_CONFIG.video_codec`).

### 4.7 Accélération matérielle et plafond de fps

**Activation** — `SinkManager::EnableHardwareAcceleration(enable, is_encoder)` (export #10) →
`SM/EnableHardwareAcceleration__180003dd0` (abort si `operation_thread` null) →
`SM/FUN_1800103a0` :

```c
uVar3 = (enable == 1) ? *(u8*)(this + (is_encoder ^ 0x139)) : 0;
/* 0x139 = support_h265_hardware_decoder, 0x138 = son homologue encodeur */
this->hw_accel_flags(+0x120) = uVar3;
OdmfEngine::EnableHardwareAcceleration(engine, uVar3);   /* ENG/FUN_18024b170 */
log "EnableHardwareAcceleration set enable: %d, enable_hardware: %d, is_encoder: %d";
```
`SinkManager::IsHardwareAccelerationSupported()` (export #29) retourne **exactement**
`this[0x139]` (`support_h265_hardware_decoder`) — log
`IsHardwareAccelerationSupported support_h265_hardware_decoder: %d`.

La valeur `0x139` est calculée par la sonde matérielle :
`hardware_capability_helper.cc` — `FUN_1802614a0` (log `is_h265_supported: %d`) appelle
`FUN_180352a20(clé)` = interrogation du **décodeur HEVC matériel** du système.
`FUN_180261560` sonde, dans l'ordre, les encodeurs FFmpeg **`hevc_nvenc`, `hevc_amf`,
`hevc_qsv`** (chaînes `STR 1814b17a0/а8/b0` = pointeurs vers `hevc_nvenc\0hevc_amf\0hevc_qsv`)
en tentant d'ouvrir un encodeur **1920×1080** (`0x780`,`0x438`), retourne 1 au premier succès.

**Plafond de fps** — `SinkManager::GetMaxCastFrameRate(bool hw_accel, char const* model_name)`
(export #15) → `hardware_capability_helper.cc` `FUN_180261790` (log d'entrée
`GetMaxCastFrameRate, hardware_acceleration: %d, model_name: %s`). **Le retour n'est pas un
fps mais un code de palier à deux composantes**, décodé par l'appelant :

```c
/* FUN_180261790 : calcul */
iVar3 = FUN_180261a70();                     /* "The opposite device max supports: %d" (60|90|120) */
if (!(hw_accel && iVar3 != 60)) { return (iVar3 != 60) + 3; }   /* 3 ou 4 */
/* sinon : capacité du décodeur HEVC matériel à 3120x1440 */
local_3c = 60;
if (decoder_query_inited && hevc_decoder_present)
    if (FUN_180353500(clé, 0xc30 /*3120*/, 0x5a0 /*1440*/, &local_3c) == 0)
        log "hardware decoder maxSupportedFrameRate: %d";
    else { log "hardware decoder GetH265MaxFrameRate failed, max supported frame rate default to 60"; local_3c = 60; }
else log "Hardware decoder query not available or H265 not supported, using default frame rate: 60";
uVar5 = screen_max_refresh();                /* "The screen max refresh rates: %d" */
if ((int)uVar5 < 0) { cVar1 = 4; log "Failed to get screen refresh rate, default to 60"; }
else { cVar1 = 4;
       if (local_3c > 89 && uVar5 > 89) {
           if (iVar3 == 90)  cVar1 = 1;
           else if (iVar3 == 120) cVar1 = (local_3c < 120 || uVar5 < 120) * 2; } }
log "GetMaxCastFrameRate, return %d";
```

Décodage du code, **prouvé par l'appelant** `PCX/FUN_1400c5470` :

```c
iVar13 = SinkManager::GetMaxCastFrameRate(pSink, bVar11 /*hw*/, model_name);
uVar14 = 120; uVar25 = 120;                       /* (limite matérielle, limite source) */
if (iVar13 != 0) {
    if      (iVar13 == 1) { uVar14 = 90;  bVar11 = false; }
    else if (iVar13 == 2) { uVar25 = 90;  }
    else if (iVar13 == 3) { uVar14 = 60;  bVar11 = false; }
    else if (iVar13 == 4) { uVar25 = 60;  }
}
maxFps = min(uVar14, uVar25);
if (maxFps < requestedFps) { toast "… exceeds max frameRate, use max frameRate: {}" ;
                             settingsFps = uVar25; }
```

| code | signification | `maxFps` effectif |
|---|---|---|
| 0 | matériel ≥ 120 **et** écran ≥ 120 **et** téléphone 120 | 120 |
| 1 | téléphone 90, matériel × écran > 89 | 90 |
| 2 | téléphone 120 mais matériel **ou** écran < 120 | 90 |
| 3 | pas d'accélération HW et téléphone 60 | 60 |
| 4 | défaut : pas d'accélération HW (téléphone ≠ 60), écran inconnu, ou décodeur HEVC absent | 60 |

Le `fps` transmis à `StartClient` est donc **déjà plafonné par l'UI** via ce mécanisme
(`PCX/FUN_1400c5470`) — c'est lui qui finit dans `SET_PARAMETER`/`RECONFIG`.

### 4.8 Ordre d'envoi constaté (chronogramme)

```
 t0  UI: EnableHardwareAcceleration(enable = f(settings), is_encoder=false)      SM/FUN_1800103a0
 t1  UI: GetMaxCastFrameRate(hw_enabled, model_name) -> fps plafonné            PCX/FUN_1400c5470
 t2  UI: CreateSinkClient(cast_mode, single_audio) -> client_id                 SM/CreateSinkClient
 t3  UI: StartClient(cid, ip, port, w, h, fps)
 t3a    [1 fois] OdmfEngine::StartSignalingServer(ip, port)                     ENGX/FUN_180247440
 t3b    OdmfEngine::ConnectLocalSignalingServer(bus_video, port)                ENG/FUN_180248250
 t3c    cache {w,h,fps} ; si w>0 && h>0 -> SetVideoResolutionAndBitrate(w,h)    PCC/FUN_18044fd50
 t3d    [cast_mode != 3] SendExpectedMediaParams(cid)  = SET_PARAMETER          SM/SendExpectedMediaParams
 t3e    [audio] ConnectLocalSignalingServer(bus_audio, port)
 t4  téléphone: 2 × TCP -> OdmfAuthRequest / OdmfAuthResponse / ECDH / PairSuccess
 t5  SDP: send{type:offer|answer,sdp} puis send{type:candidate,…} (après PairSuccess)
 t6  ICE -> média ; DataChannel OPEN
 t6a    PC_HARDWARE_INFO                                                        ENGX/FUN_18024f990
 t6b    EXTENDED_VIDEO_CONFIG (dès que la résolution de capture est connue)     ENGX/FUN_180250320
 t6c    VIDEO_BITRATE_ANALYTICS (dès que l'encodeur annonce sa plage)           ENGX/FUN_1802508d0
 t7  {"COMMAND":"interaction"} -> SET_PARAMETER (re-synchro)                    SM/FUN_180013df0
 t8  UI SetParameters(w,h,fps) -> RECONFIG -> RECONFIG_ACK -> ReportSetParamsResult
 t9  ROTATION / SOURCE_STATUS / SUB_MODE / DISPLAY_RESOLUTION au fil de l'eau
```

### 4.9 Les 5 paramètres qui déterminent la qualité perçue

1. **La plage de débit imposée par `SetVideoResolutionAndBitrate`** (`PCC/FUN_18044fd50`) :
   `min/max_bitrate_bps` des `encodings` du sender vidéo = **500 000 / 2 000 000 bps** si
   `w*h ≤ 921 600`, **10 000 000 / 10 000 000 bps** pour 1080p et 2K, **3 000 000 /
   10 000 000 bps** au-delà de 4K. C'est le levier dominant : il fixe la cible de l'encodeur
   du téléphone.
2. **`SET_PARAMETER {width,height,fps}`** (`SM/SendExpectedMediaParams`, valeurs = cache
   client `+0x50/+0x54/+0x58`) : cadre exact dans lequel le téléphone encode, et **fps
   plafonné à 60/90/120** par `GetMaxCastFrameRate`.
3. **`RECONFIG {width,height,fps}`** + `RECONFIG_ACK` (`SM/FUN_180010600`) : toute renégociation
   en cours de session (changement de qualité utilisateur, rotation, pli) ; le cache est
   écrit **avant** l'envoi, donc un échec d'ACK laisse le PC et le téléphone désynchronisés.
4. **`hardware_acceleration` / `support_h265_hardware_decoder`** (`0x139`, exports #10/#29),
   qui (a) choisit le décodeur HEVC matériel (D3D11) vs FFmpeg, (b) conditionne le palier
   `GetMaxCastFrameRate` (90/120 fps inaccessibles sans), et (c) est publié dans
   `PC_HARDWARE_INFO.data.hardware_acceleration` — donc **le téléphone adapte son
   encodage** à cette valeur.
5. **`EXTENDED_VIDEO_CONFIG` + `VIDEO_BITRATE_ANALYTICS`** (DataChannel, §4.6) : la seule
   remontée de l'état réel (`video_width/height/framerate/codec`, `min/max_video_bitrate`
   kbps). Sans eux, le téléphone encode « à l'aveugle » ; ce sont eux qui synchronisent
   qualité demandée et qualité produite.

---

## 5. Réception et décodage

### 5.1 Chaîne

```
UDP/ICE → pc/rtp_transport.cc → (S)RTP dépaquetisation
      video_rtp_depacketizer_{h264,h265,vp8,vp9,av1,generic}.cc
   → modules/video_coding/packet_buffer.cc (+ frame_buffer2, nack_requester, rtp_video_stream_receiver2)
   → modules/video_coding/decoder_database.cc  → décodeur choisi par payload type
   → modules/video_coding/codecs/{h264,h265,vp8,vp9,av1}/*_decoder_impl.cc
   → VideoFrame (NV12 / texture D3D11)
   → WinVideoRendererSink (pc/win/win_video_renderer_sink.cc)  → WinVideoRender*
```
Toute cette pile est **dans `odmf.dll`**, liée statiquement :
`MOD/media/engine/webrtc_video_engine.cc` (57 f.), `MOD/video/video_receive_stream2.cc` (13),
`MOD/video/rtp_video_stream_receiver2.cc` (12), `MOD/modules/video_coding/*`.
Il n'y a **pas** de processus de décodage séparé, **pas** de libwebrtc externe.

### 5.2 Décodeurs

| Codec | Implémentation | Accélération |
|---|---|---|
| H.264 | `h264_decoder_impl.cc` (6 f.) + `h264_sps_pps_tracker` + `common_video/h264/*` | D3D11 (`Using D3D11 hardware acceleration for H264`, `STR 18159d0f5`) |
| H.265 | `h265_decoder_impl.cc` (7 f.) + `h265_vps_sps_pps_tracker` + `common_video/h265/*` | D3D11 puis repli FFmpeg (`Using D3D11 hardware acceleration for HEVC` `STR 18159c123`, `No suitable pixel format found for HEVC D3D11 decoding` `STR 18159c14e`, `FFmpeg HEVC` `STR 18159c1d9`) |
| VP8/VP9/AV1 | `libvpx_vp8_decoder`, `libvpx_vp9_decoder`, `dav1d_decoder` | logiciel |

Format de sortie : `api/video/nv12_buffer.cc`, `api/video/d3d11_buffer.h`,
`api/video/i420_buffer.cc` → le renderer OPPO consomme **NV12** ou une **texture D3D11**
partagée (`pc/win/win_i420_render_d3d11.cc`, `win_rgb_render_d3d11.cc`,
`ConvertToNV12VideoFrame` `ENG/FUN_18024bd10`, `EnsureStagingTexture: CreateTexture2D
failed/created` `ENG/FUN_18024f0c0`).

### 5.3 Rendu

Le PC rend lui-même, dans sa propre fenêtre D3D11, ou délègue au renderer fourni par l'UI :
`SinkManager::AddRemoteVideoRenderer(client_id, void* hwnd)` (export #3,
`SM/AddRemoteVideoRenderer__180004c30`) → `OdmfEngine::AddRemoteVideoRenderer`
→ `NearTransportBus::AddRemoteVideoRenderer` → `PeerConnectionClient::AddRemoteVideoRenderer`
(`PCC/FUN_180450780`, log `, win_video_renderer_sink create failed`).
Modules : `win_video_renderer_sink.cc` (7 f.), `win_video_render.cc` (8),
`win_video_render_d3d11.cc` (24), `win_video_render_gdi.cc` (7),
`win_video_render_window.cc` (4), `win_video_render_statistics.cc` (3).

Événements de rendu remontés (`VideoSinkEvents`, `PCC/`):
`OnVideoResolutionChanged(w,h)` (`FUN_180454510`), `OnFirstFramePrepared` (`FUN_1804545f0`),
`OnFirstKeyFrameReceived` (`FUN_180454690`), `OnLastKeyFrameReceived` (`FUN_180454750`),
`TriggerLastKeyFrameCallback` (`FUN_180454810`) → `SinkManager::HandleFirstKeyFrameReceived` /
`HandleLastKeyFrameReceived` / `HandleFirstFramePrepared` (exports #22/#26/#21).

### 5.4 Statistiques

| Donnée | Source |
|---|---|
| fps courant/min/max, nb de frames, intervalle moyen | `SinkManager::UpdateAndLogFrameRate` — `SM/UpdateAndLogFrameRate__180004430`, format `[%s FPS Stats] Current: %.2f fps, Min: %.2f fps, Max: %.2f fps, Frames: %lld, Avg Interval: %.1f ms, Expected: %d fps` (`STR 18149f0c5`) |
| `avg_render_fps`, `avg_end_to_end_delay_sum_ms`, `video codec`, `video resolution` | `SinkManager::GetSinkBigDataInfo(client_id)` (export #16) → `SM/FUN_18000e380` |
| CPU / mémoire du PC | `GetSinkCpuAndMemoryInfo()` (export #17), `GetSinkCpuUsage`/`GetSinkMemUsage` via `GetSystemTimes` (`ENG/FUN_18024b4f0`, `ENG/FUN_18024b9d0`, module `utils/pc_system_load_sampler.cc`) |
| stats WebRTC (RTT, pertes, jitter, `decoded_fps`, `framesDropped`) | `MOD/cross_platform/os_common/sdk_odmf/stats/rtc_stats_collector.cc` (24 f.), `MOD/pc/rtc_stats_collector.cc`, `video/receive_statistics_proxy.cc`, `video/video_quality_observer2.cc` ; `PeerConnectionClient::OnMediaStats` (`PCC/FUN_1804548b0`) et `OnPoorNetwork` (`PCC/FUN_180454940`) |
| fps de capture (sens inverse) | `NB/FUN_1802fccb0` — `[Capture FPS Stats] current_fps: %f, avg_intvl: …, min_intvl: …, max_intvl: …, frame_count: …` |

Erreurs de décodage : `HandleH265DecoderError(code, reason)` (export #24) ←
`H265DecoderListener` enregistré à la création du client
(`SinkManager` log `H265DecoderListener registered for client_id: %d`, `STR 18149f540`) ;
`OdmfEngine::SetH265DecoderListener` (`ENG/FUN_180248720`) ;
`H265Decoder::OnErrorNotify: id=` (`STR 181569790`).

---

## 6. Contrat PC ↔ `phoneCast.exe`

### 6.1 Les 58 exports de `odmf.dll` (table d'export à RVA `0x16e1168`)

Vérifié par lecture de la table d'export (58 entrées nommées). Noms démanglés :

```
 1 ??0SinkManager@@AEAA@XZ                                   SinkManager::SinkManager()
 2 ??1SinkManager@@QEAA@XZ                                   SinkManager::~SinkManager()
 3 AddRemoteVideoRenderer(int, void*)
 4 AppendCurrentTimeToReverseMessage(std::vector<u8>&, bool)
 5 odmf::remote_control::CreateEventInjector()
 6 odmf::remote_control::CreateScreenInfoProvider()
 7 CreateSinkClient(CastMode, bool)                          -> int client_id
 8 Destroy()
 9 DestroyEngineOnOperationThread()
10 EnableHardwareAcceleration(bool, bool)
11 FlushPendingDisplayResolutionNotify(int)
12 GetAuthInfo(bool)                                         -> char const*
13 GetClientIdFromMap(std::string const&)
14 GetExtendedSubMode(int)                                   -> ExtendedSubMode
15 GetMaxCastFrameRate(bool, char const*)                     -> int (palier §4.7)
16 GetSinkBigDataInfo(int)                                   -> SinkBigDataInfo
17 GetSinkCpuAndMemoryInfo()                                 -> SinkCpuAndMemoryInfo
18 HandleClientDisconnected(char const*, bool, bool)
19 HandleConnectionChanges(std::string const&, int)
20 HandleExtendedSubModeChanged(std::string const&, bool)
21 HandleFirstFramePrepared(std::string const&)
22 HandleFirstKeyFrameReceived(std::string const&, u8 const*, int, int)
23 HandleFirstVideoFrameSent(std::string const&)
24 HandleH265DecoderError(int, int, char const*)
25 HandleInternalError(std::string const&, std::string const&, std::string const&)
26 HandleLastKeyFrameReceived(std::string const&, u8 const*, int, int)
27 HandleVideoResolutionChanged(std::string const&, int, int, int)
28 InstallBlackHoleEnvironment()
29 IsHardwareAccelerationSupported()                          -> bool
30 NotifyDisplayResolution(std::string const&, int, int, int)
31 NotifySubModeChanged(std::string const&, ExtendedSubMode, bool)
32 ParseReceivedData(std::string const&, std::string const&)
33 PushVideoFrame(int, void*, long long, int, int, unsigned long long)
34 ReStartMirror(int, int, int)
35 RegisterSinkClientListener(SinkClientListener*)
36 ReportSetParamsResult(int, bool)
37 SendExpectedMediaParams(int, bool)
38 SendReverseControlMessage(int, u8*, unsigned long long)
39 SetEnableDumpVideo()
40 SetExtendedDisplayResolution(int, int, int, int)
41 SetParameters(int, int, int, int)
42 SetPcCastNetworkType(int, NetworkType, char const*)
43 SetPreferredAdapterLuid(int, DxgiAdapterLuid)
44 SetRemoteControlDisplayName(int, std::string const&, int)
45 StartClient(int, char const*, int, int, int, int)
46 StartClient(int, char const*, int, int, int, int, ExtendedSubMode, float)
47 StartRecorder(int, char const*)
48 StopAllClientsOnOperationThread()
49 StopClient(int)
50 StopClientOnOperationThread(int)
51 StopMirror(int, bool)
52 StopRecorder(int)
53 SwitchAudioMode(int, ExtendedAudioMode)
54 SwitchExtendedSubMode(int, ExtendedSubMode, int, int)
55 UpdateAndLogFrameRate(FrameRateStats&, std::string const&, int)
56 SinkManager::getInstance() -> SinkManager&
57 SinkManager::kDestroyEngineWaitMs  (int)
58 SinkManager::kDestroyOperationWaitMs (int)
```

**`phoneCast.exe` n'en importe que 18** (`bin/phonecast/functions.tsv`, entrées
`ODMF.DLL::…`) : `getInstance`, `StopClient`, `GetAuthInfo`, `CreateSinkClient`,
`SetPcCastNetworkType`, `StartClient`, `SetParameters`, `AddRemoteVideoRenderer`,
`StartRecorder`, `StopRecorder`, `Destroy`, `RegisterSinkClientListener`,
`GetSinkBigDataInfo`, `EnableHardwareAcceleration`, `GetMaxCastFrameRate`,
`GetSinkCpuAndMemoryInfo`, `SendReverseControlMessage`, `IsHardwareAccelerationSupported`.
Les 40 autres sont l'ABI publique du SDK (autres binaires/versions) : une
réimplémentation Linux n'a besoin que de ces 18 + les notifications (§6.2).

Extrait pertinent pour un portage : `SinkManager::pushVideoFrame` (export #33,
`PushVideoFrame(client_id, texture_handle, timestamp, w, h, frame_index)`) et
`InstallBlackHoleEnvironment` (#28) sont le chemin **inverse** (PC → téléphone, mode
Extended Display / écran noir), pas le miroir.

### 6.2 Callbacks (le PC → l'UI)

`SinkClientListener` : `SinkManager::RegisterSinkClientListener(listener)` (#35,
`SM/RegisterSinkClientListener__180003ba0`, log ` RegisterSinkClientListener (listener to
nullptr)`). Le pointeur est stocké dans `SinkManager[0]`. Appels constatés :

| callback | signature inférée | Preuve |
|---|---|---|
| `OnStateChanged` | `(int client_id, int state)` | `SM/HandleConnectionChanges__180007790` / `SM/FUN_180014da0` : `(*(code*)*(longlong*)this)(client_id, state)`, log `OnStateChanged done, bus_id: %s, client_id: %d, state: %d` |
| `OnVideoResolutionChanged` | `(int client_id, int w, int h, int rotation)` | `SM/HandleVideoResolutionChanged__180007a20` : `(*(code*)*(longlong*)this)(client_id, w, h, rotation)` |
| `OnErrorNotify` | `(int client_id, std::string const& error)` | `SM/FUN_180013df0` (`OnErrorNotify, client_id: %d`) |
| `OnSetParamsResult` | `(int client_id, bool ok)` | `SM/FUN_180013df0` (`OnSetParamsResult, client_id: %d, result: true`) |

Liste non exhaustive : le binaire ne contient pas la vtable de l'interface (elle est dans
`phoneCast.exe`) ; les 4 signatures ci-dessus sont celles réellement invoquées.

### 6.3 Messages `ability-sync` (`msg_cmd` / `msg_body`)

Enveloppe : `msg_cmd` = nom du message, `msg_body` = **JSON en chaîne** (même double
encodage que `msg` côté odmf), `client_id` par fenêtre (`NOTES §6.1`). Liste complète
acceptée par le PC (verbatim `PCX` = `phonecast_exports/FUN_1400f56f0`,
`CastMessageManager` 84 326 o) :

```
screenlock_show_cover_state   security_cover_state
cast_scene_quality            quality_tier_change
pc_audio_output               phone_audio_output        pc_vdc_audio_event
phone_screen_resolution       phone_supportodmf_screenresolution
phone_support_odmf            phone_is_fold_device      fold_mode_change
close_all_window              stop_mirage_cast          continue_conflict_cast
has_conflict                  app_in_white_list         not_in_whitelist
onMirageNotInWhiteList        confirm_component         component_name
component                     notify_key                resolution
event                         client_id                 msg_cmd / msg_body
deviceInfo                    screen_record_authorize    navigationbar_state
show_trust_agent_dialog       voice_video_call          voice_video_status
cast_callback                 notify_ocast_ear_phone_connect
dragFileMaskVisiable          notify_ocast_ear_phone_disconnect
```

Côté qualité, l'UI traduit ces messages en `image_quality` / `cast_scene_quality`
(`[CastMessageManager::sendImageQuality] quality:{}, imageQuality:{}`,
`ChangeQualityProcessor Missing 'image_quality' in JSON`, `NOTES §6.3`) qui alimentent
ensuite `SetParameters`/`RECONFIG` côté `odmf`. **`image_quality` et `cast_scene_quality`
n'existent pas dans `odmf.dll`** (aucune occurrence des chaînes) : ce sont des concepts
de la couche UI/app, décrits dans `docs/CAST.md` du dépôt de reverse.

---

## 7. À implémenter sous Linux : équivalent proposé et risque

| # | Élément officiel | Équivalent Linux proposé | Risque |
|---|---|---|---|
| 1 | Serveur TCP d'appairage (2 sockets/session, préfixe 16 bits BE) | `asio`/`tokio` : 1 listener, table `{is_audio, is_initiator, bus_id}`, appairage dès 2 sockets authed | **Faible** — protocole simple, entièrement spécifié (`NOTES §5.1`, §5.8) |
| 2 | Auth ECDH P-256 + base64 + AES-256-GCM | OpenSSL (`EVP_PKEY_derive`, `EVP_aes_256_gcm`) ou `ring`/`openssl` | **Moyen** : clé de message (`odmf_key`) non dérivée dans le décompilé → §8.3 |
| 3 | Chiffrement des trames `0x01 …` | idem, layout §2.4 | Faible |
| 4 | Transport média WebRTC (offer/answer, ICE, DTLS, RTP, FEC, CC) | **aiortc** (Python) ou **libwebrtc** (C++) ou **GStreamer webrtcbin** | **ÉLEVÉ** : il faut (a) `a=recvonly` + DataChannel, (b) **H.265** que ni aiortc ni webrtcbin standard ne gèrent en réception → patch ou décodeur externe, (c) RS-FEC/FlexFEC-03, (d) field trial `ODMF-Srtp/Disabled` si le téléphone s'y attend |
| 5 | Décodage H.264/H.265 matériel | VA-API (`vaapi{h264,h265}dec`) ou NVDEC ; sortie `VASurface`/DMABuf → EGL | Moyen : support H.265 VA-API dépend du GPU ; repli logiciel = CPU élevé en 1440p |
| 6 | Rendu fenêtré D3D11 | GTK4/Qt6 + `GtkGLArea`/`QOpenGLWidget`, ou `wayland` + `wlroots`/`gstreamer glimagesink` | Faible |
| 7 | `SET_PARAMETER` / `RECONFIG` / ACK / `interaction` | JSON (serde/quick-xml) sur le DataChannel | Faible, mais **l'ordre est impératif** (§4.8) |
| 8 | Paliers de débit `SetVideoResolutionAndBitrate` | idem calcul, appliqué aux `encodings` du `RTCRtpReceiver`/sender du PC | **Moyen** : aiortc n'expose pas `min/max_bitrate_bps` par encoding → il faut émettre le REMB/TWCC cible soi-même |
| 9 | `GetMaxCastFrameRate` (paliers 0..4) | table statique + sonde `vainfo`/`nvidia-smi` pour HEVC + `xrandr`/`wlr-randr` pour le refresh écran | Faible si l'on accepte de renvoyer 3/4 (60 fps) par défaut |
| 10 | `PC_HARDWARE_INFO` / `EXTENDED_VIDEO_CONFIG` / `VIDEO_BITRATE_ANALYTICS` | lecture `/proc/cpuinfo`, `/proc/meminfo`, `glxinfo`, `uname`, puis JSON sur le DataChannel | Faible ; **contenu exact des champs texte non prouvé** (§8.7) |
| 11 | `image_quality` / `cast_scene_quality` | hors périmètre `odmf` : à porter dans l'UI | Moyen (couche app non analysée) |
| 12 | Time-sync (socket séparée) | `time_sync_helper` : serveur TCP + `TimeSyncResult{offset,rtt}` | Faible, mais **format du message aller `{"TimeSyncServer":…}` non prouvé** (§8.8) |
| 13 | DataChannel + `OdmfDataChannel` + framing RC (en-tête 8 o, n° de séquence BE, `LOST(n)`) | aiortc DataChannel (SCTP) ; réimplémenter l'en-tête | Moyen : le framing exact du RC binaire (mode étendu) est partiellement prouvé (§8.9) |
| 14 | Injection d'entrée / écran noir (mode étendu) | `uinput` + `evdev`, `wlr-screencopy`/`PipeWire` pour la capture | **ÉLEVÉ**, mais hors périmètre « miroir » |
| 15 | FEC Reed-Solomon + FlexFEC-03 | `libwebrtc` (seule implémentation réaliste) | Élevé si aiortc/GStreamer |

**Recommandation** : pour obtenir un miroir *qualité officielle*, la seule voie sans
régression est **libwebrtc (ou son fork) côté média**, avec le décodeur H.265 patché et le
même chemin de réglage débit ; aiortc est acceptable pour un POC mais ne donnera ni H.265,
ni RS-FEC, ni le contrôle fin de `min/max_bitrate_bps`.

---

## 8. Inconnues (à trancher par l'expérience)

1. **Port de signalisation par défaut.** `odmf.dll` n'en a aucun (§1.2) ; la constante est
   dans la couche O+ Connect/Electron (hors binaires analysés). → capture réseau
   (`ss -ltnp` pendant un cast) ou log `Server listening on port: %d`
   (`SIG/odmf_signaling_server.cc/FUN_1802f52b0`).
2. **Adresse utilisée par `ConnectLocalSignalingServer`** (constante globale
   `DAT_18172cf40`, contenu non résolu). → `ss -tnp` : doit être `127.0.0.1`/`::1`.
3. **Origine de `odmf_key`** (clé AES des trames, `AuthUtil+0x20`). Dérivation depuis l'ECDH,
   aléa de session, valeur de configuration ? → instrumentation (`bpftrace`/Frida sur
   `GetOdmfKey`) ou test : rejouer un `PairSuccess` avec plusieurs sessions.
4. **Contenu exact du SDP** (numéros de payload, `fmtp`, ordre des codecs, présence de H265
   dans l'`answer`). Non constant dans le binaire (attribution dynamique
   `call/payload_type_picker.cc`). → capture de la socket de signalisation (le SDP y circule
   en clair avant `PairSuccess`… puis chiffré) ou log `[RSFEC_LOG] SetLocalDescription:`.
5. **Contrôleur de congestion réellement actif** (Google CC vs SCReAM v2) et field trials
   par défaut. → logs `[SCK]`/`[RSFEC_LOG]` du PC officiel.
6. **Valeur par défaut de `ODMF-Srtp/Disabled`** (`client+0x17d`) : SRTP actif ou RTP en
   clair ? → capture : un paquet UDP de la paire ICE commence-t-il par `80 60` (RTP nu) ou
   par une charge illisible (SRTP) ?
7. **Contenu textuel exact des champs de `PC_HARDWARE_INFO`** (formats de `pc_memory`,
   `pc_cpu`, `pc_graphics_card`, `connection_type`…). Les **clés** sont prouvées, les
   **valeurs** viennent de `pc_hardware_info_collector.cc` (3 f., format non décompilé).
   → log `SendPCHardwareInfoInternal: …, memory=…, gpu=…, cpu=…`.
8. **Format du message `TimeSyncServer`** envoyé au téléphone (le retour `TimeSyncResult`
   est prouvé). → `NOTES §5.9` + capture.
9. **Framing binaire du remote control** sur le DataChannel : en-tête de 8 octets
   (2 × u32, second en big-endian, détection de trous → `LOST(n)`) prouvé dans
   `PCC/FUN_180453860` mais **offset 8 = `0x81`** constaté dans
   `SM/ParseReceivedData` alors que le JSON de commande commence par `{` : la coexistence
   des deux formats n'est pas tranchée.
10. **Sémantique des champs de `RTCConfiguration` forcés** (`+0x18=3`, `+0x1c/+0x20=1`,
    `+0x40=2`, `+0x44=1`, `+0x58=1`, `+0x74=1`, `+0xe8=1`) : la disposition de la structure
    `webrtc::PeerConnectionInterface::RTCConfiguration` de cette révision n'est pas
    reconstituée (impact probable : `sdp_semantics`, `bundle_policy`, `rtcp_mux_policy`,
    `continual_gathering_policy`).
11. **`GetMaxCastFrameRate` : table `model_name` → fps du téléphone** (`FUN_180261a70`,
    « The opposite device max supports: %d »). Le mapping n'est pas décompilé ; 60/90/120
    sont les trois valeurs observées dans le code appelant.
12. **Rôle offer/answer par bus** : `is_initiator` (bus+0x38) est fixé lors de la création
    du bus par le moteur, mais l'endroit exact (et donc lequel des deux bus offre) n'est pas
    isolé. → capture : qui envoie `{"type":"offer"}` en premier sur chaque socket.

---

## Annexe A — table des messages applicatifs

| Message | Sens | Transport | Corps | Source |
|---|---|---|---|---|
| `OdmfAuthRequest` | tel→PC | TCP | JSON | `NOTES §5.4` |
| `OdmfAuthResponse` | PC→tel | TCP | JSON (§2.3) | `SIG/…/FUN_1804471d0` |
| `PairSuccess` | serveur→2 sockets | TCP | `{cmd, remote_transportbus_id}` | `NOTES §5.4` |
| `send{type:offer\|answer,sdp}` | les 2 | TCP | JSON en chaîne | `ENGX/FUN_1804443a0` |
| `send{type:candidate,id,label,candidate}` | les 2 | TCP | JSON | `ENGX/FUN_180444b70` |
| `send{type:pc_codec,codec}` | PC→tel | TCP | sans `msg` | `SIG/…/FUN_180441dc0` |
| `ping` / `pong` | PC→tel / tel→PC | TCP | `{"cmd":"ping"}` | `SIG/…/FUN_180445b70`, timeout **20 000 ms** (`SIG/…/FUN_180447020`) |
| `customBroadcast{data:{msg}}` | les 2 | TCP | porte `REMOTE_DISCONNECT`, `ROTATION` | `NB/FUN_1802fa9d0` |
| `TimeSyncServer` / `TimeSyncResult` | PC→tel / tel→PC | TCP (port time-sync) | `{TimeSyncOffset, TimeSyncRtt}` au retour | `NOTES §5.9` |
| `interaction` | tel→PC | DataChannel | `{cmd/send?, "COMMAND":"interaction"}` | `SM/FUN_180013df0` |
| `SET_PARAMETER` | PC→tel | DataChannel/signaling | §4.2 | `SM/SendExpectedMediaParams__1800087d0` |
| `RECONFIG` / `RECONFIG_ACK` | PC→tel / tel→PC | idem | §4.3 | `SM/FUN_180010600` |
| `DISPLAY_RESOLUTION` | PC→tel | idem | §4.5 | `SM/NotifyDisplayResolution__180006980` |
| `ROTATION` | tel→PC | DataChannel + `customBroadcast` | §4.5 | `SM/FUN_180013df0`, `NB/FUN_1802fa9d0` |
| `SOURCE_STATUS` | tel→PC | DataChannel | §4.5 | `SM/FUN_180013df0` |
| `SUB_MODE` | les 2 | idem | §4.5 | `SM/NotifySubModeChanged__180006320` |
| `REMOTE_DISCONNECT` | les 2 | DataChannel + `customBroadcast` | §4.5 | `SM/FUN_180013df0` |
| `PC_HARDWARE_INFO` | PC→tel | DataChannel | §4.6a | `ENGX/FUN_18024f990` |
| `EXTENDED_VIDEO_CONFIG` | PC→tel | DataChannel | §4.6b | `ENGX/FUN_180250320` |
| `VIDEO_BITRATE_ANALYTICS` | PC→tel | DataChannel | §4.6c | `ENGX/FUN_1802508d0` |
| `START_RECORDER` | PC→tel | idem | *(vide)* | `SM/FUN_1800110e0` (`STR 18149fb75`) |

## Annexe B — carte des modules utiles (fonctions attribuées à OPPO)

Source : `bin/odmf/function_modules.tsv` (2 772 fonctions attribuées).

```
os_common/sdk_business/pc_cast/pccast/sink_manager.cc            73 f.
os_common/sdk_odmf/odmf_engine.cc                                90 f.
os_common/sdk_odmf/transportbus/near_transport_bus.cc            69 f.
os_common/sdk_odmf/pc/peer_connection_client.cc                  53 f.
os_common/sdk_odmf/signaling/odmf_signaling_client.cc            36 f.
os_common/sdk_odmf/signaling/odmf_socket_local.cc                16 f.
os_common/sdk_odmf/signaling/odmf_signaling_server.cc            13 f.
os_common/sdk_odmf/signaling/auth_util.cc                         9 f.
os_common/sdk_odmf/signaling/time_sync_helper.cc                  5 f.
os_common/sdk_odmf/signaling/odmf_socket.cc                       3 f.
os_common/sdk_odmf/stats/rtc_stats_collector.cc                  24 f.
os_common/sdk_odmf/pc/win/win_video_render_d3d11.cc              24 f.
os_common/sdk_odmf/pc/win/screen_capture/screen_capture.cc       23 f.
os_common/sdk_odmf/pc/win/win_video_render.cc                     8 f.
os_common/sdk_odmf/pc/win/win_video_render_gdi.cc                 7 f.
os_common/sdk_odmf/pc/win/win_video_renderer_sink.cc              7 f.
os_common/sdk_odmf/pc/win/win_i420_render_d3d11.cc                7 f.
os_common/sdk_odmf/utils/pc_hardware_info_collector.cc            3 f.
utils/global_config/global_configs.cc                             4 f.
```
`hardware_capability_helper.cc` (non attribué automatiquement, retrouvé par les chaînes) :
`FUN_180260d40`, `FUN_1802614a0`, `FUN_180261560`, `FUN_180261790`, `FUN_180261a70`,
`FUN_180261be0`.
