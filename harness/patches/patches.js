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
];

module.exports = patches;
