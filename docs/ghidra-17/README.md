# Reverse Ghidra — O+ Connect officiel 17.100.10 (fichiers & presse-papiers)

Note de travail (20/12, nuit). Objectif : comprendre avec Ghidra comment
l'officiel Windows transporte fichiers et presse-papiers avec un téléphone 17.x
(`OPSynergy` 17.20.11), pour débloquer ces deux fonctions du portage Linux.

## 1. Outil, cibles, artefacts

- **Ghidra 12.2 PUBLIC** installé dans `~/.local/share/ghidra/ghidra_12.2_PUBLIC`
  (Java 25 déjà présent ; `support/analyzeHeadless`).
- Paquet officiel déballé : `/home/user/oplus-connect-port/.cache/unpacked`
  (= `/home/user/oplus-wine`), **O+ Connect 17.100.10**
  (`resources/app.asar` : `"version":"17.100.10"`). Ce n'est pas la 16.0.33
  du paquet Linux installé, mais la plus proche disponible localement.
- Cible analysée : `resources/neon-bridge/index.node` — DLL PE x86-64, 8 027 160 o,
  module natif Electron compilé en **Rust** (chemins `framework\fileservice\...`,
  `framework\oshare\...`, `neon_bridge::*`). C'est ce module que
  `harness/shims/neon-bridge` remplace sous Linux.
- Auto-analyse Ghidra : 180 s (21 s sur l'analyseur de constantes), projet
  `/tmp/ghidra_proj` (`ocnode`). **24 fonctions décompilées** :
  - `fileservice::agent::agent_server` (6 fonctions),
  - `oshare_ffi::filetransfer_win` (14 fonctions),
  - `oshare::filetransfer_win::transfer` (3 fonctions),
  - dispatch napi des exports (1 fonction).
- Dumps et script conservés ici :
  - `neon-bridge-index.node.dump1.c` — fonctions agent_server / oshare / transfer
  - `neon-bridge-index.node.dump2.c` — dispatch napi (liste des exports)
  - `DumpStrs.java` — script Ghidra (recherche par chaîne + décompilation)
- Chaînes localisées dans `.rdata` (VMA = `0x1804a5000 + (off - 0x4a4400)`) :
  `create_agent` 0x1804a62ff, `WinChannelService` 0x1804a63c8,
  `app:oshare.win.agent` 0x1804a63d9, `Agent run` 0x1804a6530,
  `/get_remote_device` 0x1804a6688, `/unregister_agent` 0x1804a6b38,
  `message_json_str: ` 0x1804a6cc0, `send message resp post` 0x1804a6d19.

## 2. Chaîne fichiers de l'officiel 17.100.10 (prouvé)

1. **Renderer** (`official/src-recovered/.../crossFile/service/fetch.js`) :
   `ipcManager.emit(CHANNLE_CROSS_FILE_REQUEST, {api, header, body, sessionId,
   deviceId, traceId})`, puis attend `CHANNLE_CROSS_FILE_RESPONSE` filtré par
   `sessionId` + `deviceId`. APIs vues : `file.root`, `file.category.query`,
   `file.path.list`, `album.set`, `file.list.search`, `file.info.search`,
   `file.recently.list`, `app.permissions`, `file.monitor`, `video.request`,
   `init.capability.sync`.
2. **Main 17.100.10** (`official/asar/background.js`) : handler `oe` —
   force `body.deviceId` + `sessionId` puis `native.sendMsg(deviceId, json)` ;
   `registerAgentCallback(onConnect, onDisconnect, onMsg)` ; à `onConnect`,
   envoie `init.capability.sync {fileMgrVersion:2000}` puis
   `file.list.search` ; à `onMsg`, émet `CHANNLE_CROSS_FILE_RESPONSE`.
3. **neon-bridge natif** (décompilé Ghidra) :
   - exports napi dispatchés par `FUN_1800896ab` : `createAgent`, `connectAgent`,
     `sendMsg`, `registerAgentCallback`, `diconnectAgent`, `getAgentState`,
     `reSetAgent`, `searchRemoteFiles`, `fileSearch`, `oshareInitSocket`,
     `oshareConfig`, `oshareUpload`, `oshareDownload`, `oshareRegisterReceive`,
     `initclipboard`, `startClipboardListening`, `stopClipboardListening`,
     `setClipboardData`, etc.
   - `fileservice::agent::agent_server` (`framework/fileservice/src/agent/
     agent_server.rs`) : cycle de vie d'un agent via l'IPC dsp
     (`create_agent`, `connect_agent`, `Agent run`, `agent create resp`,
     `agent connect resp`, `/get_remote_device`, `/unregister_agent`,
     `message_json_str:`, `send message resp post`), callbacks
     `onAgentConnected/onAgentDisconnected/onAgentReceived/onAgentSend` ;
     identifiants `WinChannelService` + `app:oshare.win.agent`.
   - `oshare_ffi::filetransfer_win` : `oshare_queue_upload/download/cancel`,
     `oshare_register_receive`, `oshare_init_socket`, `oshare_config`,
     `oshare_get_thumbnail(_buffer)` ; utilise la réponse dsp
     `get_transfer_connect_info[OSHARE]` (`connect_type`, `host`, `port`,
     `local_ip`, `lan_ip`, `body_ip`) vers la pile `framework/oshare/src/
     filetransfer_win/transfer.rs` ; lance `Resources/childprocess/
     ChildProcess.exe`.
4. **dsp 17.100.10 = `daemon/devicespace.exe`** (Rust 22,5 Mo) : expose
   `agent_service` (`create_agent`, `connect_agent`, `send_data`,
   `unregister_agent`, `agent_callback`, `data_received_cb`,
   `agent_connected_cb`, `agent_data_sent_cb`) + `connectivity` databus
   (`register_app`, publish/subscribe topics) + ICE/UKEY2/oNet.
5. **OAF/ICDF Windows** = `daemon/pantaConnSDKDll.dll` +
   `daemon/pantaChannelService.exe` : profils OAF `app:fileservice`,
   `app:clipboardservice`, `app:inputservice`, `app:infoservice`,
   `app:unite.oplus.onet` ; `OAF2ICDF` (`_fileTransferRequested/Progress/
   Complete`, `_streamSetupRequested/Accepted`), `acceptOAFPair`,
   `MultiChannel Nego` (query/reply + port négocié), service gRPC canal 104.

**Conclusion** : en 17.100.10, fichiers et presse-papiers ne passent plus par
l'ancien databus (`clipboard_data`, `file_transfer` JSON seul) mais par la
couche **OAF/AccessoryFramework** (agents/services, canal 104) et/ou le
transfert natif `oshare`. Le databus et le canal B restent utilisés pour
cast/KMS contrôles.

## 3. Côté téléphone 17.x (sources décompilées locales)

Sources : `~/Documents/local/phone_side/OPSynergy` (APK 17.20.11, jadx dans
`/tmp/opsyn_jadx`) et `~/Documents/local/phone_side/heytap/af_src`
(AccessoryFramework 17.101.13, `libcpkit.so`).

- OAF = `com.heytap.accessory` (`BaseJobAgent`, `BaseSocket`, `AccessoryManager`,
  `ServiceProfile`, `ServiceChannel`). Les profils définissent leurs propres
  canaux : ex. `ServiceProfile` par défaut -> `ServiceChannel(104,0,4,1)`,
  `app:unite.oplus.onet` -> canal 104, `app:oshare.nfc.agent`,
  `system:filetransfer`, `system:streamtransfer`.
- ICDF : `io.grpc.oaf.ServiceJobProvider/Consumer`, `com.oplus.ocs.icdf`,
  `com.oplus.linker.synergy.wisetransfer.fileservice.icdf` (services
  `FileService`, `ClipboardFileService`, canal 104 — voir
  `icdf_proto.md`).
- **Capex** (Capability Exchange) : échange des profils de services,
  implémenté en Java dans `com/oplus/pantaconnect/datatrans/service/f.java`
  (CapexSession) et `security/d.java` (sérialiseur), transporté dans **EPI
  type 0, tag `0x08`** — la connexion PTC que notre `dsp-service` maîtrise déjà.

## 4. Format Capex décodé (confirmé par les logs réels)

Trame EPI type 0 : `body[0] == 0x08` (tag Capex), puis message Capex :
`[msgType u8][queryType u8]` ; si `queryType ∈ {2,3}` (types « avec checksum »,
`po.c.D`) : `[checksum u32 BE][mNoOfRecords u8 &amp; 0x3F]` ; sinon
`[mNoOfRecords …]`. Types : 1 QUERY, 2 RESPONSE, 3 INCREMENTAL_UPDATE, 4 CONFIRM.

Relevés réels (`~/.local/state/oconnect/logs/dsp-service.log`) :

```
[phone] CAPEX msgType=1 queryType=3 head=0801030000000000           (8 o)
        -> 08 | 01 03 00000000 00          query globale, 0 record
[phone] CAPEX msgType=1 queryType=3 head=0801030000000001636f6d2e6f706c75
        -> 08 | 01 03 00000000 01 "com.oplu…"   query du paquet com.oplus.*
[PC]    CAPEX-RESPONSE (0 service) 080203000000000000              (0 profil)
[phone] CAPEX msgType=4 head=080425d300 / 0804b4aa00 / 08046fb200   CONFIRM
```

- **Query** : `mNoOfRecords` puis chaînes terminées par `;` (nom de paquet
  requis ; vide = tous).
- **Response** : `mNoOfRecords u16 BE`, puis par record : `k()` (paquet/app),
  `k()` (nom convivial), `u16BE nAgents` ; par agent : `u16BE agentId`, puis
  soit un `profileId` fixe (17 o. si l'octet courant vaut `=` 0x3D), soit
  `profileName ';'`, `u16BE profileVersion`, `u8 role` (0 provider, 1 consumer),
  `u16BE connTimeOut`.
- **Incremental update** : `u8 updateType`, `appName ';'`, `friendlyName ';'`,
  `u16BE nAgents`, agents (même format).
- **Confirm** : payload court (`08 04 xx yy 00`).

**Conséquence** : notre `epi.py` répond `08 02 03 00 00 00 00 00 00` =
« 0 service ». Le téléphone ne voit donc aucun service OAF proposé par le PC
et n'ouvre aucune connexion d'agent → `sendMsg` (CrossFile JSON) et ICDF
(FileService/ClipboardFileService) sont inaccessibles, ce qui explique les
deux symptômes constatés (fichiers, presse-papiers tél→PC).

`epi.py` journalise désormais le corps Capex complet (`len=` +
`body=<hex 512 o. max>`) pour décoder les prochaines requêtes réelles.

## 5. Étapes suivantes (non faites)

1. Répondre au Capex avec les profils OAF que le PC doit exposer
   (`app:oshare.win.agent`, `app:fileservice`, `app:clipboardservice`, …) et
   gérer CONFIRM / incremental update.
2. Implémenter la connexion OAF (acceptation de pair, négociation multi-canal
   et ports, ouverture de canal) par-dessus EPI/TL existant — guidé par
   `f.java` (tél), `pantaChannelService.exe` (PC, à décompiler avec Ghidra) et
   `devicespace.exe` (`agent_service`).
3. ICDF gRPC (HTTP/2 + protobuf) canal 104 pour `FileService` /
   `ClipboardFileService` (`icdf_proto.md`), ou canal OAF agent
   `app:oshare.win.agent` pour le JSON CrossFile si plus simple.
4. Explorer le transfert `oshare` natif (`get_transfer_connect_info[OSHARE]`
   host/port) comme alternative TCP directe au flux ICDF.

### Fait (20/12, 21h25)

- `engine/epi.py` : `capex_decode()` (QUERY filtres `;`, RESPONSE/UPDATE
  groupes+agents), `capex_response()` (réponse conforme au parseur tél),
  journal complet du corps Capex (512 o.), décodage de la requête/réponse.
- Réponse Capex configurable par `DSP_CAPEX_PROFILES` (JSON : groupes
  `{app, friendly, agents:[{agent_id, profile_id, version, role, timeout}]}`),
  filtrée par les `profile_id` demandés ; vide = `080203000000000000`
  (0 service, comportement actuel).
- Capex-probe ciblé pour demander au tél ses propres profils :
  `~/.config/oconnect/env` -> `CAPEX_PROBE_BODY=0801030000000000,08010300000000016170703a66696c65736572766963653b`
  (2ᵉ requête : record `app:fileservice;`).
- Tests : selftest engine **300/300** (3 nouveaux : decode query filtrée,
  round-trip response 2 agents, response 0 service).

## 6. Deuxième passe — OAF côté PC et côté tél (Ghidra + AF Java)

### 6.1 `daemon/pantaChannelService.exe` (PC, 17.100.10) décompilé

Ghidra 12.2 : 31 fonctions décompilées (dump `pantaChannelService.dump.c`,
log `pantaChannelService.run.log`), ciblées par chaînes :

- `acceptOAFPair` (pairage OAF du pair) ;
- `MultiChannel Nego` : `multiChannelNegoSendQuery` construit une requête
  listant les types de canaux `filetransfer`, `default`, `streaming`,
  `control` ; la réponse (`multiChannelNegoDealReply`) porte
  `Type[%d],Status[%d], port:[%d]` → **ports TCP négociés** pour les canaux ;
- `Accepting service connection req (initiator:%d, acceptor:%d, profileId:%s)`
  (`acceptServiceConnection`, session/`setListener`) ;
- `new_service_desc`, `serviceRecordsList`, `app:fileservice` ;
- `EVT_CREATE_AGENT_REQ` / `EVT_CONNECT_AGENT_REQ` / `EVT_DISCONNECT_AGENT_REQ`
  (interface `agent_service` appelée par `devicespace.exe` via le SDK OAF,
  `platform/src/windows/oafsdk/oaf_enter_cli.rs`) ;
- `oafOpenShmMemPoolAndRegisterApp` (mémoire partagée locale PC).

`daemon/datatrans.dll` (Rust, symboles) = crate `connect-protocols/datatrans`
client du SDK OAF (`agent_service::AgentService` create/connect/disconnect_agent,
`databus_service`, `d2d_service`).

### 6.2 Profils OAF du téléphone (`res/m8.xml`, `res/U6.xml` d'OPSynergy)

Services déclarés (id:version → implémentations) :

| Profil | Providers / Consumers tél |
|---|---|
| `app:fileservice:1.0` | `…wisetransfer.fileservice.icdf.FileServiceProvider` / `…consumer.FileServiceConsumer` |
| `app:clipboardservice:1.0` | `…clipboard.icdf.ClipBoardServiceProvider` / `…consumer.ClipBoardServiceConsumer` |
| `app:clipboardfileservice:1.0` | `…ClipboardFileServiceProvider` / `…ClipboardFileServiceConsumer` |
| `app:inputservice:1.0` | `…inputservice.icdf.InputServiceProvider` |
| `app:unite.smart.unlock:1.0`, `app:iphone.communication.sharing:1.0`, `app:nfcunlock:1.0` | agents dédiés |
| `app:unite.com.oplus.heysynergy.systemstatus:1.0`, `app:oplus.pantaconnect.app_service:1.0` | — |
| agents trans | `com.oplus.linker.trans.agent.oaf.provider.OafProviderAgent` / `…consumer.OafConsumerAgent` |
| agents data | `com.oplus.interconnect.connection.channel.oafagent.{Provider,Consumer}DataAgent`, `com.oplus.deepconnect.datatrans.agent.{Provider,Consumer}DataAgent` |

`res/U6.xml` : `app:oplus.pantaconnect.app_service:1.0` (channel profiles
`com.oplus.interconnect.connection.channel.oafagent.*`).

### 6.3 Trames DBR / session OAF

- `datatrans/dbr/w.java` : plages `msgType` DBR = **0–40 système**
  (1/2/3 = handshake/Hello ; `dbr/msgevent/c` = `HelloMsgPayload`,
  `mPayLoadType=1`), **41–80 broadcast** (42 utilisé), **81–120 data**
  (81 = databus `dbs_msg_*`).
- `datatrans/datachannel/sessionoaf/d.java` : les messages de session OAF
  sont des **trames DBR** ; test `qm.a.t(26,26,buf) == 3` = Hello (byte 26 =
  msgType DBR), cache Hello en attendant l'état connecté, puis remise au
  listener (`ve.d`).
- Côté PC, `pantaChannelService.exe` accepte les connexions de service
  (profil + initiator/acceptor + canaux) et négocie les ports WFD/TCP.

## 7. Trames EPI type 0 et canal de service (observé en réel 21/12)

Le corps d'une trame EPI `msgType=0` commence par un tag :

| Tag corps | Protocole |
|---|---|
| `04` | Message AF par défaut : `04 <messageType> …` (`d0.E` / `rn.m.z`) |
| `08` | Capex (`capex_decode`/`capex_response`) |
| `10` | Négociation types de canaux/ports |
| `20` | Trame TL (`20 04 00 01 …` puis chiffrement HMAC/AES-GCM) |

`ServiceConnection` AF (tag `04`) :

- `messageType=1` (request) : `remoteAgentId u16 | localAgentId u16 | profileId ';' |
  nSessions u16 | sessionIds u16[n] | channelIds u16[n] | qos.type u8[n] |
  qos.classType u8[n] | payloadType u8[n]` ;
- `messageType=2` (response) : `remoteAgentId u16 (initiateur) | localAgentId u16
  (accepteur) | profileId ';' | statusCode u8 | nSessions u16 | sessionIds u16[n]`.

Une fois la réponse accept (`statusCode=0`) reçue, le téléphone ouvre le canal
(104 pour ICDF presse-papiers) et émet les données applicatives en **EPI
`msgType=15`** : session 981, payload `hp.b` compressé/chiffré (`compressMode:2`,
`encrypt true`) contenant du gRPC HTTP/2 (`ClipBoardService/copyToClip`).
L'implémentation PC reste à faire (cf. `docs/REVISION-BOGUES.md`, 21/12).
