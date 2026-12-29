'use strict';

const http = require('http');
const { randomUUID } = require('crypto');
const { isIPv4 } = require('net');
const createPreferences = require('./preferences.js');
const menu = require('../neon-bridge/usb-menu.js');

function diagnostic(error) {
  switch (error.code) {
    case 'ENOENT':
    case 'ECONNREFUSED':
      return 'Service réseau indisponible. Relancez O+ Connect sur le PC.';
    case 'EPERM':
    case 'EACCES':
      return 'Accès au service réseau refusé. Vérifiez les permissions de votre session.';
    case 'ETIMEDOUT':
      return 'Le service réseau tarde à répondre. Réessayez dans quelques secondes.';
    case 'INVALID_DSP':
      return 'Réponse du service réseau invalide. Relancez O+ Connect sur le PC.';
    default:
      return 'Communication avec le service réseau interrompue. Réessayez.';
  }
}

function dsp(endpoint, params) {
  const socketPath = process.env.NEON_BRIDGE_DSP_IPC || process.env.DSP_IPC_SOCKET || '/tmp/oplus-dsp-ipc';
  const scope = endpoint === 'get_local_device' ? 2 : 1;
  const encoded = params ? encodeURIComponent(Buffer.from(JSON.stringify(params)).toString('base64')) : '';
  const path = `/${endpoint}?scope=${scope}&params=${encoded}`;
  return new Promise((resolve, reject) => {
    const invalid = () => reject({ code: 'INVALID_DSP' });
    const req = http.get({ socketPath, path, agent: false }, res => {
      res.on('error', reject);
      if (res.statusCode !== 200) {
        res.destroy();
        return invalid();
      }
      let body = '';
      res.setEncoding('utf8');
      res.on('data', chunk => {
        body += chunk;
        if (body.length > 1024 * 1024) {
          invalid();
          req.destroy();
        }
      });
      res.on('end', () => {
        try {
          const reply = JSON.parse(body);
          if (reply.status !== (['get_remote_device', 'get_qr_info'].includes(endpoint) ? 0 : 200)) return invalid();
          const data = params ? reply.data : JSON.parse(reply.data);
          if (!data || typeof data !== 'object' || Array.isArray(data)) return invalid();
          resolve(data);
        } catch { invalid(); }
      });
    });
    req.on('error', reject);
    const timeout = setTimeout(() => {
      reject({ code: 'ETIMEDOUT' });
      req.destroy();
    }, 2000);
    req.on('close', () => clearTimeout(timeout));
  });
}

function connected(device) {
  return typeof device?.device_id === 'string' && device.device_id.trim() !== '' &&
    device.connected === true &&
    (device.online === undefined || device.online === true);
}

function describe(device, local, error) {
  const state = { connected: connected(device), available: !!device };
  if (!state.available) state.message = diagnostic(error);
  const pcName = local?.deviceName || local?.local_device_name;
  if (typeof pcName === 'string') state.pcName = pcName;
  if (!state.connected) return state;
  if (typeof device.device_name === 'string') state.name = device.device_name;
  let info = device.batteryInfo;
  if (typeof info === 'string') {
    try { info = JSON.parse(info); } catch { return state; }
  }
  const level = info?.batteryLevel ?? device.batteryLevel;
  if (Number.isFinite(level) && level >= 0 && level <= 100) state.battery = level;
  return state;
}

function privateAddress(ip) {
  if (!isIPv4(ip)) return false;
  const [a, b, , host] = ip.split('.').map(Number);
  return host !== 0 && host !== 255 && (a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168));
}

module.exports = (dialog, load = () => require('../neon-bridge/usb-transfer.js'), options = {}) => {
  const request = options.request || dsp;
  const prefs = createPreferences(options);
  const android = require('./android-wifi.js')();
  const menuActions = menu.create(dialog, load);
  const relay = require('./android-notifications.js')(options.notify);
  async function selectedPhone() {
    const usb = await menuActions.usbStatus();
    const key = prefs.androidKey();
    if (usb.connected || !key) return usb;
    const wifi = await android.status(key).catch(() => null);
    return key === prefs.androidKey() && wifi ? wifi : usb;
  }
  async function mirrorTransport(serial) {
    if (!serial.startsWith('wifi:')) return load().transport(serial);
    if (!prefs.androidKey()) throw new Error('Miroir Android Wi-Fi désactivé');
    return android.transport(serial);
  }
  async function follow(phone) {
    const key = prefs.notificationKey();
    if (!key || !phone.connected || !options.notify) return relay.stop();
    const id = await mirrorTransport(phone.serial).catch(() => null);
    if (key === prefs.notificationKey()) await relay.follow(id, key, prefs.preview());
  }
  let session, manualId, forgottenId, lastIp, timer, reason;
  let startup = prefs.snapshot().autoSearch;
  let deferred, probeTimer;
  const cancelDeferred = () => { clearTimeout(deferred); deferred = undefined; };
  let pending = Promise.resolve();
  // Ordonner les observations DSP : une réponse tardive ne doit pas restaurer une session périmée.
  function enqueue(operation) {
    const result = pending.then(operation);
    pending = result.catch(() => {});
    return result;
  }

  async function stopSearch() {
    if (!timer) return;
    clearTimeout(probeTimer);
    clearTimeout(timer);
    timer = reason = undefined;
    await request('discovery_query', { is: 0 }).catch(() => {});
  }

  async function probeKnown(deadline, ip, remaining) {
    if (timer !== deadline || session || manualId || forgottenId) return;
    await request('probe_devices', { devices: [ip] }).catch(() => {});
    if (remaining > 1) {
      probeTimer = setTimeout(() => enqueue(() => probeKnown(deadline, ip, remaining - 1)),
        options.probeInterval ?? 8000);
      probeTimer.unref();
    }
  }

  async function search(source) {
    try {
      if (!timer) {
        await request('discovery_query', { is: 5 });
        reason = source;
        cancelDeferred();
        const deadline = setTimeout(() => enqueue(() => timer === deadline && stopSearch()), options.duration ?? 30000);
        timer = deadline;
        timer.unref();
        // Adresse de la dernière session uniquement en mémoire ; DSP vérifie aussi le sous-réseau.
        if (source === 'retry' && lastIp) await probeKnown(deadline, lastIp, 3);
      }
      return { ok: true, message: 'Sur le téléphone, ouvrez O+ Connect et sélectionnez ce PC.' };
    } catch (error) { return { ok: false, message: diagnostic(error) }; }
  }

  async function automatic(source, attempts = 3) {
    const result = await search(source);
    if (!result.ok && attempts > 1) {
      reason = source;
      const retry = setTimeout(() => enqueue(() => {
        if (deferred === retry) return automatic(source, attempts - 1);
      }), 3000);
      deferred = retry;
      retry.unref();
    }
  }

  async function observe(device) {
    if (connected(device)) {
      startup = false;
      cancelDeferred();
      if (session?.id !== device.device_id || session.generation !== device.desktop_session) {
        session = { id: device.device_id, generation: device.desktop_session, token: randomUUID() };
        if (manualId !== session.id) manualId = undefined;
        if (forgottenId !== session.id) forgottenId = undefined;
        lastIp = undefined;
      }
      if (!forgottenId) {
        prefs.remember(device.device_name);
        lastIp = [device.lan_ip, device.device_address].find(privateAddress);
      }
      await stopSearch();
      return;
    }
    const retry = session && !manualId && !forgottenId && prefs.snapshot().retry;
    session = undefined;
    if (device) manualId = forgottenId = undefined;
    if (startup || retry) {
      const source = startup ? 'autoSearch' : 'retry';
      startup = false;
      await automatic(source);
    }
    lastIp = undefined;
  }

  async function lan() {
    const [remote, local] = await Promise.all([
      request('get_remote_device').then(device => ({ device }), error => ({ error })),
      request('get_local_device').catch(() => null),
    ]);
    await observe(remote.device);
    const state = describe(remote.device, local, remote.error);
    if (session) state.token = session.token;
    else if (timer && local?.lan_phone_seen === true) state.phoneSeen = true;
    return { ...state, ...prefs.snapshot(), searching: !!timer };
  }

  async function remote(token) {
    if (!session || session.token !== token || manualId) return null;
    const device = await request('get_remote_device').catch(() => null);
    await observe(device);
    return session?.token === token ? device : null;
  }

  async function wifiQr() {
    if (session) return null;
    const info = (await request('get_qr_info')).lan_connect;
    if (!info || !privateAddress(info.ip) || !Number.isInteger(info.port) ||
        info.port < 1 || info.port > 65535 || !/^[a-f0-9]{12}$/i.test(info.device_id) ||
        !Object.values(require('os').networkInterfaces()).flat().some(n => n.address === info.ip && !n.internal)) {
      return null;
    }
    const lan_connect = {
      addr: info.ip + ':' + info.port, ssid: '', dvd: info.device_id.toUpperCase(),
      d_type: 6, name: encodeURIComponent(String(info.device_name).slice(0, 64)),
      model: /^[a-f0-9]{6}$/i.test(info.model) ? info.model : '', ver: 1,
      acc: '000000', cp: 'linux', lang: 'fr-FR',
    };
    const qr = require('qrcode-generator')(0, 'M');
    qr.addData('https://pc-assistant-eu.allawnofs.com/h5/index.html?param=' + JSON.stringify({ lan_connect }));
    qr.make();
    const indices = Array.from({ length: qr.getModuleCount() }, (_, i) => i);
    return indices.map(y => indices.map(x => qr.isDark(y, x)));
  }

  async function disconnect() {
    startup = false;
    cancelDeferred();
    await stopSearch();
    try {
      const device = await request('get_remote_device');
      if (!connected(device)) {
        session = undefined;
        return { ok: false, message: 'Aucun téléphone connecté. Lancez la découverte réseau pour vous connecter.' };
      }
      manualId = device.device_id;
      session = undefined;
      await request('stop_connection', { connect_type: 0, device_id: device.device_id, add_blacklist: 0, is_sticky: 0 });
      return { ok: true, message: 'Déconnexion demandée.' };
    } catch (error) {
      session = manualId = undefined;
      return { ok: false, message: diagnostic(error) };
    }
  }

  async function preference(key, value) {
    if (key === 'phoneNotifications' || key === 'notificationPreview') {
      if (!['on', 'off'].includes(value)) return { ok: false, message: 'Préférence invalide.' };
      let target = prefs.notificationKey();
      let preview = false;
      if (key === 'notificationPreview') {
        if (!target) return { ok: false, message: 'Activez d’abord les notifications Android.' };
        preview = value === 'on';
      } else if (value === 'off') target = null;
      else {
        try {
          const phone = await selectedPhone();
          if (!phone.connected) throw new Error();
          target = await relay.identity(await mirrorTransport(phone.serial));
        } catch { return { ok: false, message: 'Connectez le téléphone Android autorisé en USB ou Wi-Fi.' }; }
      }
      const result = prefs.setNotifications(target, preview);
      if (result.ok) {
        relay.stop();
        if (target) await follow(await selectedPhone());
      }
      return result;
    }
    if (key === 'androidWifi') {
      if (value === 'off') {
        android.clear();
        relay.stop();
        return prefs.setAndroidKey(null);
      }
      if (value !== 'on') return { ok: false, message: 'Préférence invalide.' };
      const usb = await menuActions.usbStatus();
      if (!usb.connected) return { ok: false, message: 'Branchez un seul téléphone autorisé en USB.' };
      const fingerprint = await android.enroll(usb.serial).catch(() => null);
      if (!fingerprint) return { ok: false, message: 'Vérifiez que le débogage sans fil est activé et que ce PC est déjà associé dans Android.' };
      return prefs.setAndroidKey(fingerprint);
    }
    const result = await prefs.preference(key, value);
    if (result.ok && key === 'forget') {
      android.clear();
      relay.stop();
      clearTimeout(probeTimer);
      if (reason === 'retry' || reason === 'autoSearch') {
        cancelDeferred();
        await stopSearch();
      }
      forgottenId = session?.id;
      lastIp = undefined;
    }
    if (result.ok && key === reason && value === 'off') {
      cancelDeferred();
      await stopSearch();
    }
    return result;
  }

  if (startup) enqueue(lan);
  return {
    wifiQr: () => enqueue(wifiQr),
    lan: () => enqueue(lan), discover: () => enqueue(() => search('manual')),
    disconnect: () => enqueue(disconnect), remote: token => enqueue(() => remote(token)),
    preferences: async () => ({ ...await prefs.preferences(), notificationReady: relay.ready() }),
    stopNotifications: relay.stop,
    preference: (key, value) => enqueue(() => preference(key, value)),
    ...menuActions,
    async usbStatus() {
      const phone = await selectedPhone();
      await follow(phone);
      return phone;
    },
    mirrorTransport,
  };
};
