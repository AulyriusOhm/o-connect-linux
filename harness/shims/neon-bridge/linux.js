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

function notificationsRegisterCallback() {
  return true;
}

function requestNotificationPermission(cb) {
  schedule(cb, true);
  return true;
}

function requestNotificationPermissionRealtime(cb) {
  schedule(cb, true);
  return true;
}

function openNotificationCenter() {
  return Promise.resolve('error');
}

const noopTrue = () => true;

function getAgentState() {
  return 'disconnected';
}

function registerAgentCallback() {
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

function copyTextToClipboard(text) {
  const candidates = [
    ['wl-copy', []],
    ['xclip', ['-selection', 'clipboard']],
    ['xsel', ['--clipboard', '--input']],
  ];
  const tryOne = (i) => {
    if (i >= candidates.length) return false;
    const [cmd, args] = candidates[i];
    let child;
    try {
      child = spawn(cmd, args, { stdio: ['pipe', 'ignore', 'ignore'] });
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
        child.stdin.end(String(text));
      }
    } catch (_) {}
    try {
      child.unref();
    } catch (_) {}
    return true;
  };
  return tryOne(0);
}

function setClipboardData(payload) {
  try {
    let raw = payload;
    if (typeof raw === 'string') {
      const t = raw.trim();
      if (t.startsWith('{') || t.startsWith('[')) {
        try {
          raw = JSON.parse(t);
        } catch (_) {}
      }
    }
    let text = '';
    if (typeof raw === 'string') {
      text = raw;
    } else if (raw && typeof raw === 'object') {
      const keys = ['text', 'content', 'data', 'value', 'plain', 'clipboard'];
      for (const k of keys) {
        if (typeof raw[k] === 'string') {
          text = raw[k];
          break;
        }
      }
    }
    if (text) copyTextToClipboard(text);
    return true;
  } catch (_) {
    return true;
  }
}

function getClipboardCopyFilePaths() {
  return '{"filename":""}';
}

function setFileTimestamps() {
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
  notificationShowToast: noopTrue,
  notificationSilentShowToast: noopTrue,
  notificationDeleteToast: noopTrue,
  requestNotificationPermission,
  requestNotificationPermissionRealtime,
  openNotificationCenter,
  openAuxiliaryPermissions: noopTrue,
  openNotificationPerferences: noopTrue,
  appNotificationMessage: noopTrue,
  hasUnreadNotification: () => false,
  clearAllNotification: noopTrue,
  removeSingleNotification: noopTrue,
  createNotification: noopTrue,
  createIncallNotification: noopTrue,
  createVerificationCodenotification: noopTrue,
  uploadLoggerFile,
  getAgentState,
  registerAgentCallback,
  createAgent: noopTrue,
  connectAgent: noopTrue,
  reSetAgent: noopTrue,
  sendMsg: noopTrue,
  initclipboard: noopTrue,
  startClipboardListening: noopTrue,
  stopClipboardListening: noopTrue,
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
  _getSystemInfo: getSystemInfo,
  _readRegistry: readRegistry,
  _writeRegistry: writeRegistry,
  _wifiInformation: wifiInformation,
  _findProcessesByName: findProcessesByName,
  _getVolumeFreeSpace: getVolumeFreeSpace,
  _getSystemPowerInfo: getSystemPowerInfo,
};
