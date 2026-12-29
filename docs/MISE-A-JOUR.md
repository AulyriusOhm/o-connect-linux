# Mise à jour automatique d'O+ Connect (Linux)

Système de mise à jour des paquets DEB/RPM d'O+ Connect : vérification
quotidienne (timer systemd), notification à l'utilisateur, puis installation
**uniquement sur validation** via `pkexec` (apt-get / dnf / zypper). Les
artefacts (manifeste `update.json`, paquets, `SHA256SUMS`) sont publiés dans une
release Gitea.

## Fichiers installés

| Chemin | Rôle |
| --- | --- |
| `/usr/bin/oconnect-update` | lien vers `/opt/oconnect/bin/oconnect-update` (copie de `scripts/oconnect-update`) |
| `/opt/oconnect/share/VERSION` | version installée, ex. `16.0.33-1` |
| `/etc/oconnect/update.conf` | configuration système (`UPDATE_URL`, `UPDATE_TOKEN`, `UPDATE_NOTIFY`) |
| `~/.config/oconnect/update.conf` | configuration utilisateur (prioritaire sur `/etc`) |
| `~/.local/state/oconnect/update-state.json` | dernier résultat de vérification |
| `~/.local/state/oconnect/update.log` | journal (le jeton n'y figure jamais) |
| `~/.cache/oconnect/updates/` | paquets téléchargés et vérifiés |
| `/usr/lib/systemd/user/oconnect-update.{service,timer}` | timer utilisateur : `ExecStart=/usr/bin/oconnect-update check --quiet`, `OnBootSec=2min`, `OnUnitActiveSec=24h` (2 min après le démarrage de la session utilisateur, puis toutes les 24 h ; pas de rattrapage calendaire si la session est éteinte) ; activé globalement par le paquet (`systemctl --global enable oconnect-update.timer`) |

Sources dans le dépôt : `scripts/oconnect-update` (copié en
`/opt/oconnect/bin/oconnect-update`), `packaging/update.conf` (copié en
`/etc/oconnect/update.conf`), `packaging/systemd/oconnect-update.{service,timer}`
(unités utilisateur). Le script n'utilise que la bibliothèque standard
Python 3 (aucune dépendance externe).

## Fonctionnement

```
timer systemd utilisateur quotidien (oconnect-update.timer)
  └─ oconnect-update check --quiet
       ├─ lit UPDATE_URL (+ UPDATE_TOKEN si défini)
       ├─ télécharge le manifeste update.json (sha256, version, notes, paquets)
       ├─ compare la version installée (/opt/oconnect/share/VERSION) à la dernière
       ├─ écrit ~/.local/state/oconnect/update-state.json
       └─ si une version plus récente existe et UPDATE_NOTIFY=1 :
            notify-send -a "O+ Connect" "Mise à jour disponible" \
                        "Version 16.0.34-1 — <notes courtes>"

item de tray « Mettre à jour O+ Connect » (ou commande manuelle)
  └─ oconnect-update install
       ├─ refait le check (manifeste + comparaison)
       ├─ si à jour : « À jour (16.0.33-1) », notification, code 0
       ├─ sinon : télécharge le paquet de la distro dans le cache
       ├─ vérifie taille (si fournie) puis sha256 (échec → fichier supprimé, code 1)
       ├─ pkexec apt-get|dnf|zypper install -y <chemin absolu>
       │    → validation administrateur par polkit (rien n'est installé sans accord)
       ├─ met à jour l'état (current = latest, installed_at), retire le paquet du cache
       └─ notify-send -a "O+ Connect" "Mise à jour installée" "Relancez O+ Connect"
```

L'installation n'est **jamais silencieuse** : le timer et le tray ne font que
vérifier et notifier ; l'installation passe toujours par `pkexec`, qui demande
l'autorisation de l'utilisateur (fenêtre polkit). Le timer se contente de
`check --quiet` (aucune sortie standard, seulement le journal et la
notification).

## Configuration

Format `KEY=VALUE`, commentaires `#`, guillemets optionnels. Fichier livré par
le paquet (`packaging/update.conf` → `/etc/oconnect/update.conf`) :

```ini
# /etc/oconnect/update.conf (valeurs par défaut de l'installation)
UPDATE_URL=https://git.lanro.eu/Roman/o-connect/releases/download/latest/update.json
UPDATE_TOKEN=
UPDATE_NOTIFY=1
```

- `UPDATE_URL` — URL du manifeste (`https://`, `http://`, `file://` ou chemin
  local). Vide ou absent → « Mises à jour non configurées. » et code 0 (aucune
  erreur pour le timer).
- `UPDATE_TOKEN` — jeton d'API Gitea si le dépôt est privé (jamais journalisé
  ni affiché ; envoyé en en-tête `Authorization: token <valeur>`). Vide = dépôt
  public. `/etc/oconnect/update.conf` est lisible par tous (0644) : ne pas y
  mettre de secret, placer le jeton dans `~/.config/oconnect/update.conf`
  (chmod 600).
- `UPDATE_NOTIFY` — `1` (défaut) pour les notifications `notify-send`, `0` pour
  les désactiver.

Surcharge utilisateur : `~/.config/oconnect/update.conf` (même format, seules
les clés à remplacer sont nécessaires — ex. `UPDATE_TOKEN` pour un dépôt privé,
ou `UPDATE_NOTIFY=0`).

Précédence (de la plus forte à la plus faible) :

1. variables d'environnement `OC_UPDATE_URL`, `OC_UPDATE_TOKEN`, `OC_UPDATE_NOTIFY` ;
2. fichier désigné par `OC_UPDATE_CONFIG` (doit exister, sinon erreur) ;
3. `~/.config/oconnect/update.conf` (`$XDG_CONFIG_HOME/oconnect/update.conf`) ;
4. `/etc/oconnect/update.conf`.

Les fichiers sont lus dans l'ordre `/etc`, utilisateur, `OC_UPDATE_CONFIG` :
chaque clé définie dans un fichier de priorité supérieure écrase la précédente.
Une variable d'environnement présente (même vide, ex. `OC_UPDATE_URL=`) écrase
les fichiers.

### Variables d'environnement

| Variable | Défaut | Rôle |
| --- | --- | --- |
| `OC_UPDATE_URL` | — | force l'URL du manifeste (vide = non configuré) |
| `OC_UPDATE_TOKEN` | — | force le jeton (jamais journalisé) |
| `OC_UPDATE_NOTIFY` | `1` | `1`/`0` : notifications activées/désactivées |
| `OC_UPDATE_CONFIG` | — | chemin d'un fichier de configuration prioritaire |
| `OC_UPDATE_STATE_DIR` | `${XDG_STATE_HOME:-$HOME/.local/state}/oconnect` | état + journal |
| `OC_UPDATE_CACHE_DIR` | `${XDG_CACHE_HOME:-$HOME/.cache}/oconnect/updates` | cache des paquets |
| `OC_UPDATE_VERSION` | — | force la version installée (tests) |
| `OC_UPDATE_DISTRO` | — | force `debian`, `fedora` ou `suse` |
| `OC_UPDATE_DRY_RUN` | `0` | `1` : télécharge/vérifie et affiche la commande sans l'exécuter |
| `OC_UPDATE_NOTIFY_BIN` | `notify-send` | binaire de notification |
| `OC_UPDATE_TIMEOUT` | `15` | délai réseau en secondes |

Note : le paquetage livre un **timer utilisateur** (`/usr/lib/systemd/user/oconnect-update.{service,timer}`,
activé par `systemctl --global enable oconnect-update.timer`) : il tourne dans la
session de l'utilisateur avec le même `HOME`, donc `check` et `status` partagent
bien `~/.local/state/oconnect` (pas besoin d'`OC_UPDATE_STATE_DIR`). Si le timer
est lancé en portée système (root), le `HOME` diffère (`/root/.local/state/…`) :
fixer alors `OC_UPDATE_STATE_DIR` (ex. `/var/lib/oconnect`) dans l'unité. Cela
n'affecte ni `check`, ni `install` (qui refait toujours son propre check).

## Manifeste (`update.json`, schéma 1)

```json
{
  "schema": 1,
  "version": "16.0.34-1",
  "published": "2026-12-19T12:00:00Z",
  "notes": "Correctifs de stabilité et miroir.",
  "packages": {
    "deb": {
      "url": "oconnect_16.0.34-1_amd64.deb",
      "sha256": "<64 caractères hexadécimaux>",
      "size": 12345678
    },
    "rpm": {
      "url": "oconnect-16.0.34-1.x86_64.rpm",
      "sha256": "<64 caractères hexadécimaux>",
      "size": 12345678
    }
  }
}
```

Règles vérifiées par `oconnect-update` (tout écart → code 1, message clair) :

- `schema` doit valoir `1` ; `version` non vide au format `X.Y.Z-R` (préfixe
  `v` toléré, release absente = `0`, composants numériques comparés) ;
- `packages` doit contenir le paquet correspondant à la distribution :
  `deb` pour debian/ubuntu/linuxmint/pop, `rpm` pour fedora/rhel/centos/rocky/
  almalinux et suse/opensuse/sles (détection par `/etc/os-release`, `ID` puis
  `ID_LIKE` ; sinon erreur claire) ;
- `url` et `sha256` obligatoires ; `size` vérifiée si présente ;
- une URL relative est résolue par rapport à l'URL du manifeste (`urljoin`) ;
- le jeton, s'il est défini, est envoyé en en-tête `Authorization: token ...`
  pour le manifeste **et** le paquet.

Une version est proposée si elle est strictement supérieure à la version
installée (`/opt/oconnect/share/VERSION`, ou repli `dpkg-query`/`rpm -q`).

## Signature facultative du manifeste

Sur le poste de publication, définir `UPDATE_SIGN_KEY` avec l’empreinte complète
OpenPGP v4 (40 chiffres hexadécimaux) de la clé de signature disponible dans GnuPG.
`packaging/publish-gitea.sh --sign-only` génère `dist/update.json.asc` sans
publication ; `--dry-run` affiche le plan sans signer. Lors d’une publication
avec cette variable, le script signe à nouveau une copie du JSON avant tout
appel API, envoie la signature détachée puis cette même copie du JSON en dernier.
Sans variable, il ignore tout `.asc` local et conserve le mode historique.

Après publication signée, distribuer **hors bande** le trousseau public binaire
(`gpg --export EMPREINTE`) après contrôle de l’empreinte, dans un répertoire
système protégé ; ni le fichier ni ses parents ne doivent être modifiables par
les utilisateurs. Activer uniquement dans `/etc/oconnect/update.conf` :

```ini
UPDATE_KEYRING=/etc/oconnect/update.gpg
```

Les surcharges utilisateur et d’environnement ne changent pas ce réglage.
`check` et `install` récupèrent le fichier voisin `.asc` (64 Kio maximum)
et vérifient les octets reçus avec `/usr/bin/gpgv` avant analyse JSON. Absence
ou échec de vérification : arrêt, sans repli. Réessayer si la publication des
deux fichiers est encore en cours. Sans trousseau configuré, aucune signature
n’est exigée. `status` indique la politique active. Toutes les clés du trousseau
sont approuvées : retirer les anciennes clés lors de la rotation. La vérification
ne protège pas du rejeu d’un ancien manifeste signé ni d’un client local modifié.
L’autotest utilise `gpg`, `gpgconf` et `gpgv` avec une clé jetable isolée.

## Publication Gitea (`packaging/publish-gitea.sh`)

Le script publie `update.json`, `oconnect_*.deb`, `oconnect-*.rpm` et
`SHA256SUMS` depuis `DIST_DIR` (défaut `dist`) dans une release Gitea via
l'API v1 :

1. `GET /api/v1/repos/$REPO/releases/tags/$TAG` ;
2. si absent (404) : `POST /api/v1/repos/$REPO/releases`
   (`tag_name`, `name`, `body`, `draft: false`, `prerelease: false`) ;
3. liste les assets de la release, supprime ceux de même nom, puis envoie
   chaque fichier (`POST /releases/{id}/assets?name=<nom>`, `-F attachment=@…`).

Variables : `GITEA_URL` (défaut `https://git.lanro.eu`), `GITEA_REPO` (défaut
`Roman/o-connect`), `GITEA_TOKEN` (requis sauf `--dry-run`, jamais affiché),
`TAG` (défaut `latest`), `DIST_DIR` (défaut `dist`).

```bash
# 1) vérification sans réseau (affiche les actions, aucun jeton requis)
packaging/publish-gitea.sh --dry-run

# 2) publication réelle
GITEA_TOKEN=... packaging/publish-gitea.sh

# variante : autre tag / autre dépôt
TAG=latest GITEA_REPO=Roman/o-connect GITEA_TOKEN=... packaging/publish-gitea.sh
```

URL à mettre dans `UPDATE_URL` (asset `update.json` de la release `latest`) :

```
https://git.lanro.eu/Roman/o-connect/releases/download/latest/update.json
```

### Dépôt public / privé

- **Public** : seul `GITEA_TOKEN` (avec droit d'écriture sur le dépôt) est
  nécessaire côté publication ; côté client, `UPDATE_TOKEN=` vide suffit.
- **Privé** : la publication exige `GITEA_TOKEN` ; côté client, renseigner
  `UPDATE_TOKEN` (jeton Gitea de lecture, idéalement compte dédié en lecture
  seule) dans `~/.config/oconnect/update.conf` (recommandé, chmod 600 — le
  fichier `/etc/oconnect/update.conf` livré est lisible par tous) ou via
  `OC_UPDATE_TOKEN`. Le jeton est envoyé en en-tête `Authorization: token …`
  (jamais dans l'URL), n'apparaît ni dans `update.log`, ni dans
  `update-state.json`, ni sur stdout/stderr, et est masqué dans `status`
  (`défini (masqué)`). Les messages d'erreur sont expurgés avant
  affichage/journalisation.

## Validation utilisateur (pkexec)

Aucune installation automatique : `install` (déclenché par l'item de tray
« Mettre à jour O+ Connect » ou à la main) lance toujours `pkexec`, qui demande
l'autorisation par polkit. Commandes (subprocess sans shell, chemin absolu du
paquet vérifié du cache) :

| Distribution | Commande |
| --- | --- |
| debian (debian/ubuntu/linuxmint/pop) | `pkexec env DEBIAN_FRONTEND=noninteractive apt-get install -y <chemin absolu>` |
| fedora (fedora/rhel/centos/rocky/almalinux) | `pkexec dnf install -y <chemin absolu>` |
| suse (opensuse/sles) | `pkexec zypper --non-interactive install --force-resolution <chemin absolu>` |

Avant l'installation : téléchargement dans le cache (fichier temporaire puis
renommage atomique, nom dérivé de l'URL, réutilisation si le fichier en cache
correspond déjà au sha256), vérification de la taille (si fournie) et du
sha256. Un échec supprime le fichier temporaire, ne lance jamais `pkexec` et
sort avec le code 1.

`OC_UPDATE_DRY_RUN=1` télécharge et vérifie puis affiche
`DRY-RUN install: <argv>` et sort 0 **sans exécuter pkexec** (aucune commande
d'installation, même si `pkexec` est présent). C'est le mode utilisé par les
tests.

## Commandes manuelles

```bash
oconnect-update --help                 # aide
oconnect-update --version              # version de l'outil
oconnect-update check                  # vérifie et affiche le résultat
oconnect-update check --quiet          # silencieux (timer systemd)
oconnect-update install                # vérifie puis installe (pkexec)
oconnect-update status                 # configuration + dernier état connu

# forcer une configuration sans toucher aux fichiers :
OC_UPDATE_URL=file:///tmp/dist/update.json OC_UPDATE_DRY_RUN=1 oconnect-update install
OC_UPDATE_NOTIFY=0 oconnect-update check
```

Sorties principales (stdout) :

- `À jour (16.0.33-1)` — aucune version plus récente ;
- `Mise à jour 16.0.34-1 disponible (version installée : 16.0.33-1)` (+ ligne
  `Nouveautés : …`) ;
- `Mises à jour non configurées.` — `UPDATE_URL` vide (code 0) ;
- `DRY-RUN install: pkexec …` — mode brouillon ;
- `Mise à jour 16.0.34-1 installée. Relancez O+ Connect.` — succès ;
- erreurs sur stderr (`Erreur : …`), code 1.

`check --quiet` n'écrit rien sur stdout (sauf erreur, sur stderr) ; les
notifications restent pilotées par `UPDATE_NOTIFY`.

Codes retour : `0` succès (à jour, mise à jour disponible, installation
réussie, non configuré), `1` erreur (réseau, manifeste invalide, sha256/taille
incorrects, installation échouée, configuration invalide), `2` erreur d'usage
(argparse : commande ou option inconnue).

## État et journal

`${STATE_DIR}/update-state.json` (écriture atomique : fichier temporaire +
`os.replace`) :

```json
{
  "checked_at": "2026-12-19T12:34:56Z",
  "current": "16.0.33-1",
  "latest": "16.0.34-1",
  "available": true,
  "notes": "Correctifs de stabilité et miroir.",
  "package": {
    "distro": "debian",
    "format": "deb",
    "url": "https://git.lanro.eu/.../oconnect_16.0.34-1_amd64.deb",
    "sha256": "…",
    "size": 12345678,
    "filename": "oconnect_16.0.34-1_amd64.deb"
  }
}
```

Après une installation réussie, le fichier est réécrit avec `current = latest`,
`available = false` et un horodatage `installed_at`. Aucune information
secrète n'y figure (URL expurgée du jeton le cas échéant).

`${STATE_DIR}/update.log` : une ligne horodatée UTC par événement
(`AAAA-MM-JJTHH:MM:SSZ [INFO|WARN|ERROR] …`) — lecture du manifeste, résultat
du check, notification envoyée/ignorée/échouée, téléchargement, vérification,
argv d'installation, code retour. Le jeton y est systématiquement remplacé par
`***`.

## Tests

```bash
python3 -m py_compile scripts/oconnect-update
python3 scripts/selftest-update.py
bash -n packaging/publish-gitea.sh
packaging/publish-gitea.sh --dry-run        # avec un dist/ de test
```

`scripts/selftest-update.py` est totalement isolé : dossiers temporaires
(`HOME`, `XDG_*`, état, cache), fichiers `update.conf` dédiés, faux
`notify-send` et faux `pkexec` (placés en tête de `PATH`, ils journalisent
leurs arguments ; le faux `pkexec` échoue par défaut et n'est jamais appelé en
dry-run), serveur HTTP local éphémère sur `127.0.0.1:0` qui exige et vérifie
l'en-tête `Authorization: token …`, manifestes `file://` et chemins locaux.
Aucun accès réseau externe, aucun `/etc`, `/opt` ni gestionnaire de paquets
réel. Il couvre : comparaison de versions (`>`, `<`, `=`, release, préfixe `v`),
détection de distro, résolution d'URL relatives, chargement de configuration
(env > `OC_UPDATE_CONFIG` > utilisateur > `/etc`), validation du manifeste,
`check` disponible/à jour, `--quiet`, jeton HTTP + absence du jeton dans
journal/état/sorties/`status`, sha256 et taille invalides (aucun pkexec, aucun
résidu), commandes debian/fedora/suse, `status`, et la publication
`publish-gitea.sh --dry-run`. Sortie attendue :
`SELF-CHECK UPDATE OK (289 vérifications)` et code 0.

## Limites connues

- **Installation déléguée au gestionnaire de paquets** : apt-get/dnf/zypper
  installent le fichier local ; aucun dépôt distant n'est configuré par
  `oconnect-update`. Les dépendances doivent être satisfaites par les dépôts
  déjà configurés sur la machine.
- **Pas d'auto-mise à jour hors paquet** : `oconnect-update` ne se remplace
  pas lui-même ; il est mis à jour par le paquet `oconnect` (copie dans
  `/opt/oconnect/bin/oconnect-update`, lien `/usr/bin/oconnect-update`).
- **Redémarrage manuel de l'application** : après installation, l'application
  en cours d'exécution n'est pas relancée automatiquement ; la notification
  invite à relancer O+ Connect (« Relancez O+ Connect »).
- **Pas de rollback automatique** : l'intégrité repose sur SHA-256 dans le manifeste,
  dont la signature est facultative, et TLS. La [signature RPM](PAQUETAGE.md) peut
  être ajoutée séparément au moment de la construction.
  Le jeton contrôle l’accès ; `pkexec`/polkit autorise l’installation.
- **Une seule release suivie** (`TAG`, défaut `latest`) : pas de canal
  bêta/stable séparé autrement que par une URL de manifeste différente.
- **Comparaison de versions numérique** `X.Y.Z-R` : les suffixes non numériques
  (`-rc1`, `~beta`) ne sont pas gérés.
- **Notifications** : dépendent de `notify-send` et d'un serveur de
  notifications (DBus) ; en cas d'absence ou d'échec, l'échec est journalisé
  mais n'affecte pas le code retour.
- **Timer systemd** : les unités livrées (`/usr/lib/systemd/user/oconnect-update.{service,timer}`)
  exécutent `check --quiet` (2 min après le démarrage de la session utilisateur
  puis toutes les 24 h ; pas de `OnCalendar`/rattrapage calendaire) ; si le timer
  est désactivé/masqué, les vérifications restent possibles à la main ou via
  l'item de tray.
- **Verrou de concurrence** : `check` et `install` prennent un verrou exclusif
  (`~/.local/state/oconnect/update.lock`) ; si une autre vérification ou
  installation est en cours, `check` sort 0 sans rien faire et `install` sort 1
  (pas de double `pkexec`).
- **Sécurité du manifeste** : `sha256` doit faire exactement 64 caractères
  hexadécimaux ; une URL de paquet `file://` est refusée si le manifeste est
  servi en `http(s)`.
- **Taille du manifeste** limitée à 1 Mio ; le paquet est téléchargé en
  streaming (pas de reprise partielle après coupure, nouvel essai complet).

## Dépannage

- `oconnect-update status` : configuration effective, version vue, dernier état,
  chemins de l'état, du journal et du cache.
- `Erreur : HTTP 401/403` ou `manifeste invalide : JSON illisible` (page HTML de
  connexion Gitea) → jeton absent/invalide ou dépôt privé sans `UPDATE_TOKEN`
  (renseigner `~/.config/oconnect/update.conf`, chmod 600).
- `Erreur : distribution non prise en charge` → renseigner `OC_UPDATE_DISTRO`
  (`debian`, `fedora` ou `suse`) ou vérifier `/etc/os-release`.
- `Erreur : sha256 incorrect` → artefact corrompu ou manifeste désynchronisé :
  republier avec `packaging/publish-gitea.sh` puis relancer `check`.
- `Erreur : version installée introuvable` → `/opt/oconnect/share/VERSION`
  absent et paquet `oconnect` non installé ; utiliser `OC_UPDATE_VERSION` pour
  un essai depuis les sources.
- Journal complet : `${XDG_STATE_HOME:-~/.local/state}/oconnect/update.log`.
