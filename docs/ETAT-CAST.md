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

---

## Mise à jour 2026-12-18 — T27 (B6/B7/B11/B13 + audio OPUS réel)

Correctifs dans `src/cast-service/**` uniquement (aucun adb, pile live non touchée).

| # | Constat réel 2026-12-18 | Correction | Preuve hors téléphone |
|---|---|---|---|
| B6 | 1re paire ODMF avortée : `commande GStreamer: SDP local: ligne vide dans le corps (attribut hors section)` (cast-service.log:576) quand `/start_mirror` n'avait pas fixé la résolution (0x0) | (1) `media/sdp.py` : `strip_rtcp_mux_only` / `inject_bitrate` ne doublent plus le séparateur final (`_lines_and_trailing` / `_join_lines`) — c'est ce `\r\n\r\n` qui créait la ligne vide refusée par `validate_local_description` ; (2) résolution de repli `CAST_FALLBACK_WIDTH/HEIGHT` (défaut 1272x2772) pour `SET_PARAMETER` et `SetVideoResolutionAndBitrate` quand `/start_mirror` n'est pas arrivé (`ControlConfig.target_resolution`) ; `0x0` désactive le repli | `odmf/selftest` (repli 1272x2772 + plage 2K avant `create_offer`, variante sans repli), `media/selftest` phase 0 (offre sans plage de débit valide), `selftest_e2e` (SDP sans ligne vide finale) |
| B7 | 412 bascules `ice-connection-state` en 24 min, 21 candidats locaux dont 12 IPv6/TCP, aucune stat de trames | (1) `media/sdp.py:is_useful_ice_candidate` : seuls `UDP` + IPv4 (non loopback) `host`/`srflx` sont annoncés ; les autres sont comptés et journalisés (`CANDIDATE local filtré`) ; (2) `media/session.py` : compteurs des bascules ICE/DTLS (`ice-connection-state: N (bascule #k, états {…})`) ; (3) `odmf/signaling.py` : ligne `MEDIA STATS frames= fps= bitrate= …` à chaque consult (`t+0.05…10 s`) + toutes les 5 s, avec `ice_bascules`/`audio_frames` | `media/selftest` (6 candidats envoyés / 44 filtrés, bascules comptées), `selftest_e2e` (aucun IPv6/TCP annoncé, ligne `MEDIA STATS`) |
| B11 | `/change_welt_auto_hide` et `/change_show_front_windows` absents → 404 pour l'UI 16.0.33 (`background.js@603583`, `@604559`) | `ipc/routes.py` : 2 routes (`{weltAutoHide}`, `{showFrontWindows}`, 400 sinon) ; `odmf/signaling.py` : `change_welt_auto_hide`, `change_show_front_windows` (émet `onShowFrontWindows {showFrontWindows}`) ; champs `ControlConfig` | `ipc/selftest` (11 routes, 200/400, événement), `selftest_e2e` (appel réel + événement) |
| B13 | `/start_mirror` n'ignorait que 5 champs ; les 11 autres (`component_name`/`application_name`, `cast_mode`, `welt_auto_hide`, `show_front_windows`, `shortcut_key`, `notify_key`, `mirage_from`, `main_window_bounds`, `current_language`, `is_same_account`, `version`) étaient perdus | `start_mirror` les lit (snake_case ou camelCase) dans `ControlConfig`, fusionne `shortcut_key`, les journalise et renvoie `component_name`/`application_name`/`cast_mode`/`welt_auto_hide`/`show_front_windows`/`audio_output_source` | `ipc/selftest` (2 `/start_mirror` complets), `odmf/selftest`, `selftest_e2e` |
| F13 | Audio jamais exercé : `/change_audio_output` jamais appelé, branche OPUS jamais montée (0 `première trame audio décodée`) | `ControlConfig.wants_video_only()` : l'offre porte `m=audio` (OPUS `recvonly`, payload 111) puis `m=video` quand `audio_output_source == 0` (PC) ; vidéo seule si `1` (téléphone), `cast_mode == 3` (Extended Display) ou `CAST_VIDEO_ONLY=1` ; `media/pipeline.py` : logs de branches en noms de plugins ; `/change_audio_output` journalise les sessions actives et émet `onAudioOutputChanged` | `media/selftest` (253 trames OPUS décodées), `selftest_e2e` (faux téléphone envoie OPUS : `première trame audio décodée (OPUS -> PCM)`, branche `rtpopusdepay ! opusdec ! audioconvert ! audioresample ! autoaudiosink`, `/change_audio_output 1` → événement) |

Points à valider en réel sur le téléphone branché (non testés ici, pas d'adb) :

1. **Audio PC sur 17.x** : lancer un cast avec `audio_output_source=0` (défaut UI, store `phoneVoice=0`)
   et vérifier `branche audio` + `première trame audio décodée (OPUS -> PCM)` puis `/change_audio_output 1`.
   Risque connu : le 20/11 le téléphone avait rejeté `m=audio` dans une autre configuration ; si le
   17.x refuse l'offre avec `m=audio`, forcer le repli `CAST_VIDEO_ONLY=1` dans l'environnement de
   cast-service (l'offre redevient vidéo seule, comme le run 2026-12-18 qui marchait).
2. **B6** : vérifier que la 1re paire ODMF (avant `/start_mirror`) établit bien `SET_PARAMETER 1272x2772@60`
   (`résolution de repli`) + SDP accepté par le téléphone, et que `phone_start_mirror`/`/start_mirror`
   enchaîne ensuite sans nouvelle paire.
3. **B7** : vérifier la stabilité ICE et la lecture des lignes `MEDIA STATS` toutes les 5 s (frames/fps/bitrate)
   pour confirmer que le flux continue après la 1re trame.
4. **B11/B13** : toggles UI « show front windows » / « auto-hide » et cast d'une app (`component_name` non vide) :
   lignes `/change_show_front_windows`, `onShowFrontWindows`, `/start_mirror … component=…`.
