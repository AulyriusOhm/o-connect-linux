# Revue de code — bogues relevés (20/12/2026)

## État des correctifs (même jour)

| Bogue | État |
| --- | --- |
| C1 `/stop_all_cast` 400 | **Corrigé** (`decode_params` accepte toute valeur JSON ; +2 contrôles selftest) |
| C2.1 faux échec FAILED | **Corrigé** (échec confirmé après 5 s sans trame, annulé si ICE revient) |
| C2.2 chaîne d'erreur perdue | **Instrumenté** (`_handle_error` journalise la sortie sur `disconnected`) — à reproduire avec le tél |
| M1 updater | **Corrigé** (`http://` hors boucle locale refusé ; copie root + `sha256sum -c` sous pkexec ; 297/297) |
| M2 journaux | **Corrigé** (rotation `run-lan.sh` à `OC_LAN_LOG_MAX_MB`, défaut 20 ; heartbeat 1 ligne/min) |
| M3 /24 | **Corrigé** (préfixe réel via `ip -j addr`, repli /24) |
| M4 démarrage partiel | **Corrigé** (`stop()` complet avant de remonter l'échec) |
| M5 STUN | **Corrigé** (défaut vide) |
| M6 auto-accept | inchangé (choix produit : `OC_LAN_AUTO_ACCEPT=0` pour désactiver) |
| **M7 canal B jamais démarré** | **Corrigé** — nouveau : certificat TLS du wss cherché dans `/tmp` (volatile), jamais généré → `wss non démarré`, `start_mirror non envoyé` ×4 dans la session. Désormais `${XDG_STATE_HOME:-~/.local/state}/oconnect/synergy_{cert,key}.pem`, repli `/tmp`, paire auto-signée générée si absente ; contrôle 8080 = avertissement dans run-lan |
| m5/m6 journaux harnais sous /opt | **Corrigé** (dossier inscriptible choisi automatiquement) |
| m7 backoff KMS | **Corrigé** (1→2→4→8→10) |
| m8 env non numériques | **Corrigé** (`_env_int`/`_env_float` partout) |
| m9 frappe perdue | **Corrigé** (journalisée au lieu d'un retour muet) |
| m10 `--stop` sans kill -9 | **Corrigé** |
| m14 QueueFull | **Corrigé** |
| m1-m4, m10 (courses daemon), m11-m13, m15-m17 | **Corrigés le 22/12** (voir « Correctif du 22/12 — 2e passe » ci-dessous) |

Fichiers reportés sous `/opt/oconnect` (patch temporaire, écrasé au prochain RPM) et pile redémarrée : 7236 **et 8080** en écoute, aucun traceback.

## Deuxième passe — retours du test réel (20/12 soir, tél 192.168.42.59)

| Symptôme | Cause trouvée | État |
| --- | --- | --- |
| **Batterie** : affichée à la connexion puis plus jamais mise à jour | Le 17.x n'envoie `batteryInfo` sur le databus qu'à la connexion ; les mises à jour arrivent dans des trames TL `DataSyncMessage` module **15001** (`{"device_screen_status":…,"batteryInfo":{"batteryLevel":…}}`) que `epi._databus()` ignorait (seul `dbs_msg_payload` était traité) | **Corrigé** : `epi._data_sync()` rejoue `batteryInfo` sur `Oplus_MacConnect` (format natif `type_from/batteryLevel/batteryCharging/deviceId`) et met à jour le modèle device (`peer_info`). Tests engine 297/297 |
| **Clavier PC→tél inopérant**, **clavier tél jamais rendu après un cast** | 1) `input_service` (KMS cast) était armé à **chaque connexion** (`_on_session_ready`) : le téléphone passait en mode saisie PC sans cast. 2) À l'arrêt du cast, le téléphone fermait le socket KMS pour reprendre son clavier, et `_on_kms_event(disconnected)` **ré-armait aussitôt** `input_service` tant qu'une session TL vivait → clavier resté capturé. 3) Le PC n'envoyait jamais l'arrêt du cast à dsp-service (`mirage_stop`/stop trigger inexistant). 4) Au 20:31 le téléphone n'a pas ouvert le socket KMS cast (abonnement `Oplus_Cast` pas encore là / armement perdu) et rien ne ré-essayait. 5) Texte tapé sans socket KMS tombait en `KmsNotConnected` avalé (pas de repli `key_events`). | **Corrigé** : `CastState.cast_active` ; KMS armé **au démarrage du cast** (`_trigger_cast`) et plus à la connexion ; reprise conditionnée à `cast_active` (+ `DSP_KMS_REARM_MAX` tentatives, backoff 2→4→8→10 s) ; `cast-service` écrit `{"event":"stop_mirror"}` à chaque fin de session (`CastSession.end` → `synergy_trigger.notify_stop_mirror`) → `DspEngine._on_cast_stop` ferme les liens KMS (`KmsInputServer.close_links`) et annule la reprise ; renvoi d'`input_service` à l'annonce d'abonnement (`_on_kms_sub_retrigger`) si cast actif ; texte sans socket en repli IME `key_events` (`mode="auto"`) |
| **Fichiers** non fonctionnels | 1) L'explorateur de fichiers de l'UI appelle le shim `sendMsg(api=file.root / file.category.query / file.recently.list / app.permissions)` : **non implémenté** (`sendMsg` est un log no-op, aucun protocole CrossFile). 2) Le transfert `file_transfer` passe par le **canal B wss 8080** que le 17.x n'ouvre jamais dans cette pile (découverte ONet/OAF non implémentée + TLS auto-signé refusé par un tél stock, cf. FILE-TRANSFER.md), ou par **ICDF gRPC** `FileService` (canal OAF 104, non implémenté). | **Bloqué — non corrigeable localement sans implémenter ICDF/CrossFile** (hors correctif court). Diagnostic documenté (docs/FILE-TRANSFER.md, icdf_proto.md). |
| **Presse-papiers** non fonctionnel | PC→tél : l'UI publie bien `clipboard_data` sur `Oplus_MacConnect` (vérifié dans les logs 19:11:17 et 20:47:25, `1 destinataire`) ; le tél 17.x n'utilise plus le databus legacy pour le clipboard (scène `ClipBoardDataBusScene` + **ICDF gRPC `ClipBoardService`**). Tél→PC : aucune publication `clipboard_data` du téléphone pendant les sessions. | **Bloqué — dépend du pont ICDF** (limite connue docs/CLIPBOARD-NOTIFS.md §4). |

Notes : téléphone = 17.x (`switchStatus` reçu : `OPverionCode` 170200011), `crossdeviceClipboardVersion` 1200. Pile relancée à 20:53 avec les correctifs (0 traceback, 8080/7236 en écoute). Tests : engine 297/297 (dont 7 nouveaux : batterie 15001 ×3, arrêt cast KMS ×4), dsp 156/156, cast ipc 54/54, media OK, odmf 118/118, rc 68/68, updater 297/297.

**Suite reverse (Ghidra 12.2) — voir `docs/ghidra-17/README.md`** : l'officiel
17.100.10 décompilé (`resources/neon-bridge/index.node`, 24 fonctions) confirme
que fichiers et presse-papiers passent désormais par **OAF/ICDF** (agents
`app:oshare.win.agent`, `app:fileservice`, `app:clipboardservice`, canal 104) et
non par le databus seul. Le protocole **Capex** (échange de profils OAF de
l'AccessoryFramework, transporté dans EPI type 0 tag `0x08`) est décodé :
`epi.py` décode requêtes/réponses (`capex_decode`), construit une réponse
conforme (`capex_response`, profils via `DSP_CAPEX_PROFILES`, vide = « 0
service » comme avant) et journalise le corps complet (512 o.). Un Capex-probe
ciblé (`CAPEX_PROBE_BODY` dans `~/.config/oconnect/env`) demande au tél son profil
`app:fileservice` pour relever les vrais agentId/version/role/timeout. Tests
engine 300/300. Prochaine étape = annoncer les profils OAF + connexion
agent/canal ICDF (gros chantier).

---

Revue directe (délégation à des sous-agents bloquée par la politique de session).
Méthode : analyse statique (pyflakes, shellcheck — tous deux propres), lecture
intégrale des fichiers à risque, puis **confrontation aux journaux réels** de la
session de test du 20/12 (téléphone `192.168.42.16`, pile installée par RPM).

Légende : **[réel]** observé dans les journaux de la session ; **[code]** prouvé par
lecture du code ; **[mixte]** les deux.

---

## CRITIQUES

### C1. `/stop_all_cast` de l'UI officielle répond 400 — impossible d'arrêter le miroir depuis l'UI  **[réel]**
`src/cast-service/ipc/http_server.py:60-90` — `decode_params` ne renvoie que les
objets JSON. L'UI 16.0.33 envoie `params = base64(JSON.stringify(""))` (=`IiI=`)
pour `/stop_all_cast` : `json.loads(b'""')` → chaîne → `isinstance(value, dict)`
faux → `HttpError(400, "params n'est pas un objet JSON: b'\"\"'")`. La route
n'est jamais atteinte.

Journal (`cast-service.log` L639-642, 766, 773-775) : **8× `-> 400`** en une minute,
l'utilisateur a fini par arrêter depuis le téléphone (`REMOTE_DISCONNECT`).

Les jumeaux `dsp-service/ipc/http_server.py:63-95` et `rc-service/ipc/http_server.py:61-88`
(`decode_params -> Any`) acceptent n'importe quel JSON : seul cast-service est
restrictif. Correctif : accepter toute valeur JSON (ou au minimum `""`/`null`/liste)
dans la version cast-service.

### C2. « Échec WebRTC » déclaré pendant que la vidéo circule, et aucune reprise  **[réel + code]**
`src/cast-service/media/session.py:546-552` — `_on_connection_state` appelle
`_fail()` dès que `connection-state == FAILED`. `webrtcbin` passe en FAILED dès
qu'**un** flux ICE échoue (ici le flux audio jamais négocié, ~25-28 s = délai
d'échec libnice) alors que la vidéo est à 30 fps / 4,9 Mbps.

Journal L295-301 : `frames=484 fps=32 bitrate=4922kbps` → `ice-connection-state: 4`
→ `ERROR connexion WebRTC en échec` → puis `frames=629, 774, 884` (la vidéo
continue) → `fps=0.0` à 19:13:02 (figée) → plus rien jusqu'à un `/stop_mirror`
manuel à 19:14:03. Deuxième occurrence L462-464 (24 s après l'ouverture).

**Deux défauts distincts :**
1. Fausse défaillance : il faut vérifier la progression des frames (`_frames`/fenêtre)
   avant de déclarer l'échec, ou ignorer l'échec d'un flux sans branche attachée.
2. Chaîne d'erreur non aboutie : `_fail` → `_dispatch(on_error)` →
   `CastSession._on_error` → `SignalingServer.call_soon(_handle_error)`
   (`odmf/signaling.py:541-547`). Aucune trace de `_handle_error` (ni
   `SESSION FIN`, ni `onCastFailed` côté dsp/harnais, ni `reprise auto`). Le code
   installé est identique à HEAD. La branche silencieuse est `if self.disconnected:
   return` : à instrumenter (loguer l'entrée de `_handle_error` et l'état). En
   l'état, la « reprise auto 3/10/30 s » des commits T53-T55 **ne se déclenche
   jamais** dans le scénario réel.

---

## MAJEURS

### M1. `oconnect-update` : installation root d'un paquet non signé pilotée par une config utilisateur  **[code]**
`scripts/oconnect-update` :
- `check_source_supported:356-360` accepte `http://` (sans TLS) et `file://` pour le
  manifeste ; `resolve_url:383-400` n'exige pas `https`.
- `cmd_install:754-812` → `install_argv:646-653` → `pkexec dnf install -y <fichier>`
  où `<fichier>` est dans `~/.cache/oconnect/` (**accessible en écriture à
  l'utilisateur**) ; SHA-256 vérifié avant, mais fenêtre TOCTOU entre la
  vérification et l'installation, et aucune vérification de signature RPM.
- La config `~/.config/oconnect/update.conf` est modifiable par tout processus
  de l'utilisateur : `UPDATE_URL=file:///tmp/x.json` → au prochain clic
  « Mettre à jour », installation root d'un RPM arbitraire.

Correctifs : exiger `https://` ; rejeter `file://` pour le manifeste ; copier le
paquet vérifié dans un répertoire root (ou re-vérifier le sha256 **dans** la
commande pkexec avant `dnf install`) ; `localpkg_gpgcheck=1`.

### M2. Aucune rotation des journaux — remplissage disque  **[réel]**
`scripts/run-lan.sh:400-418, 476-486` (redirections `>>`), `harness-main.js:16-24`
(`appendFileSync` par ligne, y compris un `SPAWN`/`HTTP` par requête).
Mesuré : ~590 Ko en 15 min (`dsp-service.log` 350 Ko/15 min avec `TL HEARTBEAT`
toutes les 2 s et dump des `TL payload`) ≈ **2,4 Mo/h ≈ 1,7 Go/mois** dans
`~/.local/state/oconnect/logs/`, sans `logrotate` ni `RotatingFileHandler`.

### M3. Sous-réseau supposé /24 — cibles téléphones silencieusement ignorées  **[réel + code]**
`src/dsp-service/engine/__init__.py:142-155` `_same_local_subnet` (préfixe fixe 24
en IPv4, 64 en IPv6) → `_local_sdp_targets:960-978` **ignore** toute IP hors /24
de la PC. Conséquence : `probe_devices:1052` et `request_connection:1091` ne font
rien sur un LAN en /16, /22, etc. Journal : `cible(s) SDP hors sous-réseau local
192.168.42.75 ignorée(s) : 192.168.42.10`. Correctif : lire le vrai préfixe de
l'interface (`ipaddress` + `ifaddr`/`/proc/net/route` ou `ip -j addr`) ou ne pas
filtrer en /24.

### M4. Échec de liaison d'un serveur = moteur à moitié démarré  **[code]**
`engine/__init__.py:328-345` `start()` : aucune try/except autour des
`await self._scp.start(...)`, `_sdp`, `_epi`, `_wss`, `_filehttp`, `_kms`. Si le
port 8080 (wss Synergy, **très courant**) est pris, sdp/scp/epi restent liés avec
`_started=False`, `stop()` n'est pas appelé. Et `scripts/run-lan.sh:425` ne teste
que `10150 10152 46888 47888 48888` — **pas 8080** : le canal B peut être absent
sans qu'aucun `ÉCHEC` ne soit signalé. Correctif : try/except global avec
`await self.stop()` en cas d'échec ; ajouter 8080 à la liste des ports attendus.

### M5. STUN activé par défaut dans une application LAN-only  **[réel]**
`src/cast-service/media/pipeline.py:31` `STUN_SERVER` par défaut
`stun://stun.l.google.com:19302`. Journal : `libnice-WARNING Can't resolve STUN
server: Entrées/sorties hors délai sur le connecteur` à chaque session (pas
d'Internet/DNS) → délai de collecte, candidats srflx vides, bruit. Le commit
d737ccd a rendu la variable configurable mais a gardé le défaut actif ; défaut
souhaité : vide.

### M6. Acceptation automatique de toute demande de connexion  **[code]**
`scripts/run-lan.sh:459` `OC_LAN_AUTO_ACCEPT` **activé par défaut** : tout
téléphone du Wi-Fi est appairé sans consentement (`auto-accept.py` →
`/accept_connection` à chaque `onConnectRequested`). Pour un produit qui expose un
contrôle clavier/souris et un transfert de fichiers, l'acceptation devrait être
explicite (opt-in) ou au moins notifier.

---

## MINEURS

- **m1** `harness/harness-main.js:243-246` — `uncaughtException` : `process.exitCode=1`
  et l'app **continue** dans un état indéfini (IPC possiblement mort) sans retour
  utilisateur.
- **m2** `harness-main.js:134-153` — `HARNESS_REAL_NATIVE=1` charge quand même le
  shim si un shim existe (l'extension `.node` réelle passe par `process.dlopen`
  intercepté) : option sans effet.
- **m3** `harness-main.js:339-356` — `webRequest.onBeforeRequest` n'admet qu'**un**
  écouteur par session : tout usage ultérieur par l'app officielle remplace
  silencieusement le blocage cloud (il reste la couche `http/https`).
- **m4** `harness-main.js:703-712, 749-766` — capture d'écran PNG de la fenêtre à
  chaque chargement en production (vie privée + disque) ; code de débogage livré.
- **m5** `harness-main.js:14` — journal par défaut `/opt/oconnect/harness/logs/…`
  (root, non inscriptible dans le paquet) → `appendFileSync` avalé par le
  `catch (_) {}` : aucune trace quand `HARNESS_LOG` n'est pas défini (ex.
  `run-lan.sh:293-297 --show`, 2e instance).
- **m6** `harness-main.js:921-925` — `DSP_LOG=/opt/oconnect/harness/logs/dsp-service.log`
  → `openSync` EACCES non intercepté au démarrage si `HARNESS_NO_DSP≠1` (run-lan le
  met, tout autre lanceur non).
- **m7** `engine/__init__.py:1623-1652` — ré-armement KMS : backoff réel 1→5→10→10…
  (la doc annonce 1→2→4→8→10) ; `_kms_rearm_tries` incrémenté mais jamais utilisé
  pour plafonner (le commit 6d5f5a6 annonçait « max 5 essais »).
- **m8** `engine/__init__.py:981` (`float(DSP_ANNOUNCE_INTERVAL)`), `:1579/:1602`
  (`int(DSP_KMS_DISPLAY_ID)`) hors `try` : une valeur d'env non numérique tue la
  tâche en silence (« Task exception was never retrieved »).
- **m9** `engine/__init__.py:506-508` — texte saisi avec Ctrl/Alt/Meta maintenu et
  un caractère sans touche VK → `return` silencieux : la frappe est perdue.
- **m10** `scripts/run-lan.sh:307-317` `--stop` : pas de `kill -KILL` après 5 s ;
  `:324-337` `--daemon` : course sur 3 s (faux « ÉCHEC » si démarrage lent) ;
  `packaging/bin/oconnect:74-77` `restart` : le `EXIT trap` (`stop_all`) de
  l'ancien daemon peut tuer la pile du nouveau.
- **m11** `scripts/run-lan.sh:128-138` `kill_scoped_electrons` en `kill -9` : si
  Electron est lent à sortir, le keepalive `/bin/sleep 2147483647`
  (`harness-main.js:223`) et le cast-service enfant sont orphelinés (68 ans de
  sommeil).
- **m12** `scripts/run-lan.sh:99` `export DISPLAY="${DISPLAY:-:0}"` : force X11/XWayland
  sur une session Wayland.
- **m13** Journal : `读取目录失败: ENOENT scandir '/opt/oconnect/harness/app/cast-service/output'`
  — l'app officielle cherche `cast-service/output` sous l'app (enregistrements) ;
  dossier absent de la disposition du paquet.
- **m14** `engine/__init__.py:450-460` `_queue_mirror_event` : le second
  `put_nowait` (après eviction) peut lever `QueueFull` non intercepté dans le
  callback de boucle.
- **m15** `harness-main.js:276-318` `blockedRequest` : n'émet jamais `'error'` et
  ignore `opts.signal` — une requête annulée reçoit quand même un 403.
- **m16** `harness-main.js:496-620` `uiCleanupInPage` : `querySelectorAll` sur tout
  le DOM toutes les 1,2 s + 80 ms après chaque mutation : CPU inutile.
- **m17** `cast-service` : `Error creating GUPnP context: Failed to find IP of
  interface pc_principal` ×10 par session (libnice/UPnP, agent `pc`) : bruit.

---

## Ce qui est solide
- `engine/__init__.py` (cœur DSP), `filehttp.py` (noms de fichiers assainis, plages
  `Range` conformes RFC 9110, `.part` + renommage), `auto-accept.py`, déclencheur
  `/start_mirror` (écriture atomique), verrous `flock`, threads tous `daemon`.
- pyflakes : 6 avertissements inoffensifs sur 19,6 k lignes ; shellcheck : rien de
  réel.

## Priorités conseillées
1. C1 (une ligne) et C2.1 (ne pas échouer si les frames progressent) — ce sont les
   deux bogues que l'utilisateur voit en premier (« je ne peux pas arrêter le
   miroir », « la vidéo se fige au bout de 30 s »).
2. C2.2 : instrumenter `_handle_error` (log d'entrée + `disconnected`) pour retrouver
   où se perd la chaîne.
3. M4 + M5 (robustesse du démarrage, STUN off par défaut), M2 (rotation), M1
   (https obligatoire + re-vérification sous pkexec).

---

## OAF 17.x (presse-papiers / fichiers ICDF) — état du reverse (20/12)

Le tél connecté (session 22:00) **découvre bien nos services OAF** annoncés en
Capex (`app:clipboardservice`, `app:fileservice`, `app:inputservice`,
`app:clipboardfileservice`, 8 agents) et crée le consumer
`ClipBoardServiceConsumer` (agent local 63540), mais **le rejette** :

```
ICDF.OafBaseJobAgentAdapter: get jobAgent instance, implClass ...ClipBoardServiceConsumer
PTC.DATATRANS.SdkWrapper: FPATrack - Found a service :app:clipboardservice,appName:com.oplus.linker,
    in attached device : (,address:*(6)5.75,uunameType:5, accId:14574)
[ClipBoardServiceConsumer] onFindPeerAgentsResponse: result=0,
    peerAgents=[PeerAgent - id:4099, ..., PeerAccessory{... mName='', mDeviceType=0 ...}]
ICDFAgentSelector: getHighSpeedAgent PC: agent list is empty
ICDFAgentSelector: getHighSpeedAgent PAD: agent list is empty
[ClipBoardServiceConsumer] onFindPeerAgentsResponse: highPeerAgent is null, return
```

Cause exacte (OPSynergy décompilé) :
- `ICDFAgentSelector.getHighSpeedAgentInDefiniteType()` ne garde que les pairs
  `PeerAccessory.deviceType == 6` (PC) ou `10` (PAD) ; le nôtre vaut **0**.
- `createPeerAccessory` (`po/c.java:731`) met `PeerAccessory.deviceType =
  accessory.j` (`DevCategory`), et `DataChannelInfo` porte aussi
  `mDeviceName=''`, `mDeviceType=0` (`dbr/c.java`, via `sessionoaf/d.java`
  `cVar.d = aVar.f(); cVar.f10305e = aVar.j`).
- `accessory.j` n'est renseigné à la connexion que par `sd/c.java:574`
  (`aVarR.j = (byte) i6`) depuis `oe.b.g`, c.-à-d. le
  `ConnectConfig.deviceType` du bundle `connect_device_category` lu par
  `GenericServiceNative.a()` (défaut `-1` → `j` reste 0). Chez nous `j=0`.
- Les champs nom/productId/vendorId de l'accessoire sont vides aussi
  (`AccessoryID ... FriendlyName: ...`), signe qu'aucune fiche appareil
  (pairing/cache) n'a alimenté l'accessoire — la connexion initiée depuis le
  tél (bouton « Se connecter ») crée l'accessoire avec ces valeurs par défaut.

Conséquence : le canal OAF (canal B : presse-papiers et fichiers) ne s'ouvre
pas ; notre côté PC est conforme (SDP `DT:6`, SYNC SCP `deviceType=6`, OFFER
EPI `DevCategory=6`, Capex 8 agents confirmé par le tél).

Pistes suivantes :
1. Faire passer le tél par un chemin de connexion qui renseigne
   `connect_device_category=6` (p. ex. appairage/fiche PC enregistrée via QR ou
   compte O+ : `PTCWrapper.getCachedDevicesWithBundle` renvoie un `DisplayDevice`
   au `displayName` vide pour un PC non appairé).
2. Ou compléter le protocole d'appairage/sync de fiche PC côté `dsp-service`
   (messages qui alimentent l'accessoire `gd.a` : nom, productId, vendorId,
   DevCategory).
3. À défaut, le presse-papiers/fichiers resteront hors canal OAF (multi-écran ok).

### Relance du 20/12 — le connect est déjà en WLAN/SCP, le blocage est `DevCategory`

Le logcat du clic « Se connecter » (22:52:12) confirme que le chemin **WLAN/SCP**
est bien utilisé (pas de régression `isNewPC`) :

- `MyPcDeviceOnPhonePreference:1014` choisit `ConnectionType.WLAN` car
  `PcUtil.isNewPC` est vrai (`protocolVersion=-1` mais
  `discoveryStrategy=LAN` sur le `DisplayDevice` découvert, cf. log SDK
  `registerDisplayDeviceStateListener ... discoveryStrategy=LAN`).
- `TransportProxyImpl OPEN_CONNECTION ... uidType=WLAN, deviceType=6`,
  `LanConnectProcessor: onScpSuccess`, `Connect_Channel: connectorType=WLAN_TCP`.
- L'événement `CONNECTION_INIT` affiche `discoveryStrategy=ble` uniquement parce
  que le convertisseur interne `connectionservice/k.java:k(vg.j)` ne recopie pas
  `DisplayDeviceItem.getDiscoveryStrategy()` et retombe sur le `PlanType` par
  défaut (`BLE`). C'est un faux pisteur : la connexion reste bien WLAN.
- `protocolVersion=3` n'apparaît que sur l'entrée CONNECTÉE reconstruite après
  connexion (22:52:13.920), pas sur l'entrée découverte (`-1`).

Vrai blocage observé au moment de la création de l'accessoire :

```
22:52:12.887 PTC.DATATRANS.d: handling msg: DEVICE_ACCESSORY_FOUND...
  AccessoryID:56676, FriendlyName:, ... DevCategory:0 ...
22:52:13.918 PTC.CONN.TransportProxyImpl: ACCESSORY_CONNECTED ... DevCategory:0 ...
```

Chaîne exacte côté AccessoryFramework (af_src) :

- `gd/a.java:j` (`DevCategory`) n'a **qu'un seul écrivain** :
  `sd/c.java:574` `aVarR.j = (byte) i6`, où `i6 = oe.b.g`.
- `oe.b.g` n'est rempli que par `datatrans/platform/GenericServiceNative.java:58-60`
  depuis le bundle AIDL `"connect_device_category"` (défaut `-1`), clé émise par
  `ConnectConfig.getBundle()` (`com.heytap.accessory.accessorymanager.ConnectConfig`).
- `PeerAccessory.mDeviceType` (`po/c.java:745`, `createPeerAccessory` → `connsync.i`)
  et `DataChannelInfo.mDeviceType` (`datatrans/datachannel/sessionoaf/d.java:44`)
  recopient tous deux `gd.a.j` ; d'où `0` et le rejet
  `ICDFAgentSelector.getHighSpeedAgentInDefiniteType()`.
- Le bundle de connexion PTC (Rust→JNI de `com.oplus.pantaconnect`) ne contient
  pas `connect_device_category` : l'accessoire 56676 est créé à la volée avec
  `FriendlyName` vide et `DevCategory=0`.

Piste concrète restante : obtenir une fiche accessoire persistée avec
`DevCategory=6` (appairage QR `oconn`/`lan_connect`, ou découverte accessoire
hors-bande) ou trouver le champ que le client natif PTC mappe vers
`connect_device_category` (non présent dans le code Java décompilé).

---

## Correctif du 21/12 — OAF 17.x : l'offre EPI était décalée d'un octet

Les conclusions précédentes (« notre côté PC est conforme : OFFER EPI
`DevCategory=6` ») étaient fausses : notre **OFFER EPI** était mal formée et le
téléphone relisait tous les champs avec un décalage d'un octet.

### 1. Cause racine n°1 : octet `01` en double dans l'OFFER EPI

`engine/epi.py:build_offer()` préfixait le corps par `b"\x01" + struct.pack(">H", 10)`
alors que `tl.epi_frame(MSG_OFFER, …)` porte déjà le `MessageType` dans l'entête.
Le corps envoyé commençait donc par `01 00 0a`, et le parseur `rg.b.d`/`rg.i.b`
du téléphone lisait :

| Champ | Valeur lue avant correctif | Valeur attendue |
|---|---|---|
| `mProtocolVersion` | **256** (`01 00`) | `10` (`00 0a`) |
| `mPeerId` | `0x0a + « OAFP_… »` tronqué | `OAFP_<deviceId>000…` (36 o.) |
| `SapLayerModes` | dernier octet du PeerId | `0x20` (CL 0, TL 2) |
| `featureParamsCount` | faux compteur (32/80) | `13` |
| paramètres | **tous décalés** | clés 1..8, 10..14 |
| `mDevCategory` (clé 10) | **0** | **6** |
| `mFriendlyName` (clé 8) | `''` | `DeepPurple` |

Preuve logcat (avant) : `[epiparamtrack]parse Offer(answer) Message …
mProtocolVersion=256, mDevCategory=0, mFriendlyName='', mVendorId='***US',
mPeerId='\x01\ufffd…'` puis `modifiedEpi … mDevCategory=0`.
`com.oplus.pantaconnect.datatrans.security.a` (callback PD success) reçoit
`oldAcc=null` et recopie `modifiedEpi.f16111e` dans `aVar.f15233j` :
l'accessoire créé avec `DevCategory:6` par `ConnectConfig(deviceType=6)` est
**écrasé à 0**, d'où `DEVICE_ACCESSORY_FOUND … DevCategory:0` et le rejet
`ICDFAgentSelector.getHighSpeedAgentInDefiniteType()`.

Correctif : supprimer le `b"\x01"` en tête (et le suffixe `22 04` hérité du
gabarit 16.x, ignoré par le parseur) ; le corps commence désormais par
`00 0a`.

Preuve live (téléphone réel, logcat DEBUG) :

```
parse Offer(answer) Message … mProtocolVersion=10, mDevCategory=6,
  mFriendlyName='…rple', mVendorId='**PO', mProductId='***39A',
  mPeerId='OAFP_9F0928687F480000000000000000000'
DevCategory is : 6
DEVICE_ACCESSORY_FOUND … FriendlyName:…rple, VendorId:**PO, ProductId:***39A,
  peerId:OAFP_9F0928687F480000000000000000000, DevCategory:6
PeerAccessory{… mName='DeepPurple', mDeviceType=6}
Health_OafController onAccessoryConnected: accessory:PeerAccessory{mVersion=10,
  mProductId='B5339A', mVendorId='OPPO', …}
```

Effet immédiat : l'UI `O+ Connect` affiche `DeepPurple — Connecté`,
`OAF onAccessoryConnected`, et la synchro presse-papiers **PC → tél**
fonctionne en direct (`CastDbsReceiver … clipboard_data …
content="OAF-CLIP-TEST-…"` → `FileShareEngineService new clipboard pc to
phone, pcClipSwitchState: true`).

### 2. Cause racine n°2 : `DSP_CAPEX_PROFILES` annonçait `app=com.oplus.linker`

Après le correctif EPI, le téléphone voit bien `PeerAccessory.deviceType=6`
mais `ICDFAgentSelector.getHighSpeedAgent` ignore notre agent 4099 :

```java
if (!"com.oplus.linker".equals(peerAgent.getAppName()) && …)
```

Or `~/.config/oconnect/env` (relu par `/opt/oconnect/bin/oconnect`) déclarait
le groupe Capex avec `"app":"com.oplus.linker"` — le nom de l'application du
**téléphone**, recopié de sa propre requête Capex. Le sélecteur croit donc que
l'agent PC appartient au téléphone et le saute.

Correctif : `"app":"com.oplus.pc"` (nom utilisé par le selftest engine).
Preuve logcat :

```
PeerAgent - id:4099, containerId:com.oplus.pc, Profile Version:1.0,
  PeerAccessory{… mDeviceType=6, mName='DeepPurple'}
ICDFAgentSelector getHighSpeedAgent PC: peerAgents.size=1 … transportType=8
ClipBoardServiceConsumer onFindPeerAgentsResponse: start connect peerAgent=…4099
```

### 3. Protocole AF `ServiceConnection` (EPI type 0 tag `04`)

Sans handler, notre `_on_query` en mode `echo` renvoyait la requête telle
quelle ; le téléphone l'interprétait comme une seconde demande (rôles inversés)
et répondait `04 02 … status=01` (rejet).

Format décodé (`d0.E`, `rn.m.z`, `sn.c`, vérifié sur la trame réelle) :

```
Requête  (messageType=1) :
04 01 | remoteAgentId u16 | localAgentId u16 | profileId ';' | nSessions u16 |
         sessionIds u16[n] | channelIds u16[n] | qos.type u8[n] |
         qos.classType u8[n] | payloadType u8[n]
Réponse  (messageType=2) :
04 02 | remoteAgentId u16 (= localAgentId de la requête) |
         localAgentId u16 (= remoteAgentId de la requête) | profileId ';' |
         statusCode u8 | nSessions u16 | sessionIds u16[n]
```

Exemple réel : requête `0401 1003 f834 6170703a636c6970626f617264736572766963653b
0002 0285 032f 0068 006e 05 01 04 01 00 00` (agent 4099 → 63540,
`app:clipboardservice`, sessions 645/815, canaux 104/110) ; réponse acceptée
`0402 f834 1003 …3b 00 0002 0285 032f`.

`DspEngine._af_accept_service_conn()` accepte ces requêtes. Preuve téléphone :

```
parseServiceConnectionResponse: … remoteAgentId=63540, localAgentId=4099,
  messageType=2, nSessions=2, profileId=app:clipboardservice,
  sessionIds=[981, 679], statusCode=0
[agent_connect]SUCCESS (63540, 4099) with profileId:app:clipboardservice,
  connection ID: …, available channelIds:2
ClipBoardServiceConsumer onCreateGrpcChannelResponse ret: 0, peerAgent 4099
ClipBoardServiceConsumer onConnectionStateChanged: result=0 … CONNECTION_SUCCESS
```

### 4. Blocage restant : canal de service gRPC (tél → PC)

Une fois le SC accepté, le téléphone ouvre le canal 104 et envoie le presse-papiers
par gRPC chiffré (`ClipBoardService/copyToClip, type 1, channel 104, encrypt true`).
Nos logs PC montrent des trames **EPI msgType 15** non traitées :

```
msg type=15 body=54 00 01 04 00 00 00 00 00 00 00 01 1e 98 24 52 … len=86
type EPI inconnu 15
```

Côté téléphone : `GrpcClientAdapter rpc method ClipBoardService/copyToClip,
type 1, channelId: 104, compress false, encrypt true` →
`send msg:com.oplus.linker_app:clipboardservice sendData:59 compressMode:2
channelId:104` → `ServiceChannel … channelId:104, send len:288` (données
compressées/chiffrées dans le cadre `hp.b` de session 981).

Prochaine étape (hors correctif court) : implémenter le transport **canal de
service OAF** (EPI type 15, en-tête session/chiffrement/décompression, puis
HTTP/2 gRPC) et le provider `ClipBoardService/copyToClip` côté PC pour que
**tél → PC** fonctionne à son tour. En attendant, PC → tél reste opérationnel
et le PC accepte la connexion de service (plus de rejet immédiat).


## Correctif du 22/12 — presse-papiers 17.x opérationnel (les deux sens)

Test réel (tél 192.168.42.16, PC 192.168.42.75), session LAN :

| Élément | État |
| --- | --- |
| PTC BLOCK-ACK (frameType 1) sur les DATA ICDF | **Corrigé** — `epi._ptc_handle` acquitte chaque trame DATA (`[b0 b1 01 seqHi seqLo]`), le tél sort de `WAITING_FOR_BLOCK_ACK` → `IDLE` |
| Capex 17.x | **Corrigé** — compteur de filtres sur 8 bits (plus de `& 0x3F`) + réponse `DSP_CAPEX_PROFILES` (1 groupe / 7 agents) |
| **Tél → PC** | **Corrigé** — le PC publie son état presse-papiers sur `Oplus_MacConnect` : `clipboard_state_first_time` et `clipboard_state_active` avec `{"crossdeviceClipboardVersion":"1000","source":"windows","state":1}` (déclenché sur réception de `IcdfStatus Init` du tél, `dsp/engine/__init__.py::_on_phone_databus`). Sans ces propriétés (`crossdevice_clipboard_*`) le tél ne publie jamais `clipboard_data` |
| **PC → tél** | OK — l'UI publie `clipboard_data` sur `Oplus_MacConnect`, le tél l'applique (`FileShareEngineService` → `sendClipboardData`) |

Vérifié : copie Keep `AUTO1_1797945722` → `wl-paste` PC = `AUTO1_1797945722` ;
copie PC `PCTOPHONE2_1797945739` → collage Keep = `PCTOPHONE2_1797945739`.
`engine.selftest` 303/303. Fichier reporté sous `/opt/oconnect` (patch temporaire,
écrasé au prochain RPM), pile relancée avec `DSP_CAPEX_PROFILES`.


---

## Correctif du 22/12 (2e passe) — déploiement, mineurs m1-m17, CrossFile local

### Déploiement / paquet

- `DSP_CAPEX_PROFILES` par défaut : `scripts/run-lan.sh` exporte
  `OC_CAPEX_PROFILES_DEFAULT` (1 groupe `com.oplus.pc`, 8 agents) si la variable
  n'est pas déjà fournie ; `packaging/env` est installé en `/etc/oconnect/env`
  (conffile DEB, `%config(noreplace)` RPM). `/etc/oconnect/env` installé aussi
  sur la machine.
- `packaging/build.sh` : `tools/oc_gst_bootstrap.sh` livré dans
  `/opt/oconnect/tools/`, dossier `harness/app/cast-service/output/` créé dans le
  staging, spec RPM : `cp -a "%{oc_root}/."` (le chemin du dépôt contient un
  espace). Base 16.0.33 restaurée dans `official/asar` (inversion des patches de
  l'app 16.0.33 installée, `verify.js` OK) et `harness/app` 16.0.33 ; la base
  17.100.10 reste dans `official/asar-17.100.10`. RPM reconstruit :
  `dist/oconnect-16.0.33-1.x86_64.rpm` (DEB non reconstruit : pas de `dpkg-deb`).
- `scripts/oc_gst_env.sh` : si le bootstrap est absent (paquet/`/opt`), repli
  silencieux sur GStreamer système (`OC_GST_SYSTEM=1`).
- Correctifs reportés sous `/opt/oconnect` et `/etc/oconnect/env` ; pile
  redémarrée via `oconnect restart` (7236/8080 en écoute, sockets recréées).

### Presse-papiers — base téléphone vierge

`DspEngine._publish_clipboard_state()` publie `clipboard_state_first_time` et
`clipboard_state_active` (`{"crossdeviceClipboardVersion":"1000","source":"windows","state":1}`)
sur `Oplus_MacConnect` : (a) à la connexion (`_on_session_ready`), (b) au premier
`msg_topic_sync` du téléphone (`on_topic_sync` → `_on_phone_topic_sync`), (c) sur
`IcdfStatus Init` (comportement précédent). Selftest engine : 305/305 (+2).

### Mineurs

| Bogue | Correctif |
| --- | --- |
| m1 `uncaughtException` | log + marqueur `ui-quit` + `killChildren()` + `app.exit(1)` (filet `process.exit(1)` 200 ms) |
| m2 `HARNESS_REAL_NATIVE=1` | vrai addon uniquement (pas de repli shim) ; absence/échec → erreur explicite. En complément `Module._resolveFilename` résout un `*.node` absent vers le shim JS (paquet sans addon Windows) |
| m3 `webRequest` | `onBeforeRequest` chaîné : les écouteurs applicatifs s'ajoutent au blocage cloud (union, cancel prioritaire) au lieu de l'écraser |
| m4 captures PNG | opt-in `OC_SHOTS=1` uniquement |
| m10 `run-lan.sh` | `--daemon` attend le pidfile vivant (300 × 0,1 s) au lieu de `sleep 3` ; traps `EXIT`/`INT`/`TERM` → `stop_all_if_owner` (n'agit que si `run-lan.pid` == `$$`) |
| m11 keepalives | `kill_scoped_electrons` : `SIGTERM`, attente 2 s, `SIGKILL`, puis purge des `/bin/sleep 2147483647` orphelins ; keepalive harnais et shim `phoneCast.exe` = boucle `sh` liée au PID Electron |
| m12 `DISPLAY` | socket X11 détectée (`/tmp/.X11-unix/X0..3`), pas de `:0` forcé sur Wayland sans X ; avertissement si aucun DISPLAY |
| m13 `cast-service/output` | créé par `build.sh`, `reset.sh` et au démarrage du harnais (best-effort) |
| m15 `blockedRequest` | `opts.signal`, `abort()`/`destroy()` → `'abort'` + `'error'` (`ABORT_ERR`/`ECONNRESET`) si un écouteur error existe |
| m16 `uiCleanupInPage` | debounce 250 ms, intervalle 5 s, ignoré si `document.hidden`, écoute `visibilitychange` |
| m17 GUPnP | `cast-service/main.py` : `silence_gupnp_noise()` (filtre GLib domaines `None/GUPnP/libgupnp/GSSDP/libnice`) retire les lignes « Error creating GUPnP context » / « Failed to find IP of interface », relaie le reste |
| M6 auto-accept | défaut conservé (`OC_LAN_AUTO_ACCEPT=1`) pour le flux 17.x, mais notification `notify-send` + journal `device/adresse` à chaque acceptation ; `OC_AUTO_ACCEPT_NOTIFY=0` pour couper la notification |

### Explorateur de fichiers / `oshareDownload`

- `harness/shims/neon-bridge/linux.js` : `sendMsg` implémenté (signatures
  `sendMsg(json)` et `sendMsg(deviceId, json)`), réponse via `agentCbs.onMsg` au
  format CrossFile (`{api, sessionId, deviceId, statusCode:0, result}`) :
  - `file.root` → menus 2048/sn/types ;
  - `file.path.list` / `file.select.path` → contenu d'un dossier local ;
  - `file.category.query` / `album.*` → scan filtré par type (image/vidéo/audio/
    document/archive/paquet) ou récents triés par mtime ;
  - `app.permissions` → `result.result = 1` (activé) ;
  - `file.recently.list` → `{notify:0, file:{filePath:''}, source:null, flag:0}`
    (forme attendue par le main 16.0.33, évite un TypeError dans `ne()`) ;
  - `init.capability.sync`, `file.list.search`, `file.info.search`,
    `file.monitor`, `sync.file.state`, `video.request`, `push.cross.switch` →
    réponse vide/code 200 ; inconnue → code 404 typé.
  Racine locale : `NEON_BRIDGE_CROSSFILE_ROOT` ou `$HOME` ; chemin virtuel
  `/storage/emulated/0`. **Ce sont les fichiers du PC**, pas ceux du téléphone
  (ICDF gRPC toujours requis pour le 17.x).
- `oshareDownload` : enregistre la demande (noms de fichiers), résout
  `TASK_SUCCESS` si un événement dsp `1004` correspondant arrive, `TASK_FAILED`
  sur `oshareCancelTask`/`1003`/`1005` ou timeout
  (`NEON_BRIDGE_DOWNLOAD_TIMEOUT_MS`, défaut 30 s, message « aucun 1004 tél→PC
  reçu (ICDF gRPC non implémenté pour le 17.x) »).
- Selftest shim : 226/226 (+11 : 8 sendMsg CrossFile, 2 oshareDownload, 1
  `file.recently.list`).

### Tests (22/12)

engine 305/305, dsp 156/156, filetransfer 96/96, rc 68/68, odmf 118/118,
cast ipc 54/54, media OK, e2e 58/58, trigger 35/35, update 297/297,
shim 226/226, ui-cleanup 22/22, `node harness/patches/verify.js` OK.
`lifecycle-selftest.sh` non exécutable sur cette machine (`wmctrl` absent).
