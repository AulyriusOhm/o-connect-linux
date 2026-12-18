# tools/phone-usb — pilotage du vrai téléphone OnePlus (Android 17 / OPSynergy 17.x)

Outillage pour rejouer rapidement la connexion O+ Connect entre le **vrai téléphone**
OnePlus CPH2791 (Android 17, OPSynergy 17.20.11, série `DEMO000000000001`, Wi-Fi
`192.168.42.16`) et la **pile PC Linux** (`192.168.42.71`, logs `/tmp/oc-lan`) pendant les
itérations SCP `keyType=2` (OOBKEY) / bascule UKEY2.

Aucun script ne lance adb ni la pile à l'import ou dans `selftest.sh`.

## Fichiers

| Fichier | Rôle |
|---|---|
| `lib.sh` | point d'entrée de la lib (`source` `lib/adb.sh`) : `. tools/phone-usb/lib.sh` |
| `lib/adb.sh` | lib shell : `phone_check`, `phone_adb`, `phone_sh`, `phone_tap`, `phone_focus`, `phone_wait_focus`, `phone_wake`, `phone_launch_mydevices`, `phone_ui_dump`, `phone_ui_center`, **`phone_top_activity`**, **`phone_dump_texts`**, **`phone_tap_text`**, **`phone_screen_capture`** |
| `lib/uiauto.py` | parseur XML `uiautomator dump` : `center` (`--near X,Y`, `--clickable-only`, `--exact`), `list`, `texts` |
| `connect_pc.sh` | rejoue la connexion : réveil → « Mes appareils » → carte `DeepPurple` → `UnifyPanelActivity` → « Connecter » → observation (activité, textes, capture PNG) |
| `pc_stack_wifi.sh` | pilote `scripts/run-lan.sh` avec l'env LAN Wi-Fi (`192.168.42.71` ↔ `192.168.42.16`, logs `/tmp/oc-lan`) : `start`/`restart` (arrêt → `--daemon` → attente moteur prêt → statut), `stop`, `status` |
| `watch_scp.sh` | suit pendant N s (ou en continu) le log dsp **et** le logcat téléphone (`PTC.SCP`/`PTC.CONN`/`keyType`/OOBKEY/auth/2509) avec préfixes `[dsp]`/`[tel]` |
| `tests/fake_adb.sh` | faux adb partagé par les autotests (aucun téléphone contacté) |
| `tests/test_uiauto.py` + `tests/fixtures/*.xml` | 16 tests unitaires du parseur uiautomator sur XML factices |
| `tests/test_lib.sh` | 20 vérifs des fonctions `phone_*` (dont `phone_top_activity`, `phone_dump_texts`, `phone_tap_text`, `phone_screen_capture`) |
| `tests/test_connect_pc.sh` | 41 vérifs de `connect_pc.sh` avec faux adb (taps, replis, observation, codes de sortie) |
| `tests/test_watch_scp.sh` | 28 vérifs de `watch_scp.sh` (log synthétique + faux logcat) |
| `selftest.sh` | `bash -n` + syntaxe Python + tous les tests + `--help` |

## Boucle typique

```bash
# 1. relancer la pile PC calée Wi-Fi (arrêt -> run-lan.sh --daemon -> attente moteur prêt -> statut)
tools/phone-usb/pc_stack_wifi.sh restart

# 2. suivre dsp + téléphone pendant 25 s (ou sans durée : Ctrl-C)
tools/phone-usb/watch_scp.sh 25

# 3. rejouer la connexion sur le téléphone (idempotent : marche depuis le launcher,
#    « Mes appareils » ou déjà sur UnifyPanelActivity) + observation post-clic
tools/phone-usb/connect_pc.sh
```

## lib.sh / lib/adb.sh

Variables d'environnement (défauts surchargeables avant l'appel ou par options) :
`PHONE_SERIAL=DEMO000000000001`, `ADB=~/Android/Sdk/platform-tools/adb`,
`PHONE_ADB_TIMEOUT=20`, `PHONE_UI_DUMP=/tmp/phone-usb-ui.xml`,
`PHONE_UI_REMOTE=/data/local/tmp/phone_usb_ui.xml`, `PHONE_SHOT_DIR=/tmp/oc-lan/shots`,
`PHONE_SCREEN_W=1272`, `PHONE_SCREEN_H=2772`, `PHONE_DEVICE_TEXT=DeepPurple`,
`PHONE_CARD_X=980`, `PHONE_CARD_Y=795`, `PHONE_CONNECT_X=1046`,
`PHONE_CONNECT_Y=1992`, `PHONE_CONNECT_TEXT`, `PHONE_INSTRUCTIONS_TEXT`,
`MYDEVICES_PKG`/`MYDEVICES_ACTIVITY`, `LINKER_PKG`, `UNIFY_ACTIVITY_RE`.

Fonctions utiles (utilisables depuis un shell après `. tools/phone-usb/lib.sh`) :
- `phone_check` : vérifie adb + `get-state == device` (sinon exit 1).
- `phone_top_activity` : activité au premier plan (`dumpsys activity activities`
  `topResumedActivity`/`mResumedActivity`, repli `dumpsys window mCurrentFocus`).
- `phone_dump_texts [fichier]` : `uiautomator dump` + `uiauto.py texts` (textes et
  content-desc visibles avec bounds).
- `phone_tap_text "<regex>" [--near X,Y] [--fallback X,Y] [--clickable-only] [--exact]` :
  localise par uiautomator (le plus proche de `--near`, sinon `--fallback`), tape, renseigne
  `PHONE_TAP_X/Y/SRC` ; retourne 1 si introuvable sans repli.
- `phone_screen_capture fichier.png` (et alias `phone_screencap`) : `screencap -p`,
  crée le dossier parent, retourne 1 si échec/fichier vide (sans quitter).
- `phone_focus`, `phone_wait_focus <regex> <s>`, `phone_wake`, `phone_launch_mydevices`,
  `phone_ui_dump [fichier]`, `phone_ui_center <xml> <regex> [...]`.

## connect_pc.sh

Déroulé par défaut :
1. `phone_check` (`adb -s <série> get-state` doit valoir `device`).
2. Réveil (`KEYCODE_WAKEUP`, `wm dismiss-keyguard`, swipe si keyguard détecté).
3. `am start -n com.heytap.mydevices/com.oplus.mydevices.deviceui.devicecard.DeviceCardHomeActivity`
   (repli `monkey -p com.heytap.mydevices`), attente du focus `DeviceCardHomeActivity`
   (ou `UnifyPanelActivity` : si la page détail est déjà au premier plan, la carte est sautée).
4. Carte `DeepPurple` : centre uiautomator le plus proche de `(980,795)`, sinon repli
   coordonnées `(980,795)`.
5. Attente du focus `UnifyPanelActivity` (max 6 s par défaut).
6. Bouton « Connecter » : nœud correspondant à
   `^(Connecter|Connect|连接|连接设备|Conectar|Conecte|接続)$` le plus proche de `(1046,1992)`,
   sinon si la page affiche `Instructions` → **code 3** sans taper, sinon repli `(1046,1992)`.
7. `input tap` sur « Connecter » **(retour 0 garanti dès ce tap)**.
8. Observation post-clic (`--post-wait`, défaut 1.5 s) : activité au premier plan, textes
   affichés (`phone_dump_texts`, extrait 40 lignes), capture PNG (`phone_screen_capture`)
   dans `$PHONE_SHOT_DIR/connect_<date>.png` par défaut. Un échec d'observation ou de
   capture est signalé en avertissement mais ne change pas le code de sortie.

Options : `--serial S`, `--detail` (déjà sur la page détail : saute lancement + carte),
`--no-launch`, `--coords` (taps aux coordonnées sans uiautomator), `--reset`
(`am force-stop` de `com.heytap.mydevices` et `com.oplus.linker` **uniquement**, jamais
`com.oplus.cast`), `--no-wake`, `--card-x/--card-y`, `--connect-x/--connect-y`,
`--device-text`, `--connect-text`, `--instructions-text`, `--launch-wait S` (1.2),
`--detail-wait S` (6), `--post-wait S` (1.5), `--capture FICHIER`, `--no-capture`,
`-h/--help`.

Codes de sortie : `0` tap « Connecter » effectué ; `1` argument/environnement (adb
introuvable, téléphone injoignable) ; `2` échec d'une commande adb ; `3` bouton
« Connecter » remplacé par « Instructions » (appareil non découvert ou fenêtre 30 s
expirée) — aucun tap.

```bash
./connect_pc.sh                      # séquence complète + observation + capture
./connect_pc.sh --detail             # déjà sur UnifyPanelActivity
./connect_pc.sh --coords --no-wake   # taps purs aux coordonnées (le plus rapide)
./connect_pc.sh --reset              # état « Introuvable » -> force-stop mydevices+linker
./connect_pc.sh --no-capture --post-wait 0
```

## pc_stack_wifi.sh

Enveloppe `scripts/run-lan.sh` (racine détectée à `../..` du script, sinon `--root DIR`
ou env `OC_REPO_ROOT`) :

| Mode | Effet |
|---|---|
| `start` (défaut) | `run-lan.sh --stop` (sauf `--no-stop`) puis `run-lan.sh --daemon` avec l'env LAN Wi-Fi ; attend la ligne `moteur protocole prêt` dans `dsp-service.log` (max `OC_STACK_READY_TIMEOUT`, défaut 30 s) ; affiche `run-lan.sh --status` ; code 1 si le moteur n'est pas prêt |
| `restart` | arrêt puis démarrage complet avec attente + statut |
| `stop` | `run-lan.sh --stop` |
| `status` | config Wi-Fi, IP locale, ping du téléphone, puis `run-lan.sh --status` |

Options : `--pc-ip IP` (à défaut env `OC_LAN_HOST_IP`, sinon `PC_WIFI_IP`, défaut
`192.168.42.71`), `--phone-ip IP` (`OC_LAN_PHONE_IP`, sinon `PHONE_WIFI_IP`, défaut
`192.168.42.16`), `--log-dir DIR` (env `OC_LAN_LOG_DIR`, défaut `/tmp/oc-lan`),
`--root DIR`, `--stack-only` (sans UI Electron, transmet `--stack-only`, premier plan,
sans attente), `--foreground` (premier plan, sans attente), `--no-stop`, `-h/--help`.

Env transmis à `run-lan.sh` : `OC_LAN_HOST_IP=<pc>`, `OC_LAN_PHONE_IP=<téléphone>`,
`OC_LAN_LOG_DIR=<logs>`, `OC_LAN_DEVICE_TYPE=6` et `WFD_SINK_EMBED=1` par défaut.
L'IP du téléphone change en DHCP : vérifier avec `status` ou passer `--phone-ip`.

## watch_scp.sh

Suit **le log dsp** (`$DSP_LOG` ou `${OC_LAN_LOG_DIR:-/tmp/oc-lan}/dsp-service.log`,
préfixe `[dsp]`) **et le logcat du téléphone** (`adb -s <série> logcat -v time`,
préfixe `[tel]`). Couleurs automatiques si terminal (`--color`/`--no-color`).

- Filtre dsp défaut : `[scp]|[epi]|connect_callback|SESSION-CONNECTEE|rsp_odmf_key` ;
  exclusion défaut : `TL HEARTBEAT` (les SDP ANNOUNCE/QUERY sont masqués, `--sdp` les ajoute).
- Filtre téléphone défaut : `PTC.SCP|PTC.CONN.Sc*|ScpAddressing|ScpClient/Server/OobKey/UKey2/
  Sync|RealScp|keyType|key type|OOBKEY|UKEY2|SYNC_SECURE|2509|2508|2545|2560|Authenticate|AUTH_`.
- Durée : `-t S`, `--timeout S`, `--duration S` ou argument positionnel `watch_scp.sh 25` ;
  sans durée, suivi continu jusqu'à Ctrl-C. `--once`/`--check` = instantané dsp + tél
  (logcat `-d -t 800`, non destructif) et sortie.
- Téléphone : activé en auto si `adb get-state` répond `device` (sinon avertissement et
  mode dsp seul) ; `--phone` exige le téléphone (code 1 sinon) ; `--no-phone` le désactive.
- Autres options : `--log FICHIER`, `-n/--lines N` (40), `--from-start`, `--filter REGEX`,
  `--exclude REGEX`, `--no-exclude`, `--serial SERIAL`, `--phone-filter REGEX`, `-h`.

Marqueurs dsp : `SCP-CONNECTED`, `SCP SYNC keyType=…`, `SCP OOBKEY_FINISHED`,
`SCP UKEY2 terminé`, `SCP SYNC_SECURE`, `SCP DISCONNECT`, `EPI-CONNECTED`,
`SESSION-CONNECTEE`, `connect_callback onConnected`.
Marqueurs tél : `keyType: 2`, `key type not match， change to ukey2`, `ScpOobKey`/ndsf,
`2509`/`2508`/`2545`/`2560`, `ScpAddressing`, `SYNC_SECURE`, `Authenticate`.

```bash
./watch_scp.sh 25                 # suit dsp + tél pendant 25 s
./watch_scp.sh --once -n 30       # instantané dsp + tél
./watch_scp.sh --timeout 20 --sdp # 20 s avec les SDP QUERY/ANNOUNCE
./watch_scp.sh --no-phone 10      # côté PC seulement
./watch_scp.sh --phone-filter 'PTC\.CONN|PTC\.SCP' 15   # tout PTC.CONN
```

## Tests

```bash
# tout (bash -n, syntaxe Python, 16 tests uiautomator, 20 vérifs lib,
#       41 vérifs connect_pc, 28 vérifs watch_scp, --help des 3 scripts)
tools/phone-usb/selftest.sh

# ciblés
bash -n tools/phone-usb/*.sh tools/phone-usb/lib/*.sh tools/phone-usb/tests/*.sh
python3 tools/phone-usb/tests/test_uiauto.py
bash tools/phone-usb/tests/test_lib.sh
bash tools/phone-usb/tests/test_connect_pc.sh
bash tools/phone-usb/tests/test_watch_scp.sh
```

Aucun de ces tests ne touche au téléphone ni à la pile réelle : `ADB` pointe sur
`tests/fake_adb.sh` (ou `/nonexistent/adb`), le log dsp est un fichier synthétique et les
XML viennent de `tests/fixtures/`.
