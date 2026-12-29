# Compte OPPO et reconnexion automatique

**État : pas de liaison cloud Linux.** La recherche locale, l’autorisation d’une session et la reconnaissance d’appareils du même compte sont trois choses distinctes. Les réglages de recherche ne connectent pas le PC au compte. Pour l’instant, sélectionner le PC dans O+ Connect sur le téléphone.

## Alternatives locales testées en simulation

Les projets [Reiux](https://github.com/Reiux/oplus-connect-linux) et [RuriMeiko](https://github.com/RuriMeiko/oplus-connect-linux) distinguent le QR de la reprise de session. Le premier utilise en plus une connexion SCP sortante et un stockage des associations. Notre serveur SCP reçoit les demandes ; il ne sait pas encore reprendre une association en tant que client. Les annonces réseau ne suffisent pas à établir cette confiance.

- **Recherche active** : voir [SDP 17](SDP-17.md). La recherche ne dépend plus uniquement de l’ancienne IP du téléphone. Elle n’est lancée que sur demande ou selon les préférences du bureau. Elle ne franchit pas un réseau qui bloque le multicast.
- **QR expérimental** : dans Connexion Wi-Fi, choisir « Afficher le QR code ». Utiliser le scanner O+ Connect, sans ouvrir de page Web. L’encodage est local et reprend l’enveloppe `lan_connect` et le domaine européen du client 17.x. Le PC déclare Linux, sans SSID ni compte associé. Ne pas partager le code : il contient l’adresse locale, le nom et l’identifiant du PC. Masquer le code n’invalide pas une copie. La reconnaissance de Linux par ColorOS reste à vérifier sur appareil.

## Vérifications sur O+ Connect macOS 17.100.15 x64 export

Analyse statique du DMG fourni, sans exécution du client ni envoi d’identifiants. Les noms ci-dessous permettent de retrouver les points de contrôle sans archiver de secrets.

| Étape | Observation | Conséquence pour Linux |
| --- | --- | --- |
| Région | `app.asar/background.js` : `currentRegion()` vaut `export`. Le chemin `isGdpr()` désactive l’initialisation du compte. | Ne pas généraliser à toutes les éditions ni déduire la région d’un compte depuis la langue du PC. |
| Connexion | `pages/login/loginframe.html` et le module `js/chunk-common` utilisent le SDK Web HeyTap, une application enregistrée et une URL de retour gérée par OPPO. | Une page Web de connexion générique ne fournit pas une session O+ Connect. |
| Session | Le processus principal échange le code, lit le profil, gère l’expiration et le renouvellement. Les requêtes dépendent d’identifiants applicatifs de cette édition. | Il faut un accès autorisé pour le client Linux. Ne pas copier les secrets du Mac, importer une session ou demander le mot de passe à l’utilisateur. |
| Liaison | `loginAndGerUserInfo` appelle le service local `/login_and_get_user_info`. `updateUserInfo` participe également à l’enregistrement de l’appareil pour les services distants. | Obtenir un profil ne prouve ni la liaison de ce PC ni celle du téléphone. |
| Reconnexion | Le binaire Mach-O `Resources/daemon/O+Connect Service` contient notamment `discovery_senseless`, `open_senseless_connection`, `AccountDigest` et `SENSELESS-ACK`. L’interface consomme `is_same_account`. | Ces symboles ne spécifient pas le contrat de confiance. Voir aussi [découverte Android](AUTH-CONNEXION-17.md) et [compte et LAN](REVERSE-LAN-16.md#64-compte-o--ad-questions-3-et-4--réponse-ferme). |

## Limites du portage et critères de validation

- `src/dsp-service/main.py` conserve la réponse vide pour une consultation sans compte. Une tentative de liaison avec jeton ou identifiant SSO retourne désormais HTTP 501 au lieu de déclarer un succès vide. Aucun accès au cloud n’est effectué. Les erreurs de décodage IPC ne reprennent plus les paramètres dans les logs ou la réponse.
- `src/dsp-service/engine/__init__.py` mémorise les réglages `senseless` mais ne lance pas cette procédure. `engine/sdp.py` journalise la réception. Une adresse IP, un nom, `DSP_SAME_ACCOUNT` ou une valeur de test `DSP_ACCOUNT_DIGEST` ne constituent pas une preuve d’identité.
- Le [site O+ Connect](https://connect.oppo.com/) et le [portail développeurs OPPO](https://developers.oppomobile.com/) n’ont pas permis d’identifier de contrat public vérifiable donnant à une application Linux tierce l’accès à la liaison O+ Connect. À demander à OPPO : inscription client Linux, redirection autorisée, droits sur les appareils associés et interface de reconnexion. Un compte utilisateur seul ne remplace pas ces éléments.
- Avant activation : vérifier connexion et déconnexion avec le fournisseur, stockage dans le trousseau système, révocation, puis reconnexion après redémarrage et changement d’IP. Contrôles négatifs : compte différent, appareil oublié, jeton expiré, déconnexion volontaire. Ne jamais valider automatiquement une demande sur la seule foi d’un nom ou d’une adresse réseau.
