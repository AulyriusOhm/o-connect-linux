'use strict';

const http = require('http');
const { isIPv4 } = require('net');
const { randomUUID } = require('crypto');

function cast(action, params) {
  const socketPath = process.env.CAST_IPC_SOCKET || '/tmp/oplus-cast-ipc';
  // Un ancien service doit répondre 404, jamais basculer vers le miroir global.
  const path = `/desktop/${action}?scope=1&params=${Buffer.from(JSON.stringify(params)).toString('base64')}`;
  return new Promise((resolve, reject) => {
    const req = http.get({ socketPath, path, agent: false }, res => {
      let text = '';
      res.setEncoding('utf8');
      res.on('error', reject);
      res.on('data', chunk => {
        text += chunk;
        if (text.length > 16384) req.destroy(new Error('IPC'));
      });
      res.on('end', () => {
        try {
          const reply = JSON.parse(text);
          resolve(res.statusCode === 200 && reply.status === 200 &&
            reply.data?.desktop_owner === params.desktop_owner &&
            (action === 'mirror_status' ? reply.data.state : true));
        } catch { reject(new Error('IPC')); }
      });
    });
    const timer = setTimeout(() => req.destroy(new Error('IPC')), 2000);
    req.on('close', () => clearTimeout(timer));
    req.on('error', reject);
  });
}

function target(device) {
  const id = device?.device_id;
  const ip = device?.lan_ip;
  if (device?.connected !== true || device.online !== true || typeof id !== 'string' ||
      !id.trim() || id.length > 256 || !isIPv4(ip) ||
      typeof device.desktop_session !== 'string' || !/^[a-f0-9]{32}$/.test(device.desktop_session) ||
      (device.deviceId && device.deviceId !== id) ||
      [device.ip, device.deviceIp, device.device_address].some(value => value && value !== ip)) return null;
  return { deviceId: id.toUpperCase(), remote_device_ip: ip, desktop_session: device.desktop_session };
}

module.exports = (remote, emit) => {
  let current;
  const idle = { ok: true, message: 'Aucun miroir Wi-Fi en cours.' };
  const cancelled = { ok: false, message: 'Demande de miroir annulée.' };

  function monitor(job) {
    job.timer = setTimeout(async () => {
      const state = await cast('mirror_status', job.params).catch(() => null);
      if (current !== job || job.cancelled) return;
      if (state === 'visible' || state === 'waiting') {
        if (state === 'visible' && !job.visible) {
          job.visible = true;
          emit({ visible: true });
        }
        monitor(job);
        return;
      }
      const result = await stop();
      if (!current) emit({ error: !result.ok ? result.message : job.visible ?
        'Miroir terminé.' : 'Miroir interrompu. Vérifiez le téléphone.' });
    }, 500);
    job.timer.unref();
  }

  async function release(job) {
    if (job.sent) {
      const stopped = await cast('stop_mirror', job.params).catch(() => false);
      if (!stopped) return { ok: false, message: 'Arrêt non confirmé. Arrêtez le partage sur le téléphone.' };
    }
    if (current === job) current = null;
    return { ok: true, message: 'Demande de miroir Wi-Fi arrêtée.' };
  }

  async function request(job, token) {
    try {
      const device = target(await remote(token));
      if (job.cancelled) return cancelled;
      if (!device) return { ok: false, message: 'Reconnectez un seul téléphone Wi-Fi autorisé.' };
      job.params = { ...device, desktop_owner: randomUUID() };
      job.sent = true;
      if (!await cast('start_mirror', job.params)) {
        job.sent = false;
        return { ok: false, message: 'Miroir indisponible. Vérifiez le service et les partages en cours.' };
      }
      job.accepted = true;
      if (job.cancelled) return cancelled;
      const after = target(await remote(token));
      if (job.cancelled) return cancelled;
      if (!after || after.desktop_session !== device.desktop_session || after.deviceId !== device.deviceId ||
          after.remote_device_ip !== device.remote_device_ip) {
        const result = await release(job);
        return result.ok ? cancelled : result;
      }
      monitor(job);
      return { ok: true, message: 'En attente du partage. Confirmez sur le téléphone si nécessaire.' };
    } catch (error) {
      if (!job.accepted && (error.code === 'ENOENT' || error.code === 'ECONNREFUSED')) job.sent = false;
      if (job.cancelled) return cancelled;
      const result = await release(job);
      return result.ok ? { ok: false, message: 'Service de miroir Wi-Fi indisponible.' } : result;
    } finally {
      if (!job.sent && current === job) current = null;
    }
  }

  async function start(token) {
    if (current || typeof token !== 'string' || !token) return { ok: false, message: 'Vérifiez la connexion et arrêtez le miroir en cours.' };
    const job = current = {};
    job.pending = request(job, token);
    return job.pending;
  }

  async function stop() {
    const job = current;
    if (!job) return idle;
    job.cancelled = true;
    clearTimeout(job.timer);
    if (!job.stopping) job.stopping = job.pending.then(() => current === job ? release(job) : idle)
      .finally(() => { job.stopping = null; });
    return job.stopping;
  }

  return { start, stop };
};
