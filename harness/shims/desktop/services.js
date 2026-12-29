'use strict';

const linux = require('../neon-bridge/linux.js');
const fs = require('fs').promises;
const path = require('path');
const { randomUUID } = require('crypto');

const expired = { ok: false, message: 'Connexion Wi-Fi expirée. Sélectionnez à nouveau le téléphone.' };
const failure = { ok: false, message: 'Service indisponible. Réessayez depuis la connexion Wi-Fi.' };

function filesCheck(device) {
  if (typeof device.desktop_session !== 'string' || !device.desktop_session.trim() ||
      typeof device.desktop_files !== 'boolean') {
    return { ok: false, message: 'État du canal inconnu. Mettez à jour le service réseau du PC.' };
  }
  if (!device.desktop_files) {
    return { ok: false, message: 'Aucun canal de fichiers dédié à ce téléphone. Certains OPPO 17.x ne l’ouvrent pas.' };
  }
  return { ok: true, message: 'Canal de fichiers ouvert pour ce téléphone. Aucun fichier lu ni transféré.' };
}

function notifyTest() {
  const { Notification } = require('electron');
  if (!Notification.isSupported()) return { ok: false, message: 'Notifications locales indisponibles sur ce PC.' };
  const notification = new Notification({ title: 'O+ Connect', body: 'Test local des notifications du PC.' });
  notification.show();
  return { ok: true, message: 'Test demandé sur ce PC uniquement. Vérifiez les notifications du bureau.' };
}

module.exports = remote => {
  let pending = null;
  let choosing = null;

  async function revoke(item) {
    if (item.revoking) return item.revoking;
    item.revoking = (async () => {
      await item.request;
      const reply = await linux._dspRequest('/file_transfer_cancel', { session_code: item.code });
      if (!reply.ok || !Number.isInteger(reply.data?.revoked) || reply.data.revoked < 0) return false;
      clearTimeout(item.timer);
      if (pending === item) pending = null;
      return true;
    })().catch(() => false);
    const ok = await item.revoking;
    if (!ok) item.revoking = null;
    return ok;
  }

  async function sessionChanged(token) {
    if (choosing && choosing.token !== token) choosing.cancelled = true;
    if (pending && pending.token !== token) await revoke(pending);
  }

  async function current(token) {
    if (typeof token !== 'string' || !token.trim()) return null;
    const device = await remote(token);
    return device?.connected === true && device.online !== false &&
      typeof device.device_id === 'string' && device.device_id.trim() ? device : null;
  }

  async function sendFile(token, device) {
    if (pending || choosing) return { ok: false, message: 'Un partage est déjà en cours.' };
    if (!filesCheck(device).ok) return filesCheck(device);
    const choice = choosing = { token };
    const cancelled = { ok: false, message: 'Envoi annulé.' };
    const invalid = { ok: false, message: 'Choisissez un fichier ordinaire accessible, sans lien symbolique.' };
    const sameDevice = async () => {
      const next = await current(token);
      return !choice.cancelled && next?.device_id === device.device_id &&
        next.desktop_session === device.desktop_session && next.desktop_files === true;
    };
    try {
      const { dialog } = require('electron');
      const selected = await dialog.showOpenDialog({ title: 'Choisir un fichier à envoyer', properties: ['openFile'] });
      if (selected.canceled || selected.filePaths.length !== 1) return cancelled;
      const file = selected.filePaths[0];
      if (!path.isAbsolute(file)) return invalid;
      const before = await fs.lstat(file, { bigint: true });
      if (!before.isFile()) return invalid;
      if (!await sameDevice()) return expired;
      const label = text => text.replace(/[\x00-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069]/g, '�');
      const name = label(String(device.device_name || device.deviceName || 'Téléphone connecté')).slice(0, 100);
      const confirm = await dialog.showMessageBox({
        type: 'question', buttons: ['Annuler', 'Envoyer'], defaultId: 0, cancelId: 0,
        message: `Envoyer un fichier à « ${name} » ?`,
        detail: `${label(path.basename(file))} (${before.size} octets)\nAccès autorisé pendant cinq minutes au maximum.`,
      });
      if (confirm.response !== 1) return cancelled;
      if (!await sameDevice() || choice.cancelled) return expired;
      const after = await fs.lstat(file, { bigint: true });
      if (!after.isFile() || before.ino !== after.ino || before.dev !== after.dev || before.ctimeNs !== after.ctimeNs) return invalid;
      if (choice.cancelled) return expired;
      const code = randomUUID();
      const item = pending = { token, code };
      item.request = linux._dspRequest('/file_transfer_send', {
        desktop_session: device.desktop_session,
        desktop_identity: [before.dev, before.ino, before.ctimeNs].map(String),
        files: [{ path: file }], session_code: code,
      }, { timeout: 10000 }).catch(() => null);
      item.timer = setTimeout(async () => {
        await revoke(item);
        if (pending === item) pending = null;
      }, 300000);
      item.timer.unref();
      const reply = await item.request;
      if (item.revoking || pending !== item) return cancelled;
      if (!reply?.ok || reply.data?.cmd !== 2001 || reply.data.sessionCode !== code) {
        await revoke(item);
        return { ok: false, message: 'Demande non confirmée. Vérifiez le canal de fichiers.' };
      }
      if (!await sameDevice().catch(() => false) || item.revoking || pending !== item) {
        if (pending === item) await revoke(item);
        return expired;
      }
      return { ok: true, message: 'Demande envoyée. Réception non confirmée.' };
    } finally { choosing = null; }
  }

  async function services(token) {
    try {
      const device = await current(token);
      if (!device) return expired;
      const state = linux._desktopServiceState();
      return {
        ok: true,
        clipboard: state.listening ? 'Écoute locale active. Synchronisation non confirmée.'
          : state.clipboardAvailable ? 'Écoute du presse-papiers inactive sur ce PC.' : 'Lecture locale indisponible sur ce PC.',
        notifications: state.notificationsAvailable ? `Alertes locales suivies : ${state.alerts}. Pour le relais Android, ouvrez Paramètres → Notifications Android.`
          : 'Aucun outil de notification Linux disponible.',
        calls: `Alertes d’appel locales suivies : ${state.calls}. Audio des appels non pris en charge.`,
        files: pending?.token === token ? 'Partage demandé. Réception non confirmée.' : filesCheck(device).message,
        canSend: filesCheck(device).ok && !choosing && !pending,
        pendingFile: pending?.token === token,
      };
    } catch { return failure; }
  }

  async function serviceAction(token, action) {
    if (!['notifyTest', 'filesCheck', 'sendFile', 'cancelFile'].includes(action)) return { ok: false, message: 'Action inconnue.' };
    try {
      const device = await current(token);
      if (!device) return expired;
      if (action === 'notifyTest') return notifyTest();
      if (action === 'sendFile') return await sendFile(token, device);
      if (action === 'cancelFile') {
        if (pending?.token !== token) return { ok: false, message: 'Aucun partage à interrompre.' };
        return await revoke(pending)
          ? { ok: true, message: 'Accès fermé. Une copie déjà reçue reste sur le téléphone.' }
          : { ok: false, message: 'Fermeture de l’accès non confirmée. Réessayez.' };
      }
      if (pending?.token === token) return { ok: true, message: 'Partage demandé. Réception non confirmée.' };
      return filesCheck(device);
    } catch { return failure; }
  }

  return { services, serviceAction, sessionChanged };
};
