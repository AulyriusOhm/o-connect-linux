# Paquetage DEB/RPM — O+ Connect Linux

Paquets autonomes d'O+ Connect Linux (nom de paquet `oconnect`, version amont
`16.0.33`, release par défaut `1`, version paquet/manifeste `16.0.33-1`).
Un paquet contient tout ce qui est nécessaire à l'exécution : Electron
embarqué (aucun Node.js requis), l'interface officielle patchée + harnais, les
services Python (`cast-service`, `dsp-service`, `rc-service`), le lanceur, les
unités systemd utilisateur et la configuration de mise à jour.

## Tests du clone sans assets

`bash scripts/check-local.sh` exécute la syntaxe shell, le pont Neon, les tests
de mise à jour et de consentement isolés, RC, cast (IPC, ODMF, faux adb), DSP (service, moteur et
transfert). HOME et chemins XDG temporaires, 120 s par suite. Aucun téléchargement,
ni installation, ni publication ; les tests utilisent des sockets Unix et la boucle
locale. Pas de test média GStreamer ni de démarrage Electron dans ce profil.

`.gitea/workflows/core.yml` lance la même commande sur push et pull request.
Le runner Linux `ubuntu-latest` doit déjà fournir Bash, coreutils (`timeout`),
Python ≥ 3.10 avec `cryptography`, GnuPG ≥ 2.2 (`gpg`, `/usr/bin/gpgv`, `gpgconf`,
`gpg-agent`), Git et Node.js (22 recommandé). Seuls
la récupération de l'action checkout et le checkout nécessitent un accès réseau.
Aucun secret, `npm install`, `official/asar` ou `harness/app` requis.

## Prérequis de build

- Node.js ≥ 22.12 et `node_modules/electron`
  (`npm ci`, binaire `node_modules/electron/dist/electron`).
- `harness/app` construit : `bash harness/reset.sh` (copie de l'application
  officielle 16.0.33 + patches + `phoneCast.exe`).
- `official/asar` présent (extraction locale de l'application officielle,
  gitignorée) pour `harness/patches/verify.js` ; `harness/reset.sh` attend aussi
  l'extraction Windows sous Wine pour les assets (`WINE_APP`, chemin par défaut
  `/home/user/.wine/drive_c/Program Files/O+Connect`, et `OFFICIAL_SRC`
  `/home/user/.../official/asar`) : adapter ces chemins ou fournir
  `official/asar` + `harness/app/resources/assets` si l'environnement diffère.
- `scripts/oconnect-update` (script Python du gestionnaire de mises à jour,
  exécutable).
- `dpkg-deb` (paquet DEB), `rpmbuild` (paquet RPM), `python3` (icône + manifeste).

Le build ne reconstruit pas `harness/app` : lancer `bash harness/reset.sh` s'il
est absent. `harness/harness-main.js` est recopié dans
`harness/app/resources/app/harness-main.js` puis `node harness/patches/verify.js`
est exécuté (échec du build si KO).

## Build

```bash
npm run package                 # = bash packaging/build.sh
bash packaging/build.sh         # DEB + RPM, release 1
bash packaging/build.sh --release 2
bash packaging/build.sh --no-rpm --notes "Correctifs X" --base-url https://git.lanro.eu/Roman/o-connect/releases/download/latest
```

Options : `--release N`, `--no-deb`, `--no-rpm`, `--notes "..."`,
`--base-url URL`. `--version` est refusée : la version amont est fixée par
`packaging/VERSION` (`16.0.33`).

**Signature RPM facultative** : ajouter `--rpm-sign-key "$EMPREINTE"`
(empreinte OpenPGP complète de 40 ou 64 caractères hexadécimaux). Préparer au
préalable `rpmsign`, son backend OpenPGP et la clé privée dans le trousseau
local. Ne jamais placer la clé privée dans le dépôt. La signature précède la
copie dans `dist/`, donc les tailles et empreintes portent sur le RPM signé.
Une erreur de signature interrompt le build. Sans cette option, aucun appel à
`rpmsign`. Vérifier séparément avec `rpm -Kv dist/oconnect-*.rpm` sur une
machine disposant déjà de la clé publique de confiance ; cette signature ne
remplace pas celle du manifeste (voir `docs/MISE-A-JOUR.md`).

Fichiers produits dans `dist/` (gitignoré localement, comme `build/`) :

| Fichier | Rôle |
| --- | --- |
| `oconnect_16.0.33-1_amd64.deb` | paquet Debian/Ubuntu |
| `oconnect-16.0.33-1.x86_64.rpm` | paquet RPM (Fedora) |
| `update.json` | manifeste de mise à jour (schéma 1) |
| `SHA256SUMS` | empreintes SHA-256 des fichiers de `dist/` |

`dist/update.json` :

```json
{
  "schema": 1,
  "version": "16.0.33-1",
  "published": "2026-12-19T21:40:50Z",
  "notes": "...",
  "packages": {
    "deb": { "url": "oconnect_16.0.33-1_amd64.deb", "sha256": "...", "size": 0 },
    "rpm": { "url": "oconnect-16.0.33-1.x86_64.rpm", "sha256": "...", "size": 0 }
  }
}
```

L'URL par défaut est relative au manifeste ; avec `--base-url`, elle vaut
`base.rstrip('/') + '/' + fichier`. Seuls les paquets réellement construits
apparaissent (`--no-rpm` ⇒ pas d'entrée `rpm`).

## Contenu des paquets

Staging `build/root`, copié tel quel dans les deux paquets :

```
/opt/oconnect/bin/oconnect                        lanceur (shell)
/opt/oconnect/bin/oconnect-update                 script Python de mise à jour
/opt/oconnect/share/VERSION                       16.0.33-1
/opt/oconnect/electron/**                         Electron (binaire + ressources)
/opt/oconnect/harness/harness-main.js             loader harnais
/opt/oconnect/harness/shims/**                    shims natifs (neon-bridge)
/opt/oconnect/harness/app/**                      app officielle patchée (resources/app, resources/assets, app_process/cast_service/phoneCast.exe)
/opt/oconnect/src/cast-service/**                 service cast (runtime, sans selftests ni __pycache__)
/opt/oconnect/src/dsp-service/**                  service DSP (runtime)
/opt/oconnect/src/rc-service/**                   service remote control (runtime)
/opt/oconnect/scripts/run-lan.sh                  orchestrateur de la pile LAN
/opt/oconnect/scripts/auto-accept.py              consentement LAN (Zenity par défaut)
/opt/oconnect/scripts/oc_gst_env.sh               environnement GStreamer (mode système si OC_GST_SYSTEM=1, ou si le bootstrap est absent)
/opt/oconnect/tools/oc_gst_bootstrap.sh           bootstrap GStreamer sans root (préfixe local en dev)
/usr/bin/oconnect -> /opt/oconnect/bin/oconnect
/usr/bin/oconnect-update -> /opt/oconnect/bin/oconnect-update
/usr/share/applications/oconnect.desktop          entrée de menu (Exec=oconnect, Icon=oconnect)
/usr/share/icons/hicolor/256x256/apps/oconnect.png icône (extraite de icon.ico au build)
/usr/share/doc/oconnect/copyright                 mention propriétaire
/usr/lib/systemd/user/oconnect-update.service     vérification des mises à jour (oneshot)
/usr/lib/systemd/user/oconnect-update.timer       OnBootSec=2min, OnUnitActiveSec=24h
/etc/oconnect/update.conf                         configuration des mises à jour (conffile / %config(noreplace))
/etc/oconnect/env                                environnement par défaut (DSP_CAPEX_PROFILES ; conffile / %config(noreplace))
/opt/oconnect/harness/app/cast-service/output/    dossier d'enregistrements attendu par l'app officielle (m13)
```

Sont exclus du staging : `__pycache__`, `*.pyc`, tous les `selftest*.py` et `harness/shims/**/selftest*.js`
(`cast-service/selftest_e2e.py`, `selftest_emulator_trigger.py`,
`heycast/selftest.py`, `ipc/selftest.py`, `media/selftest.py`,
`odmf/selftest.py`, `dsp-service/selftest.py`, `selftest_filetransfer.py`,
`engine/selftest.py`, `rc-service/selftest.py`) et les logs du harnais.
`cast-service/heycast/` (`wfd_sink.py`), `emulator_trigger.py` et
`synergy_trigger.py` sont conservés (runtime).

Métadonnées : paquet `oconnect`, maintainer
`O+ Connect Linux <oconnect@lanro.eu>`, description
« O+ Connect Linux — miroir d'écran et contrôle PC/téléphone (portage Linux
non officiel de l'app 16.0.33) », licence RPM `Proprietary`.

## Dépendances

DEB (`Depends`, alternatives t64/non-t64 pour Debian/Ubuntu) :

- Electron : `libgtk-3-0t64 | libgtk-3-0`, `libnss3`, `libnspr4`,
  `libasound2t64 | libasound2`, `libgbm1`, `libdrm2`, `libxss1`, `libxtst6`,
  `libxcomposite1`, `libxdamage1`, `libxfixes3`, `libxrandr2`, `libxkbcommon0`,
  `libatk1.0-0t64 | libatk1.0-0`, `libatk-bridge2.0-0t64 | libatk-bridge2.0-0`,
  `libatspi2.0-0t64 | libatspi2.0-0`, `libcups2t64 | libcups2`,
  `libpango-1.0-0`, `libpangocairo-1.0-0`, `libcairo2`,
  `libgdk-pixbuf-2.0-0`, `libexpat1`, `libuuid1`,
  `libglib2.0-0t64 | libglib2.0-0`, `libdbus-1-3`, `libfontconfig1`,
  `libfreetype6`, `libepoxy0`, `libwayland-client0`, `libx11-6`, `libxcb1`,
  `libxext6`, `libxi6`, `libxcursor1`.
- Runtime : `python3 (>= 3.10)`, `python3-gi`, `python3-cryptography`,
  `gir1.2-gstreamer-1.0`, `gir1.2-gst-plugins-base-1.0`,
  `gir1.2-gst-plugins-bad-1.0`, `gstreamer1.0-plugins-base`,
  `gstreamer1.0-plugins-good`, `gstreamer1.0-plugins-bad`, `gstreamer1.0-nice`,
  `gstreamer1.0-gl`, `xclip`, `polkitd | policykit-1`, `libnotify-bin`,
  `systemd`, `zenity` (consentement), `gpgv` (manifeste signé).
- Recommends : `adb | android-tools-adb` (`android-tools-adb` sur les anciennes
  versions, `adb` sur Ubuntu 26.04).

RPM (`AutoReqProv: no`, `Requires` explicites, Fedora) : `python3`,
`python3-gobject`, `python3-cryptography`, `gstreamer1`,
`gstreamer1-plugins-base`, `gstreamer1-plugins-good`,
`gstreamer1-plugins-bad-free`, `libnice-gstreamer1`, `xclip`, `polkit`,
`systemd`, `libnotify`, `zenity`, `/usr/bin/gpgv`, `gtk3`, `nss`, `alsa-lib`, `mesa-libgbm`, `libdrm`,
`libXScrnSaver`, `libXtst`, `libXcomposite`, `libXdamage`, `libXfixes`,
`libXrandr`, `libxkbcommon`, `at-spi2-atk`, `at-spi2-core`, `cups-libs`,
`pango`, `cairo`, `gdk-pixbuf2`, `expat`, `libuuid` ; Recommends `android-tools`.

## Installation, mise à jour, suppression

Debian/Ubuntu :

```bash
sudo apt install ./oconnect_16.0.33-1_amd64.deb
sudo apt upgrade ./oconnect_16.0.33-1_amd64.deb   # ou via oconnect-update
sudo apt remove oconnect                         # conserve /etc/oconnect/update.conf
sudo apt purge oconnect                          # supprime aussi la configuration
```

Fedora :

```bash
sudo dnf install ./oconnect-16.0.33-1.x86_64.rpm
sudo dnf upgrade ./oconnect-16.0.33-1.x86_64.rpm
sudo dnf remove oconnect
```

Scriptlets : `postinst`/`%post` enregistrent l'icône et l'entrée de menu
(`update-desktop-database`, `gtk-update-icon-cache`) et activent globalement le
timer utilisateur (`systemctl --global enable oconnect-update.timer || true`) ;
`prerm`/`postrm`/`%postun` désactivent le timer et rafraîchissent les caches à
la désinstallation. `/etc/oconnect/update.conf` est un conffile Debian et
`%config(noreplace)` RPM.

Mise à jour automatique : voir `docs/MISE-A-JOUR.md` (`oconnect-update`,
Gitea, validation utilisateur) et `packaging/update.conf` :

```ini
UPDATE_URL=https://git.lanro.eu/Roman/o-connect/releases/download/latest/update.json
UPDATE_TOKEN=
UPDATE_NOTIFY=1
```

## Lanceur et commandes

`/usr/bin/oconnect` → `/opt/oconnect/bin/oconnect`. Le lanceur résout son
préfixe (`SELF=$(readlink -f "$0")`, `ROOT=${OC_PREFIX:-.../..}`), charge les
fichiers d'environnement puis exporte les valeurs par défaut :

- `OC_ELECTRON="$ROOT/electron/electron"` (binaire Electron direct, pas de Node),
- `OC_GST_SYSTEM=1` (GStreamer système, aucun bootstrap local),
- `OC_LAN_LOG_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/oconnect/logs"` (créé),
- `OC_LAN_HOST_IP` auto-détecté si absent (`ip -4 route get 1.1.1.1`, puis
  `hostname -I`, dernier recours `127.0.0.1`),
- `OC_LAN_PHONE_IP` laissé au défaut de `run-lan.sh` (`192.168.42.10`) sauf
  configuration utilisateur,
- `OC_QUIT_MARKER` non imposé (`run-lan.sh` le gère).

Commandes (les deux formes, avec ou sans `--`, sont acceptées) :

```
oconnect [start|--start]     démarre la pile + UI en arrière-plan, ou réaffiche
                             la fenêtre si une instance vit déjà
oconnect stop|--stop         arrête la pile et l'interface
oconnect restart|--restart   arrête puis redémarre
oconnect status|--status     pids, ports, identité ODMF, dernières lignes des logs
oconnect show|--show         réaffiche la fenêtre vivante
oconnect logs|--logs         chemins et fin des logs (lecture seule)
oconnect update|--update [args]  lance /opt/oconnect/bin/oconnect-update
                             (sans argument = install ; vérifie puis installe)
oconnect autostart|--autostart [on|off|status]
                             active/désactive le démarrage à l'ouverture de session
                             (fichier ${XDG_CONFIG_HOME:-$HOME/.config}/autostart/oconnect.desktop,
                             Exec=oconnect start ; sans argument = status)
oconnect version|--version   affiche « O+ Connect Linux 16.0.33-1 »
oconnect help|--help|-h      aide
```

Une commande inconnue affiche l'aide et renvoie le code 2.

Démarrage automatique : `autostart on` crée le dossier `autostart` et écrit
l'entrée XDG `${XDG_CONFIG_HOME:-$HOME/.config}/autostart/oconnect.desktop`
(`Type=Application`, `Name=O+ Connect`, `Comment=…`, `Exec=oconnect start`,
`Icon=oconnect`, `Terminal=false`, `X-GNOME-Autostart-enabled=true`, mode 644) ;
l'opération est idempotente et affiche le chemin. `autostart off` supprime le
fichier s'il existe (idempotent). `autostart status` (ou `autostart` sans
argument, ou `--autostart`) affiche `Démarrage automatique : activé|désactivé`
et le chemin du fichier. Un argument inconnu renvoie le code 2.

## Configuration d'environnement

Ordre de chargement (fichiers shell `KEY=VALUE`, exportés via
`set -a; . fichier; set +a`) :

1. `/etc/oconnect/env` (administrateur, livré par le paquet : `DSP_CAPEX_PROFILES`
   par défaut — remplace le fichier `/tmp/oc_env.sh` manuel) ;
2. `${XDG_CONFIG_HOME:-$HOME/.config}/oconnect/env` (utilisateur, optionnel,
   surcharge le précédent).

Le démarrage automatique à la session ne passe pas par ces fichiers : il est géré
par `oconnect autostart on|off|status`
(`${XDG_CONFIG_HOME:-$HOME/.config}/autostart/oconnect.desktop`).

Variables usuelles : `DSP_CAPEX_PROFILES` (profils OAF/Capex annoncés au 17.x,
fourni par `/etc/oconnect/env`), `OC_LAN_HOST_IP` (IP du PC sur la LAN), `OC_LAN_PHONE_IP`
(IP du téléphone pour les annonces/probes legacy), `OC_LAN_LOG_DIR`,
`OC_GST_SYSTEM`, `OC_ELECTRON`, `OC_LAN_DEVICE_TYPE`, `OC_TRAY`,
`OC_NATIVE_FRAME`. (Les réglages de mise à jour `UPDATE_URL`/`UPDATE_TOKEN`/
`UPDATE_NOTIFY` se configurent dans `/etc/oconnect/update.conf` ou
`~/.config/oconnect/update.conf`, ou via les variables `OC_UPDATE_*` — voir
`docs/MISE-A-JOUR.md`, pas dans `~/.config/oconnect/env`.) Exemple
`~/.config/oconnect/env` :

```bash
OC_LAN_HOST_IP=192.168.42.1
OC_LAN_PHONE_IP=192.168.42.10
```

En mode installé, `scripts/oc_gst_env.sh` voit `OC_GST_SYSTEM=1` et ne lance
jamais `tools/oc_gst_bootstrap.sh` ni ne force de préfixe local : les typelibs
GI et plugins GStreamer viennent des paquets système (même chemin qu'en dev,
où `OC_GST_SYSTEM` est absent). Le bootstrap est désormais livré dans
`/opt/oconnect/tools/` et, s'il manque, `oc_gst_env.sh` retombe silencieusement
sur le mode système ; le mode développement (`OC_GST_SYSTEM` absent) garde le
bootstrap local dans `~/.local/share/oconnect/gst-sysroot`.

## Tests

Les options de format du test doivent correspondre à celles du build. Par défaut,
les deux formats sont exigés. Chaque build remplace les artefacts précédents, y compris la suppression de
l'ancienne signature `update.json.asc` : signer le manifeste après le build.
Exemples pour un environnement sans affichage :

```bash
bash packaging/build.sh --no-deb && bash packaging/selftest.sh --no-deb --no-boot
bash packaging/build.sh --no-rpm && bash packaging/selftest.sh --no-rpm --no-boot
```

Le test DEB exige `dpkg-deb`, le test RPM `rpm`, `rpm2cpio` et `cpio`.
`--no-boot` omet uniquement Electron : le lanceur extrait est exécuté, donc
ne tester que des paquets locaux de confiance. Sans cette option, prévoir un
affichage X et les dépendances d'Electron. Aucun paquet n'est installé.

- `node harness/patches/verify.js` : l'app patchée = officielle + patches seuls.
- `bash packaging/selftest.sh` : valide `dist/` (paquets présents, manifeste
  schéma 1, tailles/SHA-256, `SHA256SUMS`), `dpkg-deb -I`/`-c`, `rpm -qp --qf`/`-qlp`,
  extraction de chaque paquet dans un dossier temporaire, lanceur depuis le staging
  (`version`, `--version`, `help`/`--help`, commande inconnue → 2,
  `autostart` : status désactivé, `on` + contenu/mode du fichier, status activé,
  idempotence, `off` + suppression, status désactivé, argument inconnu → 2,
  `oconnect-update --help`), puis boot isolé de l'app extraite :
  `HARNESS_NO_DSP=1 HARNESS_EXIT_MS=5000`, `HARNESS_USER_DATA`, `HARNESS_LOG`,
  sockets DSP/CAST/RC/RCUI temporaires, `DISPLAY=${DISPLAY:-:0}`, Electron
  sur `<stage>/opt/oconnect/harness/app/resources/app`, sortie
  code 0 et logs `TRAY créé`, `WINDOW did-finish-load`, `WINDOW frame natif
  forcé` ; aucun service, port ni socket réel n'est utilisé. Termine par
  `SELF-CHECK PACKAGING OK (N vérifications)`.
- Tests manuels sans pile réelle : extraire le `.deb`
  (`dpkg-deb -x dist/oconnect_16.0.33-1_amd64.deb /tmp/stage`) puis
  `/tmp/stage/opt/oconnect/bin/oconnect version|help|logs`.

## Limites connues

- Portage Linux **non officiel** : l'application officielle O+ Connect 16.0.33
  reste propriétaire (Oplus/OPPO) et n'est ni publiée ni supportée par Oplus.
- Le RPM est généré avec `rpmbuild` sur Ubuntu ; il n'est pas installé ni testé
  sur une Fedora réelle (noms de dépendances RPM non vérifiés par `dnf`).
- L'icône tray et le menu dépendent de l'environnement de bureau (StatusNotifier
  / AppIndicator) ; dans un DE sans tray, l'icône n'apparaît pas (la fenêtre
  reste pilotable par `oconnect show`).
- La sandbox Chromium est activée par défaut, y compris au test de démarrage.
  `chrome-sandbox` est livré non setuid : vérifier la disponibilité des espaces
  de noms utilisateur. `OC_ELECTRON_NO_SANDBOX=1` désactive explicitement la
  sandbox (déconseillé).
- La fenêtre principale utilise le cadre natif Linux du WM
  (`OC_NATIVE_FRAME=0` pour désactiver).
- Les mises à jour automatiques passent par `oconnect-update` et Gitea
  (`docs/MISE-A-JOUR.md`), la validation utilisateur et l'installation du
  paquet restant explicites.
- Le timer systemd utilisateur est activé globalement par `systemctl --global` ;
  `loginctl enable-linger` n'est pas requis pour une session graphique.
