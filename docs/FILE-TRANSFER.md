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

## Selftest

`cd src/dsp-service && python3 selftest_filetransfer.py` simule un téléphone
(`1001 → 1002` avec `mFiles`, `1003`, `2001`/`2002`/`2003`, `1004`/`1006`,
`3001`/`3002`/`3003`, erreurs de parsing, absence de callback).
