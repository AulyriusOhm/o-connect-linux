# SDP natif 17.x (`unsupported lan packet type!`) et correctif découverte UDP/TCP

Reverse : AccessoryFramework **17.101.13** (`lib/arm64-v8a/libcpkit.so` + sources
`com.oplus.pantaconnect.discovery.*`) et comparaison avec `docs/REVERSE-LAN-16.md`.
Portée : `src/dsp-service/engine/sdp.py`, `src/dsp-service/engine/__init__.py`,
`src/dsp-service/engine/selftest.py` ; aucun téléphone réel dans ce run.

## 1. Pourquoi le téléphone 17.x répond « unsupported lan packet type! »

Le 17.x a **deux piles SDP** dans le même processus :

| Chemin | Rôle | Paquets legacy `ANNOUNCE` |
|---|---|---|
| `lanprovider.scan.c` (`LanDiscover` côté scan) | client de découverte (UDP `:10151` / TCP probe client) | **acceptés** : préfixe `ANNOUNCE` reconnu puis `AnnouncePacket.nativePackAnnounce` |
| `lanprovider.advertise.b` (`LanAdvertiser`) | serveur/adverteur (UDP+TCP `:10150`) | **non reconnus** : aucune branche `ANNOUNCE`, le paquet tombe dans `FusionProvider.receiveLanPacket` |

Le branchement est explicite dans `scan.c.e(tk.g)` :

- si le texte commence par `ANNOUNCE` (comparaison insensible à la casse) :
  `AnnouncePacket.nativePackAnnounce(bArr)` → résultat de découverte legacy
  (`onDiscoveredResult` sur le téléphone, découverte du PC) ;
- sinon : `FusionLanPacket` → `FusionProvider.receiveLanPacket(...)` (étage
  « services » `libcpkit`).

Or `advertise.b.e(tk.g)` ne traite que `QUERY`, `SENSELESS`, `GOODBYE`,
`LOGBROADCAST` ; tout le reste, **y compris `ANNOUNCE`**, est passé à
`FusionProvider.receiveLanPacket` (`output/n.a` case 0 → natif). Côté natif, le
processeur de résultats `discovery::service::discovery_result_processor`
(`libcpkit.so:0x3c29f8`) appelle le parseur SDP (`0x3e19fc`) puis n'accepte que
les types de service natifs **9 (`SERVICE-PUBLISH`) et 11 (`SERVICE-ACK`)** ;
toute autre valeur (dont l'`ANNOUNCE` legacy) tombe sur :

```
unsupported lan packet type!   discovery::service::discovery_result_processor
```

Preuves dans `libcpkit.so` (base 0) :

- symboles JNI exportés : `FusionProvider_receiveLanPacket` `0x3701d0`,
  `AnnouncePacket_nativePackAnnounce` `0x371d30`, `QueryPacket_nativePackQuery`
  `0x39bf2c` ;
- chaînes `.rodata` : `[SDP] parse_native_lan_packet: ` (`0xa82aa`),
  `sdp_packet parse error: ` (`0xa48f3`), `Handling LAN packet from: ` (`0xa69cb`),
  `unsupported lan packet type!` (`0xc87a8`),
  `discovery::service::discovery_result_processor` (`0xc87c4`),
  `*[SDP] stop parse_native_lan_packet error: ` (`0xbb1f1`) ;
- enum des méthodes SDP : `ANNOUNCE`, `QUERY`, `GOODBYE`, `SENSELESS`,
  `SENSELESS-ACK`, `PING`, `PONG`, `REGISTER`, `LOGBROADCAST`,
  `SERVICE-PUBLISH`, `SERVICE-QUERY`, `SERVICE-ACK` ;
- chaîne Java : `FusionProvider.java:336 receiveLanPacket` (native) et
  `core/discover/result/output/n.java` case 0 (transmission du `FusionLanPacket`
  au natif seulement si un listener LAN est enregistré, sinon
  `no registered listener,ignore Received lan packet`).

**Conclusion** : un `ANNOUNCE` envoyé au téléphone 17.x sur **son port
advertiser `:10150`** (TCP ou UDP, y compris multicast `239.255.255.250:10150`)
est structurellement rejeté. Un `ANNOUNCE` reçu par le **scan client** (socket
UDP bindé `:10151` ou réponse sur une connexion TCP initiée par le téléphone)
est en revanche accepté et déclenche la découverte.

## 2. Flux réseau 17.x confirmés par le reverse

### 2.1 UDP

- `AndroidMultiLanServer` (adverteur) écoute UDP `10150` + multicast
  `239.255.255.250` et TCP `10150` (`AndroidTcpProbeServer`).
- `AndroidMultiLanClient` (scan) bind un `DatagramSocket` sur
  `<IPv4 wlan0>:10151` et émet `QUERY * HTTP/1.1` vers
  `239.255.255.250:10150` (puis rafale `fastQuery` ×3 / 200 ms).
- Sur `QUERY` UDP, `advertise.b.e` répond `ANNOUNCE` **en UDP unicast à l'IP
  source, port `queryPacket.getDiscoveryServicePort()`** (= `DSP` du QUERY,
  `:10151` sur le téléphone).

### 2.2 TCP serveur (téléphone → PC)

`adapter/lan/e` + `AndroidTcpProbeClient$tcpConnect$4$1` :

1. `socket.connect(InetSocketAddress(ip, 10150), 5000)` ;
2. **lit immédiatement** (`m.b`, une lecture de 1024 o., sans rien écrire) ;
3. parse via `provisioning.e.R(bArr, ip, 10150, nif, m)` → `scan.c.e` ;
4. `scan.c.e` attend un `ANNOUNCE` (chemin découverte legacy).

Un serveur PC qui attend un `QUERY` entrant (ou qui ne répond qu'après lecture)
laisse ce client bloqué jusqu'à expiration : il faut écrire l'`ANNOUNCE` **dès
l'accept**.

### 2.3 TCP serveur téléphone (PC → téléphone) et réponse

`adapter/lan/f` (`AndroidTcpProbeServer`) accepte sur `:10150`, lit un paquet
(`m.b`) et le passe à `advertise.b.e`. Sur un `QUERY` arrivé via TCP (`tk.n`) :

- `advertise.b.e` ouvre une connexion « reverse » vérificative vers
  `peerIP:10150` (`new Socket().connect(...)`) ;
- puis écrit l'`ANNOUNCE` **sur la connexion probe existante** via
  `config.resource.h.v(m, announce)` (`m.f9445e` = `OutputStream`) ;
- `queryPacket.getDiscoveryServicePort()` n'est utilisé que pour la réponse UDP
  (`tk.o`), pas pour la réponse TCP.

Le PC doit donc, pour `/probe_devices`, se comporter en **client TCP** :
envoyer `QUERY * HTTP/1.1` à `téléphone:10150`, puis lire l'`ANNOUNCE` sur la
même connexion ; et garder son propre serveur TCP `:10150` ouvert pour le
« reverse connect » de contrôle.

## 3. Défauts de l'implémentation PC précédente

| Défaut | Effet mesuré |
|---|---|
| `_udp_reply` ajoutait systématiquement `self._udp_port` (`10150`) aux cibles en plus de `DSP` et du port source | un `ANNOUNCE` envoyé à l'adverteur du téléphone `:10150` à chaque `QUERY` → `unsupported lan packet type!` |
| `_announce_discovery_once` (`/discovery_query`) et `DSP_ANNOUNCE_TARGETS` émettaient `announce_multicast()` vers `239.255.255.250:10150` et des `ANNOUNCE` TCP vers les téléphones | tous reçus par l'adverteur `:10150` → rejet natif en boucle (toutes les 5 s / 20 s) |
| `/probe_devices` envoyait un `ANNOUNCE` TCP vers chaque IP connue `:10150` | rejeté par l'adverteur ; en plus les anciennes IP `192.168.42.10` / `192.168.42.16` (hors sous-réseau courant `192.168.1.29/24`) partaient en timeout 3 s à chaque appel |
| `SdpResponder._handle` attendait un paquet (`read` 8 s) avant de répondre | `AndroidTcpProbeClient` 17.x n'écrit rien et lit tout de suite → découverte TCP impossible |
| `/discovery_query is>0` poussait des annonces | sur 17.x, rechercher avec `QUERY` sans pousser d’`ANNOUNCE` |

## 4. Correctif appliqué

### 4.1 `engine/sdp.py`

- `unsolicited_allowed()` : `DSP_SDP_UNSOLICITED_ANNOUNCE=1` (défaut `0`) ;
  réservé au legacy 14/16.
- `_udp_reply(addr, dsp_port)` :
  - cibles **unicast uniquement** = `(addr[0], dsp_port)` + `(addr[0], addr[1])`
    dédupliquées, sans jamais ajouter `self._udp_port` ;
  - `DSP_SDP_UDP_REPLY=multicast|both` n'est honoré qu'avec
    `DSP_SDP_UNSOLICITED_ANNOUNCE=1` (sinon forcé `unicast` + log).
- `_handle` (serveur TCP `:10150`) : écrit `ANNOUNCE` **immédiatement après
  accept** (`writer.write(self.announce()); drain`), puis lit 1 s au plus pour
  journaliser un éventuel `QUERY`/`SENSELESS` (compat 14/16).
- `announce_multicast()`, `DSP_SDP_PUBLISH_INTERVAL`, `announce_once()` : bloqués
  par défaut (retour `False` + log) sauf `DSP_SDP_UNSOLICITED_ANNOUNCE=1`.
- Nouveau `query()` et `query_once(host, port=10150, timeout=3)` : client TCP
  `QUERY * HTTP/1.1` (`MAN/NS/DSP/PDID/AD/DT/DN`) → lit et valide la réponse
  `ANNOUNCE` ; `parse_announce()` extrait les champs utiles.
- Le serveur UDP/TCP reste inchangé pour la réponse `QUERY → ANNOUNCE` ; seul
  l'adressage et le sens de la sonde changent.

### 4.2 `engine/__init__.py`

- `_same_local_subnet(ip, local_ip)` (`/24` IPv4, `/64` IPv6) +
  `_local_sdp_targets()` : filtre les cibles hors sous-réseau local et ne
  journalise le skip qu'une fois par IP.
- `discovery_query(is)` :
  - 17.x sur demande : six `QUERY` multicast au plus sur l’interface LAN (TTL 1),
    à cinq secondes d’intervalle depuis le bureau. Sans UDP ou en boucle locale,
    le service reste passif. Une réponse de type téléphone n’est qu’un indice
    affiché pendant la recherche, sans modification de la liste des appareils ;
  - `is=0` arrête la recherche et efface l’indice de présence ;
  - mode legacy seulement avec `DSP_SDP_UNSOLICITED_ANNOUNCE=1` (multicast +
    ANNOUNCE TCP legacy, cibles filtrées).
- `DSP_ANNOUNCE_TARGETS` : plus de boucle TCP ANNOUNCE par défaut ; cible
  toujours disponible pour `wfd.py` (WFD_SINK_HOST), mais la sonde SDP ne
  démarre qu'avec le switch legacy.
- `probe_devices(devices)` : filtre les IP hors sous-réseau (plus de timeout sur
  `192.168.42.10`/`192.168.42.16`), puis `query_once()` TCP par cible ; compte
  les `ANNOUNCE` reçus et logue `PDID`/`DN`. Une cible connue et joignable
  reçoit un `QUERY` (accepté par l'adverteur 17.x) au lieu d'un `ANNOUNCE`
  (rejeté).
- `request_connection` : remplace le push ANNOUNCE par un `query_once` court
  (0,5 s) si l'adresse est dans le sous-réseau local ; sinon cible ignorée.
- Compatibilité 14/16 : la découverte réactive UDP (`QUERY → ANNOUNCE` au port
  `DSP`/source) et TCP (réponse immédiate sur accept + réponse à `QUERY`)
  reste valable ; les comportements de push ne sont accessibles que via
  `DSP_SDP_UNSOLICITED_ANNOUNCE=1`.

### 4.3 Réglages

| Variable | Défaut | Rôle |
|---|---|---|
| `DSP_SDP_UDP` (`auto`/`1`/`0`) | `auto` | écoute UDP multicast (`auto` = actif hors loopback) |
| `DSP_SDP_UDP_PORT` | port SDP | port d'écoute UDP |
| `DSP_SDP_UDP_REPLY` | `unicast` | `multicast`/`both` = legacy uniquement (forcé `unicast` sans switch) |
| `DSP_SDP_PUBLISH_INTERVAL` | `0` | ANNOUNCE multicast périodique : legacy uniquement |
| `DSP_SDP_UNSOLICITED_ANNOUNCE` | `0` | `1` = autorise ANNOUNCE poussés/multicast (14/16) |
| `DSP_ANNOUNCE_TARGETS` | vide | cibles legacy (et 1re cible WFD) |
| `DSP_ANNOUNCE_PORT` | `10150` | port cible des sondes `QUERY`/legacy |
| `DSP_SDP_PORT` | `10150` | port d'écoute TCP/UDP SDP du PC |

## 5. Vérifications

Ajouts dans `src/dsp-service/engine/selftest.py` (sans téléphone) :

- `SDP TCP 17.x : ANNOUNCE immédiat sans QUERY` (connexion puis lecture seule) ;
- `SDP UDP reply : unicast source/DSP 10151 dédupliqué, jamais :10150`
  (socket factice, cibles inspectées) ;
- `SDP ANNOUNCE multicast bloqué par défaut` ;
- `probe_devices` : faux serveur téléphone qui reçoit un `QUERY` TCP, vérifie
  `MAN/NS/PDID/DT`, renvoie un `ANNOUNCE` → `probe_devices` retourne 1 ;
- `probe_devices` : cibles `192.168.42.10`/`192.168.42.16` ignorées sans trafic
  ni timeout (< 0,5 s) ; mélange cible périmée + IP locale → 1 `QUERY` ;
- `announce_once` bloqué par défaut, puis autorisé avec
  `DSP_SDP_UNSOLICITED_ANNOUNCE=1` (compat 14/16) ;
- `discovery_query` : QUERY sur LAN simulé, présence sans session, arrêt et réponse tardive, mode passif sur boucle locale et mode legacy explicite.

Résultats du run :

- `python3 src/dsp-service/engine/selftest.py` → **219/219 OK** ;
- `python3 src/dsp-service/selftest.py` → **136/136 OK** ;
- `selftest_filetransfer.py` → **53/53 OK** (état de la branche) ;
  `cast-service/ipc/selftest.py` **52/52 OK** ;
  `cast-service/selftest_e2e.py` **47/47 OK** (avec `scripts/oc_gst_env.sh`).

## 6. Limites / non vérifié

- Pas de téléphone 17.x réel dans ce run ; le reverse statique (sources
  AccessoryFramework 17.101.13 + désassemblage `libcpkit.so`) établit le rejet
  de l'`ANNOUNCE` sur l'adverteur `:10150` et les deux flux TCP. À confirmer en
  réel avec `tcpdump` + logcat `FusionProvider`/`LanAdvertiser`/`LanDiscover`.
- Le parsing natif exact des champs `QUERY` (types/obligatoires) n'a pas été
  rejoué contre le binaire ; notre `QUERY` reprend les mêmes en-têtes que le
  `AnnouncePacket` accepté (`MAN: "sdp/1"`, `NS`, `DSP`, `PDID`, `AD`, `DT`,
  `DN`). `NSDATA`/`TS` ne sont nécessaires que pour l'étage services
  (`SERVICE-PUBLISH`/`SERVICE-QUERY`), hors découverte legacy.
- `probe_devices` ne met pas à jour `_devices` avec le `PDID/DN` de la réponse
  `ANNOUNCE` (seulement compteur + log) ; l'UI possède déjà la liste cachée et
  la connexion réelle reste déclenchée par le téléphone (SCP).
- Les paquets `SERVICE-PUBLISH` reçus sur `:10150` restent ignorés par
  `sdp.py` (log muet), comme documenté dans `docs/REVERSE-LAN-16.md` §6.7 :
  l'étage services 17.x est séparé de la découverte legacy.
