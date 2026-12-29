// HARNESS ONLY - replaces "main" in harness/app/package.json.
// Loads the untouched official background.js (byte-identical to official/asar/background.js)
// after installing Linux shims. Every shim action is logged with the [HARNESS] prefix.
const path = require('path');
const fs = require('fs');
const Module = require('module');
const cp = require('child_process');

const INSTALL = path.resolve(__dirname, '..', '..');          // harness/app
const RES = path.join(INSTALL, 'resources');                  // harness/app/resources
const HARNESS_ROOT = path.resolve(INSTALL, '..');             // harness
const SHIMS = path.join(HARNESS_ROOT, 'shims');               // harness/shims
const REPO = path.resolve(HARNESS_ROOT, '..');                // repo root

// L'app officielle liste <app>/cast-service/output au démarrage (m13) : dossier
// absent du paquet Linux -> ENOENT dans les logs. Création best-effort (silencieuse
// si l'installation est en lecture seule ; le paquet le fournit déjà).
try { fs.mkdirSync(path.join(INSTALL, 'cast-service', 'output'), { recursive: true }); } catch (_) {}

// Paquet installé : /opt/oconnect/harness/logs appartient à root (non inscriptible).
// On retombe sur ${XDG_STATE_HOME:-~/.local/state}/oconnect/logs si le dossier
// préféré n'est pas accessible en écriture.
function writableLogDir(preferred) {
  try {
    fs.mkdirSync(preferred, { recursive: true });
    fs.accessSync(preferred, fs.constants.W_OK);
    return preferred;
  } catch (_) {}
  const state = process.env.XDG_STATE_HOME || path.join(process.env.HOME || '/', '.local', 'state');
  const dir = path.join(state, 'oconnect', 'logs');
  try { fs.mkdirSync(dir, { recursive: true }); } catch (_) {}
  return dir;
}
const LOG_DIR = writableLogDir(path.resolve(HARNESS_ROOT, 'logs'));
const LOG = process.env.HARNESS_LOG || path.join(LOG_DIR, 'harness-internal.log');

function log(...a) {
  const line = a.map((x) => (typeof x === 'string' ? x : JSON.stringify(x))).join(' ');
  process.stderr.write('[HARNESS] ' + line + '\n');
  try {
    fs.mkdirSync(path.dirname(LOG), { recursive: true });
    fs.appendFileSync(LOG, line + '\n');
  } catch (_) {}
}

log('harness-main start pid=' + process.pid + ' platform=' + process.platform);
log('install root = ' + INSTALL);
log('repo root = ' + REPO);
log('official main = ' + path.join(__dirname, 'background.js'));
log('resourcesPath(before) = ' + process.resourcesPath);

try {
  Object.defineProperty(process, 'resourcesPath', { value: RES, configurable: true, writable: true });
  log('resourcesPath(after) = ' + process.resourcesPath + ' applied=' + (process.resourcesPath === RES));
} catch (e) {
  log('resourcesPath override FAILED: ' + e.message);
}

const seen = new Set();
function genericStub(name) {
  function target() {}
  const handler = {
    get(t, prop) {
      if (prop === Symbol.toPrimitive || prop === 'inspect' || prop === 'constructor') return undefined;
      if (prop === 'then') return undefined;
      if (prop === Symbol.iterator) return undefined;
      const id = name + '.' + String(prop);
      if (!seen.has(id)) {
        seen.add(id);
        log('STUB access ' + id);
      }
      return makeStub(id);
    },
    apply() {
      return makeStub(name + '()');
    },
    construct() {
      return makeStub('new ' + name);
    },
  };
  function makeStub(id) {
    const fn = function () {};
    return new Proxy(fn, {
      get(t, prop) {
        if (prop === 'then') return undefined;
        if (prop === Symbol.toPrimitive || prop === 'inspect') return undefined;
        const nid = id + '.' + String(prop);
        if (!seen.has(nid)) {
          seen.add(nid);
          log('STUB access ' + nid);
        }
        return makeStub(nid);
      },
      apply() {
        return makeStub(id + '()');
      },
      construct() {
        return makeStub('new ' + id);
      },
    });
  }
  return new Proxy(target, handler);
}

// Map an intercepted native addon to its Linux JS replacement (harness/shims only).
// 16.0.33 loads <app>/index.node (neon-bridge) and <app>/network-interface.node via
// process.dlopen; the neon-bridge Linux shim lives in harness/shims/neon-bridge/index.js.
function resolveNodeShim(filename) {
  const base = path.basename(filename);
  if (base === 'index.node') {
    const c = path.join(SHIMS, 'neon-bridge', 'index.js');
    return fs.existsSync(c) ? c : null;
  }
  if (base === 'network-interface.node') {
    const c = path.join(SHIMS, 'network-interface.js');
    return fs.existsSync(c) ? c : null;
  }
  const c = path.join(SHIMS, base.replace(/\.node$/, '.js'));
  return fs.existsSync(c) ? c : null;
}

function fallbackStubFor(filename) {
  const base = path.basename(filename);
  if (base === 'index.node') {
    log('SHIM MANQUANT ' + filename + ' (attendu: ' + path.join(SHIMS, 'neon-bridge', 'index.js') + ')')
    return genericStub('neon-bridge');
  }
  return genericStub(base.replace(/\.node$/, ''));
}

// Le paquet Linux n'embarque pas les addons Windows : si l'app appelle require()
// sur un `*.node` absent (ex. resources/neon-bridge/index.node), on résout vers le
// shim JS au lieu de laisser Node lever MODULE_NOT_FOUND avant l'interception.
const origResolveFilename = Module._resolveFilename;
Module._resolveFilename = function (request, parent, isMain, options) {
  try {
    return origResolveFilename.call(this, request, parent, isMain, options);
  } catch (e) {
    if (typeof request === 'string' && request.endsWith('.node')) {
      const shim = resolveNodeShim(request);
      if (shim) {
        log('RESOLVE ' + request + ' absent -> shim ' + shim);
        return shim;
      }
    }
    throw e;
  }
};

const realNodeLoader = Module._extensions['.node'];

Module._extensions['.node'] = function (module, filename) {
  log('INTERCEPT require(*.node) ' + filename);
  if (process.env.HARNESS_REAL_NATIVE === '1') {
    // Option de diagnostic : charger le vrai addon, sans repli shim (m2).
    if (!fs.existsSync(filename)) {
      log('  -> HARNESS_REAL_NATIVE=1 mais fichier absent: ' + filename);
      throw new Error('HARNESS_REAL_NATIVE=1: ' + filename + ' introuvable');
    }
    realNodeLoader(module, filename);
    log('  -> real native load OK (shim ignoré: HARNESS_REAL_NATIVE=1)');
    return;
  }
  const shim = resolveNodeShim(filename);
  if (shim) {
    log('  -> shim ' + shim);
    module.exports = require(shim);
    return;
  }
  log('  -> generic proxy stub (aucun shim dans harness/shims)');
  module.exports = fallbackStubFor(filename);
};

const realDlopen = process.dlopen;
function dlopenIntercept(module, filename, ...rest) {
  log('INTERCEPT process.dlopen ' + filename);
  if (process.env.HARNESS_REAL_NATIVE === '1') {
    if (!fs.existsSync(filename)) {
      log('  -> HARNESS_REAL_NATIVE=1 mais fichier absent: ' + filename);
      throw new Error('HARNESS_REAL_NATIVE=1: ' + filename + ' introuvable');
    }
    realDlopen.call(process, module, filename, ...rest);
    log('  -> real native load OK (shim ignoré: HARNESS_REAL_NATIVE=1)');
    return;
  }
  const shim = resolveNodeShim(filename);
  if (shim) {
    log('  -> shim ' + shim);
    module.exports = require(shim);
    return;
  }
  log('  -> generic proxy stub (aucun shim dans harness/shims)');
  module.exports = fallbackStubFor(filename);
}
try {
  process.dlopen = dlopenIntercept;
  log('process.dlopen intercepted');
} catch (e) {
  try {
    Object.defineProperty(process, 'dlopen', { value: dlopenIntercept, configurable: true, writable: true });
    log('process.dlopen intercepted (defineProperty)');
  } catch (e2) {
    log('process.dlopen interception FAILED: ' + e2.message);
  }
}

const spawnedChildren = new Set();
function trackChild(child, cmd) {
  if (!child || typeof child.on !== 'function') return child;
  spawnedChildren.add(child);
  child.once('exit', () => spawnedChildren.delete(child));
  return child;
}
function killChildren() {
  for (const child of spawnedChildren) {
    try { child.kill('SIGKILL'); } catch (_) {}
  }
  spawnedChildren.clear();
}

function fmtArg(a) {
  return typeof a === 'string' ? a : a && a.length !== undefined ? Array.from(a).join(' ') : JSON.stringify(a);
}

const rawSpawn = cp.spawn;
const rawSpawnSync = cp.spawnSync;
const CAST_IPC = process.env.CAST_IPC_SOCKET || '/tmp/oplus-cast-ipc';
const CAST_LOCK = process.env.CAST_OWNER_LOCK || (CAST_IPC + '.lock');
function castServiceActive() {
  if (!fs.existsSync(CAST_IPC)) return false;
  const probe = 'import socket,sys\ns=socket.socket(socket.AF_UNIX)\ns.settimeout(0.2)\ntry:\n s.connect(sys.argv[1])\nexcept OSError:\n sys.exit(1)\nfinally:\n s.close()';
  try {
    const r = rawSpawnSync('python3', ['-c', probe, CAST_IPC], { timeout: 1500, stdio: 'ignore' });
    return r.status === 0;
  } catch (_) {
    return false;
  }
}
function castLockHeld() {
  if (!fs.existsSync(CAST_LOCK)) return false;
  try {
    const r = rawSpawnSync('flock', ['-n', CAST_LOCK, '-c', 'true'], { timeout: 1500, stdio: 'ignore' });
    return r.status === 1;
  } catch (_) {
    return false;
  }
}

for (const fn of ['spawn', 'spawnSync', 'exec', 'execSync', 'execFile', 'execFileSync', 'fork']) {
  const orig = cp[fn];
  cp[fn] = function (...args) {
    const cmd = fmtArg(args[0]);
    const argv = Array.isArray(args[1]) ? args[1] : undefined;
    const opts = argv === undefined ? args[1] : args[2];
    log('SPAWN ' + fn + ' cmd=' + cmd + (argv && !['adb', 'scrcpy'].includes(path.basename(cmd)) ? ' argv=' + JSON.stringify(argv) : '') +
        ' cwd=' + (opts && opts.cwd) + ' shell=' + (opts && opts.shell) +
        ' windowsHide=' + (opts && opts.windowsHide) + ' detached=' + (opts && opts.detached));
    try {
      if (fn === 'spawn' && /(?:^|[\\/])phoneCast\.exe$/.test(cmd)) {
        const socketActive = castServiceActive();
        const lockHeld = castLockHeld();
        if (socketActive || lockHeld) {
          log('SPAWN phoneCast.exe court-circuité : propriétaire unique actif (socket ' + CAST_IPC + ' active=' + socketActive + ', verrou ' + CAST_LOCK + ' tenu=' + lockHeld + ') -> keepalive, réutilisation du socket existant (pas de 2e instance)');
          const keep = orig.call(this, '/bin/sh', ['-c', 'while kill -0 ' + process.pid + ' 2>/dev/null; do sleep 2; done'], opts);
          trackChild(keep, cmd);
          return keep;
        }
        log('SPAWN phoneCast.exe : aucun propriétaire actif (verrou libre, socket absente) -> lancement du shim ' + cmd);
      }
      const out = orig.apply(this, args);
      if (fn !== 'spawnSync' && fn !== 'execSync' && fn !== 'execFileSync') trackChild(out, cmd);
      return out;
    } catch (e) {
      log('SPAWN ' + fn + ' THREW: ' + e.code + ' ' + e.message);
      throw e;
    }
  };
}

process.on('unhandledRejection', (r) => {
  log('REJECTION ' + (r && r.stack ? r.stack : String(r)));
});

process.on('uncaughtException', (e) => {
  log('UNCAUGHT ' + (e && e.stack ? e.stack : String(e)));
  // État indéfini (IPC possiblement mort) : journaliser puis sortir proprement (m1).
  try { if (quitRequested) return; } catch (_) {}
  try { quitRequested = true; } catch (_) {}
  try { writeQuitMarker(1); } catch (_) {}
  try { killChildren(); } catch (_) {}
  try { app.exit(1); } catch (_) {}
  setTimeout(() => process.exit(1), 200).unref?.();
});

const http = require('http');
const https = require('https');
const { EventEmitter } = require('events');
const { Readable } = require('stream');
const CLOUD_SUFFIXES = ['oppo.com', 'heytap.com', 'heytapmobi.com', 'allawntech.com', 'allawn.com', 'allawnos.com', 'allawnfs.com', 'wanyol.com', 'oppomobile.com', 'oneplus.com', 'realme.com'];
function isCloudHost(host) {
  if (!host) return false;
  const h = String(host).toLowerCase().replace(/^\[|\]$/g, '').replace(/:\d+$/, '');
  if (h === 'localhost' || h === '0.0.0.0' || h === '::1' || h.startsWith('127.') || h.startsWith('::ffff:')) return false;
  if (/^\d+\.\d+\.\d+\.\d+$/.test(h) || h.includes(':')) return false;
  return CLOUD_SUFFIXES.some((d) => h === d || h.endsWith('.' + d));
}
function hostFromRequest(args) {
  const o = args[0];
  if (o && typeof o === 'object' && !(o instanceof URL)) {
    const cb = args.find((a) => typeof a === 'function');
    const signal = o.signal && typeof o.signal === 'object' ? o.signal : undefined;
    if (o.socketPath) return { host: '', path: o.path || '', cb, signal };
    const raw = o.hostname || o.host || '';
    return { host: String(raw), path: o.path || '', cb, signal };
  }
  const cb = args.find((a) => typeof a === 'function');
  try {
    const u = o instanceof URL ? o : new URL(String(o));
    return { host: u.hostname, path: (u.pathname || '/') + (u.search || ''), cb, signal: undefined };
  } catch (_) {
    return { host: '', path: '', cb, signal: undefined };
  }
}
function blockedRequest(host, urlPath, cb, mod, fn, signal) {
  log('NET block cloud host=' + host + ' via=' + (mod === http ? 'http' : 'https') + '.' + fn + ' path=' + urlPath);
  const req = new EventEmitter();
  req.method = 'GET';
  req.path = urlPath || '';
  req.host = host;
  req.setHeader = () => {};
  req.getHeader = () => undefined;
  req.removeHeader = () => {};
  req.setTimeout = () => req;
  req.setNoDelay = () => req;
  req.setSocketKeepAlive = () => req;
  req.flushHeaders = () => {};
  let ended = false;
  let aborted = false;
  const abortWith = (code, message) => {
    if (aborted) return;
    aborted = true;
    process.nextTick(() => {
      req.emit('abort');
      if (req.listenerCount('error') > 0) {
        const err = new Error(message);
        err.code = code;
        req.emit('error', err);
      }
    });
  };
  req.abort = () => abortWith('ECONNRESET', 'socket hang up');
  req.destroy = (err) => {
    abortWith((err && err.code) || 'ECONNRESET', (err && err.message) || 'socket hang up');
    return req;
  };
  req.write = () => true;
  if (signal) {
    if (signal.aborted) process.nextTick(() => abortWith('ABORT_ERR', 'The operation was aborted'));
    else if (typeof signal.addEventListener === 'function') {
      signal.addEventListener('abort', () => abortWith('ABORT_ERR', 'The operation was aborted'), { once: true });
    }
  }
  req.end = () => {
    if (ended) return req;
    ended = true;
    process.nextTick(() => {
      if (aborted) return;
      const res = new Readable({ read() { this.push(null); } });
      res.statusCode = 403;
      res.statusMessage = 'Blocked';
      res.headers = {};
      res.rawHeaders = [];
      res.httpVersion = '1.1';
      res.httpVersionMajor = 1;
      res.httpVersionMinor = 1;
      res.req = req;
      res.socket = null;
      res.connection = null;
      res.setTimeout = () => res;
      if (typeof cb === 'function') {
        try { cb(res); } catch (e) { log('NET block response cb threw: ' + e.message); }
      }
      req.emit('response', res);
      res.on('end', () => req.emit('close'));
    });
    return req;
  };
  return req;
}
for (const mod of [http, https]) {
  for (const fn of ['request', 'get']) {
    const orig = mod[fn];
    mod[fn] = function (...args) {
      const o = args[0];
      const target = hostFromRequest(args);
      if (o && typeof o === 'object') {
        log('HTTP ' + (mod === http ? 'http' : 'https') + '.' + fn + ' ' + (o.method || 'GET') + ' ' + (o.href || ('host=' + o.host + ' hostname=' + o.hostname + ' port=' + o.port + ' path=' + o.path + ' socketPath=' + o.socketPath)));
      } else {
        log('HTTP ' + (mod === http ? 'http' : 'https') + '.' + fn + ' ' + String(args[0]));
      }
      if (!o?.socketPath && isCloudHost(target.host)) {
        const req = blockedRequest(target.host, target.path, target.cb, mod, fn, target.signal);
        if (fn === 'get') req.end();
        return req;
      }
      return orig.apply(this, args);
    };
  }
}
function installWebRequestBlock(wc) {
  try {
    const ses = wc && wc.session;
    if (!ses || ses.__ocCloudBlockInstalled) return;
    ses.__ocCloudBlockInstalled = true;
    const wr = ses.webRequest;
    if (!wr || wr.__ocCloudChainInstalled) return;
    wr.__ocCloudChainInstalled = true;
    const appListeners = [];
    const ALL_URLS = ['*://*/*'];
    const cloudResult = (details) => {
      let host = '';
      let scheme = '';
      try { const u = new URL(details.url); host = u.hostname; scheme = u.protocol.replace(':', ''); } catch (_) {}
      if (scheme && scheme !== 'http' && scheme !== 'https' && scheme !== 'ws' && scheme !== 'wss') return {};
      if (!isCloudHost(host)) return {};
      log('NET block cloud host=' + host + ' via=webRequest url=' + details.url);
      return { cancel: true };
    };
    const dispatcher = (details, cb) => {
      const results = [cloudResult(details)];
      let i = 0;
      const finish = () => {
        const merged = {};
        for (const r of results) {
          if (!r) continue;
          if (r.cancel) merged.cancel = true;
          if (r.redirectURL) merged.redirectURL = r.redirectURL;
        }
        try { cb(merged); } catch (e) { log('NET webRequest cb threw: ' + e.message); }
      };
      const step = () => {
        if (i >= appListeners.length) { finish(); return; }
        const listener = appListeners[i++];
        let called = false;
        const once = (res) => {
          if (called) return;
          called = true;
          results.push(res);
          step();
        };
        try { listener(details, once); } catch (e) { log('NET webRequest listener threw: ' + e.message); step(); }
      };
      step();
    };
    const origOnBeforeRequest = wr.onBeforeRequest ? wr.onBeforeRequest.bind(wr) : null;
    if (!origOnBeforeRequest) { log('NET webRequest indisponible'); return; }
    origOnBeforeRequest({ urls: ALL_URLS }, dispatcher);
    try {
      Object.defineProperty(wr, 'onBeforeRequest', {
        configurable: true,
        writable: true,
        value: (filter, listener) => {
          if (typeof listener !== 'function') return;
          appListeners.push(listener);
          origOnBeforeRequest({ urls: ALL_URLS }, dispatcher);
          log('NET webRequest cloud block chaîné (écouteurs applicatifs=' + appListeners.length + ')');
        },
      });
    } catch (e) {
      log('NET webRequest chaînage impossible: ' + e.message);
    }
    log('NET webRequest cloud block installé (' + CLOUD_SUFFIXES.length + ' suffixes)');
  } catch (e) {
    log('NET webRequest cloud block impossible: ' + e.message);
  }
}
const net = require('net');
const origConnect = net.connect;
net.connect = function (...args) {
  const o = args[0];
  if (o && typeof o === 'object') log('NET connect host=' + o.host + ' port=' + o.port + ' path=' + o.path);
  else log('NET connect ' + JSON.stringify(args.slice(0, 2)));
  return origConnect.apply(this, args);
};

const { app, BrowserWindow, Tray, Menu, nativeImage, ipcMain, dialog } = require('electron');
const SHOTS = process.env.OC_SHOTS_DIR || (process.env.HARNESS_LOG ? path.join(path.dirname(process.env.HARNESS_LOG), 'shots') : path.join(LOG_DIR, 'shots'));
const SHOTS_ENABLED = process.env.OC_SHOTS === '1';

const TRAY_ENABLED = process.env.OC_TRAY !== '0';
const QUIT_MARKER = process.env.OC_QUIT_MARKER || '';
const TEST_CLOSE_MS = Number(process.env.OC_TEST_CLOSE_MS || 0);
const TEST_QUIT_MS = Number(process.env.OC_TEST_QUIT_MS || 0);
const TEST_UPDATE_MS = Number(process.env.OC_TEST_UPDATE_MS || 0);
const TEST_UI_MS = Number(process.env.OC_TEST_UI_MS || 0);
const TEST_UI_FORCE_LOGIN = process.env.OC_TEST_UI_FORCE_LOGIN === '1';
const AUX_URL_RE = /#\/(minwindows|picture_preview_window|prewindows|about|hover_menu|context_menu|test)\b/;
const LOGIN_URL_RE = /\/(?:login|loginHome)\/index\.html/i;
let tray = null;
let mainWindow = null;
let anyWindowCreated = false;
let uiSelfTestDone = false;
let uiSelfTestTimer = null;
let selfExit = false;
let quitRequested = false;

const DESKTOP = process.platform === 'linux' && process.env.OC_UI !== 'classic';
let desktopWindow = null;
let classicVisible = !DESKTOP;
let actions;

const NATIVE_FRAME = process.platform === 'linux' && process.env.OC_NATIVE_FRAME !== '0';
const REAL_ELECTRON = require('electron');
const ORIG_BROWSER_WINDOW = REAL_ELECTRON.BrowserWindow;

function isMainWindowOptions(opts) {
  if (!opts || typeof opts !== 'object') return false;
  if (opts.isMain === true) return true;
  const args = opts.webPreferences && opts.webPreferences.additionalArguments;
  return Array.isArray(args) && args.includes('--window-type=main');
}

function withNativeFrame(opts) {
  const o = { ...opts, frame: true, useContentSize: true };
  delete o.titleBarStyle;
  delete o.trafficLightPosition;
  delete o.transparent;
  delete o.vibrancy;
  delete o.visualEffectState;
  delete o.backgroundColor;
  delete o.isMain;
  return o;
}

const HARNESS_BROWSER_WINDOW = NATIVE_FRAME || DESKTOP
  ? new Proxy(ORIG_BROWSER_WINDOW, {
      construct(target, args) {
        const [opts, ...rest] = args;
        const main = isMainWindowOptions(opts);
        let options = opts;
        if (NATIVE_FRAME && main) {
          log('WINDOW frame natif forcé (main)');
          options = withNativeFrame(opts);
        }
        if (!classicVisible) options = { ...options, show: false };
        const win = Reflect.construct(target, [options, ...rest]);
        if (main) mainWindow = win;
        if (DESKTOP) {
          // Le bundle appelle show() après chargement, même avec show: false.
          for (const method of ['show', 'showInactive', 'restore', 'focus']) {
            const original = win[method].bind(win);
            win[method] = (...params) => {
              if (classicVisible) return original(...params);
            };
          }
          if (main) win.on('hide', () => { classicVisible = false; });
        }
        return win;
      },
      get(target, prop) {
        if (DESKTOP && prop === 'getAllWindows') {
          return () => target.getAllWindows().filter((win) => win !== desktopWindow);
        }
        if (DESKTOP && ['getFocusedWindow', 'fromId', 'fromWebContents'].includes(prop)) {
          return (...args) => {
            const win = target[prop](...args);
            return win === desktopWindow ? null : win;
          };
        }
        const v = Reflect.get(target, prop, target);
        return typeof v === 'function' ? v.bind(target) : v;
      },
    })
  : ORIG_BROWSER_WINDOW;

// Le menubar classique exige un Tray, mais ne doit pas publier une seconde icône KDE.
class ClassicTray extends EventEmitter {
  destroyed = false;
  isDestroyed() { return this.destroyed; }
  destroy() { this.destroyed = true; this.removeAllListeners(); }
  getBounds() { return tray?.getBounds() || { x: 0, y: 0, width: 0, height: 0 }; }
  setImage() {}
  setTitle() {}
  setToolTip() {}
  popUpContextMenu() { tray?.popUpContextMenu(); }
}

const ELECTRON_PROXY = new Proxy(REAL_ELECTRON, {
  get(target, prop) {
    if (prop === 'BrowserWindow') return HARNESS_BROWSER_WINDOW;
    if (DESKTOP && prop === 'Tray') return ClassicTray;
    return Reflect.get(target, prop, target);
  },
});

const origModuleLoad = Module._load;
Module._load = function (request) {
  if (request === 'electron') return ELECTRON_PROXY;
  return origModuleLoad.apply(this, arguments);
};

if (process.env.HARNESS_USER_DATA) {
  fs.mkdirSync(process.env.HARNESS_USER_DATA, { recursive: true });
  app.setPath('userData', process.env.HARNESS_USER_DATA);
  app.setPath('sessionData', process.env.HARNESS_USER_DATA);
  log('userData isolé = ' + process.env.HARNESS_USER_DATA);
}

// logConfig est écrit par le bundle avant la création du profil au premier lancement.
fs.mkdirSync(path.join(app.getPath('appData'), 'O+Connect'), { recursive: true });

if (process.env.HARNESS_HEADLESS === '1') {
  app.commandLine.appendSwitch('ozone-platform', 'headless');
  app.disableHardwareAcceleration();
  log('headless: ozone-platform=headless, hardware acceleration disabled');
}

for (const ev of ['before-quit', 'will-quit', 'quit', 'window-all-closed', 'activate']) {
  app.on(ev, () => log('APP event ' + ev + ' windows=' + BrowserWindow.getAllWindows().length));
}
function writeQuitMarker(code) {
  if (!QUIT_MARKER) return;
  const line = 'quit pid=' + process.pid + ' code=' + code + ' ' + new Date().toISOString();
  try {
    fs.writeFileSync(QUIT_MARKER, line + '\n');
    log('QUIT marker écrit ' + QUIT_MARKER);
  } catch (e) {
    log('QUIT marker échec: ' + e.message);
  }
}
for (const fn of ['quit', 'exit', 'relaunch']) {
  const orig = app[fn];
  app[fn] = function (...args) {
    if (fn === 'exit' && !selfExit && anyWindowCreated) quitRequested = true;
    const stack = String(new Error().stack).split('\n').slice(1, 6).join(' | ');
    log('APP call ' + fn + '(' + args.map((a) => String(a)).join(',') + ') from ' + stack);
    return orig.apply(this, args);
  };
}
process.on('exit', (code) => {
  if (quitRequested) writeQuitMarker(code);
  killChildren();
  log('PROCESS exit code=' + code);
});

const EXIT_MS = Number(process.env.HARNESS_EXIT_MS || 0);
if (EXIT_MS > 0) {
  setTimeout(() => {
    const n = BrowserWindow.getAllWindows().length;
    log('SELF-EXIT after ' + EXIT_MS + 'ms windows=' + n);
    // app.quit() loops on the official before-quit handler (background.js:2:379956: the hash
    // "#/" branch calls app.quit() again) and hides the window on non-win; exit directly.
    selfExit = true;
    app.exit(0);
    setTimeout(() => {
      log('SELF-EXIT forced process.exit(0)');
      process.exit(0);
    }, 3000);
  }, EXIT_MS);
}

function uiCleanupInPage() {
  const STYLE_ID = 'oc-ui-cleanup-style';
  const HIDE_CLASS = 'oc-ui-cleanup-hidden';
  const stats = window.__ocUiCleanupStats || (window.__ocUiCleanupStats = { total: 0, compte: 0, ia: 0, notes: 0, maj: 0, feedback: 0, route_login: 0 });
  if (window.__ocUiCleanup) {
    window.__ocUiCleanup.sweep();
    return Object.assign({}, window.__ocUiCleanupStats);
  }
  const CSS = '#step1,.aiSearchInput,.ai_tip,.xiaobuIcon,.xiaobuBoxout,.langdingTip,' +
    '.user_information,.usereldialog,.AccountInvalidDialog,' +
    '.newVersion,.update-popup,.update-popup .el-dialog,.edition,' +
    '.feedback,.experience,.note-main{' + 'display:none !important}' +
    '.' + HIDE_CLASS + '{display:none !important}';
  function ensureStyle() {
    let s = document.getElementById(STYLE_ID);
    if (!s) {
      s = document.createElement('style');
      s.id = STYLE_ID;
      s.textContent = CSS;
      (document.head || document.documentElement).appendChild(s);
    }
  }
  function mark(el, cat) {
    if (!el || el.nodeType !== 1) return;
    if (!el.classList.contains(HIDE_CLASS)) {
      el.classList.add(HIDE_CLASS);
      el.setAttribute('data-oc-hidden', cat);
      stats[cat] = (stats[cat] || 0) + 1;
      stats.total++;
    }
  }
  function hideAll(sel, cat) {
    const list = document.querySelectorAll(sel);
    for (const el of list) mark(el, cat);
  }
  function checkRoute() {
    const h = location.hash || '';
    if (/^#\/(login|account|register)\b/i.test(h)) {
      stats.route_login++;
      location.hash = '#/home';
      return;
    }
    if (/^#\/note\b/i.test(h)) {
      stats.notes++;
      location.hash = '#/home';
    }
  }
  const NOTE_RE = /^(NOTE|NOTE_LOGIN|NOTE_STICKY|Remarques|Notes|Griffonnez rapidement|Synchroniser les notes)/i;
  const NOTE_TEXT_RE = /^(Remarques|Notes|Griffonnez rapidement.*|Synchroniser les notes)$/i;
  const ACCOUNT_TEXT = /^(Se connecter|Se connecter au Compte HeyTap|Compte actuel|Se déconnecter|Se déconnecter de votre compte\s*\?|Se déconnecter de votre compte\u00a0\?)$/i;
  const MAJ_TEXT = /^(Mettre à jour|Nouvelle version|Installer la nouvelle version)$/i;
  const FEEDBACK_TEXT = /^(Aide|Aide et retours d.expérience|Aide et commentaires|Envoyer des commentaires|Feedback|Commentaires|Help)$/i;
  const PRIVACY_TEXT = /(confidentialit|privacy|user agreement|contrat d.utilisation|accord d.utilisation)/i;
  function markForText(el, cat, containerSel) {
    mark(el, cat);
    const box = containerSel && el.closest ? el.closest(containerSel) : null;
    if (box && box !== el) mark(box, cat);
  }
  function sweepTexts() {
    const all = document.querySelectorAll('.sidebar *, .settings-dialog *, .el-dialog *, .el-popover *, .el-message-box *, .interconnection *, .update-popup *, .note-main *');
    for (const el of all) {
      if (el.children.length > 0) continue;
      const txt = (el.textContent || '').trim();
      if (!txt) continue;
      if (el.closest('.' + HIDE_CLASS)) continue;
      const devIdEl = el.closest('[device_id]');
      if (devIdEl && NOTE_RE.test((devIdEl.textContent || '').trim())) {
        mark(devIdEl.closest('.navigator_datalist, .retractnavigation_datalist, .box-item, li, .text-container') || devIdEl, 'notes');
        continue;
      }
      if (NOTE_TEXT_RE.test(txt)) {
        markForText(el, 'notes', '.navigator_datalist, .retractnavigation_datalist, .box-item, li, .note-main');
        continue;
      }
      if (ACCOUNT_TEXT.test(txt)) {
        markForText(el, 'compte', '.user_information, .primary, button, .menu-item, .box-item, li, .el-popover');
        continue;
      }
      if (MAJ_TEXT.test(txt)) {
        markForText(el, 'maj', '.edition, .update-popup, button, .el-button, .menu-item');
        continue;
      }
      if (el.closest('.settings-dialog .left-menu') && FEEDBACK_TEXT.test(txt)) {
        markForText(el, 'feedback', '.menu-item');
        continue;
      }
      if (el.closest('.interconnection') && el.classList.contains('item-label') && PRIVACY_TEXT.test(txt)) {
        markForText(el, 'feedback', '.item-row');
        continue;
      }
    }
  }
  function sweep() {
    ensureStyle();
    checkRoute();
    hideAll('#step1, .aiSearchInput, .ai_tip, .xiaobuIcon, .xiaobuBoxout, .langdingTip', 'ia');
    hideAll('.user_information, .usereldialog, .AccountInvalidDialog, .usereldialog .dialog-footer, [class*="AccountInvalid"]', 'compte');
    hideAll('.newVersion, .update-popup, .edition', 'maj');
    hideAll('.feedback, .experience', 'feedback');
    hideAll('.note-main', 'notes');
    sweepTexts();
  }
  ensureStyle();
  sweep();
  const schedule = () => {
    if (window.__ocUiCleanupPending) return;
    window.__ocUiCleanupPending = true;
    setTimeout(() => {
      window.__ocUiCleanupPending = false;
      if (document.hidden) return;
      try { sweep(); } catch (_) {}
    }, 250);
  };
  try {
    const mo = new MutationObserver(schedule);
    mo.observe(document.documentElement, { childList: true, subtree: true, characterData: true });
    window.__ocUiCleanupObserver = mo;
  } catch (_) {}
  window.addEventListener('hashchange', schedule);
  window.addEventListener('popstate', schedule);
  window.addEventListener('visibilitychange', schedule);
  window.__ocUiCleanupInterval = setInterval(() => {
    if (document.hidden) return;
    try { sweep(); } catch (_) {}
  }, 5000);
  window.__ocUiCleanup = { sweep, stats: window.__ocUiCleanupStats };
  return Object.assign({}, window.__ocUiCleanupStats);
}

function uiSelfTestInPage(forceLogin) {
  return (async () => {
    const out = {
      route: '',
      forbidden_visible: [],
      step1_hidden: false,
      aiSearchInput_hidden: false,
      xiaobu_hidden: false,
      core_sidebar: false,
      core_sidebar_items: [],
      core_devices: false,
      core_connect: false,
      login_forced: !!forceLogin,
      login_redirect: '',
      login_view_hidden: true,
      pass: false,
    };
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
    const vis = (el) => {
      if (!el || !el.isConnected) return false;
      const cs = getComputedStyle(el);
      if (cs.display === 'none' || cs.visibility === 'hidden' || cs.opacity === '0') return false;
      const r = el.getBoundingClientRect();
      return !(r.width === 0 && r.height === 0);
    };
    await sleep(250);
    if (window.__ocUiCleanup) window.__ocUiCleanup.sweep();
    if (forceLogin) {
      location.hash = '#/login';
      await sleep(600);
      if (window.__ocUiCleanup) window.__ocUiCleanup.sweep();
      await sleep(250);
    }
    out.route = location.hash || '';
    const forbidden = ['Se connecter', 'Compte actuel', 'Remarques', 'Mettre à jour'];
    for (const el of document.querySelectorAll('body *')) {
      if (el.children.length > 0) continue;
      if (!vis(el)) continue;
      if (el.closest('#oc-ui-cleanup-style, script, style')) continue;
      const txt = (el.textContent || '').trim();
      if (forbidden.includes(txt)) out.forbidden_visible.push(txt);
      if (el.tagName === 'INPUT' && /Recherch|Search/i.test(el.getAttribute('placeholder') || '')) {
        out.forbidden_visible.push('placeholder:' + el.getAttribute('placeholder'));
      }
    }
    const step1 = document.querySelector('#step1');
    out.step1_hidden = !step1 || !vis(step1);
    const aiInput = document.querySelector('.aiSearchInput');
    out.aiSearchInput_hidden = !aiInput || !vis(aiInput);
    const xiaobu = document.querySelector('.xiaobuIcon');
    out.xiaobu_hidden = !xiaobu || !vis(xiaobu);
    const sidebar = document.querySelector('.sidebar');
    out.core_sidebar = !!sidebar && vis(sidebar);
    if (sidebar) {
      for (const el of sidebar.querySelectorAll('li, .text-container > div, .name')) {
        const txt = (el.textContent || '').trim();
        if (txt && vis(el) && !out.core_sidebar_items.includes(txt) && txt.length < 40) out.core_sidebar_items.push(txt);
      }
    }
    out.core_devices = !!document.querySelector('.interconnect_not_login, .interconnect_login, .inter-connection, .inter-connection-list, .my-device, .device-content-box');
    out.core_connect = !!document.querySelector('.interconnect_not_login .primary, .interconnect_not_login .floor-buttons, .interconnect_login .primary, .floor-buttons, .device-list-item, .device-content');
    out.login_redirect = location.hash === '#/login' ? 'NOT_REDIRECTED' : (location.hash || '');
    out.login_view_hidden = !Array.from(document.querySelectorAll('.login, .login-container, .login_page, iframe[src*="login"], script[src*="account_web_sdk"]')).some(vis);
    out.pass = out.route === '#/home' && out.forbidden_visible.length === 0 && out.step1_hidden &&
      out.aiSearchInput_hidden && out.xiaobu_hidden && out.core_sidebar && out.core_sidebar_items.length > 0 &&
      out.core_devices && out.core_connect && out.login_view_hidden &&
      (!forceLogin || out.login_redirect === '#/home' || out.login_redirect === '#/');
    return out;
  })();
}

function installUiCleanup(win, tag) {
  try {
    win.webContents.executeJavaScript('(' + uiCleanupInPage.toString() + ')()', true).then((s) => {
      const stats = s && typeof s === 'object' ? s : {};
      const total = stats.total || 0;
      log('UI cleanup installé ' + tag);
      log('UI cleanup masqués=' + total + ' compte=' + (stats.compte || 0) + ' ia=' + (stats.ia || 0) +
        ' notes=' + (stats.notes || 0) + ' maj=' + (stats.maj || 0) + ' feedback=' + (stats.feedback || 0) +
        ' route_login=' + (stats.route_login || 0));
      if (!SHOTS_ENABLED) return;
      setTimeout(() => {
        if (win.isDestroyed() || win.webContents.isDestroyed()) return;
        win.webContents.capturePage().then((img) => {
          fs.mkdirSync(SHOTS, { recursive: true });
          const f = path.join(SHOTS, 'win-' + win.id + '-clean.png');
          fs.writeFileSync(f, img.toPNG());
          log('UI cleanup screenshot ' + f + ' size=' + JSON.stringify(img.getSize()));
        }).catch((e) => log('UI cleanup screenshot failed ' + tag + ': ' + e.message));
      }, 900).unref?.();
    }).catch((e) => log('UI cleanup échec ' + tag + ': ' + (e && e.message ? e.message : String(e))));
  } catch (e) {
    log('UI cleanup échec ' + tag + ': ' + (e && e.message ? e.message : String(e)));
  }
}

function scheduleUiSelfTest(win) {
  if (!(TEST_UI_MS > 0) || uiSelfTestDone || uiSelfTestTimer) return;
  uiSelfTestTimer = setTimeout(async () => {
    uiSelfTestTimer = null;
    if (uiSelfTestDone || win.isDestroyed()) return;
    uiSelfTestDone = true;
    try {
      const res = await win.webContents.executeJavaScript('(' + uiSelfTestInPage.toString() + ')(' + JSON.stringify(TEST_UI_FORCE_LOGIN) + ')', true);
      log('UI SELFTEST ' + JSON.stringify(res));
      log('UI SELFTEST ' + (res && res.pass ? 'OK' : 'FAIL'));
    } catch (e) {
      log('UI SELFTEST FAIL erreur=' + (e && e.message ? e.message : String(e)));
    }
  }, TEST_UI_MS);
  uiSelfTestTimer.unref?.();
}

app.on('browser-window-created', (_e, win) => {
  const id = win.id;
  const tag = 'win#' + id;
  anyWindowCreated = true;
  log('WINDOW created ' + tag + ' bounds=' + JSON.stringify(win.getBounds()) + ' show=' + win.isVisible());
  win.on('show', () => log('WINDOW show ' + tag));
  win.on('ready-to-show', () => log('WINDOW ready-to-show ' + tag));
  win.on('close', () => log('WINDOW close request ' + tag));
  win.on('hide', () => log('WINDOW hidden ' + tag));
  win.on('closed', () => {
    log('WINDOW closed ' + tag);
    if (mainWindow === win) mainWindow = null;
  });
  win.webContents.on('did-finish-load', () => {
    const url = win.webContents.getURL();
    log('WINDOW did-finish-load ' + tag + ' url=' + url + ' title=' + win.getTitle());
    if (win !== desktopWindow && !AUX_URL_RE.test(url)) {
      mainWindow = win;
      installWebRequestBlock(win.webContents);
      installUiCleanup(win, tag);
      scheduleUiSelfTest(win);
    }
    if (SHOTS_ENABLED) {
      try {
        fs.mkdirSync(SHOTS, { recursive: true });
        win.webContents.capturePage().then((img) => {
          const f = path.join(SHOTS, 'win-' + id + '.png');
          fs.writeFileSync(f, img.toPNG());
          log('WINDOW screenshot ' + f + ' size=' + JSON.stringify(img.getSize()));
        }).catch((e) => log('WINDOW capturePage failed ' + tag + ': ' + e.message));
      } catch (e) {
        log('WINDOW screenshot failed ' + tag + ': ' + e.message);
      }
    }
  });
  win.webContents.on('did-fail-load', (_ev, code, desc, url) => log('WINDOW did-fail-load ' + tag + ' code=' + code + ' desc=' + desc + ' url=' + url));
  win.webContents.on('preload-error', (_ev, p, err) => log('WINDOW preload-error ' + tag + ' ' + p + ' -> ' + (err && err.stack || err)));
  win.webContents.on('render-process-gone', (_ev, d) => log('WINDOW render-process-gone ' + tag + ' ' + JSON.stringify(d)));
});

app.on('web-contents-created', (_e, wc) => {
  wc.on('render-process-gone', (_ev, d) => log('WEB render-process-gone type=' + wc.getType() + ' ' + JSON.stringify(d)));
  wc.on('did-finish-load', () => {
    let url = '';
    try { url = wc.getURL(); } catch (_) {}
    if (LOGIN_URL_RE.test(url)) {
      log('UI cleanup vue login bloquée url=' + url);
      try {
        wc.executeJavaScript('(()=>{const s=document.createElement("style");s.textContent="html,body{display:none !important}";(document.head||document.documentElement).appendChild(s);})()', true).catch(() => {});
      } catch (_) {}
    }
  });
});

function findMainWindow() {
  if (mainWindow && !mainWindow.isDestroyed()) return mainWindow;
  const wins = BrowserWindow.getAllWindows().filter((w) => w !== desktopWindow && !w.isDestroyed());
  return wins.find((w) => !AUX_URL_RE.test(w.webContents ? w.webContents.getURL() : '')) || wins[0] || null;
}

function showClassic() {
  classicVisible = true;
  return showMainWindow('classique', findMainWindow());
}

function primaryWindow() {
  return desktopWindow && !desktopWindow.isDestroyed() ? desktopWindow : findMainWindow();
}

function showMainWindow(why, win = primaryWindow()) {
  if (!win) {
    log('TRAY aucune fenêtre à afficher (' + why + ')');
    return false;
  }
  try {
    if (win.isMinimized()) win.restore();
    win.show();
    try { win.setSkipTaskbar(false); win.moveTop(); win.focus(); } catch (_) {}
    log('TRAY show fenêtre ' + win.id + ' (' + why + ')');
    return true;
  } catch (e) {
    log('TRAY show fenêtre ' + win.id + ' échec (' + why + '): ' + e.message);
    return false;
  }
}

function quitApp(why) {
  if (quitRequested) return;
  quitRequested = true;
  log('QUIT demandé (' + why + ')');
  const win = findMainWindow();
  const sender = win && win.webContents && !win.webContents.isDestroyed()
    ? win.webContents
    : { session: { _partition: 'client' }, isDestroyed: () => true, id: -1 };
  try {
    ipcMain.emit('ipc_main_event', { sender }, { name: 'close_and_quit_program', data: null });
  } catch (e) {
    log('QUIT émission ipc_main_event échouée: ' + e.message);
    killChildren();
    app.exit(0);
    return;
  }
  const wd = setTimeout(() => {
    log('QUIT délai dépassé -> sortie directe');
    killChildren();
    app.exit(0);
  }, 8000);
  wd.unref?.();
}

function runUpdate() {
  const candidates = [
    process.env.OC_UPDATE_BIN,
    '/usr/bin/oconnect-update',
    path.join(REPO, 'bin', 'oconnect-update'),
    path.join(REPO, 'scripts', 'oconnect-update'),
  ].filter(Boolean);
  let bin = null;
  for (const c of candidates) {
    try {
      if (fs.existsSync(c) && fs.statSync(c).isFile()) {
        fs.accessSync(c, fs.constants.X_OK);
        bin = c;
        break;
      }
    } catch (_) {}
  }
  if (!bin) {
    log('UPDATE binaire absent (oconnect-update)');
    return false;
  }
  try {
    const child = rawSpawn(bin, ['install'], { detached: true, stdio: 'ignore' });
    child.on('error', (e) => log('UPDATE erreur spawn ' + bin + ': ' + (e && e.message ? e.message : String(e))));
    child.unref?.();
    log('UPDATE spawn ' + bin + ' install');
    return true;
  } catch (e) {
    log('UPDATE spawn échec ' + bin + ': ' + (e && e.message ? e.message : String(e)));
    return false;
  }
}

function setupTray() {
  if (!TRAY_ENABLED) {
    log('TRAY désactivé (OC_TRAY=0)');
    return;
  }
  try {
    let iconPath = path.join(SHIMS, 'desktop', 'logo.png');
    let img = nativeImage.createFromPath(iconPath);
    for (const fallback of ['iconNew.png', 'icon.jpg']) {
      if (!img.isEmpty()) break;
      log('TRAY icône vide: ' + iconPath + ' -> essai ' + fallback);
      iconPath = path.join(RES, 'assets', 'icon', fallback);
      img = nativeImage.createFromPath(iconPath);
    }
    if (img.isEmpty()) log('TRAY icône vide: ' + iconPath);
    tray = new Tray(img);
    tray.setToolTip('O+ Connect');
    tray.setContextMenu(Menu.buildFromTemplate([
      { label: 'Ouvrir O+ Connect', click: () => showMainWindow('menu') },
      { type: 'separator' },
      ...(DESKTOP ? [{ label: 'Interface classique (fenêtre séparée)', click: showClassic }] : []),
      ...actions.trayItems,
      { type: 'separator' },
      { label: 'Mettre à jour O+ Connect', click: () => runUpdate() },
      { type: 'separator' },
      { label: 'Quitter O+ Connect', click: () => quitApp('tray') },
    ]));
    tray.on('click', () => showMainWindow('clic tray'));
    log('TRAY créé (icône ' + iconPath + ')');
  } catch (e) {
    tray = null;
    log('TRAY impossible: ' + (e && e.message ? e.message : String(e)));
  }
}

let beforeQuitHits = [];
app.on('before-quit', () => {
  if (selfExit) return;
  const now = Date.now();
  beforeQuitHits = beforeQuitHits.filter((t) => now - t < 1500);
  beforeQuitHits.push(now);
  log('APP before-quit guard hits=' + beforeQuitHits.length);
  if (beforeQuitHits.length >= 2) {
    log('QUIT boucle before-quit détectée -> sortie directe');
    quitRequested = true;
    killChildren();
    selfExit = true;
    app.exit(0);
    setTimeout(() => process.exit(0), 1000).unref?.();
  }
});

log('requiring official background.js');
require('./background.js');
log('official background.js require() returned');

if (process.env.HARNESS_NO_DSP !== '1') {
  const DSP_DIR = path.join(REPO, 'src', 'dsp-service');
  const DSP_LOG = path.join(LOG_DIR, 'dsp-service.log');
  let dsp;
  if (fs.existsSync(path.join(DSP_DIR, 'main.py'))) {
    fs.mkdirSync(path.dirname(DSP_LOG), { recursive: true });
    const fd = fs.openSync(DSP_LOG, 'a');
    dsp = cp.spawn('python3', ['-m', 'main'], { cwd: DSP_DIR, stdio: ['ignore', fd, fd] });
    log('dsp-service (real, ' + DSP_DIR + ') pid=' + dsp.pid + ' log=' + DSP_LOG);
    const killDsp = () => {
      try { dsp.kill('SIGKILL'); } catch (_) {}
    };
    app.on('will-quit', killDsp);
    app.on('quit', killDsp);
    process.on('exit', killDsp);
  } else {
    log('DSP SERVICE MANQUANT (' + path.join(DSP_DIR, 'main.py') + ')');
  }
}

app.whenReady().then(() => {
  log('app ready, windows=' + BrowserWindow.getAllWindows().length);
  actions = require(path.join(SHIMS, 'desktop', 'actions.js'))(dialog, undefined, {
    notify({ title, body }) {
      const alert = new REAL_ELECTRON.Notification({ title: `${title} · Téléphone`, body,
        icon: path.join(SHIMS, 'desktop', 'logo.png') });
      alert.once('show', () => log('ANDROID alerte remise au bureau'));
      alert.once('failed', () => log('ANDROID alerte refusée par le bureau'));
      alert.show();
    },
  });
  app.once('will-quit', actions.stopNotifications);
  setupTray();
  if (DESKTOP) {
    desktopWindow = require(path.join(SHIMS, 'desktop', 'window.js'))(
      ORIG_BROWSER_WINDOW, actions, showClassic, () => quitApp('desktop'),
      () => (selfExit || quitRequested) ? 'exit' : tray ? 'hide' : 'quit', log);
    app.on('second-instance', () => showMainWindow('seconde instance'));
    app.on('activate', () => showMainWindow('activation'));
  }
  if (TEST_CLOSE_MS > 0) {
    setTimeout(() => {
      const w = primaryWindow();
      log('TEST close fenêtre ' + (w ? w.id : '-'));
      if (w) w.close();
    }, TEST_CLOSE_MS).unref?.();
  }
  if (TEST_UPDATE_MS > 0) setTimeout(() => runUpdate(), TEST_UPDATE_MS).unref?.();
  if (TEST_QUIT_MS > 0) setTimeout(() => quitApp('test'), TEST_QUIT_MS).unref?.();
});
