# neon-bridge — shim Linux (JS pur)

Remplace `resources/neon-bridge/index.node` (N-API Windows, PE32+) sous Linux.
Contrat : `docs/CONTRATS-DSP.md` §1 et §3, `docs/NATIFS-CONTRATS.md` §2.3.

Câblage (T4 / `harness-main.js`) : dans `Module._extensions['.node']`, charger
`harness/shims/neon-bridge/index.js` à la place de
`harness/stubs/neon-bridge/index.js` pour `neon-bridge/index.node`.
Le module exporte directement l'objet API (`require(...)` → objet méthode),
comme le `.node` d'origine (module webpack 1024 → module 8 `default`).

## Fichiers

| Fichier | Rôle |
|---|---|
| `index.js` | API : `subscribe*`, `unsubscribe*`, méthodes Linux réelles, Proxy de repli |
| `events.js` | clients Unix ligne-JSON (`{event, msg}`), parsing, routage, reconnexion backoff + ré-abonnement |
| `linux.js` | implémentations Linux (système, pactl, registre JSON, notifications no-op, nmcli/iw, `/proc`, disque) |
| `selftest.js` | faux serveurs Unix + vérifications (`node harness/shims/neon-bridge/selftest.js`) |

## Sockets d'événements

Chemins lus dynamiquement dans l'environnement à chaque connexion (défauts du contrat) :

| Kind | Variable | Défaut | `subscribe*` |
|---|---|---|---|
| dsp | `DSP_EVENT_SOCKET` | `/tmp/oplus-dsp-event` | `subscribe(id, cb)` |
| cast | `CAST_EVENT_SOCKET` | `/tmp/oplus-cast-event` | `subscribeCast(id, cb)` |
| ex | `EX_EVENT_SOCKET` | `/tmp/oplus-ex-event` | `subscribeEx(id, cb)` |
| rc | `RC_EVENT_SOCKET` | `/tmp/dsprc-event` | `subscribeRc(id, cb)` |
| rcui | `RCUI_EVENT_SOCKET` | `/tmp/dsprcui-event` | `subscribeRcUi(id, cb)` |

Une seule connexion par socket, partagée par tous les abonnements. Socket absent =
tentatives silencieuses avec backoff exponentiel (200 ms → 5 s max, timers/sockets
`unref()`), jamais de crash. Les abonnements restent en mémoire : après reconnexion,
les callbacks sont immédiatement réactifs. Un serveur qui attendrait une ligne
d'abonnement explicite peut être servi avec `NEON_BRIDGE_SEND_SUBSCRIBE=1`
(`{"action":"subscribe","event_id":id}\n`).

## Format délivré aux callbacks (dérivé de `official/asar/background.js` 16.0.33)

Ligne socket : `{"event":"<nom>","msg":"<JSON en chaîne>"}` (double encodage).
Le shim adapte pour que chaque callback officiel reçoive **ce qu'il parse** :

- `subscribeCast("cast_callback", cb)` : `cb` reçoit la **ligne complète** (chaîne),
  `JSON.parse(s)` → `{event: "onCastSuccess", msg: "<json>"}` puis `JSON.parse(msg)`.
- `subscribe(...)` (dsp) : `cb` reçoit le **payload** (chaîne JSON) :
  - `databus_callback` → `{"event":"on_topic_received","topic_name":…,"topic_message":"<json>"}`
    (ou `on_register_app_result`, `on_dbs_status_result`, `databus_callback_enable`).
    Tolérance : un corps `{"topic":…,"msg":…}` ou un événement interne
    `on_topic_received` est normalisé de la même façon ; alias `databus` accepté.
  - `onAgentFound` : device normalisé pour le renderer
    (`protcol_device_id`, `device_name`, `is_same_account`, `connect_address`,
    `device_type`) à partir de `deviceId/deviceName/isSameAccount/ip/deviceType`.
    Alias `agent_found` accepté.
  - `onAgentLost` : `{protcol_device_id,…}` (depuis `deviceId`/`device_id`). Alias `agent_lost`.
  - `onPeerDeviceInfoChanged` : `{batteryInfo:"<json>",…}` (synthétisé depuis
    `batteryLevel`/`batteryCharging` si absent). Alias `peer_info`.
  - `onNetworkChange` : `{network_status:…}` (depuis `status`/`state` si besoin).
  - `bind_service` : `{status:…}`.
  - `child_process_callback` : accepte `{event:"child_process_callback",msg:"{\"event\":\"OnChildProcessExit\",\"data\":{…}}"}`
    **et** la forme non double-encodée `{event:"OnChildProcessExit",data:{status,pid}}`
    (ligne brute livrée).
  - `onLogBroadcast`, `account_status`, `ptc_exit`, `connect_callback`,
    `usb_state_callback`, `*_device_name_change_callback`, `onPeer*StateChanged` :
    payload JSON livré tel quel.
- `subscribeRc` / `subscribeRcUi` : si l'événement est l'id abonné, `msg` est livré
  (ex. `"[remote_control] message"` ou `{"event":"OnRCStateChange",…}`) ; sinon
  l'événement interne est normalisé en `{"event":<ev>,…}` et diffusé aux abonnés.
- `subscribeEx` : même logique que `cast`.

## Méthodes

- Réelles : `initLog`, `GetSystemInfo` (`/etc/os-release`, `/sys/class/dmi/id`,
  `/etc/machine-id`), `isSupportedWindows` (`false`), `GetSystemPowerInfo`
  (`/sys/class/power_supply`), `wifiInformation` (`nmcli`/`iwgetid`/`iw`),
  `checkLocalNetwork` / `registerNetworkPermissionCallback` (accordé),
  `ReadRegistry`/`WriteRegistry`/`EnumerateRegistrySubkeys` (fichier JSON
  `~/.config/O+Connect/neon-bridge-registry.json`, surchargeable
  `NEON_BRIDGE_REGISTRY_PATH` ; `MachineGuid` → `/etc/machine-id`),
  `StartMonitorPackagesRegistry`/`StopMonitorPackagesRegistry`,
  `DeleteCurrentUserRegistAutoRun`, `find_processes_by_name` (`/proc`),
  `checkProcessesRunning`, `ShellExecuteEx` (`-1223`), `QueryServiceStatus`
  (`{state:"running"}`), `get_volume_free_space` (`statfsSync`/`df`),
  audio `pactl` (`get/setSystemVolume`, `get/setSystemMute`,
  `store/restoreVolumeSnapshot`, `listAudioDevices`), `play_mp3`/`playAudioFile`
  (ffplay/mpg123/paplay), notifications/permissions no-op (callbacks accordés),
  `openNotificationCenter` (Promise `"error"`), `uploadLoggerFile` (Promise),
  `getAgentState` (`"disconnected"`), `registerAgentCallback`, `createAgent`/
  `connectAgent`/`reSetAgent`/`sendMsg`/`create/connectAgent`, presse-papier
  (lecture `getClipboardCopyFilePaths` → `{"filename":""}`, écriture best-effort
  `wl-copy`/`xclip`/`xsel`).
- Le reste des méthodes connues (drag & drop, File Provider, oshare, recherche
  de fichiers…) : Proxy de repli qui journalise `BRIDGE_ACCESS <nom>` sur stderr
  (une fois par nom) et renvoie une valeur inoffensive appelable/awaitable.
  Aucune méthode ne lève : chaque implémentation est ceinturée.

## Vérification

```console
node harness/shims/neon-bridge/selftest.js   # SELFTEST OK (…)
```
