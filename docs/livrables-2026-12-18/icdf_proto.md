# `/tmp/icdf_proto.md` — ICDF / FileService côté téléphone 17.x (OPSynergy 17.20.11)

Reverse ciblé pour T30 à partir des décompilations jadx présentes :
- `/tmp/opsyn17_jadx/sources/com/oplus/linker/synergy/Fileservice.java`
- `/tmp/opsyn17_jadx/sources/com/oplus/linker/synergy/FileServiceGrpc.java`
- `/tmp/opsyn17_jadx/sources/com/oplus/linker/synergy/wisetransfer/fileservice/icdf/**`
- `/tmp/opsyn17_jadx/sources/com/oplus/linker/synergy/wisetransfer/fileservice/protocol/filetransfer/**`
- `/tmp/opsyn17_jadx/sources/com/oplus/ocs/icdf/**`
- `/tmp/opsyn17_jadx/sources/io/grpc/oaf/ServiceJob{Provider,Consumer}.java`
- `/tmp/af17_jadx/sources/com/oplus/pantaconnect/datatrans/platform/services/FileService.java`
- `/tmp/af17_jadx/sources/com/oplus/pantaconnect/transport/file/sender/FileProviderImpl.java`

## 1. Trois voies distinctes pour les fichiers

| Voie | Classe / canal | Rôle |
|---|---|---|
| **(A) `SynergyCmd file_transfer` (JSON, canal B wss 8080)** | `PCSynergyReceive.handleSynergyCmd` (`0x2d3b18`), `FileTransferCmdBody`, `TransferFileInfo` | Navigation/liste au clic (1001/1002), envoi tél→PC (1004), push PC→tél (2001), annulation/fin, ouverture à distance (3001) |
| **(B) ICDF (gRPC/protobuf sur OAF, canal logique 104)** | `FileServiceGrpc`, `Fileservice.*`, `FileServiceImpl` / `FileServiceConsumerImpl`, `ClipboardFileServiceGrpc` | Transport binaire des fichiers (create/write/read/open/delete) et contenu presse-papiers (`ClipboardFileService/getUriContent`) |
| **(C) MaterialFlow (databus)** | `MaterialTransferDataBusScene`, `Oplus_PcConnect` / `MaterialFlowTopic` | Drag & drop / partage matériel (miniatures, annonces, `Init_File`/`Ready_File`, P2P) |

Le JSON `file_transfer` (voie A) **ne transporte pas les octets** : pour 2001 il annonce
`fileServerIp`/`fileServerPort` + `TransferFileInfo` (et le tél appelle ensuite
`FileTransferManager.startReceiveFileFromPc` → ICDF), pour 1004 le tél fournit
`mFiles` (URI/length/md5) et le PC récupère via ICDF/ContentProvider.

## 2. Service gRPC `FileService` (voie B)

- Nom de service gRPC : **`FileService`** (`FileServiceGrpc.SERVICE_NAME`).
- Implémentation côté tél (fournisseur) : `com.oplus.linker.synergy.wisetransfer.fileservice.icdf.FileServiceImpl`
  (côté Windows/PC, c'est le pendant `FileServiceProvider` qui héberge le service).
- **Channel ID OAF/ICDF : `104`** (`FileServiceProvider.DEFAULT_CHANNEL_ID`,
  `FileServiceConsumer.DEFAULT_CHANNEL_ID`), configuré côté client par
  `configMethod("FileService/writeFile", 2, 104, false)`.
- Méthodes (toutes sous `FileService`) :

| Méthode | Type de flux (déduit du stub/AsyncService) | Requête | Réponse |
|---|---|---|---|
| `createFile` | unary (ou stream de 1 résultat) | `Fileservice.FileInfo` | `Fileservice.FileResult` |
| `deleteFile` | unary | `Fileservice.FileInfo` | `Fileservice.FileResult` |
| `openFile` | unary | `Fileservice.FileInfo` | `Fileservice.FileResult` |
| `readFile` | server-streaming | `Fileservice.FileInfo` | flux `Fileservice.FileData` |
| `writeFile` | bidi-streaming (client envoie les `FileData`, serveur renvoie les `FileStatus` de progression) | flux `Fileservice.FileData` | flux `Fileservice.FileStatus` |

`FileServiceImpl.writeFile` reçoit l'observer de réponses et retourne l'observer de
requêtes ; le helper `FileServiceHelper.writeFile(ctx, FileData, progress, total)`
écrit chaque `buffer` et émet `FileStatus{status, length}`. `readFile` lit par blocs
`byte[409600]` et émet des `FileData{info=filepath, buffer=…}`.

- Preuve d'usage côté tél pour un fichier **tél→PC** (1004) :
  `FileTransferManager.startSendFileToPc(list)` construit des
  `Fileservice.FileInfo{length=fileInfo.getFileSize(), filepath=fileInfo.getFileName(),
  uri=fileInfo.getFileUri()}` puis `FileServiceConsumerImpl.writeSingleFile(fileInfo)`
  appelle `FileServiceConsumer` (stub gRPC `FileService/writeFile`, channel 104) et
  `FileServiceUtils.writeFile` envoie les `FileData`.
- Preuve d'usage côté tél pour un fichier **PC→tél** (2001) :
  `FileTransferManager.startReceiveFileFromPc(ip, port, TransferFileInfo)` construit
  `Fileservice.FileInfo{length=fileSize, filepath=fileName, uri=fileUri}` et appelle
  `IcdfManager.receiveFile(fileInfo)` ; le provider côté tél (`FileServiceImpl`)
  exécute `createFile`, puis le PC pousse les `FileData` sur `writeFile` (client-stream),
  le tél répond `FileStatus`.

### `ClipboardFileService` (service voisin, même canal 104)
- Nom gRPC : **`ClipboardFileService`**.
- Méthode : `getUriContent` (streaming ; `ClipboardFileServiceConsumer.configMethod(
  "ClipboardFileService/getUriContent", 2, 104, false)`).
- Implémentation tél : `ClipboardFileServiceImpl` ; messages `Clipboard.ClipData`
  (`data` bytes, `feature` int, `uriRawInfo` répété) et `UriRawInfo`.

## 3. Messages protobuf (`Fileservice`)

Numéros de champs et types filaires relevés dans `Fileservice.java` :

```proto
syntax = "proto3"; // GeneratedMessageV3, champs par défaut omis à l'encodage

message FileInfo {
  string filepath   = 1; // chemin/nom de fichier (souvent fileName)
  sint64 length     = 2; // writeSInt64 (zigzag)
  int64  flags      = 3; // FILE_FLAG_ISDIR = 1 (flag dir)
  string uri        = 4;
  string pcfilepath = 5;
  map<string,string> extras = 6;
}

message FileData {
  string info   = 1; // filepath/source
  sint64 length = 2; // writeSInt64 (taille totale attendue)
  bytes  buffer = 3; // bloc de données
  int64  flag   = 4; // recopié depuis FileInfo.flags
  string uri    = 5;
}

message FileResult {
  int32  status = 1; // 0 success, 1 failed, 2 busy, 3 exception, 4 nospace
  string info   = 2; // "success" | "failed" | "busy" | "exception" | "nospace"
  string file   = 3; // chemin/uri résultant
}

message FileStatus {
  int32 status = 1; // 0 success/progress, 4 nospace (cf. FileServiceConsumerImpl)
  int64 length = 2; // octets écrits/transférés
}
```

Constantes `FileServiceHelper` : `STATUS_SUCCESS=0`, `STATUS_FAILED=1`,
`STATUS_BUSY=2`, `STATUS_EXCEPTION=3`, `STATUS_NOSPACE=4` ;
`INFO_SUCCESS="success"`, `INFO_FAILED="failed"`, `INFO_BUSY="busy"`,
`INFO_EXCEPTION="exception"`, `INFO_NOSPACE="nospace"` ; `BUFFER_LENGTH=409600`,
`BUFFER_SET_SIZE=4096000`, `FILE_FLAG_ISDIR=1`.

## 4. Transport ICDF (couche OAF/AF)

- ICDF s'appuie sur **AccessoryFramework / OAF** (`com.heytap.accessory`,
  `com.oplus.pantaconnect`), via `ServiceJobProvider` / `ServiceJobConsumer`
  (`io.grpc.oaf`, `com.oplus.ocs.icdf`), et non sur un port fixe applicatif.
- Découverte : `findPeerAgents()`, sélection d'un peer avec
  `accessory.transportType == 1` (et appName ≠ `com.oplus.linker`/`com.oplus.synergy`),
  puis `connectPeerAgent(peer)` → canal gRPC sur `channel id 104`.
  États de connexion : `0` = succès (déclenche `InitIcdf`, scène 26, `fileIcdfConnected`),
  `10000/10100/10101/10102/10103` = pertes/déconnexion, `10005/10009` =
  connexion déjà existante/dupliquée.
- Deux transports « CommonChannel » existent dans `com.oplus.ocs.icdf.commonchannel` :
  - **Socket TCP** (`SocketCommonChannelServer` / `SocketTransport`) : le serveur
    bind un port **éphémère** (`port 0`), donc le port réel est négocié/annoncé
    par OAF/AF (pas de port fixe 7236/8080/36931 pour ICDF) ;
    socket buffers 524288, `TCP_NODELAY`, connexion avec timeout 3000 ms.
  - **OAF** (`OAFConnectionSocket`) encapsulé dans AF.
- **Framing `CommonChannelTransport`** (TCP) : en-tête de **4 octets** :
  - octets 0..2 : longueur **big-endian 24 bits** de la charge utile,
  - octet 3 : flags (bit 7 = `0x80` = charge utile chiffrée AES-GCM),
  - suivi de `length` octets utiles.
  Taille max d'une charge utile : `4 194 304` octets (4 Mio) ; le contrôle
  `sendBytes` refuse > `4 194 308` (en-tête inclus) ou <= 4. Si le flag chiffré
  est posé, AES-GCM (`AES/GCM/NoPadding`, tag 128 bits) avec clé/IV fournis par
  la couche sécurité OAF (`ge2` côté tél) ; sinon données en clair.
- Sur ce canal, le protocole applicatif est **gRPC** (protobuf `Fileservice`),
  porté par l'implémentation gRPC interne `com.oplus.ocs.icdf.grpcchannel.*`.
  Le PC doit donc parler gRPC sur le canal ICDF négocié par AF/OAF pour le
  channel 104, ou passer par une implémentation équivalente côté Linux.
- À noter : `FileProviderImpl` (AF) est le transport « agent » de fichiers
  `FileTransferHelperProvider` (messages `SetupRequest`/`CtrlResponse`, ACK,
  channel recycle) qui porte aussi les échanges de blocs AF ; côté OPSynergy,
  la couche la plus directement réutilisable pour un client Linux reste le
  `SynergyCmd file_transfer` JSON + un serveur/socket de fichiers ou ICDF gRPC.

## 5. Enchaînements attendus (pour validation réelle)

1. **Navigation liste (PC→tél puis tél→PC)** : PC envoie
   `SynergyCmd{"cmd_type":"file_transfer","cmd_body":"{\"cmd\":1001,\"point_x\":X,\"point_y\":Y,\"castwidth\":W,\"castheight\":H,...}"}`. Le tél exige `mXSite>=0 && mYSite>=0`, appelle
   `ISynergyFileTransferCallback.onGetFileInfo(FilePosition)` puis répond
   `file_transfer` avec `cmd=1002`, `fileType` du 1er élément, `fileNum` = nombre
   d'éléments **hors dossiers** (`fileType!="dir"`), `files` sans les dossiers.
2. **Push PC→tél** : PC envoie `cmd=2001` avec `fileServerIp`, `fileServerPort`,
   `fileNum`, `leftnum`, `files[0]` (`TransferFileInfo`). Le tél appelle
   `startReceiveFileFromPc` → `IcdfManager.receiveFile(FileInfo)` (create puis
   `writeFile` gRPC/ICDF) ; le PC peut annuler par `2002` et clôturer par `2003`.
3. **Envoi tél→PC** : le tél envoie `cmd=1004` avec `files` (URI/length/md5) et
   attend que le PC récupère les octets (ICDF/ContentProvider) ; le PC répond
   `1006` (`SEND_FILE_TO_PC_DONE`) ou `1005` (`CANCEL`).
4. **Ouverture de fichier sur PC** : le tél envoie `cmd=3001` (`PLAY_FILE_ON_PC`),
   le PC répond `3002` (cancel) ou `3003` (done).

## 6. Limite du périmètre T30

T30 implémente la **voie A JSON** (`src/dsp-service/engine/filetransfer.py`),
avec callbacks injectables pour le canal B ; la voie B ICDF/gRPC n'est pas
implémentée dans ce module (elle nécessite le canal OAF/AF et le framing ci-dessus,
documenté ici pour une tâche ultérieure).
