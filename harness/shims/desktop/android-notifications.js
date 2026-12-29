'use strict';

const { execFile } = require('node:child_process');
const { createHash } = require('node:crypto');

function adb(id, command) {
  return new Promise((resolve, reject) => {
    if (!/^\d+$/.test(id)) return reject(new Error('Transport invalide'));
    execFile('adb', ['-t', id, 'shell', '-T', command], { timeout: 4500, maxBuffer: 256 * 1024 },
      (error, stdout) => error ? reject(new Error('Android indisponible')) : resolve(stdout));
  });
}

const digest = value => createHash('sha256').update(value).digest('hex');
const keyPattern = /^0\|([a-zA-Z0-9_.]+)\|-?\d+\|[^\r\n\x00-\x1f']{0,1024}\|\d+(?:\|[^\r\n\x00-\x1f']*)?$/;
const names = new Map(Object.entries({
  'com.android.shell': 'Android', 'com.whatsapp': 'WhatsApp', 'org.telegram.messenger': 'Telegram',
  'com.google.android.gm': 'Gmail', 'com.google.android.apps.messaging': 'Messages',
  'com.zhiliaoapp.musically': 'TikTok', 'com.instagram.android': 'Instagram',
  'org.thoughtcrime.securesms': 'Signal', 'com.facebook.orca': 'Messenger',
}));

function alertFor(pkg, record, preview) {
  const header = record.split('\n', 1)[0];
  if (!header.startsWith('NotificationRecord(') || !header.includes(` pkg=${pkg} `) ||
      !/\bimportance=[3-5]\b/.test(header) || /vis=SECRET/.test(header) ||
      /^\s*mIntercept=true/m.test(record)) return null;
  const flags = header.match(/\bflags=(0x[\da-f]+|\d+)\b/i)?.[1];
  if (flags === undefined || (Number(flags) & 0x242)) return null; // ongoing, foreground service, group summary
  const title = names.get(pkg) || pkg;
  const generic = { title, body: 'Nouvelle notification sur le téléphone' };
  if (!preview || !/^\s*mSensitiveContent=false\s*$/m.test(record)) return generic;
  const text = ['title', 'text'].map(field => {
    const line = record.match(new RegExp(`^ +android\\.${field}=(?:String|SpannableString|SpannedString) \\((.*)\\)\\r?$`, 'm'));
    return line?.[1].replace(/[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]/g, '').trim();
  }).filter(Boolean).join(' — ');
  return !text || /\b\d{4,8}\b/.test(text) ? generic : { title, body: text.slice(0, 240) };
}

module.exports = function notifications(notify, run = adb) {
  let current;
  function stop() {
    clearTimeout(current?.timer);
    current = undefined;
  }
  async function identity(id) {
    const serial = (await run(id, 'getprop ro.serialno')).trim();
    if (!serial || serial === 'unknown') throw new Error('Téléphone non identifié');
    return digest(serial);
  }
  async function poll(session) {
    try {
      const raw = await run(session.id, 'cmd notification list');
      if (current !== session) return;
      if (/^(?:Error|Exception|Permission Denial|Unknown command)/im.test(raw)) throw new Error();
      const keys = raw.split(/\r?\n/).filter(key => keyPattern.test(key));
      const previous = session.keys;
      session.keys = new Set(keys.map(digest));
      if (previous) {
        const fresh = keys.filter(key => !previous.has(digest(key)));
        for (const key of fresh.slice(-5)) {
          if (current !== session) return;
          const pkg = key.match(keyPattern)[1];
          if (pkg === 'android' || pkg === 'com.android.systemui') continue;
          const record = await run(session.id, `cmd notification get '${key}'`);
          if (current !== session) return;
          const alert = alertFor(pkg, record, session.preview);
          if (alert) notify(alert);
        }
      }
      session.ready = true;
      session.timer = setTimeout(() => poll(session), 3000);
      session.timer.unref?.();
    } catch {
      if (current === session) stop();
    }
  }
  async function follow(id, key, preview) {
    if (!id || !key) return stop();
    if (current?.id === id && current.key === key && current.preview === preview) return;
    stop();
    const session = current = { id, key, preview };
    try {
      const actual = await identity(id);
      if (current !== session) return;
      if (actual !== key) return stop();
      await poll(session);
    } catch { if (current === session) stop(); }
  }
  return { identity, follow, stop, ready: () => !!current?.ready };
};
