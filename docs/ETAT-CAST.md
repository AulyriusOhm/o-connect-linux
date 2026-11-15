# État du cast — 2026-11-13 (soir)

Suite du diagnostic du matin. La chaîne PC est désormais complète ; il reste **une**
condition côté téléphone.

## Corrigé et vérifié en direct

| # | Bug | Preuve | Correction |
|---|---|---|---|
| 1 | `phone_start_mirror` jamais traité | 0 occurrence dans `src/` | `epi_tl.on_mac_topic` relance `cast_sequence` à la réception |
| 2 | Identité ODMF en double | `VerifyClientIdentity decrypt cipher failed` | `cast-service` publie son identité dans `/tmp/oplus-cast-identity.json`, lue par `epi_tl.odmf_auth_info()` |
| 3 | Auth envoyée 3 s trop tard | `cast_time=3171`, `disconnect_type=media_failed` | `OdmfAuthRequest` envoyé dès la connexion → **13 ms** |
| 4 | Pas de `a=group:BUNDLE` | offre sans BUNDLE | `webrtcbin bundle-policy=max-bundle` |

## Chaîne validée (journaux du 2026-11-13, 15:32)

```
PC    New connection ×2
PC    OdmfAuthRequest immédiat
PC    AUTH SUCCESS ×2 (13 ms)          bus video 45775739 / bus audio 0000004750709
PC    PAIRED, PairSuccess, file SDP vidée
PC    SET_PARAMETER 1272x2772@60
PC    SetVideoResolutionAndBitrate: 2K → min=10000 max=10000 kbps
PC    TimeSync UDP: offset=-350 ms, rtt=6 ms
TEL   handleReceiveData key = rsp_odmf_key → startCast
TEL   handleOdmfKeyReceived: signalServerPort = 7236
TEL   Received remote OFFER in state: normal → Creating ANSWER...
TEL   createVirtualDisplayRequest
TEL   mMediaProjection registerCallback
```

## Blocage restant : l'écran virtuel de capture

```
TEL 15:32:40.050  START u0 ... MediaProjectionPermissionActivity  mCallingUid=10142 (com.oplus.cast)
TEL 15:32:40.175  ar is finishing ... com.oplus.cast/.ui.RecordVideoPermissionActivity
TEL 15:32:40.295  removeAppToken MediaProjectionPermissionActivity
TEL 15:32:40.477  Content Recording: Stopped active MediaProjection stopReason=1
TEL 15:32:40.538  E/heycast_CastDisplayManager: virtualDisplay is null
TEL               disconnect_type=media_failed
```

Le dialogue de consentement Android 14 s'ouvre et se ferme en **~120 ms** (mesuré : absent
à +300 ms). Sans consentement, `virtualDisplay` reste nul, le moteur du téléphone n'a pas de
source vidéo et coupe.

Ce n'est plus le protocole : tout ce que le PC doit dire est dit, au bon format et dans les
délais. C'est la fenêtre de consentement de l'app téléphone qui ne tient pas.

## Pistes, par ordre de coût

1. **Déclencher le cast depuis le téléphone** (tuile « Screencast » des réglages rapides, ou
   notification O+ Connect) au lieu du panneau : c'est le chemin qui marchait le 12/11
   (`docs/ODMF_CAST.md` §« chemin qui marche »). Le dialogue y tient probablement parce que
   `com.oplus.cast` est au premier plan.
2. `adb shell pm clear com.oplus.cast` : purge l'état MediaProjection de l'app.
3. Comparer avec le PC officiel sous Wine : si l'officiel obtient le consentement, la
   différence est dans un champ de `rsp_odmf_key` (`notifyKey` est vide chez nous).

## Détail utile : candidats ICE pollués

Notre agent annonce, en plus de `192.168.42.75` (ethernet) et `192.168.42.40` (wifi) :
`10.10.10.12` (TUN `pc_principal`, résidu de proxy/VPN), de l'IPv6 mondial et du link-local.
Ce n'est pas bloquant (le téléphone coupe avant l'ICE) mais c'est du bruit et des faux
candidats. À filtrer quand on touchera au plan média : n'annoncer que les interfaces du
réseau du téléphone.

## Mise à jour 15:40 — consentement de confidentialité obtenu, dialogue toujours fuyant

`pm clear com.oplus.cast` a réinitialisé l'app : elle exigeait un consentement de
confidentialité (`PrivacyPolicyAlert`, `hasAgreePrivacy:false` → « privacy not allowed, can
not create engine »). Les trois permissions ont été activées et « Accepter et continuer »
validé — l'engine peut de nouveau démarrer.

Malgré cela, le dialogue `MediaProjectionPermissionActivity` continue de s'ouvrir et d'être
retiré en **~180 ms** :

```
15:40:24.224  setAppVisibility MediaProjectionPermissionActivity
15:40:24.281  ar is finishing ... (RecordVideoPermissionActivity)
15:40:24.405  removeAppToken MediaProjectionPermissionActivity
15:40:24.642  onCastStopped ... media_failed   (cost_time=503 ms)
```

Un tap pré-positionné (`input tap 990 2098`, coordonnée des notes de reverse, envoyé 280 ms
après le tap Screencast) n'a pas fonctionné non plus.

### Deux hypothèses restantes, dans l'ordre

1. **Écouteur Bluetooth connecté.** L'engine journalise
   `startCast override audioPath from 0 to phone, earphone connected` : avec des écouteurs
   appairés, le téléphone bascule la sortie audio et prend un chemin de capture
   différent. Test : déconnecter les écouteurs et retenter. C'est le seul écart visible
   entre la configuration actuelle et celle du 12/11 (où la projection était accordée).
2. **`RecordVideoPermissionActivity` se ferme elle-même** : l'activité qui lance l'intent
   MediaProjection est terminée aussitôt, ce qui emporte le dialogue. À comparer avec un
   déclenchement depuis une autre entrée (tuile « Screencast » des réglages rapides,
   notification O+ Connect) où `com.oplus.cast` est au premier plan.

À noter dans `CastInfo` à l'arrêt : `isSupportOdmf=false`, `supportMirror=false` — l'état
final se construit par défaut, ne pas en conclure que le PC est mal annoncé (le `startCast`
journalise bien `isSupportOdmf = true`).

## Piste majeure trouvée en fin de session : `screen_record_authorize`

Le PC publie `screen_record_authorize {allow_value: 0}` devant chaque cast. Or
`docs/OFFICIEL-TELEPHONE.md:331` : c'est la **réponse à la demande d'enregistrement
d'écran** du téléphone (`{allow_value: 0|1}`), et `:656` note explicitement ce point comme
**« Incomplet : `0` sans savoir si l'utilisateur a autorisé l'enregistrement »**.

Autrement dit le PC répondait **« enregistrement non autorisé »** à chaque demande. C'est
cohérent avec `RecordVideoPermissionActivity` qui se referme en 180 ms sans créer de
`virtualDisplay`.

Valeurs observées côté téléphone dans une même session : `allow_value = 2` puis `0`
(états internes), et le PC répondait `0`.

**Corrigé** : `epi_tl` répond désormais `{allow_value: 1}` à la réception (garde
`record_authorized_reply` pour éviter la boucle), et la valeur par défaut de `CAST_EXTRA`
passe de `0` à `1` dans `config.py` **et** `media/mediastream_protocol.py` (cette variable
d'environnement écrasait le défaut). Non encore validé sur le téléphone : la session de
test a été interrompue par un changement d'IP du téléphone (`192.168.42.59` →
`192.168.42.16`, DHCP) qui a cassé adb Wi-Fi puis la découverte.

## État des services à la fin de session

* `cast-service` : à l'écoute sur 7236, identité publiée, plan média GStreamer prêt.
* cœur legacy : à relancer avec `OCONNECT_EXTERNAL_CAST=1`.
* téléphone : IP **192.168.42.16** (l'IP inscrite en dur dans les journaux de l'app est
  désormais la bonne, par hasard).

## Prochaine action (courte et précise)

1. `oconnect connect` avec `OCONNECT_EXTERNAL_CAST=1`, orchestrateur avec `--device-ip 192.168.42.16`.
2. Panneau O+ Connect → DeepPurple → Connecter → Screencast.
3. Vérifier dans le logcat du téléphone la présence de `createVirtualDisplay` **et** de
   `virtualDisplay != null`. Si oui, les trames doivent arriver et `onCastSuccess` se
   déclencher côté PC.
