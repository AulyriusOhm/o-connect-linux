# RC-SERVICE — service local `dsprc-ipc` / `dsprcui-ipc` (T31, 2026-12-18)

Équivalent Linux de `daemon/oplus_remote_service.exe` + `oplus_remote_ui.exe`
(NATIFS-CONTRATS §2.1-2.2, matrice §3.3 / B10). Sans lui, les 27 routes
`scope=5` appelées par l'UI 16.0.33 sur `getRcUrl()` et `/set_privacy_screen_user`
sur `getRcUiUrl()` échouent en `ECONNREFUSED`/`ENOENT`, et `subscribeRc` /
`subscribeRcUi` du shim `neon-bridge` bouclent en « retrying ».

Le WebSocket cloud OPPO (`remotedesktop-api-gl.allawntech.com`) n'est pas joignable
sans compte O+ : le service répond **localement** avec des formes compatibles avec
ce que l'UI lit réellement (`background.js`, `js/*.js`) et délègue à l'hôte Linux
ce qui peut l'être.

## Sockets (surchargeables pour les runs isolés)

| Variable | Défaut | Rôle |
|---|---|---|
| `RC_IPC_SOCKET` | `/tmp/dsprc-ipc` | HTTP `getRcUrl()` (35 routes) |
| `RCUI_IPC_SOCKET` | `/tmp/dsprcui-ipc` | HTTP `getRcUiUrl()` (`/set_privacy_screen_user`) |
| `RC_EVENT_SOCKET` | `/tmp/dsprc-event` | événements `subscribeRc` (`bind_service`) |
| `RCUI_EVENT_SOCKET` | `/tmp/dsprcui-event` | événements `subscribeRcUi` |
| `RC_HISTORY_PATH` | `~/.local/state/oplus-connect/rc-history.json` | historique RC persisté |
| `RC_FILE_QUEUE_PATH` | `~/.local/state/oplus-connect/rc-file-queue.json` | file des transferts |
| `RC_DRY_RUN` | `0` | `1` = aucune commande hôte exécutée (journal seulement) |

À l'abonnement, le flux rc rejoue `bind_service` avec
`{"status":"rc_service_connected"}` (valeur attendue par `bridgeManager.initRcBridge`,
`background.js@398217`) ; `rc_service_disconnected` est émis à l'arrêt.
`privacy_screen_callback` / `remote_control_callback` passent par le même format
`{"event":"<id>","msg":"<JSON en chaîne>"}`.

## Routes HTTP (35 sur rc + 2 sur rcui)

| Route | Réponse / comportement |
|---|---|
| `/ping` | `{status:200, data:{service:"rc-service"}}` |
| `/init` | `{user_path}` mémorisé, 200 |
| `/lock_screen`, `/unlock_screen` | `loginctl lock-session` / `unlock-session` (repli `xdg-screensaver`) |
| `/query_lock_status` | `{locked:false}` |
| `/rc_and_rf_event` | `{event_num, device_id, device_name, connect_method, message_id}` : `event_num` 1/2/3 = début de session, 4/5/6 = fin → enregistre l'historique (snake_case `start_time`/`end_time`) |
| `/data_trans_session`, `/data_trans_session_encode` | `{data_string:"<JSON {dateTransEvent,dateTransType,dateTransMsgBody}>"}` décodé et mémorisé (batterie 3002, systemVersion, privacyMode, fileNeg…) |
| `/clear_state`, `/silent_clear_state` | session RC effacée, 200 |
| `/restart_session_opt`, `/accept_oppo_addr_session` | stub typé 200 |
| `/prevent_sleep_event` | `{prevent_flag: bool}` → `systemd-inhibit --what=idle:sleep --who="O+ Connect" … sleep infinity` démarré/arrêté |
| `/client_set_mute` | `{set_mute: bool}` → `wpctl set-mute @DEFAULT_AUDIO_SINK@ 1|0` (repli `pactl set-sink-mute`) |
| `/set_audio` | `{id}` → `pactl set-default-sink <id>` (état conservé) |
| `/set_audio_by_type` | `{device_type, type_uid}` mémorisé, 200 |
| `/get_system_version` | `data` = chaîne `PRETTY_NAME` de `/etc/os-release` |
| `/get_screen_capture_permission` | `data` = **`"true"`** / `"false"` (chaîne, test UI strict `"true"===e.data`) |
| `/get_auxiliary_permission` | `data` = `{microphone, screen_capture, full_disk_access}` (truthy) |
| `/apply_auxiliary_permission` | `data` = **`"true"`** (chaîne) |
| `/set_privacy_screen` | `{status: bool}` mémorisé |
| `/get_history_list` | `data` = **chaîne JSON** d'une liste d'objets snake_case (`JSON.parse(e.data)`) |
| `/delete_history_list` | `{device_id}` supprime ses entrées → `data` = chaîne JSON restante |
| `/update_history_device_name` | `{device_id, device_name}` met à jour le nom |
| `/send_file` | `{filepath: encodeURIComponent(path), resume}` → tâche en file (`file_path` décodé, `exists`, `task_id`), persistance `rc-file-queue.json` |
| `/retry_send_file` | idem + `retry:true`, déduplique une tâche active (pas d'`error:"API_NOT_FOUND"`) |
| `/cancel_file_task` | annule les tâches actives (`{cancelled:n}`) |
| `/check_file_task_status` | `{status:200, data:{active, state, tasks}}` (jamais `status:"inactive"` pendant une tâche) |
| `/get_file_task_info` | `active_task` à la racine (`status:"queued"` ou `"idle"`, jamais `"error"` sans échec) |
| `/ping_file_task` | `{alive:true}` sans champ `error` |
| `/set_file_path` | `{p_opt_val}` (appelé par le renderer sur le pipe rc) |
| `/get_remote_control_active_state` | `{active, device_id}` |
| `/UPDATE_DEVICE`, `/WS_STATE`, `/CONTROL_STATE` | stubs typés 200 (pas de WS cloud) |
| rcui `/set_privacy_screen_user` | `{status: bool}` (miroir `/set_privacy_screen`) |

Encodage des params : `scope=5` = `base64(encodeURIComponent(JSON))`, `scope=1` =
`base64(JSON)` (+ `}}` parasites tolérés), `params=` vide, `%7B%7D`, POST JSON.
Route inconnue → HTTP 404 + corps `{status:404,…}`.

## Intégration `scripts/run-lan.sh`

Démarré en étape 4bis (après dsp-service, avant l'UI), journal
`$OC_LAN_LOG_DIR/rc-service.log`, pid `rc-service.pid`, arrêt dans `stop_all`,
présence dans `--status`, sockets nettoyés au démarrage et à l'arrêt, variables
`RC_*` exportées pour que l'UI (Electron) et `neon-bridge` utilisent les mêmes
chemins.

## Preuves

```
python3 src/rc-service/selftest.py     # 68 vérifications (routes, rcui, événements, hôte dry-run, sous-processus, shim)
```

Ce que le selftest prouve : défauts des 4 sockets, 35 routes RC + 2 rcui appelées
par HTTP sur socket Unix (statuts + formes attendues par l'UI), `bind_service`
rejoué sur les 2 flux, événements nommés, commandes hôte exactes en dry-run
(`loginctl`, `systemd-inhibit`, `wpctl`, `pactl` — aucune exécution réelle),
`/etc/os-release` lu, sous-processus `python3 -m main` (sockets, `/ping`, SIGTERM
code 0, nettoyage), abonnement `events.js` (`subscribeRc`/`subscribeRcUi`) sans
erreur de connexion.

## À valider en réel sur la pile (téléphone branché, prochain redémarrage)

1. `scripts/run-lan.sh --status` : `rc-service` vivant + les 4 sockets
   `dsprc-ipc`/`dsprcui-ipc`/`dsprc-event`/`dsprcui-event`.
2. `~/.config/O+Connect/devicespace/*_main.log` : plus de `ECONNREFUSED`/`ENOENT`
   sur `/init?scope=5`, `/rc_and_rf_event`, `/get_history_list`, `/set_audio`… ;
   `bridgeManager` log `bind_service` `rc_service_connected` (plus de « retrying »
   dans `neon-bridge`).
3. Écran historique de contrôle à distance : `/get_history_list` répond `[]` puis
   une entrée après un start/stop RC ; `/delete_history_list` vide la liste.
4. Contrôle à distance : les commandes cloud ne fonctionnent toujours pas (pas de
   compte O+/WS cloud) ; `lock_screen`, mute et inhibition de veille sont réels
   côté hôte (`journalctl`/`systemctl status` pour l'inhibiteur).
5. `/send_file` remplit `rc-file-queue.json` sans transfert réel (la couche
   fichiers/agent reste hors périmètre T31).
