# O+ Connect Linux

Portage Linux **non officiel** d'O+ Connect 16.0.33. Le bureau Linux (Electron)
complète l’interface classique, toujours disponible pour le miroir et les autres
fonctions du bundle (`harness/harness-main.js` + micro-patchs). Le back-end est
réimplémenté en Python à contrat 1:1 avec la version Windows (mêmes services,
mêmes sockets Unix, mêmes protocoles réseau) :

- `src/dsp-service` — découverte / connexion PTC (SDP, SCP, UKEY2, EPI, TL), databus, KMS, transfert de fichiers ;
- `src/cast-service` — récepteur de cast ODMF 7236 (signaling, média GStreamer, IPC cast) + HeyCast/WFD 14.x ;
- `src/rc-service` — contrôle PC à distance local (verrouillage, veille, audio, historique).

Le compte OPPO et le cloud O+ Connect ne sont **pas** supportés : les entrées
correspondantes de l'UI (notes, recherche IA, mise à jour cloud, feedback/télémétrie)
sont retirées ou masquées. La recherche Wi-Fi ne lie pas le compte et ne remplace
pas la reconnexion automatique du Mac. Voir [Compte OPPO et reconnexion](docs/COMPTE-OPPO.md).

Dans **Connexion Wi-Fi**, « Rechercher » envoie des requêtes sur le réseau local.
Un QR code expérimental est disponible pour le scanner O+ Connect du téléphone.
Pour relancer la recherche automatiquement, activez les deux options de recherche
dans **Paramètres → Connexion**. Une détection n’est pas une autorisation.

## Prérequis

- Linux x86_64 (Debian/Ubuntu ou Fedora), session graphique X11 ou Wayland (l'UI utilise Electron 45.8.2).
- Python 3 + PyGObject, et GStreamer (webrtcbin, plugins good/bad, libnice) pour le média du cast :
  `tools/oc_gst_bootstrap.sh` installe les typelibs/plugins manquants dans un prefix local
  (`~/.local/share/oconnect/gst-sysroot`) sans root, ou les paquets système équivalents.
- Node.js ≥ 22.12 et npm pour le développement (`npm ci`, Electron 45.8.2).
- Zenity pour autoriser ou refuser les nouvelles demandes de connexion LAN.
- Outils facultatifs selon les fonctions : `adb` (téléphone), `wl-clipboard` / `xclip` / `xsel`
  (presse-papiers), `gdbus` / `notify-send` (notifications), `pactl` (audio), `nmcli` / `iw` (Wi-Fi),
  `ffmpeg` / ImageMagick / `gst-launch-1.0` (miniatures).
- Les binaires de l'application OPPO (extraits de l'installation Windows dans `official/`, non
  versionnés) sont nécessaires pour reconstruire la copie de travail `harness/app/`.

## Installation depuis les paquets

```console
$ bash packaging/build.sh
$ sudo apt install ./dist/oconnect_16.0.33-1_amd64.deb   # Debian/Ubuntu
$ sudo dnf install ./dist/oconnect-16.0.33-1.x86_64.rpm   # Fedora
```

Les paquets sont produits dans `dist/` (gitignoré). Publication d'une release
Gitea : `packaging/publish-gitea.sh` (voir `docs/MISE-A-JOUR.md`).
Détails (contenu des paquets, lanceur, staging, checks) : `docs/PAQUETAGE.md`.

## Lancement et utilisation

```console
$ oconnect                # démarre la pile (services Python + bureau Linux)
$ oconnect --show         # réaffiche la fenêtre si l'app tourne en arrière-plan
$ oconnect --status       # état de la pile, sockets, processus
$ oconnect --logs         # chemins et fin des journaux (~/.local/state/oconnect/logs par défaut)
$ oconnect --stop         # arrête la pile
$ oconnect --update       # met à jour les paquets si une version est disponible
$ oconnect --autostart on # démarre automatiquement à l'ouverture de session
$ oconnect --version
```

- Démarrage automatique : `oconnect autostart on` crée
  `${XDG_CONFIG_HOME:-~/.config}/autostart/oconnect.desktop` (`Exec=oconnect start`),
  `oconnect autostart off` le supprime, `oconnect autostart status` (ou `oconnect autostart`
  sans argument) affiche l'état et le chemin du fichier. Les deux formes `autostart` / `--autostart`
  sont acceptées.

- Connexions LAN : par défaut, confirmer dans Zenity sous 20 secondes. Sans réponse,
  sans session graphique ou sans Zenity, la demande est refusée. Le réglage explicite
  `OC_LAN_AUTO_ACCEPT=1` rétablit l'acceptation automatique (déconseillé).
- La sandbox Chromium est activée au lancement. Si le démarrage échoue, vérifier
  la prise en charge des espaces de noms utilisateur avant tout autre dépannage.
- Icône de notification : ouvrir, transférer par USB, mettre à jour ou quitter O+ Connect.
  Fermer la fenêtre laisse l'application tourner en arrière-plan ; **Quitter** arrête proprement la pile.
- Le téléphone affiche le nom d’hôte Linux du PC. Pour choisir un autre nom, ajoutez
  `DSP_DEVICE_NAME="PC du salon"` dans `~/.config/oconnect/env`, puis redémarrez O+ Connect.
- Réglages via `~/.config/oconnect/env` : `OC_LAN_PHONE_IP`, `OC_LAN_HOST_IP`, `OC_LAN_LOG_DIR`,
  `OC_TRAY=0`, `OC_NATIVE_FRAME=0`, etc. (voir `scripts/run-lan.sh` pour la liste complète).

## Bureau Linux et thèmes

Sans appareil connecté, choisir **Commencer** puis la connexion par Wi-Fi ou par câble USB. Avec un téléphone prêt, le bureau affiche directement l’appareil. Les fichiers, le miroir et les connexions ont chacun leur vue. Revenir en arrière depuis le miroir arrête la capture.

En Wi-Fi, **Mon téléphone** donne accès aux fichiers, au miroir, aux notifications, au presse-papiers, aux appels et aux connexions. Si un câble est aussi branché, utiliser **Services Wi-Fi**. Le miroir réseau demande le partage au téléphone ; la vidéo peut s’ouvrir séparément. Le bouton de test de cette page vérifie uniquement le PC. Pour recevoir les nouvelles alertes du téléphone, activez **Paramètres → Notifications Android** avec le téléphone autorisé en USB ou Wi-Fi. O+ Connect doit rester lancé, mais le miroir peut être fermé. Le texte est masqué par défaut ; les aperçus facultatifs peuvent rester dans l’historique de KDE. Le relais ignore les anciennes alertes et les mises à jour d’une même notification ([limites et confidentialité](docs/CLIPBOARD-NOTIFS.md)). Les appels se limitent aux alertes, sans audio. L’envoi de fichier n’est proposé que si un canal dédié est disponible pour un seul téléphone autorisé. Une demande envoyée ne confirme pas la réception. Le partage expire après cinq minutes au maximum.

Dans **Paramètres → Connexion**, la recherche au démarrage et la reprise de recherche après coupure sont facultatives. Elles ne remplacent ni la sélection du PC sur l’OPPO ni la confirmation sur Linux. Le lancement à l’ouverture de session se règle séparément. Le dernier nom affiché peut être oublié ; il ne constitue pas une autorisation.

La roue dentée ouvre **Paramètres → Apparence**. Le sélecteur de thème propose **Argile**, **Herbier**, **Glacier**, **Marée**, **Aubergine** et **Carbone**. Le mode automatique suit le réglage de couleur transmis par Linux à Electron (Argile en mode clair, Carbone en mode sombre). Le choix est enregistré dans le profil local et ne modifie pas les fenêtres classiques.

Le bureau détecte le téléphone USB autorisé et affiche son modèle, sa version Android et sa batterie lorsque ces informations sont disponibles. La liste des fichiers et le miroir ne démarrent que sur demande. Le miroir Android privilégie `scrcpy` (testé avec 5.0.1) et `adb`. Sa fenêtre suit les proportions du téléphone et remplace temporairement l’accueil. Fermez-la pour revenir au bureau. Le miroir scrcpy utilise la capture multimédia Android (`--audio-source=playback`, Android 13 ou plus récent), sans duplication sur le téléphone. Les applications peuvent refuser la capture de leur son. Le micro et la synchronisation automatique du presse-papiers restent désactivés. Si `scrcpy` est absent, le bureau utilise `screenrecord` et `ffmpeg` (H.264 vers MJPEG), puis des captures PNG plus lentes en cas d’échec du décodage.

**Miroir Android sans câble** : si ce PC est déjà associé au débogage sans fil Android, branchez le téléphone en USB et cochez **Paramètres → Reconnecter le miroir Android par Wi-Fi**. La sélection est vérifiée sur les deux transports. Seule une empreinte du service est conservée. Sans câble, le bureau recherche ce service mDNS sur le réseau local et utilise ADB TLS. Aucun appairage, déverrouillage ou partage d’écran automatique. Le câble reste prioritaire et nécessaire aux fichiers USB. Désactiver l’option ou oublier l’appareil arrête la recherche ; révoquez l’association dans Android pour retirer l’accès au PC. Cette option ne reconnecte pas les services OPPO.

Avant la capture, le bureau vérifie si Android signale un écran en veille. Si aucune première image n’arrive dans les 10 secondes suivant le lancement de la capture, le miroir s’arrête et indique si le PC a reçu des données ou non. Réveiller et déverrouiller le téléphone, vérifier le câble ou le décodeur selon le message, puis cliquer sur **Réessayer**.

Pendant la diffusion, après 12 secondes sans nouvelle image, le bureau vérifie une fois l’état du téléphone. Un écran immobile ne suffit pas à interrompre la capture.

La connexion au réseau local reste distincte. Si le service est indisponible, **Revérifier** contrôle sa réponse sans lancer de connexion. Sur OPPO 17.x, sélectionner le PC depuis le téléphone et confirmer la demande sur le PC. L’interface classique reste disponible depuis le menu de notification ou avec `OC_UI=classic` au démarrage.

## Transfert de fichiers par USB

Brancher un seul téléphone par câble, avec le débogage USB autorisé pour ce PC et `adb` disponible. Depuis la vue du téléphone, ouvrir **Fichiers** pour lister les fichiers de `Download/OConnect`. Choisir un fichier du téléphone à enregistrer, ou envoyer un fichier du PC. Chaque copie demande confirmation. Le menu de l’icône O+ Connect reste disponible :

- **Envoyer par USB…** : choisir un fichier du PC et confirmer l’envoi vers `Download/OConnect` sur le téléphone.
- **Recevoir par USB…** : placer le fichier dans `Download/OConnect` sur le téléphone, le sélectionner dans le menu puis choisir un nouveau chemin sur le PC.

En cas d’erreur de lecture, **Réessayer** relit le dossier sans relancer de transfert. Le bureau distingue une annulation des erreurs de droits, de place disponible ou de fichier déjà présent. La copie vérifie le SHA-256 et refuse les écrasements. Ces commandes sont indépendantes de la connexion LAN : elles ne s’activent jamais automatiquement si le canal Wi-Fi du téléphone est indisponible. Le débogage USB donne des droits étendus au PC ; le désactiver après usage si nécessaire.

## Mises à jour automatiques

Les mises à jour sont récupérées depuis Gitea et installées après validation :

```console
$ oconnect-update check      # vérifie la disponibilité d'une version
$ oconnect-update install    # installe la version validée
```

- Un timer utilisateur systemd (`oconnect-update.timer`, activé à l'installation) exécute les
  vérifications périodiques (`/usr/bin/oconnect-update check --quiet`).
- Configuration : `/etc/oconnect/update.conf` (surcharge partielle possible dans
  `~/.config/oconnect/update.conf`, ex. `UPDATE_TOKEN`, `UPDATE_NOTIFY=0`).
- Signature facultative du manifeste : `UPDATE_SIGN_KEY` côté publication,
  `UPDATE_KEYRING` dans `/etc/oconnect/update.conf` côté client. Une fois le trousseau
  configuré, le client refuse tout manifeste sans signature valide. Voir `docs/MISE-A-JOUR.md`.

## Développement et tests

```console
$ bash scripts/check-local.sh                 # tests locaux sans interface propriétaire
$ python3 scripts/selftest-consent.py          # décisions de connexion LAN
$ ./harness/reset.sh                          # reconstruit harness/app depuis official/ + patchs
$ ./harness/lifecycle-selftest.sh             # cycle de vie app PC (tray, fermer/quitter, cadre natif)
$ ./harness/ui-cleanup-selftest.sh            # UI nettoyée (compte OPPO/cloud retirés)
$ node harness/patches/verify.js              # preuve que harness/app = official + patchs
$ node harness/shims/neon-bridge/selftest.js  # shim Linux neon-bridge
$ env -u DISPLAY -u WAYLAND_DISPLAY node_modules/electron/dist/electron --ozone-platform=headless --disable-gpu harness/shims/desktop/selftest-journey.js  # navigation avec appareils simulés

$ python3 src/dsp-service/selftest.py         # 44 routes dspipc, databus, événements
$ python3 src/dsp-service/engine/selftest.py  # moteur protocole (SDP/SCP/EPI/TL, cast, KMS, filetransfer)
$ python3 src/rc-service/selftest.py          # rc-service (35 + 2 routes)
$ source scripts/oc_gst_env.sh && python3 src/cast-service/odmf/selftest.py   # ODMF 7236
$ source scripts/oc_gst_env.sh && python3 src/cast-service/ipc/selftest.py    # castipc
$ bash tools/phone-usb/selftest.sh            # outils téléphone (adb/uiautomator)

$ python3 scripts/selftest-update.py          # gestionnaire de mises à jour et signatures
$ bash packaging/build.sh                     # construit dist/*.deb et dist/*.rpm
$ bash packaging/selftest.sh                  # vérifie la structure des paquets
```

Pile locale sur LAN réelle (téléphone ou émulateur, `OC_LAN_PHONE_IP`) :
`./scripts/run-lan.sh` (`--daemon`, `--status`, `--show`, `--stop`, `--stack-only`).
Validation sur téléphone branché : `tools/real-smoke.sh` (voir `docs/VALIDATION-REELLE.md`).

## Structure du dépôt

| Chemin | Contenu |
|---|---|
| `src/` | services Python (`dsp-service`, `cast-service`, `rc-service`) |
| `harness/` | harnais Electron (`harness-main.js`, patchs, `reset.sh`, selftests) et shim `neon-bridge` |
| `scripts/` | lancement de la pile (`run-lan.sh`, `auto-accept.py`, `oc_gst_env.sh`), mise à jour (`oconnect-update`, `selftest-update.py`) |
| `packaging/` | paquetage DEB/RPM (`build.sh`, `selftest.sh`, `publish-gitea.sh`), lanceur `oconnect`, unités systemd `oconnect-update`, `update.conf` |
| `tools/` | outils téléphone (`phone-usb/`), bootstrap GStreamer, smoke test réel |
| `docs/` | architecture, contrats, matrice 1:1, paquetage, mises à jour, rapports |

## Documentation

- `docs/ICDF-104.md` — fournisseur de fichiers local et limites de l’intégration 17.x.
- `docs/ARCHITECTURE.md` — découpage des services et contrats IPC.
- `docs/PAQUETAGE.md` — paquets DEB/RPM, lanceur `oconnect`, configuration.
- `docs/MISE-A-JOUR.md` — système de mise à jour automatique (Gitea, validation, timer).
- `docs/MATRICE-1TO1.md` — matrice fonctionnelle Windows 16.0.33 ↔ Linux et état des tests.
- `docs/HARNESS-REPORT-16.md` — harnais UI (patchs P01–P12) et cycle de vie.
- `docs/VALIDATION-REELLE.md` — checklist de validation avec téléphone.
- `docs/PAUSE-2026-12-18.md` — état consolidé et relance.
- `docs/livrables-2026-12-18/` — livrables historiques du 2026-12-18.

## Limites et statut

- Portage **non officiel**, sans affiliation à OPPO / OnePlus. O+ Connect est une application
  propriétaire : ses binaires ne sont pas redistribués dans ce dépôt (`official/` est ignoré).
- Le cloud OPPO (compte HeyTap, notes, recherche IA, contrôle à distance cloud, mise à jour cloud,
  télémétrie distante) n'est pas implémenté ; les mises à jour passent par `oconnect-update`.
- Certaines fonctions sont implémentées et couvertes par les selftests mais restent à confirmer
  avec un téléphone branché : voir la légende et la colonne « Reste à valider » de `docs/MATRICE-1TO1.md`.
- Le téléphone doit être sur la même LAN que le PC (la découverte 17.x est réactive aux QUERY du
téléphone ; `OC_LAN_PHONE_IP` ne sert qu'aux annonces/probes legacy, configurable dans
`~/.config/oconnect/env`).
