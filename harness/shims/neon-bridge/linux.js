'use strict';

const { randomUUID } = require('crypto');
const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');
const { spawn, spawnSync } = require('child_process');
const thumbnails = require('./thumbnails');

function safeLog(line) {
  try {
    process.stderr.write('[neon-bridge] ' + line + '\n');
  } catch (_) {}
}

function safeCall(cb, ...args) {
  if (typeof cb !== 'function') return;
  try {
    const r = cb(...args);
    if (r && typeof r.then === 'function') {
      try {
        r.then(undefined, (err) => safeLog(`callback rejected: ${(err && err.stack) || err}`));
      } catch (_) {}
    }
  } catch (err) {
    safeLog(`callback threw: ${(err && err.stack) || err}`);
  }
}

function schedule(cb, ...args) {
  setImmediate(() => safeCall(cb, ...args));
}

function runSync(cmd, args, timeout) {
  try {
    const r = spawnSync(cmd, args, {
      encoding: 'utf8',
      timeout: timeout || 800,
      stdio: ['ignore', 'pipe', 'pipe'],
      windowsHide: true,
    });
    if (r && !r.error && r.status === 0) return r.stdout || '';
    return null;
  } catch (_) {
    return null;
  }
}


function envBin(envKey, fallback) {
  const v = process.env[envKey];
  return typeof v === 'string' && v.trim() ? v.trim() : fallback;
}

function dryRunEnabled() {
  return process.env.NEON_BRIDGE_DRY_RUN === '1';
}

let dryNotifySeq = 0;
function nextDryNotifyId() {
  dryNotifySeq += 1;
  return 1000 + dryNotifySeq;
}

function dryRunLog(cmd, args, extra) {
  const entry = { cmd, args: Array.isArray(args) ? args : [] };
  if (extra && typeof extra === 'object') Object.assign(entry, extra);
  const line = JSON.stringify(entry);
  const file = process.env.NEON_BRIDGE_DRY_RUN_LOG;
  if (file) {
    try {
      fs.mkdirSync(path.dirname(file), { recursive: true });
      fs.appendFileSync(file, line + '\n');
      return;
    } catch (_) {}
  }
  safeLog('DRY_RUN ' + line);
}

function dryRunStdout(cmd, args) {
  const base = path.basename(cmd);
  const argv = Array.isArray(args) ? args : [];
  if (base === 'gdbus' && argv.some((a) => String(a).endsWith('.Notify'))) {
    return `(uint32 ${nextDryNotifyId()},)`;
  }
  if (base === 'notify-send' && argv.includes('-p')) {
    return String(nextDryNotifyId()) + '\n';
  }
  if (base === 'wl-paste' || base === 'xclip' || base === 'xsel') {
    if (argv.some((a) => String(a).includes('uri-list')) || argv.some((a) => String(a).includes('gnome-copied-files'))) {
      return process.env.NEON_BRIDGE_DRY_RUN_URI_LIST || '';
    }
    return process.env.NEON_BRIDGE_DRY_RUN_CLIPBOARD_TEXT || '';
  }
  return '';
}

function execCapture(cmd, args, timeout) {
  if (dryRunEnabled()) {
    dryRunLog(cmd, args);
    return { ok: true, status: 0, stdout: dryRunStdout(cmd, args), stderr: '', dryRun: true };
  }
  try {
    const r = spawnSync(cmd, args, {
      encoding: 'utf8',
      timeout: timeout || 1500,
      stdio: ['ignore', 'pipe', 'pipe'],
      windowsHide: true,
    });
    if (r && !r.error && r.status === 0) {
      return { ok: true, status: 0, stdout: r.stdout || '', stderr: r.stderr || '' };
    }
    return {
      ok: false,
      status: r && typeof r.status === 'number' ? r.status : -1,
      stdout: (r && r.stdout) || '',
      stderr: (r && r.stderr) || '',
      error: r && r.error ? String(r.error.message || r.error) : '',
    };
  } catch (err) {
    return { ok: false, status: -1, stdout: '', stderr: '', error: String(err && err.message ? err.message : err) };
  }
}

function commandExists(name) {
  if (!name) return false;
  if (name.includes('/')) {
    try { fs.accessSync(name, fs.constants.X_OK); return true; } catch (_) { return false; }
  }
  const dirs = String(process.env.PATH || '/usr/bin:/bin').split(':').filter(Boolean);
  for (const dir of dirs) {
    try { fs.accessSync(path.join(dir, name), fs.constants.X_OK); return true; } catch (_) {}
  }
  return false;
}

function readTrim(file) {
  try {
    return fs.readFileSync(file, 'utf8').trim();
  } catch (_) {
    return '';
  }
}

function parseOsRelease() {
  const out = {};
  const txt = readTrim('/etc/os-release');
  if (!txt) return out;
  for (const line of txt.split('\n')) {
    const i = line.indexOf('=');
    if (i <= 0) continue;
    const key = line.slice(0, i).trim();
    let val = line.slice(i + 1).trim();
    if ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'"))) {
      val = val.slice(1, -1);
    }
    out[key] = val;
  }
  return out;
}

function machineId() {
  return readTrim('/etc/machine-id') || readTrim('/var/lib/dbus/machine-id');
}

function getSystemInfo() {
  try {
    const osr = parseOsRelease();
    const sysVendor = readTrim('/sys/class/dmi/id/sys_vendor');
    const productName = readTrim('/sys/class/dmi/id/product_name');
    const productUuid = readTrim('/sys/class/dmi/id/product_uuid');
    const productSerial = readTrim('/sys/class/dmi/id/product_serial');
    const id = machineId();
    const pretty = osr.PRETTY_NAME || osr.NAME || `Linux ${os.release()}`;
    const manufacturer = sysVendor || 'Linux';
    const model = productName || pretty;
    const serial = productSerial || id || productUuid || '';
    const uuid = id || productUuid || '';
    const version = os.release();
    let cpus = 0;
    try {
      cpus = os.cpus().length;
    } catch (_) {}
    let totalMem = 0;
    try {
      totalMem = os.totalmem();
    } catch (_) {}
    return {
      Manufacturer: manufacturer,
      Model: model,
      Serial: serial,
      UUID: uuid,
      OSVersion: pretty,
      OSName: osr.NAME || 'Linux',
      Version: version,
      CurrentBuildNumber: version,
      CurrentBuild: version,
      BuildNumber: version,
      Caption: pretty,
      SystemType: os.arch(),
      ProcessorCount: cpus,
      TotalPhysicalMemory: totalMem,
      Hostname: os.hostname(),
    };
  } catch (_) {
    return {
      Manufacturer: 'Linux',
      Model: 'Linux',
      Serial: '',
      UUID: '',
      OSVersion: 'Linux',
      OSName: 'Linux',
      Version: '',
    };
  }
}

function isSupportedWindows() {
  return false;
}

function getSystemPowerInfo() {
  try {
    const base = '/sys/class/power_supply';
    let has = false;
    let percent = 0;
    let charging = 0;
    const entries = fs.readdirSync(base);
    for (const name of entries) {
      const dir = path.join(base, name);
      const type = readTrim(path.join(dir, 'type')).toLowerCase();
      if (type !== 'battery' && !/^bat/i.test(name)) continue;
      has = true;
      const cap = readTrim(path.join(dir, 'capacity'));
      if (cap && /^\d+$/.test(cap)) percent = parseInt(cap, 10);
      const status = readTrim(path.join(dir, 'status')).toLowerCase();
      if (status === 'charging' || status === 'full') charging = 1;
      break;
    }
    return {
      hasBattery: has,
      isCharging: charging,
      acConnected: charging,
      percent,
      batteryLevel: percent,
      batteryCharging: charging,
    };
  } catch (_) {
    return { hasBattery: false, isCharging: 0, percent: 0, batteryLevel: 0, batteryCharging: 0 };
  }
}

function wifiInformation() {
  try {
    const nm = runSync('nmcli', ['-t', '-f', 'active,ssid', 'dev', 'wifi'], 900);
    if (nm) {
      for (const raw of nm.split('\n')) {
        const line = raw.trim();
        if (line.startsWith('yes:')) {
          return line.slice(4).replace(/\\(.)/g, '$1');
        }
      }
    }
  } catch (_) {}
  try {
    const iw = runSync('iwgetid', ['-r'], 600);
    if (iw && iw.trim()) return iw.trim().split('\n')[0];
  } catch (_) {}
  try {
    for (const iface of fs.readdirSync('/sys/class/net')) {
      if (!fs.existsSync(path.join('/sys/class/net', iface, 'wireless'))) continue;
      const out = runSync('iw', ['dev', iface, 'link'], 600);
      if (out) {
        const m = out.match(/^\s*SSID:\s*(.+)$/m);
        if (m) return m[1].trim();
      }
    }
  } catch (_) {}
  return '';
}

let networkPermissionCb = null;

function registerNetworkPermissionCallback(cb) {
  if (typeof cb === 'function') {
    networkPermissionCb = cb;
    schedule(cb, true);
  }
  return true;
}

function checkLocalNetwork() {
  if (typeof networkPermissionCb === 'function') schedule(networkPermissionCb, true);
  return true;
}

function registryPath() {
  if (process.env.NEON_BRIDGE_REGISTRY_PATH) return process.env.NEON_BRIDGE_REGISTRY_PATH;
  if (process.env.OCONNECT_REGISTRY_PATH) return process.env.OCONNECT_REGISTRY_PATH;
  const base = process.env.XDG_CONFIG_HOME || path.join(os.homedir(), '.config');
  return path.join(base, 'O+Connect', 'neon-bridge-registry.json');
}

function loadRegistry() {
  try {
    const file = registryPath();
    if (!fs.existsSync(file)) return {};
    const obj = JSON.parse(fs.readFileSync(file, 'utf8'));
    return obj && typeof obj === 'object' && !Array.isArray(obj) ? obj : {};
  } catch (_) {
    return {};
  }
}

function saveRegistry(obj) {
  try {
    const file = registryPath();
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, JSON.stringify(obj, null, 2));
    return true;
  } catch (_) {
    return false;
  }
}

function findKey(obj, wanted) {
  const lw = String(wanted || '').toLowerCase();
  for (const k of Object.keys(obj)) {
    if (k.toLowerCase() === lw) return k;
  }
  return undefined;
}

function registryDefaults(key, name) {
  const lk = String(key || '').toLowerCase();
  const ln = String(name || '').toLowerCase();
  if (ln === 'machineguid' && lk.includes('microsoft\\cryptography')) return machineId();
  if (lk.includes('windows nt\\currentversion')) {
    const osr = parseOsRelease();
    const table = {
      productname: osr.PRETTY_NAME || 'Linux',
      currentbuild: os.release(),
      currentversion: '10.0',
      editionid: 'Linux',
    };
    if (ln in table) return table[ln];
  }
  return '';
}

function readRegistry(key, name) {
  try {
    const map = loadRegistry();
    const rk = findKey(map, key);
    if (rk) {
      const sub = map[rk];
      if (sub && typeof sub === 'object') {
        const vk = findKey(sub, name);
        if (vk && sub[vk] !== undefined && sub[vk] !== null) return String(sub[vk]);
      }
    }
    return registryDefaults(key, name);
  } catch (_) {
    return '';
  }
}

function writeRegistry(key, name, data) {
  try {
    const k = String(key || '');
    const n = String(name || '');
    if (!k || !n) return false;
    const map = loadRegistry();
    let rk = findKey(map, k);
    if (!rk) {
      rk = k;
      map[rk] = {};
    }
    if (!map[rk] || typeof map[rk] !== 'object') map[rk] = {};
    let vk = findKey(map[rk], n);
    if (!vk) vk = n;
    map[rk][vk] = data === undefined || data === null ? '' : String(data);
    return saveRegistry(map);
  } catch (_) {
    return false;
  }
}

function enumerateRegistrySubkeys(key) {
  try {
    const map = loadRegistry();
    const rk = findKey(map, key);
    if (!rk) return [];
    const sub = map[rk];
    return sub && typeof sub === 'object' ? Object.keys(sub) : [];
  } catch (_) {
    return [];
  }
}

function startMonitorPackagesRegistry(base, cb) {
  if (cb !== undefined && typeof cb !== 'function') return false;
  return true;
}

function stopMonitorPackagesRegistry() {
  return true;
}

function deleteCurrentUserRegistAutoRun() {
  return true;
}

function findProcessesByName(name) {
  try {
    if (typeof name !== 'string' || !name) return [];
    const want = path.basename(name.replace(/\\/g, '/')).toLowerCase();
    const out = [];
    let pids;
    try {
      pids = fs.readdirSync('/proc');
    } catch (_) {
      return [];
    }
    for (const pid of pids) {
      if (!/^\d+$/.test(pid)) continue;
      let comm = '';
      try {
        comm = fs.readFileSync(`/proc/${pid}/comm`, 'utf8').trim();
      } catch (_) {
        continue;
      }
      let exe = '';
      try {
        exe = fs.readFileSync(`/proc/${pid}/cmdline`, 'utf8').split('\0')[0] || '';
      } catch (_) {}
      const base = path.basename(exe).toLowerCase();
      if (comm.toLowerCase() === want || base === want) {
        out.push({ pid: Number(pid), name: comm, exe });
      }
    }
    return out;
  } catch (_) {
    return [];
  }
}

function checkProcessesRunning(name) {
  try {
    if (typeof name === 'string') return findProcessesByName(name).length > 0;
    if (Array.isArray(name)) return name.some((n) => typeof n === 'string' && findProcessesByName(n).length > 0);
    return false;
  } catch (_) {
    return false;
  }
}

function shellExecuteEx() {
  return -1223;
}

function queryServiceStatus(name) {
  return { name: typeof name === 'string' ? name : '', state: 'running', pid: 0 };
}

function getVolumeFreeSpace(target) {
  const p = typeof target === 'string' && target ? target : '/';
  try {
    if (typeof fs.statfsSync === 'function') {
      const st = fs.statfsSync(p);
      const bs = Number(st.bsize || st.frsize || 4096);
      const free = Number(st.bavail !== undefined ? st.bavail : st.bfree || 0) * bs;
      const total = Number(st.blocks || 0) * bs;
      return { path: p, free, total, available: free };
    }
  } catch (_) {}
  try {
    const out = runSync('df', ['-kP', p], 800);
    if (out) {
      const lines = out.trim().split('\n');
      if (lines.length >= 2) {
        const cols = lines[lines.length - 1].trim().split(/\s+/);
        const total = parseInt(cols[1], 10);
        const avail = parseInt(cols[3], 10);
        if (Number.isFinite(total) && Number.isFinite(avail)) {
          return { path: p, free: avail * 1024, total: total * 1024, available: avail * 1024 };
        }
      }
    }
  } catch (_) {}
  return { path: p, free: 0, total: 0, available: 0 };
}

function pactl(args) {
  if (process.env.NEON_BRIDGE_DISABLE_AUDIO === '1') return null;
  return runSync('pactl', args, 1000);
}

function getSystemVolume() {
  try {
    const out = pactl(['get-sink-volume', '@DEFAULT_SINK@']);
    if (!out) return 0;
    const m = out.match(/(\d+)%/);
    return m ? parseInt(m[1], 10) : 0;
  } catch (_) {
    return 0;
  }
}

function setSystemVolume(value) {
  try {
    let n = Number(value);
    if (!Number.isFinite(n)) return false;
    if (n > 0 && n <= 1) n = n * 100;
    n = Math.max(0, Math.min(100, Math.round(n)));
    const out = pactl(['set-sink-volume', '@DEFAULT_SINK@', `${n}%`]);
    return out !== null;
  } catch (_) {
    return false;
  }
}

function getSystemMute() {
  try {
    const out = pactl(['get-sink-mute', '@DEFAULT_SINK@']);
    if (!out) return false;
    return /mute:\s*(yes|1|true)/i.test(out);
  } catch (_) {
    return false;
  }
}

function boolish(value) {
  return value === true || value === 1 || value === '1' || value === 'true';
}

function setSystemMute(mute) {
  try {
    const on = boolish(mute);
    const out = pactl(['set-sink-mute', '@DEFAULT_SINK@', on ? '1' : '0']);
    return out !== null;
  } catch (_) {
    return false;
  }
}

let volumeSnapshot = null;

function storeVolumeSnapshot() {
  try {
    volumeSnapshot = { volume: getSystemVolume(), mute: getSystemMute() };
    return true;
  } catch (_) {
    return true;
  }
}

function restoreVolumeSnapshot() {
  try {
    if (!volumeSnapshot) return true;
    setSystemVolume(volumeSnapshot.volume);
    setSystemMute(volumeSnapshot.mute);
    return true;
  } catch (_) {
    return true;
  }
}

function listAudioDevices() {
  try {
    const out = pactl(['list', 'short', 'sinks']);
    if (!out) return [];
    const devices = [];
    for (const raw of out.split('\n')) {
      const line = raw.trim();
      if (!line) continue;
      const parts = line.split('\t');
      devices.push({ index: Number(parts[0]), name: parts[1] || line, raw: line });
    }
    return devices;
  } catch (_) {
    return [];
  }
}

function spawnFirst(candidates) {
  if (!Array.isArray(candidates) || candidates.length === 0) return false;
  if (dryRunEnabled()) {
    const [cmd, args] = candidates[0];
    dryRunLog(cmd, args);
    return true;
  }
  const tryOne = (i) => {
    if (i >= candidates.length) return false;
    const [cmd, args] = candidates[i];
    let child;
    try {
      child = spawn(cmd, args, { detached: true, stdio: 'ignore', windowsHide: true });
    } catch (_) {
      return tryOne(i + 1);
    }
    child.on('error', () => {
      tryOne(i + 1);
    });
    try {
      child.unref();
    } catch (_) {}
    return true;
  };
  return tryOne(0);
}

function playAudioFile(file) {
  try {
    if (typeof file !== 'string' || !file) return false;
    if (!fs.existsSync(file)) return false;
    return spawnFirst([
      ['ffplay', ['-nodisp', '-autoexit', '-loglevel', 'quiet', file]],
      ['mpg123', ['-q', file]],
      ['paplay', [file]],
    ]);
  } catch (_) {
    return false;
  }
}

function monitorAudioHardwareChanges(cb) {
  return typeof cb === 'function' || cb === undefined;
}

function notifyAppName() {
  const v = process.env.NEON_BRIDGE_NOTIFY_APP;
  return typeof v === 'string' && v.trim() ? v.trim() : 'O+ Connect';
}

const NOTIFY_DEST = 'org.freedesktop.Notifications';
const NOTIFY_PATH = '/org/freedesktop/Notifications';
const NOTIFICATION_TYPES = { Common: 0, InCallui: 1, VerificationCode: 2, System: 3 };

const notifications = new Map();
const notificationAliases = new Map();
let notificationGlobalCb = null;
let dbusMonitor = null;
let dbusMonitorBuf = '';

function notifyToolName() {
  const forced = String(process.env.NEON_BRIDGE_NOTIFY_BACKEND || '').trim();
  if (forced === 'none') return null;
  if (forced === 'gdbus' || forced === 'notify-send') return forced;
  if (dryRunEnabled()) return 'gdbus';
  if (commandExists(envBin('NEON_BRIDGE_GDBUS_BIN', 'gdbus'))) return 'gdbus';
  if (commandExists(envBin('NEON_BRIDGE_NOTIFY_SEND_BIN', 'notify-send'))) return 'notify-send';
  return null;
}

function notificationPermissionGranted() {
  return notifyToolName() !== null;
}

function gvString(value) {
  const s = String(value == null ? '' : value)
    .replace(/\\/g, '\\\\')
    .replace(/'/g, "\\'")
    .replace(/\r?\n/g, '\\n');
  return "'" + s + "'";
}

function normalizeExpireTimeout(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return -1;
  const i = Math.trunc(n);
  if (i < -1) return -1;
  if (i > 2147483647) return 2147483647;
  return i;
}

function normalizeUint32(value) {
  const n = Number(value);
  if (!Number.isFinite(n) || n <= 0) return 0;
  return Math.min(4294967295, Math.trunc(n));
}

function buildGdbusNotifyArgs(entry) {
  const actions = [];
  for (const act of entry.actions) {
    actions.push(gvString(act.id), gvString(act.label || act.id));
  }
  const actionsGv = '[' + actions.join(', ') + ']';
  const hintsGv = "{'urgency': <byte " + entry.urgency + ">}";
  return [
    'call', '--session', '--dest', NOTIFY_DEST, '--object-path', NOTIFY_PATH,
    '--method', NOTIFY_DEST + '.Notify',
    '--',
    gvString(notifyAppName()),
    String(normalizeUint32(entry.replaceId)),
    gvString(entry.icon || ''),
    gvString(entry.title || ''),
    gvString(entry.body || ''),
    actionsGv,
    hintsGv,
    String(normalizeExpireTimeout(entry.expireTimeout)),
  ];
}

function buildNotifySendArgs(entry) {
  const urgency = entry.urgency >= 2 ? 'critical' : entry.urgency <= 0 ? 'low' : 'normal';
  const expire = normalizeExpireTimeout(entry.expireTimeout);
  const replaceId = normalizeUint32(entry.replaceId);
  const args = ['-p', '-a', notifyAppName(), '-u', urgency];
  if (expire >= 0) args.push('-t', String(expire));
  if (replaceId > 0) args.push('-r', String(replaceId));
  if (entry.icon) args.push('-i', entry.icon);
  args.push(entry.title || '', entry.body || '');
  return args;
}

function sendViaNotifySend(entry) {
  const cmd = envBin('NEON_BRIDGE_NOTIFY_SEND_BIN', 'notify-send');
  const res = execCapture(cmd, buildNotifySendArgs(entry), 2000);
  if (!res.ok) {
    safeLog('notification: notify-send échoué (' + (res.error || 'status ' + res.status) + ')');
    return 0;
  }
  const m = /(?:^|\n)\s*(\d+)\s*(?:\n|$)/.exec(res.stdout || '');
  return m ? Number(m[1]) : 0;
}

function sendNotificationEntry(entry) {
  const tool = notifyToolName();
  if (!tool) return 0;
  if (tool === 'notify-send') return sendViaNotifySend(entry);
  const cmd = envBin('NEON_BRIDGE_GDBUS_BIN', 'gdbus');
  const res = execCapture(cmd, buildGdbusNotifyArgs(entry), 2000);
  if (!res.ok) {
    safeLog('notification: gdbus Notify échoué (' + (res.error || res.stderr || 'status ' + res.status) + ')');
    if (!dryRunEnabled() && commandExists(envBin('NEON_BRIDGE_NOTIFY_SEND_BIN', 'notify-send'))) {
      return sendViaNotifySend(entry);
    }
    return 0;
  }
  const m = /uint32\s+(\d+)/.exec(res.stdout || '');
  return m ? Number(m[1]) : 0;
}

function closeDesktopNotification(entry) {
  if (!entry || !entry.desktopId) return false;
  if (notifyToolName() !== 'gdbus') return false;
  const cmd = envBin('NEON_BRIDGE_GDBUS_BIN', 'gdbus');
  const res = execCapture(cmd, [
    'call', '--session', '--dest', NOTIFY_DEST, '--object-path', NOTIFY_PATH,
    '--method', NOTIFY_DEST + '.CloseNotification', String(entry.desktopId),
  ], 1500);
  return res.ok;
}

function parseJsonArg(payload) {
  if (payload && typeof payload === 'object') return payload;
  if (typeof payload !== 'string') return {};
  const t = payload.trim();
  if (!t) return {};
  try {
    const v = JSON.parse(t);
    return v && typeof v === 'object' ? v : { text: String(v) };
  } catch (_) {
    return { text: payload };
  }
}

function firstString(...vals) {
  for (const v of vals) {
    if (typeof v === 'string' && v.trim()) return v;
  }
  return '';
}

function buildContent(kind, type, payload) {
  const hv = payload.headerView && typeof payload.headerView === 'object' ? payload.headerView : {};
  const cc = payload.contractedChild && typeof payload.contractedChild === 'object' ? payload.contractedChild : {};
  const appLabel = firstString(hv.label, payload.appName, payload.appLabel, payload.packageName);
  const contentKind = kind === 'verification' || type === NOTIFICATION_TYPES.VerificationCode ? 'verification'
    : kind === 'incall' || type === NOTIFICATION_TYPES.InCallui ? 'incall' : kind;
  if (contentKind === 'verification') {
    const code = firstString(payload.verification_code, payload.code);
    const title = firstString(payload.message_title, payload.appName, 'Code de vérification');
    let body = firstString(payload.sms_content, payload.verificationCodeNew, code);
    if (code && !body.includes(code)) body = (body ? body + ' — ' : '') + code;
    return { title, body };
  }
  if (contentKind === 'incall') {
    const title = firstString(payload.callerDisplayName, payload.titleName, payload.name, payload.number, 'Appel entrant');
    const parts = [];
    const num = firstString(payload.number, payload.phoneNumber);
    if (num && !title.includes(num)) parts.push(num);
    const tip = firstString(payload.callTip, payload.sms_content);
    if (tip) parts.push(tip);
    return { title, body: parts.join(' — ') || title };
  }
  if (contentKind === 'app') {
    const title = firstString(payload.title, payload.subtitle, appLabel, notifyAppName());
    return { title, body: firstString(payload.body, payload.subtitle, payload.text) };
  }
  const rawTitle = firstString(hv.contractedTitle, cc.contractedTitle, payload.title, payload.titleName, payload.message_title);
  const body = firstString(cc.contractedContent, payload.body, payload.content, payload.sms_content, payload.text);
  let title;
  if (appLabel && rawTitle && appLabel !== rawTitle) title = appLabel + ' — ' + rawTitle;
  else title = rawTitle || appLabel || notifyAppName();
  return { title, body };
}

function deriveKey(kind, type, payload, fallbackKey) {
  const contentKind = kind === 'verification' || type === NOTIFICATION_TYPES.VerificationCode ? 'verification'
    : kind === 'incall' || type === NOTIFICATION_TYPES.InCallui ? 'incall' : kind;
  if (contentKind === 'verification') {
    return firstString(payload.verification_code, payload.code, payload.key, fallbackKey);
  }
  if (contentKind === 'incall') return firstString(payload.id, payload.key, fallbackKey);
  return firstString(payload.key, payload.uuid, payload.id, payload.verification_code, payload.packageName, fallbackKey);
}

function buildActions(kind, type, payload) {
  const actions = [];
  const contentKind = kind === 'verification' || type === NOTIFICATION_TYPES.VerificationCode ? 'verification'
    : kind === 'incall' || type === NOTIFICATION_TYPES.InCallui ? 'incall' : kind;
  const hasCb = kind !== 'show' || typeof notificationGlobalCb === 'function';
  if (hasCb) actions.push({ id: 'default', label: firstString(payload.openText, 'Ouvrir'), eventKind: 'click' });
  if (contentKind === 'verification' && firstString(payload.verification_code, payload.code)) {
    actions.push({ id: 'copy', label: firstString(payload.copyVerificationCode, 'Copier le code'), eventKind: 'verification-copy' });
  }
  if (contentKind === 'incall') {
    actions.push({ id: 'hangup', label: firstString(payload.hangUptxt, 'Raccrocher'), eventKind: 'incall-hangup' });
    const replyLabel = firstString(payload.smsReply, 'Répondre');
    let replies = [];
    if (typeof payload.sms_reply_list === 'string') {
      try {
        const arr = JSON.parse(payload.sms_reply_list);
        if (Array.isArray(arr)) replies = arr.map((x) => String(x)).filter(Boolean);
      } catch (_) {}
    } else if (Array.isArray(payload.sms_reply_list)) {
      replies = payload.sms_reply_list.map((x) => String(x)).filter(Boolean);
    }
    if (replies.length) {
      replies.slice(0, 4).forEach((text, idx) => {
        actions.push({ id: 'reply' + idx, label: replyLabel + ': ' + text.slice(0, 40), eventKind: 'incall-reply', index: idx, msg: text });
      });
    } else {
      actions.push({ id: 'reply0', label: replyLabel, eventKind: 'incall-reply', index: 0, msg: firstString(payload.replyText) });
    }
  }
  if (kind === 'app' || type === NOTIFICATION_TYPES.System) {
    const btn = firstString(payload.buttonText);
    if (btn) actions.push({ id: 'action', label: btn, eventKind: 'action' });
  }
  return actions;
}

function buildNotificationEntry(kind, payload, opts) {
  const o = opts || {};
  const type = typeof o.type === 'number' ? o.type
    : kind === 'incall' ? NOTIFICATION_TYPES.InCallui
      : kind === 'verification' ? NOTIFICATION_TYPES.VerificationCode
        : kind === 'app' ? NOTIFICATION_TYPES.System : NOTIFICATION_TYPES.Common;
  const content = buildContent(kind, type, payload);
  const key = deriveKey(kind, type, payload, o.fallbackKey);
  const aliases = new Set();
  if (key) aliases.add(key);
  for (const field of ['key', 'uuid', 'id', 'verification_code', 'packageName']) {
    const v = payload[field];
    if (typeof v === 'string' && v) aliases.add(v);
  }
  const silent = !!o.silent || payload.isBannerShow === false;
  let urgency = silent ? 0 : 1;
  if (type === NOTIFICATION_TYPES.InCallui) urgency = 2;
  let expireTimeout = -1;
  if (kind === 'app' && payload.timeout !== undefined && payload.timeout !== null && String(payload.timeout).trim() !== '') {
    const n = Number(payload.timeout);
    if (Number.isFinite(n)) expireTimeout = n;
  }
  return {
    kind, type, key, aliases,
    title: content.title, body: content.body,
    icon: firstString(payload.photoPath), urgency, silent, expireTimeout,
    actions: buildActions(kind, type, payload),
    cb: typeof o.cb === 'function' ? o.cb : null,
    payload, desktopId: 0, replaceId: 0,
  };
}

function ensureDbusMonitor() {
  if (dryRunEnabled() || dbusMonitor || notifyToolName() !== 'gdbus') return;
  try {
    const cmd = envBin('NEON_BRIDGE_GDBUS_BIN', 'gdbus');
    dbusMonitor = spawn(cmd, ['monitor', '--session', '--dest', NOTIFY_DEST, '--object-path', NOTIFY_PATH], {
      stdio: ['ignore', 'pipe', 'ignore'], windowsHide: true,
    });
    if (dbusMonitor.stdout) {
      dbusMonitor.stdout.setEncoding('utf8');
      dbusMonitor.stdout.on('data', (chunk) => {
        dbusMonitorBuf += chunk;
        let idx;
        while ((idx = dbusMonitorBuf.indexOf('\n')) >= 0) {
          const line = dbusMonitorBuf.slice(0, idx).trim();
          dbusMonitorBuf = dbusMonitorBuf.slice(idx + 1);
          if (line) onDbusMonitorLine(line);
        }
      });
    }
    dbusMonitor.on('error', () => { dbusMonitor = null; });
    dbusMonitor.on('exit', () => { dbusMonitor = null; });
    try { dbusMonitor.unref(); } catch (_) {}
    registerExitCleanup();
  } catch (_) {
    dbusMonitor = null;
  }
}

function stopDbusMonitor() {
  if (dbusMonitor) {
    try { dbusMonitor.kill(); } catch (_) {}
    dbusMonitor = null;
  }
  dbusMonitorBuf = '';
}

let exitCleanupRegistered = false;
function registerExitCleanup() {
  if (exitCleanupRegistered) return;
  exitCleanupRegistered = true;
  process.once('exit', () => {
    stopDbusMonitor();
    try {
      if (clipboard.child) clipboard.child.kill();
      if (clipboard.timer) clearInterval(clipboard.timer);
    } catch (_) {}
  });
}

function removeAliasesFor(entry) {
  for (const alias of entry.aliases) {
    if (notificationAliases.get(alias) === entry.key) notificationAliases.delete(alias);
  }
}

function findNotification(rawKey) {
  const k = String(rawKey == null ? '' : rawKey);
  if (!k) return null;
  if (notifications.has(k)) return notifications.get(k);
  const mapped = notificationAliases.get(k);
  if (mapped && notifications.has(mapped)) return notifications.get(mapped);
  return null;
}

function findNotificationByDesktopId(id) {
  for (const entry of notifications.values()) {
    if (entry.desktopId && Number(entry.desktopId) === Number(id)) return entry;
  }
  return null;
}

function registerNotificationEntry(entry) {
  const old = notifications.get(entry.key) || null;
  if (old) {
    entry.replaceId = old.desktopId || 0;
    removeAliasesFor(old);
    notifications.delete(old.key);
  }
  notifications.set(entry.key, entry);
  for (const alias of entry.aliases) notificationAliases.set(alias, entry.key);
  ensureDbusMonitor();
  const desktopId = sendNotificationEntry(entry);
  entry.desktopId = desktopId;
  if (!desktopId && entry.cb) schedule(entry.cb, JSON.stringify({ event: 'error' }));
  return entry;
}

function removeNotificationRecord(entry, emitClose, reason) {
  if (!entry) return;
  notifications.delete(entry.key);
  removeAliasesFor(entry);
  closeDesktopNotification(entry);
  if (!emitClose) return;
  if (typeof entry.cb === 'function') {
    safeCall(entry.cb, JSON.stringify({ event: 'close', reason: reason || 0 }));
  } else if (typeof notificationGlobalCb === 'function') {
    safeCall(notificationGlobalCb, JSON.stringify({ NotificationType: entry.type, ActionType: 'close', key: entry.key }));
  }
}

function dispatchNotificationAction(entry, actionId) {
  if (!entry) return;
  const act = entry.actions.find((a) => a.id === actionId) || null;
  let macEvent = { event: 'click' };
  let winAction = 'click';
  let extra = {};
  if (act) {
    if (act.eventKind === 'verification-copy') { macEvent = { event: 'action', index: 0 }; winAction = 'CopyVerificationCode'; }
    else if (act.eventKind === 'incall-hangup') { macEvent = { event: 'hangup' }; winAction = 'hangUp'; }
    else if (act.eventKind === 'incall-reply') {
      macEvent = { event: 'reply', index: act.index || 0 };
      winAction = 'msgReply';
      if (act.msg) extra.msg = act.msg;
    } else if (act.eventKind === 'action') { macEvent = { event: 'action' }; winAction = 'connect'; }
    else { macEvent = { event: 'click' }; winAction = 'click'; }
  } else if (actionId !== 'default' && actionId !== '') {
    macEvent = { event: 'action', index: 0 };
  }
  notifications.delete(entry.key);
  removeAliasesFor(entry);
  closeDesktopNotification(entry);
  if (typeof entry.cb === 'function') {
    safeCall(entry.cb, JSON.stringify(macEvent));
  } else if (typeof notificationGlobalCb === 'function') {
    const payload = { NotificationType: entry.type, ActionType: winAction, key: entry.key };
    if (extra.msg !== undefined) payload.msg = extra.msg;
    safeCall(notificationGlobalCb, JSON.stringify(payload));
  }
}

function dispatchNotificationClosed(entry, reason) {
  if (!entry) return;
  notifications.delete(entry.key);
  removeAliasesFor(entry);
  if (typeof entry.cb === 'function') {
    safeCall(entry.cb, JSON.stringify({ event: 'close', reason: reason || 0 }));
  } else if (typeof notificationGlobalCb === 'function') {
    safeCall(notificationGlobalCb, JSON.stringify({ NotificationType: entry.type, ActionType: 'close', key: entry.key }));
  }
}

function onDbusMonitorLine(line) {
  if (!line) return;
  let m = /ActionInvoked\s+\(uint32\s+(\d+),\s*'([^']*)'\)/.exec(line);
  if (m) {
    const entry = findNotificationByDesktopId(Number(m[1]));
    if (entry) dispatchNotificationAction(entry, m[2]);
    return;
  }
  m = /NotificationClosed\s+\(uint32\s+(\d+),\s*uint32\s+(\d+)\)/.exec(line);
  if (m) {
    const entry = findNotificationByDesktopId(Number(m[1]));
    if (entry) dispatchNotificationClosed(entry, Number(m[2]));
  }
}

function notificationsRegisterCallback(cb) {
  notificationGlobalCb = typeof cb === 'function' ? cb : null;
  if (notificationGlobalCb) ensureDbusMonitor();
  return true;
}

function requestNotificationPermission(cb) {
  schedule(cb, notificationPermissionGranted());
  return true;
}

function requestNotificationPermissionRealtime(cb) {
  schedule(cb, notificationPermissionGranted());
  return true;
}

function openNotificationCenter() {
  if (!notifyToolName()) return Promise.resolve('error');
  const custom = String(process.env.NEON_BRIDGE_NOTIFICATION_CENTER_CMD || '').trim();
  if (custom) {
    if (dryRunEnabled()) {
      dryRunLog('/bin/sh', ['-c', custom]);
      return Promise.resolve('success');
    }
    const res = execCapture('/bin/sh', ['-c', custom], 2500);
    return Promise.resolve(res.ok ? 'success' : 'error');
  }
  if (dryRunEnabled()) {
    dryRunLog('notification-center', []);
    return Promise.resolve('success');
  }
  return Promise.resolve('success');
}

function openNotificationPerferences() {
  return spawnFirst([
    ['gnome-control-center', ['notifications']],
    ['systemsettings5', ['kcm_notifications']],
  ]);
}

function notificationShowToast(keyOrType, payload, opts) {
  if (keyOrType === undefined && payload === undefined) return false;
  const o = opts || {};
  let type = NOTIFICATION_TYPES.Common;
  let fallbackKey = '';
  let rawPayload = payload;
  if (typeof keyOrType === 'number') {
    type = keyOrType;
  } else if (typeof keyOrType === 'string' && keyOrType) {
    fallbackKey = keyOrType;
    if (payload === undefined) rawPayload = {};
  }
  const parsed = parseJsonArg(rawPayload);
  const entry = buildNotificationEntry('show', parsed, { type, fallbackKey, silent: !!o.silent });
  if (!entry.key) {
    entry.key = 'toast-' + Date.now() + '-' + Math.floor(Math.random() * 1000);
    entry.aliases.add(entry.key);
  }
  if (!notifyToolName()) {
    safeLog('notification: aucun backend de notification (gdbus/notify-send)');
    return false;
  }
  registerNotificationEntry(entry);
  return true;
}

function notificationDeleteToast(key) {
  const k = String(key == null ? '' : key);
  if (!k) return clearAllNotification();
  const entry = findNotification(k);
  if (entry) removeNotificationRecord(entry, false, 0);
  return true;
}

function clearAllNotification() {
  for (const entry of Array.from(notifications.values())) {
    removeNotificationRecord(entry, false, 0);
  }
  return true;
}

function removeSingleNotification(key) {
  return notificationDeleteToast(key);
}

function hasUnreadNotification() {
  return Promise.resolve(notifications.size > 0 ? 'true' : 'false');
}

function createVerificationCodenotification(payload, cb) {
  if (payload === undefined) return false;
  const parsed = parseJsonArg(payload);
  if (!notifyToolName()) {
    if (typeof cb === 'function') schedule(cb, JSON.stringify({ event: 'error' }));
    return false;
  }
  const entry = buildNotificationEntry('verification', parsed, { cb, type: NOTIFICATION_TYPES.VerificationCode });
  if (!entry.key) {
    entry.key = 'verification-' + Date.now() + '-' + Math.floor(Math.random() * 1000);
    entry.aliases.add(entry.key);
  }
  registerNotificationEntry(entry);
  return true;
}

function createNotification(payload, cb) {
  if (payload === undefined) return false;
  const parsed = parseJsonArg(payload);
  if (!notifyToolName()) {
    if (typeof cb === 'function') schedule(cb, JSON.stringify({ event: 'error' }));
    return false;
  }
  const entry = buildNotificationEntry('notification', parsed, { cb, type: NOTIFICATION_TYPES.Common });
  if (!entry.key) {
    entry.key = 'notification-' + Date.now() + '-' + Math.floor(Math.random() * 1000);
    entry.aliases.add(entry.key);
  }
  registerNotificationEntry(entry);
  return true;
}

function createIncallNotification(payload, cb) {
  if (payload === undefined) return false;
  const parsed = parseJsonArg(payload);
  if (!notifyToolName()) {
    if (typeof cb === 'function') schedule(cb, JSON.stringify({ event: 'error' }));
    return false;
  }
  const entry = buildNotificationEntry('incall', parsed, { cb, type: NOTIFICATION_TYPES.InCallui });
  if (!entry.key) {
    entry.key = 'incall-' + Date.now() + '-' + Math.floor(Math.random() * 1000);
    entry.aliases.add(entry.key);
  }
  registerNotificationEntry(entry);
  return true;
}

function appNotificationMessage(payload, cb) {
  if (payload === undefined) return false;
  const parsed = parseJsonArg(payload);
  if (!notifyToolName()) {
    if (typeof cb === 'function') schedule(cb, JSON.stringify({ event: 'error' }));
    return false;
  }
  const entry = buildNotificationEntry('app', parsed, { cb, type: NOTIFICATION_TYPES.System });
  if (!entry.key) {
    entry.key = 'app-' + Date.now() + '-' + Math.floor(Math.random() * 1000);
    entry.aliases.add(entry.key);
  }
  registerNotificationEntry(entry);
  return true;
}

function notificationSimulateAction(key, actionId) {
  const entry = findNotification(key);
  if (!entry) return false;
  dispatchNotificationAction(entry, actionId || 'default');
  return true;
}

function notificationSimulateClose(key, reason) {
  const entry = findNotification(key);
  if (!entry) return false;
  dispatchNotificationClosed(entry, reason || 2);
  return true;
}

function desktopServiceState() {
  let calls = 0;
  let alerts = 0;
  for (const entry of notifications.values()) {
    if (!entry.desktopId) continue;
    if (entry.type === NOTIFICATION_TYPES.InCallui) calls++;
    else alerts++;
  }
  return {
    clipboardAvailable: !!clipboardBackend(),
    listening: clipboard.listening && !!(clipboard.child || clipboard.timer),
    notificationsAvailable: notificationPermissionGranted(),
    calls,
    alerts,
  };
}

function notificationActiveKeys() {
  return Array.from(notifications.keys());
}

const noopTrue = () => true;

// ------------------------------------------------------------ accès dsp IPC
const DSP_IPC_DEFAULT = '/tmp/oplus-dsp-ipc';

function dspIpcSocket() {
  const v = process.env.NEON_BRIDGE_DSP_IPC || process.env.DSP_IPC_SOCKET;
  return typeof v === 'string' && v.trim() ? v.trim() : DSP_IPC_DEFAULT;
}

function dspRoute(envKey, fallback) {
  const v = process.env[envKey];
  return typeof v === 'string' && v.trim() ? v.trim() : fallback;
}

function dspRequest(route, params, opts = {}) {
  const socketPath = opts.socketPath || dspIpcSocket();
  const timeout = typeof opts.timeout === 'number' && opts.timeout > 0 ? opts.timeout : 2500;
  const method = (opts.method || (params === undefined ? 'GET' : 'POST')).toUpperCase();
  let body = '';
  if (method !== 'GET' && method !== 'HEAD' && params !== undefined) {
    try {
      body = typeof params === 'string' ? params : JSON.stringify(params);
    } catch (_) {
      body = '';
    }
  }
  return new Promise((resolve) => {
    let settled = false;
    const finish = (result) => {
      if (settled) return;
      settled = true;
      resolve(result);
    };
    if (!socketPath) {
      finish({ ok: false, error: 'socket dsp absent', route });
      return;
    }
    let req;
    try {
      req = http.request({
        socketPath,
        path: route,
        method,
        headers: Object.assign(
          { Accept: 'application/json' },
          body ? { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body) } : {},
        ),
      });
    } catch (err) {
      finish({ ok: false, error: String(err && err.message ? err.message : err), route });
      return;
    }
    const timer = setTimeout(() => {
      try { req.destroy(); } catch (_) {}
      finish({ ok: false, error: `timeout ${timeout}ms`, route });
    }, timeout);
    if (typeof timer.unref === 'function') timer.unref();
    req.on('response', (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => {
        clearTimeout(timer);
        const text = Buffer.concat(chunks).toString('utf8');
        let parsed = null;
        try { parsed = JSON.parse(text); } catch (_) {}
        const httpStatus = res.statusCode || 0;
        const status = parsed && typeof parsed === 'object' && 'status' in parsed ? parsed.status : httpStatus;
        const ok = httpStatus >= 200 && httpStatus < 300 && parsed && typeof parsed === 'object'
          && (status === 200 || status === 0);
        finish({
          ok,
          httpStatus,
          status,
          route,
          data: parsed && typeof parsed === 'object' ? parsed.data : undefined,
          msg: parsed && typeof parsed === 'object' ? parsed.msg || '' : text.slice(0, 200),
        });
      });
    });
    req.on('error', (err) => {
      clearTimeout(timer);
      finish({ ok: false, error: String(err && err.code ? err.code : (err && err.message ? err.message : err)), route });
    });
    req.on('timeout', () => {
      try { req.destroy(); } catch (_) {}
      finish({ ok: false, error: `timeout ${timeout}ms`, route });
    });
    if (body) req.write(body);
    req.end();
  });
}

let agentCreated = false;
let agentConnected = false;
let agentDevice = '';
let agentChannel = null;
let agentAddress = '';
const agentCbs = { onConnect: null, onDisconnect: null, onMsg: null };

let dspAlive = false;
let dspLastProbe = 0;
let dspProbeInFlight = null;
const DSP_PROBE_TTL_MS = 1000;

function setDspAlive(value) {
  const was = dspAlive;
  dspAlive = !!value;
  dspLastProbe = Date.now();
  if (was === dspAlive) return;
  if (dspAlive) {
    const id = agentDevice || 'dsp-service';
    safeLog(`agent connecté (dsp-service joignable, device=${id})`);
    if (typeof agentCbs.onConnect === 'function') schedule(agentCbs.onConnect, id);
  } else if (!agentConnected) {
    const id = agentDevice || 'dsp-service';
    safeLog('agent déconnecté (dsp-service injoignable)');
    if (typeof agentCbs.onDisconnect === 'function') schedule(agentCbs.onDisconnect, id);
  }
}

function probeDsp(force) {
  const now = Date.now();
  if (!force && dspProbeInFlight) return dspProbeInFlight;
  if (!force && now - dspLastProbe < DSP_PROBE_TTL_MS) return Promise.resolve(dspAlive);
  if (dspProbeInFlight) return dspProbeInFlight;
  const route = dspRoute('NEON_BRIDGE_DSP_PING_ROUTE', '/ping');
  dspProbeInFlight = dspRequest(route, undefined, { method: 'GET', timeout: 800 })
    .then((res) => {
      dspProbeInFlight = null;
      setDspAlive(!!res.ok);
      return dspAlive;
    })
    .catch(() => {
      dspProbeInFlight = null;
      setDspAlive(false);
      return dspAlive;
    });
  return dspProbeInFlight;
}

function maybeProbeDsp() {
  if (dspProbeInFlight) return;
  if (Date.now() - dspLastProbe < DSP_PROBE_TTL_MS) return;
  probeDsp(false);
}

function getAgentState() {
  if (agentConnected) return 'connected';
  maybeProbeDsp();
  return dspAlive ? 'connected' : 'disconnected';
}

function registerAgentCallback(onConnect, onDisconnect, onMsg) {
  if (typeof onConnect === 'function') agentCbs.onConnect = onConnect;
  if (typeof onDisconnect === 'function') agentCbs.onDisconnect = onDisconnect;
  if (typeof onMsg === 'function') agentCbs.onMsg = onMsg;
  if (agentConnected && typeof agentCbs.onConnect === 'function') {
    schedule(agentCbs.onConnect, agentDevice);
  } else if (dspAlive && typeof agentCbs.onConnect === 'function') {
    schedule(agentCbs.onConnect, agentDevice || 'dsp-service');
  } else {
    maybeProbeDsp();
  }
  return true;
}

function createAgent() {
  agentCreated = true;
  if (!agentConnected) {
    agentDevice = '';
    agentChannel = null;
    agentAddress = '';
  }
  return true;
}

function connectAgent(deviceId, connectType, address) {
  let id = '';
  if (typeof deviceId === 'string') id = deviceId;
  else if (deviceId && typeof deviceId === 'object') {
    id = String(deviceId.device_id || deviceId.deviceId || deviceId.data || deviceId.id || '');
  }
  if (!id) {
    safeLog('connectAgent: deviceId vide');
    return false;
  }
  const already = agentConnected && agentDevice === id;
  agentCreated = true;
  agentConnected = true;
  agentDevice = id;
  if (connectType !== undefined && connectType !== null) agentChannel = connectType;
  if (address !== undefined && address !== null) agentAddress = String(address);
  if (!already) {
    safeLog(`agent connecté device=${id} channel=${agentChannel} address=${agentAddress}`);
    if (typeof agentCbs.onConnect === 'function') schedule(agentCbs.onConnect, id);
  }
  return true;
}

function reSetAgent() {
  const previous = agentDevice;
  const wasConnected = agentConnected;
  agentConnected = false;
  agentDevice = '';
  agentChannel = null;
  agentAddress = '';
  if (wasConnected) {
    safeLog('agent réinitialisé (ancien device=' + previous + ')');
    if (typeof agentCbs.onDisconnect === 'function') schedule(agentCbs.onDisconnect, previous);
  }
  return true;
}

const CROSSFILE_VIRTUAL_ROOT = '/storage/emulated/0';
const CROSSFILE_KINDS = {
  image: ['jpg', 'jpeg', 'png', 'gif', 'bmp', 'webp', 'wbmp', 'heic', 'tif', 'tiff',
    'ico', 'svg', 'svgz', 'dng', 'cr2', 'nef', 'arw', 'orf', 'raf', 'gltf', 'glb'],
  video: ['mp4', 'mpg', 'mpe', 'mpeg', 'qt', 'mov', 'avi', 'm4v', 'wmv', 'webm', 'fiv',
    '3gp', 'mkv', 'asf', 'flv', 'rmvb', 'rm', 'ts', 'vob', '3g2'],
  audio: ['mp3', 'mpga', 'm4a', 'wav', 'amr', 'awb', 'wma', 'ogg', 'oga', 'aac',
    'mka', 'flac', 'mid', 'midi', 'ape', 'mp2', 'dsf', 'opus'],
  document: ['txt', 'html', 'htm', 'doc', 'docx', 'dotx', 'docm', 'wps', 'xls',
    'xlsx', 'ppt', 'pptx', 'pdf', 'csv', 'md', 'rtf', 'odt', 'ods', 'json', 'xml',
    'xdw', 'dwg', 'dxf', 'psd', 'ai', 'key', 'pages', 'numbers', 'epub', 'mobi'],
  zipPackage: ['zip', 'ozip', 'rar', 'jar', '7z', 'gz', 'tgz', 'bz2', 'tar', 'xz'],
  InstallPackage: ['apk', 'exe', 'dmg', 'msi', 'pkg'],
};
const CROSSFILE_EXT_KIND = (() => {
  const map = new Map();
  for (const [kind, exts] of Object.entries(CROSSFILE_KINDS)) {
    for (const ext of exts) map.set(ext, kind);
  }
  return map;
})();
const CROSSFILE_CATEGORY_KIND = {
  1: 'image',
  4: 'video',
  2: 'audio',
  3: 'document',
  32: 'zipPackage',
  16: 'InstallPackage',
};

function crossFileRoot() {
  const forced = process.env.NEON_BRIDGE_CROSSFILE_ROOT;
  return forced && forced.trim() ? path.resolve(forced.trim()) : os.homedir();
}

function crossFileLocalPath(remotePath) {
  const root = crossFileRoot();
  let rel = String(remotePath == null ? '' : remotePath).trim();
  if (rel === CROSSFILE_VIRTUAL_ROOT || !rel) rel = '';
  else if (rel.startsWith(CROSSFILE_VIRTUAL_ROOT + '/')) rel = rel.slice(CROSSFILE_VIRTUAL_ROOT.length + 1);
  else rel = rel.replace(/^\/+/, '');
  const abs = path.resolve(root, rel);
  if (abs !== root && !abs.startsWith(root + path.sep)) return root;
  return abs;
}

function crossFileRemotePath(abs) {
  const root = crossFileRoot();
  const rel = path.relative(root, abs);
  if (!rel) return CROSSFILE_VIRTUAL_ROOT;
  return CROSSFILE_VIRTUAL_ROOT + '/' + rel.split(path.sep).join('/');
}

function crossFileEntry(abs, name, stat) {
  const isDir = stat.isDirectory();
  const ext = isDir ? '' : path.extname(name).replace(/^\./, '').toLowerCase();
  const base = isDir ? name : (ext ? name.slice(0, -(ext.length + 1)) : name);
  const remote = crossFileRemotePath(abs);
  return {
    fileId: remote,
    fileName: base,
    fileSize: isDir ? 0 : stat.size,
    filePath: remote,
    fileFormat: ext,
    fileType: isDir ? 'files' : (CROSSFILE_EXT_KIND.get(ext) || 'unknown'),
    dataModified: Math.round(stat.mtimeMs || 0),
    uptStamp: Math.round(stat.mtimeMs || 0),
    fileSource: '',
  };
}

function crossFileListDir(absDir, pageNo, pageSize) {
  const entries = [];
  let names = [];
  try { names = fs.readdirSync(absDir); } catch (_) { names = []; }
  for (const name of names) {
    if (!name || name.startsWith('.')) continue;
    const abs = path.join(absDir, name);
    let stat;
    try { stat = fs.statSync(abs); } catch (_) { continue; }
    if (!stat.isDirectory() && !stat.isFile()) continue;
    entries.push(crossFileEntry(abs, name, stat));
  }
  entries.sort((a, b) => {
    if (a.fileType === 'files' && b.fileType !== 'files') return -1;
    if (a.fileType !== 'files' && b.fileType === 'files') return 1;
    return a.fileName.localeCompare(b.fileName, undefined, { sensitivity: 'base' });
  });
  return crossFilePaginate(entries, pageNo, pageSize);
}

function crossFilePaginate(entries, pageNo, pageSize) {
  const total = entries.length;
  const no = Math.max(parseInt(pageNo, 10) || 1, 1);
  const size = Math.max(parseInt(pageSize, 10) || 0, 0);
  const slice = size > 0 ? entries.slice((no - 1) * size, no * size) : entries;
  return { result: slice, total };
}

function crossFileScan() {
  const root = crossFileRoot();
  const out = [];
  const MAX_DEPTH = 5;
  const MAX_FILES = 20000;
  const walk = (dir, depth) => {
    if (depth > MAX_DEPTH || out.length >= MAX_FILES) return;
    let names = [];
    try { names = fs.readdirSync(dir); } catch (_) { return; }
    for (const name of names) {
      if (out.length >= MAX_FILES) return;
      if (!name || name.startsWith('.')) continue;
      const abs = path.join(dir, name);
      let stat;
      try { stat = fs.statSync(abs); } catch (_) { continue; }
      if (stat.isDirectory()) walk(abs, depth + 1);
      else if (stat.isFile()) out.push(crossFileEntry(abs, name, stat));
    }
  };
  walk(root, 0);
  return out;
}

function crossFileRootMenus() {
  const menu = (id, name, index, icon, sort, extra) => Object.assign({
    id, name, index, icon, sort, secondLevel: true, order: 9, state: true,
  }, extra || {});
  return [
    {
      groupName: '', key: 'top', collapse: true,
      menus: [
        menu(2048, 'Récents', 2048, 'label_2048', 0, { secondLevel: false, order: 9 }),
        menu('sn', 'Stockage interne', 'sn', 'label_sn', 2, { secondLevel: false, order: 0 }),
      ],
    },
    {
      groupName: 'Type', key: 'center', collapse: true, icon: 'label_type',
      menus: [
        menu(1, 'Images', 1, 'label_1', 4),
        menu(4, 'Vidéos', 4, 'label_4', 6),
        menu(2, 'Audio', 2, 'label_2', 8),
        menu(3, 'Documents', 3, 'label_3', 10),
        menu(32, 'Archives', 32, 'label_32', 12),
        menu(16, 'Paquets', 16, 'label_16', 14),
      ],
    },
  ];
}

function crossFileReply(req, result, extra) {
  return JSON.stringify(Object.assign({
    api: req.api || '',
    sessionId: req.sessionId || '',
    deviceId: req.deviceId || '',
    statusCode: 0,
    statusDesc: 'SUCCESS',
    result,
  }, extra || {}));
}

function crossFileHandle(req) {
  const api = String(req.api || '');
  const body = req.body && typeof req.body === 'object' ? req.body : {};
  const pageNo = body.pageNo;
  const pageSize = body.pageSize;
  if (api === 'file.root') {
    return crossFileReply(req, { code: 200, msg: 'success', data: crossFileRootMenus() });
  }
  if (api === 'file.path.list' || api === 'file.select.path') {
    const abs = crossFileLocalPath(body.filePath || CROSSFILE_VIRTUAL_ROOT);
    const page = crossFileListDir(abs, pageNo, pageSize);
    return crossFileReply(req, { code: 200, msg: 'success', data: page });
  }
  if (api === 'file.category.query' || api === 'album.set' || api === 'album.list') {
    const categoryId = Number(body.categoryId || 0);
    let entries = crossFileScan();
    if (categoryId === 2048 || categoryId === 2049) {
      entries.sort((a, b) => (b.dataModified || 0) - (a.dataModified || 0));
    } else if (CROSSFILE_CATEGORY_KIND[categoryId]) {
      const kind = CROSSFILE_CATEGORY_KIND[categoryId];
      entries = entries.filter((e) => e.fileType === kind);
    } else if (categoryId === 512) {
      entries = [];
    }
    const page = crossFilePaginate(entries, pageNo, pageSize);
    return crossFileReply(req, { code: 200, msg: 'success', data: page });
  }
  if (api === 'app.permissions') {
    return crossFileReply(req, { code: 200, msg: 'success', result: 1 });
  }
  if (api === 'file.recently.list') {
    return crossFileReply(req, { notify: 0, file: { filePath: '' }, source: null, flag: 0 });
  }
  if (api === 'init.capability.sync' || api === 'init.connected') {
    return crossFileReply(req, { code: 200, msg: 'success', data: { fileMgrVersion: 2000, crossLinkState: 1 } });
  }
  if (api === 'file.list.search' || api === 'file.info.search' || api === 'file.monitor' ||
      api === 'sync.file.state' || api === 'video.request' || api === 'push.cross.switch') {
    return crossFileReply(req, { code: 200, msg: 'success', data: { result: [], total: 0, fileMgrVersion: 2000 } });
  }
  const page = { result: [], total: 0 };
  return crossFileReply(req, { code: 404, msg: 'api CrossFile non prise en charge: ' + api, data: page });
}

function parseSendMsgArgs(args) {
  let deviceId = '';
  let raw = null;
  if (args.length >= 2 && typeof args[1] === 'string') {
    deviceId = args[0] == null ? '' : String(args[0]);
    raw = args[1];
  } else if (typeof args[0] === 'string') {
    raw = args[0];
  } else if (args[0] && typeof args[0] === 'object') {
    return { deviceId: String(args[0].deviceId || ''), obj: args[0] };
  }
  let obj = null;
  try { obj = typeof raw === 'string' ? JSON.parse(raw) : raw; } catch (_) { obj = null; }
  if (obj && typeof obj === 'object' && !deviceId && obj.deviceId) deviceId = String(obj.deviceId);
  return { deviceId, obj: obj && typeof obj === 'object' ? obj : null };
}

function sendMsg(...args) {
  const { deviceId, obj } = parseSendMsgArgs(args);
  const api = obj && obj.api ? String(obj.api) : '';
  if (!obj || !api) {
    safeLog('sendMsg sans api: ignoré');
    return true;
  }
  const req = {
    api,
    header: obj.header && typeof obj.header === 'object' ? obj.header : {},
    body: obj.body && typeof obj.body === 'object' ? obj.body : {},
    sessionId: obj.sessionId == null ? '' : String(obj.sessionId),
    deviceId: String(obj.deviceId || deviceId || ''),
    traceId: obj.traceId == null ? '' : String(obj.traceId),
  };
  let reply;
  try {
    reply = crossFileHandle(req);
  } catch (err) {
    safeLog(`sendMsg ${api} erreur locale: ${(err && err.message) || err}`);
    reply = crossFileReply(req, { code: 500, msg: String((err && err.message) || err), data: { result: [], total: 0 } });
  }
  safeLog(`sendMsg api=${api} device=${req.deviceId || '?'} session=${req.sessionId || '?'}`);
  if (typeof agentCbs.onMsg === 'function') {
    schedule(agentCbs.onMsg, reply);
  } else {
    safeLog(`sendMsg ${api}: aucun callback onMsg enregistré (réponse ignorée)`);
  }
  return true;
}

function uploadLoggerFile() {
  return Promise.resolve(true);
}

let logDir = null;
function initLog(dir) {
  if (typeof dir === 'string') logDir = dir;
  return true;
}

const clipboard = {
  listening: false,
  cb: null,
  backend: null,
  timer: null,
  child: null,
  lastSeen: null,
  lastWritten: null,
  initialised: false,
};

function clipboardSource() {
  const v = process.env.NEON_BRIDGE_CLIPBOARD_SOURCE;
  return typeof v === 'string' && v.trim() ? v.trim() : 'windows';
}

function clipboardBackend() {
  const forced = String(process.env.NEON_BRIDGE_CLIPBOARD_BACKEND || '').trim();
  if (forced === 'none') return null;
  if (forced === 'wayland' || forced === 'x11') return forced;
  const wlPaste = envBin('NEON_BRIDGE_WL_PASTE_BIN', 'wl-paste');
  const xclip = envBin('NEON_BRIDGE_XCLIP_BIN', 'xclip');
  const xsel = envBin('NEON_BRIDGE_XSEL_BIN', 'xsel');
  if (dryRunEnabled()) {
    if (process.env.DISPLAY) return 'x11';
    return process.env.WAYLAND_DISPLAY ? 'wayland' : 'x11';
  }
  if (process.env.WAYLAND_DISPLAY && commandExists(wlPaste)) return 'wayland';
  if (process.env.DISPLAY && (commandExists(xclip) || commandExists(xsel))) return 'x11';
  return null;
}

function clipboardReadTextSync(backend) {
  const b = backend || clipboard.backend || clipboardBackend();
  if (!b) return { ok: false, stdout: '' };
  if (b === 'wayland') {
    const cmd = envBin('NEON_BRIDGE_WL_PASTE_BIN', 'wl-paste');
    return execCapture(cmd, ['--no-newline', '--type', 'text'], 900);
  }
  const xclip = envBin('NEON_BRIDGE_XCLIP_BIN', 'xclip');
  const xsel = envBin('NEON_BRIDGE_XSEL_BIN', 'xsel');
  if (dryRunEnabled() || commandExists(xclip)) {
    const res = execCapture(xclip, ['-selection', 'clipboard', '-o'], 900);
    if (res.ok) return res;
    if (dryRunEnabled()) return res;
  }
  if (commandExists(xsel) || dryRunEnabled()) {
    return execCapture(xsel, ['--clipboard', '--output'], 900);
  }
  return { ok: false, stdout: '' };
}

function handleClipboardText(text) {
  if (typeof text !== 'string') return;
  if (text === clipboard.lastWritten) {
    clipboard.lastSeen = text;
    return;
  }
  if (text === clipboard.lastSeen) return;
  clipboard.lastSeen = text;
  if (clipboard.lastWritten !== null && text !== clipboard.lastWritten) clipboard.lastWritten = null;
  if (!text) return;
  if (!clipboard.listening || typeof clipboard.cb !== 'function') return;
  const bean = {
    crossdeviceClipboardVersion: '1000',
    source: clipboardSource(),
    data: { text: { content: text, encoding: 'utf-8' } },
  };
  safeCall(clipboard.cb, JSON.stringify(bean));
}

function startClipboardPolling(backend, intervalMs) {
  const readOnce = () => clipboardReadTextSync(backend);
  const initial = readOnce();
  if (initial.ok) clipboard.lastSeen = initial.stdout;
  clipboard.timer = setInterval(() => {
    if (!clipboard.listening) return;
    const res = readOnce();
    if (res.ok) handleClipboardText(res.stdout);
  }, intervalMs);
  try { clipboard.timer.unref(); } catch (_) {}
}

function startClipboardWayland() {
  const wlPaste = envBin('NEON_BRIDGE_WL_PASTE_BIN', 'wl-paste');
  const watchScript = 'printf "\\n"; base64 -w0; printf "\\n"';
  const watchArgs = ['--type', 'text', '--watch', 'sh', '-c', watchScript];
  if (dryRunEnabled()) {
    dryRunLog(wlPaste, watchArgs);
    const ms = Math.max(10, Number(process.env.NEON_BRIDGE_CLIPBOARD_POLL_MS || 250) || 250);
    startClipboardPolling('wayland', ms);
    return;
  }
  let child;
  try {
    child = spawn(wlPaste, watchArgs, { stdio: ['ignore', 'pipe', 'ignore'], windowsHide: true });
  } catch (err) {
    safeLog('clipboard wayland: spawn wl-paste échoué: ' + (err && err.message));
    return;
  }
  clipboard.child = child;
  let buf = '';
  if (child.stdout) {
    child.stdout.setEncoding('utf8');
    child.stdout.on('data', (chunk) => {
      buf += chunk;
      let idx;
      while ((idx = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, idx).trim();
        buf = buf.slice(idx + 1);
        if (!line) continue;
        let text = '';
        try { text = Buffer.from(line, 'base64').toString('utf8'); } catch (_) { continue; }
        handleClipboardText(text);
      }
    });
  }
  child.on('error', (err) => {
    safeLog('clipboard wayland: wl-paste erreur: ' + (err && err.message));
    clipboard.child = null;
  });
  child.on('exit', () => { clipboard.child = null; });
  try { child.unref(); } catch (_) {}
  registerExitCleanup();
}

function initclipboard() {
  clipboard.initialised = true;
  clipboard.lastSeen = null;
  clipboard.lastWritten = null;
  return true;
}

function startClipboardListening(cb) {
  if (typeof cb !== 'function') return false;
  clipboard.cb = cb;
  if (clipboard.listening) return true;
  const backend = clipboardBackend();
  if (!backend) {
    safeLog('clipboard: aucun backend (wl-paste/xclip/xsel introuvable ou pas de display)');
    return false;
  }
  clipboard.backend = backend;
  clipboard.listening = true;
  const pollMs = Math.max(10, Number(process.env.NEON_BRIDGE_CLIPBOARD_POLL_MS || 250) || 250);
  if (backend === 'wayland') startClipboardWayland();
  else startClipboardPolling('x11', pollMs);
  safeLog('clipboard: écoute ' + backend + (dryRunEnabled() ? ' (dry-run)' : ''));
  return true;
}

function stopClipboardListening() {
  clipboard.listening = false;
  clipboard.cb = null;
  if (clipboard.timer) {
    clearInterval(clipboard.timer);
    clipboard.timer = null;
  }
  if (clipboard.child) {
    try { clipboard.child.kill(); } catch (_) {}
    clipboard.child = null;
  }
  return true;
}

function clipboardWriteCandidates() {
  const wlCopy = envBin('NEON_BRIDGE_WL_COPY_BIN', 'wl-copy');
  const xclip = envBin('NEON_BRIDGE_XCLIP_BIN', 'xclip');
  const xsel = envBin('NEON_BRIDGE_XSEL_BIN', 'xsel');
  const x11 = [[xclip, ['-selection', 'clipboard']], [xsel, ['--clipboard', '--input']]];
  const wl = [wlCopy, []];
  return clipboardBackend() === 'wayland' ? [wl, ...x11] : [...x11, wl];
}

function copyTextToClipboard(text) {
  try {
    const str = String(text);
    clipboard.lastWritten = str;
    const candidates = clipboardWriteCandidates();
    if (dryRunEnabled()) {
      const [cmd, args] = candidates[0];
      dryRunLog(cmd, args, { stdinBytes: Buffer.byteLength(str, 'utf8') });
      return true;
    }
    const tryOne = (i) => {
      if (i >= candidates.length) return false;
      const [cmd, args] = candidates[i];
      let child;
      try {
        child = spawn(cmd, args, { stdio: ['pipe', 'ignore', 'ignore'], windowsHide: true });
      } catch (_) {
        return tryOne(i + 1);
      }
      let failed = false;
      child.on('error', () => {
        if (!failed) {
          failed = true;
          tryOne(i + 1);
        }
      });
      try {
        if (child.stdin) {
          child.stdin.on('error', () => {});
          child.stdin.end(str);
        }
      } catch (_) {}
      try { child.unref(); } catch (_) {}
      return true;
    };
    return tryOne(0);
  } catch (_) {
    return false;
  }
}

function extractClipboardText(rawArg) {
  let raw = rawArg;
  if (typeof raw === 'string') {
    const t = raw.trim();
    if (t.startsWith('{') || t.startsWith('[')) {
      try { raw = JSON.parse(t); } catch (_) {}
    }
  }
  if (typeof raw === 'string') return raw;
  if (!raw || typeof raw !== 'object') return '';
  if (typeof raw.value === 'string' && raw.value.trim().startsWith('{')) {
    const inner = extractClipboardText(raw.value);
    if (inner) return inner;
  }
  if (raw.data && typeof raw.data === 'object') {
    const data = raw.data;
    if (data.text && typeof data.text === 'object' && typeof data.text.content === 'string') {
      return data.text.content;
    }
    if (typeof data.text === 'string') return data.text;
    if (typeof data.content === 'string') return data.content;
    if (typeof data.html === 'string' && data.html) return data.html;
  }
  if (raw.text && typeof raw.text === 'object' && typeof raw.text.content === 'string') {
    return raw.text.content;
  }
  const keys = ['text', 'content', 'plain', 'clipboard', 'value'];
  for (const k of keys) {
    if (typeof raw[k] === 'string') return raw[k];
  }
  return '';
}

function setClipboardData(payload) {
  try {
    const text = extractClipboardText(payload);
    if (text) copyTextToClipboard(text);
    return true;
  } catch (_) {
    return true;
  }
}

function readUriList() {
  const backend = clipboardBackend();
  const wlPaste = envBin('NEON_BRIDGE_WL_PASTE_BIN', 'wl-paste');
  const xclip = envBin('NEON_BRIDGE_XCLIP_BIN', 'xclip');
  if (dryRunEnabled()) {
    if (backend === 'wayland') {
      return execCapture(wlPaste, ['--no-newline', '--type', 'text/uri-list'], 900);
    }
    return execCapture(xclip, ['-selection', 'clipboard', '-t', 'text/uri-list', '-o'], 900);
  }
  if (backend === 'wayland') {
    return execCapture(wlPaste, ['--no-newline', '--type', 'text/uri-list'], 900);
  }
  if (backend === 'x11') {
    if (commandExists(xclip)) {
      let res = execCapture(xclip, ['-selection', 'clipboard', '-t', 'text/uri-list', '-o'], 900);
      if (res.ok && res.stdout.trim()) return res;
      res = execCapture(xclip, ['-selection', 'clipboard', '-t', 'x-special/gnome-copied-files', '-o'], 900);
      if (res.ok) return res;
    }
  }
  return { ok: false, stdout: '' };
}

function parseUriListToPaths(raw) {
  const out = [];
  for (const line of String(raw || '').split(/\r?\n/)) {
    const t = line.trim();
    if (!t || t.startsWith('#')) continue;
    if (t === 'copy' || t === 'cut') continue;
    if (/^file:\/\//i.test(t)) {
      let p = t.slice(7);
      if (p.startsWith('localhost/')) p = p.slice(9);
      try { p = decodeURIComponent(p); } catch (_) {}
      if (p && p.startsWith('/')) out.push(p);
    } else if (t.startsWith('/')) {
      out.push(t);
    }
  }
  return out;
}

function getClipboardCopyFilePaths() {
  try {
    const res = readUriList();
    const raw = res && res.ok ? res.stdout : '';
    const paths = parseUriListToPaths(raw);
    return JSON.stringify({ filename: paths.join(';') });
  } catch (_) {
    return '{"filename":""}';
  }
}

function setFileTimestamps() {
  return true;
}

function shutdown() {
  for (const upload of oshare.pendingUploads.values()) finishUpload(upload, 'cancelled');
  stopDbusMonitor();
  stopClipboardListening();
  stopLocalThumbnailServer();
  notifications.clear();
  notificationAliases.clear();
  notificationGlobalCb = null;
  dspAlive = false;
  dspLastProbe = 0;
  dspProbeInFlight = null;
  return true;
}

function getOpenAppsByPath() {
  return [];
}

// ----------------------------------------- miniatures & CrossFile (T35)
let localThumbServer = null;

function startLocalThumbnailServer(opts = {}) {
  if (localThumbServer) return Promise.resolve(localThumbServer);
  const port = Number.isInteger(opts.port) ? opts.port : 0;
  return thumbnails.startThumbnailServer({ host: '127.0.0.1', port, log: safeLog })
    .then((info) => {
      localThumbServer = info;
      return info;
    });
}

function stopLocalThumbnailServer() {
  const current = localThumbServer;
  localThumbServer = null;
  if (!current) return Promise.resolve(false);
  return new Promise((resolve) => {
    try {
      current.server.close(() => resolve(true));
    } catch (_) {
      resolve(false);
    }
  });
}

function thumbnailServerPort() {
  return localThumbServer ? localThumbServer.port : 0;
}

function normalizeParams(params) {
  if (typeof params === 'string') {
    const text = params.trim();
    if (!text) return {};
    try {
      const parsed = JSON.parse(text);
      return parsed && typeof parsed === 'object' ? parsed : {};
    } catch (_) {
      return {};
    }
  }
  return params && typeof params === 'object' ? params : {};
}

function fileSearchGetThumbnails(params, cb) {
  const list = thumbnails.fileSearchGetThumbnailsImpl(normalizeParams(params), safeLog);
  if (typeof cb === 'function') {
    schedule(cb, JSON.stringify(list));
    return true;
  }
  return Promise.resolve(list);
}

function searchThumbnails(params, cb) {
  return fileSearchGetThumbnails(params, cb);
}

function searchBigthumbnails(params, cb) {
  return fileSearchGetThumbnails(params, cb);
}

let fileSearchReady = false;
function fileSearchInit() {
  fileSearchReady = true;
  return true;
}

function fileSearchUnInit() {
  fileSearchReady = false;
  return true;
}

function toOshareFile(entry) {
  const name = String(entry.fileName || entry.name || '');
  const uri = String(entry.fileUri || entry.file_uri || entry.path || '');
  const size = Number(entry.fileSize || entry.size || 0) || 0;
  return {
    id: name,
    fileId: name,
    name,
    path: uri || name,
    filePath: uri || name,
    fileUri: uri,
    size,
    fileSize: size,
    md5: String(entry.file_md5 || entry.md5 || ''),
    isDirectory: false,
    fileType: '',
    lastModifiedDate: 0,
    modificationDate: 0,
    creationDate: 0,
    lastOpenedDate: 0,
  };
}

function listPhoneFiles(params) {
  const p = normalizeParams(params);
  const pick = (...keys) => {
    for (const k of keys) {
      if (p[k] !== undefined && p[k] !== null) return p[k];
    }
    return undefined;
  };
  const body = {
    x: pick('x', 'point_x') !== undefined ? pick('x', 'point_x') : 0,
    y: pick('y', 'point_y') !== undefined ? pick('y', 'point_y') : 0,
    cast_width: pick('cast_width', 'castwidth') !== undefined ? pick('cast_width', 'castwidth') : 1272,
    cast_height: pick('cast_height', 'castheight') !== undefined ? pick('cast_height', 'castheight') : 2772,
    file_type: String(pick('file_type', 'fileType') || ''),
    session_code: String(pick('session_code', 'sessionCode') || ''),
    left_num: pick('left_num', 'leftnum', 'pageNo') !== undefined ? pick('left_num', 'leftnum', 'pageNo') : 0,
    timeout: 2.0,
  };
  const route = dspRoute('NEON_BRIDGE_FILE_LIST_ROUTE', '/file_transfer_list');
  return dspRequest(route, body, { timeout: 4500 }).then((res) => {
    if (!res.ok || !res.data || typeof res.data !== 'object') return [];
    const files = res.data.files;
    const list = Array.isArray(files) ? files.map(toOshareFile) : [];
    const keyword = String(pick('keyWord', 'keyword', 'searchValue') || '').trim().toLowerCase();
    if (keyword) return list.filter((f) => (f.name || '').toLowerCase().includes(keyword));
    return list;
  }).catch(() => []);
}

function phoneFilesWithCallback(params, cb) {
  const pending = listPhoneFiles(params);
  if (typeof cb === 'function') {
    pending.then((list) => schedule(cb, JSON.stringify(list)));
    return true;
  }
  return pending;
}

function searchRemoteFiles(params, cb) {
  return phoneFilesWithCallback(params, cb);
}

function searchRemoteFolders(params, cb) {
  return phoneFilesWithCallback(params, cb);
}

function searchRemoteRecentFiles(params, cb) {
  return phoneFilesWithCallback(params, cb);
}

function searchRecentDirectoris(params, cb) {
  return phoneFilesWithCallback(params, cb);
}

function searchFilesByName(params, cb) {
  return phoneFilesWithCallback(params, cb);
}

function fileSearch(params, cb) {
  return phoneFilesWithCallback(params, cb);
}

function releaseRemoteFileSearchSession() {
  return true;
}

function filedetails(filePath) {
  const raw = typeof filePath === 'string'
    ? filePath
    : (filePath && (filePath.path || filePath.filePath)) || '';
  const info = thumbnails.statFile(raw);
  if (!info) return { path: String(raw || ''), exists: false, size: 0, isDirectory: false, lastModifiedDate: 0 };
  return { path: info.path, exists: true, size: info.size, isDirectory: false, lastModifiedDate: Math.round(info.mtimeMs) };
}

function fileHighlighting(paths) {
  let count = 0;
  if (typeof paths === 'string') {
    try {
      const parsed = JSON.parse(paths);
      count = Array.isArray(parsed) ? parsed.length : 1;
    } catch (_) {
      count = 1;
    }
  } else if (Array.isArray(paths)) {
    count = paths.length;
  } else if (paths) {
    count = 1;
  }
  safeLog(`fileHighlighting (${count} chemin(s))`);
  return true;
}

function fileMovement(...args) {
  const result = { moved: false, supported: false, error: 'fileMovement hors périmètre Linux (opération dossier téléphone)' };
  const cb = args.find((a) => typeof a === 'function');
  if (cb) {
    schedule(cb, JSON.stringify(result));
    return true;
  }
  return result;
}

function localPathFromArg(filePath) {
  const text = String(filePath || '');
  if (text.startsWith('file://')) {
    try { return decodeURIComponent(text.slice('file://'.length)); } catch (_) { return text.slice(7); }
  }
  return text;
}

function thumbnailDataUrl(filePath, width) {
  const p = localPathFromArg(filePath);
  const side = Math.max(16, Math.min(2048, parseInt(width, 10) || 200));
  const info = thumbnails.thumbnailFor(p, { width: side, height: side, log: safeLog });
  if (!info) return '';
  try {
    const data = fs.readFileSync(info.thumbnailPath);
    return `data:${info.mime || 'image/jpeg'};base64,${data.toString('base64')}`;
  } catch (_) {
    return '';
  }
}

function oshareGetThumbnail(filePath, width) {
  let result = '';
  try { result = thumbnailDataUrl(filePath, width); } catch (err) { safeLog(`oshareGetThumbnail: ${err && err.message}`); }
  return Promise.resolve(result);
}

const oshare = {
  configured: false,
  config: null,
  debugLevel: '',
  socketInit: false,
  receive: { progress: null, result: null },
  receiveSubscribed: false,
  pendingDownloads: new Map(),
  pendingUploads: new Map(),
  hub: null,
};

function setHub(hub) {
  oshare.hub = hub || null;
}

function onDspFileTransfer(raw) {
  let entry = raw;
  if (typeof raw === 'string') {
    try { entry = JSON.parse(raw); } catch (_) { return; }
  }
  if (!entry || typeof entry !== 'object') return;
  const cmd = Number(entry.cmd);
  const files = Array.isArray(entry.files) ? entry.files : [];
  const body = entry.body && typeof entry.body === 'object' ? entry.body : {};
  const upload = oshare.pendingUploads.get(body.sessionCode);
  if (upload && entry.direction === 'http' && cmd === 2001
      && entry.cmd_name === 'HTTP_DOWNLOAD_DONE' && body.fileUri) {
    upload.delivered.add(body.fileUri);
    if (upload.delivered.size === upload.count) finishUpload(upload);
  } else if (upload && entry.direction === 'in' && cmd === 2003) {
    finishUpload(upload);
  } else if (upload && entry.direction === 'in' && cmd === 2002) {
    finishUpload(upload, String(body.reason || 'cancelled'));
  } else if (cmd === 1004 && files.length) {
    for (const f of files) {
      const id = String((f && (f.fileName || f.fileId)) || body.sessionCode || '');
      if (typeof oshare.receive.progress === 'function') schedule(oshare.receive.progress, id, 100);
      if (typeof oshare.receive.result === 'function') schedule(oshare.receive.result, id, 'TASK_SUCCESS', '');
      resolvePendingDownload(id, 'TASK_SUCCESS', '');
    }
  } else if (cmd === 1003 || cmd === 1005) {
    const id = String(body.sessionCode || entry.sessionCode || '');
    if (typeof oshare.receive.result === 'function') {
      schedule(oshare.receive.result, id, 'TASK_FAILED', String(body.reason || entry.reason || ''));
    }
    failPendingDownload(id, String(body.reason || entry.reason || 'annulé'));
  }
}

function oshareConfig(deviceName, senderId, _caCert, _clientCert, storePath) {
  oshare.configured = true;
  oshare.config = {
    deviceName: String(deviceName || ''),
    senderId: String(senderId || ''),
    storePath: String(storePath || ''),
  };
  safeLog(`oshareConfig device=${oshare.config.deviceName} store=${oshare.config.storePath}`);
  return true;
}

function oshareSetDebugLog(level) {
  oshare.debugLevel = String(level || '');
  return true;
}

function oshareInitSocket() {
  oshare.socketInit = true;
  return true;
}

function oshareRegisterReceive(onProgress, onResult) {
  if (typeof onProgress === 'function') oshare.receive.progress = onProgress;
  if (typeof onResult === 'function') oshare.receive.result = onResult;
  if (oshare.hub && !oshare.receiveSubscribed) {
    try {
      oshare.receiveSubscribed = oshare.hub.subscribe('dsp', 'synergy_file_transfer_callback', (v) => {
        try { onDspFileTransfer(v); } catch (_) {}
      });
    } catch (_) {}
  }
  return true;
}

function parseTransferParams(raw) {
  let p = raw;
  if (typeof p === 'string') {
    const text = p.trim();
    if (text.startsWith('[') || text.startsWith('{')) {
      try { p = JSON.parse(text); } catch (_) { p = null; }
    } else if (text) {
      p = text.split(';').map((url) => ({ url }));
    } else {
      p = [];
    }
  }
  if (p && typeof p === 'object' && !Array.isArray(p)) p = [p];
  return Array.isArray(p) ? p.filter((e) => e && typeof e === 'object') : [];
}

function transferFileInfoFromParam(entry) {
  const local = localPathFromArg(entry.path || entry.url);
  if (!path.isAbsolute(local)) throw new Error('chemin absolu requis');
  const st = fs.lstatSync(local);
  if (!st.isFile()) throw new Error('fichier ordinaire requis');
  return {
    path: local,
    fileName: path.basename(String(entry.fileName || entry.name || local)),
    fileSize: st.size,
    file_md5: String(entry.md5 || entry.file_md5 || ''),
    img_base64: '',
  };
}

function finishUpload(upload, error) {
  if (!oshare.pendingUploads.delete(upload.session)) return;
  clearTimeout(upload.timer);
  if (!error && upload.progress) schedule(upload.progress, upload.id, 100, '');
  if (upload.result) schedule(upload.result, upload.id, error ? 'TASK_FAILED' : 'TASK_SUCCESS', error || '');
  // Revoke on every terminal state, even if cancellation preceded registration.
  upload.request.then(() => dspRequest('/file_transfer_cancel', { session_code: upload.session }))
    .then((res) => {
      if (!res.ok) safeLog('oshareUpload: révocation HTTP refusée par le DSP');
    }).catch(() => safeLog('oshareUpload: révocation HTTP impossible'));
}

function findUpload(id) {
  return [...oshare.pendingUploads.values()].find((upload) => upload.id === id);
}

function oshareUpload(taskId, transferParams, progressCb, resultCb) {
  const id = String(taskId == null ? '' : taskId);
  const entries = parseTransferParams(transferParams);
  const progress = typeof progressCb === 'function' ? progressCb : null;
  const result = typeof resultCb === 'function' ? resultCb : null;
  if (!entries.length) {
    if (result) schedule(result, id, 'TASK_FAILED', 'transfer_params vide');
    return true;
  }
  let files;
  try { files = entries.map(transferFileInfoFromParam); } catch (_) {
    if (result) schedule(result, id, 'TASK_FAILED', 'fichier local invalide ou inaccessible');
    return true;
  }
  const hasVideo = files.some((f) => thumbnails.kindOf(f.fileName) === 'video');
  const hasImage = files.some((f) => thumbnails.kindOf(f.fileName) === 'image');
  const fileType = hasVideo ? 'video' : (hasImage ? 'image' : '');
  const ip = String(process.env.NEON_BRIDGE_FILE_SERVER_IP || '').trim();
  const port = parseInt(process.env.NEON_BRIDGE_FILE_SERVER_PORT || '0', 10) || 0;
  if (!!ip !== (port > 0) || port < 0 || port > 65535) {
    if (result) schedule(result, id, 'TASK_FAILED', 'configuration serveur fichier invalide');
    return true;
  }
  oshareRegisterReceive();
  if (!oshare.receiveSubscribed || !id || findUpload(id)) {
    if (result) schedule(result, id, 'TASK_FAILED', !oshare.receiveSubscribed ? 'événements DSP indisponibles' : 'identifiant invalide ou déjà actif');
    return true;
  }
  const session = randomUUID();
  const upload = { id, session, progress, result, count: files.length, delivered: new Set() };
  oshare.pendingUploads.set(session, upload);
  const timeoutMs = Math.max(parseInt(process.env.NEON_BRIDGE_UPLOAD_TIMEOUT_MS || '300000', 10) || 300000, 100);
  upload.timer = setTimeout(() => finishUpload(upload, 'timeout : transfert non confirmé'), timeoutMs);
  const route = dspRoute('NEON_BRIDGE_FILE_SEND_ROUTE', '/file_transfer_send');
  const body = {
    files,
    ...(ip ? { file_server_ip: ip, file_server_port: port } : {}),
    file_type: fileType,
    session_code: session,
    reason: '',
  };
  upload.request = dspRequest(route, body, { timeout: 5000 }).then((res) => {
    if (!res.ok) finishUpload(upload, String(res.msg || res.error || 'envoi refusé'));
  }).catch((err) => finishUpload(upload, String((err && err.message) || err)));
  return true;
}

function finishPendingDownload(entry, status, message) {
  if (!entry || entry.done) return;
  entry.done = true;
  if (entry.timer) { try { clearTimeout(entry.timer); } catch (_) {} }
  for (const [key, value] of oshare.pendingDownloads.entries()) {
    if (value === entry) oshare.pendingDownloads.delete(key);
  }
  if (typeof entry.result === 'function') {
    schedule(entry.result, entry.id, status, message || '');
  }
}

function resolvePendingDownload(nameOrId, status, message) {
  const key = String(nameOrId || '');
  if (!key) return false;
  let matched = false;
  for (const [pendingKey, entry] of [...oshare.pendingDownloads.entries()]) {
    if (pendingKey === key || entry.names.includes(key)) {
      finishPendingDownload(entry, status, message);
      matched = true;
    }
  }
  return matched;
}

function failPendingDownload(nameOrId, message) {
  return resolvePendingDownload(nameOrId, 'TASK_FAILED', message);
}

function oshareDownload(taskId, transferParams, progressCb, resultCb, downloadPath) {
  const id = String(taskId == null ? '' : taskId);
  const entries = parseTransferParams(transferParams);
  const progress = typeof progressCb === 'function' ? progressCb : null;
  const result = typeof resultCb === 'function' ? resultCb : null;
  const names = entries.map((e) => String(e.fileName || e.name || path.basename(String(e.url || e.path || '')) || '')).filter(Boolean);
  if (!names.length) {
    if (progress) schedule(progress, id, 0, '');
    if (result) schedule(result, id, 'TASK_FAILED', 'transfer_params vide');
    return true;
  }
  if (progress) schedule(progress, id, 0, '');
  const timeoutMs = Math.max(parseInt(process.env.NEON_BRIDGE_DOWNLOAD_TIMEOUT_MS || '30000', 10) || 30000, 100);
  const entry = { id, names, result, progress, done: false, downloadPath: String(downloadPath || '') };
  entry.timer = setTimeout(() => {
    finishPendingDownload(entry, 'TASK_FAILED',
      'aucun 1004 tél→PC reçu (ICDF gRPC non implémenté pour le 17.x)');
  }, timeoutMs);
  if (typeof entry.timer.unref === 'function') entry.timer.unref();
  oshare.pendingDownloads.set(id, entry);
  for (const name of names) {
    if (!oshare.pendingDownloads.has(name)) oshare.pendingDownloads.set(name, entry);
  }
  safeLog(`oshareDownload task=${id} en attente de 1004 (${names.join(', ')})`);
  return true;
}

function oshareCancelTask(params) {
  const p = normalizeParams(params);
  const list = Array.isArray(p) ? p : (Array.isArray(p.tasks) ? p.tasks : [p]);
  for (const item of list) {
    const id = String((item && (item.taskId || item.fileId)) || '');
    const upload = findUpload(id);
    if (upload) {
      finishUpload(upload, 'cancelled');
      continue;
    }
    if (id && typeof oshare.receive.result === 'function') {
      schedule(oshare.receive.result, id, 'TASK_FAILED', 'cancelled');
    }
    if (id) failPendingDownload(id, 'cancelled');
  }
  return true;
}

function oshareCancelFileTask(params) {
  return oshareCancelTask(params);
}

function uriListForFiles(filesArg) {
  let list = filesArg;
  if (typeof list === 'string') {
    const text = list.trim();
    if (text.startsWith('[') || text.startsWith('{')) {
      try { list = JSON.parse(text); } catch (_) { list = text.split(';'); }
    } else {
      list = text ? text.split(';') : [];
    }
  }
  if (list && typeof list === 'object' && !Array.isArray(list)) list = [list];
  if (!Array.isArray(list)) return '';
  const uris = [];
  for (const item of list) {
    const raw = typeof item === 'string' ? item : (item && (item.filePath || item.path || item.url)) || '';
    if (!raw) continue;
    const abs = localPathFromArg(String(raw));
    if (!abs) continue;
    try {
      const { pathToFileURL } = require('url');
      uris.push(pathToFileURL(abs).href);
    } catch (_) {
      uris.push('file://' + encodeURI(abs));
    }
  }
  return uris.length ? uris.join('\r\n') + '\r\n' : '';
}

function writeClipboardUriList(filesArg) {
  const payload = uriListForFiles(filesArg);
  if (!payload) return false;
  try {
    const xclip = envBin('NEON_BRIDGE_XCLIP_BIN', 'xclip');
    const wlCopy = envBin('NEON_BRIDGE_WL_COPY_BIN', 'wl-copy');
    const candidates = clipboardBackend() === 'wayland'
      ? [[wlCopy, ['--type', 'text/uri-list']], [xclip, ['-selection', 'clipboard', '-t', 'text/uri-list']]]
      : [[xclip, ['-selection', 'clipboard', '-t', 'text/uri-list']], [wlCopy, ['--type', 'text/uri-list']]];
    if (dryRunEnabled()) {
      const [cmd, args] = candidates[0];
      dryRunLog(cmd, args, { stdinBytes: Buffer.byteLength(payload, 'utf8') });
      return true;
    }
    const [cmd, args] = candidates[0];
    let child;
    try {
      child = spawn(cmd, args, { stdio: ['pipe', 'ignore', 'ignore'], windowsHide: true });
    } catch (_) {
      return false;
    }
    let failed = false;
    child.on('error', () => { failed = true; });
    try {
      if (child.stdin) {
        child.stdin.on('error', () => {});
        child.stdin.end(payload);
      }
    } catch (_) {}
    try { child.unref(); } catch (_) {}
    return !failed;
  } catch (_) {
    return false;
  }
}

function copyFilesToClipboard(filesArg) {
  return writeClipboardUriList(filesArg);
}

function copyFilesToCustomClipboard(filesArg) {
  return writeClipboardUriList(filesArg);
}

function copyLocalFilesToClipboard(filesArg) {
  return writeClipboardUriList(filesArg);
}

const dragListeners = { internal: null, file: null, all: null, programmatic: null };

function fileManagerAddDragListening(onInternal, onFile) {
  if (typeof onInternal === 'function') dragListeners.internal = onInternal;
  if (typeof onFile === 'function') dragListeners.file = onFile;
  return true;
}

function fileManagerRemoveDragListening() {
  dragListeners.internal = null;
  dragListeners.file = null;
  return true;
}

function startAllTypeDragListen(cb) {
  if (typeof cb === 'function') dragListeners.all = cb;
  return true;
}

function stopAllTypeDragListen() {
  dragListeners.all = null;
  return true;
}

function setProgrammaticDragCallback(cb) {
  if (typeof cb === 'function') dragListeners.programmatic = cb;
  return true;
}

function nativeDragUnsupported(name, args) {
  const cb = args.find((a) => typeof a === 'function');
  const result = {
    supported: false,
    state: 'FAILED',
    message: `${name} hors périmètre Linux (glisser-déposer / copie native Windows)`,
  };
  if (cb) {
    schedule(cb, JSON.stringify(result));
    return true;
  }
  return false;
}

function fileProviderUnsupported() {
  return false;
}

function fileManagerImageCorrectFormatter(value) {
  return value;
}

function initElectronThumbnailRuntime() {
  if (process.env.NEON_BRIDGE_THUMBNAIL_SERVER === '0') return;
  if (!process.versions || !process.versions.electron) return;
  if (process.type && process.type !== 'browser') return;
  startLocalThumbnailServer().then((info) => {
    thumbnails.hookRendererPush(info.port, { log: safeLog });
  }).catch((err) => {
    safeLog(`serveur miniatures non démarré: ${err && err.message}`);
  });
}

const methods = {
  initLog,
  GetSystemInfo: getSystemInfo,
  isSupportedWindows,
  GetSystemPowerInfo: getSystemPowerInfo,
  wifiInformation,
  checkLocalNetwork,
  registerNetworkPermissionCallback,
  ReadRegistry: readRegistry,
  WriteRegistry: writeRegistry,
  EnumerateRegistrySubkeys: enumerateRegistrySubkeys,
  StartMonitorPackagesRegistry: startMonitorPackagesRegistry,
  StopMonitorPackagesRegistry: stopMonitorPackagesRegistry,
  DeleteCurrentUserRegistAutoRun: deleteCurrentUserRegistAutoRun,
  find_processes_by_name: findProcessesByName,
  checkProcessesRunning,
  ShellExecuteEx: shellExecuteEx,
  QueryServiceStatus: queryServiceStatus,
  get_volume_free_space: getVolumeFreeSpace,
  play_mp3: playAudioFile,
  playAudioFile,
  listAudioDevices,
  getSystemVolume,
  setSystemVolume,
  getSystemMute,
  setSystemMute,
  storeVolumeSnapshot,
  restoreVolumeSnapshot,
  stopAudio: noopTrue,
  monitorAudioHardwareChanges,
  notificationRegisterCallback: notificationsRegisterCallback,
  notificationShowToast: (keyOrType, payload) => notificationShowToast(keyOrType, payload, { silent: false }),
  notificationSilentShowToast: (keyOrType, payload) => notificationShowToast(keyOrType, payload, { silent: true }),
  notificationDeleteToast,
  requestNotificationPermission,
  requestNotificationPermissionRealtime,
  openNotificationCenter,
  openAuxiliaryPermissions: noopTrue,
  openNotificationPerferences,
  appNotificationMessage,
  hasUnreadNotification,
  clearAllNotification,
  removeSingleNotification,
  createNotification,
  createIncallNotification,
  createVerificationCodenotification,
  uploadLoggerFile,
  getAgentState,
  registerAgentCallback,
  createAgent,
  connectAgent,
  reSetAgent,
  sendMsg,
  initclipboard,
  startClipboardListening,
  stopClipboardListening,
  setClipboardData,
  getClipboardCopyFilePaths,
  getDesktopWallpaper: () => ({ code: 0, data: '' }),
  syncSystemCertificatesForElectronHttps: noopTrue,
  triggerLocalNetworkPrivacyAlert: noopTrue,
  setPreventSleepMode: noopTrue,
  wakeDisplay: noopTrue,
  setFileTimestamps,
  getSystemFileThumbnail: () => '',
  GetSystemFileThumbnail: () => '',
  getOpenAppsByPath,
  openFileBySpecificApp: () => false,
  removeTrayListener: noopTrue,
  // T35 : miniatures locales + CrossFile / oshare
  fileSearchGetThumbnails,
  searchThumbnails,
  searchBigthumbnails,
  fileSearchInit,
  fileSearchUnInit,
  fileSearch,
  searchRemoteFiles,
  searchRemoteFolders,
  searchRemoteRecentFiles,
  searchRecentDirectoris,
  searchFilesByName,
  releaseRemoteFileSearchSession,
  filedetails,
  fileHighlighting,
  fileMovement,
  oshareConfig,
  oshareSetDebugLog,
  oshareInitSocket,
  oshareRegisterReceive,
  oshareUpload,
  oshareDownload,
  oshareGetThumbnail,
  oshareCancelTask,
  oshareCancelFileTask,
  copyFilesToClipboard,
  copyFilesToCustomClipboard,
  copyLocalFilesToClipboard,
  fileManagerAddDragListening,
  fileManagerRemoveDragListening,
  fileManagerImageCorrectFormatter,
  startAllTypeDragListen,
  stopAllTypeDragListen,
  setProgrammaticDragCallback,
  StartCopyFile: (...args) => nativeDragUnsupported('StartCopyFile', args),
  StartFileDragOut: (...args) => nativeDragUnsupported('StartFileDragOut', args),
  CancelFileDragOut: (...args) => nativeDragUnsupported('CancelFileDragOut', args),
  DragFileFromMobile: (...args) => nativeDragUnsupported('DragFileFromMobile', args),
  DragOutFileDownloadFinish: () => true,
  CopyFIleDowndloadFinish: () => true,
  CancleFilePaste: (...args) => nativeDragUnsupported('CancleFilePaste', args),
  CreateSystemLocalDrag: (...args) => nativeDragUnsupported('CreateSystemLocalDrag', args),
  startDrag: (...args) => nativeDragUnsupported('startDrag', args),
  dragLocalRollback: (...args) => nativeDragUnsupported('dragLocalRollback', args),
  dragPeerToLocal: (...args) => nativeDragUnsupported('dragPeerToLocal', args),
  createFileProviderManager: fileProviderUnsupported,
  fileProviderManagerSignalEnumerator: fileProviderUnsupported,
  fileProviderManagerSignalEnumeratorForFile: fileProviderUnsupported,
  fileProviderCheckExtensionAuthorization: fileProviderUnsupported,
  showExtensionSystemSettingsPage: fileProviderUnsupported,
  installMountedAppWithAdminAuthorization: fileProviderUnsupported,
};

module.exports = {
  methods,
  shutdown,
  _notifySimulateAction: notificationSimulateAction,
  _notifySimulateClose: notificationSimulateClose,
  _notifyActiveKeys: notificationActiveKeys,
  _desktopServiceState: desktopServiceState,
  _getSystemInfo: getSystemInfo,
  _readRegistry: readRegistry,
  _writeRegistry: writeRegistry,
  _wifiInformation: wifiInformation,
  _findProcessesByName: findProcessesByName,
  _getVolumeFreeSpace: getVolumeFreeSpace,
  _getSystemPowerInfo: getSystemPowerInfo,
  _setHub: setHub,
  _dspRequest: dspRequest,
  _dspIpcSocket: dspIpcSocket,
  _probeDsp: (force) => probeDsp(force !== false),
  _dspAlive: () => dspAlive,
  _oshare: () => oshare,
  _startThumbnailServer: startLocalThumbnailServer,
  _stopThumbnailServer: stopLocalThumbnailServer,
  _thumbnailPort: thumbnailServerPort,
  _thumbnails: thumbnails,
  _onDspFileTransfer: onDspFileTransfer,
  _uriListForFiles: uriListForFiles,
  _crossFileHandle: crossFileHandle,
  _crossFileRoot: crossFileRoot,
  _crossFileLocalPath: crossFileLocalPath,
};

initElectronThumbnailRuntime();
