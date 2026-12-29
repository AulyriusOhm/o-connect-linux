# ICDF 104 — FileService local, non raccordé au téléphone

`src/dsp-service/engine/icdf.py` implémente le fournisseur HTTP/2 gRPC de la voie B de [icdf_proto.md](livrables-2026-12-18/icdf_proto.md). Ce n'est pas un transport OAF. Aucun socket, import au démarrage de `DspEngine`, accès disque ou ouverture d'application. Le canal 104 reste un identifiant logique, pas un port.

## Essai isolé

Avec `h2` et `protobuf` disponibles dans l'environnement de test (versions testées : 4.4.1 et 7.37.1, Python 3.15.3 ; dépendances optionnelles non livrées) :

```sh
python3 src/dsp-service/engine/selftest_icdf.py -v
```

Le client h2 de test passe les octets entre deux piles HTTP/2 en mémoire. Un fichier temporaire de 845 056 octets est lu via `readFile`, retransmis via `writeFile` à une autre instance et comparé après sauvegarde dans un second fichier temporaire. Les tests exercent fenêtres HTTP/2, fragmentation de l'enveloppe, trois blocs, progression, trailers, fichier vide, vecteurs protobuf, refus de métadonnées, troncature, dépassement et annulation. Aucun test OPPO ni validation du dialecte gRPC interne OAF.

## Interface et droits

- Une instance `Provider(Grant(...))` par fichier, pair et opération autorisés localement. `exchange()` émet les paramètres initiaux ; `exchange(fragment)` reçoit au plus 65 536 octets HTTP/2 et renvoie les octets à transmettre, y compris les mises à jour de fenêtre. Un seul RPC actif. Jeter l'instance à la déconnexion, révocation, expiration ou erreur h2. Ne pas partager les instances entre pairs.
- `Grant(name, length, uri, source=bytes_choisis)` permet uniquement la lecture de cet instantané. `Grant(name, length, uri)` autorise une réception exacte en mémoire, jusqu'à 32 Mio. Le nom simple et l'URI sont comparés littéralement, jamais résolus. Aucun droit implicite sur `pcfilepath`, dossiers ou `extras`. Le code appelant reste responsable du consentement et de la destination locale.
- `createFile` valide la réservation en mémoire ; `openFile` vérifie la disponibilité sans lancer de programme. `deleteFile` abandonne uniquement le résultat reçu si `allow_discard=True` a été accordé séparément. `writeFile` peut démarrer sans `createFile` ; `received` passe de `None` à `bytes` seulement après fin complète. `FileStatus.length` est cumulatif. `readFile` émet des blocs de 409 600 octets maximum. Convention locale pour zéro octet : un `FileData` vide avec métadonnées. Refus via `grpc-status` (3, 7, 12), pas de simulation d'erreurs disque.

## Reste à intégrer avant activation

1. Obtenir de la couche AF/OAF authentifiée la négociation du service 104 et le flux applicatif validé de la session EPI `msgType 15`. Confirmer le transport réel (OAF ou CommonChannel TCP), ses frontières de trames, la décompression et le profil HTTP/2. Ne pas injecter directement les trames EPI dans `exchange` ni substituer un canal en clair.
2. Valider sur appareil les rôles client/fournisseur, les chemins RPC, les métadonnées répétées, les statuts et le fichier vide. Le client de test n'est pas un client de production. `ClipboardFileService/getUriContent` reste absent : schéma numéroté de `ClipData`/`UriRawInfo` et sens précis du streaming manquants.
3. Raccorder le consentement UI, la durée de vie des droits, les quotas, l'enregistrement local sans écrasement et les notifications de fin/annulation aux commandes `file_transfer` 1004/2001 une fois le canal de contrôle disponible. Aucune annonce 8080, aucun succès de transfert réel déduit du test local. Prévoir les dépendances dans la distribution avant tout import obligatoire.
