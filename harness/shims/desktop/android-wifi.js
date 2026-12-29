'use strict';

const { execFile } = require('node:child_process');
const { createHash } = require('node:crypto');
const { isIPv4 } = require('node:net');
const os = require('node:os');

function adb(...args) {
  return new Promise((resolve, reject) => {
    execFile('adb', args, { timeout: 4000, maxBuffer: 65536 }, (error, stdout) => {
      if (error) reject(new Error('ADB indisponible'));
      else resolve(stdout.trim());
    });
  });
}

const hash = text => createHash('sha256').update(text).digest('hex');

function local(ip) {
  if (!isIPv4(ip)) return false;
  const number = value => value.split('.').reduce((n, octet) => (n << 8) | Number(octet), 0);
  return Object.values(os.networkInterfaces()).flat().some(n => n.family === 'IPv4' && !n.internal &&
    n.address !== ip && n.netmask !== '0.0.0.0' && ((number(n.address) ^ number(ip)) & number(n.netmask)) === 0);
}

// Le nom mDNS sert uniquement à retrouver le service. Android authentifie le PC ;
// on vérifie aussi le numéro de série du transport avant de proposer un miroir.
module.exports = function androidWifi(run = adb, onLan = local) {
  let current, retryAt = 0;
  async function find(match) {
    const candidates = [];
    for (const line of (await run('mdns', 'services')).split('\n')) {
      const [name, type, address] = line.trim().split(/\s+/);
      if (type !== '_adb-tls-connect._tcp' || !match(name)) continue;
      const [ip, port, extra] = (address || '').split(':');
      if (extra === undefined && onLan(ip) && /^\d{1,5}$/.test(port) && +port > 0 && +port <= 65535) {
        candidates.push({ name, address });
      }
    }
    return candidates.length === 1 ? candidates[0] : null;
  }
  async function resolve(service) {
    const devices = (await run('devices', '-l')).split('\n').map(l => l.trim().split(/\s+/));
    const matches = devices.filter(([id, state]) => state === 'device' &&
      (id === service.address || id === service.name + '._adb-tls-connect._tcp'));
    if (matches.length !== 1) return null;
    const id = matches[0].find(f => /^transport_id:\d+$/.test(f))?.slice(13);
    if (!id) return null;
    const serial = await run('-t', id, 'shell', 'getprop', 'ro.serialno');
    if (!serial || !service.name.startsWith(`adb-${serial}-`)) return null;
    return { id, serial, model: matches[0].find(f => f.startsWith('model:'))?.slice(6) || 'Android' };
  }
  async function connect(service) {
    const existing = await resolve(service);
    if (existing || Date.now() < retryAt) return existing;
    retryAt = Date.now() + 30000;
    await run('connect', service.address);
    return resolve(service);
  }
  return {
    async enroll(serial) {
      if (!serial) return null;
      const service = await find(name => name.startsWith(`adb-${serial}-`));
      if (!service || (await connect(service))?.serial !== serial) return null;
      return hash(service.name);
    },
    async status(key) {
      current = null;
      if (!key) return null;
      const service = await find(name => hash(name) === key);
      if (!service) return null;
      const phone = await connect(service);
      if (!phone) return null;
      current = { service, id: phone.id };
      return { connected: true, wireless: true, serial: 'wifi:' + phone.id, model: phone.model };
    },
    async transport(token) {
      const selected = current;
      if (!selected || token !== 'wifi:' + selected.id || (await resolve(selected.service))?.id !== selected.id || current !== selected) {
        throw new Error('Téléphone Wi-Fi indisponible');
      }
      return selected.id;
    },
    clear() { current = null; retryAt = 0; },
  };
};
