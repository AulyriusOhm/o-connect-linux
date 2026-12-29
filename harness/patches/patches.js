// HARNESS ONLY - the patch list mirrored in docs/HARNESS-REPORT-16.md.
// find/replace are exact byte substrings of official/asar/background.js (version 16.0.33, minified).
const patches = [
  {
    id: 'P01-getAppExePath-linux',
    file: 'background.js',
    note: 'getAppExePath() has win32/darwin branches only -> returns undefined on linux -> path.dirname(undefined) crash at module init.',
    find: 'getAppExePath(){try{const e=a.app.getPath("exe"),t=o.a.dirname(e);if("win32"===process.platform)return t;if("darwin"===process.platform)return o.a.dirname(t)}catch(e){return""}}',
    replace: 'getAppExePath(){try{const e=a.app.getPath("exe"),t=o.a.dirname(e);if("win32"===process.platform)return t;if("darwin"===process.platform)return o.a.dirname(t);if("linux"===process.platform)return t}catch(e){return""}}',
  },
  {
    id: 'P04-ipc-socket-paths-linux',
    file: 'background.js',
    note: "getDspUrl/getRcUrl/getCastUrl only know the Windows named pipe and the macOS unix socket -> undefined on linux, so every local RPC goes to http://undefined:80 (ECONNREFUSED ::1:80). Reuse the macOS unix-socket transport on linux, with DSP_IPC_SOCKET/RC_IPC_SOCKET/CAST_IPC_SOCKET overrides for isolated test stacks.",
    find: 'getDspUrl(){return s.a.isMac()?"/tmp/oplus-dsp-ipc":s.a.isWin()?String.raw`\\\\.\\pipe\\dspipc`:void 0}getRcUrl(){return s.a.isMac()?"/tmp/dsprc-ipc":s.a.isWin()?String.raw`\\\\.\\pipe\\dsprcipc`:void 0}getCastUrl(){return s.a.isMac()?"/tmp/oplus-cast-ipc":s.a.isWin()?String.raw`\\\\.\\pipe\\castipc`:void 0}',
    replace: "getDspUrl(){return \"linux\"===process.platform?(process.env.DSP_IPC_SOCKET||\"/tmp/oplus-dsp-ipc\"):s.a.isMac()?\"/tmp/oplus-dsp-ipc\":s.a.isWin()?String.raw`\\\\.\\pipe\\dspipc`:void 0}getRcUrl(){return \"linux\"===process.platform?(process.env.RC_IPC_SOCKET||\"/tmp/dsprc-ipc\"):s.a.isMac()?\"/tmp/dsprc-ipc\":s.a.isWin()?String.raw`\\\\.\\pipe\\dsprcipc`:void 0}getCastUrl(){return \"linux\"===process.platform?(process.env.CAST_IPC_SOCKET||\"/tmp/oplus-cast-ipc\"):s.a.isMac()?\"/tmp/oplus-cast-ipc\":s.a.isWin()?String.raw`\\\\.\\pipe\\castipc`:void 0}",
  },
  {
    id: 'P05-phonecast-service-linux',
    file: 'background.js',
    note: 'CastManager.getDevProcessPath/getProdProcessPath return "" when the platform is neither darwin nor win32, so spawn("") throws ENOENT and the cast never starts. On linux both point at harness/app/app_process/cast_service/phoneCast.exe, the launcher script that execs src/cast-service.',
    find: 'getDevProcessPath(){return c.a.isMac()?l.a.resolve(__dirname,`../../cast-service/output/${this.fileName}.app/Contents/MacOS/${this.fileName}`):c.a.isWin()?l.a.resolve(__dirname,"../../cast-service/output/win/phoneCast.exe"):""}getProdProcessPath(){return c.a.isMac()?l.a.join(__dirname,"..","/app_process/手机投屏.app/Contents/MacOS/手机投屏"):c.a.isWin()?l.a.join(__dirname,"../..","/app_process/cast_service/phoneCast.exe"):""}',
    replace: 'getDevProcessPath(){return c.a.isMac()?l.a.resolve(__dirname,`../../cast-service/output/${this.fileName}.app/Contents/MacOS/${this.fileName}`):c.a.isWin()?l.a.resolve(__dirname,"../../cast-service/output/win/phoneCast.exe"):l.a.resolve(__dirname,"../../app_process/cast_service/phoneCast.exe")}getProdProcessPath(){return c.a.isMac()?l.a.join(__dirname,"..","/app_process/手机投屏.app/Contents/MacOS/手机投屏"):c.a.isWin()?l.a.join(__dirname,"../..","/app_process/cast_service/phoneCast.exe"):l.a.join(__dirname,"../..","app_process/cast_service/phoneCast.exe")}',
  },
  {
    id: 'P06-network-listener-logger-guard',
    file: 'background.js',
    note: 'WsClientManager.initNetworkListener() runs from a setTimeout(0) before initLog(): the module logger is still null on linux and i.logger.info() throws an uncaught TypeError at boot (Electron would show its error dialog). Guard the call.',
    find: '}),i.logger.info(c,"network listener initialized"))',
    replace: '}),i.logger&&i.logger.info(c,"network listener initialized"))',
  },
  {
    id: 'P07-notification-init-getloclip-guard',
    file: 'background.js',
    note: 'Official 16.0.33 bug: handleNotificationInit() calls Object(c.getLoclIp)() although module 15 no longer exports getLoclIp -> unhandled TypeError as soon as dsp-service delivers on_dbs_status_result. Skip the missing call (the rest of the init already ran).',
    find: 'a.logger.info(A,"start getloclip "),await Object(c.getLoclIp)(),a.logger.info(A,"end getloclip ")',
    replace: 'a.logger.info(A,"start getloclip "),"function"==typeof c.getLoclIp&&await Object(c.getLoclIp)(),a.logger.info(A,"end getloclip ")',
  },
  {
    id: "P08-renderer-ipc-socket-paths-linux",
    file: "js/chunk-common.c5d81261.js",
    note: "Renderer copy of getDspUrl/getRcUrl/getCastUrl/getRcUiUrl only knows mac/win -> undefined on linux, so every renderer RPC goes to http://127.0.0.1:80 (ECONNREFUSED, 6372 errors in render.log 2026-12-18). Add the linux branch with env overrides (DSP_IPC_SOCKET/RC_IPC_SOCKET/CAST_IPC_SOCKET/RCUI_IPC_SOCKET).",
    find: "getDspUrl(){return i.A.isMac()?\"/tmp/oplus-dsp-ipc\":i.A.isWin()?String.raw`\\\\.\\pipe\\dspipc`:void 0}getRcUrl(){return i.A.isMac()?\"/tmp/dsprc-ipc\":i.A.isWin()?String.raw`\\\\.\\pipe\\dsprcipc`:void 0}getCastUrl(){return i.A.isMac()?\"/tmp/oplus-cast-ipc\":i.A.isWin()?String.raw`\\\\.\\pipe\\castipc`:void 0}getRcUiUrl(){return i.A.isMac()?\"\":i.A.isWin()?String.raw`\\\\.\\pipe\\dsprcuiipc`:void 0}",
    replace: "getDspUrl(){return \"linux\"===process.platform?(process.env.DSP_IPC_SOCKET||\"/tmp/oplus-dsp-ipc\"):i.A.isMac()?\"/tmp/oplus-dsp-ipc\":i.A.isWin()?String.raw`\\\\.\\pipe\\dspipc`:void 0}getRcUrl(){return \"linux\"===process.platform?(process.env.RC_IPC_SOCKET||\"/tmp/dsprc-ipc\"):i.A.isMac()?\"/tmp/dsprc-ipc\":i.A.isWin()?String.raw`\\\\.\\pipe\\dsprcipc`:void 0}getCastUrl(){return \"linux\"===process.platform?(process.env.CAST_IPC_SOCKET||\"/tmp/oplus-cast-ipc\"):i.A.isMac()?\"/tmp/oplus-cast-ipc\":i.A.isWin()?String.raw`\\\\.\\pipe\\castipc`:void 0}getRcUiUrl(){return \"linux\"===process.platform?(process.env.RCUI_IPC_SOCKET||\"/tmp/dsprcui-ipc\"):i.A.isMac()?\"\":i.A.isWin()?String.raw`\\\\.\\pipe\\dsprcuiipc`:void 0}",
  },
  {
    id: 'P09-getWifiSSID-linux-main',
    file: 'background.js',
    note: 'getWifiSSID() (main) does (await systeminformation.wifiConnections())[0].ssid: on linux without a managed Wi-Fi interface wifiConnections() returns [] -> undefined.ssid (home/index.vue getWifiSSID error in render.log 12:02:31). On linux: tolerate empty list and resolve "" instead of falling back to the macOS-only networksetup command.',
    find: 'getWifiSSID(){return E||(E="renderer"===process.type?n(117).default:n(0).logger),new Promise(async(e,t)=>{try{l();let t=(await _.wifiConnections())[0].ssid;0===t.trim().length&&(E.info(s,"ssid get fail, use cmd!"),t=await this.getCurrentWiFiSSID(),console.error("ssid===1: "+t),E.info(s,"ssid is: "+t)),e(t)}catch(e){t(e)}})}',
    replace: 'getWifiSSID(){return E||(E="renderer"===process.type?n(117).default:n(0).logger),new Promise(async(e,t)=>{try{l();let t=((await _.wifiConnections())[0]||{}).ssid||"";if(0===t.trim().length){if("linux"===process.platform)return void e("");E.info(s,"ssid get fail, use cmd!"),t=await this.getCurrentWiFiSSID(),console.error("ssid===1: "+t),E.info(s,"ssid is: "+t)}e(t)}catch(x){"linux"===process.platform?e(""):t(x)}})}',
  },
  {
    id: 'P09b-getWifiSSID-linux-renderer',
    file: 'js/chunk-common.c5d81261.js',
    note: 'Renderer copy of getWifiSSID() (home/index.vue calls Ma.A.getWifiSSID() -> this one): same (await S.wifiConnections())[0].ssid crash on linux (render.log 12:02:31 getWifiSSID error). Same linux guard: empty list -> resolve "".',
    find: 'getWifiSSID(){return O||(O="renderer"===process.type?e(43383).A:e(26152).v),new Promise(async(_,E)=>{try{N();const E=await S.wifiConnections();let e=E[0].ssid;0===e.trim().length&&(O.info(i,"ssid get fail, use cmd!"),e=await this.getCurrentWiFiSSID(),console.error(`ssid===1: ${e}`),O.info(i,`ssid is: ${e}`)),_(e)}catch(e){E(e)}})}',
    replace: 'getWifiSSID(){return O||(O="renderer"===process.type?e(43383).A:e(26152).v),new Promise(async(_,E)=>{try{N();const A=await S.wifiConnections();let e=((A||[])[0]||{}).ssid||"";if(0===e.trim().length){if("linux"===process.platform)return void _("");O.info(i,"ssid get fail, use cmd!"),e=await this.getCurrentWiFiSSID(),console.error(`ssid===1: ${e}`),O.info(i,`ssid is: ${e}`)}_(e)}catch(x){"linux"===process.platform?_(""):E(x)}})}',
  },
  {
    id: 'P10-idb-mergeData-without-deviceId',
    file: 'js/index.185d3f9c.js',
    note: 'Official 16.0.33 race: Vuex mutations setWallpaper/setAppList/setRecentList call mergeData(Ke.get("deviceId"), …). While the renderer electron-store has no deviceId yet (main sets it only via registerAgentCallback), the IDB record {key: undefined} fails on the "key" keyPath -> DataError "Failed to execute \'put\' on \'IDBObjectStore\'" (unhandled rejection from setAppList rethrow, render.log 10:47:08 and 12:03:26). Guard: skip the IndexedDB merge when deviceId is absent.',
    find: 'async setWallpaper(e,t){e.wallpaper=t;const n=Ke.get("deviceId");try{await Xe.A.mergeData(n,{wallpaper:t})}catch(i){console.error("壁纸保存到 IndexedDB 失败:",i)}},async setAppList(e,t){e.appList=t;const n=Ke.get("deviceId");try{await Xe.A.mergeData(n,{appList:t})}catch(i){throw console.error("应用列表保存到 IndexedDB 失败:",i),i}},async setRecentList(e,t){e.recentList=t;const n=Ke.get("deviceId");try{await Xe.A.mergeData(n,{recentList:t})}catch(i){console.error("最近应用列表保存到 IndexedDB 失败:",i)}}',
    replace: 'async setWallpaper(e,t){e.wallpaper=t;const n=Ke.get("deviceId");if(n)try{await Xe.A.mergeData(n,{wallpaper:t})}catch(i){console.error("壁纸保存到 IndexedDB 失败:",i)}},async setAppList(e,t){e.appList=t;const n=Ke.get("deviceId");if(n)try{await Xe.A.mergeData(n,{appList:t})}catch(i){throw console.error("应用列表保存到 IndexedDB 失败:",i),i}},async setRecentList(e,t){e.recentList=t;const n=Ke.get("deviceId");if(n)try{await Xe.A.mergeData(n,{recentList:t})}catch(i){console.error("最近应用列表保存到 IndexedDB 失败:",i)}}',
  },
  {
    id: 'P11-fm-mini-device-name-null-guard',
    file: 'js/851.1d268360.js',
    note: 'Official 16.0.33 renderer bug: miniwindow/index.vue (FM_MINI_FailureMessage) reads e.connectCallbackInfo.device_name without a null check on GET_AND_UPDATE_DEVICEINFO (render.log 2026-12-18 00:02-...). With the dsp-service B14 replay the object is present when a phone is connected; guard it anyway so a disconnected phone no longer throws.',
    find: 'try{ge.A.info(co,e.connectCallbackInfo.device_name),null==e.connectCallbackInfo.device_name?ae.value="":ae.value=e.connectCallbackInfo.device_name,',
    replace: 'try{const __cci=(e||{}).connectCallbackInfo||{};ge.A.info(co,__cci.device_name),null==__cci.device_name?ae.value="":ae.value=__cci.device_name,',
  },
  {
    id: 'P12-mini-window-close',
    file: 'background.js',
    note: 'Quitting after opening the classic interface assigns null to the read-only window getter and then calls blur on it. Electron already handles focus on close.',
    find: 'j.window.on("close",()=>{j.window=null,j.window.blur()}),j.window.on("blur",e=>{',
    replace: 'j.window.on("blur",e=>{/* P12: native close handles focus */',
  },
];

module.exports = patches;
