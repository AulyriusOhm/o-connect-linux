# AUTH-CONNEXION-17 — demande d'autorisation PC↔téléphone 17.x (T41)

Tâche T41 (reverse statique + correctif, sans téléphone branché). Objectif : quand un
téléphone 17.x demande la connexion (« Appuyez sur Autoriser sur votre PC »), le PC
doit remonter une demande `onConnectRequested` à l'UI et **ne pas terminer le
handshake SCP** avant `/accept_connection` (ou fermer sur `/reject_connection`).

Sources :

| Source | Chemin | Usage |
|---|---|---|
| AccessoryFramework 17.101.13 (`com.heytap.accessory`, versionCode 171010013) | `apks17/AccessoryFramework.apk` + jadx `/tmp/t41_jadx/af/sources/**` | couche PantaConnect : découverte LAN/SDP, agent, `ConnectionLifecycleCallback`, `Agent.acceptConnection`/`rejectConnection` |
| OPSynergy 17.20.11 (`com.oplus.linker`, versionCode 170200011) | `apks17/OPSynergy.apk` + jadx `/tmp/t41_jadx/opsyn/sources/**` | UI téléphone (`ComputerLinkFragmentOnPhone`, `DeviceConnectPreferenceFragment`) et chaîne PantaConnect |
| PC Windows 16.0.33 | `official/asar/background.js`, `official/asar/js/671.98c7963d.js`, `js/chunk-common.c5d81261.js` | consommation réelle de `connect_callback` et appels `/accept_connection` / `/reject_connection` |
| Socle Linux | `src/dsp-service/engine/scp.py`, `engine/__init__.py`, `main.py`, `config.py` | implémentation et tests |

> Les dossiers `/tmp/t41_jadx/**` sont éphémères ; les classes, méthodes et chaînes
> citées ci-dessous sont recopiées ici.

---

## 1. Verdict du reverse

### 1.1 Côté téléphone (AccessoryFramework 17.101.13)

1. **Découverte LAN/SDP** — `com.oplus.pantaconnect.discovery.lanprovider.advertise.b`
   (décompilé `LanAdvertiser`, méthode `e(tk.g)`, byte-code dex `classes*.dex`) traite
   les paquets SDP entrants :
   - `QUERY` → construit `AnnouncePacket` et répond en unicast (et peut faire un
     « reverse connect » TCP vers le port 10150 du PC) ;
   - `SENSELESS` → crée `qk.c` (`AfterSenselessOptions`: `remoteProtocolDeviceId`,
     `remoteAccountDigest`, `localDeviceName`, `deviceType`), notifie les écouteurs
     `qk.d.f(qk.c)`, puis renvoie un `SenselessAckPacket` en unicast ;
   - `GOODBYE` → notifie `qk.d.d(qk.a)`.

   Ces paquets ne portent **pas** la décision d'autorisation : ce sont les annonces et
   sondes de découverte (`docs/REVERSE-LAN-16.md`).

   Côté scanneur (`com.oplus.pantaconnect.discovery.lanprovider.scan.c.e`), la
   réception d'un `ANNOUNCE` appelle d'abord `AnnouncePacket.nativePackAnnounce`
   (JNI `libcpkit.so`) puis `remoteProtocolDeviceId` : le `protocolDeviceId` parsé doit
   faire **exactement 6 octets** (`discovery.model.i0.a`, ex. `PDID: 9F0928687F48`).
   En cas de succès, `scan.c.e` logue `LanDiscover: onDiscoveredResult name=…,
   address=…`, remplit le cache `x0(ip, CSP, PDID, deviceType, accountDigest, DN,
   transport)` et notifie les écouteurs `zj.e.f(zj.j)` ; il **n'ouvre pas SCP** de
   lui-même. La connexion n'est déclenchée que par l'action utilisateur
   (`PTCWrapper.doConnectDevice` → `ConnectionImpl.connect` →
   `ConnectionServiceClientsImpl.requestConnection` →
   `AppIpc.remoteRequest(RequestScope.CONNECTION, "requestGlobalDeviceConnection")`
   → AccessoryFramework `connection.processor.j0`
   `DeviceConnectionProcessors$RequestGlobalDeviceConnectionProcessor` →
   `ConnectionCoordinator`). Si le téléphone reçoit l'ANNOUNCE mais n'ouvre aucun SCP
   après « Se connecter », vérifier les logs `LanDiscover`/`PTCWrapper`/`ApiPtcLog`
   et les champs `DisplayDevice`/`GlobalDeviceConnectOptions` avant d'incriminer SCP.
2. **Demande de connexion** — la décision passe par le SDK PantaConnect :
   - `com.oplus.pantaconnect.sdk.Agent` expose `requestConnection()`,
     `acceptConnection()`, `rejectConnection()` ;
   - `com.oplus.pantaconnect.sdk.internal.connection.ConnectionLifecycleCallback`
     définit `onConnectionInitiated(Agent)` ; `DeviceDiscovery` / `ServiceDiscovery`
     délivrent les événements internes `"onConnectionInitiated"` ;
   - `com.oplus.pantaconnect.sdk.impl.ConnectionClientsImpl` envoie les requêtes IPC
     `AppIpc.remoteRequest(RequestScope.DISCOVERY, "acceptConnection" | "rejectConnection" | "requestConnection", ...)`.
3. **UI téléphone** — l'écran « Appuyez sur Autoriser sur votre PC » est porté par
   `com.oplus.linker.synergy.ui.fragment` (`DeviceConnectPreferenceFragment`,
   `ComputerLinkFragmentOnPhone`) ; la chaîne déclenche la requête PantaConnect puis
   attend la confirmation côté PC.

Conséquence Linux : le téléphone **initie SCP** (hello → fiche/SYNC → ver → salt →
key change → OOBKEY_FINISHED → SYNC_SECURE), et le PC n'a pas de SDK PantaConnect
natif pour lui notifier `onConnectionInitiated`. Le premier point de rendez-vous
observable côté PC est le **premier SYNC SCP** (`08 01 12`, fiche d'appairage) ; c'est
là que le moteur doit suspendre le handshake et demander l'autorisation à l'UI.

### 1.2 Côté PC Windows 16.0.33

- `background.js` (module principal) écoute `connect_callback` et relaie
  `i.a.emit(GET_CONNECT_CB_EVENT, e)` ; si `e.event === "onConnectRequested"`, il
  ouvre la fenêtre de confirmation (`pe(e)` si la fenêtre principale n'a pas le focus)
  et journalise `onConnectRequested: ...`.
- Le renderer `js/671.98c7963d.js` traite `onConnectRequested` en ouvrant
  `ConnectMainDialog` (`setShowConnectMainDialog(true)`), puis au clic « Autoriser » :
  - `GET /accept_connection?scope=1&params=<base64(JSON)>` avec
    `{connect_type, device_id, device_address}` ; le renderer attend la réponse puis
    ferme le panneau ;
  - au clic « Refuser » : `GET /reject_connection?scope=1&params=<base64(JSON)>` avec
    les mêmes champs ;
  - le panneau se ferme automatiquement après 20 s (`setTimeout` → `/reject_connection`).
- Le payload `data` de `onConnectRequested` doit donc porter au minimum :
  `device_id`, `device_name`, `device_type`, `device_address`, `connect_type`,
  `is_same_account`, `lan_ip`.

---

## 2. Correctif Linux (T41)

### 2.1 `engine/scp.py` — retenue du premier SYNC

- `ScpResponder.__init__(..., require_authorization=False, on_connect_request=None)`.
- Quand `require_authorization` est actif et qu'un paquet corps `08 01 12` (SYNC)
  arrive avant toute autorisation :
  - le SYNC est mémorisé dans `session.state["pending_sync"]` et la fiche est notée
    (`_note_fiche`) ;
  - `on_connect_request(session, fiche)` est appelé **une seule fois** ;
  - aucune réponse SYNC n'est envoyée tant que `authorize_session(session)` n'est pas
    appelé ; `reject_session(session)` ferme la session SCP.
- Le **hello** (corps commençant par `0x12`) reste servi même avant acceptation ; sans
  cela le téléphone attendrait la réponse au hello sans jamais envoyer son SYNC
  (`fc2af93`, correctif d'intégration master). Les autres paquets sont ignorés tant
  que la session n'est pas autorisée.
- `authorize_session(session)` marque `authorized=True`, retire `pending_sync` et
  rejoue la réponse SYNC via `_reply_for` + `session.send` (le handshake reprend au
  paquet suivant, `ver`).
- `_reply_for` ne rejoue `_note_fiche` que si `fiche` n'est pas déjà en état.

Le comportement par défaut (`require_authorization=False`) est inchangé pour les
appels directs de `DspEngine`/`ScpResponder` (tests et outils).

### 2.2 `engine/__init__.py` — demande et file d'attente

- `DspEngine.__init__(..., connect_auth: bool = False)` ; en mode service réel,
  `config.CONNECT_AUTH` vaut **True par défaut** (`DSP_CONNECT_AUTH=0` pour
  désactiver explicitement).
- `_on_scp_connect_request(session, fiche)` :
  - retrouve le device par IP dans `self._devices` (sinon `device_id` vide) ;
  - construit `data = {device_id, device_name, device_type, device_address,
    is_same_account, connect_type, lan_ip}` ;
  - stocke la session dans `_pending_connections` et émet
    `on_event("connect", {"event": "onConnectRequested", "data": data})` ;
  - `is_same_account` lit `DSP_SAME_ACCOUNT` (défaut `0` → `false`), `connect_type`
    lit `DSP_CONNECT_TYPE` (défaut `8`).
- `pending_connections()` liste les demandes encore en attente (sessions fermées
  purgées).
- `accept_connection(params)` / `reject_connection(params)` :
  - sélection par `device_id`, puis `device_address`/`ip`, puis résolution du device
    via `_find_device_entry` (adresse IP) pour couvrir un `onConnectRequested` dont
    `device_id` serait vide avant découverte complète ; une sélection vide prend la
    première demande ;
  - `accept_connection` appelle `ScpResponder.authorize_session` et retourne
    `{accepted, device_id, device_address}` ; `reject_connection` appelle
    `reject_session` et retourne `{rejected, device_id, device_address}`.
- Nettoyage : `disconnect()` ferme/refuse aussi les demandes en attente dont l'IP ou
  le `device_id` correspond ; `stop()` vide `_pending_connections`.

### 2.3 `main.py` / `config.py` — routes IPC existantes branchées

- `config.CONNECT_AUTH = os.environ.get("DSP_CONNECT_AUTH", "1") != "0"`.
- `create_engine()` transmet `connect_auth=settings.CONNECT_AUTH` à `DspEngine`
  (le repli `LocalEngine` n'est pas modifié).
- `DspService.reject_connection` / `accept_connection` restent des routes
  `GET|POST /reject_connection`, `/accept_connection` (déjà dans `ENDPOINTS` et
  `ROUTES`), journalisent l'action et appellent désormais le moteur via
  `_engine_call("reject_connection"|"accept_connection", params)`. La réponse HTTP
  reste `{status:200, data:{}, msg:""}` pour le renderer.

Aucune route, aucun événement du vocabulaire `EVENTS` (13 noms) et aucun selftest
existant n'est supprimé ou renommé.

---

## 3. Preuves exécutées (sans téléphone)

| Suite | Résultat (master après intégration T41) |
|---|---|
| `python3 src/dsp-service/engine/selftest.py` | **246/246 OK** (dont +4 vérifs T41) |
| `python3 src/dsp-service/selftest.py` | **136/136 OK** (assertions d'intégration T41 étendues) |
| `python3 src/dsp-service/selftest_filetransfer.py` | **96/96 OK** |
| `python3 src/rc-service/selftest.py` | **68/68 OK** |
| `source scripts/oc_gst_env.sh && python3 src/cast-service/ipc/selftest.py` | **52/52 OK** |
| `source scripts/oc_gst_env.sh && python3 src/cast-service/selftest_e2e.py` | **47/47 OK** |
| `node harness/shims/neon-bridge/selftest.js` | **215/215 OK** |

Détail des nouvelles vérifications `engine/selftest.py` (section « autorisation de
connexion 17.x (T41) ») :

1. `FakePhone.scp_handshake(..., auth_hook=...)` : le premier SYNC reste sans réponse
   (`fiche_pending=True`), l'événement `connect/onConnectRequested` est émis,
   `accept_connection({device_address:"127.0.0.1", connect_type:8})` débloque le
   SYNC et le handshake va jusqu'à `SYNC_SECURE` ;
2. le payload `onConnectRequested` porte `device_name=CPH2791`,
   `device_address=127.0.0.1`, `device_type=8`, `connect_type=8` ;
3. `pending_connections()` liste la demande pendant l'attente puis est vide après
   accept ;
4. `reject_connection` sur une seconde session ferme le socket SCP (EOF côté
   téléphone) et vide la file d'attente.

`dsp-service/selftest.py` vérifie en plus que `/accept_connection` et
`/reject_connection` transmettent bien au moteur (`fake.accept_calls` /
`fake.reject_calls`) tout en conservant le contrat de réponse `200 {data:{}}`.

---

## 4. État réel observé (téléphone CPH2791, OPSynergy 17.20.11)

Contexte transmis par `@lead` après rebranchement du téléphone :

- `tél 192.168.1.18`, PC `192.168.1.29` ;
- le téléphone émet ses `QUERY` SDP à 1 Hz depuis le port source UDP 10151 ;
- le PC répond `ANNOUNCE` en unicast vers `192.168.1.18:10151` (correctif T42) ;
- le téléphone n'ouvre ensuite **aucun SCP** et `DeepPurple` reste « Non connecté »
  dans sa liste.

La branche autorisation T41 n'est donc pas encore atteinte en réel. Pistes de reverse
(détaillées §1.1) : si `LanDiscover: onDiscoveredResult` n'apparaît pas dans les logs
téléphone, le `nativePackAnnounce` rejette l'ANNOUNCE (vérifier `PDID`/champs) ; s'il
apparaît, le blocage est en aval de la découverte, dans le flux
`PTCWrapper.doConnectDevice` → `requestGlobalDeviceConnection` →
`ConnectionCoordinator` (et non dans SCP).

---

## 5. Reste à valider avec le téléphone réel (CPH2791 17.20.11 / O+ 17.x)

1. **Déclenchement de la demande** : lancer la pile réelle, puis « Se connecter » sur
   le téléphone. Vérifier dans `dsp-service.log` l'arrivée du SCP (`[scp] fiche …`)
   puis `connect_callback onConnectRequested device=… addr=…` et l'ouverture du
   panneau de confirmation dans l'UI Linux ; vérifier que le téléphone affiche bien
   « Appuyez sur Autoriser sur votre PC » pendant l'attente.
2. **Acceptation** : cliquer Autoriser dans l'UI → `/accept_connection` →
   `handshake SCP libéré` → le téléphone doit poursuivre `ver/salt/key change/
   OOBKEY_FINISHED/SYNC_SECURE`, puis EPI/TL et `onConnected`. Confirmer que le
   téléphone ne reste pas bloqué sur l'écran d'autorisation.
3. **Refus / timeout 20 s** : cliquer Refuser (ou laisser expirer le panneau) →
   `/reject_connection` → session SCP fermée côté téléphone, pas de boucle de
   reconnexion ni de crash UI.
4. **Identité de l'appareil** : vérifier la valeur réelle de `device_id` dans
   `onConnectRequested`. Tant que la découverte SDP 17.x ne remplit pas le PDID
   (travail T42 sur `docs/REVERSE-LAN-16.md`/`sdp.py`), le moteur émet
   `device_id=""` et s'appuie sur `device_address` ; à confirmer avec le téléphone
   (et vérifier que le renderer Linux transmet bien les deux champs à
   `/accept_connection`).
5. **Connexion sans confirmation** : si le téléphone / les réglages O+ Connect
   attendent une connexion automatique sans écran d'autorisation (même compte,
   appairage déjà accepté, ou prompt désactivé), `DSP_CONNECT_AUTH=1` forcera quand
   même un `onConnectRequested`. À trancher en réel : soit l'UI accepte
   automatiquement selon le réglage, soit on expose un contournement
   (`DSP_CONNECT_AUTH=0`) validé sur la pile. Le comportement actuel est volontaire :
   ne jamais laisser passer un SYNC SCP sans autorisation explicite.
6. **Après accept** : rejouer un démarrage miroir (`/start_mirror`) et un transfert
   de fichiers pour confirmer que le canal B/EPI/TL issu de ce handshake autorisé
   reste opérationnel (mêmes preuves que `docs/START-MIRROR-17.md` et
   `docs/FILE-TRANSFER.md`).
