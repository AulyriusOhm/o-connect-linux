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
const STUBS = path.join(HARNESS_ROOT, 'stubs');               // harness/stubs
const SHIMS = path.join(HARNESS_ROOT, 'shims');               // harness/shims
const REPO = path.resolve(HARNESS_ROOT, '..');                // repo root
const LOG = process.env.HARNESS_LOG || path.resolve(HARNESS_ROOT, 'logs', 'harness-internal.log');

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

// Map an intercepted native addon to its Linux JS replacement.
// 16.0.33 loads <app>/index.node (neon-bridge) and <app>/network-interface.node via
// process.dlopen; the neon-bridge Linux shim lives in harness/shims/neon-bridge/index.js
// (T3) and falls back to the logging proxy in harness/stubs/neon-bridge/index.js.
function resolveNodeShim(filename) {
  const base = path.basename(filename);
  if (base === 'index.node') {
    for (const c of [path.join(SHIMS, 'neon-bridge', 'index.js'), path.join(STUBS, 'neon-bridge', 'index.js')]) {
      if (fs.existsSync(c)) return c;
    }
    return null;
  }
  if (base === 'network-interface.node') {
    for (const c of [path.join(SHIMS, 'network-interface.js'), path.join(STUBS, 'network-interface.js')]) {
      if (fs.existsSync(c)) return c;
    }
    return null;
  }
  for (const c of [path.join(SHIMS, base.replace(/\.node$/, '.js')), path.join(STUBS, base.replace(/\.node$/, '.js'))]) {
    if (fs.existsSync(c)) return c;
  }
  return null;
}

const realNodeLoader = Module._extensions['.node'];

Module._extensions['.node'] = function (module, filename) {
  log('INTERCEPT require(*.node) ' + filename);
  const shim = resolveNodeShim(filename);
  if (process.env.HARNESS_REAL_NATIVE === '1' && fs.existsSync(filename)) {
    try {
      realNodeLoader(module, filename);
      log('  -> real native load OK');
      return;
    } catch (e) {
      log('  -> real native load FAILED: ' + e.code + ' | ' + e.message.split('\n')[0]);
    }
  }
  if (shim) {
    log('  -> shim ' + shim);
    module.exports = require(shim);
    return;
  }
  log('  -> generic proxy stub (no file found)');
  module.exports = genericStub(path.basename(filename, '.node'));
};

const realDlopen = process.dlopen;
function dlopenIntercept(module, filename, ...rest) {
  const shim = resolveNodeShim(filename);
  if (shim) {
    log('INTERCEPT process.dlopen ' + filename);
    if (process.env.HARNESS_REAL_NATIVE === '1' && fs.existsSync(filename)) {
      try {
        realDlopen.call(process, module, filename, ...rest);
        log('  -> real native load OK');
        return;
      } catch (e) {
        log('  -> real native load FAILED: ' + e.code + ' | ' + e.message.split('\n')[0]);
      }
    }
    log('  -> shim ' + shim);
    module.exports = require(shim);
    return;
  }
  return realDlopen.call(process, module, filename, ...rest);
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
    log('SPAWN ' + fn + ' cmd=' + cmd + (argv ? ' argv=' + JSON.stringify(argv) : '') +
        ' cwd=' + (opts && opts.cwd) + ' shell=' + (opts && opts.shell) +
        ' windowsHide=' + (opts && opts.windowsHide) + ' detached=' + (opts && opts.detached));
    try {
      if (fn === 'spawn' && /(?:^|[\\/])phoneCast\.exe$/.test(cmd)) {
        const socketActive = castServiceActive();
        const lockHeld = castLockHeld();
        if (socketActive || lockHeld) {
          log('SPAWN phoneCast.exe court-circuité : propriétaire unique actif (socket ' + CAST_IPC + ' active=' + socketActive + ', verrou ' + CAST_LOCK + ' tenu=' + lockHeld + ') -> keepalive, réutilisation du socket existant (pas de 2e instance)');
          const keep = orig.call(this, '/bin/sleep', ['2147483647'], opts);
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
  process.exitCode = 1;
});

const http = require('http');
const https = require('https');
for (const mod of [http, https]) {
  for (const fn of ['request', 'get']) {
    const orig = mod[fn];
    mod[fn] = function (...args) {
      const o = args[0];
      if (o && typeof o === 'object') {
        log('HTTP ' + (mod === http ? 'http' : 'https') + '.' + fn + ' ' + (o.method || 'GET') + ' ' + (o.href || ('host=' + o.host + ' hostname=' + o.hostname + ' port=' + o.port + ' path=' + o.path + ' socketPath=' + o.socketPath)));
      } else {
        log('HTTP ' + (mod === http ? 'http' : 'https') + '.' + fn + ' ' + String(args[0]));
      }
      return orig.apply(this, args);
    };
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

const { app, BrowserWindow } = require('electron');
const SHOTS = path.join(HARNESS_ROOT, 'logs', 'shots');

if (process.env.HARNESS_USER_DATA) {
  fs.mkdirSync(process.env.HARNESS_USER_DATA, { recursive: true });
  app.setPath('userData', process.env.HARNESS_USER_DATA);
  app.setPath('sessionData', process.env.HARNESS_USER_DATA);
  log('userData isolé = ' + process.env.HARNESS_USER_DATA);
}

if (process.env.HARNESS_HEADLESS === '1') {
  app.commandLine.appendSwitch('ozone-platform', 'headless');
  app.disableHardwareAcceleration();
  log('headless: ozone-platform=headless, hardware acceleration disabled');
}

for (const ev of ['before-quit', 'will-quit', 'quit', 'window-all-closed', 'activate']) {
  app.on(ev, () => log('APP event ' + ev + ' windows=' + BrowserWindow.getAllWindows().length));
}
for (const fn of ['quit', 'exit', 'relaunch']) {
  const orig = app[fn];
  app[fn] = function (...args) {
    const stack = String(new Error().stack).split('\n').slice(1, 6).join(' | ');
    log('APP call ' + fn + '(' + args.map((a) => String(a)).join(',') + ') from ' + stack);
    return orig.apply(this, args);
  };
}
process.on('exit', (code) => {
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
    app.exit(0);
    setTimeout(() => {
      log('SELF-EXIT forced process.exit(0)');
      process.exit(0);
    }, 3000);
  }, EXIT_MS);
}

app.on('browser-window-created', (_e, win) => {
  const id = win.id;
  const tag = 'win#' + id;
  log('WINDOW created ' + tag + ' bounds=' + JSON.stringify(win.getBounds()) + ' show=' + win.isVisible());
  win.on('show', () => log('WINDOW show ' + tag));
  win.on('ready-to-show', () => log('WINDOW ready-to-show ' + tag));
  win.on('closed', () => log('WINDOW closed ' + tag));
  win.webContents.on('did-finish-load', () => {
    log('WINDOW did-finish-load ' + tag + ' url=' + win.webContents.getURL() + ' title=' + win.getTitle());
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
  });
  win.webContents.on('did-fail-load', (_ev, code, desc, url) => log('WINDOW did-fail-load ' + tag + ' code=' + code + ' desc=' + desc + ' url=' + url));
  win.webContents.on('preload-error', (_ev, p, err) => log('WINDOW preload-error ' + tag + ' ' + p + ' -> ' + (err && err.stack || err)));
  win.webContents.on('render-process-gone', (_ev, d) => log('WINDOW render-process-gone ' + tag + ' ' + JSON.stringify(d)));
});

app.on('web-contents-created', (_e, wc) => {
  wc.on('render-process-gone', (_ev, d) => log('WEB render-process-gone type=' + wc.getType() + ' ' + JSON.stringify(d)));
});

log('requiring official background.js');
require('./background.js');
log('official background.js require() returned');

if (process.env.HARNESS_NO_DSP !== '1') {
  const DSP_DIR = path.join(REPO, 'src', 'dsp-service');
  const DSP_LOG = path.join(HARNESS_ROOT, 'logs', 'dsp-service.log');
  let dsp;
  if (fs.existsSync(path.join(DSP_DIR, 'main.py'))) {
    fs.mkdirSync(path.dirname(DSP_LOG), { recursive: true });
    const fd = fs.openSync(DSP_LOG, 'a');
    dsp = cp.spawn('python3', ['-m', 'main'], { cwd: DSP_DIR, stdio: ['ignore', fd, fd] });
    log('dsp-service (real, ' + DSP_DIR + ') pid=' + dsp.pid + ' log=' + DSP_LOG);
  } else {
    dsp = cp.spawn(process.execPath, [path.join(STUBS, 'dsp-stub.js')], {
      stdio: ['ignore', 'ignore', 'ignore'],
      env: { ...process.env, ELECTRON_RUN_AS_NODE: '1', DSP_SOCKET: '/tmp/oplus-dsp-ipc' },
    });
    log('dsp stub (src/dsp-service/main.py absent) pid=' + dsp.pid);
  }
  const killDsp = () => {
    try { dsp.kill('SIGKILL'); } catch (_) {}
  };
  app.on('will-quit', killDsp);
  app.on('quit', killDsp);
  process.on('exit', killDsp);
}

app.whenReady().then(() => {
  log('app ready, windows=' + BrowserWindow.getAllWindows().length);
});
