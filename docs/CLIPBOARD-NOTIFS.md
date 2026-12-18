# Presse-papiers, notifications/VerificationCode et appels côté dsp-service (T37)

Audit statique du flux PC 16.0.33 ↔ téléphone 17.20.11 (`official/asar/background.js`,
shim `harness/shims/neon-bridge/linux.js`, `src/dsp-service/**`) et correctifs du socle
`dsp-service`. Aucune route ni événement IPC ajouté : 44 routes et 13 `EVENTS` inchangés.

## 1. Attentes du main officiel 16.0.33

`on_topic_received` (`DatabusManager.handleTopicReceived`, `background.js`) ne traite que
deux topics :

| Topic reçu | Handler | Clés exploitées |
|---|---|---|
| `Oplus_MacConnect` | `topicMacReceived` | `switchStatus`, `batteryInfo`, `apInfo`, `http_msg`, `phone_start_mirror`, `VerificationCode`, `DeleteVerificationCode`, `PcClickVerificationCode`, `all_recent_app`, `install_app`, `uninstall_app`, `Notice_*`, `clipboard_data`, `clipboard_state_first_time`, `clipboard_state_active`, `incallui_info` |
| `Oplus_HeySynergy_PcConnect_SyncNotification_Publisher` | `handleNotification` | `SYNERGY_NOTIFICATION_ADD/DELETE/ERROR/UPDATE_RANKING`, `HEYSYNERGY_NOTIFICATION_CURRENT_USERID`, `SYNERGY_NOTIFICATION_USER_CHANGED` |

Conséquences directes :

- un message reçu sur `Oplus_PcConnect` (ou sous le topic de base
  `Oplus_HeySynergy_PcConnect_SyncNotification`) n'atteint **aucun** abonné local de l'UI
  16.0.33, qui n'a créé ses souscriptions que sur `Oplus_MacConnect` et
  `...SyncNotification_Publisher` ;
- le handler `topicMacReceived` fait `JSON.parse(n.value)` pour `VerificationCode`,
  `clipboard_data`, `clipboard_state_*` et `incallui_info` : `value` doit être une
  **chaîne JSON**, pas un objet JSON ;
- `clipboard_data` est transmis tel quel à `neon-bridge.setClipboardData` (T29) qui attend
  un `ClipboardBean` (`{crossdeviceClipboardVersion, source, data:{text:{content, encoding}, …}}`) ;
- `incallui_info` est émis sur l'EventBus du main puis reparsé (`JSON.parse(e)`), donc
  `value` doit aussi être une chaîne JSON de l'objet appel ;
- `VerificationCode` déclenche `createVerificationCodenotification` (T29 : toast natif
  `gdbus`/`notify-send` + action copier) ; `incallui_info` déclenche
  `createIncallNotification`/`notificationShowToast(InCallui, …)`.

## 2. Ce que le téléphone 17.20.11 envoie réellement (APK décompilés)

- **`VerificationCodeScene.getVerificationCode`** (`pcconn`, `wisetransfer.verificationcode`) :
  publie un `DataBusMessage` sur **`Oplus_PcConnect` uniquement**, pas sur
  `Oplus_MacConnect` :
  `{key:"VerificationCode", value:"{\"verification_code\":…,\"message_title\":…,\"sms_content\":…,\"app_name\":…}"}`
  (le champ réel est `app_name`, la doc T22 mentionnait `appName`).
- **`InCallScene.sendIncallInfo`** (`wisetransfer.vdc`) : `incallui_info` n'est **pas**
  publié sur le databus ; le téléphone l'envoie sur le **canal B** (WebSocket Synergy
  17.x) sous forme de `SynergyInfo{info_type:"incallui_info", info_body:<objet JSON>}`
  (`PCSynergyConnection.sendSynergyInfo`), uniquement quand `PCSynergyConnection` est prête.
- **Notifications** : aucun `NotificationListenerService` O+ Connect 17.x (seul
  `IosNotificationListenerService` pour iPhone). Le seul flux « notification » est donc
  `VerificationCode` (code SMS) ; le topic SyncNotification n'a pas de producteur côté
  téléphone 17.x.
- **Presse-papiers** :
  - le main 16.0.33 publie `clipboard_data` (et `clipboard_state_first_time` /
    `clipboard_state_active`) sur `Oplus_MacConnect` via `/publish_message` ;
  - côté 17.x, la nouvelle scène `ClipBoardDataBusScene` utilise `IcdfStatus` (`Init`,
    `Ready`) sur `Oplus_PcConnect`/`Oplus_PadConnect` et échange le contenu via le
    service gRPC ICDF `ClipBoardService` (`ClipBoardServiceImpl`/`ClipBoardConsumerImpl`),
    pas via les clés legacy `clipboard_data`/`clipboard_state_*` ;
  - les clés `clipboard_data`/`clipboard_state_*` restent le contrat 16.0.33 et sont
    désormais pontées/normalisées dans le socle.

## 3. Correctifs implémentés dans `src/dsp-service/**`

### 3.1 Pont databus 17.x → 16.0.33 (`databus.py`)

- `REMOTE_TOPIC_TARGETS` / `local_target_topics()` : un message reçu du téléphone est
  distribué aux abonnés locaux des topics alias, en conservant **le topic attendu par
  l'abonné** dans `databus_callback` :
  - `Oplus_PcConnect` → abonnés `Oplus_PcConnect` + `Oplus_MacConnect` ;
  - topic SyncNotification de base / `_Subscriber` / `_Publisher` → abonnés du groupe
    (dont `...SyncNotification_Publisher`, seul écouté par le main 16.0.33).
- Déduplication : un même message (`device_id`, `topic_message`) reçu sur un topic alias
  différent sous 2 s est ignoré (évite les doubles `VerificationCode`/notifications quand
  un téléphone publie sur `Oplus_PcConnect` **et** `Oplus_MacConnect`).
- `normalize_remote_message()` : pour `VerificationCode`, `DeleteVerificationCode`,
  `PcClickVerificationCode`, `clipboard_data`, `clipboard_data_state`,
  `clipboard_state_first_time`, `clipboard_state_active`, `incallui_info` et les clés
  `SYNERGY_NOTIFICATION_*`, un `value` objet/liste est sérialisé en chaîne JSON compacte
  (`DataBusMessage.value` officiel = `String`). Pour `VerificationCode`, `app_name`
  (APK 17.x) et `appName` (doc T22/T29) sont tous deux présents.
- `_remember_databus_state()` accepte aussi un `switchStatus` reçu sur `Oplus_PcConnect`
  et le rejoue sous `Oplus_MacConnect`.

### 3.2 Relais canal B `incallui_info` (`engine/__init__.py`)

`DspEngine._on_synergy_info` détecte `info_type == "incallui_info"` et reconstruit le
`DataBusMessage` attendu par le main 16.0.33 :

```json
{"key":"incallui_info","value":"{\"callerDisplayName\":…,\"number\":…,\"callState\":…}"}
```

puis l'émet via `on_event("databus", {"topic":"Oplus_MacConnect", "msg":…, "device_id":…})`.
Le socle le délivre sur `databus_callback` (alias + `device_id` du device connecté), ce
qui déclenche `receiveIncalluiInfo` puis le toast d'appel T29.

### 3.3 Formats et compatibilité

- `VerificationCode` : `value` JSON string
  `{"verification_code","message_title","sms_content","app_name","appName"}`.
- `clipboard_data` : `value` JSON string du `ClipboardBean`
  `{crossdeviceClipboardVersion, source, data:{text:{content,encoding},html,…}}`.
- `clipboard_state_first_time` / `clipboard_state_active` : `value` JSON string
  `{crossdeviceClipboardVersion, source, state}` ; le main 16.0.33 en dérive
  `Notice_ClipBoard` et l'état `syncPhoneClipboard.enabled`.
- `incallui_info` : `value` JSON string de l'objet appel (`id`, `callerDisplayName`,
  `number`, `callState`, `have_active_call`, `photo`, …).

## 4. Limites connues (hors périmètre socle)

- Le presse-papiers **17.x nouvelle génération** (ICDF gRPC `ClipBoardService` +
  `IcdfStatus`) n'est pas parlé par l'app Windows 16.0.33 ; le socle dsp ne transporte que
  le databus legacy `clipboard_data`/`clipboard_state_*`. Une synchro réelle avec le
  firmware 17.x nécessiterait un pont ICDF (hors périmètre T37) ou que le téléphone
  republie le `ClipboardBean` legacy.
- `incallui_info` côté 17.x n'arrive que si le canal B (`wss://<PC>:8080`, T25) est
  connecté ; le databus legacy reste supporté s'il est émis.
- Notifications 17.x : seul `VerificationCode` existe ; `SYNERGY_NOTIFICATION_ADD`
  n'est produit par aucun service du téléphone 17.x.

## 5. Vérifications

- `python3 src/dsp-service/selftest.py` : tests ajoutés pour alias
  `Oplus_PcConnect → Oplus_MacConnect`, `VerificationCode` (objet → chaîne, `app_name`/
  `appName`), déduplication Pc/Mac, `clipboard_data` (ClipboardBean), `clipboard_state_active`
  et alias SyncNotification → Publisher.
- `python3 src/dsp-service/engine/selftest.py` : test ajouté
  `SynergyInfo{incallui_info}` → `on_event("databus")` sur `Oplus_MacConnect` avec
  `DataBusMessage{key:"incallui_info", value:<JSON string>}`.
- Suites existantes inchangées : route count 44, `EVENTS` 13,
  `check_synergy_wss` et tests B14/B15/T33/T28 verts.
