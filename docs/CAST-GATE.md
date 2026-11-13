# CAST-GATE — pourquoi le bouton « Screencast » du panneau ne démarre rien

Analyse du décompilé Jadx de l'APK téléphone. Toutes les références `fichier:ligne` sont
relatives à la racine :

```
RACINE = /home/user/Documents/local/oconnect-linux/docs/reverse/apk/opsynergy/sources
```

(le même arbre existe en double dans `phone_side/panta_src/sources`, version légèrement
différente : les deux copies ont été comparées quand un doute subsistait — voir §5).

Second APK utilisé pour la frontière : `docs/reverse/apk/heycast/sources`
(package `com.oplus.cast`, `resources/AndroidManifest.xml:2`).

---

## 0. Verdict

**Le bouton Screencast ne démarre jamais la capture.** Dans OPSynergy, la dernière
instruction exécutée par ce chemin est un **stub de statistiques** :

`com/oplus/linker/p054pc/cast/scene/CastSceneManager.java:1553-1556`

```java
public final void startMirror() {
    this.castSdkLogger.debug("startMirror from panel");
    com.oplus.linker.p054pc.cast.statistics.MirrorEventStatistics.INSTANCE.setMirrorSource(0);
}
```

C'est exactement la dernière ligne de logcat observée (`[CastSceneManager] startMirror
from panel`) : après elle, **aucun code** n'appelle le moteur de cast, ne demande
MediaProjection, ni n'ouvre de socket. Le seul chemin du téléphone qui atteint
`MediaProjection` + les deux sockets ODMF est **déclenché par un message databus du PC** :
`rsp_odmf_key` (§1.7). Autrement dit le téléphone attend que le PC fournisse les
paramètres de session ODMF (`port`, `odmf_auth_info`, `server_ip`, `clientId`) *en
réponse à l'appui* — pas seulement une fois à la connexion.

Le geste « Screencast » ne fait donc que : (a) publier `phone_start_mirror` vers le PC,
(b) appeler `CAST/START_MIRROR` en IPC vers le service de cast, qui ne fait rien.
**La précondition manquante est la réponse `rsp_odmf_key` du PC après l'appui**
(§3.3), avec un `port != -1` et un `odmf_auth_info` non nul
(`CastSceneManager.java:1031-1034`).

Les champs `deviceType=6`, `CastAbility=1000`, `cast_status_for_card=1`,
`o_cast_mirror_mode=0`, `is_screen_synergy=0`, `MacClientVersion=17.20.3` ne sont
**pas** des bloquants pour ce chemin (§2.9 à §2.14). Le seul champ « version » qui
garde réellement est `OSType`/`OSVersion` (build Windows ≥ 17763), pas
`MacClientVersion`.

---

## 1. Chaîne exacte : `execute(58, {startMirror:true}, …)` → sockets ODMF

### 1.1 Le code 58 est `SCENE_TYPE_PHONE_START_MIRROR`

`com/oplus/linker/synergy/bus/scene/SceneDispatchCode.java:74`

```java
public static final int SCENE_TYPE_PHONE_START_MIRROR = 58;
```

Le dispatcher diffuse à **tous** les `AbstractSceneManager` enregistrés, en aveugle
(pas de routage par type) :

`com/oplus/linker/synergy/bus/scene/SceneDispatcher.java:49-58`

```java
public final void dispatch(int type, android.os.Bundle params, java.lang.Object callback) {
    ...
    ConnectionLog.INSTANCE.m5518ii(TAG, this.managers + ", bundle execute: " + type + ", param: " + params);
    java.util.Iterator<T> it = this.managers.iterator();
    while (it.hasNext()) {
        ((AbstractSceneManager) it.next()).execute(type, params, callback);
    }
}
```

C'est la ligne de log `[SceneDispatcher] … execute: 58, params: Bundle[{startMirror=true, deviceId=…}]`.

### 1.2 Qui publie le 58 : l'API `phoneStartMirror`

`com/oplus/linker/synergy/common/storage/remotecall/RemoteApiCallImpl.java:391-398`
(`public final android.os.Bundle call(String method, android.os.Bundle extras)`)

```java
case -1898437517:
    if (method.equals("phoneStartMirror")) {
        java.lang.Boolean boolValueOf = extras != null ? java.lang.Boolean.valueOf(extras.getBoolean(com.oplus.linker.synergy.util.Config.START_MIRRIR)) : null;
        java.lang.String string4 = extras != null ? extras.getString("deviceId") : null;
        PadClientLog.INSTANCE.m5515dd(TAG, "API_GET_PHONE_START_MIRROR startMirror: " + boolValueOf + ", " + string4);
        SceneDispatcher.dispatch$default(SceneDispatcher.INSTANCE.getMInstance(), 58, (Object) extras, null, 4, null);
        this.mCountDownLatch.countDown();
    }
```

`Config.START_MIRRIR = "startMirror"` (`com/oplus/linker/synergy/util/Config.java:435`).

Le panneau passe par un content-provider inter-process :
`com/oplus/linker/mac/client/ipc/MultiProcessSupportProviderWrapper.java:8,12,17,52`

```java
private static final java.lang.String API_GET_PHONE_START_MIRROR = "phoneStartMirror";
private static final java.lang.String AUTHORITY = "com.oplus.linker.synergy.multi.process";
...
bundle2 = context.getContentResolver().call(android.net.Uri.parse("content://com.oplus.linker.synergy.multi.process"), "API_CALL", str, bundle);
```

appelé par le tap sur la carte (`cast_status_for_card = "2"`) :

`com/oplus/linker/mac/client/scene/MacSceneManager.java:3563-3588` (handleCastStatusControl)

```java
if (u21.m15729i(value, "2")) {                                     // 3566
    updateCastStatusForCard(deviceId, "2");
    checkDeviceStateAndConnect(deviceId, "cast_status_for_card", value, 1, new ru1(this, deviceId, 2));
    ...
    if (u21.m15729i(value, "4")) {
        MultiProcessSupportProviderWrapper.getInstance().phoneStartMirror(false, deviceId);
```

puis après le dialogue de conflit éventuel :
`MacSceneManager.java:4061-4080` (`startCastWithConflictCheck$lambda$6$lambda$5`)

```java
if (p2pStatus != null) {                                                    // 4061
    final int localP2pStatusToInt = PantaUtils.getLocalP2pStatusToInt(p2pStatus);
    LogicalConflictManager.INSTANCE.saveNewBusinessName(CastConflictConstant.BUSINESS_O_CAST);
    LogicalConflictDialogManager.INSTANCE.showConflictDialog(localP2pStatusToInt, str, list, new LogicalConflictDialogManager.P2pStatusCallback() {
        public void onResult(int value) {
            LogicalConflictManager.INSTANCE.saveUserAction(value);
            if (value != 0) {
                if (value == 1) { macSceneManager.updateCastStatusForCard(str, "1"); return; }
                if (value == 2) { LogicalConflictDialogManager.INSTANCE.showConflictDialog(localP2pStatusToInt, str, list, this, 5); return; }
                if (value != 4) { PcClientLog.INSTANCE.m5515dd("MacSceneManager", "ConflictCode: " + value + ", treat as cancel"); macSceneManager.updateCastStatusForCard(str, "1"); return; }
            }
            com.oplus.linker.mac.client.ipc.MultiProcessSupportProviderWrapper.getInstance().phoneStartMirror(true, str);   // 4078
        }
    }, 5);
}
```

> Garde : si `getLocalP2pStatus(...)` rend `p2pStatus == null`, le `if` de la ligne 4061
> est faux ⇒ **rien n'est appelé du tout** (ni `phoneStartMirror`, ni même le dialogue).
> C'est un silence total possible.

### 1.3 Le handler réel du 58 : `MacSceneManager`

`com/oplus/linker/mac/client/scene/MacSceneManager.java:4647-4666`
(`public void execute(int type, java.lang.Object params, java.lang.Object callback)`)

```java
pcClientLog.m5515dd(TAG, "execute3 type: " + type + ", params: " + params);
if (type == 58) {
    if (params != null ? params instanceof android.os.Bundle : true) {
        android.os.Bundle bundle = (android.os.Bundle) params;
        java.lang.Boolean boolValueOf = bundle != null ? java.lang.Boolean.valueOf(bundle.getBoolean(com.oplus.linker.synergy.util.Config.START_MIRRIR)) : null;
        string = bundle != null ? bundle.getString("deviceId") : null;
        pcClientLog.m5515dd(TAG, p000.aw0.m1114j(type, "startMirror: ", ", deviceId: ", string));
        if (p000.u21.m15729i(boolValueOf, java.lang.Boolean.TRUE)) {
            checkCastVersionTooLow(string, new p000.ou1(this, string, 5));
            return;
        }
        com.oplus.baselib.log.CommonLog.INSTANCE.m5518ii("Mac_Global", "set isPanelPcCast: false");
        p000.wb3.f17852j = false;
        com.oplus.linker.mac.client.ocast.OcastSdkWrapper.INSTANCE.getInstance().stopMirror();
        return;
    }
    return;
}
```

### 1.4 Garde de version → `execute$lambda$24`

`MacSceneManager.java:3331-3350`

```java
public static final p000.dj3 execute$lambda$24(MacSceneManager macSceneManager, String str, boolean z) {
    p000.dj3 dj3Var = p000.dj3.f6996a;
    if (z) {
        com.oplus.linker.mac.client.log.PcClientLog.INSTANCE.m5515dd(TAG, "PC version too low for cast, show upgrade toast");
        macSceneManager.sendRefreshUIBroadcast(com.oplus.linker.synergy.util.Config.CAST_FAIL);
        if (str != null) {
            macSceneManager.updateCastStatusForCard(str, "1");
        }
        return dj3Var;
    }
    java.lang.Object obj = p000.C6773xi.f18393b;
    android.content.Context context = p000.sc1.m15427s().f18394a;
    p000.u21.m15735l(context);
    com.oplus.linker.synergy.util.SettingsCastUtils.applyCastLockScreenVersionForPc(context);
    com.oplus.baselib.log.CommonLog.INSTANCE.m5518ii("Mac_Global", "set isPanelPcCast: true");
    p000.wb3.f17852j = true;
    com.oplus.linker.mac.client.ocast.OcastSdkWrapper.INSTANCE.getInstance().startMirror(str);
    return dj3Var;
}
```

`Config.CAST_FAIL = "castFail"` (`com/oplus/linker/synergy/util/Config.java:104`).

### 1.5 `startMirror` → conflit de fonctions → databus + IPC

`com/oplus/linker/mac/client/ocast/OcastSdkWrapper.java:2181-2184`

```java
public final void startMirror(java.lang.String deviceId) {
    p000.aw0.m1126v("startMirror ", deviceId, PcClientLog.INSTANCE, TAG);
    checkDeviceFunctionConflicts(deviceId, 1);
}
```

`OcastSdkWrapper.java:1364-1366` → coroutine `C39631` (`OcastSdkWrapper.java:239-323`) qui
lit la DB locale (`LocalDataSource`) puis appelle `startDeviceFunction(...)`.

`OcastSdkWrapper.java:1851-1863`

```java
public final void startDeviceFunction(java.lang.String deviceId, int type) {
    PcClientLog.INSTANCE.m5515dd(TAG, p000.t00.m15569j(type, "startDeviceFunction deviceId: ", deviceId, ", type: "));
    this.mDeviceId = deviceId;
    if (type == 1) {
        this.mHasRequestStartMirror = true;
        if (this.mIsGameCast) {
            MacSceneManager.INSTANCE.getInstance().startMirrorGameCast();
            this.mIsGameCast = false;
        } else {
            MacSceneManager.INSTANCE.getInstance().sendStartMirrorDbsForMode(deviceId);   // (a) → PC
        }
        com.oplus.linker.p054pc.cast.sdk.CastProvider.INSTANCE.getInstance().m17257startMirrord1pmJ48(); // (b) → IPC
        return;
    }
```

(a) **téléphone → PC** : `MacSceneManager.java:4412-4420`

```java
public final void sendStartMirrorDbsForMode(java.lang.String deviceId) {
    if (deviceId == null || deviceId.length() == 0) {
        PcClientLog.INSTANCE.m5515dd(TAG, "deviceId is null send normal mirror");
        sendPhoneStartMirrorDbs("0");
    }
    if (deviceId != null) {
        p000.jk3.m12465U(this.scope, null, new MacSceneManager$sendStartMirrorDbsForMode$1$1(deviceId, this, null), 3);
    }
}
```

`MacSceneManager$sendStartMirrorDbsForMode$1$1.java:66-88` : cherche le device
(`deviceState == 2 || (deviceState == 3 && coordinationType == 0)`), lit
`o_cast_mirror_mode`, puis :

```java
if (p000.u21.m15729i(value, "1")) {
    this.this$0.sendPhoneStartMirrorDbs("1");
    this.this$0.setGameCastLockScreen();
} else {
    this.this$0.sendPhoneStartMirrorDbs("0");
    this.this$0.setCastLockScreenVersion(this.$deviceId);
}
```

`MacSceneManager.java:4014-4023`

```java
public final void sendPhoneStartMirrorDbs(java.lang.String castMode) {
    com.oplus.linker.mac.client.dbs.DataBusMessage dataBusMessage = new com.oplus.linker.mac.client.dbs.DataBusMessage();
    dataBusMessage.key = "phone_start_mirror";
    com.google.gson.JsonObject jsonObject = new com.google.gson.JsonObject();
    jsonObject.addProperty("phoneStartMirror", java.lang.Boolean.TRUE);
    jsonObject.addProperty(com.oplus.linker.synergy.util.Config.DATABUS_MESSAGE_VALUE_PHONE_CAST_MODE, castMode);
    dataBusMessage.value = jsonObject.toString();
    PcClientLog.INSTANCE.m5515dd(TAG, "sendStartMirrorDbs Message: " + dataBusMessage);
    com.oplus.linker.mac.client.dbs.DataBusCoreManager.getInstance().publish(new GsonBuilder().disableHtmlEscaping().create().toJson(dataBusMessage), "Oplus_MacConnect");
}
```

- `Config.DATABUS_MESSAGE_VALUE_PHONE_CAST_MODE = "phoneCastMode"` (`Config.java:183`).
- topic `"Oplus_MacConnect"` (constante `DATABUS_TOPIC_MAC`, `ConstantsKt.java:5`).

(b) **IPC vers le service de cast** : `com/oplus/linker/p054pc/cast/sdk/CastProvider.java:230-241`

```java
public final java.lang.Object m17257startMirrord1pmJ48() {
    try {
        castSdkLogger.debug(com.oplus.linker.synergy.util.Config.START_MIRRIR);       // "[CastProvider] startMirror"
        com.oplus.linker.p054pc.cast.sdk.AppIpc.remoteRequest$default(RequestScope.CAST,
            com.oplus.linker.p054pc.cast.constants.MethodScope.START_MIRROR.getMethodName(), null, null, 12, null);
```

### 1.6 Le service de cast … et le stub

`com/oplus/linker/p054pc/cast/entry/CastCoreService.java:140-170`
(`OuterIpcInterfaces.request`, log `"request, method: " + method …`)

```java
com.oplus.linker.p054pc.cast.service.IRequestContract dispatchersWithScope = this.dispatchers.getDispatchersWithScope(string);
...
castTrackLogger.debug(sb.toString());
...
com.oplus.linker.p054pc.cast.entry.CastCoreServiceKt.castSdkLogger.debug("dispatcher dispatchRequest");
return dispatchersWithScope.dispatchRequest(method, params, args);
```

`com/oplus/linker/p054pc/cast/entry/CastDispatcher.java:23-25`

```java
if (method.equals(com.oplus.linker.p054pc.cast.constants.MethodScope.START_MIRROR.getMethodName())) {
    com.oplus.linker.p054pc.cast.scene.CastSceneManager.INSTANCE.getMInstance().startMirror();
    return;
}
```

⇒ `CastSceneManager.java:1553-1556` = **stub**. **Fin du chemin du panneau.** C'est
ici que s'arrête la trace `[CastSceneManager] startMirror from panel`.

### 1.7 Le seul chemin qui démarre réellement : `rsp_odmf_key` (databus → CastMessage #50)

`com/oplus/linker/p054pc/cast/scene/CastSceneManager.java:1654-1673`
(`execute(int, CastMessage, Object)`)

```java
if (type == 7) { getMirageScene().stopMirageCast(msg); return; }
if (type == 22) {
    getMirageScene().showMirageToast(msg.getMsgValue());
} else {
    if (type != 50) { return; }
    this.castSdkLogger.debug("cast_ability_sync messages received");
    java.lang.String msgCmd = msg.getMsgCmd();
    java.lang.String msgBody = msg.getMsgBody();
    if (msgCmd == null || msgBody == null) { return; }
    handleReceiveData(msgCmd, msgBody);
}
```

`CastSceneManager.java:1075-1141` (`handleReceiveData`, `msgCmd` = clé databus, `msgBody` = valeur)

```java
private final void handleReceiveData(java.lang.String key, java.lang.String value) {
    this.castSdkLogger.debug("handleReceiveData key = " + key + ",value = " + value);
    switch (key.hashCode()) {
        case -1447386946:
            if (key.equals(com.oplus.linker.p054pc.cast.constants.ConstantsKt.DATABUS_MESSAGE_KEY_RSP_ODMF_KEY)) {
                this.castSdkLogger.debug("startCast");
                getCastAction().prepareForNewSession();
                getCastAction().m17251activeBeforeCastActionsd1pmJ48();
                try {
                    CastSceneManager.CastParams castParams = (CastParams) new com.google.gson.Gson().fromJson(value, CastParams.class);
                    CastParamsInfo castParamsInfo = new CastParamsInfo(0,0,null,null,0,0,0,false,0,0,0,0,false,null,false,0,false,false,false,524287,null);
                    ...
                    castParamsInfo.setAudioOutputPath(resolveAudioOutputPathForStart());
                    castParamsInfo.setPrivacyProtect(castParams.getPrivacyProtect());
                    castParamsInfo.setSignalServerPort(castParams.getPort());
                    castParamsInfo.setOdmfAuthInfo(castParams.getOdmf_auth_info());
                    castParamsInfo.setClientId(castParams.getClientId());
                    CastDeviceUtils.INSTANCE.getInstance().updateServerIp(castParams.getServer_ip());
                    castParamsInfo.setConnectionType(...);
                    this.castSdkLogger.debug("startCast,castParamsInfo: , audioOutputPath = " + ...  + ", signalServerPort = " + ... + ", odmf_auth_info = " + ... + ", server_ip = " + castParams.getServer_ip() + ", notify_key = " + castParams.getNotifyKey() + ", connectionType = " + ... + ", component_name = " + castParams.getComponent_name());
                    if (handleOdmfKeyReceived(castParamsInfo)) {
                        if (android.text.TextUtils.isEmpty(castParams.getComponent_name())) {
                            ...
                            castParamsInfo.setRtspPort(7236);
                            castParamsInfo.setNoNeedRemoveTask(false);
                            com.oplus.linker.p054pc.cast.inputservice.InputServiceUtil.setPort(castParamsInfo.getRtspPort(), castParamsInfo.getClientId());
                            getCastScene().startCast(castParamsInfo);          // ← 1109
                        } else {
                            ...                                                // app-cast (Mirage)
                            castParamsInfo.setRtspPort(com.oplus.linker.p054pc.cast.util.Config.CAST_PORT_MIRAGE);
                            getMirageScene().startMirageCast(castParamsInfo, castParams);
                        }
```

`ConstantsKt.java:49` : `DATABUS_MESSAGE_KEY_RSP_ODMF_KEY = "rsp_odmf_key"` ;
`ConstantsKt.java:11` : `CAST_ABILITY_SYNC = "cast_ability_sync"` (type 50).

### 1.8 `startCast` (process service) et ses gardes

`com/oplus/linker/p054pc/cast/scene/CastSceneImpl.java:1204-1240`

```java
public void startCast(CastParamsInfo msg) {
    ICastApi castInstance = CastFactory.INSTANCE.getInstance().getCastInstance(1);
    CastStatus castState = castInstance.getCastState(7236);
    this.castSdkLogger.debug("startCast cast state: " + castState);
    if (castState.getEngineType() == CastEngineType.CAST_OPLUS && castState.getType() == CastType.MIRROR) {
        if (castState.getState() == CastState.Cast_PROGRESS_CONNECTING) {
            castInstance.stopMirror(7236);
        } else if (castState.getState() == CastState.Cast_PROGRESS_CONNECTED) {
            this.castSdkLogger.debug("existed cast,not excute duplicate");      // 1213
            return;                                                            // 1214
        }
    }
    CastDeviceUtils companion = CastDeviceUtils.INSTANCE;
    CastInfo castInfoFetchDeviceInfo = companion.getInstance().fetchDeviceInfo();
    if (castInfoFetchDeviceInfo.getDeviceType() == null) {
        this.castSdkLogger.debug("startCast deviceType is null");              // 1220
        return;                                                                // 1221
    }
    ...
    ArrayList arrayList = new ArrayList();
    arrayList.add("android.permission.RECORD_AUDIO");
    castInstance.checkHeyCastPermission(arrayList, new p000.C5744cv(castInfo, this, msg, castInstance, arrayList, 1));
}
```

`CastSceneImpl.java:974-987` (callback de permission, `C5744cv` which=1)

```java
public static final p000.dj3 startCast$lambda$1(CastInfo castInfo, CastSceneImpl castSceneImpl, CastParamsInfo castParamsInfo, ICastApi iCastApi, ArrayList arrayList, Boolean bool) {
    if (p000.u21.m15729i(bool, java.lang.Boolean.TRUE)) {
        if (castInfo.getDeviceType() == MajorDeviceType.SYNERGY_PC) {
            castSceneImpl.castSdkLogger.debug("setParameters");
            castSceneImpl.startMirrorWithLockCheck(castInfo, castParamsInfo, castSceneImpl.new StartMirrorCallBack());
            MirrorEventStatistics.INSTANCE.startMirrorCastEvent(0);
        } else {
            castSceneImpl.castSdkLogger.debug("startCast: cast device is: PAD");   // rien d'autre
        }
        iCastApi.setMirageWindowCallBack(castSceneImpl.new MirageWindowCallBack());
    } else {
        iCastApi.openHeyCastPermission(arrayList);   // activité de permission
    }
```

`CastSceneImpl.java:990-999`

```java
private final void startMirrorWithLockCheck(CastInfo castInfo, CastParamsInfo castParams, StartMirrorCallBack callback) {
    ICastApi castInstance = CastFactory.INSTANCE.getInstance().getCastInstance(1);
    if (!this.mScreenLockMonitor.shouldWaitForUnlock(new p000.C0366bv(this, 0))) {
        castInstance.startMirror(castInfo, castParams, callback);     // 993 → moteur
        return;
    }
    this.castSdkLogger.debug("Waiting for unlock before startMirror");
    this.mPendingStartMirrorCall = new PendingStartMirrorCall(castInfo, castParams, callback);
    sendScreenlockState(true, castInfo.getDisplayId(), castParams.getClientId());
}
```

Le moteur (`ICastApi.startMirror`) est implémenté dans `com.oplus.cast`
(`docs/reverse/apk/heycast/sources/com/oplus/cast/engine/impl/odmf/**`) — **obfusqué** :
`AppCastMirageBindGate.java`, `audio/`, `display/`, `C2215a.java`, aucun nom lisible.
C'est là que sont créés le `MediaProjection` et les deux sockets ODMF ; non déductible
du Java décompilé (§5).

### 1.9 L'autre implémentation, côté app principale (SYNERGY_PC, `com.oplus.linker.synergy.wisecast`)

Celle-ci est pilotée par `startCast()` (bouton du même panneau, autre branche) et
construit un `CastDevice` depuis le `SynergyDevice` distant :
`com/oplus/linker/synergy/wisecast/CastSceneImpl.java:1254-1294`

```java
public void startCast() {
    PCSynergyConnection pCSynergyConnection = PCSynergyConnection.getInstance();
    SynergyDevice remoteDevice = pCSynergyConnection != null ? pCSynergyConnection.getRemoteDevice() : null;
    android.os.Bundle bundleBuildStartMirrorExtends = buildStartMirrorExtends();            // 1257
    if ((remoteDevice != null ? remoteDevice.getDeviceType() : null) == null) {
        PadClientLog.INSTANCE.m5515dd(TAG, "startCast deviceType is null");                  // 1259
        return;                                                                             // 1260
    }
    CastDevice castDevice = new CastDevice();
    castDevice.setDeviceName(remoteDevice.getDeviceName());
    castDevice.setDeviceIp(SynergyLocalInfo.getLocalP2PIp());
    castDevice.setDeviceType(remoteDevice.getDeviceType());
    castDevice.setUid(remoteDevice.getDevIdInString());
    ...
    arrayList.add("android.permission.RECORD_AUDIO");
    HeycastSdkWrapper.INSTANCE.getInstance().checkHeyCastPermission(arrayList, new p000.C5744cv(remoteDevice, this, castDevice, bundleBuildStartMirrorExtends, arrayList, 0));   // 1273
```

`CastSceneImpl.java:1052-1077` (`startCast$lambda$6`) : si `bool != TRUE` →
`"heyCast permission not allowed"` + `abortPadRelaySwitch()` + `openHeyCastPermission(arrayList)` + `sendCastClose()` ;
sinon, pour un PC (non-`SYNERGY_PAD`) :
`HeycastSdkWrapper.INSTANCE.getInstance().startMirror(castDevice, bundle, new StartMirrorCallBack(castSceneImpl))` (1068).

Puis `com/oplus/linker/synergy/wisecast/CastSceneImpl.java:1098-1126` :

```java
private final void startMirrorWithAudioPolicy(CastDevice castDevice, Bundle bundle, StartMirrorCallBack callback) {
    if (u21.m15729i(castDevice.getDeviceType(), "SYNERGY_PAD")) {
        this.mPadAudioOutputPolicyController.prepareForStart(castDevice, bundle);
    }
    HeycastSdkWrapper.INSTANCE.getInstance().startMirror(castDevice, bundle, callback);
}

public final void startMirrorWithLockCheck(CastDevice castDevice, Bundle bundle, StartMirrorCallBack callback) {
    if (RegionConfig.IS_INTERNAL) { startMirrorWithAudioPolicy(castDevice, bundle, callback); return; }
    java.lang.String mDeviceId = GlobalStatusValue.INSTANCE.getMDeviceId();
    if (mDeviceId.length() > 0) {
        long jLongValue = ((Number) jk3.m12486h0(EmptyCoroutineContext.f11127a, new CastSceneImpl$startMirrorWithLockCheck$padVersion$1(mDeviceId, null))).longValue();
        if (jLongValue >= 0 && jLongValue < 16050000) {
            PadClientLog.INSTANCE.m5515dd(TAG, "padVersion (" + jLongValue + ") < 16050000, startMirror directly without lock check");
            startMirrorWithAudioPolicy(castDevice, bundle, callback);
            return;
        }
    }
    if (!this.mScreenLockMonitor.shouldWaitForUnlock(new p000.C5780dv(this, 0))) {
        startMirrorWithAudioPolicy(castDevice, bundle, callback);
    } else {
        PadClientLog.INSTANCE.m5515dd(TAG, "Waiting for unlock before startMirror");
        this.mPendingStartMirrorCall = new PendingStartMirrorCall(castDevice, bundle, callback);
    }
}
```

Note : `padVersion` ici est la version **du pad/téléphone** (`GlobalStatusValue.getMDeviceId()`),
pas celle du PC.

---

## 2. Chaque condition de sortie anticipée sur le chemin

Valeurs attendues vs ce qu'on observe côté PC.

### 2.1 `params.startMirror` doit être `true` — `MacSceneManager.java:4656-4658`

```java
java.lang.Boolean boolValueOf = bundle != null ? bundle.getBoolean(Config.START_MIRRIR) : null;   // "startMirror"
...
if (p000.u21.m15729i(boolValueOf, java.lang.Boolean.TRUE)) { checkCastVersionTooLow(...); return; }
```
Sinon (`false`) : ce n'est pas un start mais un **stop** (`OcastSdkWrapper.stopMirror()`, 4663-4664).
Attendu : `startMirror=true` dans le Bundle. Observé : ✔ (`{startMirror=true, deviceId=…}`).

### 2.2 `deviceId` non vide — `MacSceneManager.java:2905-2912`

```java
private final void checkCastVersionTooLow(java.lang.String deviceId, p000.q11 callback) {
    if (deviceId != null && deviceId.length() != 0) {
        jk3.m12465U(this.scope, null, new MacSceneManager.C39811(deviceId, callback, this, null), 3);
    } else {
        PcClientLog.INSTANCE.m5515dd(TAG, "checkCastVersionTooLow: deviceId is null, skip check");
        callback.invoke(java.lang.Boolean.FALSE);   // « pas trop vieux » ⇒ on continue
    }
}
```
Attendu : `deviceId` = l'id du device PC dans la DB synovrgie. Observé : ✔ présent dans le Bundle.

### 2.3 Le device doit exister en base avec `deviceState == 2` — `MacSceneManager.java:221-253`

```java
java.util.ArrayList arrayListM14039i = p000.m00.m14039i(this.$deviceId);
obj = companion.getSynergyDeviceInfoWithPropertyWithIds(arrayListM14039i, this);
...
do { ... } while (((SynergyDeviceInfo) next).getDeviceState() != 2);
SynergyDeviceInfo synergyDeviceInfo = (SynergyDeviceInfo) next;
if (synergyDeviceInfo == null) {
    PcClientLog.INSTANCE.m5515dd(TAG, "checkCastVersionTooLow: device not found or not connected");   // 250
    this.$callback.invoke(java.lang.Boolean.FALSE);                                                   // 251
    return;
}
```
Attendu : `deviceState == 2` (CONNECTÉ) dans `SynergyDeviceInfo`. Si absent/≠2 : le check
est **sauté** (pas bloquant ici), mais le même critère est **bloquant** en §2.4 bis.

### 2.4 Version OS trop basse ⇒ `castFail`, aucun démarrage — `MacSceneManager.java:287-336`

```java
pcClientLog.m5515dd(TAG, AbstractC6446p0.m14888p("checkCastVersionTooLow: osType=", value, ", osVersion=", str));   // 288
if (value.length() == 0) {
    ... "checkCastVersionTooLow: osType is empty, skip check (old client)"       // 290
    this.$callback.invoke(java.lang.Boolean.FALSE);                              // 291
    return;
}
java.util.List listM12377G0 = p000.j83.m12377G0(str, new String[]{"."});          // 294
if (value.equalsIgnoreCase("macos")) {
    ... z = numM15064Z.intValue() < 11;                                          // 303  (MACOS_MIN_SUPPORTED_VERSION = 11, l.27)
    ...
}
if (!value.equalsIgnoreCase("windows")) { ... skip ... }                         // 314-317
java.lang.String str3 = (java.lang.String) p000.l00.m13710K0(2, listM12377G0);    // 319 → 3e composant
java.lang.Integer numM15064Z2 = str3 != null ? p000.q83.m15064Z(str3) : null;
if (numM15064Z2 == null) {
    ... "failed to parse Windows build number from '" + str + "', skip check"    // 322
    this.$callback.invoke(java.lang.Boolean.FALSE);                              // 323
    return;
}
z = numM15064Z2.intValue() < MacSceneManager.WINDOWS_MIN_BUILD_NUMBER_FOR_CAST;   // 326
```

- propriétés lues : `Constans.OS_TYPE = "OSType"` (`Constans.java:53`), `Constans.OS_VERSION = "OSVersion"` (`Constans.java:54`) ;
- seuil : `WINDOWS_MIN_BUILD_NUMBER_FOR_CAST = 17763` (`MacSceneManager.java:53`) ;
- **`MacClientVersion` n'intervient pas ici** (il est seulement recopié en propriété, voir §2.13).

Attendu : `OSType=windows` **et** `OSVersion` dont le 3e champ ≥ `17763`
(ex. `10.0.19045`). Observé : `OSType=windows` ✔ ; `OSVersion` **non fourni dans le
contexte** ⇒ si absent, le check est *sauté* (ligne 322-323) donc non bloquant ; si
présent et < 17763, **bloquant** (§1.4 : `castFail` + `cast_status_for_card=1`, zéro socket).

### 2.4 bis `sendStartMirrorDbsForMode` : rien n'est publié si le device n'est pas connecté

`com/oplus/linker/mac/client/scene/MacSceneManager$sendStartMirrorDbsForMode$1$1.java:63-71`

```java
while (true) {
    value = null;
    if (!it.hasNext()) { next = null; break; }
    next = it.next();
    SynergyDeviceInfo synergyDeviceInfo = (SynergyDeviceInfo) next;
    if (synergyDeviceInfo.getDeviceState() == 2 || (synergyDeviceInfo.getDeviceState() == 3 && synergyDeviceInfo.getCoordinationType() == 0)) {
        break;
    }
}
SynergyDeviceInfo synergyDeviceInfo2 = (SynergyDeviceInfo) next;
if (synergyDeviceInfo2 != null) { ... sendPhoneStartMirrorDbs(...) ... }
```

Attendu : `deviceState ∈ {2}` (ou `3` avec `coordinationType == 0`). Sinon **le
`phone_start_mirror` n'est même pas émis** ⇒ le PC ne voit rien.

### 2.5 Conflit de fonction (le tap peut ne rien faire) — `MacSceneManager.java:4061`

```java
if (p2pStatus != null) { ... showConflictDialog(...) ... }   // sinon : silence total
```
et `OcastSdkWrapper.java:295-323` : si une autre coordination est active,
`stopDeviceCurrentFunction(...)` **puis** `startDeviceFunction(...)` (ligne 306 puis 318) ;
branche « rien à arrêter » ligne 322-323.

### 2.6 Verrou d'écran (deux implémentations)

- service de cast : `CastSceneImpl.java:992-998` — `ScreenLockMonitor.shouldWaitForUnlock` ⇒
  `"Waiting for unlock before startMirror"` + `sendScreenlockState(true, …)` : le start est
  **suspendu** (`mPendingStartMirrorCall`) jusqu'au déverrouillage (§1.8).
- app principale : `wisecast/CastSceneImpl.java:1106-1126` — même logique, avec
  court-circuit si `padVersion < 16050000` (version du **téléphone**).

Attendu : téléphone déverrouillé. Observé : à vérifier côté device (non visible côté PC).

### 2.7 Permission d'enregistrement audio — `CastSceneImpl.java:1237-1239` + `974-987`

```java
arrayList.add("android.permission.RECORD_AUDIO");
castInstance.checkHeyCastPermission(arrayList, new p000.C5744cv(castInfo, this, msg, castInstance, arrayList, 1));
```
Si refusée : `iCastApi.openHeyCastPermission(arrayList)` (985) — **aucune** socket.
Idem côté app principale : `wisecast/CastSceneImpl.java:1071-1076` →
`"heyCast permission not allowed"` + `openHeyCastPermission(...)` + `sendCastClose()`.

### 2.8 `handleOdmfKeyReceived` — LE garde-fou du `rsp_odmf_key`

`CastSceneManager.java:1025-1037`

```java
private final boolean handleOdmfKeyReceived(CastParamsInfo msg) {
    int signalServerPort = msg.getSignalServerPort();
    CastDeviceUtils.INSTANCE.getInstance().updateSignalServerPort(Integer.valueOf(signalServerPort));
    java.lang.String odmfAuthInfo = msg.getOdmfAuthInfo();
    CastDeviceUtils.INSTANCE.getInstance().updateOdmfAuthInfo(odmfAuthInfo);
    if (signalServerPort == -1 || odmfAuthInfo == null) {
        TrackLogger.DefaultImpls.warning$default(this.castSdkLogger, "handleOdmfKeyReceived: failed", null, 2, null);   // 1032
        return false;
    }
    this.castSdkLogger.debug("handleOdmfKeyReceived: signalServerPort = " + signalServerPort + "odmfAuthInfo = " + odmfAuthInfo);
    return true;
}
```

Attendu : `port != -1` **et** `odmf_auth_info != null`. Observé : si le `rsp_odmf_key`
a été envoyé **avant** l'appui et consommé à ce moment-là, il n'est plus là pour l'appui.
**C'est le point le plus probable de blocage** : le PC doit (re)émettre le
`rsp_odmf_key` après réception du `phone_start_mirror`.

Référence du JSON attendu (Gson `@SerializedName`) — `CastSceneManager.java:30-56`

```java
public static final /* data */ class CastParams {
    @com.google.gson.annotations.SerializedName(com.heytap.accessory.constant.DiscoveryServiceConstants.EXTRA_CLIENT_ID)
    private int clientId;
    @com.google.gson.annotations.SerializedName(com.oplus.linker.p054pc.cast.thirdapi.constants.HeyCastConstantKt.PARAM_COMPONENT_NAME)
    private java.lang.String component_name;
    @com.google.gson.annotations.SerializedName("notifyKey")
    private java.lang.String notifyKey;
    @com.google.gson.annotations.SerializedName(com.oplus.linker.p054pc.cast.thirdapi.constants.HeyCastConstantKt.PARAM_ODMF_AUTH_INFO)
    private java.lang.String odmf_auth_info;
    @com.google.gson.annotations.SerializedName("port")
    private int port;
    @com.google.gson.annotations.SerializedName("privacyProtect")
    private boolean privacyProtect;
    @com.google.gson.annotations.SerializedName("server_ip")
    private java.lang.String server_ip;
```

### 2.9 `deviceType` (6 / 10) — `deviceType2Int` et les deux filtres

`com/oplus/linker/synergy/wisecast/CastSceneImpl.java:753-758`

```java
public final int deviceType2Int(java.lang.String deviceType) {
    if (p000.u21.m15729i(deviceType, "SYNERGY_PC")) { return 6; }
    return p000.u21.m15729i(deviceType, "SYNERGY_PAD") ? 10 : 0;
}
```

`wisecast/CastSceneImpl.java:678-690` (checkCastDevice)

```java
if (android.text.TextUtils.equals(android.app.Application.getProcessName(), HeySynergyApplicationLike.PROCESS_NAME)) {
    ... "onCastStarted app process not handle" ; return false;
}
...
if (castDevice != null && deviceType2Int(castDevice.getDeviceType()) != 0) { return true; }
padClientLog.m5516ee(TAG, "onCastStarted: device is null");
return false;
```

et le filtre du service de cast — `com/oplus/linker/p054pc/cast/util/CastDeviceUtils.java:84-99`

```java
java.util.List<DisplayDevice> list = getConnectionService().getDisplayDeviceList().get();
...
if (displayDevice.getDeviceType() == DeviceType.IMAC || displayDevice.getDeviceType() == DeviceType.MACBOOK || displayDevice.getDeviceType() == DeviceType.PC) {
    arrayList.add(obj);
}
...
if (((DisplayDevice) obj2).getDeviceState() == DeviceState.CONNECTED) { arrayList2.add(obj2); }
DisplayDevice displayDevice2 = (DisplayDevice) arrayList2.get(0);
```

Attendu : `deviceType = 6` (majeur « PC ») et device `CONNECTED` dans la liste
pantaconnect. Observé : `deviceType=6` ✔ (au sens propriété/synergy) — **mais** voir §2.10.

### 2.10 ⚠ `startCast` du service : `deviceType` de `CastInfo` toujours nul (constat de décompilation)

`CastDeviceUtils.fetchDeviceInfo()` (`CastDeviceUtils.java:80-121`) crée un `CastInfo`
par défaut puis renseigne `deviceName`, `deviceIp`, `remoteDeviceId`, `deviceSubType`,
`connectedTypes`, `vLinkType`, `currentLinkLocalIp` — **il n'appelle jamais
`setDeviceType(...)`** (lignes 100-110). Le champ `deviceType` de `CastInfo`
(`com/oplus/linker/p054pc/cast/model/CastInfo.java:15` `private MajorDeviceType deviceType;`,
getter `:153` retourne le champ tel quel) reste donc `null` : le garde
`CastSceneImpl.java:1218-1221`

```java
if (castInfoFetchDeviceInfo.getDeviceType() == null) {
    this.castSdkLogger.debug("startCast deviceType is null");
    return;
}
```

est alors **toujours vrai**. La version `panta_src`
(`phone_side/panta_src/sources/com/oplus/linker/pc/cast/util/CastDeviceUtils.java:100-137`)
est identique : même absence de `setDeviceType`. Conclusion honnête : soit Jadx a perdu
une affectation, soit ce chemin est mort dans ce build (§5). **Conséquence pratique :
si `rsp_odmf_key` est bien délivré et que le log `startCast` apparaît suivi de
`startCast deviceType is null`, le blocage est ici**, et le seul levier côté PC est que
le device soit un `DisplayDevice` de type `PC`/`MACBOOK`/`IMAC` **connecté** dans
pantaconnect — ce qui est déjà le cas — donc rien de plus à annoncer.

### 2.11 `cast_status_for_card` — valeurs et conflit

Ajout/rafraîchissement de la propriété, conditionné à `CastAbility == "1000"` :
`MacSceneManager.java:2825-2846`

```java
if (p000.u21.m15729i(castAbility, "1000")) {          // 2834
    if (!shouldUpdatePropertyStatus(value)) {
        ... "addCastStatusProperty: skip cast_status_for_card, currentStatus=" + value
    } else {
        devicePropertyList.add(new DeviceProperty("cast_status_for_card", "1"));   // 2839
        ... "addCastStatusProperty: set cast_status_for_card to STATUS_OFF"
    }
}
```

`shouldUpdatePropertyStatus` (`MacSceneManager.java:4028-4030`) :

```java
private final boolean shouldUpdatePropertyStatus(java.lang.String currentStatus) {
    return (u21.m15729i(currentStatus, "1") || u21.m15729i(currentStatus, "2") || u21.m15729i(currentStatus, "4")) ? false : true;
}
```

Conflit — `MacSceneManager.java:2953-2971`

```java
public final boolean checkSynergyConflict(java.lang.String targetPropertyId, int currentCoordinationType) {
    ...
    if (targetPropertyId.equals("cast_status_for_card")) {
        return currentCoordinationType == 4 || currentCoordinationType == 2 || currentCoordinationType == 3;   // 2968
    }
    return false;
}
```

Attendu : `cast_status_for_card` ∈ {`"0"`, `"1"`, `"2"`, `"3"`, `"4"`} — constantes exactes
(`Constans.java:76-80`) :

```java
public static final java.lang.String STATUS_OFF = "1";          // 76
public static final java.lang.String STATUS_ON = "3";           // 77
public static final java.lang.String STATUS_STARTING = "2";     // 78
public static final java.lang.String STATUS_STOPPING = "4";     // 79
public static final java.lang.String STATUS_UNAVAILABLE = "0";  // 80
```

(`handlePadCastSuccess` écrit `"3"` après succès, `wisecast/CastSceneImpl.java:850` ;
`handleCastStatusControl` écrit `"2"` au démarrage (`MacSceneManager.java:3567`) et `"1"`
sur échec/annulation de version (`:3338`, `:3590`) ou de conflit (`:4065`, `:4074`).)
`coordinationType` doit **ne pas** être 2/3/4 pour un cast (`1` = le cast lui-même, `0` = idle).
Observé : `cast_status_for_card=1` ✔ correct.

### 2.12 `CastAbility` / `ScreenShareAbility`

- `CastAbility == "1000"` : **obligatoire** pour que la carte cast existe (§2.11, l.2834).
  Observé : `CastAbility=1000` ✔.
- `ScreenShareAbility` : ne concerne que les cartes écran (expand / mirror-screen / clavier-souris) :
  `MacSceneManager.java:2849-2903` (`addScreenSynergyStatusProperties`), valeurs
  `"1000"` (tout), `"2000"` (`SCREEN_SHARE_ABILITY_KM_ONLY`), `"3000"` (`SCREEN_SHARE_ABILITY_EXPAND_ONLY`)
  (`Config.java:408-410`). Non requis pour le cast.

### 2.13 `MacClientVersion` — informatif, non bloquant

Il est seulement recopié depuis `PCVersion` de l'ability-sync :
`MacSceneManager.java:1224-1226` (`C39892`)

```java
arrayList2.add(new DeviceProperty("MacClientVersion", str));
arrayList2.add(new DeviceProperty(Constans.CAST_ABILITY, str2));
arrayList2.add(new DeviceProperty(Constans.GAME_CAST_ABILITY, str3));
arrayList2.add(new DeviceProperty("Synergy_CastUnlock_Version", str4));
arrayList2.add(new DeviceProperty(Constans.SCREEN_SHARE_ABILITY, str5));
arrayList2.add(new DeviceProperty(Constans.SCREEN_SHARE_ARRANGE, str6));
arrayList2.add(new DeviceProperty(Constans.OS_TYPE, str7));
arrayList2.add(new DeviceProperty(Constans.OS_VERSION, str8));
```

Aucun test `<`/`>` sur cette valeur dans le décompilé. `17.20.3` ✔ sans effet.

### 2.14 `is_screen_synergy`, `is_main_mirror`, `is_app_mirror`, `o_cast_mirror_mode`

Ce sont des **sorties** (le téléphone les écrit), pas des entrées de gate :

- `is_screen_synergy` : remis à `"0"` par le téléphone
  (`LocalDataSource.java:289`, `OcastSdkWrapper.java:721,749`, `:1345` où il vaut `"1"` **sii** `deviceState == 3`) ;
  utilisé seulement par les cartes écran (`handleScreenExpandStatusControl`, `handleShareKmStatusControl`,
  scènes 96/97/98 — `MacSceneManager.java:4671-4712`). Observé `0` ✔ neutre pour le cast.
- `o_cast_mirror_mode` : lu **uniquement** pour choisir le mode publié au PC
  — `MacSceneManager$sendStartMirrorDbsForMode$1$1.java:73-88` :
  `"1"` ⇒ `phone_start_mirror{phoneCastMode:"1"}` + `setGameCastLockScreen()` ;
  sinon (`0` observé) ⇒ `phoneCastMode:"0"` + `setCastLockScreenVersion(deviceId)`.
  Écrit par le téléphone : `OcastSdkWrapper.java:1240`
  (`is_main_mirror` = `i == 3 ? "1" : "0"` + `o_cast_mirror_mode = i2`), `:1058`, `:1113`.
  **Non bloquant** pour le cast (choisit juste game-cast vs normal).
- `is_main_mirror` : `"1"` quand le mode vaut 3 (`OcastSdkWrapper.java:1240`) — idem, pas un gate.
- `is_app_mirror` : décide de l'état des cartes d'app (`MacSceneManager.java:1998,2012`,
  `OcastSdkWrapper.java:882-909,1240`) — pas un gate du cast écran.

### 2.15 `coordinationType`

`SynergyDeviceInfo.coordinationType` (`com/oplus/synergy/devicekit/bean/SynergyDeviceInfo.java:7,72`) :
cf. §2.11 (`checkSynergyConflict`), et `MacSceneManager$sendStartMirrorDbsForMode$1$1.java:67`
(`deviceState == 3 && coordinationType == 0` accepté). Attendu pour un cast : `0` (inactif) ou `1`.

### 2.16 `rtspPort`

Deux valeurs seulement, imposées par le téléphone (pas par le PC) :
`7236` pour le miroir écran (`CastSceneManager.java:1106`) et
`com.oplus.linker.p054pc.cast.util.Config.CAST_PORT_MIRAGE` pour l'app-cast (1122).
`CastSceneManager.stopMirror` ne traite que `7236` (`p054pc/cast/scene/CastSceneManager.java:1579`).
⇒ côté PC, c'est bien **7236** pour le miroir.

### 2.17 Verrou/état « cast déjà en cours »

`CastSceneImpl.java:1209-1215` : si l'état est `Cast_PROGRESS_CONNECTING` ⇒ `stopMirror(7236)` ;
si `Cast_PROGRESS_CONNECTED` ⇒ `"existed cast,not excute duplicate"` + `return` (aucun nouveau start).
⇒ si le PC laisse croire à une session déjà connectée (`cast_status_for_card=3`), aucun démarrage.

---

## 3. Ce que le PC doit ANNONCER

### 3.1 Ability-sync (message synergy `TYPE_INFO`, scène 66 = `SCENE_TYPE_PC_ABILITY`)

`SceneDispatchCode.java:69` : `SCENE_TYPE_PC_ABILITY = 66` ;
route : `MacSceneManager.java:4614-4620` (`case 66: … dealwithPcAbility(params)`).

Clés **exigées** (JSON `getString`, donc une clé absente ⇒ `JSONException` ⇒ tout l'ability-sync est jeté) —
`MacSceneManager.java:3212-3228` :

```java
org.json.JSONObject jSONObject = new org.json.JSONObject(params);
java.lang.String string  = jSONObject.getString(com.oplus.linker.mac.client.constants.Constans.PC_VERSION);              // "PCVersion"
java.lang.String string2 = jSONObject.getString(com.oplus.linker.mac.client.constants.Constans.CAST_ABILITY);            // "CastAbility"
java.lang.String string3 = jSONObject.getString(com.oplus.linker.mac.client.constants.Constans.GAME_CAST_ABILITY);      // "GameCastAbility"
java.lang.String string4 = jSONObject.getString("Synergy_CastUnlock_Version");
java.lang.String string5 = jSONObject.getString(com.oplus.linker.synergy.util.Config.CLIPBOARD_VERSION);
java.lang.String string6 = jSONObject.getString("Notice_ClipBoard");
java.lang.String string7 = jSONObject.getString("Notice_CrossDevice");
java.lang.String string8 = jSONObject.getString("Notice_MaterialFlow");
java.lang.String string9 = jSONObject.getString(Constans.OCLIENT_CASTUNLOCK_MODE);                                      // "Synergy_CastUnlock_Mode"
java.lang.String strOptString  = jSONObject.optString(Constans.SCREEN_SHARE_ABILITY, "0");                              // "ScreenShareAbility"
java.lang.String strOptString2 = jSONObject.optString(Constans.SCREEN_SHARE_ARRANGE, "0");                              // "ScreenShareArrange"
java.lang.String strOptString3 = jSONObject.optString(Constans.OS_TYPE, "");                                            // "OSType"
java.lang.String strOptString4 = jSONObject.optString(Constans.OS_VERSION, "");                                         // "OSVersion"
```

Valeurs à envoyer :

| clé | valeur | référence |
|---|---|---|
| `PCVersion` | chaîne libre (ex. `17.20.3`) → devient `MacClientVersion` | 3213 / 1224 |
| `CastAbility` | **`"1000"`** (obligatoire, sinon pas de carte cast) | 3214 / 2834 |
| `GameCastAbility` | `"0"` (ou `"1000"` si game cast supporté) | 3215 ; `getOpSwitchStateJsonObject` 3542-3546 |
| `Synergy_CastUnlock_Version` | chaîne (version unlock) | 3216 |
| `clipboardVersion` (`Config.CLIPBOARD_VERSION`) | valeur existante du port | 3217 |
| `Notice_ClipBoard`, `Notice_CrossDevice`, `Notice_MaterialFlow` | `"0"`/`"1"` | 3220-3222 |
| `Synergy_CastUnlock_Mode` | mode unlock (`dealwithOclientUnlockMode`) | 3224, 3238 |
| `ScreenShareAbility` | `"0"`, `"1000"`, `"2000"`, `"3000"` | 3225 |
| `ScreenShareArrange` | `"0"` si non utilisé | 3226 |
| `OSType` | **`"windows"`** (ou `"macos"`) | 3227 / 295 / 314 |
| `OSVersion` | `"10.0.<build>"` avec **build ≥ 17763** | 3228 / 326 |

Côté téléphone, le même JSON est produit avec les clés ci-dessus pour son propre compte :
`MacSceneManager.java:3537-3554` (`getOpSwitchStateJsonObject`) :

```java
jsonObject.addProperty(Constans.CAST_ABILITY, "1000");
jsonObject.addProperty(Constans.GAME_CAST_ABILITY, zM11013y ? "1000" : "0");
jsonObject.addProperty(Constans.CROSS_NOTIFY_ABILITY, "1000");
jsonObject.addProperty(Constans.RESOLUTION, ScreenUtils.getScreenResolution(context));
jsonObject.addProperty(Constans.BIG_RESOLUTION, ScreenUtils.getMaxScreenResolution(context));
jsonObject.addProperty(Constans.SCREEN_SHARE_ABILITY, str);
jsonObject.addProperty("source", "phone");
jsonObject.addProperty(Config.PHONE_MODEL, Util.getPhoneModel());
```

Rappel : le téléphone redemande l'ability-sync (`startPcAbilitySync`,
`MacSceneManager.java:4098-4109`, `PC_ABILITY_SYNC_INTERVAL = 1500` ms,
`PC_ABILITY_SYNC_MAX_ATTEMPTS = 5`, l.39-40) — le PC doit répondre à **chaque** demande.

### 3.2 Propriétés de device (base `SynergyDeviceInfo`, visibles dans la carte)

| propriété | valeur attendue | preuve |
|---|---|---|
| `cast_status_for_card` | `"1"` (idle) au repos, `"3"` quand le cast tourne | 2839, 919, `wisecast/CastSceneImpl.java:850` |
| `MacClientVersion` | `PCVersion` | 1224 |
| `CastAbility` | `"1000"` | 1225 |
| `GameCastAbility` | `"0"`/`"1000"` | 1226 |
| `Synergy_CastUnlock_Version` | chaîne | 1227 |
| `ScreenShareAbility` | `"0"` si non supporté | 1228 |
| `ScreenShareArrange` | `"0"` | 1229 |
| `OSType` | `"windows"` | 1230 |
| `OSVersion` | `10.0.<build ≥ 17763>` | 1231 |
| `o_cast_mirror_mode` | `"0"` (miroir normal) / `"1"` (game cast) | `sendStartMirrorDbsForMode$1$1.java:73` |
| `is_screen_synergy` | `"0"` | 289 / 721,749 |
| `coordinationType` (champ du device) | `0` au repos | 2968 |

### 3.3 La réponse `rsp_odmf_key` (LE message manquant)

Sur le canal databus, message traité comme `CastMessage` **type 50**
(`cast_ability_sync`, `ConstantsKt.java:11`) avec :

- `msgCmd` = **`"rsp_odmf_key"`** (`ConstantsKt.java:49`) → clé du `switch` `CastSceneManager.java:1080`
- `msgBody` = JSON `CastParams` (Gson, `CastSceneManager.java:31-56`) :

```json
{
  "port": 7236,
  "odmf_auth_info": "<clé ODMF échangée>",
  "clientId": <int>,
  "server_ip": "192.168.42.75",
  "privacyProtect": false,
  "component_name": "",
  "notifyKey": null
}
```

Exigences de contenu (contrôlées) :
- `port != -1` **et** `odmf_auth_info != null` → sinon `"handleOdmfKeyReceived: failed"` + `return false` (`CastSceneManager.java:1031-1034`) ;
- `component_name` vide ⇒ miroir écran, port forcé à `7236` (1106) ;
- `server_ip` ⇒ `CastDeviceUtils.updateServerIp(...)` (1096), utilisé comme IP cible des sockets ;
- `clientId` ⇒ `InputServiceUtil.setPort(7236, clientId)` (1108) ;
- `privacyProtect` ⇒ passé au moteur (1091).

**Timing** : ce message doit être émis (ou ré-émis) **après** le `phone_start_mirror`,
parce que le chemin du bouton ne conserve rien.

### 3.4 Ordre attendu (résumé)

1. (connexion) ability-sync `TYPE_INFO` (§3.1) → le téléphone écrit les propriétés, dont
   `cast_status_for_card="1"` **seulement si** `CastAbility == "1000"`.
2. (appui) téléphone → PC : `phone_start_mirror` `{phoneStartMirror:true, phoneCastMode:"0"|"1"}` sur `Oplus_MacConnect`.
3. PC → téléphone : **`rsp_odmf_key`** avec le JSON ci-dessus.
4. téléphone : `MediaProjection` + sockets.

---

## 4. Messages que le téléphone attend entre `phone_start_mirror` et l'ouverture des sockets

Déduits du code (ordre d'exécution réel) :

| # | sens | message | contenu | déductible ? |
|---|---|---|---|---|
| 1 | phone → PC | databus `phone_start_mirror` (topic `Oplus_MacConnect`) | `{"phoneStartMirror":true,"phoneCastMode":"0"}` (`"1"` si `o_cast_mirror_mode=1`) — `MacSceneManager.java:4014-4023` + `$1$1:80-87` | **oui**, exact |
| 2 | phone → PC | (immédiatement après) `cast_service` `START_MIRROR` en IPC local | aucun contenu réseau — `CastProvider.java:231-235` | oui |
| 3 | **PC → phone** | `rsp_odmf_key` (CastMessage type 50, `msgCmd="rsp_odmf_key"`) | JSON `CastParams` : `port`, `odmf_auth_info`, `clientId`, `server_ip`, `privacyProtect`, `component_name`, `notifyKey` | **oui**, exact (`CastSceneManager.java:1080-1109`) |
| 4 | (local) | permission `android.permission.RECORD_AUDIO` | si refus : activité `openHeyCastPermission` — `CastSceneImpl.java:1237-1239, 985` | oui |
| 5 | (local) | `ScreenLockMonitor.shouldWaitForUnlock` | si verrouillé : `"Waiting for unlock"` + `sendScreenlockState(true, displayId, clientId)` — `CastSceneImpl.java:992-998` | oui (contenu du message `sendScreenlockState(bool,int,int)` non détaillé ici) |
| 6 | phone → moteur | `ICastApi.startMirror(castInfo, castParams, callback)` | — | oui |
| 7 | phone → PC | sockets ODMF (2) vers `server_ip:7236` | protocole ODMF, hors Java | **non** (§5) |

Après succès, le PC doit s'attendre à (pour information) :
`postMirrorCastStartEvent` → `p000.t00.m15575p(35, "", ...)` si `deviceType==6 && port==7236`
(`wisecast/CastSceneImpl.java:950-958`) ; `handlePCCastSuccess` → `displayID` envoyé au PC
via `SynergyCmd` (`wisecast/CastSceneImpl.java:824-832`).

---

## 5. Inconnues (non déductibles du décompilé)

1. **Le moteur de capture/socket.** `ICastApi.startMirror(...)` est implémenté dans
   `com.oplus.cast` (`docs/reverse/apk/heycast/sources/com/oplus/cast/engine/impl/odmf/` :
   `AppCastMirageBindGate.java`, `audio/`, `display/`, `C2215a.java`). Tout est obfusqué :
   impossible de dire ici quelles sockets exactes sont ouvertes, dans quel ordre, ni quels
   champs de `CastParams` sont consommés au-delà de `server_ip`/`port`/`odmf_auth_info`.
2. **Le pont databus → `CastMessage` type 50.** Aucun code Java ne construit un
   `CastMessage(50, …)` : les messages arrivent par l'event-bus interne
   (`com.oplus.linker.p054pc.cast.protocol.CastMessage`, `p000.es0.m11234b().m11238f(...)`,
   cf. `CastSceneManager.java:1332`, `CastActionImpl.java:178`) depuis une couche
   native/protocole non décompilée. La correspondance `msgCmd = clé databus` est déduite
   de `handleReceiveData(msg.getMsgCmd(), msg.getMsgBody())` (`CastSceneManager.java:1667-1672`),
   pas d'une spec.
3. **Le paramètre `padVersion`** (`CastSceneImpl$startMirrorWithLockCheck$padVersion$1`,
   `wisecast/CastSceneImpl.java:1113`) : la requête sous-jacente (base locale ? remote API ?)
   n'est pas lisible ; seule la comparaison `>= 0 && < 16050000` est certaine.
4. **`CastDeviceUtils.fetchDeviceInfo()` ne renseigne jamais `deviceType`** (§2.10) alors que
   `startCast` l'exige non nul. Soit Jadx a perdu une affectation, soit ce chemin est
   inopérant dans ce build : impossible de trancher sans smali. À vérifier en priorité par
   logcat (`startCast deviceType is null`) sur un essai réel.
5. **Les valeurs numériques de `coordinationType`** (quel entier = quel service) ne sont pas
   documentées dans le décompilé : on sait seulement que `2/3/4` bloquent un cast
   (`MacSceneManager.java:2968`) et que `0`/`1` sont acceptés (`$1$1:67`, `:2968`).
6. **`ScreenLockMonitor.shouldWaitForUnlock`** (deux implémentations :
   `com/oplus/linker/synergy/wisecast/ScreenLockMonitor`, `com/oplus/linker/p054pc/cast/util/ScreenLockMonitor`)
   : la politique exacte (délai, écran allumé, keyguard) n'a pas été lue ici.
7. **Le dialogue de conflit** (`LogicalConflictDialogManager.showConflictDialog(...)`,
   `MacSceneManager.java:4067`) : conditions d'affichage/validation dans une couche
   (`com/oplus/linker/synergy/serviceconflict`) non inspectée ; on sait seulement que si
   `getLocalP2pStatus` rend `null`, **rien** n'est tenté (4061).
8. **Les deux copies de l'APK** (`opsynergy` et `panta_src`) divergent légèrement
   (numéros de ligne, `CastSceneManager.java:1554` vs `:1566`) ; les conclusions ci-dessus
   ont été vérifiées sur les deux quand le point était critique (stub `startMirror`,
   `fetchDeviceInfo`, `MacSceneManager.execute(58)`).

---

## Annexe — points de contrôle côté PC (ordre de coût)

1. Sur appui, vérifier que le PC **reçoit** `phone_start_mirror` : sinon le problème est en
   amont (§2.2, §2.4 bis : device non connecté en base, ou version OS).
2. Si reçu : **renvoyer `rsp_odmf_key`** (type 50, `msgCmd="rsp_odmf_key"`) avec
   `port=7236`, `odmf_auth_info` non vide, `server_ip` correct, `clientId` cohérent (§3.3).
3. Logcat à surveiller (filtre `CastSceneManager|CastSceneImpl|MacSceneManager|OcastSdkWrapper`) :
   - `handleOdmfKeyReceived: failed` ⇒ `port == -1` ou `odmf_auth_info == null` ;
   - `startCast deviceType is null` ⇒ §2.10 ;
   - `handleReceiveData key = rsp_odmf_key` absent ⇒ le message n'est pas arrivé (pont databus, §5.2) ;
   - `PC version too low for cast` ⇒ §2.4 (`OSType`/`OSVersion`) ;
   - `Waiting for unlock before startMirror` ⇒ écran verrouillé (§2.6) ;
   - `startCast: cast device is: PAD` ⇒ `deviceType`/`MajorDeviceType` mal classé (§2.9).
