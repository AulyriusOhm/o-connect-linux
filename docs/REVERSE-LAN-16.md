# REVERSE-LAN-16 — Découverte LAN, appairage, cast et MediaProjection

Analyse 1:1 des APK OPPO de l'émulateur ColorOS 16 + de l'UI officielle PC **16.0.33**.
Chaque affirmation est sourcée par un extrait `fichier:ligne` du décompilé.

---

## 0. Sources, versions, reproductibilité

### 0.1 APK du téléphone (ce que tourne réellement l'émulateur)

Vérifié sur la VM QEMU (console `debug.sock`) :

```console
:/ # pm path com.oplus.linker      → /system/system_ext/priv-app/OPSynergy/OPSynergy.apk
    dumpsys package com.oplus.linker → versionName=14.10.90  versionCode=140100090
:/ # pm path com.oplus.cast        → /system/system_ext/priv-app/Screencast/Screencast.apk
    dumpsys package com.oplus.cast   → versionName=14.0.004  versionCode=140004
```

| Artefact | Rôle | Origine / extraction |
|---|---|---|
| `OPSynergy.apk` (42,6 Mo) | `com.oplus.linker` 14.10.90 — coquille + plugins | `/home/user/Documents/perso/developpement/oconnect_emulator/apks/OPSynergy.apk` |
| `assets/plugin/plugin-70045dbd497bdadaa7f97739d710a3c7.zip` | **les vrais plugins** : `opsynergy_plugin_pcconnection-…apk` (31 Mo), `device_discovery_app-…apk` (12 Mo), `opsynergy_plugin_tvcast-…apk` (21 Mo), datés 2024-08-21 | `unzip OPSynergy.apk 'assets/plugin/*'` puis `unzip plugin-*.zip` |
| `Screencast.apk` (17,2 Mo) | `com.oplus.cast` 14.0.004 — moteur HeyCast (`lib/arm64-v8a/libheycastcore.so`) | `apks/Screencast.apk` |
| `AccessoryFramework.apk` (53,8 Mo) | `com.heytap.accessory`, **stock GSI ColorOS 16** : toute la pile PTC (SDP/SCP/EPI/TL/datatrans, découverte LAN) | `debugfs -R "dump /my_stock/priv-app/AccessoryFramework/AccessoryFramework.apk …" system.img` |

Décompilation (jadx 1.5.0, `--no-res`, rien n'est commité) :

```bash
/tmp/jadx/bin/jadx -d /tmp/decomp/af  -r -j14 af_dex/classes*.dex        # AccessoryFramework
/tmp/jadx/bin/jadx -d /tmp/decomp/pcc -r -j14 pcc_dex/classes*.dex       # plugin pcconnection
/tmp/jadx/bin/jadx -d /tmp/decomp/disc -r -j14 disc_dex/classes.dex      # plugin devicediscovery
/tmp/jadx/bin/jadx -d /tmp/decomp/scr -r -j16 scr_dex/classes*.dex       # Screencast
# pour les corps de méthodes que jadx rate en mode normal :
/tmp/jadx/bin/jadx -r --single-class up.d --single-class-output out.java -m simple af_dex/classes3.dex
```

⚠️ Les noms de classes Kotlin obfusquées d'AccessoryFramework (`up.d`, `sm.a`, …) portent leur nom
d'origine dans `/* compiled from: LanDiscover.kt */` (commentaires `SourceDebugExtension` / `@x00.e`).

> **Alerte de génération (voir §3.5)** : ces APK sont la génération **14.x « PC Connect/HeyCast
> RTSP »** (`Oplus_PcConnect`, RTSP serveur sur le téléphone). Les docs legacy
> `OFFICIEL-TELEPHONE.md`, `CAST-GATE.md`, `ODMF_CAST.md` ont été écrites sur un appareil réel
> **CPH2791 avec `OPSynergy` 17.7.30 + HeyCast 17.1.3** (paquet `p054pc.cast`, databus
> `Oplus_Cast`/`rsp_odmf_key`, ODMF/WebRTC). Les deux générations partagent la **même
> AccessoryFramework PTC** (découverte SDP / SCP / EPI / TL), pas la même couche cast.

### 0.2 UI officielle PC **16.0.33**

`official/asar/background.js` : 10 408 627 octets, **8 626 923 caractères** (bundle webpack
« tableau », modules indexés `/tmp/oc16mods/modules/NNNN.js`). Toutes les références `@N` sont
des **offsets en caractères** dans `official/asar/background.js`.

Modules utilisés ici : `4` AppInfo (`getDspUrl/getCastUrl/getNewKey/getAppVersion`), `8`
`BRIDGE_EVENT`, `15` local IP + capacités UI, `18` topics/clés databus, `31` connection main
(`CONNECTION_MAIN`), `55` `castType/castMode`, `71` `IsSupportCastVersion`, `77` API
`create_publisher/subscribe/publish_message`, `83` **CastManager**, `91` **databusManager**.

---

## 1. Découverte LAN du PC par le téléphone

### 1.1 Où c'est codé (AccessoryFramework stock)

`com.oplus.pantaconnect.discovery.lanprovider.scan.LanDiscover.kt` = **`up/d.java`**
(`af/sources/up/d.java:37` `public final class d implements ro.f, tp.a, op.c, ro.i`).
Ses deux clients LAN sont injectés par constructeur (`up/d.java:42-45` champs, `:361-372` constructeur) :

- `f28059a` / `f28060b` : `up.b` (ILanClient) — l'un = **`sm.a` AndroidMultiLanClient** (UDP),
  l'autre = **`sm.j` AndroidTcpProbeClient** (TCP). Preuve par usage :
  - `up/d.java:536` construit un `QueryPacket` puis `:549` lance `new up.g(pVar, this, bArr)`
    qui fait `f28060b.c(adresse)` (`up/g.java:97`) → `sm.j` ;
  - la requête périodique appelle `f28059a.b(queryBytes, NetInterfaceType.ALL)` → `sm.a`.
- `f28061c` = routeur de résultats (`no.r0`, `no/y.java`), `f28066h` = extensions `vp.d`
  (avant/après probe, `up/d.java:541`, `:720`).

### 1.2 Les deux transports, tous deux sur **10150**, plus un serveur TCP sur le téléphone

**(a) UDP multicast 239.255.255.250:10150** — `AndroidMultiLanClient` (`sm/a.java`) :

```java
// af/sources/sm/a.java:55-61
public final Object b(byte[] bArr, NetInterfaceType netInterfaceType) {
    ...
    if (netInterfaceType2 == netInterfaceType) {
        DatagramPacket datagramPacket = new DatagramPacket(bArr, bArr.length,
                InetAddress.getByName("239.255.255.250"), 10150);   // <-- multicast
```

Le socket récepteur est créé par `GeneralSocket` (`sm/x.java:22-42`) :
`new MulticastSocket(10150)` (ou un DatagramSocket bindé `inet4:10150` sur l'interface
TUNNEL, `sm/x.java:33`), groupé sur `239.255.255.250:10150` (`sm/x.java:41`), avec
`joinGroup`/`leaveGroup` (`sm/s.java:53`, `sm/s.java:57`), buffer de réception **1472 o**
(`sm/s.java:21`). La boucle `ClientSocketGroup` lit chaque datagramme et le passe à
`LanDiscover` (`sm/q.java:47-49`).

**(b) TCP probe vers `ip:10150`** — `AndroidTcpProbeClient` (`sm/j.java`) :

```java
// af/sources/sm/j.java:29-35
public final Object c(String str) {
    Socket socket = new Socket();
    yp.a.b("AndroidTcpClient", "start tcp connect: " + zo.d.c(str) + ":10150");
    socket.connect(new InetSocketAddress(str, 10150), 5000);
    b0 b0Var = new b0(socket, "", NetInterfaceType.WLAN);
    o10.g.c(this.f25922b, null, null, new i(b0Var, this, str, null), 3);   // lit la réponse
```

`sm/i.java:94-99` : à la réception, `tp.d.a(bArr, str, 10150, …)` puis `listener.a(tp.c)` →
`LanDiscover.a(tp.c)`. Le PC répond donc **sur la même connexion TCP** (comportement mesuré
exactement ainsi dans `docs/SANS-ADB.md` §2.2 : le téléphone ouvre `PC:10150`, envoie
`QUERY * HTTP/1.1`, le PC renvoie `ANNOUNCE * HTTP/1.1`).

**(c) Le téléphone écoute aussi TCP 10150** — `AndroidTcpProbeServer` (`sm/p.java:13`
`implements op.b`) : accepte, lit (timeout 1 s), parse via `tp.d.a(bArr…)` → listener
(`sm/n.java:68-71`), attend 1 s puis ferme (`handleProbeConnection-timeout` / `-delay`).
Il supporte aussi une connexion « reverse » sortante vers `addr:10150` (`sm/p.java:254-255`).

### 1.3 Format exact des paquets SDP (QUERY / ANNOUNCE)

Le wire format est produit/consommé par **`libcpkit.so`** (Rust, `com.oplus.pantaconnect.*`),
appelé depuis Java par JNI :

```java
// af/sources/com/oplus/pantaconnect/discovery/lanprovider/packet/QueryPacket.java:42,148
public static final native byte[] nativeUnpackQuery(QueryPacket queryPacket);
public /* synthetic */ QueryPacket(String str, int i11, int i12, byte[] bArr, String str2,
        int i13, String str3, int i14, DefaultConstructorMarker d) {
    this((i14 & 1) != 0 ? "scp.device" : str, (i14 & 2) != 0 ? 10151 : i11, ...);
}
// AnnouncePacket.java:45,177
public static final native AnnouncePacket nativePackAnnounce(byte[] bArr);
    this((i15 & 1) != 0 ? "scp.device" : str, (i15 & 2) != 0 ? 10151 : i11,
         (i15 & 4) != 0 ? 10152 : i12, ...);
```

Champs des deux structures (`AnnouncePacket.java:20-29`, `QueryPacket.java:27-35`) :
`networkService` (`NS`), `discoveryServicePort` (`DSP`), `connectionServicePort` (`CSP`),
`delayMillis`, `protocolDeviceId` (`PDID`), `accountDigest` (`AD`), `deviceType` (`DT`),
`deviceName` (`DN`), `networkServiceData` (`NSData`), `virtualIp` (`VIRTUAL_IP`).

Chaînes du binaire `lib/arm64-v8a/libcpkit.so` (AccessoryFramework) :

```
QUERY  ANNOUNCE  GOODBYE  SENSELESS  SENSELESS-ACK  LOGBROADCAST
SERVICE-PUBLISH  SERVICE-QUERY  SERVICE-ACK
" * HTTP/1.1"        MAN: "sdp/1"
No contain NS key in announce / DSP / CSP / DMS / PDID / AD / DT / DN
No contain DSP key in query   No contain NS key in query  (RID, CTE, SWH, DLT)
Invalid PDID format(length) / Invalid PDID format(hex)
Invalid DSP format(u16) / Invalid CSP format(u16) / Invalid DMS format(u32) / Invalid DT format(u16)
Unsupport HTTP Version / Unsupported SDP Method / Invalid MAN format(missing double quotes)
:10150
```

**ANNOUNCE minimal exigé par le parseur natif** (tous obligatoires, sinon rejet) :
`MAN: "sdp/1"`, `NS`, `DSP`, `CSP`, `DMS`, `PDID`, `AD`, `DT`, `DN` (+ `VIRTUAL_IP` optionnel).
Notre `SdpResponder.announce()` (`src/dsp-service/engine/sdp.py:33-48`) émet déjà exactement
`NS: scp.device`, `DSP: 10150`, `CSP: <port SCP>`, `DMS: 0`, `PDID` 12 hex, `AD: 2fe175`,
`DT: 6`, `DN: DeepPurple`, `VIRTUAL_IP` — **c'est conforme**. Types : `DSP/CSP/DT` = u16
décimal, `DMS` = u32, `DT` = valeur de `zp.q` (`af/sources/zp/q.java:70` `new q("PC", 5, 6)`
→ **PC = 6** ; PHONE = 8, PAD = 10, MACBOOK = 11, IMAC = 12).

### 1.4 Conditions d'acceptation d'un ANNOUNCE → DISCOVERED

`LanDiscover.a(tp.c)` (`af/sources/up/d.java:429-516`) :

```java
// up/d.java:432-457
if (r.T0(new String(cVar.f27338a, m10.a.f19786b), "ANNOUNCE", false)) {
    AnnouncePacket.a aVar = AnnouncePacket.Companion;
    byte[] bArr = cVar.f27338a;              // le parseur natif exige "ANNOUNCE ..." en tête
    a11 = AnnouncePacket.nativePackAnnounce(bArr);
    ...
    int deviceType = announcePacket.getDeviceType();
    if ((deviceType == 8 && s.a() == q.f33628k) || (deviceType == 10 && s.a() == qVar)) {
        yp.a.b("LanDiscover", "Unsupported announcePacket, localDeviceType=" ... );
        return;                               // PHONE<->PAD : combinaisons refusées
    }
    yp.a.b("LanDiscover", "onDiscoveredResult name=" + ... + ", address=" + str2);
    ...
    r0Var.a(new k0(str3, connectionServicePort, y0Var, remoteDeviceType, bVar, deviceName,
                   eVar, str4, oVar, v0Var));   // up/d.java:496
```

- Le résultat est `ko.k0` (`SdpDiscoveredResult`), identifiant `"sdp/ann-<PDID>"`, avec
  l'adresse de connexion `new p.d(ip, CSP)` (`af/sources/ko/k0.java:31-32`) → **`ip:CSP`**
  (`af/sources/ko/p.java:103-111` : `this.f18380c = str + ':' + i11;` `LanConn{sockAddress=…}`).
  **Le port de connexion SCP utilisé par le téléphone est donc le `CSP` de notre ANNOUNCE**
  (voir §2.1).
- Un paquet qui **ne commence pas** par `ANNOUNCE` part dans la branche `FusionLanPacket`
  brute (`up/d.java:513-516` : `r0Var2.a(new a0(str5, new FusionLanPacket(...)))`) : c'est le
  canal des autres méthodes SDP, pas la découverte PC.
- Filtre de compte (`LanAdvAccountDigestFilter`, `af/sources/pp/e.java:31-44`) :
  `if (!k.a(bVar.a(), ((zp.b) t02).a())) return j.a(new h0(..., "The remote and local AccountDigest are different."))`.
  Autrement dit `AD` doit être un digest 3 octets hex valide (`2fe175` côté PC, mesuré accepté
  en live legacy) si le filtre est actif ; sinon `AD` invalide = « The remote AccountDigest is
  invalid ».
- Rien d'autre (CastAbility, modèle, etc.) n'est testé **à la découverte** : `DN`, `PDID`,
  `NS` servent au routage ; `DT=6` (PC) est la clé pour être présenté comme PC.

### 1.5 Fenêtre de 30 s : `periodic_query`, `fastQuery`, `probe`, timeout

`LanDiscover.startDiscovery(xo.h)` (`up.d.d`, décompilé en `-m simple`) exige un
`xo.c` (`DeviceDiscoveryOptions`, `af/sources/xo/c.java`) et démarre **deux jobs** :

1. **`asyncPeriodicQuery`** (`up/c.java`, `@x00.e(...l={357})`) :
   - `off = iVar.a / 1000` (`timeoutSec`), `interval = (iVar.b == 2) ? 1 : 5` s ;
     log `[Job(periodic_query)] In. intervalSec=1, timeoutSec=30` (mesuré : panneau ouvert =
     plan LAN type 2, 30 s) ;
   - à chaque tour : construit un `QueryPacket(networkService="scp.device",
     discoveryServicePort=10151, protocolDeviceId=local, accountDigest=local, deviceType=
     local, deviceName=local)` puis `AndroidMultiLanClient.b(packet, ALL)` (datagramme
     **239.255.255.250:10150**) ; si l'envoi échoue, rouvre les sockets WLAN/AP/TUNNEL et
     continue ;
   - au **dernier** tour (`compteur+1 == timeout/interval`) : log `fastQuery` et
     `up/e.java:94-100` envoie **3 × le paquet à 200 ms d'intervalle** ;
   - à la fin : `[Job(periodic_query)] Out. client=…`.
2. **Job timeout** (`up/j.java:61-66`) : `q0.a(discoveryEndTimeMillis - now)` puis
   `i()` → `timeoutLanDiscoveryTask` (`up/k.java`), qui retire la tâche et notifie les
   écouteurs `vo.e.d(new vo.i(client), "timeoutLanDiscoveryTask")`. **C'est ce que le logcat
   provider a montré à +30 s**, quand le PC n'a pas été vu → `connectState=UNDISCOVERED`.

**Probe TCP ciblé** (`LanDiscover.b(xo.p)` / `up/d.java:519-557`) : pour des cibles connues
(cache/historique), le téléphone envoie un `QueryPacket` sur une connexion TCP vers
`ip:10150` (`up/g.java:97-107`), attend la réponse 5 s (`up/g.java:158`), puis ferme
(`-timeout` / `-delay`, `up/g.java:232,247`). C'est ce chemin qui a produit les captures
legacy `QUERY/ANNOUNCE` sur TCP (`docs/SANS-ADB.md` §2.2) quand le téléphone avait déjà
l'IP du PC.

### 1.6 Ce que le PC doit faire pour que le device soit DISCOVERED (constat actionnable)

| Besoin | État `dsp-service` actuel (`src/dsp-service/engine/sdp.py`) |
|---|---|
| Serveur TCP 10150 répondant `ANNOUNCE` à `QUERY` (chemin « probe ») | ✅ `SdpResponder.start(host=10150)` |
| **Écoute UDP 10150 + adhésion au groupe `239.255.255.250`**, réponse `ANNOUNCE` sur `QUERY` multicast (chemin « périodique » **sans cible connue**) | ❌ **absent** : `sdp.py` ne crée qu'un `asyncio.start_server` TCP. Sur une LAN neuve (émulateur), le phone n'a aucune cible en cache → le probe TCP n'a pas lieu → seul le multicast du §1.5 peut découvrir le PC. Sans lui : carte « Introuvable », `timeoutLanDiscoveryTask` à 30 s. |
| `CSP` = **port SCP réellement joignable** (10152) | ✅ (doc de `sdp.py` : port réel, pas 10151) |
| `ANNOUNCE` complet (`NS/DSP/CSP/DMS/PDID/AD/DT/DN` + `VIRTUAL_IP`), `MAN: "sdp/1"` | ✅ |
| `DT = 6` (PC), `PDID` = 12 hex (même que `device_id` DSP), `AD` = `2fe175` | ✅ (vérifier `device_type` dans `config.py`) |

Réponse au multicast : la socket du téléphone est un `MulticastSocket` bindé `0.0.0.0:10150`
groupé `239.255.255.250` (`sm/x.java:38-41`) ; l'ANNOUNCE peut donc être envoyé **au groupe
`239.255.255.250:10150`** (ou en unicast à l'IP source du QUERY, port 10150). Le socket
émetteur du téléphone est le même que le récepteur, lié au port 10150 (`sm/a.java:61`).
Le PC peut aussi publier un ANNOUNCE périodique vers le groupe (le vrai PC « publish » SDP en
continu : `libcpkit` `start_publishing wlan`, `unicast publishing for service`).

---

## 2. Connexion : qui initie SCP / EPI, et ce qui affiche « connecté »

### 2.1 SCP : **le téléphone est client**, il compose `ip:CSP` (défaut 10152)

- Le tap « Connecter » sur la carte du PC déclenche la connexion PTC ; le descripteur de lien
  LAN créé à la découverte est `ko.p.d` = `LanConn{ip:CSP}` (§1.4). Côté transport :
  `WlanConnector` (`af/sources/pi/n.java:10-25`, `implements pf.c`, `getConnectorType() =
  pf.j.f22653g` `pi/n.java:137-138`) ouvre la connexion vers `pf.i.f22633a` avec le port
  `pf.i.f22646n` (`pi/n.java:194-200` : `r2 = r8.f22633a; … r3 = r8.f22646n; ti.m.a.b(r1, r2,
  r3, …)`). Si le port n'est pas fourni, le défaut de l'interface est **10152**
  (`af/sources/pf/c.java:17` : `return cVar.m(str, z0Var, str2, 10152, dVar);`) ; le
  `p(...)` du connecteur WLAN écoute/raccorde aussi **10152** (`pi/n.java:248`), et un autre
  chemin choisit 10162 sinon 10152 (`af/sources/cn/o0.java:189-191`).
- `TcpManagerImpl` (`af/sources/ti/r.java`) gère les ServerSocket/connect (`:231`
  `new ServerSocket`, `:496` connectSocket). Le PC doit donc **accepter le TCP sur 10152**
  (rôle serveur SCP) et mener le handshake SCP (HELLO/SYNC, OOBKEY, `SYNC_SECURE` avec KSC,
  cf. legacy `docs/PROTOCOL-phase4.md`, `docs/AUTH_EPI.md`).
- Preuve du « qui initie » côté téléphone : le logcat legacy `PTC.CONN.LanConnectProcessor:
  onScpSuccess` est émis quand le client SCP du téléphone a abouti
  (`af/sources/lg/q.java:48-52` `k(jf.a, uf.x)` → `sf.b.b("LanConnectProcessor", "onScpSuccess")`).

### 2.2 EPI : **le téléphone est aussi client**, vers `PC:46888` (puis 47888/48888)

Dès `onScpSuccess`, la couche datatrans du téléphone ouvre l'EPI vers le PC. Port constant
côté téléphone : `WifiConnectionParam` `fi/d.java:12` (`this.f13052b = 46888`),
`PortInUseFixTool` `oi/a.java:13` (`{46888, 47888, 48888}`), et un appelant explicite
`wg/c.java:485` (`new tg.c(str, b11, qVar, 46888, null)`). Logcat legacy : `PTC.DATATRANS.
EpiClientFsm: Client start connect server` → `TcpSocketConnectionImpl: Connect to *5.75 port
:46888` (`docs/EPI.md:25-29`). Le PC (dsp-service, `epi.py`) reste **serveur** sur
46888/47888/48888 : PD OFFER/ANSWER, AUTH 16/17/18 (HMAC-SHA512(ksc)), puis Capex
(`08 01`/`08 02`/`08 04`) → `ACCESSORY_STATE_AVAILABLE`, canal TL chiffré, databus.

### 2.3 Ce que le PC doit émettre pour que l'**UI officielle 16.0.33** affiche « connecté »

Le main 16.0.33 (`module 31`, `CONNECTION_MAIN`) ne reçoit l'état de connexion que par
l'événement natif `connect_callback` (id `BRIDGE_EVENT.CONNECT_CALLBACK`, module 8) :

```js
// 16.0.33 module 31 (background.js@175988) — subscribe(M.BRIDGE_EVENT.CONNECT_CALLBACK, …)
t = JSON.parse(n), Ne(t, e), …               // n = une chaîne JSON
// Ne (background.js@186650 "callbackRes is:"):
if ("onConnectRequested" === e.event) { if (!mainWinIsFouces()) pe(e) }       // notif « autoriser »
else if ("onConnected" === e.event) {
    G.set("CurrentConnectedDevice", e.data.device_id);
    ae.connectCallbackInfo = e.data;                                          // device_type, device_address,
    …                                                                         // is_same_account, connect_type,
    Y.emit("connect-device-success", e);                                      // device_id, device_name, lan_ip…
}
else if ("onDisconnected" === e.event) { … ae.connectCallbackInfo = null; … }
else if ("onError" === e.event) { … }
```

Puis, immédiatement après `connect_callback`, le main interroge DSP
(`background.js@176238` `GET dspipc /get_remote_device?scope=1&params=`) et fait
`JSON.parse(e.data)` ; il attend `lan_ip` (ex. `"192.168.42.1:…"`) et stocke l'adresse
(`G.set("device_addressId", t.lan_ip.split(":")[0])`). `connect_callback` doit donc être
émis sur `/tmp/oplus-dsp-event` avec `msg` = **chaîne JSON** `{"event":"onConnected","data":
{device_id, device_name, device_type, device_address, is_same_account, connect_type, …}}`
(ou `onConnectRequested` avant acceptation utilisateur ; refus → `/reject_connection`).
Le shim neon-bridge expose déjà `connect_callback` (`harness/shims/neon-bridge/events.js:24`).

Capacités & bouton/carte : sur `SWITCH_STATUS` databus (clé `switchStatus` reçue sur
`Oplus_MacConnect`), module 31 met à jour `ae.CastAbility/GameCastAbility/Resolution/
PhoneModel`, calcule `isHaveCastAbility`, `isGameCastAbility`, `isCastButton` via module 15
(`getHaveShowCastButton` `background.js@138815` : exige `CastAbility >= IsSupportCastVersion`
et comparaison de versions ; PC → `HAVE_CAST_ABILITY` `background.js@171577`) et émet
`HAVE_CAST_ABILITY`. **Sans ce `switchStatus` relayé par dsp-service depuis le téléphone, la
carte PC de l'UI 16.0.33 reste sans bouton cast.**

### 2.4 Ce que le téléphone affiche (« connecté », panneau, « Projeter »)

- Pile PTC : `ACCESSORY_STATE_CONNECTED` → `QUERYING` → Capex `AVAILABLE` (legacy
  `docs/AUTH_EPI.md` §5, `docs/ODMF_CAST.md`). L'UI O+ Connect est alors notifiée par
  l'ONet SDK du plugin : `OnetSdkWrapper.java:76-99` (`onDeviceConnected(ONetDevice)` →
  `isNotPadOrPcType` filtre, puis `mOneConnectCallBack.onConnected`) ; le panneau PC
  (`PcDetailPreferenceFragment`) s'appuie sur les propriétés `same_account=true`,
  `last_dev_version`, et l'état de connexion pour activer `mMirrorPreference`
  (`setMirrorPreferenceEnable`, `pcc/.../PcDetailPreferenceFragment.java:822-827`).
- Côté 17.7.30 legacy, ce sont `DeviceState.CONNECTED` + `accountState=SAME_ACCOUNT` qui
  rendent le device « connectable » et alimentent `CastDeviceUtils.fetchDeviceInfo`
  (`docs/OFFICIEL-TELEPHONE.md` §4).

---

## 3. Cast : `phone_start_mirror`, réponse PC, MediaProjection

### 3.1 UI officielle 16.0.33 — de `phone_start_mirror` à `/start_mirror`

`phone_start_mirror` est une **clé databus reçue du téléphone** sur le topic **`Oplus_MacConnect`**
(module 18 : `PHONE_START_MIRROR:"phone_start_mirror"`, `MAC:"Oplus_MacConnect"`), soit
l'événement `on_topic_received` (`topic_name:"Oplus_MacConnect"`, `topic_message:
"{\"key\":\"phone_start_mirror\",\"value\":\"{…}\"}"`) sur `/tmp/oplus-dsp-event` :

```js
// module 91 databusManager — topicMacReceived (background.js@630878)
const t = e && e.topic_message, n = JSON.parse(t), i = n.key;
…
else { const e = JSON.parse(n.value); this.emit(r.a.PHONE_START_MIRROR, e); }
```

```js
// module 31 — b.a.on(k.a.PHONE_START_MIRROR, …) (background.js@139742/199132)
b.a.on(k.a.PHONE_START_MIRROR, async e => {
  let t = d.a.getNewKey();
  e.phoneCastMode
    ? (e.phoneCastMode == p.a.common && t.dev.CastAbility >= 1e3 ? (log("phoneStartMirror have common cast ability"), ge(e)) : …)
    : t.dev.CastAbility >= 1e3 ? (…, ge(e)) : log("phoneStartMirror have no cast ability")
}),
function ge(e) {
  …; let t = { deviceType: ae.connectCallbackInfo.device_type, ip: ae.connectCallbackInfo.device_address,
      isSameAccount: ae.connectCallbackInfo.is_same_account, deviceId: ae.connectCallbackInfo.device_id,
      deviceName: ae.connectCallbackInfo.device_name, castMode: e.phoneCastMode ? parseInt(e.phoneCastMode) : 0,
      castType: e.phoneCastMode ? p.b.esportsScreenCast : p.b.mirrorScreen, action: "start" };
  Object(I.a)(t);      // I = module 83, export a = z : entrée CastManager
}
```

Chaîne module 83 (`CastManager`, export a `z`, 16.0.33 `background.js@605735` « castStart obj ») :

1. `z(e)` → `G(e, Y)` : `O.start("cast")` **spawn `<install>/app_process/cast_service/phoneCast.exe`
   argv `["1","0"]`** (module 83 `getProdProcessPath` `background.js@596013` ; chemins
   `cast-service/output/win/phoneCast.exe` en dev), puis `registerIpcEventCallback` qui
   `I.default.subscribeCast("cast_callback", …)` (`background.js@607133`/`@607204`) et attend
   **`cast_service_enable`**. Tant que `cast_service_enable` n'arrive pas, l'action est mise
   en file (`j`=`actionMap`, `x`) ; `cast_service_unable` → retry **20 × 500 ms** puis
   `app_cast_fail` (si `componentName`).
2. À `cast_service_enable` : `O.castServiceStatus = true` puis exécution de `Y(e)` :

```js
// module 83 Y(e) — background.js@611721 "start http request: startMirror, obj = "
await Object(R.n)();                       // R = module 15 : GET /get_channel_local_ip?scope=1&params=
const S = {
  remote_device_type: e.deviceType, local_device_type: y,      // y = isMac ? 0 : 1 (→ 1 sous Linux/Win)
  component_name: e.componentName || "", remote_device_ip: e.ip, is_same_account: e.isSameAccount,
  version: o.a.getAppVersion(), deviceId: e.deviceId, phone_name: e.deviceName,
  local_ip: R.v, image_quality: n /* "auto" par défaut */, welt_auto_hide: a /* true */,
  show_front_windows: i /* false */, current_language: process.env.LOCALE, audio_output_source: _ /* 0 */,
  main_window_bounds: T, application_name: e.application_name || "", cast_mode: v, mirage_from: e.mirage_from,
  shortcut_key: …, ...(e.notify_key && {notify_key: e.notify_key}),
  phone_width: d.b.Resolution…, phone_height: d.b.Resolution…, phone_model: d.b.PhoneModel
};
const A = await Object(N.a)(o.a.getCastUrl(), "GET",
  `/start_mirror?scope=1&params=${btoa(unescape(encodeURIComponent(JSON.stringify(S))))}}`);
//  ^ background.js@613048 : l'URL se termine littéralement par "}}" (bug officiel 16.0.33, à préserver)
```

À noter (16.0.33 vs 17.100.10) : pas de clé `theme` ; `phone_width/height` depuis
`d.b.Resolution` ; `shortcut_key` défaut `g.c` (`PATCH`/`CAT` module 71).

### 3.2 `cast_callback` — événements attendus par l'UI 16.0.33 (module 83, `@607204`+)

Le callback reçoit une **chaîne** `l` telle que `JSON.parse(l)` = `{event, msg}` (double
encodage natif `{event:<nom>, msg:<JSON en chaîne>}`) ; `switch (E.event)` :

| `event` | Traitement UI 16.0.33 |
|---|---|
| `cast_service_unable` | retry 20 × 500 ms, sinon `app_cast_fail` |
| `cast_service_enable` | `castServiceStatus=true` (msg ignoré), exécute les casts en attente → `Y(e)` `/start_mirror` |
| `onImageQualityChanged` / `onAudioOutputChanged` / `onShowFrontWindows` | ré-émet tel quel au renderer |
| `onCastSuccess` | `T = JSON.parse(E.msg)` ; si `T.component` → app cast (`castScreenApps`, `appCastScreenStatusChanged=1`) ; sinon `U(1)` → `castScreenStatusChanged=1` + databus `{is_opened:true,timestamp}` |
| `onCastFailed` | `JSON.parse(E.msg)` ; si `component` → `app_cast_fail` |
| `onCastEnd` | `JSON.parse(E.msg)` ; `leftWindow==0` → `onAudioOutputChanged {audio_output:4}`, `U(0)` |
| `firstUnlockToast` | `JSON.parse(E.msg)` `isAllowUnlock` → `CHANGE_SCREEN_PROJECTION_LOCK_STATE` |
| `onAutoGameCasted`, `onHelpCallback`, `onMirageNotInWhiteList`, `dropFile` | divers |

⚠️ `cast_service_enable` : ne **pas** exiger un `msg` JSON (il n'est pas parsé). Les autres
branches font `JSON.parse(E.msg)` dans un `try/catch` : un `msg` vide/invalide rejette la
promesse et fait `O.stop()` (`registerIpcEventCallback end result:false`).

Autres points cast du main 16.0.33 : `/change_image_quality?scope=1&params=btoa({image_quality:e})`
(`background.js@603127`), `/change_welt_auto_hide` (`@603583`), `/change_audio_output`
(`@604045`), `/change_show_front_windows` (`@604559`), `/change_set_short_cut_key`
(`@605350`), `/start_gamecast_setting` (`@615132`), `/stop_mirror?scope=1&params=btoa({component_name})`
(`@606196`), `/stop_all_cast?scope=1&params=btoa("")` (`@613971`), et avant `/start_mirror`
le module 15 `Se()` : `GET dspipc /get_channel_local_ip?scope=1&params=` puis
`JSON.parse(e.data).ip` (`background.js@138504-138571`) — dsp-service doit répondre `data` =
**chaîne JSON** `{"ip":"192.168.42.1"}` (le socle le fait, `src/dsp-service/main.py:328-333`).

### 3.3 Réponse PC de la génération 17.x (`rsp_odmf_key` / `CastParams`) — legacy validé

Dans la génération **17.7.30 / HeyCast 17.1.3** (CPH2791, `p054pc.cast`, cible des docs
legacy), le PC ne « lance » pas le cast via `/start_mirror` : il publie sur le databus TL
(topic `Oplus_Cast`, clé `cast_ability_sync`, code 50) un `CastMessage` dont `msg_cmd =
"rsp_odmf_key"` et `msg_body` = JSON **en chaîne** :

```json
{"port":7236,"client_id":1,"odmf_auth_info":"{...}","server_ip":"192.168.42.75",
 "component_name":"","notifyKey":"","privacyProtect":false}
```

Références (extraits versionnés dans `docs/reverse/apk/extraits/opsynergy/` + docs) :
- `p054pc/cast/constants/CastDispatchMessage.java:12` : seules les clés `cast_ability_sync`
  (50), `pc_control` (60), `input_service` (61), `key_events` (23), `mirage_start` (6),
  `mirage_stop` (7) sont routées ;
- `p054pc/cast/scene/CastSceneManager.java:1663-1672` : `type != 50 → return` ;
  `msg_cmd == null || msg_body == null → return` (silencieux) ;
- `CastSceneManager.java:1031-1035` : `handleOdmfKeyReceived` refuse si `port == -1` ou
  `odmf_auth_info == null` ; sinon `setNearFieldAuthInfo` → `startCast()` (miroir si
  `component_name` vide, sinon `startMirageCast()`), `docs/OFFICIEL-TELEPHONE.md` §3.1 ;
- `odmf_auth_info` = `{id, public_key(base64 DER P-256), timestamp, auth_version:1}` (le champ
  `id` est **obligatoire**, sinon `SigIdentityAuthHelper` chiffre 0 octet) — `docs/ODMF_CAST.md` ;
- le téléphone ouvre alors **deux sockets TCP vers `PC:7236`** (bus vidéo + bus audio, ODMF
  signaling : `OdmfAuthRequest` immédiat, `OdmfAuthResponse`, `AuthSuccess`
  (`encrypt_cipher` = `id` + `key`), `PairRequest` chiffré, `PairSuccess`, `start_play`),
  puis offre WebRTC `recvonly` H265 (`docs/ODMF_CAST.md`, `docs/ETAT-CAST.md`).
- Le consentement MediaProjection y était piloté par le PC via la clé databus
  `screen_record_authorize` `{allow_value: 0|1}` (réponse à la demande du téléphone) — corrigé
  en `allow_value: 1` dans `docs/ETAT-CAST.md` (2026-11-13). **Cette clé n'existe pas dans
  les APK 14.x de l'émulateur** (§3.5).

### 3.4 Consentement MediaProjection dans l'APK de l'émulateur (`Screencast` 14.0.004)

C'est **`com.oplus.cast` qui demande le consentement lui-même** (aucun aller-retour PC pour
ça) :

```java
// scr/sources/com/oplus/cast/service/CastService.java:891-962 (Binder g.a(DeviceInfo,lVar,Bundle))
if (!audioPermission && "SYNERGY_TV".equals(deviceInfo.f())) return -3;
if (bundle == null) bundle = new Bundle();
bundle.putBoolean("api_more_info", true);                 // clé ajoutée par le service
if (b(deviceInfo, bundle)) {                              // = isNeedScreenRecordDialog (voir ci-dessous)
    d.a("CastService", " isNeedShowRecordView true ");
    if (lVar != null) lVar.c();                           // onShowRecordVideoDialog (callback SDK)
    a(CastService.this.j, new synergy.e() {               // lance RecordVideoPermissionActivity
        public void a() { lVar.a(); b.this.a(deviceInfo, bundle); }  // onAllow
        public void b() { lVar.b(); }                                // onDisAllow
    });
    return 0;
}
…
com.oplus.cast.engine.impl.synergy.b.a(CastService.this.j).b();  // token compat pré-autorisé
lVar.a();                                                          // onAllow sans dialogue
a(deviceInfo, bundle);
```

```java
// CastService.java:968-974 — b(DeviceInfo,Bundle)
if (!com.oplus.cast.b.b.a(deviceInfo, bundle)) return false;
d.a("CastService", "isNeedScreenRecordDialog true");
return com.oplus.cast.b.d.b(CastService.this.j)
    && com.oplus.cast.engine.impl.synergy.b.a(CastService.this.j).a() == null;
// CommonUtil.a(DeviceInfo,Bundle) (scr/.../cast/b/b.java:273-279) :
//   bundle.getBoolean("api_more_info", false) && Build.VERSION.SDK_INT > 30
//   && deviceType ∈ {SYNERGY_PC, SYNERGY_TV, SYNERGY_PAD}
// DlnaUtils.b(Context) (scr/.../cast/b/d.java:271-283) :
//   SharedPreferences "com.oplus.cast.service_config" -> allow_show_record_video_dialog (défaut true)
```

- **Ouverture** (`CastService.java:976-987`) : `new Intent(context, RecordVideoPermissionActivity.class)`
  + `FLAG_ACTIVITY_NEW_TASK`, `RecordVideoPermissionCallbackUtil.a(CastService.g)` (callback
  statique `scr/.../cast/b/l.java:27`), `CastService.t = eVar`, puis `startActivity`.
- **`RecordVideoPermissionActivity`** (`scr/.../cast/ui/RecordVideoPermissionActivity.java`) :
  `onCreate` (`:24`) → `f.a()` (`scr/.../cast/b/f.java:9-12`) renvoie **toujours `false`**
  → `startActivityForResult(h.createScreenCaptureIntent(), 1008)`
  (`:74`, `DataTypeConstants.STATIC_EVENT_TYPE = 1008`, `scr/.../statistics/
  DataTypeConstants.java:18`). `onActivityResult` (`:93-117`) : si `requestCode==1008 &&
  resultCode==-1` → `h.getMediaProjection(resultCode,intent)` puis `l.a().a(mediaProjection)`
  ; sinon → `l.a().a()` (disallow) ; `finish()` dans tous les cas.
- **Ce qui le fait tenir** : l'activité `RecordVideoPermissionActivity` doit rester vivante
  jusqu'à `onActivityResult(1008)` (dialogue système `MediaProjectionPermissionActivity`
  par-dessus). Le callback statique `l.a()` et `CastService.t` doivent être posés. Côté
  système Android 14 : l'appelant `com.oplus.cast` doit pouvoir lancer l'activité (service
  en arrière-plan → `startActivity` peut être bloqué par BAL ; l'exception est seulement
  loguée : `catch (Exception e) { d.d("CastService", e.getMessage()); }`, `CastService.java:984`).
- **Ce qui le referme en échec** : `finish()` prématuré / activité tuée / tâche retirée
  (le système retire `MediaProjectionPermissionActivity` dès que l'appelant meurt ou que le
  résultat est annulé) → `l.a().a()` → `CastService.g.a()` → `CastService.t.b()` →
  `synergy.e.b()` → `onDisAllow` ; côté SDK, `CastSceneImpl.StartMirrorCallBack.
  onScreenRecordAuthorize(1)` (`pcc/.../CastSceneImpl.java:177-197`) envoie
  `sendAuthorizeResult(ON_DISALLOW)` et `SceneDispatcher.dispatch(35, "", null)` — le cast
  échoue (`disconnect_type=media_failed`, `virtualDisplay is null`).
- **Contournement officiel (préférence)** : si `allow_show_record_video_dialog=false`
  (`shared_prefs/com.oplus.cast.service_config.xml`, ou case à cocher du dialogue COUI qui
  écrit `d.a(ctx, false)` quand `i==true`, `RecordVideoPermissionActivity.java:44-45`), alors
  `CastService.b()` renvoie `false` → **pas de dialogue**, `lVar.a()` + `startMirror`
  directement, et le token MediaProjection est obtenu par
  `MediaProjectionOperation.b()` (`scr/.../cast/engine/impl/synergy/b.java:99-136`) :
  `getMediaProjection(-1, com.oplus.compat.media.a.a.a(pkg, uid))` — Epona
  `IMediaProjection.createProjection` (`scr/.../compat/media/a/a.java:13-22`).
  Avec ce même mécanisme, le bouton positif du dialogue COUI (branche `f.a()==true`, ici
  morte) obtient le token sans passer par `onActivityResult`.
- Si `b()` est vrai (cas normal) : `RecordVideoPermissionActivity.java:99-104` appelle
  `l.a().a(mediaProjection)` → `CastService.g.a(MediaProjection)` (
  `CastService.java:71-86`) → `MediaProjectionOperation.a(mediaProjection)` + `CastService.t.a()`
  → `b.this.a(deviceInfo,bundle)` → `startMirrorOnAllow`.
- `synergy.b.a(ctx).a(MediaProjection)`/`b()` : `MediaProjectionOperation` (`b.java:71-215`),
  `createVirtualDisplay(pkg, w, h, dpi, surface, …)` (`:152`), callback `onStop`
  (`:31-52`) qui, si `isAlreadyCasting`, libère et envoie un message `100` au service.
- **Déclencheur initial côté téléphone (14.10.90)** :
  `CastSceneImpl.startCast()` (`pcc/.../wisecast/CastSceneImpl.java:747-800`) construit un
  `CastDevice` (`:754-765`) et appelle `HeycastSdkWrapper.startMirror(castDevice,
  buildStartMirrorExtends, …)` (`:777`) → `HeycastSdkWrapper.java:336-466` :
  `HeyCastClientManager.needWaitScreenRecordAuthorize` puis `startMirror(castDevice,
  mScreenRecordAuthorizeCallback, extend)` ; ou l'entrée « panel » envoie
  `sendPcStartMirrorCmd` sur le databus ONet topic **`Oplus_PcConnect`** (`{key:
  "OneSpacePcStartMirror", value:"1"|"2"}`) — `pcc/.../PcDetailPreferenceFragment.java:785-790`
  et `pcc/.../util/Config.java:117` (`DATABUS_PC_ONE_SPACE_START_MIRROR`) ; le sens
  « PC me demande de projeter » passe par `WiseConnectScene.java:209-211` /
  `PcCastEngineService.java:470` (dispatch scène 3 = `SceneDispatcher.dispatch(...,3,"",null)`).

### 3.5 ⚠️ Génération des APK de l'émulateur : cast = **HeyCast RTSP** (`Oplus_PcConnect`/ONet), pas ODMF

Preuves dans les APK du téléphone (14.10.90 / 14.0.004) :

1. **Aucune trace de la génération 17.x** : `strings` sur `opsyn_dex`, `pcc_dex`, `disc_dex`,
   `scr_dex`, `af_dex` → `Oplus_MacConnect`, `Oplus_Cast`, `cast_ability_sync`,
   `rsp_odmf_key`, `pc_devicetype_supportodmf`, `phone_start_mirror` : **0 occurrence**.
   Les seuls topics databus sont `Oplus_PcConnect`, `Oplus_PadConnect`, `Oplus_LinkerConnect`
   (`pcc/.../DataBusCoreManager.java:93-95`, `Config.java:126-130`), véhiculés par le SDK
   ONet `com.oplus.onet.IONetService`/`DatabusClient`.
2. **Le cast est un serveur RTSP sur le téléphone** (HeyCast) et non le client ODMF d'un
   serveur PC :
   - `scr/.../cast/engine/impl/synergy/h.java:63` `private int u = 7236;` ; `:442-455`
     `rtsp_port` doit être ∈ 7236..7238 pour `SYNERGY_PC` ; `:741-745`
     `prepareMirror mMirrorUri: rtsp://<str>:<port>` ;
   - `scr/.../cast/engine/impl/synergy/nativeapi/RemoteDisplayNative.java:95,124,170-173` :
     `System.loadLibrary("heycastcore")` puis `nativeListen(deviceInfo.b() + ":" + port, str,
     flag)` — **le téléphone écoute** (`nativeListen`), le PC se connecte en RTSP client ;
   - `scr/.../CastService.java:891+` : `startMirror(DeviceInfo)` → `SynergyEngine` (nom
     `SynergyEngine` dans les logs) ; types `SYNERGY_PC` = PC cible.
3. **Côté PC officiel 16.0.33** : la seule chaîne cast est `phoneCast.exe` (`cast-service`,
   `/start_mirror`) + databus `Oplus_Cast` (interne au cast-service, legacy §3.3 : PC =
   serveur de signalisation ODMF 7236, téléphone client). L'UI 16.0.33 ne connaît ni
   `Oplus_PcConnect` ni `OneSpacePcStartMirror` ni `Synergy_*`.

**Conséquence** : avec les APK injectés actuels, la découverte/appairage (PTC) peut aboutir
si §1.6 est corrigé, mais **le cast ne peut pas suivre la chaîne 16.0.33** (`phone_start_mirror`
n'existe que dans la génération 17.x ; le 14.x attend un PC « HeyCast/PC Connect » qui
connecte `rtsp://phone:7236`). Deux options pour @lead :

- **A (recommandée pour le 1:1 avec l'UI 16.0.33)** : injecter dans la GSI les APK de la
  génération 17.x (`OPSynergy` 17.x avec `com.oplus.linker.pc.cast` p054pc + `com.oplus.cast`
  HeyCast 17.x porteur ODMF), qui sont aussi la source des extraits
  `docs/reverse/apk/extraits/`. La pile PTC/AF du GSI est déjà la bonne (mêmes ports/format).
- **B** : garder 14.10.90 et écrire côté PC un récepteur HeyCast RTSP + publier les clés
  ONet attendues (`Oplus_PcConnect`/`OneSpacePcStartMirror`, `PcOneSpaceTopic`/`ResPcVersion`)
  — c'est un autre produit, pas l'UI 16.0.33 `/start_mirror`.

---

## 4. UI officielle **16.0.33** : contrat attendu de dsp-service / cast-service

### 4.1 dsp-service — HTTP sur `/tmp/oplus-dsp-ipc` (module 4 `getDspUrl`, patch P04)

| Appelé par (module / offset `background.js`) | Requête | Attendu |
|---|---|---|
| module 31 `@175470` | `GET /init?scope=1&params=btoa({"user_path":<home>})` (timeout 20 s) | `{status:200,…}` ; déclenche `RESTART_DISCOVERY_AFTER_INIT_SUCCESS` |
| module 91 `registerApp` `@633341` | `GET /register_app?scope=1&params=btoa({"app_name":…})` | `status 200` ; l'`app_id` utilisé par le JS vient de l'**événement** `on_register_app_result` |
| module 77 `@573938` / `@574050` / `@574463` | `GET /create_publisher?scope=1&params=btoa({app_id,topic_name,topic_tag:0})` ; `GET /create_subscribe?scope=1&params=…` | topics `Oplus_MacConnect` + `Oplus_HeySynergy_PcConnect_SyncNotification` (+ suffixe `_Subscriber`/`_Publisher`, module 18) |
| module 77 `O` `@224978`/`@225099` | `GET /publish_message?scope=1&params=btoa({app_id,topic_tag:0,topic_name,msg})` — `msg` = **chaîne** `JSON.stringify({key,value})` | `status 200` |
| module 77 `d()` (`pcAbility`) `@575699` ; `A()` (`MacClientVersion`) `@576272` | publiés par module 91 `handleNotificationInit` (`@633057`) au `dbs_status` OK | value = `{PCVersion, CastAbility, GameCastAbility, Synergy_CastUnlock_Version, crossdeviceClipboardVersion, Notice_ClipBoard, Notice_CrossDevice, Notice_MaterialFlow, Synergy_CastUnlock_Mode}` |
| module 15 `Se()` `@138504` | `GET /get_channel_local_ip?scope=1&params=` | `data` = **chaîne JSON** `{"ip":"<ip>"}` (alias de `/get_channel_local_ip_with_device_id` ; socle fait déjà) |
| module 31 `@176238` | `GET /get_remote_device?scope=1&params=` (juste après `connect_callback`) | `data` = chaîne JSON device avec `lan_ip` (ex. `ip:port`), `device_id`, `device_name`, `device_type`, `is_same_account`, `connect_type`, `device_address` |
| module 31 `@190540` | `GET /reject_connection?scope=1&params=btoa({connect_type,device_id,device_address})` | refus de connexion (timer 20 s de la notif `onConnectRequested`) |
| module 31 `me()/fe()` `@198622` | `GET /get_feature_enable?scope=9&params=btoa({feature_id_list:[1,2]})` | `data` = chaîne JSON `[{"feature_id":1,"is_enable":…},{"feature_id":2,…}]` |
| module 31 | `GET /cancel_all_connection?scope=1&params=btoa(…)`, `/update_device_status?scope=9&params=btoa(…)` (`@~178xxx`), `/statistics_setting?scope=10` | `status 200` |

### 4.2 dsp-service — événements sur `/tmp/oplus-dsp-event`

Format officiel (shim `harness/shims/neon-bridge` + CONTRATS-DSP §1) : ligne JSON
`{"event":"<id>","msg":"<JSON en chaîne>"}` ; le callback JS reçoit `msg` **comme chaîne**,
qu'il re-`JSON.parse`. IDs consommés par 16.0.33 : `databus_callback`, `connect_callback`,
`child_process_callback`, `account_status`, `bind_service`, `ptc_exit`, `onNetworkChange`,
`onPeerDeviceInfoChanged`, `onAgentFound`, `onAgentLost`, `onLogBroadcast` (module 8/31/91).

`databus_callback` (module 31 `@175799` → module 91 `handleDataBusCallback` `@175875`) :
`JSON.parse(msg)` = objet `{event: …}` ; événements internes attendus :

| `event` | Effet module 91 |
|---|---|
| `databus_callback_enable` | `registerApp()` → `GET /register_app` |
| `on_register_app_result` (`{app_id}`) | `this.appid = app_id` puis `registApi()` : `create_publisher/subscribe` (`Oplus_MacConnect`, notification ×2) |
| `on_dbs_status_result` (`{dbs_status:2}`) | `o.a.emit(DBS_STATUS_IS_READY)` + `handleNotificationInit()` (`MacClientVersion`, `pcAbility`, `getLoclIp`) ; **P07** : le bug officiel `c.getLoclIp` non fonction → déjà patché harnais (n'envoyer cet événement qu'avec le patch P07 actif) |
| `on_topic_received` (`{app_id,topic_name,topic_tag,topic_message}`) | `topic_name == "Oplus_MacConnect"` → `topicMacReceived` (clés `batteryInfo`, `apInfo`, `http_msg`, `switchStatus`, `phone_start_mirror`, `VerificationCode`, `all_recent_app`, `install_app`/`uninstall_app`, `Notice_*`, `incallui_info`, `clipboard_*`, `DeleteVerificationCode`, `PcClickVerificationCode`) ; `topic_name == Oplus_HeySynergy_PcConnect_SyncNotification_Publisher` → notifications |

`connect_callback` (module 31 `@175988`) : `JSON.parse(msg)` = `{event:"onConnected"|
"onConnectRequested"|"onDisconnected"|"onError", data:{…}}` (cf. §2.3). Émis sur le même
flux `dspevent` (le shim natif officiel y expose aussi `connect_callback`, Rust
`ipc_pipes_event.rs`).

### 4.3 cast-service — HTTP `/tmp/oplus-cast-ipc` + événements `/tmp/oplus-cast-event`

- **Spawn** : module 83 `O.start("cast")` → `phoneCast.exe ["1","0"]` (16.0.33 :
  `<install>/app_process/cast_service/phoneCast.exe`). Mode réglages : `["1","1",<PhoneModel>]`.
- **Séquence** : le main s'abonne à `cast_callback` (`subscribeCast`, `@607204`) **avant**
  `/start_mirror` et attend `cast_service_enable`. Le service doit donc émettre
  `{"event":"cast_callback","msg":"{\"event\":\"cast_service_enable\"}"}` dès qu'il est prêt
  (ou `cast_service_unable`, retry 20 × 500 ms).
- **Endpoints** (tous `GET`, `scope=1&params=btoa(JSON)` ; `/start_mirror` avec le suffixe
  `}}` **littéral** du `@613048`, à accepter tel quel) :
  `/start_mirror`, `/stop_mirror` `{component_name}`, `/stop_all_cast` `""` (=`btoa('""')` =
  `IiI=`), `/change_image_quality` `{image_quality}`, `/change_welt_auto_hide`
  `{weltAutoHide}`, `/change_audio_output` `{audio_output_source}`, `/change_show_front_windows`
  `{showFrontWindows}`, `/change_set_short_cut_key` `{…}`, `/change_theme`, `/start_gamecast_setting`
  `{show:true}`, `/change_hardware_acceleration` (avant 1er cast).
- **Params `/start_mirror` 16.0.33** (clés exactes, cf. §3.1 et `S` dans module 83) :
  `remote_device_type, local_device_type (=1 sous Linux), component_name, remote_device_ip,
  is_same_account, version, deviceId, phone_name, local_ip, image_quality, welt_auto_hide,
  show_front_windows, current_language, audio_output_source, main_window_bounds
  (x,y,width,height,is_focus), application_name, cast_mode, mirage_from, shortcut_key,
  notify_key?, phone_width, phone_height, phone_model`. **`local_ip` vient de
  `GET dspipc /get_channel_local_ip`** : sans réponse `{"ip":…}`, il part vide.
- **Événements** : ceux du §3.2, avec `msg` = chaîne JSON (valeur de `JSON.parse(E.msg)`).

### 4.4 Databus 16.0.33 — topics et clés utiles

- Topic **`Oplus_MacConnect`** (module 18) : PC → phone `pcAbility` (module 77.b,
  `@575699`), `MacClientVersion` (module 77.a, `@576272`), `Synergy_CastUnlock_Version`/
  `Synergy_CastUnlock_Mode` (module 83 `q`, sur `dbs_status` OK), `castExit` (module 91
  `PROCESS_EXIT`), `pcSsid` (module 91 `SEND_PC_SSID_TO_PHONE`).
  Phone → PC : `switchStatus`, `phone_start_mirror`, `batteryInfo`, `apInfo`, `http_msg`,
  `VerificationCode`, `all_recent_app`, `install_app`/`uninstall_app`, `Notice_*`,
  `clipboard_state_*`, `clipboard_data`, `incallui_info`, `DeleteVerificationCode`.
- Topics notification : `Oplus_HeySynergy_PcConnect_SyncNotification`,
  `…_Subscriber` (publisher côté PC), `…_Publisher` (subscribe côté PC) (module 18).
- ⚠️ La clé `phone_start_mirror` doit être publiée sur `Oplus_MacConnect` (pas `Oplus_Cast`)
  pour déclencher `ge()` → `/start_mirror` ; le topic `Oplus_Cast` (cast_ability_sync /
  `rsp_odmf_key`) appartient au **cast-service** (génération 17.x, §3.3).

### 4.5 Pièges 16.0.33 vérifiés dans le code

1. `/start_mirror?scope=1&params=<b64>}}` : le `}}` final est dans le littéral
   (`background.js@613048`) — ne pas « corriger » côté cast-service, accepter l'URL telle quelle.
2. `cast_service_enable` : `msg` non parsé ; `onCastSuccess/onCastFailed/onCastEnd/...`
   exigent un `msg` JSON valide, sinon la promesse de `registerIpcEventCallback` est rejetée
   et le service est arrêté (`O.stop()`).
3. `GET /get_channel_local_ip?scope=1&params=` (module 15 `@138504`) doit renvoyer `data` =
   **chaîne** JSON `{"ip":…}` ; `/get_remote_device` doit renvoyer `data` = chaîne JSON avec
   `lan_ip` (module 31 `@176238`), sinon le champ IP de l'UI et le `local_ip` de
   `/start_mirror` sont vides.
4. `dbs_status` OK déclenche `getLoclIp()` (inexistant dans le module 15) → P07
   (`docs/HARNESS-REPORT-16.md`) doit rester appliqué tant que dsp-service émet
   `on_dbs_status_result`.
5. `phone_start_mirror` n'est traité que si `getNewKey().dev.CastAbility >= 1000` (module 31,
   `@199132`) ; `isHaveCastAbility` côté UI compare aussi `CastAbility >= IsSupportCastVersion`
   (module 15 `@137309`/`@138815`). Un `switchStatus` sans `CastAbility` suffisant masque le
   bouton cast.

---

## 5. Checklist actionnable

**@pc-run / dsp-service (T2/T8)**
1. `sdp.py` : ajouter l'**écoute UDP 10150 + join 239.255.255.250** et la réponse `ANNOUNCE`
   (unicast à l'IP source :10150 et/ou multicast) sur réception d'un datagramme `QUERY`
   (`af/sources/up/c.java` + `sm/a.java:61` + `sm/x.java:38-41`) ; garder le serveur TCP 10150.
   Sans ça, découverte = « Introuvable » sur LAN sans cache.
2. Vérifier `CSP` de l'ANNOUNCE = port SCP réel (10152) — le téléphone compose `ip:CSP`
   (`ko/p.java:106`).
3. `connect_callback` : émettre `{event:"onConnected", data:{device_id, device_name,
   device_type, device_address, is_same_account, connect_type, …}}` (chaîne JSON dans `msg`)
   + `/get_remote_device` `lan_ip` ; relayer `switchStatus` / `phone_start_mirror` du topic
   `Oplus_MacConnect` (module 91 `topicMacReceived`) pour que l'UI 16.0.33 active la carte et
   déclenche `/start_mirror`.
4. cast-service : émettre `cast_callback` `{event:"cast_service_enable"}` à l'écoute, accepter
   `/start_mirror?...}}`, produire `onCastSuccess` avec `msg` JSON, gérer `onCastEnd`
   (`leftWindow:0`), `/change_*` et `/stop_mirror`.

**@phone-ui (T6)**
5. Émulateur : vérifier d'abord la **génération d'APK** (§3.5). Avec 14.10.90/14.0.004, le
   cast « O+ Connect » ne parle pas ODMF (`rsp_odmf_key`/`Oplus_Cast`) : il attend un PC
   HeyCast (`Oplus_PcConnect`/`OneSpacePcStartMirror`, RTSP serveur téléphone 7236-7238).
   Demander à @lead l'option A (injecter les APK 17.x déjà réversés) ou B (autre produit).
6. Consentement MediaProjection (Screencast 14.0.004) : le dialogue s'ouvre seulement si
   `api_more_info=true` + `SYNERGY_PC` + `Build>30` + `allow_show_record_video_dialog=true`
   (pref `com.oplus.cast.service_config`) et aucune MediaProjection active. Pour un test
   reproductible sans dialogue : passer `allow_show_record_video_dialog=false` dans les
   shared_prefs de `com.oplus.cast` (ou accepter la case du dialogue COUI) → auto-allow via
   token Epona `createProjection`. Si le dialogue s'ouvre et se referme : chercher dans
   logcat le `finish` de `RecordVideoPermissionActivity` / le refus BAL `startActivity`
   (`CastService.java:984`) ; l'activité doit vivre jusqu'à `onActivityResult(1008)`.

**@lead**
7. Décision génération d'APK (§3.5) + le point UDP multicast (§1.6) avant de relancer un
   scénario LAN complet.

---

## 6. Découverte LAN PTC côté téléphone — conditions exactes (réponses #26/#30 de @lead)

Cette section complète §1 pour répondre aux 4 questions posées à @apk-reverse ; toutes les
lignes citées viennent de la décompilation AccessoryFramework (`/tmp/decomp/af/sources`,
classes2 = `CpkitCallback/WifiImpl/fe.*`, classes3 = `sm/up/op/pp`).

### 6.1 Ce qui remplit `network_interface_states` et `adaptive_sdp_client_status`

- **Java → natif (classes2)** : `CpkitCallback.stateCallbackAP()`
  (`com/oplus/pantaconnect/CpkitCallback.java:1057-1062`) enregistre
  `registerNetworkCallback(new NetworkRequest.Builder().addTransportType(1).build(), wifiImpl.d)`
  — **transport 1 = WIFI uniquement**. `WifiImpl$b.onCapabilitiesChanged`
  (`com/oplus/pantaconnect/cpkit/WifiImpl.java:57-99`) ne fait rien si
  `!networkCapabilities.hasTransport(1)`, puis lit `WifiManager.getConnectionInfo()`
  (SSID, `Integer.reverseBytes(getIpAddress())`, fréquence) et appelle le natif
  `WifiImpl.invokeStateCallbackAP(new WifiInfo(ssid, ip, true, freq))` (l. 98) ;
  `onLost` pousse `("", 0, false, 0)` (l. 106).
- **Natif (libcpkit.so)** : `Java_com_oplus_pantaconnect_cpkit_WifiImpl_invokeStateCallbackAP`
  (strings : `adapter/src/platform/android/wifi.rs:102`), qui alimente
  `discovery/src/provider/adaptive_sdp_client.rs` (`AdaptiveAvailable interfaces:`,
  `attach_network_interface interface_type=` / `detach_network_interface`,
  `No IPv4 address for interface`, `Reopen DefaultNetworkClient ok. ipv4=`). Le statut
  `DiscoveryComponentStatus` exposé à `DiscMonitor` a 3 champs :
  `adaptive_sdp_client_status` (clé `"0"` = DefaultNetworkClient/WLAN, `"1"` =
  UsbTunnelClient ; `"0"` reste `"0.0.0.0"` tant que l'IP WLAN est nulle ou non attachée),
  `adaptive_sdp_server_status`, `network_interface_states` (map vide tant qu'aucun
  `attach_network_interface` n'a eu lieu). `adaptive_sdp_server_status: None` est normal
  (pas de serveur SDP adaptatif lancé tant que l'advert/discovery n'a pas ouvert le WLAN).
- **Conséquence pour le patch WifiImpl** : il faut à la fois (i) un callback réseau avec
  `hasTransport(1)` vrai (ou patcher la requête vers le transport 3 = ETHERNET) et (ii) une
  IPv4 non nulle. Attention à l'ordre des octets : `WifiImpl` fait
  `Integer.reverseBytes(getIpAddress())` **avant** `invokeStateCallbackAP` ; `getIpAddress()`
  Android est en little-endian. Pour annoncer `192.168.42.11`, la valeur à passer au
  constructeur `WifiInfo(ssid, ip, true, freq)` (champ `ip` déjà "reversed") est donc
  **`0xC0A82A0B`** (= -1062725109), et **`0xC0A82A0A`** pour 192.168.42.10 — pas
  `0x0A2AA8C0`. `WifiInfo` se construit avec `(String ssid, int ip, boolean state, int freq)`
  (`cpkit/utils/WifiInfo.java:97`).

### 6.2 Les deux autres verrous Java à lever (indépendants du natif)

1. **`LanAutomaticStrategy` (`op/x`) : ouverture des sockets LAN**
   - `op/d.create()` (`op/d.java:253-255, 303-311`) abonne `op/x.f22151g`
     (`qp/f0`, WifiConnectivityObserver) aux événements du bus (`e.k3` NetworkAvailable,
     `e.w1` NetworkLost, `e.j3` WifiApOn, `e.i3` WifiApOff, `e.u1`, `e.f0`) et, si
     `bg.a0.D()` (`ConnectivityManager.getNetworkInfo(TYPE_WIFI).isAvailable()`) est vrai
     au moment du `create()`, appelle tout de suite le handler WLAN.
   - **Source de l'événement `e.k3`** : `fe/d0.java:46-49` (`WifiNetworkReceiver.kt`)
     enregistre lui aussi un `NetworkRequest` **transport 1 uniquement**
     (`addTransportType(1).addCapability(12).addCapability(13).addCapability(15)`),
     et `fe/c0.onAvailable` publie `e.k3`. **Patcher `WifiImpl` seul ne suffira pas à
     re-déclencher l'ouverture des sockets** : il faut aussi que `fe.d0` émette `e.k3`
     (accepter le transport 3 / retirer le filtre transport) ou qu'un vrai réseau WIFI
     apparaisse. C'est probablement une 2e classe2 à patcher si le patch 13:46 ne montre
     rien.
   - Le handler WLAN (`op/v.java:21-40`) fait : `LanAdvertiser.f(WLAN, AD)` (même si AD
     `null`, c.-à-d. pas de compte) + boucle `op.c.g(WLAN, "Wlan is available")` →
     `LanDiscover.g` (`up/d.java:~760`).
   - `LanAdvertiser.f` (`op/d.java:338-412`) → `sm.b.b(WLAN)` = AndroidMultiLanServer
     (`sm/b.java:222-250`) qui ouvre `MulticastSocket(10150)` + socket "senseless"
     (`sm/x.java:38`, `sm/c0.java`) puis `sm.p.b(WLAN)` = AndroidTcpProbeServer
     (`sm/p.java:210-222`, `ServerSocket(10150)` non lié, `sm/o.java:141`) — c'est ce
     serveur qui accepte nos ANNOUNCE actuels.
   - `LanDiscover.g` → `sm.a.d(WLAN)` (`sm/a.java:120-150`) → `sm.h0.a.a(nif)` :
     `nif = v.d.g0()` = `NetworkInterface.getByName("wlan0"|"wlan1")`
     (`v/d.java:1001-1010`). `sm/x.a.b(nif)` (`sm/x.java:58-78`) crée un
     `DatagramSocket` **bindé à `<wlan0 IPv4>:10151`** ; si wlan0 n'a pas d'IPv4 →
     exception `"... does not have an IPv4 address."` → log `LanDiscover: openLanClient
     failed`. **Ce n'est pas réessayé** tant qu'aucun nouvel événement WLAN-available
     n'arrive (posé à la main après coup, wlan0 = 10.99.0.2/24 n'a donc rien déclenché).
2. **Client de découverte actif = `periodic_query` (`up/c`)**
   - `LanDiscover.d(xo.h)` (`up/d.java:529-...`) n'existe que si un client de découverte
     PTC appelle `startDiscovery`/`startGlobalDeviceDiscovery` (options `xo.c` =
     `DeviceDiscoveryOptions`, plan `w0(x0.LAN)`). Il crée le job `up.c` :
     `[Job(periodic_query)] In. intervalSec=1|5` (1 s si mode rapide, sinon 5 s),
     `timeoutSec` = durée de l'option. Chaque tick construit
     `QueryPacket(networkService="scp.device" [défaut], discoveryServicePort=10151
     [défaut], PDID=localProtocolDeviceId, AD=compte local ou "",
     deviceType=8 [PHONE], deviceName)` (`up/c.java:103-112`) et l'envoie par
     `up.b.b(bArr, NetInterfaceType.ALL)` → UDP `239.255.255.250:10150` sur chaque groupe
     client ouvert (`sm/a.java:56-100`). Au dernier tick : `fastQuery` = 3 envois espacés
     de 200 ms (`up/e.java`).
   - `LanDiscover.b(xo.p)` (`up/d.java:~514-580`) = probe TCP : envoie le même `QueryPacket`
     sur `ip:10150` via `sm.j` (`AndroidTcpProbeClient`, `sm/j.java:30-33`) — utilisé pour
     les adresses déjà connues (cache/cloud), pas pour la découverte initiale.
   - Côté réception : `LanDiscover.a(tp.c)` (`up/d.java:429-500`) traite `QUERY`,
     `ANNOUNCE`, `SENSELESS`, `GOODBYE`. Un **ANNOUNCE reçu en TCP par le ProbeServer** (nos
     paquets actuels) suit `up/d.java:431-500` : parse `AnnouncePacket.nativePackAnnounce`,
     log `onDiscoveredResult name=..., address=...`, puis `r0.a(new ko.k0(...))` →
     `no.y.a` (DiscoveredResultRouter) qui ne délivre qu'aux **clients de découverte
     actifs** ; sans client actif, le paquet est parsé puis jeté — d'où « ProbeServer
     Received size=166 » sans `onDeviceInfoFound`.
   - Réponse **QUERY → ANNOUNCE** (quand le téléphone émet un QUERY, vers notre PC) :
     c'est `LanAdvertiser.a(tp.c)` (`op/d.java:219-330`) : filtres `pp.d` en `f(pp.b)`
     (`pp.g` : refuse si `localDeviceName` vide ; `pp.l` : refuse si PDID distant ==
     PDID local ; `pp.m` : exige le switch « quick connect », `jo.d(1)`), puis
     `AnnouncePacket(networkService défaut, DSP=10151, CSP=10152, DMS=0, PDID local,
     AD local ou "", DT=8 [PHONE], DN, NSdata, VIP)` envoyé **en UDP unicast à
     `srcIP:QueryPacket.discoveryServicePort`** (= IP source du QUERY : 10151, le socket
     d'émission étant lui-même bindé sur 10151) ou renvoyé sur la connexion TCP probe en
     cours (branche `e.a`). `PDID` local : `p000do.g.b()` (SharedPreferences
     `fast_pair_sdk_preferences` / `sp_key_duid`, sinon SHA-256 du GUID) ;
     `DN` : `p000do.d.a()`.

### 6.3 Paquets à attendre côté PC (question 2 de #26 / #30)

| Sens | Transport | Contenu / adressage |
|---|---|---|
| téléphone → PC (découverte) | **UDP multicast** `239.255.255.250:10150`, socket émetteur bindé `<wlan0 IP>:10151` | `QUERY ...` (MAN `sdp/1`, `NS:scp.device`, `DSP:10151`, `PDID`, `AD`, `DT:8`, `DN`) toutes les 1–5 s + rafale `fastQuery` ×3/200 ms |
| téléphone → PC (probe) | **TCP** `<pc>:10150` | même `QUERY` (seulement pour adresses connues : cache/cloud/précédentes découvertes) |
| PC → téléphone (réponse) | **UDP unicast** `<src IP du QUERY>:10151` (= champ `DSP`) | `ANNOUNCE ...` (`DSP`, `CSP`, `DMS`, `PDID`, `AD`, `DT:6`, `DN`, `NS:scp.device`, `VIRTUAL_IP`) |
| téléphone → PC (réponse à un ANNOUNCE TCP) | TCP `10150` (connexion existante) | `ANNOUNCE` renvoyé sur la même socket (branche `e.a`, `'Ack-probe'`) |
| téléphone → PC (advert) | UDP multicast `239.255.255.250:10150` | advert périodique de l'advertiser (`LAnAdvertiser`); n'aboutit que si `LanDiscover` a ouvert un client et un client de découverte écoute |

Donc côté PC, en plus du TCP 10150 actuel : socket UDP `bind(0.0.0.0:10150)` +
`IP_ADD_MEMBERSHIP(239.255.255.250, iface 192.168.42.1/ocbr0)` et réponse `ANNOUNCE` en
**UDP unicast à l'IP source du QUERY, port = champ `DSP` du QUERY (10151)**. Si la trame
UDP du téléphone n'atteint pas le PC alors que le socket est lié à l'IP de wlan0 (netdev
sans medium), vérifier avec `tcpdump` ; remèdes dans l'invité : `ip route add 224.0.0.0/4
dev eth0` (la route multicast sortante ne dépend pas du bind de l'IP) ou bridge
wlan0↔eth0.

### 6.4 Compte O+ / AD (questions 3 et 4 — réponse ferme)

- **Calcul de l'AD** : `CpkitCallback.getLocalAccountHash()`
  (`CpkitCallback.java:813-822`) = `ff.a.b(<hash compte>.a(3))` → 3 octets en hex, repris
  tel quel dans `QueryPacket/AnnouncePacket.accountDigest`. Au unpack,
  `remoteAccountDigest` exige exactement 3 octets hex (`d.a(str).length == 3`, sinon
  `zp.g0.o`) : notre `AD: 2fe175` est **valide**.
- **Sans compte, la découverte LAN SDP et la réponse ANNOUNCE fonctionnent** :
  - réception d'un ANNOUNCE (`up/d.java:429-500`) : aucun test de compte ; si l'AD
    manque, `remoteAccountDigest = null` et le résultat `ko.k0` est bâti avec
    PDID/DT/DN/address/port seulement ;
  - réponse à un QUERY (`op/d.java:219-330`) : filtres `pp.g`/`pp.l`/`pp.m` seulement,
    pas de compte ; `AD` local vide autorisé (`str2 = ""` si `t0()` en erreur) ;
  - connexion SCP/EPI : `sameAccount` (`yf/h1`) est un flag d'affichage/confirmation,
    pas un refus de connexion.
- **Le compte n'intervient que pour** :
  1. `rp.f/g` NetRegisterCentral : `registerLanInfo`/`downloadLanInfo` (liste cloud des
     appareils du compte) → `Account not logged in`. Non bloquant pour découvrir un PC LAN ;
  2. filtre `pp.e` (LanAdvAccountDigestFilter) : **uniquement sur `SENSELESS`** (one-tap
     sans dialogue), exige un compte local valide ET égal à l'AD distant ;
  3. `PreconditionsForConnection` (`fh/m` : « remote accountDigest is empty! reject do
     senseless connect ») = chemin senseless uniquement.

→ Compte **non requis** pour découverte SDP LAN + réponse ANNOUNCE + connexion SCP/EPI
  (« Connecter ») ; requis pour la liste cloud et pour l'appairage « senseless ».

### 6.5 Déclencheur UI : l'écran « 添加新设备 » de 16.0.33 n'est PAS du PTC

- `com.oplus.linker.plugin.devicediscovery` (`SHOW_DEVICE_DISCOVERY` →
  `DeviceDiscoveryActivity`, écran 添加新设备) utilise **ONet** : `DeviceSearchingManager`
  → `DifferentLinkerWrapper.startSearch` → `OPPOSearchImpl.startSearch` →
  `ONetWrapper.startSearch` → `com.oplus.onet.ONetSdk.getInstance()` qui binde le paquet
  **`com.oplus.onet`** (`disc/sources/com/oplus/onet/ONetSdk.java:28`). Or sur l'image
  émulée `pm list packages` **ne contient ni `com.oplus.onet` ni service équivalent** →
  cet écran ne peut rien découvrir, et ne relie pas le SDP PTC (d'où l'absence totale
  de `LanDiscover periodic_query` même après 45 s d'écran ouvert).
- Le client PTC présent sur l'image est **MyDevices** (`com.heytap.mydevices`,
  `/my_stock/priv-app/MyDevices/MyDevices.apk`) : son dex embarque le SDK
  `com.oplus.pantaconnect.*` (dont `fusionservice.FusionDiscoveryParams`). C'est **la page
  à utiliser pour exercer le plan LAN PTC** (设备空间 → recherche d'appareils).
- Chaîne PTC : le client (MyDevices ou tout client du SDK) appelle le service de
  `com.heytap.accessory` (`DiscoveryRequestServerImpl`, `cn.c`/`cn.k` : méthodes
  `startDiscovery`, `startGlobalDeviceDiscovery`, `stopDiscovery`; protobuf
  `DiscoveryParams` + extension `device-discovery-sdk-extension-v1`, ou intent
  `wakeupAgent` avec extra `"startDiscovery"`, `cn/h0.java:296-303`) →
  `DiscoverContainer.start` → `LanDiscover.d(xo.h)` plan `w0(x0.LAN)` → job
  `periodic_query` (§6.2) → QUERY multicast. C'est aussi ce client qui est seul à
  pouvoir afficher l'appareil (`onDeviceInfoFound` → `DeviceConnectionServiceImpl` →
  permission `AGENT_FOUND`).
- Une page « O+ Connect » 17.x (absente de l'image, cf §3.5) serait l'autre client PTC.

### 6.6 Récapitulatif actionnable (ce qui manque dans l'ordre)

> **Mise à jour 13:57 (patch de TEST @lead, vérifié sur l'émulateur)** : le contournement
> « transport ETHERNET accepté + `v.d.g0()`→eth0 + `sm.b.h` transport 3 » rend
> `AndroidMultiLanServer` opérationnel sur eth0 (`userNif=[eth0 ... LISTEN JOIN],
> tcpServer LISTEN, ipv4=192.168.42.10`) et le téléphone a émis des datagrammes UDP
> (194 o.) vers `239.255.255.250:10150` à 13:56:48. Les étapes 1–2 ci-dessous (wlan0,
> IPv4 LAN) sont donc **remplacées par ce patch** ; il reste l'étape 3 (re-déclenchement
> UI PTC), l'étape 4 (client MyDevices/plan LAN pour afficher), l'étape 5 (répondeur UDP
> du PC) et le décodage du datagramme (§6.3 : le payload UDP est le **même texte SDP
> `QUERY`** que le probe TCP, produit par `QueryPacket.nativeUnpackQuery`, pas un format
> binaire distinct).

1. `wlan0` dans l'invité **avec une IPv4 du réseau LAN** : `192.168.42.11/24` (pas
   `10.99.0.2/24`), car (a) `sm.x.a.b` binde le socket de réception/émission sur cette
   IPv4:10151 et refuse sans IPv4, (b) l'IP source du QUERY et l'adresse de réponse
   attendue par le téléphone (`DSP:10151`) sont cette IPv4.
2. Patcher **les trois** points de filtrage transport (classes2) au lieu du seul
   `WifiImpl` : `CpkitCallback.stateCallbackAP` (`addTransportType(1)`),
   `WifiImpl$b.onCapabilitiesChanged` (`hasTransport(1)` + forcer l'IP/l'état/le SSID
   puisque `getConnectionInfo()` est vide : `WifiInfo("lan", 0xC0A82A0B, true, 5180)`),
   et `fe/d0.b` / `fe/c0` (WifiNetworkReceiver, `addTransportType(1)` + capacités
   12/13/15) pour que l'événement `e.k3` « Wlan is available » reparte après le patch.
3. Après pose de wlan0 + montage du patch : redémarrer `com.heytap.accessory`
   (et/ou re-broadcast WIFI_STATE_CHANGED) pour que `op/v` s'exécute **avec** wlan0
   déjà pourvue ; vérifier dans logcat `AndroidMultiLanServer open` /
   `ClientSocketGroup start ... nifName=wlan0` / au besoin `openLanClient failed`.
4. Ouvrir **MyDevices** (设备空间) et lancer la recherche (client PTC) — pas « 添加新设备 »
   d'O+ Connect 16.0.33. Logs attendus : `LanDiscover [Job(periodic_query)] In.`,
   `GeneralSocket uniCreate nifName=wlan0`, puis `onDiscoveredResult` /
   `onDeviceInfoFound` sitôt le PC répondeur UDP en place.
5. PC : ajouter le répondeur UDP multicast 239.255.255.250:10150 (ANNOUNCE unicast vers
   `srcIP:DSP`), cf §6.3.

---

### 6.7 Capture réelle (14:06:37, dsp-service.log) : le datagramme UDP 194 o. est un `SERVICE-PUBLISH`

Payload exact (décodé depuis `dsp-service.log` l. 786, `head=`/`hex=` après redémarrage
14:05:48 avec le logging de pc-run) :

```
SERVICE-PUBLISH * HTTP/1.1\r\n
MAN: "sdp/1"\r\n
NS: 4\r\n
DSP: 10150\r\n
CSP: 0\r\n
PDID: AA0000000003\r\n
DT: 8\r\n
DN: \r\n
VIRTUAL_IP: \r\n
TS: 1797512796389\r\n
NSDATA: YbN04OIvAiMACBU0kxIAEQIAAAAAsAAAAAAAAAAAAAABgBA\r\n
\r\n
```

- Ce n'est donc **ni un `QUERY` ni un `ANNOUNCE` du chemin `LanDiscover`** : c'est un paquet
  du **second étage SDP de `libcpkit.so`** (Rust `discoveryService`/`publishService`,
  `jni_sdp`/`jni_fusion_discovery`), méthode `SERVICE-PUBLISH` (variantes `SERVICE-QUERY`,
  `SERVICE-ACK` dans les strings). Il publie un **service** identifié par `NS` = `4`
  (et non le `NS: scp.device` du chemin découverte legacy), avec un `NSDATA` base64 de
  35 octets = `61 b3 74 e0 e2 2f 02 23 00 08 15 34 93 12 00 11 02 00 00 00 00 b0 00 00 00
  00 00 00 00 00 00 01 80 10` (contient le PDID `AA0000000003` précédé de `0x61`).
  `TS` = 2026-12-17 14:06:36.389 (epoch ms).
- Le téléphone (`DT: 8`, `PDID: AA0000000003`, `DN` vide, `VIRTUAL_IP` vide, `DSP: 10150`)
  émet donc maintenant son **advertisement de service PTC** sur eth0 : c'est le signe que
  le patch transport/eth0 fonctionne aussi pour l'étage natif.
- **Ce paquet n'appelle pas de réponse** : c'est un publish (push) qu'un client
  `discoveryService` écoute ; le PC peut l'ignorer (ou au mieux le classer `SERVICE-PUBLISH`
  pour ne pas le logguer « méthode non traitée »). Il ne remplace pas le `QUERY`
  `scp.device` du §6.2 : **aucun `QUERY * HTTP/1.1` n'a encore été émis par le téléphone**,
  donc aucun client de découverte PTC (`startDiscovery`/`startGlobalDeviceDiscovery` plan
  LAN) n'est actif — cohérent avec §6.5 (la page 添加新设备 16.0.33 est ONet, pas PTC).
- Piste alternative à tester si MyDevices ne déclenche pas le plan LAN : la découverte du
  second étage (`FusionProvider.discoveryService(serviceId, ...)`) consiste à envoyer un
  `SERVICE-QUERY` pour le service `NS` et à attendre `SERVICE-PUBLISH`/`SERVICE-ACK` d'un
  pair. Le service publié par le téléphone (`NS: 4`) est le candidat à imiter côté PC
  (émettre un `SERVICE-PUBLISH` `NS: 4` avec `DT: 6`, `DN: DeepPurple`, `PDID`, `DSP`,
  `CSP`). Non vérifié (aucun `SERVICE-QUERY` observé pour l'instant).

## 7. Index des références

- AccessoryFramework (GSI, décompilé `/tmp/decomp/af/sources`) : `up/d.java` (LanDiscover),
  `up/c.java`, `up/e.java`, `up/g.java`, `up/j.java`, `up/k.java`, `sm/a.java`, `sm/j.java`,
  `sm/i.java`, `sm/p.java`, `sm/n.java`, `sm/x.java`, `sm/s.java`, `sm/q.java`, `pp/e.java`,
  `pi/n.java`, `ti/r.java`, `pf/c.java`, `cn/o0.java`, `lg/q.java`, `ko/k0.java`, `ko/p.java`,
  `no/y.java`, `zp/q.java`, `com/oplus/pantaconnect/discovery/lanprovider/packet/
  AnnouncePacket.java`, `QueryPacket.java` ; chaînes `lib/arm64-v8a/libcpkit.so`.
- OPSynergy 14.10.90 (`/tmp/decomp/{opsyn,pcc,disc}/sources`) : plugin
  `opsynergy_plugin_pcconnection` → `com/oplus/linker/synergy/wisecast/CastSceneImpl.java`,
  `thirdapi/heycast/HeycastSdkWrapper.java`, `ui/fragment/PcDetailPreferenceFragment.java`,
  `wiseconnect/WiseConnectScene.java`, `bus/databus/DataBusCoreManager.java`,
  `bus/databus/DataBusSubscriberBroadcastReceiver.java`, `util/Config.java`,
  `castengine/engine/pc/PcCastEngineService.java`, `thirdapi/onet/OnetSdkWrapper.java`.
- Screencast 14.0.004 (`/tmp/decomp/scr/sources`) : `com/oplus/cast/service/CastService.java`,
  `com/oplus/cast/ui/RecordVideoPermissionActivity.java`,
  `com/oplus/cast/engine/impl/synergy/{b,h,i}.java`,
  `com/oplus/cast/engine/impl/synergy/nativeapi/RemoteDisplayNative.java`,
  `com/oplus/cast/b/{b,d,f,l}.java`, `com/oplus/compat/media/a/a.java`.
- Officiel PC 16.0.33 : `official/asar/background.js` (offsets `@N`) et modules webpack
  `0004/0008/0015/0018/0031/0055/0071/0077/0083/0091`.
- Legacy (génération 17.x, à lire avec la réserve §3.5) : `docs/CAST-GATE.md`,
  `docs/OFFICIEL-TELEPHONE.md` (dans `~/Documents/perso/developpement/oconnect-linux/docs/`),
  `docs/ODMF_CAST.md`, `docs/EPI.md`, `docs/AUTH_EPI.md`, `docs/DATATRANS_TL.md`,
  `docs/SANS-ADB.md`, `docs/PROTOCOL-phase3.md`, `docs/PROTOCOL-phase4.md`,
  extraits `docs/reverse/apk/extraits/opsynergy/p054pc/cast/**`.
