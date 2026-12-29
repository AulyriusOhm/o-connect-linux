'use strict';

const fs = require('fs');
const os = require('os');
const path = require('path');
const { randomUUID } = require('crypto');
const { execFile } = require('child_process');

// Le lanceur Electron enveloppe execFile sans conserver son promisify personnalisé.
function run(file, args, options) {
  return new Promise((resolve, reject) => {
    execFile(file, args, options, (error, stdout) => error ? reject(error) : resolve({ stdout }));
  });
}

function cleanName(value) {
  return typeof value === 'string' ? value.replace(/[\x00-\x1f\x7f]/g, '').trim().slice(0, 100) : '';
}

module.exports = ({ configDir, exec = run }) => {
  const root = process.env.XDG_CONFIG_HOME || path.join(os.homedir(), '.config');
  const dir = configDir || path.join(root, 'oconnect');
  const file = path.join(dir, 'desktop.json');
  let stored;
  try {
    const stat = fs.lstatSync(file);
    if (stat.isFile() && stat.size <= 4096) stored = JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch { /* Premier lancement ou configuration illisible : aucun automatisme. */ }
  let settings = { autoSearch: stored?.autoSearch === true, retry: stored?.retry === true };
  if (/^[a-f0-9]{64}$/.test(stored?.androidKey)) settings.androidKey = stored.androidKey;
  if (/^[a-f0-9]{64}$/.test(stored?.notificationKey)) {
    settings.notificationKey = stored.notificationKey;
    settings.notificationPreview = stored.notificationPreview === true;
  }
  const name = cleanName(stored?.knownName);
  if (name) settings.knownName = name;

  function save(next) {
    const tmp = `${file}.${randomUUID()}`;
    try {
      fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
      fs.writeFileSync(tmp, JSON.stringify(next), { mode: 0o600, flag: 'wx' });
      fs.renameSync(tmp, file);
      settings = next;
      return { ok: true, message: 'Préférences enregistrées.' };
    } catch {
      try { fs.unlinkSync(tmp); } catch { /* Aucun fichier temporaire. */ }
      return { ok: false, message: 'Impossible d’enregistrer les préférences.' };
    }
  }

  function remember(value) {
    const knownName = cleanName(value);
    if (knownName && knownName !== settings.knownName) save({ ...settings, knownName });
  }

  function launcher(value) {
    return exec('/usr/bin/oconnect', ['autostart', value], { timeout: 3000, maxBuffer: 16384 });
  }

  async function preferences() {
    let autostart = null;
    try {
      const { stdout } = await launcher('status');
      const status = stdout.split('\n')[0];
      if (status === 'Démarrage automatique : activé') autostart = true;
      if (status === 'Démarrage automatique : désactivé') autostart = false;
    } catch { /* Lanceur non installé ou inaccessible. */ }
    return { ...snapshot(), androidWifi: !!settings.androidKey, phoneNotifications: !!settings.notificationKey,
      notificationPreview: settings.notificationPreview ?? null, autostart };
  }

  async function preference(key, value) {
    if (value === 'on' || value === 'off') {
      if (key === 'autoSearch' || key === 'retry') return save({ ...settings, [key]: value === 'on' });
      if (key === 'forget') return save({ autoSearch: settings.autoSearch, retry: settings.retry });
      if (key === 'autostart') {
        try {
          await launcher(value);
          return { ok: true, message: value === 'on' ? 'Démarrage automatique activé.' : 'Démarrage automatique désactivé.' };
        } catch { return { ok: false, message: 'Impossible de modifier le démarrage automatique.' }; }
      }
    }
    return { ok: false, message: 'Préférence invalide.' };
  }

  function snapshot() {
    const { androidKey, notificationKey, notificationPreview, ...publicSettings } = settings;
    return publicSettings;
  }
  return { preferences, preference, remember, snapshot,
    notificationKey: () => settings.notificationKey,
    preview: () => settings.notificationPreview === true,
    setNotifications: (key, preview = false) => save({ ...settings, notificationKey: key || undefined,
      notificationPreview: key ? preview : undefined }),
    androidKey: () => settings.androidKey,
    setAndroidKey: key => save({ ...settings, androidKey: key || undefined }),
  };
};
