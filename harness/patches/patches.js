// HARNESS ONLY - the patch list mirrored in docs/HARNESS-REPORT.md.
// find/replace are exact byte substrings of official/asar/background.js (minified, 8 lines).
const patches = [
  {
    id: 'P01-getAppExePath-linux',
    file: 'background.js',
    note: 'app.getAppExePath() has win32/darwin branches only -> returns undefined on linux -> path.dirname(undefined) crash at module init.',
    find: 'getAppExePath(){try{const e=a.app.getPath("exe"),t=r.a.dirname(e);if("win32"===process.platform)return t;if("darwin"===process.platform)return r.a.dirname(t)}catch(e){return""}}',
    replace: 'getAppExePath(){try{const e=a.app.getPath("exe"),t=r.a.dirname(e);if("win32"===process.platform)return t;if("darwin"===process.platform)return r.a.dirname(t);if("linux"===process.platform)return t}catch(e){return""}}',
  },
  {
    id: 'P03-listener-manager-stack-probe',
    file: 'background.js',
    note: 'Diagnostic only: the app logs "[ListenerManager] Invalid parameters" with an undefined event; add the stack so the faulty registration site is identifiable.',
    find: 'return console.error("[ListenerManager] Invalid parameters:",{emitter:t,event:n,handler:a}),()=>{}',
    replace: 'return console.error("[ListenerManager] Invalid parameters:",{emitter:t,event:n,handler:a,stack:new Error().stack}),()=>{}',
  },
  {
    id: 'P04-ipc-socket-paths-linux',
    file: 'background.js',
    note: 'getDspUrl/getRcUrl/getCastUrl only know the Windows named pipe and the macOS unix socket -> undefined on linux, so every local RPC goes to http://undefined:80 (ECONNREFUSED ::1:80). Reuse the macOS unix-socket transport.',
    find: 'getDspUrl(){return s.a.isMac()?"/tmp/oplus-dsp-ipc":s.a.isWin()?String.raw`\\\\.\\pipe\\dspipc`:void 0}getRcUrl(){return s.a.isMac()?"/tmp/dsprc-ipc":s.a.isWin()?String.raw`\\\\.\\pipe\\dsprcipc`:void 0}getCastUrl(){return s.a.isMac()?"/tmp/oplus-cast-ipc":s.a.isWin()?String.raw`\\\\.\\pipe\\castipc`:void 0}',
    replace: 'getDspUrl(){return "darwin"===process.platform||"linux"===process.platform?"/tmp/oplus-dsp-ipc":s.a.isWin()?String.raw`\\\\.\\pipe\\dspipc`:void 0}getRcUrl(){return "darwin"===process.platform||"linux"===process.platform?"/tmp/dsprc-ipc":s.a.isWin()?String.raw`\\\\.\\pipe\\dsprcipc`:void 0}getCastUrl(){return "darwin"===process.platform||"linux"===process.platform?"/tmp/oplus-cast-ipc":s.a.isWin()?String.raw`\\\\.\\pipe\\castipc`:void 0}',
  },
  {
    id: 'P05-phonecast-stub-linux',
    file: 'background.js',
    note: 'CastManager.getDevProcessPath/getProdProcessPath return "" when the platform is neither darwin nor win32, so spawn("") throws ENOENT and the cast never starts. On linux both point at harness/app/app_process/phoneCast.exe, the shebang stub that logs argv and exits 0.',
    find: 'getDevProcessPath(){return s.a.isMac()?_.a.resolve(__dirname,`../../cast-service/output/${this.fileName}.app/Contents/MacOS/${this.fileName}`):s.a.isWin()?_.a.resolve(__dirname,"../../cast-service/output/win/phoneCast.exe"):""}getProdProcessPath(){return s.a.isMac()?_.a.join(__dirname,"..","/app_process/手机投屏.app/Contents/MacOS/手机投屏"):s.a.isWin()?_.a.join(__dirname,"../..","/app_process/phoneCast.exe"):""}',
    replace: 'getDevProcessPath(){return s.a.isMac()?_.a.resolve(__dirname,`../../cast-service/output/${this.fileName}.app/Contents/MacOS/${this.fileName}`):s.a.isWin()?_.a.resolve(__dirname,"../../cast-service/output/win/phoneCast.exe"):_.a.resolve(__dirname,"../../app_process/phoneCast.exe")}getProdProcessPath(){return s.a.isMac()?_.a.join(__dirname,"..","/app_process/手机投屏.app/Contents/MacOS/手机投屏"):s.a.isWin()?_.a.join(__dirname,"../..","/app_process/phoneCast.exe"):_.a.join(__dirname,"../..","app_process/phoneCast.exe")}',
  },
  {
    id: 'P06-ex-url-linux',
    file: 'background.js',
    note: 'getEXUrl() (ex-service IPC, used by screenshare start/stop and the HDR probe) is undefined on linux -> the http client builds socketPath=undefined and falls back to http://localhost:80 (ECONNREFUSED ::1:80). Mirror the macOS unix socket; the ex-service itself does not exist on Linux yet, so calls now fail with ENOENT instead of a bogus TCP connect.',
    find: "getEXUrl(){return s.a.isMac()?\"/tmp/oplus-ex-ipc\":s.a.isWin()?String.raw`\\\\.\\pipe\\exipc`:void 0}",
    replace: "getEXUrl(){return \"darwin\"===process.platform||\"linux\"===process.platform?\"/tmp/oplus-ex-ipc\":s.a.isWin()?String.raw`\\\\.\\pipe\\exipc`:void 0}",
  },
];

module.exports = patches;
