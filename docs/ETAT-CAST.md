# État du cast — 2026-11-13

Constat de fin de session, avec les preuves et les prochaines expériences.

## Ce qui est prouvé

### 1. Le bouton « Screencast » du téléphone ne démarre rien

`CastSceneManager.java:1553-1556` : la méthode appelée par le bouton panneau ne fait que
poser une statistique. Toute la chaîne (dialog MediaProjection, ouverture des deux sockets
ODMF) part exclusivement du **PC**, via `rsp_odmf_key`.

Conséquence : lancer le cast depuis le téléphone ne peut pas fonctionner, quel que soit
l'état du PC. Il faut que le PC publie `rsp_odmf_key`.

### 2. Ce que le téléphone exige dans `rsp_odmf_key`

`CastSceneManager.java:1131-1141` — `handleReceiveData` parse `value` avec
`new Gson().fromJson(value, CastParams.class)`, puis :

```java
if (signalServerPort == -1 || odmfAuthInfo == null) {   // :1031
    warning("handleOdmfKeyReceived: failed");
    return false;                                        // aucun cast
}
```

* `port` doit valoir 7236 (int) ;
* `odmf_auth_info` doit être une **chaîne non nulle** ;
* `component_name` vide ⇒ `rtspPort = 7236` et `castScenario = 0` (`:1106-1110`) ;
* schéma exact : `CastParams` (`:31-56`), clés `port`, `clientId`, `odmf_auth_info`,
  `server_ip`, `component_name`, `notifyKey`, `privacyProtect`.

Notre publication respecte ce schéma (`epi_tl.dbs_cast_payload`).

### 3. Le message n'arrive pas au handler du téléphone

Capture logcat complète pendant une publication :
* le PC envoie `CAST SEND rsp_odmf_key msgType=42 (635 B)` ;
* le téléphone n'émet **aucune** ligne `handleReceiveData key = rsp_odmf_key`,
  ni `startCast` (`CastSceneManager.java:1082`), ni `handleOdmfKeyReceived: failed` ;
* les 8 messages `Oplus_Cast` visibles côté téléphone portent tous `client_id: 0`
  (publications du téléphone lui-même), aucun `client_id: 1` (le PC).

Test complémentaire : forcer `msg_type = 50` (`ConstantsKt.CAST_ABILITY_SYNC`) au lieu de
`0` ne change rien.

**Conclusion : la livraison PC → téléphone sur le databus est le point de blocage actuel.**
Ce n'est pas un problème d'OMDF, ni de notre service de cast : le téléphone ne reçoit pas
l'ordre de démarrer.

## Prochaines expériences (dans cet ordre)

1. Faire réagir le téléphone à un message PC dont la réaction est **observable** :
   publier `screen_record_authorize {allow_value: 1}` et regarder si la valeur publiée
   par le téléphone (`client_id: 0`) change. Si non → la voie PC→téléphone est morte,
   inutile de chercher plus loin dans le cast.
2. Vérifier que le PC émet sur le bon socket TL : `cast_sequence()` utilise le socket EPI
   (`ksc`) ; comparer avec le socket sur lequel le téléphone publie ses propres messages.
3. Comparer `dbr_build(...)+tl_wrap(...)` du PC avec une trame du téléphone décodée
   (`tools/dev/tl_cipher.py`) : ids, `dbs_msg_to_device`, `dbs_msg_encrypt`.
4. Seulement ensuite : rouvrir la question de l'identité annoncée
   (`deviceType=6`, `modelId=OPPO平板01`, `MacClientVersion=17.20.3`) — elle n'est
   **pas** démontrée bloquante et ne doit pas être modifiée à l'aveugle.

## Ce qui est indépendant de ce blocage (acquis ce jour)

* `cast-service` : contrat HTTP officiel (9 endpoints `castipc`) + événements
  `cast_callback` — 42 vérifications.
* Protocole ODMF : framing, ECDH, appairage des 2 sockets, file SDP, commandes,
  serveur de temps 7238 — 66 vérifications.
* Plan média GStreamer : `webrtcbin` + HEVC/H.264 natif + `glimagesink`, 0 perte,
  220 fps de capacité, plage de débit officielle dans le SDP (`b=AS` + `x-google-*`).
* Orchestrateur : spawn du service, attente de `cast_service_enable`,
  `/change_hardware_acceleration`, `/start_mirror` — testé bout en bout.
* UI officielle Electron : démarre sous Linux (1726 modules, fenêtres ouvertes).
