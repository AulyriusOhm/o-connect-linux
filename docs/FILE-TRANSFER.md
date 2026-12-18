# Transfert de fichiers — protocole JSON `file_transfer` (canal B 17.x)

Implémentation : `src/dsp-service/engine/filetransfer.py` (T30).
Reverse complet : `/tmp/icdf_proto.md` (ICDF/FileService gRPC) et
`/tmp/phone17_features.md` §2.4.

## Principe

Le téléphone 17.x traite `SynergyCmd {cmd_type:"file_transfer"}` dans
`PCSynergyReceive.handleSynergyCmd`. Le `cmd_body` est un `FileTransferCmdBody`
(Gson) sérialisé en JSON ; chaque `files[]` est un `TransferFileInfo`.

```json
{"cmd":1001,"fileType":"image","fileNum":0,"leftnum":0,
 "point_x":120,"point_y":340,"castwidth":1272,"castheight":2772,
 "fileServerIp":"","fileServerPort":0,"sessionCode":"","reason":"",
 "files":[]}
```

`TransferFileInfo` : `{"fileName":"cat.jpg","fileSize":4321,"file_md5":"…",
"fileUri":"content://…","img_base64":""}`.

| `cmd` | Nom | Sens | Rôle |
|---|---|---|---|
| 1001 | `SEND_FILE_PREVIEW_TO_PC` | PC→tél | liste des fichiers au point `(point_x,point_y)` ; le tél exige `point_x>=0 && point_y>=0` |
| 1002 | `SEND_FILE_PREVIEW_TO_PC_DONE` | tél→PC | réponse liste (`fileType`, `fileNum` hors dossiers, `files` hors `dir`) |
| 1003 | `SEND_FILE_PREVIEW_TO_PC_FAIL` | tél→PC | échec de la requête liste |
| 1004 | `SEND_FILE_TO_PC` | tél→PC | le tél envoie un fichier au PC (`files` URI/size/md5) |
| 1005 | `SEND_FILE_TO_PC_CANCEL` | PC→tél | annulation de 1004 |
| 1006 | `SEND_FILE_TO_PC_DONE` | PC→tél | fin de réception fichier tél→PC |
| 2001 | `SEND_FILE_TO_PHONE` | PC→tél | push PC→tél : `fileServerIp`, `fileServerPort`, `files[0]` |
| 2002 | `SEND_FILE_TO_PHONE_CANCEL` | PC→tél | annulation du push |
| 2003 | `SEND_FILE_TO_PHONE_DONE` | PC→tél | fin du push |
| 3001 | `PLAY_FILE_ON_PC` | tél→PC | demande d'ouverture/lecture sur PC |
| 3002 | `PLAY_FILE_ON_PC_CANCEL` | PC→tél | annulation ouverture |
| 3003 | `PLAY_FILE_ON_PC_DONE` | PC→tél | ouverture terminée |

## API `FileTransferService`

- Constructeur : `FileTransferService(send=…, log=…, on_event=…)`
  - `send(texte_json)` : callback injecté (à brancher sur
    `DspEngine.send_file_transfer` / T25). Reçoit le `cmd_body` compact à mettre
    dans `SynergyCmd["cmd_body"]`. `None` → `FileTransferError` à l'envoi.
  - `on_event(event, payload)` : reçoit `("filetransfer", entry)` pour chaque
    émission/réception (`entry = {direction, cmd, cmd_name, body, files, ts}`).
- Entrée : `handle_synergy_message(payload)` (message Synergy complet ou
  `{"cmd_type":"file_transfer","cmd_body":…}`) → `handle_cmd_body(raw)`.
  Met à jour `files`, `file_type`, `last_list`, `incoming_files`,
  `outgoing_pushes`, `play_requests`, `history`.
- Requête liste asynchrone :
  `await service.request_list(x, y, cast_width, cast_height, file_type, timeout=5.0)`
  envoie 1001, enregistre un future résolu par 1002 (ou rejeté par 1003/timeout).
  Variante non bloquante : `send_list_request(...)`.
- Push PC→tél : `send_file_to_phone(files, file_server_ip=…, file_server_port=…, …)`
  ou `push_file_to_phone(file, …)`. Suivi : `outgoing_pushes` (statut mis à jour
  par 2002/2003).
- Réponses : `send_file_to_phone_cancel/done`, `send_file_to_pc_cancel/done`,
  `send_list_failed`, `send_play_file_on_pc_cancel/done`, `send_cmd(code, …)`.
- État : `snapshot()` (JSON-sérialisable pour routes/shim : `files`, `file_type`,
  `last_list`, `last_position`, `incoming_files`, `outgoing_pushes`,
  `play_requests`, compteurs).

## Câblage canal B (T33)

`DspEngine` instancie `FileTransferService` (attribut `engine.filetransfer`) :

- **Émission** : `send = DspEngine.send_file_transfer` → `SynergyServer.send_cmd`
  `cmd_type="file_transfer"`, `cmd_body` = `FileTransferCmdBody` sérialisé en
  chaîne JSON compacte (un seul client WS ciblé ou tous).
- **Réception** : `_on_synergy_cmd` (callback `on_cmd` du serveur wss) route tout
  `SynergyCmd cmd_type="file_transfer"` vers `filetransfer.handle_synergy_message`
  (1002/1003/1004/3001/…) ; un corps illisible est journalisé sans casser la
  session. L'événement structuré `synergy` (`file_cmd`, `file_transfer`) est
  conservé en parallèle.
- **Événements** : `on_event` de `FileTransferService` →
  `DspEngine._on_filetransfer_event` → journal `engine.filetransfer_events` +
  `on_event("filetransfer", {event, direction, cmd, cmd_name, body, files, ts})`
  → `DspService` relaie sur le flux d'événements IPC sous
  `synergy_file_transfer_callback` (et garde `service.file_transfer_events`).

### API `DspEngine`

| Méthode | `cmd` | Rôle |
|---|---|---|
| `send_file_list_request(x, y, cast_width, cast_height, file_type, session_code, left_num)` | 1001 | émission non bloquante |
| `await request_file_list(x, y, cast_width, cast_height, file_type, session_code, left_num, timeout=5.0)` | 1001→1002 | envoie 1001 et rend le corps 1002 normalisé (`files`, `fileType`…) ; `FileTransferError` sur 1003/timeout |
| `send_file_to_phone(files, file_server_ip, file_server_port, …)` | 2001 | push PC→tél (liste de `TransferFileInfo`) |
| `push_file_to_phone(file, file_server_ip, file_server_port, …)` | 2001 | raccourci fichier unique |
| `send_file_to_phone_cancel(session_code, reason)` / `_done` | 2002 / 2003 | annulation/fin du push |
| `send_file_to_pc_cancel(session_code, reason)` / `_done` | 1005 / 1006 | réponse au tél→PC 1004 |
| `send_file_list_failed(session_code, reason)` | 1003 | échec liste |
| `send_play_file_on_pc_cancel(session_code, reason)` / `_done` | 3002 / 3003 | réponse à 3001 |
| `file_transfer_snapshot()` | — | état (`files`, `file_type`, `last_list`, `incoming_files`, `outgoing_pushes`, `play_requests`, compteurs…) |

`send_file_transfer(body)` reste l'émetteur bas niveau (corps déjà construit).

### Routes IPC (`ipc/routes.py` + `main.py`)

44 routes = 42 existantes + 2 :

- `GET|POST /file_transfer_list` — params `x`/`point_x`, `y`/`point_y`,
  `cast_width`/`castwidth`, `cast_height`/`castheight`, `file_type`, `session_code`,
  `left_num`, `timeout` (défaut 5 s). Envoie 1001 et rend la réponse 1002
  (`{cmd:1002, fileType, files:[…], …}`). Erreurs : 400 params invalides,
  501 moteur sans canal B, 502 échec/timeout (1003, pas de 1002).
- `GET|POST /file_transfer_send` — params `files` (liste non vide de
  `TransferFileInfo`, ou objet unique), `file_server_ip`, `file_server_port` (> 0),
  `file_type`, `session_code`, `left_num`, `x`/`y`, `cast_width`/`cast_height`,
  `reason`. Émet 2001 et rend le corps envoyé.

### Selftest d'intégration

`engine/selftest.py` (section « canal B via DspEngine : FileTransferService ») :
faux client WS canal B → `DspEngine` → `FileTransferService` :
1004 entrant routé + `incoming_files`, `request_file_list` → 1001 émis (point/cast/
fileType vérifiés) → 1002 renvoyé par le faux tél → future résolu + `files`/
`last_list` à jour + événements `on_event("filetransfer")` (out 1001, in 1002),
2001 `send_file_to_phone`/`push_file_to_phone`, 2003/2002 entrants (statut des
pushes), `send_file_to_phone_cancel` (2002) et `send_file_to_pc_done` (1006),
1003 entrant → `FileTransferError` + `last_failed`. `selftest.py` (dsp) couvre les
routes `/file_transfer_list` / `/file_transfer_send` (succès + 400) et la
remontée `synergy_file_transfer_callback` vers l'abonné IPC.

### Reste à valider en réel (téléphone rebranché)

- Ouverture du canal B wss 8080 par le tél 17.x (bloquant T32 : le 17.x n'ouvre pas
  le ws ; les trames `file_transfer` ne partiront que si le canal est établi).
- 1001→1002 avec un vrai `point_x/point_y` dans le miroir (fenêtre HeyCast) et
  `castwidth/castheight` réels ; format effectif des `fileUri` (`content://…`).
- 1004/3001 réels (réception de fichiers + ouverture PC) et push 2001 avec le
  serveur fichier HTTP PC (`sendprot`) branché côté shim (T29/T30).

## Côté shim neon-bridge (T35)

`harness/shims/neon-bridge/thumbnails.js` + `linux.js` ; détail des API et variables
dans `harness/shims/neon-bridge/README.md`.

### Serveur HTTP local de miniatures

Démarré dans le main Electron (bind `127.0.0.1`, port éphémère ; `NEON_BRIDGE_THUMBNAIL_SERVER=0`
pour couper) :

- `GET /thumbnail/<fileId|'thum'>/<b64(path)>` — format des vignettes téléphone/aperçu
  vidéo (`FileIcon.vue`, `video_preview_window`) ; `fileId` ignoré, chemin décodé
  (base64 standard ou base64url, `/` initial optionnel).
- `GET /thumbnail/?path=<b64url(path)>` (+ `width`, `height`) — format des vignettes
  locales (`fileSearchGetThumbnails`, recherche IA).
- `200` octets image (JPEG généré par ImageMagick/ffmpeg/`gst-launch-1.0` et mis en
  cache ; image servie telle quelle si aucun outil), `400` path invalide, `404` JSON
  propre (absent / non média / vidéo sans vignette), `405` méthode.
- **Port poussé au renderer** : `ipc_renderer_event` `{event:"sendprot", data:<port>}`
  (exactement `httpserverType.SENDPROT` de `App.vue` → `toast.prop` +
  `localStorage.thumbnail_server_port`) ; ré-émis à chaque `did-finish-load`, après
  `app.whenReady()` et en réponse à `ipc_main_event {name:"ipc_event_init",
  data:"sendprot"}` (souscription `C.A.on("sendprot")` du renderer). En complément
  `localPort` est fusionné dans `<userData>/config.json` (lu par `FileIcon.vue` via
  `electron-store`, fallback si le push n'arrive pas).
- `fileSearchGetThumbnails`/`searchThumbnails`/`searchBigthumbnails` implémentés pour
  le serveur officiel `LOCAL_THUMBNAIL` (module 1547/1552) : `[{filePath, thumbnailPath}]`.

### Adaptateur CrossFile/oshare → dsp-service

Client HTTP sur socket Unix (`DSP_IPC_SOCKET`, défaut `/tmp/oplus-dsp-ipc`), POST JSON,
réponses `{status, data, msg}`. Routes paramétrables :

| Variable | Défaut | Rôle |
|---|---|---|
| `NEON_BRIDGE_FILE_LIST_ROUTE` | `/file_transfer_list` (T33) | liste fichiers tél (1001→1002) pour `searchRemoteFiles`/`searchFilesByName`/`fileSearch`… |
| `NEON_BRIDGE_FILE_SEND_ROUTE` | `/file_transfer_send` (T33) | push PC→tél 2001 pour `oshareUpload` (`NEON_BRIDGE_FILE_SERVER_IP/PORT` requis, sinon `TASK_FAILED` explicite) |
| `NEON_BRIDGE_DSP_PING_ROUTE` | `/ping` | sonde `getAgentState()` (vivant = `"connected"`) |

- `oshareRegisterReceive(progress, result)` : abonnement à l'événement dsp
  `synergy_file_transfer_callback` ; `cmd 1004` entrant → `progress(fileName, 100)` +
  `result(fileName, 'TASK_SUCCESS', '')` ; `1003`/`1005` → `TASK_FAILED`.
- `oshareDownload` (tél→PC 1004/ICDF) : pas de route dsp dédiée → `TASK_FAILED` typé
  documenté, en attendant la réception 1004.
- Miniatures locales : `oshareGetThumbnail` (data URL), `fileSearchGetThumbnails`,
  `searchThumbnails`, `searchBigthumbnails`.
- Presse-papiers fichiers : `copyFilesToClipboard*` écrit `text/uri-list` (xclip/wl-copy
  côté écriture : `xclip -t text/uri-list` ou `wl-copy --type text/uri-list`).
- Hors périmètre Linux (drag & drop natif Windows, File Provider, `fileMovement`) :
  valeurs typées `{supported:false, state:'FAILED', message}` (ou `cb(JSON)`) / `false`
  au lieu d'un Proxy muet.
- **Point d'accroche** : les routes `/file_transfer_list` et `/file_transfer_send`
  existent dans master (T33) ; si elles changent, seules les variables ci-dessus sont
  à ajuster (aucun code à modifier).

### Tests

`node harness/shims/neon-bridge/selftest.js` → **215/215** (dont faux serveur dsp IPC
unix, serveur miniatures HTTP réel sur port éphémère, payload `sendprot`, agent
connecté/déconnecté selon la sonde dsp).

### Reste à valider en réel (tél rebranché et UI 16.0.33 réelle)

- Réception du `sendprot` par le renderer et lecture de `localPort` (vignettes non
  remplacées par l'icône par défaut) ; `localPort` écrit en best-effort dans
  `config.json` (course possible avec le serveur officiel module 1547 qui reste
  fonctionnel via `fileSearchGetThumbnails`).
- Vignettes de fichiers téléphone réels (nécessite que le fichier soit rapatrié
  localement ou servi par un canal dédié) ; vidéo sans outil ffmpeg/gstreamer → 404.
- `oshareUpload` avec un vrai serveur fichier PC (`NEON_BRIDGE_FILE_SERVER_IP/PORT` +
  GET des fichiers annoncés) et 2001 jusqu'au téléphone.

## Selftest

`cd src/dsp-service && python3 selftest_filetransfer.py` simule un téléphone
(`1001 → 1002` avec `mFiles`, `1003`, `2001`/`2002`/`2003`, `1004`/`1006`,
`3001`/`3002`/`3003`, erreurs de parsing, absence de callback).
