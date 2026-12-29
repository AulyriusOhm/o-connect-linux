'use strict';

const fs = require('fs');
const http = require('http');
const net = require('net');
const os = require('os');
const path = require('path');

const tmpBase = path.join(os.tmpdir(), `neon-bridge-selftest-${process.pid}`);
const dspSock = path.join(tmpBase, 'dsp.sock');
const castSock = path.join(tmpBase, 'cast.sock');
const absentBase = path.join(tmpBase, 'absent');

process.env.DSP_EVENT_SOCKET = dspSock;
process.env.CAST_EVENT_SOCKET = castSock;
process.env.EX_EVENT_SOCKET = absentBase + '-ex.sock';
process.env.RC_EVENT_SOCKET = absentBase + '-rc.sock';
process.env.RCUI_EVENT_SOCKET = absentBase + '-rcui.sock';
process.env.NEON_BRIDGE_REGISTRY_PATH = path.join(tmpBase, 'registry.json');
// Mode test/mock : aucun serveur X/Wayland/D-Bus réel n'est appelé, les commandes sont journalisées.
process.env.NEON_BRIDGE_DRY_RUN = '1';
const dryLogPath = path.join(tmpBase, 'dryrun.log');
process.env.NEON_BRIDGE_DRY_RUN_LOG = dryLogPath;
process.env.NEON_BRIDGE_CLIPBOARD_POLL_MS = '20';

const dspIpcSock = path.join(tmpBase, 'dsp-ipc.sock');
process.env.DSP_IPC_SOCKET = dspIpcSock;
delete process.env.NEON_BRIDGE_DSP_IPC;
delete process.env.NEON_BRIDGE_FILE_LIST_ROUTE;
delete process.env.NEON_BRIDGE_FILE_SEND_ROUTE;
delete process.env.NEON_BRIDGE_FILE_SERVER_IP;
delete process.env.NEON_BRIDGE_FILE_SERVER_PORT;

const bridge = require('./index');
const linuxShim = require('./linux');
const thumbnails = require('./thumbnails');

function clearDryLog() {
  try { fs.writeFileSync(dryLogPath, ''); } catch (_) {}
}
function readDryLog() {
  try {
    return fs.readFileSync(dryLogPath, 'utf8').trim().split('\n').filter(Boolean).map((l) => JSON.parse(l));
  } catch (_) {
    return [];
  }
}

const results = [];
function check(condition, label, detail) {
  const passed = !!condition;
  results.push(passed);
  console.log((passed ? '  OK   ' : '  FAIL ') + label + (detail ? `  [${detail}]` : ''));
  return passed;
}

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitFor(fn, timeoutMs = 5000, label = 'condition') {
  const start = Date.now();
  while (!fn()) {
    if (Date.now() - start > timeoutMs) throw new Error(`timeout waiting for ${label}`);
    await delay(10);
  }
}

function once(timeoutMs = 5000, label = 'event') {
  let settled = false;
  let timer = null;
  let resolveFn;
  let rejectFn;
  const promise = new Promise((resolve, reject) => {
    resolveFn = resolve;
    rejectFn = reject;
    timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        reject(new Error(`timeout waiting for ${label}`));
      }
    }, timeoutMs);
  });
  return {
    promise,
    push(value) {
      if (settled) return;
      settled = true;
      if (timer) clearTimeout(timer);
      resolveFn(value);
    },
  };
}

class TestServer {
  constructor(socketPath) {
    this.path = socketPath;
    this.server = null;
    this.clients = new Set();
    this.onConnect = null;
  }

  listen() {
    return new Promise((resolve, reject) => {
      try {
        fs.mkdirSync(path.dirname(this.path), { recursive: true });
      } catch (_) {}
      try {
        fs.unlinkSync(this.path);
      } catch (_) {}
      const server = net.createServer((sock) => {
        this.clients.add(sock);
        sock.on('close', () => this.clients.delete(sock));
        sock.on('error', () => {});
        sock.setEncoding('utf8');
        sock.on('data', () => {});
        if (typeof this.onConnect === 'function') this.onConnect(sock);
      });
      server.once('error', reject);
      server.listen(this.path, () => {
        server.removeListener('error', reject);
        server.on('error', () => {});
        this.server = server;
        resolve();
      });
    });
  }

  broadcast(message) {
    const line = typeof message === 'string' ? message : JSON.stringify(message);
    const data = line + '\n';
    for (const sock of Array.from(this.clients)) {
      try {
        sock.write(data);
      } catch (_) {}
    }
  }

  destroyClients() {
    for (const sock of Array.from(this.clients)) {
      try {
        sock.destroy();
      } catch (_) {}
    }
    this.clients.clear();
  }

  close() {
    return new Promise((resolve) => {
      this.destroyClients();
      const server = this.server;
      this.server = null;
      if (!server) {
        resolve();
        return;
      }
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        resolve();
      };
      server.close(finish);
      try {
        fs.unlinkSync(this.path);
      } catch (_) {}
      setTimeout(finish, 150);
    });
  }
}

class TestDspIpc {
  constructor(socketPath) {
    this.path = socketPath;
    this.server = null;
    this.requests = [];
    this.handlers = {};
  }

  listen() {
    return new Promise((resolve, reject) => {
      try { fs.mkdirSync(path.dirname(this.path), { recursive: true }); } catch (_) {}
      try { fs.unlinkSync(this.path); } catch (_) {}
      const srv = http.createServer((req, res) => {
        const chunks = [];
        req.on('data', (c) => chunks.push(c));
        req.on('end', () => {
          const text = Buffer.concat(chunks).toString('utf8');
          let body = null;
          if (text) {
            try { body = JSON.parse(text); } catch (_) { body = text; }
          }
          const entry = { method: req.method, url: req.url, body };
          this.requests.push(entry);
          const handler = this.handlers[req.url] || this.handlers['*'];
          const payload = typeof handler === 'function'
            ? handler(entry)
            : (handler || { status: 404, data: {}, msg: 'route inconnue' });
          const out = JSON.stringify(payload);
          res.writeHead(200, { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(out) });
          res.end(out);
        });
      });
      srv.once('error', reject);
      srv.listen(this.path, () => {
        this.server = srv;
        resolve();
      });
    });
  }

  close() {
    return new Promise((resolve) => {
      const srv = this.server;
      this.server = null;
      if (!srv) {
        resolve();
        return;
      }
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        try { fs.unlinkSync(this.path); } catch (_) {}
        resolve();
      };
      try { srv.close(finish); } catch (_) { finish(); }
      setTimeout(finish, 150);
    });
  }
}

function httpRequestLocal(port, urlPath, method = 'GET') {
  return new Promise((resolve, reject) => {
    const req = http.request({ host: '127.0.0.1', port, path: urlPath, method }, (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => resolve({
        status: res.statusCode,
        headers: res.headers,
        body: Buffer.concat(chunks),
      }));
    });
    req.on('error', reject);
    req.end();
  });
}

function b64url(str) {
  return Buffer.from(str, 'utf8').toString('base64')
    .replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/g, '');
}

async function main() {
  const unhandled = [];
  process.on('unhandledRejection', (reason) => {
    unhandled.push(reason);
  });

  console.log('== proxy fallback (aucun appel ne lève)');
  {
    const stderrWrite = process.stderr.write;
    let captured = '';
    process.stderr.write = function (chunk, ...rest) {
      captured += String(chunk);
      return true;
    };
    let threw = false;
    try {
      const unknown = bridge.__totally_unknown_method__;
      const returned = bridge.__totally_unknown_method__('x', 1);
      returned.foo.bar();
      String(returned);
      JSON.stringify(returned);
      void unknown;
    } catch (_) {
      threw = true;
    }
    process.stderr.write = stderrWrite;
    check(!threw, 'accès/appel arbitraire au Proxy ne lève pas');
    check(captured.includes('BRIDGE_ACCESS __totally_unknown_method__'), 'BRIDGE_ACCESS journalisé sur stderr', captured.split('\n')[0]);
    let awaited;
    try {
      awaited = await Promise.resolve(bridge.__totally_unknown_method__('y'));
    } catch (_) {
      awaited = 'threw';
    }
    check(awaited === undefined, 'valeur de repli compatible await (résout undefined)');

    const failures = [];
    for (const name of bridge.__apiNames()) {
      try {
        const value = bridge[name];
        if (typeof value === 'function') {
          const r = value();
          if (r && typeof r.then === 'function' && typeof r.catch === 'function') await r;
        }
      } catch (err) {
        failures.push(`${name}: ${err.message}`);
      }
    }
    check(failures.length === 0, 'toutes les méthodes connues appelables sans lever', failures.slice(0, 5).join('; '));
  }

  console.log('\n== implémentations Linux');
  {
    let info = null;
    let threw = false;
    try {
      info = bridge.GetSystemInfo();
    } catch (_) {
      threw = true;
    }
    check(!threw && info && typeof info === 'object', 'GetSystemInfo renvoie un objet');
    check(info && typeof info.Model === 'string' && info.Model.length > 0, 'GetSystemInfo.Model non vide', info && info.Model);
    check(info && typeof info.UUID === 'string' && typeof info.Serial === 'string', 'GetSystemInfo UUID/Serial sont des chaînes');
    check(bridge.isSupportedWindows() === false, 'isSupportedWindows() === false');

    const power = bridge.GetSystemPowerInfo();
    check(power && typeof power.hasBattery === 'boolean' && typeof power.isCharging === 'number' && typeof power.percent === 'number',
      'GetSystemPowerInfo() : {hasBattery, isCharging, percent}');

    check(typeof bridge.wifiInformation() === 'string', 'wifiInformation() renvoie une chaîne');
    const none = bridge.find_processes_by_name('__neon_bridge_no_such_process__');
    check(Array.isArray(none) && none.length === 0, 'find_processes_by_name() renvoie un tableau');
    check(Array.isArray(bridge.find_processes_by_name('node')), 'find_processes_by_name("node") renvoie un tableau');
    const free = bridge.get_volume_free_space('/');
    check(free && typeof free.free === 'number' && free.free >= 0 && typeof free.total === 'number', 'get_volume_free_space("/") : {free,total}', JSON.stringify(free));

    const regKey = 'HKEY_CURRENT_USER\\Software\\OConnect';
    check(bridge.WriteRegistry(regKey, 'deviceClientId', 'TESTID-42') === true, 'WriteRegistry() écrit dans le JSON');
    check(bridge.ReadRegistry(regKey, 'deviceClientId') === 'TESTID-42', 'ReadRegistry() relit la valeur JSON');
    check(Array.isArray(bridge.EnumerateRegistrySubkeys(regKey)), 'EnumerateRegistrySubkeys() renvoie un tableau');
    bridge.WriteRegistry('HKEY_LOCAL_MACHINE\\SOFTWARE\\OConnectPackages', 'Fake.Pkg', 'x');
    const subs = bridge.EnumerateRegistrySubkeys('HKEY_LOCAL_MACHINE\\SOFTWARE\\OConnectPackages');
    check(subs.includes('Fake.Pkg'), 'EnumerateRegistrySubkeys relit les sous-clés', JSON.stringify(subs));
    const guid = bridge.ReadRegistry('HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Cryptography', 'MachineGuid');
    check(typeof guid === 'string' && (guid.length > 0 || !fs.existsSync('/etc/machine-id')), 'MachineGuid lit /etc/machine-id', guid);

    const qs = bridge.QueryServiceStatus('O+Connect Service');
    check(qs && qs.state === 'running', 'QueryServiceStatus() -> state=running');
    check(bridge.ShellExecuteEx('sc.exe', '', '', 'runas', false) === -1223, 'ShellExecuteEx() -> -1223 (annulé)');
    check(bridge.StartMonitorPackagesRegistry('HKLM\\x', () => {}) === true, 'StartMonitorPackagesRegistry() -> true');
    check(bridge.StopMonitorPackagesRegistry() === true, 'StopMonitorPackagesRegistry() -> true');
    check(bridge.DeleteCurrentUserRegistAutoRun('/x') === true, 'DeleteCurrentUserRegistAutoRun() -> true');

    process.env.NEON_BRIDGE_NOTIFY_BACKEND = 'gdbus';
    check(bridge.notificationRegisterCallback(() => {}) === true, 'notificationRegisterCallback() enregistre le callback');

    const perm = new Promise((resolve, reject) => {
      const t = setTimeout(() => reject(new Error('timeout requestNotificationPermission')), 1000);
      bridge.requestNotificationPermission((v) => {
        clearTimeout(t);
        resolve(v);
      });
    });
    check(await perm === true, 'requestNotificationPermission(cb) -> cb(true)');
    const permRt = new Promise((resolve, reject) => {
      const t = setTimeout(() => reject(new Error('timeout requestNotificationPermissionRealtime')), 1000);
      bridge.requestNotificationPermissionRealtime((v) => {
        clearTimeout(t);
        resolve(v);
      });
    });
    check(await permRt === true, 'requestNotificationPermissionRealtime(cb) -> cb(true)');
    const center = bridge.openNotificationCenter();
    check(center && typeof center.then === 'function', 'openNotificationCenter() renvoie une Promise');
    check(typeof (await center) === 'string', 'openNotificationCenter() résout une chaîne');

    const netPerm = new Promise((resolve, reject) => {
      const t = setTimeout(() => reject(new Error('timeout registerNetworkPermissionCallback')), 1000);
      bridge.registerNetworkPermissionCallback((v) => {
        clearTimeout(t);
        resolve(v);
      });
    });
    check(await netPerm === true, 'registerNetworkPermissionCallback(cb) -> cb(true)');
    let checkNet = null;
    bridge.registerNetworkPermissionCallback((v) => {
      checkNet = v;
    });
    check(bridge.checkLocalNetwork() === true, 'checkLocalNetwork() -> true');
    await delay(60);
    check(checkNet === true, 'checkLocalNetwork() notifie le callback');

    check(bridge.getAgentState() === 'disconnected', 'getAgentState() initial -> "disconnected"');
    check(bridge.registerAgentCallback(() => {}, () => {}, () => {}) === true, 'registerAgentCallback() enregistre les callbacks');
    check(bridge.createAgent() === true && bridge.reSetAgent() === true, 'createAgent()/reSetAgent() -> true');
    check(bridge.sendMsg('{}') === true, 'sendMsg() journalisé et accepté');
    check(await bridge.uploadLoggerFile('fid', 'feedback', 'ota') === true, 'uploadLoggerFile() résout true');
    check(bridge.initLog('/tmp') === true, 'initLog() -> true');

    check(typeof bridge.getSystemVolume() === 'number', 'getSystemVolume() renvoie un nombre');
    check(typeof bridge.getSystemMute() === 'boolean', 'getSystemMute() renvoie un booléen');
    check(Array.isArray(bridge.listAudioDevices()), 'listAudioDevices() renvoie un tableau');
    check(bridge.storeVolumeSnapshot() === true && bridge.restoreVolumeSnapshot() === true, 'snapshot volume stocké/restauré');
    check(bridge.play_mp3('/tmp/__no_such_audio__.mp3') === false, 'play_mp3(fichier absent) -> false sans lever');

    check(JSON.parse(bridge.getClipboardCopyFilePaths()).filename === '', 'getClipboardCopyFilePaths() JSON officiel');
    check(bridge.initclipboard() === true && bridge.stopClipboardListening() === true, 'initclipboard()/stopClipboardListening() -> true');
    const wall = bridge.getDesktopWallpaper();
    check(wall && typeof wall.code === 'number', 'getDesktopWallpaper() -> {code,data}');
    check((await bridge.hasUnreadNotification()) === 'false', 'hasUnreadNotification() -> "false" (Promise)');
  }

  console.log('\n== notifications natives (D-Bus dry-run)');
  {
    clearDryLog();
    process.env.NEON_BRIDGE_NOTIFY_BACKEND = 'gdbus';
    const payload = JSON.stringify({
      key: 'k1',
      headerView: { label: 'O+ Connect' },
      contractedChild: { contractedTitle: 'Titre', contractedContent: 'Corps' },
    });
    check(bridge.notificationShowToast(0, payload) === true, 'notificationShowToast(Common) -> true');
    check((await bridge.hasUnreadNotification()) === 'true', 'hasUnreadNotification -> "true" quand une notif est active');
    let notify = readDryLog().find((e) => path.basename(e.cmd) === 'gdbus' && e.args.includes('org.freedesktop.Notifications.Notify'));
    check(!!notify, 'gdbus Notify appelé (dry-run)');
    if (notify) {
      const joined = notify.args.join(' ');
      const dd = notify.args.indexOf('--');
      const pos = dd >= 0 ? notify.args.slice(dd + 1) : [];
      check(dd >= 0 && pos.length === 8 && pos[0] === "'O+ Connect'", 'gdbus Notify: positionnels après -- (app..expire)', dd >= 0 ? pos.join(' ') : 'pas de --');
      check(pos[1] === '0', '1er Notify: replaces_id=0');
      check(pos[7] === '-1', 'gdbus Notify: expire_timeout=-1 (int32) passé après -- (pas d\'option)', pos[7]);
      check(pos.filter((a) => a.startsWith('-') && a !== '-1').length === 0, 'gdbus Notify: aucun positionnel en -x ambigu');
      check(joined.includes("'O+ Connect'") && joined.includes('Titre') && joined.includes("'Corps'"), 'gdbus Notify: app/titre/corps corrects');
      check(joined.includes("{'urgency': <byte 1>}"), 'gdbus Notify: urgency normale <byte 1>');
    }
    clearDryLog();
    check(bridge.notificationShowToast(0, payload) === true, '2e notificationShowToast même clé -> remplacement');
    notify = readDryLog().find((e) => path.basename(e.cmd) === 'gdbus' && e.args.some((a) => String(a).endsWith('.Notify')));
    const ddReplace = notify ? notify.args.indexOf('--') : -1;
    const replaceIdArg = ddReplace >= 0 ? notify.args[ddReplace + 2] : undefined;
    check(!!notify && ddReplace >= 0 && /^\d+$/.test(replaceIdArg) && replaceIdArg !== '0', 'remplacement: replaces_id renseigné', replaceIdArg);

    clearDryLog();
    check(bridge.notificationSilentShowToast(0, JSON.stringify({ key: 'k2', title: 'S', body: 'silent' })) === true, 'notificationSilentShowToast -> true');
    notify = readDryLog().find((e) => path.basename(e.cmd) === 'gdbus' && e.args.some((a) => String(a).endsWith('.Notify')));
    check(notify && notify.args.join(' ').includes("{'urgency': <byte 0>}"), 'silent: urgency basse <byte 0>');

    clearDryLog();
    check(bridge.notificationDeleteToast('k1') === true, 'notificationDeleteToast(k1) -> true');
    check(readDryLog().some((e) => path.basename(e.cmd) === 'gdbus' && e.args.some((a) => String(a).endsWith('.CloseNotification'))), 'suppression: gdbus CloseNotification appelé');
    clearDryLog();
    check(bridge.removeSingleNotification('k2') === true, 'removeSingleNotification(k2) -> true');
    check(readDryLog().some((e) => e.args.some((a) => String(a).endsWith('.CloseNotification'))), 'removeSingleNotification -> CloseNotification');
    check((await bridge.hasUnreadNotification()) === 'false', 'hasUnreadNotification -> "false" après suppression');

    clearDryLog();
    check(bridge.openNotificationPerferences() === true, 'openNotificationPerferences() -> true');
    check(readDryLog().some((e) => path.basename(e.cmd) === 'gnome-control-center' && e.args.includes('notifications')), 'openNotificationPerferences: gnome-control-center notifications');
    check((await bridge.openNotificationCenter()) === 'success', 'openNotificationCenter() -> "success" (backend présent)');

    clearDryLog();
    process.env.NEON_BRIDGE_NOTIFY_BACKEND = 'notify-send';
    check(bridge.notificationSilentShowToast(0, JSON.stringify({ key: 'kns', title: 'NS', body: 'corps ns' })) === true, 'fallback notify-send: showToast -> true');
    const ns = readDryLog().find((e) => path.basename(e.cmd) === 'notify-send');
    check(!!ns, 'fallback notify-send appelé');
    if (ns) {
      const a = ns.args;
      check(a.includes('-p') && a.includes('-a') && a.includes('O+ Connect') && a.includes('-u') && a.includes('low') && a.includes('NS') && a.includes('corps ns'),
        'notify-send: args -p -a -u low titre corps', a.join(' '));
    }
    check(bridge.notificationDeleteToast('kns') === true, 'notify-send: delete -> true');

    process.env.NEON_BRIDGE_NOTIFY_BACKEND = 'gdbus';
    clearDryLog();
    bridge.appNotificationMessage(JSON.stringify({ key: 'appt1', title: 'A', body: 'B', timeout: 3000 }), () => {});
    let alog = readDryLog().find((e) => e.args.some((a) => String(a).endsWith('.Notify')));
    let apos = alog && alog.args.indexOf('--') >= 0 ? alog.args.slice(alog.args.indexOf('--') + 1) : [];
    check(apos[7] === '3000', 'app timeout: expire_timeout=3000 (int32)', apos[7]);
    clearDryLog();
    bridge.appNotificationMessage(JSON.stringify({ key: 'appt2', title: 'A', body: 'B', timeout: -5 }), () => {});
    alog = readDryLog().find((e) => e.args.some((a) => String(a).endsWith('.Notify')));
    apos = alog && alog.args.indexOf('--') >= 0 ? alog.args.slice(alog.args.indexOf('--') + 1) : [];
    check(apos[7] === '-1', 'app timeout négatif: normalisé à -1', apos[7]);
    clearDryLog();
    bridge.appNotificationMessage(JSON.stringify({ key: 'appt3', title: 'A', body: 'B', timeout: 4e9 }), () => {});
    alog = readDryLog().find((e) => e.args.some((a) => String(a).endsWith('.Notify')));
    apos = alog && alog.args.indexOf('--') >= 0 ? alog.args.slice(alog.args.indexOf('--') + 1) : [];
    check(apos[7] === '2147483647', 'app timeout > INT32_MAX: borné à 2147483647', apos[7]);
    bridge.clearAllNotification();

    process.env.NEON_BRIDGE_NOTIFY_BACKEND = 'none';
    check(bridge.notificationShowToast(0, JSON.stringify({ key: 'none', title: 'x', body: 'y' })) === false, 'backend absent: showToast -> false');
    const permNone = await new Promise((resolve) => bridge.requestNotificationPermission(resolve));
    check(permNone === false, 'backend absent: requestNotificationPermission -> cb(false)');
    check((await bridge.openNotificationCenter()) === 'error', 'backend absent: openNotificationCenter -> "error"');
    process.env.NEON_BRIDGE_NOTIFY_BACKEND = 'gdbus';
  }

  console.log('\n== notifications callbacks (action/fermeture)');
  {
    process.env.NEON_BRIDGE_NOTIFY_BACKEND = 'gdbus';
    let globalEvents = [];
    check(bridge.notificationRegisterCallback((raw) => globalEvents.push(JSON.parse(raw))) === true, 'notificationRegisterCallback(cb)');
    check(bridge.notificationShowToast(0, JSON.stringify({ key: 'kcb', contractedChild: { contractedTitle: 'T', contractedContent: 'C' } })) === true, 'toast kcb créé');
    check(linuxShim._notifyActiveKeys().includes('kcb'), 'toast kcb enregistré actif');
    check(linuxShim._notifySimulateAction('kcb', 'default') === true, 'simulation clic default');
    await delay(20);
    const clickEv = globalEvents.find((e) => e.ActionType === 'click' && e.key === 'kcb');
    check(!!clickEv && clickEv.NotificationType === 0, 'callback global: {NotificationType:0, ActionType:"click", key:"kcb"}', JSON.stringify(clickEv));

    globalEvents = [];
    bridge.notificationShowToast(0, JSON.stringify({ key: 'kcb2', title: 'T', body: 'C' }));
    linuxShim._notifySimulateClose('kcb2', 2);
    await delay(20);
    check(globalEvents.some((e) => e.ActionType === 'close' && e.key === 'kcb2'), 'callback global: fermeture utilisateur -> ActionType close');

    const verEvents = [];
    clearDryLog();
    const verPayload = { verification_code: '123456', message_title: 'SMS', sms_content: 'Code 123456', copyVerificationCode: 'Copier', appName: 'Messages' };
    check(bridge.createVerificationCodenotification(JSON.stringify(verPayload), (raw) => verEvents.push(JSON.parse(raw))) === true, 'createVerificationCodenotification -> true');
    const vlog = readDryLog().find((e) => e.args.some((a) => String(a).endsWith('.Notify')));
    const vdd = vlog ? vlog.args.indexOf('--') : -1;
    const vpos = vdd >= 0 ? vlog.args.slice(vdd + 1) : [];
    check(!!vlog && vdd >= 0 && vpos[5].includes("'default'") && vpos[5].includes("'copy'"), 'verification: actions default+copy dans Notify', vpos[5]);
    check(vpos[3].includes('SMS') && vpos[4].includes('123456'), 'verification: titre SMS et code dans le corps');
    linuxShim._notifySimulateAction('123456', 'copy');
    await delay(20);
    check(verEvents.some((e) => e.event === 'action' && e.index === 0), 'verification cb: {event:"action", index:0}', JSON.stringify(verEvents));

    const callEvents = [];
    const callPayload = { id: 'call1', callerDisplayName: 'Alice', number: '+33600000000', hangUptxt: 'Raccrocher', smsReply: 'Répondre', sms_reply_list: JSON.stringify(['Oui', 'Plus tard']) };
    check(bridge.createIncallNotification(JSON.stringify(callPayload), (raw) => callEvents.push(JSON.parse(raw))) === true, 'createIncallNotification -> true');
    linuxShim._notifySimulateAction('call1', 'hangup');
    await delay(20);
    check(callEvents.some((e) => e.event === 'hangup'), 'incall cb: {event:"hangup"}', JSON.stringify(callEvents));
    callEvents.length = 0;
    bridge.createIncallNotification(JSON.stringify(callPayload), (raw) => callEvents.push(JSON.parse(raw)));
    linuxShim._notifySimulateAction('call1', 'reply1');
    await delay(20);
    check(callEvents.some((e) => e.event === 'reply' && e.index === 1), 'incall cb: {event:"reply", index:1}', JSON.stringify(callEvents));

    const appEvents = [];
    check(bridge.appNotificationMessage(JSON.stringify({ key: 'app1', title: 'Connexion', body: 'USB', buttonText: 'Connecter' }), (raw) => appEvents.push(JSON.parse(raw))) === true, 'appNotificationMessage -> true');
    linuxShim._notifySimulateAction('app1', 'action');
    await delay(20);
    check(appEvents.some((e) => e.event === 'action'), 'app cb: {event:"action"} sur bouton');
    appEvents.length = 0;
    bridge.appNotificationMessage(JSON.stringify({ key: 'app2', title: 'X', body: 'Y' }), (raw) => appEvents.push(JSON.parse(raw)));
    linuxShim._notifySimulateClose('app2', 2);
    await delay(20);
    check(appEvents.some((e) => e.event === 'close'), 'app cb: {event:"close"} sur fermeture');
    bridge.clearAllNotification();
    bridge.notificationRegisterCallback(null);
  }

  console.log('\n== presse-papiers réel (dry-run)');
  {
    process.env.NEON_BRIDGE_CLIPBOARD_BACKEND = 'x11';
    process.env.NEON_BRIDGE_DRY_RUN_CLIPBOARD_TEXT = 'initial';
    process.env.NEON_BRIDGE_CLIPBOARD_SOURCE = 'windows';
    clearDryLog();
    check(bridge.initclipboard() === true, 'initclipboard() -> true');
    const clipEvents = [];
    check(bridge.startClipboardListening((raw) => clipEvents.push(raw)) === true, 'startClipboardListening(cb) -> true (x11)');
    check(readDryLog().some((e) => path.basename(e.cmd) === 'xclip' && e.args.includes('-selection') && e.args.includes('clipboard') && e.args.includes('-o')), 'x11: lecture xclip -selection clipboard -o');
    await delay(80);
    check(clipEvents.length === 0, 'aucun événement pour le contenu initial (amorçage)');
    process.env.NEON_BRIDGE_DRY_RUN_CLIPBOARD_TEXT = 'nouveau texte';
    await waitFor(() => clipEvents.length >= 1, 2000, 'clipboard event');
    const bean = JSON.parse(clipEvents[0]);
    check(bean.crossdeviceClipboardVersion === '1000' && bean.source === 'windows' && bean.data && bean.data.text
      && bean.data.text.content === 'nouveau texte' && bean.data.text.encoding === 'utf-8',
      'callback clipboard: ClipboardBean JSON (version/source/text.content/encoding)', clipEvents[0]);
    await delay(80);
    check(clipEvents.length === 1, 'pas de doublon tant que le texte ne change pas');

    clearDryLog();
    const phoneBean = JSON.stringify({ crossdeviceClipboardVersion: '1000', source: 'phone', data: { text: { content: 'depuis-telephone', encoding: 'utf-8' } } });
    check(bridge.setClipboardData(phoneBean) === true, 'setClipboardData(ClipboardBean) -> true');
    check(readDryLog().some((e) => path.basename(e.cmd) === 'xclip' && e.args.includes('-selection') && e.args.includes('clipboard')), 'setClipboardData: xclip -selection clipboard');
    process.env.NEON_BRIDGE_DRY_RUN_CLIPBOARD_TEXT = 'depuis-telephone';
    await delay(80);
    check(clipEvents.length === 1, 'anti-écho: pas de callback pour le texte écrit par le PC');
    process.env.NEON_BRIDGE_DRY_RUN_CLIPBOARD_TEXT = 'encore-autre';
    await waitFor(() => clipEvents.length >= 2, 2000, 'clipboard event 2');
    check(JSON.parse(clipEvents[1]).data.text.content === 'encore-autre', 'nouvel événement après changement réel');
    check(bridge.stopClipboardListening() === true, 'stopClipboardListening() -> true');
    await delay(60);
    const afterStop = clipEvents.length;
    process.env.NEON_BRIDGE_DRY_RUN_CLIPBOARD_TEXT = 'apres-stop';
    await delay(80);
    check(clipEvents.length === afterStop, 'plus aucun callback après stopClipboardListening');

    process.env.NEON_BRIDGE_CLIPBOARD_BACKEND = 'wayland';
    process.env.NEON_BRIDGE_DRY_RUN_CLIPBOARD_TEXT = 'wayland-init';
    clearDryLog();
    check(bridge.startClipboardListening(() => {}) === true, 'startClipboardListening -> true (wayland)');
    const wlWatch = readDryLog().find((e) => path.basename(e.cmd) === 'wl-paste' && e.args.includes('--watch'));
    check(!!wlWatch && wlWatch.args.includes('--type') && wlWatch.args.includes('text') && wlWatch.args.join(' ').includes('base64 -w0'),
      'wayland: wl-paste --type text --watch sh -c base64', wlWatch && wlWatch.args.join(' '));
    bridge.stopClipboardListening();

    process.env.NEON_BRIDGE_CLIPBOARD_BACKEND = 'x11';
    process.env.NEON_BRIDGE_DRY_RUN_URI_LIST = 'file:///tmp/a%20b.txt\nfile:///home/x/c.bin\ncopy\n';
    clearDryLog();
    const paths = JSON.parse(bridge.getClipboardCopyFilePaths());
    check(paths.filename === '/tmp/a b.txt;/home/x/c.bin', 'getClipboardCopyFilePaths: file:// URI list -> chemins ;', paths.filename);
    check(readDryLog().some((e) => path.basename(e.cmd) === 'xclip' && e.args.includes('text/uri-list')), 'getClipboardCopyFilePaths: xclip -t text/uri-list');
    delete process.env.NEON_BRIDGE_DRY_RUN_URI_LIST;
    delete process.env.NEON_BRIDGE_DRY_RUN_CLIPBOARD_TEXT;
    delete process.env.NEON_BRIDGE_CLIPBOARD_BACKEND;
    delete process.env.NEON_BRIDGE_CLIPBOARD_SOURCE;
  }

  console.log('\n== agent (état + callbacks)');
  {
    check(bridge.getAgentState() === 'disconnected', 'agent initial: disconnected');
    const pConnect = once(2000, 'agent onConnect');
    const pDisconnect = once(2000, 'agent onDisconnect');
    check(bridge.registerAgentCallback((id) => pConnect.push(id), (id) => pDisconnect.push(id), () => {}) === true, 'registerAgentCallback(onConnect,onDisconnect,onMsg)');
    check(bridge.createAgent() === true, 'createAgent() -> true');
    check(bridge.getAgentState() === 'disconnected', 'createAgent sans connectAgent: disconnected');
    check(bridge.connectAgent('DEVICE1', 8, '192.168.42.10') === true, 'connectAgent(device, channel, address) -> true');
    check(bridge.getAgentState() === 'connected', 'getAgentState() -> "connected" après connectAgent');
    check(await pConnect.promise === 'DEVICE1', 'callback onConnect(deviceId) appelé');
    check(bridge.reSetAgent() === true, 'reSetAgent() -> true');
    check(bridge.getAgentState() === 'disconnected', 'reSetAgent() -> disconnected');
    check(await pDisconnect.promise === 'DEVICE1', 'callback onDisconnect(deviceId) appelé');
    bridge.connectAgent('DEVICE2', 8, '10.0.0.2');
    const late = once(2000, 'agent replay onConnect');
    bridge.registerAgentCallback((id) => late.push(id));
    check(await late.promise === 'DEVICE2', 'registerAgentCallback rejoue onConnect si déjà connecté');
    bridge.reSetAgent();
    check(bridge.connectAgent('', 8, 'x') === false, 'connectAgent(device vide) -> false');
  }

  console.log('\n== événements cast');
  const cast = new TestServer(castSock);
  await cast.listen();
  {
    const got = once(5000, 'cast_callback');
    const handle = bridge.subscribeCast('cast_callback', (payload) => got.push(payload));
    check(handle === true, 'subscribeCast() accepté');
    await waitFor(() => cast.clients.size > 0, 5000, 'connexion socket cast');
    cast.broadcast({ event: 'onCastSuccess', msg: JSON.stringify({ component: null }) });
    const payload = await got.promise;
    check(typeof payload === 'string', 'cast cb reçoit une chaîne');
    const outer = JSON.parse(payload);
    check(outer.event === 'onCastSuccess', 'cast: outer.event === onCastSuccess');
    const body = JSON.parse(outer.msg);
    check(body && body.component === null, 'cast: double JSON.parse de msg');

    const gotQuality = once(5000, 'onImageQualityChanged');
    bridge.subscribeCast('cast_callback', (p) => {
      try {
        const o = JSON.parse(p);
        if (o.event === 'onImageQualityChanged') gotQuality.push(o);
      } catch (_) {}
    });
    cast.broadcast({ event: 'onImageQualityChanged', msg: '1080' });
    const q = await gotQuality.promise;
    check(q.msg === '1080', 'cast: onImageQualityChanged msg brut conservé');
  }

  console.log('\n== événements dsp');
  let dsp = new TestServer(dspSock);
  await dsp.listen();
  {
    const gotDatabus = once(5000, 'databus_callback');
    bridge.subscribe('databus_callback', (p) => gotDatabus.push(p));
    await waitFor(() => dsp.clients.size > 0, 5000, 'connexion socket dsp');
    const inner = {
      event: 'on_topic_received',
      topic_name: 'Oplus_MacConnect',
      topic_message: JSON.stringify({ key: 'batteryInfo', value: JSON.stringify({ batteryLevel: 77, batteryCharging: 1 }) }),
    };
    dsp.broadcast({ event: 'databus_callback', msg: JSON.stringify(inner) });
    const p = await gotDatabus.promise;
    const parsed = JSON.parse(p);
    check(parsed.event === 'on_topic_received' && parsed.topic_name === 'Oplus_MacConnect', 'databus: enveloppe déballée vers {event:on_topic_received,…}');
    const topicMsg = JSON.parse(parsed.topic_message);
    check(topicMsg.key === 'batteryInfo' && JSON.parse(topicMsg.value).batteryLevel === 77, 'databus: topic_message double-encodé parseable');

    const gotDatabus2 = once(5000, 'databus_callback engine');
    bridge.subscribe('databus_callback', (v) => gotDatabus2.push(v));
    dsp.broadcast({ event: 'databus_callback', msg: JSON.stringify({ topic: 'Oplus_MacConnect', msg: JSON.stringify({ key: 'apInfo', value: 'x' }) }) });
    const p2 = JSON.parse(await gotDatabus2.promise);
    check(p2.event === 'on_topic_received' && p2.topic_name === 'Oplus_MacConnect' && typeof p2.topic_message === 'string',
      'databus: forme {topic,msg} normalisée en on_topic_received');

    const gotDatabus3 = once(5000, 'databus_callback inner event');
    bridge.subscribe('databus_callback', (v) => gotDatabus3.push(v));
    dsp.broadcast({ event: 'on_topic_received', msg: JSON.stringify({ topic_name: 'T', topic_message: '{"key":"x"}' }) });
    const p3 = JSON.parse(await gotDatabus3.promise);
    check(p3.event === 'on_topic_received' && p3.topic_name === 'T', 'databus: événement interne routé et normalisé');

    const gotConnect = once(5000, 'connect_callback');
    bridge.subscribe('connect_callback', (v) => gotConnect.push(v));
    const connectData = { device_id: 'AA0000000003', device_name: 'OnePlus',
      device_type: 1, device_address: '192.168.42.10', is_same_account: false,
      connect_type: 8, lan_ip: '192.168.42.10' };
    dsp.broadcast({ event: 'connect_callback', msg: JSON.stringify({ event: 'onConnected', data: connectData }) });
    const connectRaw = await gotConnect.promise;
    const connectObj = JSON.parse(connectRaw);
    check(typeof connectRaw === 'string' && connectObj.event === 'onConnected'
      && connectObj.data && connectObj.data.device_id === 'AA0000000003'
      && connectObj.data.device_address === '192.168.42.10'
      && connectObj.data.connect_type === 8,
      'connect_callback: chaîne JSON {event:onConnected, data} livrée au main');

    const gotAgent = once(5000, 'onAgentFound');
    bridge.subscribe('onAgentFound', (v) => gotAgent.push(v));
    dsp.broadcast({ event: 'onAgentFound', msg: JSON.stringify({ deviceId: 'ABC123', deviceName: 'Phone', deviceType: 10, ip: '10.0.0.5', isSameAccount: true }) });
    const ag = JSON.parse(await gotAgent.promise);
    check(ag.protcol_device_id === 'ABC123' && ag.device_name === 'Phone' && ag.connect_address === '10.0.0.5' && ag.is_same_account === true && ag.device_type === 10,
      'onAgentFound: device normalisé pour le renderer (protcol_device_id/…)');

    const gotAgentAlias = once(5000, 'onAgentFound alias');
    bridge.subscribe('onAgentFound', (v) => gotAgentAlias.push(v));
    dsp.broadcast({ event: 'agent_found', msg: JSON.stringify({ deviceId: 'ALIAS1', deviceName: 'AliasPhone', ip: '1.2.3.4', isSameAccount: false, deviceType: 3 }) });
    const aliasDev = JSON.parse(await gotAgentAlias.promise);
    check(aliasDev.protcol_device_id === 'ALIAS1' && aliasDev.device_name === 'AliasPhone' && aliasDev.connect_address === '1.2.3.4',
      'onAgentFound: alias moteur agent_found normalisé');

    const gotAccount = once(5000, 'account_status');
    bridge.subscribe('account_status', (v) => gotAccount.push(v));
    await waitFor(() => dsp.clients.size > 0, 5000, 'socket dsp pour ligne fragmentée');
    const dspSockForChunks = Array.from(dsp.clients)[0];
    const accountLine = JSON.stringify({ event: 'account_status', msg: JSON.stringify({ status: 'invalid' }) }) + '\r\n';
    dspSockForChunks.write(accountLine.slice(0, 15));
    await delay(20);
    dspSockForChunks.write(accountLine.slice(15));
    const acc = JSON.parse(await gotAccount.promise);
    check(acc.status === 'invalid', 'dsp: ligne fragmentée (CRLF) reconstituée');

    const gotLost = once(5000, 'onAgentLost');
    bridge.subscribe('onAgentLost', (v) => gotLost.push(v));
    dsp.broadcast({ event: 'onAgentLost', msg: JSON.stringify({ deviceId: 'ABC123' }) });
    const lost = JSON.parse(await gotLost.promise);
    check(lost.protcol_device_id === 'ABC123', 'onAgentLost: protcol_device_id présent');

    const gotBind = once(5000, 'bind_service');
    bridge.subscribe('bind_service', (v) => gotBind.push(v));
    dsp.broadcast({ event: 'bind_service', msg: JSON.stringify({ status: 'service_connected' }) });
    check(JSON.parse(await gotBind.promise).status === 'service_connected', 'bind_service: {status}');

    const gotNet = once(5000, 'onNetworkChange');
    bridge.subscribe('onNetworkChange', (v) => gotNet.push(v));
    dsp.broadcast({ event: 'onNetworkChange', msg: JSON.stringify({ network_status: 'Connected' }) });
    check(JSON.parse(await gotNet.promise).network_status === 'Connected', 'onNetworkChange: {network_status}');

    const gotPeer = once(5000, 'onPeerDeviceInfoChanged');
    bridge.subscribe('onPeerDeviceInfoChanged', (v) => gotPeer.push(v));
    dsp.broadcast({ event: 'onPeerDeviceInfoChanged', msg: JSON.stringify({ batteryLevel: 55, batteryCharging: 1 }) });
    const peer = JSON.parse(await gotPeer.promise);
    check(JSON.parse(peer.batteryInfo).batteryLevel === 55, 'onPeerDeviceInfoChanged: batteryInfo JSON en chaîne');

    const cpValues = [];
    bridge.subscribe('child_process_callback', (v) => cpValues.push(v));
    dsp.broadcast({ event: 'child_process_callback', msg: JSON.stringify({ event: 'OnChildProcessExit', data: { status: 1, pid: 42 } }) });
    dsp.broadcast(JSON.stringify({ event: 'OnChildProcessExit', data: { status: 0, pid: 7 } }));
    await waitFor(() => cpValues.length >= 2, 5000, 'child_process_callback x2');
    const cp1 = JSON.parse(cpValues[0]);
    const cp2 = JSON.parse(cpValues[1]);
    check(cp1.event === 'OnChildProcessExit' && cp1.data.pid === 42, 'child_process_callback: enveloppe {event,msg} déballée');
    check(cp2.event === 'OnChildProcessExit' && cp2.data.status === 0 && cp2.data.pid === 7, 'child_process_callback: forme non double-encodée conservée');

    const gotLog1 = once(5000, 'onLogBroadcast #1');
    let logValues = [];
    bridge.subscribe('onLogBroadcast', (v) => {
      logValues.push(v);
      if (logValues.length === 1) gotLog1.push(v);
    });
    dsp.broadcast({ event: 'onLogBroadcast', msg: JSON.stringify({ randomid: 'first' }) });
    check(JSON.parse(await gotLog1.promise).randomid === 'first', 'onLogBroadcast: avant reconnexion');

    console.log('\n== reconnexion + ré-abonnement');
    await dsp.close();
    const dsp2 = new TestServer(dspSock);
    dsp2.onConnect = (sock) => {
      setTimeout(() => {
        try {
          sock.write(JSON.stringify({ event: 'onLogBroadcast', msg: JSON.stringify({ randomid: 'second' }) }) + '\n');
        } catch (_) {}
      }, 20);
    };
    await dsp2.listen();
    await waitFor(() => logValues.length >= 2, 8000, 'événement après reconnexion');
    check(JSON.parse(logValues[1]).randomid === 'second', 'reconnexion: abonnement rejoué sans ré-enregistrer le callback');
    dsp = dsp2;

    const gotBind2 = once(5000, 'bind_service after reconnect');
    bridge.subscribe('bind_service', (v) => {
      if (JSON.parse(v).status === 'service_connected_again') gotBind2.push(v);
    });
    await waitFor(() => dsp.clients.size > 0, 5000, 'socket dsp après reconnexion');
    dsp.broadcast({ event: 'bind_service', msg: JSON.stringify({ status: 'service_connected_again' }) });
    check(JSON.parse(await gotBind2.promise).status === 'service_connected_again', 'nouvel abonnement opérationnel après reconnexion');
  }

  console.log('\n== sockets ex/rc/rcui absents (tolérance)');
  {
    let threw = false;
    try {
      bridge.subscribeEx('ex_callback', () => {});
      bridge.subscribeRc('remote_control_callback', () => {});
      bridge.subscribeRcUi('privacy_screen_callback', () => {});
    } catch (_) {
      threw = true;
    }
    await delay(300);
    check(!threw, 'subscribeEx/subscribeRc/subscribeRcUi sur socket absent ne lèvent pas');
    check(bridge.unsubscribeEx('ex_callback') === true && bridge.unsubscribeRc('remote_control_callback') === true && bridge.unsubscribeRcUi('privacy_screen_callback') === true,
      'unsubscribe* correspondants');
    check(bridge.subscribe('', null) === false && bridge.subscribeCast('cast_callback', null) === false, 'arguments invalides -> false sans lever');
  }

  console.log('\n== serveur HTTP local de miniatures (T35)');
  let imgPath = '';
  {
    const pngBytes = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==', 'base64');
    imgPath = path.join(tmpBase, 'photo.png');
    fs.mkdirSync(tmpBase, { recursive: true });
    fs.writeFileSync(imgPath, pngBytes);
    const videoPath = path.join(tmpBase, 'clip.mp4');
    fs.writeFileSync(videoPath, Buffer.from('not-a-real-video'));
    const txtPath = path.join(tmpBase, 'notes.txt');
    fs.writeFileSync(txtPath, 'hello');

    const info = await linuxShim._startThumbnailServer();
    check(info && info.port > 0 && info.host === '127.0.0.1', 'serveur miniatures lié 127.0.0.1 port éphémère', info && info.port);
    check(linuxShim._thumbnailPort() === info.port, 'port du serveur miniatures exposé');
    check(thumbnails.decodeBase64Path(Buffer.from('home/u/test.png', 'utf8').toString('base64')) === 'home/u/test.png',
      'decodeBase64Path: base64 standard du renderer');
    check(thumbnails.decodeBase64Path(b64url('/home/u/test.png')) === '/home/u/test.png',
      'decodeBase64Path: base64url (?path=)');

    const b64NoLead = Buffer.from(imgPath.slice(1), 'utf8').toString('base64');
    const r1 = await httpRequestLocal(info.port, `/thumbnail/thum/${b64NoLead}`);
    check(r1.status === 200 && r1.body.equals(pngBytes) && /^image\/png/.test(r1.headers['content-type'] || ''),
      'GET /thumbnail/thum/<b64(path sans /)> -> 200 + octets image', `${r1.status} ${r1.headers['content-type']}`);
    const r1b = await httpRequestLocal(info.port, `/thumbnail/file-42/${b64NoLead}`);
    check(r1b.status === 200 && r1b.body.equals(pngBytes), 'GET /thumbnail/<fileId>/<b64> -> 200 (fileId ignoré)', r1b.status);
    const r2 = await httpRequestLocal(info.port, `/thumbnail/?path=${b64url(imgPath)}`);
    check(r2.status === 200 && r2.body.equals(pngBytes), 'GET /thumbnail/?path=<b64url> -> 200', r2.status);
    const r2b = await httpRequestLocal(info.port, `/thumbnail/?path=${b64url(imgPath)}&width=64&height=64`);
    check(r2b.status === 200 && r2b.body.equals(pngBytes), 'GET /thumbnail/?path=…&width=64&height=64 -> 200', r2b.status);
    const rHead = await httpRequestLocal(info.port, `/thumbnail/?path=${b64url(imgPath)}`, 'HEAD');
    check(rHead.status === 200 && rHead.body.length === 0, 'HEAD /thumbnail/?path= -> 200 sans corps', rHead.status);
    const rMiss = await httpRequestLocal(info.port, `/thumbnail/?path=${b64url(path.join(tmpBase, 'absent.png'))}`);
    let missJson = null;
    try { missJson = JSON.parse(rMiss.body.toString('utf8')); } catch (_) {}
    check(rMiss.status === 404 && missJson && missJson.error, 'fichier absent -> 404 JSON propre', rMiss.status);
    const rVid = await httpRequestLocal(info.port, `/thumbnail/thum/${Buffer.from(videoPath.slice(1), 'utf8').toString('base64')}`);
    check(rVid.status === 404, 'vidéo sans vignette (dry-run) -> 404 propre', rVid.status);
    const rTxt = await httpRequestLocal(info.port, `/thumbnail/?path=${b64url(txtPath)}`);
    check(rTxt.status === 404, 'type non média -> 404', rTxt.status);
    const rBad = await httpRequestLocal(info.port, '/thumbnail/?path=%%%');
    check(rBad.status === 400, 'path base64 invalide -> 400', rBad.status);
    const rPost = await httpRequestLocal(info.port, '/thumbnail/?path=' + b64url(imgPath), 'POST');
    check(rPost.status === 405, 'méthode POST refusée -> 405', rPost.status);
    const rOther = await httpRequestLocal(info.port, '/autre');
    check(rOther.status === 404, 'route inconnue -> 404', rOther.status);

    const list = await bridge.fileSearchGetThumbnails({ filePaths: [imgPath, path.join(tmpBase, 'absent.png')], width: 48, height: 48 });
    check(Array.isArray(list) && list.length === 2 && list[0].filePath === imgPath
      && typeof list[0].thumbnailPath === 'string' && list[0].thumbnailPath.length > 0
      && list[1].thumbnailPath === '',
      'fileSearchGetThumbnails: entrée image -> thumbnailPath, absente -> vide', JSON.stringify(list).slice(0, 140));
    let searchThumbCb = null;
    const searchThumbRet = bridge.searchThumbnails(JSON.stringify({ filePaths: [imgPath], width: 32, height: 32 }), (raw) => { searchThumbCb = raw; });
    check(searchThumbRet === true, 'searchThumbnails(paramsJson, cb) -> true');
    await waitFor(() => searchThumbCb !== null, 2000, 'searchThumbnails callback');
    const stParsed = JSON.parse(searchThumbCb);
    check(Array.isArray(stParsed) && stParsed[0].filePath === imgPath && stParsed[0].thumbnailPath, 'searchThumbnails cb: JSON [{filePath, thumbnailPath}]', searchThumbCb.slice(0, 120));
    check(bridge.fileSearchInit() === true && bridge.fileSearchUnInit() === true, 'fileSearchInit()/fileSearchUnInit() -> true');
    const dataUrl = await bridge.oshareGetThumbnail(imgPath, 32, 'image');
    check(typeof dataUrl === 'string' && /^data:image\/(png|jpeg);base64,/.test(dataUrl), 'oshareGetThumbnail -> data URL base64', dataUrl.slice(0, 32));
    check((await bridge.oshareGetThumbnail(path.join(tmpBase, 'absent.png'), 32)) === '', 'oshareGetThumbnail absent -> ""');

    const payload = thumbnails.sendprotPayload(info.port);
    check(payload.event === 'sendprot' && payload.data === info.port, 'événement renderer attendu : {event:"sendprot", data:<port>}', JSON.stringify(payload));
    const fakeSent = [];
    const fakeWc = {
      isDestroyed: () => false,
      send: (channel, message) => fakeSent.push([channel, message]),
      once: () => {},
      on: () => {},
    };
    const ipcMainHandlers = [];
    const fakeElectron = {
      webContents: { getAllWebContents: () => [fakeWc] },
      ipcMain: { on: (channel, cb) => ipcMainHandlers.push([channel, cb]) },
    };
    thumbnails.hookRendererPush(info.port, { electron: fakeElectron });
    check(fakeSent.some(([ch, msg]) => ch === 'ipc_renderer_event' && msg.event === 'sendprot' && msg.data === info.port),
      'push renderer: ipc_renderer_event {event:sendprot, data:port} (lu par C.A.on(SENDPROT))',
      JSON.stringify(fakeSent[0] || null));
    check(thumbnails.sentPorts.includes(info.port), 'port sendprot mémorisé (diagnostic)');
    check(ipcMainHandlers.length === 1 && ipcMainHandlers[0][0] === 'ipc_main_event',
      'hook ipcMain: écoute ipc_main_event (init renderer)', JSON.stringify(ipcMainHandlers.map(([c]) => c)));
    const handler = ipcMainHandlers[0] && ipcMainHandlers[0][1];
    fakeSent.length = 0;
    if (handler) handler({ sender: fakeWc }, { name: 'ipc_event_init', data: 'sendprot' });
    check(fakeSent.length === 1 && fakeSent[0][0] === 'ipc_renderer_event'
      && fakeSent[0][1].event === 'sendprot' && fakeSent[0][1].data === info.port,
      'ipc_event_init {data:"sendprot"} du renderer -> réponse sendprot au sender', JSON.stringify(fakeSent[0] || null));
    fakeSent.length = 0;
    if (handler) handler({ sender: fakeWc }, { name: 'ipc_event_init', data: 'autre' });
    check(fakeSent.length === 0, 'ipc_event_init autre événement -> ignoré');
    thumbnails.hookRendererPush(info.port, { electron: fakeElectron });
    check(ipcMainHandlers.length === 1, 'hookRendererPush idempotent (un seul écouteur ipcMain)');
    await linuxShim._stopThumbnailServer();
    check(linuxShim._thumbnailPort() === 0, 'serveur miniatures arrêté proprement');
  }

  console.log('\n== adaptateur dsp IPC (socket Unix) + agent dsp (T35)');
  {
    const ipc = new TestDspIpc(dspIpcSock);
    ipc.handlers['/ping'] = { status: 200, data: '{"pid":1,"versioncode":170200011}', msg: '' };
    ipc.handlers['/file_transfer_list'] = {
      status: 200,
      data: {
        cmd: 1002, cmd_name: 'SEND_FILE_PREVIEW_TO_PC_DONE', fileType: 'image', fileNum: 1,
        leftnum: 0, point_x: 0, point_y: 0, castwidth: 1272, castheight: 2772,
        fileServerIp: '', fileServerPort: 0, sessionCode: '', reason: '',
        files: [{ fileName: 'cat.jpg', fileSize: 4321, file_md5: 'deadbeef', fileUri: 'content://cat', img_base64: '' }],
      },
      msg: '',
    };
    ipc.handlers['/file_transfer_send'] = {
      status: 200,
      data: { cmd: 2001, cmd_name: 'SEND_FILE_TO_PHONE', fileServerIp: '127.0.0.1', fileServerPort: 7236, files: [] },
      msg: '',
    };
    await ipc.listen();

    const dspCallbacks = [];
    bridge.registerAgentCallback((id) => dspCallbacks.push(['connect', id]), (id) => dspCallbacks.push(['disconnect', id]), () => {});
    const alive = await linuxShim._probeDsp();
    check(alive === true && linuxShim._dspAlive() === true, 'probe dsp /ping (socket unix) -> vivant');
    check(bridge.getAgentState() === 'connected', 'getAgentState() -> "connected" quand dsp-service répond sur son socket');
    await waitFor(() => dspCallbacks.some(([k, id]) => k === 'connect' && id === 'dsp-service'), 2000, 'onConnect dsp-service');
    check(dspCallbacks.some(([k, id]) => k === 'connect' && id === 'dsp-service'), 'registerAgentCallback: onConnect appelé à la détection dsp', JSON.stringify(dspCallbacks));
    const lateCallbacks = [];
    dspCallbacks.length = 0;
    bridge.registerAgentCallback((id) => { lateCallbacks.push(id); dspCallbacks.push(['replay', id]); },
      (id) => dspCallbacks.push(['disconnect', id]), () => {});
    await waitFor(() => lateCallbacks.length >= 1, 2000, 'rejeu onConnect dsp');
    check(lateCallbacks[0] === 'dsp-service' && dspCallbacks.length === 1, 'registerAgentCallback rejoue onConnect quand dsp vivant', JSON.stringify(lateCallbacks));

    let filesCb = null;
    check(bridge.searchRemoteFiles(JSON.stringify({ folderPath: '/', shouldWatch: false }), (raw) => { filesCb = raw; }) === true,
      'searchRemoteFiles(paramsJson, cb) -> true (adaptateur dsp)');
    await waitFor(() => filesCb !== null, 2500, 'searchRemoteFiles callback');
    const filesList = JSON.parse(filesCb);
    check(Array.isArray(filesList) && filesList.length === 1 && filesList[0].name === 'cat.jpg'
      && filesList[0].fileId === 'cat.jpg' && filesList[0].path === 'content://cat'
      && filesList[0].size === 4321 && filesList[0].isDirectory === false,
      'searchRemoteFiles -> liste fichiers tél mappée ({name, path, size, fileId})', filesCb.slice(0, 160));
    const listReq = ipc.requests.filter((r) => r.url === '/file_transfer_list').pop();
    check(listReq && listReq.method === 'POST' && listReq.body && listReq.body.x === 0 && listReq.body.y === 0
      && listReq.body.cast_width === 1272 && listReq.body.cast_height === 2772 && listReq.body.file_type === '',
      'requête /file_transfer_list : body {x, y, cast_width, cast_height, file_type}', JSON.stringify(listReq && listReq.body));

    const found = await bridge.fileSearch({ keyWord: 'cat' });
    check(Array.isArray(found) && found.length === 1 && found[0].name === 'cat.jpg', 'fileSearch({keyWord}) -> filtre le nom', JSON.stringify(found));
    const noneFound = await bridge.fileSearch({ keyWord: 'zzz-absent' });
    check(Array.isArray(noneFound) && noneFound.length === 0, 'fileSearch keyWord sans résultat -> []');

    ipc.handlers['/custom_list'] = { status: 200, data: { cmd: 1002, fileType: 'video', files: [{ fileName: 'custom.mp4', fileSize: 10, fileUri: '/x/custom.mp4' }] }, msg: '' };
    process.env.NEON_BRIDGE_FILE_LIST_ROUTE = '/custom_list';
    const custom = await bridge.fileSearch({});
    check(Array.isArray(custom) && custom.length === 1 && custom[0].name === 'custom.mp4'
      && ipc.requests.some((r) => r.url === '/custom_list'),
      'NEON_BRIDGE_FILE_LIST_ROUTE paramètre la route (défaut /file_transfer_list)', JSON.stringify(custom));
    delete process.env.NEON_BRIDGE_FILE_LIST_ROUTE;

    process.env.NEON_BRIDGE_FILE_SERVER_IP = '127.0.0.1';
    process.env.NEON_BRIDGE_FILE_SERVER_PORT = '7236';
    const progresses = [];
    const states = [];
    ipc.handlers['/file_transfer_cancel'] = { status: 200, data: {}, msg: '' };
    const uploadDone = once(3000, 'oshareUpload result');
    check(bridge.oshareUpload('task-1', JSON.stringify([{ fileId: 'f1', url: imgPath }]),
      (id, p) => progresses.push([id, p]),
      (id, st, msg) => { states.push(st); uploadDone.push([id, st, msg]); }) === true, 'oshareUpload(task, params, progressCb, resultCb) -> true');
    await waitFor(() => ipc.requests.some((r) => r.url === '/file_transfer_send'));
    const sendReq = ipc.requests.filter((r) => r.url === '/file_transfer_send').pop();
    const sessionCode = sendReq.body.session_code;
    const signal = (cmd, session, uri) => dsp.broadcast({
      event: 'synergy_file_transfer_callback',
      msg: JSON.stringify({ cmd, direction: uri ? 'http' : 'in', cmd_name: uri ? 'HTTP_DOWNLOAD_DONE' : '',
        body: { sessionCode: session, fileUri: uri } }),
    });
    signal(2003, 'unrelated');
    await delay(50);
    check(!progresses.length && !states.length, 'oshareUpload : ni enqueue ni autre session ne confirment la livraison');
    signal(2003, sessionCode);
    const upRes = await uploadDone.promise;
    check(upRes[0] === 'task-1' && upRes[1] === 'TASK_SUCCESS' && progresses.some(([id, p]) => id === 'task-1' && p === 100),
      'oshareUpload -> progress 100 + TASK_SUCCESS', JSON.stringify(upRes));
    check(sendReq.body.file_server_ip === '127.0.0.1'
      && sendReq.body.file_server_port === 7236 && sessionCode
      && sendReq.body.file_type === 'image'
      && Array.isArray(sendReq.body.files) && sendReq.body.files[0].fileName === path.basename(imgPath)
      && sendReq.body.files[0].fileSize === fs.statSync(imgPath).size,
      'oshareUpload -> POST /file_transfer_send (2001 : files, ip/port, session, fileType)', JSON.stringify(sendReq && sendReq.body).slice(0, 180));
    delete process.env.NEON_BRIDGE_FILE_SERVER_IP;
    delete process.env.NEON_BRIDGE_FILE_SERVER_PORT;
    const send = (params) => {
      const done = once(3000, 'oshareUpload automatique');
      bridge.oshareUpload('task-2', params, null, (id, st, msg) => done.push([st, msg]));
      return done.promise;
    };
    const auto = send([{ url: `file://${imgPath}`, fileUri: imgPath }, { path: imgPath }]);
    await waitFor(() => ipc.requests.filter((r) => r.url === '/file_transfer_send').length === 2);
    const autoBody = ipc.requests.filter((r) => r.url === '/file_transfer_send').pop().body;
    check(!('file_server_ip' in autoBody) && !('file_server_port' in autoBody)
      && autoBody.files.every((f) => f.path === imgPath && !('fileUri' in f)), 'oshareUpload : DSP détermine IP, port et URI');
    signal(2001, autoBody.session_code, 'http://server/1');
    signal(2001, autoBody.session_code, 'http://server/1');
    await delay(50);
    check(linuxShim._oshare().pendingUploads.has(autoBody.session_code), 'oshareUpload : GET doublé ne termine pas le lot');
    signal(2001, autoBody.session_code, 'http://server/2');
    check((await auto)[0] === 'TASK_SUCCESS', 'oshareUpload : tous les GET terminés');
    check((await send([{ path: tmpBase }]))[0] === 'TASK_FAILED', 'oshareUpload : dossier refusé');
    const cancelled = send([{ path: imgPath }]);
    const cancelledSession = [...linuxShim._oshare().pendingUploads.keys()][0];
    bridge.oshareCancelFileTask({ taskId: 'task-2' });
    check((await cancelled)[1] === 'cancelled', 'oshareUpload : annulation locale');
    process.env.NEON_BRIDGE_UPLOAD_TIMEOUT_MS = '100';
    const expired = send([{ path: imgPath }]);
    const expiredSession = [...linuxShim._oshare().pendingUploads.keys()][0];
    check(/timeout/.test((await expired)[1]), 'oshareUpload : pas de confirmation -> timeout');
    const revocations = () => ipc.requests.filter((r) => r.url === '/file_transfer_cancel');
    await waitFor(() => revocations().length === 4);
    check([sessionCode, autoBody.session_code, cancelledSession, expiredSession].every((session) => revocations().some((r) =>
      r.method === 'POST' && r.body.session_code === session)), 'oshareUpload : révocation DSP par session sur succès, annulation et expiration');
    delete process.env.NEON_BRIDGE_UPLOAD_TIMEOUT_MS;
    const remoteCancel = send([{ path: imgPath }]);
    const activeSession = [...linuxShim._oshare().pendingUploads.keys()][0];
    signal(2003, autoBody.session_code);
    signal(2002, activeSession);
    check((await remoteCancel)[0] === 'TASK_FAILED', 'oshareUpload : annulation téléphone et ancien ACK ignoré');
    ipc.handlers['/file_transfer_send'] = { status: 502, msg: 'aucun client WSS' };
    const refused = await send([{ path: imgPath }]);
    check(refused[0] === 'TASK_FAILED' && /WSS/.test(refused[1]) && !linuxShim._oshare().pendingUploads.size,
      'oshareUpload : refus DSP transmis et session nettoyée', JSON.stringify(refused));
    const downRes = await new Promise((resolve) => {
      bridge.oshareDownload('task-3', JSON.stringify([{ fileName: 'fromphone.jpg' }]), () => {},
        (id, st, msg) => resolve([id, st, msg]));
      dsp.broadcast({
        event: 'synergy_file_transfer_callback',
        msg: JSON.stringify({ event: 'filetransfer', direction: 'in', cmd: 1004,
          files: [{ fileName: 'fromphone.jpg' }], body: { sessionCode: 's1' } }),
      });
    });
    check(downRes[0] === 'task-3' && downRes[1] === 'TASK_SUCCESS',
      'oshareDownload (tél→PC 1004) -> en attente puis TASK_SUCCESS sur 1004', JSON.stringify(downRes));
    const downCancel = await new Promise((resolve) => {
      bridge.oshareDownload('task-4', JSON.stringify([{ fileName: 'never.bin' }]), () => {},
        (id, st, msg) => resolve([id, st, msg]));
      bridge.oshareCancelTask(JSON.stringify([{ taskId: 'task-4' }]));
    });
    check(downCancel[0] === 'task-4' && downCancel[1] === 'TASK_FAILED' && downCancel[2] === 'cancelled',
      'oshareDownload annulé (oshareCancelTask) -> TASK_FAILED cancelled', JSON.stringify(downCancel));

    const cfRoot = path.join(tmpBase, 'crossfile-root');
    fs.mkdirSync(path.join(cfRoot, 'Pictures'), { recursive: true });
    fs.writeFileSync(path.join(cfRoot, 'Pictures', 'chat.jpg'), Buffer.alloc(2048));
    fs.writeFileSync(path.join(cfRoot, 'notes.txt'), 'bonjour');
    process.env.NEON_BRIDGE_CROSSFILE_ROOT = cfRoot;
    const cfReplies = [];
    bridge.registerAgentCallback(null, null, (raw) => cfReplies.push(JSON.parse(raw)));
    const cfSend = async (req, payload) => {
      cfReplies.length = 0;
      if (payload === undefined) check(bridge.sendMsg(JSON.stringify(req)) === true, `sendMsg ${req.api} -> true`);
      else check(bridge.sendMsg('DEVICE1', JSON.stringify(req)) === true, `sendMsg(deviceId, ${req.api}) -> true`);
      await waitFor(() => cfReplies.length >= 1, 2000, 'sendMsg réponse onMsg');
      return cfReplies[0];
    };
    const rootReply = await cfSend({ api: 'file.root', sessionId: 's-root', deviceId: 'DEVICE1', body: {} });
    const menuIds = (rootReply.result && rootReply.result.data || [])
      .flatMap((g) => (g.menus || []).map((m) => m.id));
    check(rootReply.api === 'file.root' && rootReply.sessionId === 's-root'
      && rootReply.statusCode === 0 && menuIds.includes(2048) && menuIds.includes('sn'),
      'sendMsg file.root -> menus (2048 Récents, sn Stockage)', JSON.stringify(menuIds));
    const pathReply = await cfSend({ api: 'file.path.list', sessionId: 's-path', deviceId: 'DEVICE1',
      body: { filePath: '/storage/emulated/0', pageNo: 1, pageSize: 50 } }, 'two');
    const pathItems = (pathReply.result && pathReply.result.data && pathReply.result.data.result) || [];
    check(pathItems.some((i) => i.fileName === 'Pictures' && i.fileType === 'files')
      && pathItems.some((i) => i.fileName === 'notes' && i.fileFormat === 'txt')
      && pathReply.result.data.total === 2,
      'sendMsg file.path.list -> dossier + fichier locaux (fileType/fileFormat)', JSON.stringify(pathItems));
    const catReply = await cfSend({ api: 'file.category.query', sessionId: 's-cat', deviceId: 'DEVICE1',
      body: { categoryId: 1, pageNo: 1, pageSize: 50 } });
    const catItems = (catReply.result && catReply.result.data && catReply.result.data.result) || [];
    check(catItems.length === 1 && catItems[0].fileName === 'chat' && catItems[0].fileType === 'image',
      'sendMsg file.category.query (images) -> chat.jpg', JSON.stringify(catItems));
    const permReply = await cfSend({ api: 'app.permissions', sessionId: 's-perm', deviceId: 'DEVICE1',
      body: { type: 4, permissions: 1 } });
    check(permReply.result && permReply.result.result === 1,
      'sendMsg app.permissions -> result.result=1 (activé)', JSON.stringify(permReply.result));
    const recentReply = await cfSend({ api: 'file.recently.list', sessionId: 's-recent', deviceId: 'DEVICE1',
      body: { type: 1 } });
    check(recentReply.result && recentReply.result.notify === 0 && recentReply.result.file
      && typeof recentReply.result.file.filePath === 'string',
      'sendMsg file.recently.list -> {notify,file,source,flag} sans erreur', JSON.stringify(recentReply.result));
    delete process.env.NEON_BRIDGE_CROSSFILE_ROOT;

    check(bridge.oshareConfig('DeepPurple', 'SID-1', '', '', '/tmp/store') === true
      && linuxShim._oshare().configured === true && linuxShim._oshare().config.deviceName === 'DeepPurple',
      'oshareConfig -> config mémorisée');
    check(bridge.oshareSetDebugLog('debug') === true && linuxShim._oshare().debugLevel === 'debug', 'oshareSetDebugLog -> true');
    check(bridge.oshareInitSocket() === true && linuxShim._oshare().socketInit === true, 'oshareInitSocket -> true');
    const recvEvents = [];
    check(bridge.oshareRegisterReceive((id, p) => recvEvents.push(['progress', id, p]), (id, st, msg) => recvEvents.push(['result', id, st, msg])) === true,
      'oshareRegisterReceive(progress, result) -> true');
    dsp.broadcast({
      event: 'synergy_file_transfer_callback',
      msg: JSON.stringify({ event: 'filetransfer', direction: 'in', cmd: 1004, cmd_name: 'SEND_FILE_TO_PC', files: [{ fileName: 'fromphone.jpg' }], body: { sessionCode: 's1' } }),
    });
    await waitFor(() => recvEvents.some((e) => e[0] === 'result' && e[1] === 'fromphone.jpg' && e[2] === 'TASK_SUCCESS'), 2500, 'oshare receive 1004');
    check(recvEvents.some((e) => e[0] === 'progress' && e[1] === 'fromphone.jpg' && e[2] === 100)
      && recvEvents.some((e) => e[0] === 'result' && e[1] === 'fromphone.jpg' && e[2] === 'TASK_SUCCESS'),
      'événement dsp 1004 -> oshare receive (progress 100 + TASK_SUCCESS)', JSON.stringify(recvEvents));
    check(bridge.oshareCancelTask(JSON.stringify([{ taskId: 'task-1', fileId: 'f1', taskType: 1 }])) === true, 'oshareCancelTask -> true');
    check(bridge.oshareCancelFileTask(JSON.stringify({ taskId: 'task-2', fileId: 'f2' })) === true, 'oshareCancelFileTask -> true');

    const details = bridge.filedetails(imgPath);
    check(details && details.exists === true && details.size === fs.statSync(imgPath).size && details.isDirectory === false,
      'filedetails(fichier existant) -> {exists:true, size}', JSON.stringify(details));
    check(bridge.filedetails('/no/such/file.bin').exists === false, 'filedetails(absent) -> exists:false');
    check(bridge.fileHighlighting(JSON.stringify([imgPath])) === true, 'fileHighlighting -> true');
    const moveRes = bridge.fileMovement('/a', '/b');
    check(moveRes && moveRes.moved === false && moveRes.supported === false, 'fileMovement -> valeur typée {moved:false, supported:false}', JSON.stringify(moveRes));
    check(bridge.releaseRemoteFileSearchSession() === true, 'releaseRemoteFileSearchSession -> true');

    clearDryLog();
    check(bridge.copyFilesToClipboard(JSON.stringify([imgPath])) === true, 'copyFilesToClipboard(fichiers) -> true');
    const clipLog = readDryLog().find((e) => path.basename(e.cmd) === 'xclip' && e.args.includes('text/uri-list'));
    check(!!clipLog && clipLog.args.includes('-selection') && clipLog.stdinBytes > 0, 'copyFilesToClipboard: xclip -t text/uri-list (file:// URI)', JSON.stringify(clipLog));
    check(linuxShim._uriListForFiles([imgPath]).startsWith('file://'), 'uriListForFiles: URI file://', linuxShim._uriListForFiles([imgPath]));
    check(bridge.copyFilesToCustomClipboard(JSON.stringify([imgPath])) === true && bridge.copyLocalFilesToClipboard(JSON.stringify([imgPath])) === true,
      'copyFilesToCustomClipboard/copyLocalFilesToClipboard -> true');

    check(bridge.fileManagerAddDragListening(() => {}, () => {}) === true && bridge.fileManagerRemoveDragListening() === true,
      'fileManagerAddDragListening/fileManagerRemoveDragListening -> true');
    check(bridge.startAllTypeDragListen(() => {}) === true && bridge.stopAllTypeDragListen() === true && bridge.setProgrammaticDragCallback(() => {}) === true,
      'startAllTypeDragListen/stopAllTypeDragListen/setProgrammaticDragCallback -> true');
    const dragCb = [];
    check(bridge.StartCopyFile(JSON.stringify([{ filePath: imgPath }]), (raw) => dragCb.push(raw)) === true, 'StartCopyFile(payload, cb) -> true (typé, hors périmètre)');
    await waitFor(() => dragCb.length >= 1, 2000, 'StartCopyFile cb');
    const dragJson = JSON.parse(dragCb[0]);
    check(dragJson.supported === false && dragJson.state === 'FAILED', 'StartCopyFile cb: JSON typé {supported:false, state:FAILED}', dragCb[0]);
    check(bridge.StartFileDragOut('[]') === false && bridge.startDrag('[]') === false, 'StartFileDragOut/startDrag -> false (pas de proxy muet)');
    check(bridge.createFileProviderManager() === false && bridge.fileProviderManagerSignalEnumerator() === false
      && bridge.fileProviderCheckExtensionAuthorization() === false,
      'File Provider Windows -> false typé (hors périmètre)');

    await ipc.close();
    const down = await linuxShim._probeDsp();
    check(down === false && bridge.getAgentState() === 'disconnected', 'dsp IPC fermé -> getAgentState() "disconnected"');
    await waitFor(() => dspCallbacks.some(([k, id]) => k === 'disconnect' && id === 'dsp-service'), 2000, 'onDisconnect dsp-service');
    check(dspCallbacks.some(([k, id]) => k === 'disconnect' && id === 'dsp-service'), 'registerAgentCallback: onDisconnect appelé à la perte du dsp', JSON.stringify(dspCallbacks));
  }

  check(unhandled.length === 0, 'aucune unhandledRejection', unhandled.map(String).join('; '));

  bridge.__shutdown();
  await dsp.close();
  await cast.close();
  try {
    fs.rmSync(tmpBase, { recursive: true, force: true });
  } catch (_) {}

  const failed = results.filter((x) => !x).length;
  const total = results.length;
  console.log(`\nSELFTEST ${failed === 0 ? 'OK' : 'FAIL'} (${total} vérifications, ${total - failed} ok)`);
  process.exit(failed === 0 ? 0 : 1);
}

main().catch((err) => {
  console.error('SELFTEST FAIL (exception)', err && err.stack ? err.stack : err);
  try {
    bridge.__shutdown();
  } catch (_) {}
  process.exit(1);
});
