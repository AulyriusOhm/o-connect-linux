# O+ Connect Linux

Portage Linux **non officiel** d'O+ Connect 16.0.33 : l'UI officielle (Electron)
est exécutée telle quelle sous Linux avec un harnais de chargement
(`harness/harness-main.js` + micro-patchs du bundle), et le back-end est
réimplémenté en Python à contrat 1:1 avec la version Windows (mêmes services,
mêmes sockets Unix, mêmes protocoles réseau) :

- `src/dsp-service` — découverte / connexion PTC (SDP, SCP, UKEY2, EPI, TL), databus, KMS, transfert de fichiers ;
- `src/cast-service` — récepteur de cast ODMF 7236 (signaling, média GStreamer, IPC cast) + HeyCast/WFD 14.x ;
- `src/rc-service` — contrôle PC à distance local (verrouillage, veille, audio, historique).

Le compte OPPO et le cloud O+ Connect ne sont **pas** supportés : les entrées
correspondantes de l'UI (notes, recherche IA, mise à jour cloud, feedback/télémétrie)
sont retirées ou masquées.

## Prérequis

- Linux x86_64 (Debian/Ubuntu ou Fedora), session graphique X11 ou Wayland (l'UI est Electron 26).
- Python 3 + PyGObject, et GStreamer (webrtcbin, plugins good/bad, libnice) pour le média du cast :
  `tools/oc_gst_bootstrap.sh` installe les typelibs/plugins manquants dans un prefix local
  (`~/.local/share/oconnect/gst-sysroot`) sans root, ou les paquets système équivalents.
- Node.js + npm (harnais Electron, `electron ^26.6.10`) pour le développement.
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
$ oconnect                # démarre la pile (services Python + UI officielle)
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

- Tray : menu **Ouvrir O+ Connect** / **Mettre à jour O+ Connect** / **Quitter O+ Connect**.
  Fermer la fenêtre laisse l'application tourner en arrière-plan ; **Quitter** arrête proprement la pile.
- Réglages via `~/.config/oconnect/env` : `OC_LAN_PHONE_IP`, `OC_LAN_HOST_IP`, `OC_LAN_LOG_DIR`,
  `OC_TRAY=0`, `OC_NATIVE_FRAME=0`, etc. (voir `scripts/run-lan.sh` pour la liste complète).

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
- Documentation : `docs/MISE-A-JOUR.md`.

## Développement et tests

```console
$ ./harness/reset.sh                          # reconstruit harness/app depuis official/ + patchs
$ ./harness/lifecycle-selftest.sh             # cycle de vie app PC (tray, fermer/quitter, cadre natif)
$ ./harness/ui-cleanup-selftest.sh            # UI nettoyée (compte OPPO/cloud retirés)
$ node harness/patches/verify.js              # preuve que harness/app = official + patchs
$ node harness/shims/neon-bridge/selftest.js  # shim Linux neon-bridge

$ python3 src/dsp-service/selftest.py         # 44 routes dspipc, databus, événements
$ python3 src/dsp-service/engine/selftest.py  # moteur protocole (SDP/SCP/EPI/TL, cast, KMS, filetransfer)
$ python3 src/rc-service/selftest.py          # rc-service (35 + 2 routes)
$ source scripts/oc_gst_env.sh && python3 src/cast-service/odmf/selftest.py   # ODMF 7236
$ source scripts/oc_gst_env.sh && python3 src/cast-service/ipc/selftest.py    # castipc
$ bash tools/phone-usb/selftest.sh            # outils téléphone (adb/uiautomator)

$ python3 scripts/selftest-update.py          # gestionnaire de mises à jour (297 vérifications)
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

- `docs/ARCHITECTURE.md` — découpage des services et contrats IPC.
- `docs/PAQUETAGE.md` — paquets DEB/RPM, lanceur `oconnect`, configuration.
- `docs/MISE-A-JOUR.md` — système de mise à jour automatique (Gitea, validation, timer).
- `docs/MATRICE-1TO1.md` — matrice fonctionnelle Windows 16.0.33 ↔ Linux et état des tests.
- `docs/HARNESS-REPORT-16.md` — harnais UI (patchs P01–P11) et cycle de vie.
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
