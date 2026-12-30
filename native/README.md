# Écho natif — développement

Utiliser `rustup` et lancer Cargo depuis `native/` pour respecter la version de Rust et les paramètres de Fontconfig du projet. Prévoir un compilateur C/C++, CMake, NASM, pkg-config et les bibliothèques de développement Wayland, xkbcommon, Fontconfig, Opus, PulseAudio et libyuv. GPUI nécessite un pilote graphique compatible Vulkan. Le son fonctionne avec PulseAudio ou PipeWire-Pulse.

```sh
cd native
cargo build --workspace --locked
./target/debug/echo-ui
```

Une seconde invocation réaffiche la fenêtre. La fermeture maintient la session si une icône de notification est disponible et que l’option correspondante est activée. **Quitter Écho** ou `./target/debug/echo-ui --stop` arrête le bureau. Les préférences sont dans `$XDG_CONFIG_HOME/oconnect/native.json` (par défaut `~/.config/oconnect/native.json`).

## Services

- `echo-ui` : bureau GPUI et fenêtre miroir. Le flux H.264 est décodé avec OpenH264 puis converti avec libyuv. Le clavier envoie des codes de touches Android, pas du texte Unicode. Clic droit : retour.
- `echo-oshare` : processus enfant pour la découverte, la connexion, les transferts, le presse-papiers et WebRTC. Basé sur [oplus-connect-daemon](https://github.com/YuKongA/oplus-connect/tree/69e2472c04a6588f7942437538775b992553c80e/oplus-connect-daemon) adapté pour Écho. Quitter tout autre service utilisant le port 10150. La découverte seule n’autorise pas une connexion.
- `echo-rc` : service de contrôle local séparé. `RC_DRY_RUN=1` neutralise les actions hôte. La présence de son socket ne prouve pas une connexion du téléphone.

**Mémoriser ce téléphone** exige une session authentifiée et conserve une association dans `~/.config/oppo-connect/echo-pairing.bin` (fichier privé non chiffré, ne pas partager). **Oublier ce téléphone** supprime cette association et ferme la connexion. Le consentement reste nécessaire en cas de nouvel appairage.

Les fichiers reçus après autorisation arrivent dans `~/Downloads/OPlusConnect`. Utiliser le glisser-déposer ou le sélecteur Zenity pour envoyer un fichier. L’envoi PC → téléphone peut expirer si ColorOS n’ouvre pas le canal. Le presse-papiers envoie uniquement le texte confirmé (16 384 octets UTF-8 maximum, sous réserve de la taille de trame encodée). Le résultat confirme l’écriture réseau, pas le collage sur Android.

## Contrôles et paquets

```sh
cargo fmt --all --check
cargo test --locked --workspace
cargo clippy --locked --workspace --all-targets -- -D warnings
cargo build --locked --workspace
bash tests/oshare.sh
./package.sh release
```

Le test OShare nécessite `unshare` avec espaces de noms utilisateur et réseau, `ip`, `jq` et `timeout`. Il ne contacte aucun téléphone. Pour un essai réel, débrancher le câble, désactiver le débogage sans fil et vérifier séparément les deux sens de transfert, le collage du texte et la synchronisation du miroir.

Sur x86_64, avec GNU binutils, tar, gzip et rpmbuild, les paquets et empreintes sont produits dans `target/packages/release/`. La version de glibc minimale est déduite des symboles requis par les binaires. Construire sur la distribution cible pour une meilleure compatibilité.
