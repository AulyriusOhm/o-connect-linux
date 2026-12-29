# Transfert de fichiers — protocole JSON `file_transfer` (canal B 17.x)

Implémentation : `src/dsp-service/engine/filetransfer.py` (T30) et
`src/dsp-service/engine/filehttp.py` (T39, serveur HTTP de fichiers).
Reverse complet : `/tmp/icdf_proto.md` (ICDF/FileService gRPC) et
`/tmp/phone17_features.md` §2.4.

## USB sur Android 17

Les commandes **Envoyer par USB…** et **Recevoir par USB…** de l’icône de notification utilisent `adb` uniquement après un clic. Le module `harness/shims/neon-bridge/usb-transfer.js` sélectionne le transport USB physique, ignore le doublon ADB Wi-Fi et refuse les cibles ambiguës. Les échanges portent sur un fichier ordinaire de `Download/OConnect` à la fois, sans écrasement et avec vérification SHA-256. La réception nécessite un système de fichiers PC acceptant les liens physiques. Voir le [mode d’emploi](../README.md#transfert-de-fichiers-par-usb).

Ce mode ne répare pas l’ouverture du canal B par le téléphone et ne valide pas ICDF. Les tests locaux WSS/HTTP utilisent un client simulé.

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
    dans `SynergyCmd["cmd_body"]`. Le callback doit renvoyer `1` (un destinataire), sinon l’envoi échoue.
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
  chaîne JSON compacte (un seul destinataire WS, jamais de diffusion générale).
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

Routes de transfert :

- `GET|POST /file_transfer_list` — params `x`/`point_x`, `y`/`point_y`,
  `cast_width`/`castwidth`, `cast_height`/`castheight`, `file_type`, `session_code`,
  `left_num`, `timeout` (défaut 5 s). Envoie 1001 et rend la réponse 1002
  (`{cmd:1002, fileType, files:[…], …}`). Erreurs : 400 params invalides,
  501 moteur sans canal B, 502 échec/timeout (1003, pas de 1002).
- `GET|POST /file_transfer_send` — params `files` (liste non vide de
  `TransferFileInfo`, ou objet unique ; une entrée `path` = fichier local à
  servir en HTTP), `file_server_ip`, `file_server_port` (omis ou 0 : IP/port
  réels du serveur HTTP de fichiers du moteur, T39), `file_type`, `session_code`,
  `left_num`, `x`/`y`, `cast_width`/`cast_height`, `reason`. Émet 2001 et rend
  le corps envoyé. 502 si le serveur HTTP est arrêté et que l'IP/le port
  manquent. Un HTTP 200 ne confirme que l’émission de la demande.
- `POST /file_transfer_cancel` — `session_code` non vide : révoque les URL de téléchargement de la session et coupe les flux concernés sans supprimer les fichiers du PC.
- Sans destinataire WSS unique, les demandes 1001 et 2001 échouent immédiatement, sans attendre une réponse du téléphone.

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

## Serveur HTTP de fichiers PC (T39)

`src/dsp-service/engine/filehttp.py` (`FileHttpServer`, asyncio + stdlib seule)
rend le transfert effectif côté Linux. Le JSON `file_transfer` ne transporte
pas les octets : sur le tél 17.x réel ils passent par **ICDF gRPC**
(`FileService/writeFile|readFile`, canal 104, `docs/livrables-2026-12-18/icdf_proto.md`),
non implémenté ici. Le serveur HTTP est le substitut Linux (équivalent du
serveur fichier Windows) : `2001` annonce `fileServerIp`/`fileServerPort` réels
et le client (faux tél, shim, futur adaptateur ICDF) récupère/dépose les
octets par HTTP.

### Endpoints HTTP/1.1

| Méthode / chemin | Rôle |
|---|---|
| `GET│HEAD /file/<token>[/<nom>]` | téléchargement PC→tél du fichier enregistré (`Content-Length`, `Accept-Ranges: bytes`, `Content-Disposition: attachment; filename*=UTF-8''…`, `X-File-Name`, `X-File-Size`, `X-File-Md5`, `ETag`). `HEAD` : en-têtes seuls. `Range: bytes=a-b`, `bytes=a-`, `bytes=-n` → `206` + `Content-Range` ; plage insatisfaisable → `416` + `Content-Range: bytes */taille` ; syntaxe invalide ou multi-plages ignorée (200 complet). Annulé → `410`. |
| `GET /info/<token>` | état + progression JSON (`state`, `bytesSent`, `size`, `requests`). |
| `POST│PUT /upload/<uploadId>` | dépôt tél→PC d'un fichier réservé (slot `register_upload` : nom, taille et MD5 attendus). `POST│PUT /upload?name=…[&size=…&md5=…&session=…]` : dépôt ad hoc (nom aussi par `X-File-Name`). `?overwrite=1` remplace au lieu de suffixer. |
| `GET /health`, `GET /transfers` | `{status:"ok", port, downloads, uploads}` : compteurs uniquement, sans lien ni chemin local. |
| `OPTIONS *` | `204` + en-têtes CORS. |

Upload : `Content-Length` obligatoire (`411` sinon), `Expect: 100-continue`
honoré, écriture dans `<recv_dir>/.upload-<id>-<rand>.part` puis renommages
atomique (`os.replace`). Vérifications avant publication : taille reçue ==
`Content-Length` (corps incomplet/déconnecté → `400`), taille attendue du slot
et **MD5** attendu (`400` + `.part` supprimé, aucun fichier publié). Au-delà de
`DSP_FILE_MAX_UPLOAD` → `413`. Anti-collision : `nom.ext`, `nom (1).ext`,
`nom (2).ext`… (jamais d'écrasement sans `overwrite=1`). Nom assaini
(`sanitize_filename` : basename, caractères de contrôle et `.` initiaux
retirés, repli `fichier.bin`) — `../../evil.txt` → `<recv_dir>/evil.txt`.
Réponse succès : `200 {"status":"ok","uploadId":…,"fileName":…,"savedPath":…,
"size":…,"md5":…,"sessionCode":…}` ; erreur : `4xx/5xx
{"status":"error","error":…}`. Un slot terminé refuse un second envoi (`409`).

### Annulation

- `2002` (`send_file_to_phone_cancel` ou `2002` entrant) → `cancel_session(session,
  kind="download")` : téléchargements `pending/active/partial` de la session
  passés `cancelled`, sockets des flux actifs fermés (le client voit la coupure
  avant la fin), `GET` suivant → `410`.
- `1005` (entrant, annulation tél→PC) → `cancel_session(session, kind="upload")`
  : uploads de la session annulés, connexion fermée, `.part` supprimé.
- Direct : `cancel_download(token)`, `cancel_upload(upload_id)`,
  `cancel_session(session_code, reason, kind)`.
- Événements `on_event(event, entry)` : `("download", entry)` sur
  `done`/`partial`/`aborted`/`cancelled`, `("upload", entry)` sur
  `done`/`failed` (une annulation locale n'émet pas d'événement).

### Intégration `DspEngine` (T39)

- `DspEngine.__init__` crée `filehttp.FileHttpServer` (`engine._filehttp`) et le
  passe à `FileTransferService(file_http=…)` (`engine.filetransfer.file_http`).
- `DspEngine.start()` démarre le serveur (sauf `DSP_FILE_HTTP=0`) ; le port
  réellement lié est dans `engine.ports["file_http"]` et
  `engine.file_http_endpoint()` rend `(ip publique, port)`. `stop()` ferme le
  serveur et les flux actifs.
- `2001` : `send_file_to_phone` / `push_file_to_phone` remplacent
  `file_server_ip`/`file_server_port` omis (ou 0) par l'IP/le port réels du
  serveur HTTP. Une entrée `files[]` portant `path` (chemin local) est
  enregistrée (`register_download`) : `fileName`/`fileSize`/`file_md5` manquants
  sont dérivés du fichier, `fileUri` reçoit l'URL
  `http://<ip>:<port>/file/<token>/<nom>` même si une URI était fournie, `path` est retiré du
  corps émis.
- `1004` entrant : pour chaque fichier, un slot d'upload est réservé
  (`register_upload`) et `incoming_files` reçoit `uploadId`, `uploadUrl`
  (`http://<ip>:<port>/upload/<uploadId>`), `received: false`, `sessionCode`.
- Upload terminé : `FileTransferService.mark_upload_received(entry)` met à jour
  `incoming_files` (`received: true`, `status: "done"`, `savedPath`, taille/MD5)
  puis `DspEngine` émet `1006` (`SEND_FILE_TO_PC_DONE`) avec le `sessionCode`
  (switch `DSP_FILE_AUTO_DONE=1`). Upload échoué : `mark_upload_failed(entry)`
  (`status: "failed"`, `error`) + `1005` (`SEND_FILE_TO_PC_CANCEL`) si
  `sessionCode` non vide. `1005` émis par le tél → uploads de la session annulés.
- Événement socle : `on_event("filehttp", {"event": "download"|"upload", …entry})`
  (journalisé `[filehttp] …`), en plus de `on_event("filetransfer")` pour
  `1006`/`1005`/`2001`.
- `file_transfer_snapshot()` inclut `file_http` (`snapshot()` du serveur) quand
  le serveur est branché.

| Variable | Défaut | Rôle |
|---|---|---|
| `DSP_FILE_HTTP` | `1` | `0/false/off/no` : ne démarre pas le serveur HTTP de fichiers |
| `DSP_FILE_HTTP_HOST` | `DSP_HOST` | interface d'écoute |
| `DSP_FILE_HTTP_PORT` | `0` | port d'écoute (`0` = éphémère ; réel dans `ports["file_http"]`) |
| `DSP_FILE_HTTP_PUBLIC_IP` | `local_ip` | IP annoncée dans les URL/2001 (`127.0.0.1` si `local_ip` = `0.0.0.0`/vide) |
| `DSP_FILE_RECV_DIR` | `/tmp/oplus-file-recv` | dossier de réception tél→PC (créé au démarrage) |
| `DSP_FILE_MAX_UPLOAD` | `2147483648` (2 Gio) | taille max d'un upload (`413` au-delà ; `0` = illimité) |
| `DSP_FILE_AUTO_DONE` | `1` | `0/false/off/no` : pas d'émission automatique 1006/1005 sur upload HTTP |

### Selftests T39

- `selftest_filetransfer.py` (96/96, +43) : `FileHttpServer` avec faux client
  HTTP — download 200 + en-têtes, `HEAD`, `Range` 206 (plage, suffixe, ouverte),
  `416`, range invalide ignoré, `/info`, `/transfers`, `/health`, 404/405,
  `OPTIONS`, annulation d'un flux actif (coupure avant la fin) + `410`, upload
  réussi (taille+MD5), anti-collision `photo (1).jpg`, `overwrite=1`, MD5 faux
  (400 + `.part` supprimé), taille fausse, `413`, nom assaini `../../`,
  `/upload` sans nom/nom sans `Content-Length` (400/411), upload annulé (1005),
  corps incomplet/déconnexion, `FileTransferService` branché (2001 IP/port
  réels + `fileUri` téléchargeable, 1004→`uploadUrl`→`mark_upload_received`,
  `mark_upload_failed`, 2002→download annulé + `410`, 1005 entrant→upload
  annulé, `snapshot()["file_http"]`), `stop()` (port fermé).
- `engine/selftest.py` (221/221, +12) : `DspEngine` avec canal B — serveur
  démarré (`ports["file_http"]`, `file_http_endpoint()`, 1004 précédent avec
  `uploadUrl`), `push_file_to_phone({"path": …})` → 2001 avec IP/port HTTP réels
  + `fileUri`, GET complet + Range 206 par faux client HTTP, événement
  `filehttp`, 1004 `up-9` → POST `uploadUrl` → fichier écrit + MD5 + `1006` sur
  le WS + `incoming_files` à jour, MD5 faux → 400 + `1005` + aucun fichier,
  `send_file_to_phone_cancel("http-cut")` → `2002` + download `cancelled` +
  `410`.
- `selftest.py` dsp 130/130, `cast-service/ipc/selftest.py` 52/52,
  `cast-service/selftest_e2e.py` 47/47 (avec `source scripts/oc_gst_env.sh`).

### Reste à valider en réel (téléphone rebranché)

- Ouverture du canal B wss 8080 par le tél 17.x (bloquant T32 : le 17.x n'ouvre pas
  le ws ; les trames `file_transfer` ne partiront que si le canal est établi).
- 1001→1002 avec un vrai `point_x/point_y` dans le miroir (fenêtre HeyCast) et
  `castwidth/castheight` réels ; format effectif des `fileUri` (`content://…`).
- 1004/3001 réels (réception de fichiers + ouverture PC) et push 2001 : le tél
  17.x réel passe par ICDF gRPC (`FileService`, canal 104) et non par HTTP ; le
  serveur HTTP Linux (T39) sert de substitut pour un client HTTP/adaptateur.
  Valider le port réellement joignable depuis le tél (`DSP_FILE_HTTP_PUBLIC_IP`,
  pare-feu) et `DSP_FILE_RECV_DIR` (dossier utilisateur plutôt que `/tmp`).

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
| `NEON_BRIDGE_FILE_SEND_ROUTE` | `/file_transfer_send` (T33) | push PC→tél 2001 pour `oshareUpload` (IP et port fournis par DSP, surcharge facultative par paire `NEON_BRIDGE_FILE_SERVER_IP`/`NEON_BRIDGE_FILE_SERVER_PORT`) |
| `NEON_BRIDGE_DSP_PING_ROUTE` | `/ping` | sonde `getAgentState()` (vivant = `"connected"`) |

- `oshareUpload` : un accusé 2003 de la session ou un GET complet par fichier confirme le transfert côté serveur, pas la sauvegarde sur le téléphone. Annulation, erreur, succès et expiration (`NEON_BRIDGE_UPLOAD_TIMEOUT_MS`, 300 s par défaut) déclenchent une demande de révocation des URL.
- `oshareRegisterReceive(progress, result)` : abonnement à l'événement dsp
  `synergy_file_transfer_callback` ; `cmd 1004` entrant → `progress(fileName, 100)` +
  `result(fileName, 'TASK_SUCCESS', '')` ; `1003`/`1005` → `TASK_FAILED`.
- `oshareDownload` (tél→PC 1004/ICDF) : la demande est mise en attente ; `TASK_SUCCESS`
  si un événement dsp `1004` portant le même `fileName` arrive, `TASK_FAILED`
  sur `oshareCancelTask`/`1003`/`1005` ou timeout (`NEON_BRIDGE_DOWNLOAD_TIMEOUT_MS`,
  défaut 30 s : « aucun 1004 tél→PC reçu (ICDF gRPC non implémenté pour le 17.x) »).
- `sendMsg` (CrossFile) : implémenté en local par le shim — `file.root`,
  `file.path.list`/`file.select.path`, `file.category.query`/`album.*`,
  `file.recently.list`, `app.permissions`, `init.capability.sync`,
  `file.list.search`, `file.info.search`, `file.monitor`, `sync.file.state`,
  `video.request`, `push.cross.switch` ; réponse `onMsg` `{api, sessionId,
  deviceId, statusCode:0, result}`. Arborescence exposée = fichiers **locaux du
  PC** (`NEON_BRIDGE_CROSSFILE_ROOT`, défaut `$HOME`, chemin virtuel
  `/storage/emulated/0`) ; les fichiers du téléphone restent tributaires d'ICDF.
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

`node harness/shims/neon-bridge/selftest.js` (dont faux serveur dsp IPC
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
`3001`/`3002`/`3003`, erreurs de parsing, absence de callback) et un faux
client HTTP (serveur de fichiers T39, 96 vérifications).
