# Écho pour Linux

Bureau non officiel pour les téléphones OPPO compatibles O+ Connect. L’interface GPUI, le miroir et les services sont écrits en Rust. Pas de dépendance à Python, Electron ou Node.js à l’exécution.

## Installation

Télécharger le [RPM ou le DEB x86_64 et SHA256SUMS](https://github.com/AulyriusOhm/o-connect-linux/releases/tag/v0.1.0) pour une session Wayland avec **glibc 2.44 minimum** (`ldd --version`). Vérifier le fichier téléchargé avec `sha256sum --ignore-missing -c SHA256SUMS`, puis installer avec la commande adaptée :

```sh
sudo dnf install ./echo-native-0.1.0-1.x86_64.rpm
# ou
sudo apt install ./echo-native_0.1.0-1_amd64.deb
```

La numérotation native repart à 0.1.0. Ce paquet **ne remplace pas** `oconnect` 16.x. Quitter entièrement l’ancienne application avant de lancer `echo-ui` : les deux utilisent les mêmes ports. Les mises à jour de la version native sont manuelles. Si la glibc de votre distribution est trop ancienne pour les binaires fournis, [compiler localement](native/README.md).

## Connexion

1. Sur un même réseau de confiance, ouvrir O+ Connect sur le téléphone et Écho sur le PC.
2. Vérifier le téléphone détecté et choisir **Se connecter**. Confirmer sur le téléphone si ColorOS le demande. Mémoriser le téléphone ne garantit pas une reconnexion sans confirmation.
3. Depuis l’accueil, ouvrir **Écran miroir** pour la vidéo, le son et les commandes, ou partager des fichiers sans ADB. Pour envoyer du texte du PC au téléphone, ouvrir **Presse-papiers**, vérifier l’aperçu puis confirmer. Le téléphone doit autoriser cette fonction.

Les fonctions USB optionnelles utilisent ADB et scrcpy. Le dépôt ne contient pas l’application officielle OPPO. Le moteur OShare s’appuie sur [oplus-connect de YuKongA](https://github.com/YuKongA/oplus-connect) sous [licence MIT](native/vendor/oplus-connect-daemon/LICENSE).

[Compilation, tests et limites](native/README.md) · [Ancienne version Electron et Python](https://github.com/AulyriusOhm/o-connect-linux/tree/v16.0.33-12)
