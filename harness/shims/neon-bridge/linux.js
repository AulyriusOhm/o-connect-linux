'use strict';

const fs = require('fs');
const os = require('os');
const path = require('path');
const { spawn, spawnSync } = require('child_process');

function safeLog(line) {
  try {
    process.stderr.write('[neon-bridge] ' + line + '\n');
  } catch (_) {}
}

function safeCall(cb, value) {
  if (typeof cb !== 'function') return;
  try {
    const r = cb(value);
    if (r && typeof r.then === 'function') {
      try {
        r.then(undefined, (err) => safeLog(`callback rejected: ${(err && err.stack) || err}`));
      } catch (_) {}
    }
  } catch (err) {
    safeLog(`callback threw: ${(err && err.stack) || err}`);
  }
}

function schedule(cb, value) {
  setImmediate(() => safeCall(cb, value));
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

function notificationActiveKeys() {
  return Array.from(notifications.keys());
}

const noopTrue = () => true;

let agentCreated = false;
let agentConnected = false;
let agentDevice = '';
let agentChannel = null;
let agentAddress = '';
const agentCbs = { onConnect: null, onDisconnect: null, onMsg: null };

function getAgentState() {
  return agentConnected ? 'connected' : 'disconnected';
}

function registerAgentCallback(onConnect, onDisconnect, onMsg) {
  if (typeof onConnect === 'function') agentCbs.onConnect = onConnect;
  if (typeof onDisconnect === 'function') agentCbs.onDisconnect = onDisconnect;
  if (typeof onMsg === 'function') agentCbs.onMsg = onMsg;
  if (agentConnected && typeof agentCbs.onConnect === 'function') {
    schedule(agentCbs.onConnect, agentDevice);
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

function sendMsg(payload) {
  let api = '';
  try {
    const obj = typeof payload === 'string' ? JSON.parse(payload) : payload;
    if (obj && typeof obj === 'object') api = String(obj.api || '');
  } catch (_) {}
  safeLog('sendMsg (transport agent T30 non implémenté): api=' + (api || '?'));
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
  stopDbusMonitor();
  stopClipboardListening();
  notifications.clear();
  notificationAliases.clear();
  notificationGlobalCb = null;
  return true;
}

function getOpenAppsByPath() {
  return [];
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
};

module.exports = {
  methods,
  shutdown,
  _notifySimulateAction: notificationSimulateAction,
  _notifySimulateClose: notificationSimulateClose,
  _notifyActiveKeys: notificationActiveKeys,
  _getSystemInfo: getSystemInfo,
  _readRegistry: readRegistry,
  _writeRegistry: writeRegistry,
  _wifiInformation: wifiInformation,
  _findProcessesByName: findProcessesByName,
  _getVolumeFreeSpace: getVolumeFreeSpace,
  _getSystemPowerInfo: getSystemPowerInfo,
};
