'use strict';

const assert = require('assert').strict;
const Module = require('module');
process.env.NEON_BRIDGE_DRY_RUN = '1';
process.env.NEON_BRIDGE_DRY_RUN_LOG = '/dev/null';
process.env.NEON_BRIDGE_GDBUS_BIN = 'gdbus';
process.env.NEON_BRIDGE_NOTIFY_BACKEND = 'gdbus';
process.env.NEON_BRIDGE_CLIPBOARD_BACKEND = 'none';
const linux = require('../neon-bridge/linux.js');
const create = require('./services.js');

async function test() {
  const secret = 'privé-fictif';
  const device = { connected: true, device_id: secret, desktop_session: secret, desktop_files: false };
  let probes = 0;
  const { services, serviceAction, sessionChanged } = create(async token => {
    probes++;
    if (token === 'error') throw Error(secret);
    return token === secret ? device : null;
  });
  const shown = [];
  let supported = true;
  class Notification {
    static isSupported() { return supported; }
    constructor(options) { this.options = options; }
    show() { shown.push(this.options); }
  }
  const fs = require('fs').promises;
  const stat = fs.lstat;
  const request = linux._dspRequest;
  const calls = [];
  let regular = true, consent = false, change = false, reject = false;
  fs.lstat = async () => ({ isFile: () => regular, size: 12n, ino: 1n, dev: 2n, ctimeNs: 3n });
  const dialog = {
    async showOpenDialog() { return { filePaths: [`/${secret}`] }; },
    async showMessageBox(options) {
      assert.equal(options.defaultId, 0);
      if (change) await sessionChanged(null);
      return { response: consent ? 1 : 0 };
    },
  };
  linux._dspRequest = async (route, body) => {
    calls.push({ route, body });
    if (route === '/file_transfer_cancel') return { ok: true, data: { revoked: 1 } };
    if (reject) return { ok: false, msg: secret };
    return { ok: true, data: { cmd: 2001, sessionCode: body.session_code, files: [secret] } };
  };
  const load = Module._load;
  Module._load = function (name, ...args) {
    return name === 'electron' ? { Notification, dialog } : load.call(this, name, ...args);
  };
  try {
    assert.equal((await services(null)).ok, false);
    assert.equal((await serviceAction(secret, 'upload')).ok, false);
    assert.equal(probes, 0);
    assert.equal((await serviceAction('expired', 'notifyTest')).ok, false);
    assert(!JSON.stringify(await services('error')).includes(secret));
    linux.methods.createNotification({ title: secret, content: secret, id: 'notice' });
    linux.methods.createIncallNotification({ number: secret, id: 'call' });
    const state = await services(secret);
    assert(state.ok);
    assert.match(state.clipboard, /indisponible/);
    assert.match(state.notifications, /: 1/);
    assert.match(state.calls, /: 1/);
    assert.match(state.files, /17\.x/);
    assert(!JSON.stringify(state).includes(secret));
    const before = probes;
    assert.equal((await serviceAction(secret, 'filesCheck')).ok, false);
    device.desktop_files = true;
    const result = await serviceAction(secret, 'filesCheck');
    assert(result.ok && !result.message.includes(secret));
    assert.equal(probes, before + 2);
    const send = () => serviceAction(secret, 'sendFile');
    assert((await services(secret)).canSend);
    assert(!(await send()).ok);
    consent = true;
    regular = false;
    assert(!(await send()).ok);
    regular = true;
    change = true;
    assert(!(await send()).ok);
    change = false;
    assert.equal(calls.length, 0);
    const sent = await send();
    assert(sent.ok && !JSON.stringify(sent).includes(secret));
    assert.equal(calls[0].route, '/file_transfer_send');
    assert.equal(calls[0].body.desktop_session, secret);
    assert.deepEqual(calls[0].body.desktop_identity, ['2', '1', '3']);
    assert.match((await serviceAction(secret, 'filesCheck')).message, /Partage demandé/);
    assert.match((await services(secret)).files, /Partage demandé/);
    assert.deepEqual(calls[0].body.files, [{ path: `/${secret}` }]);
    assert((await services(secret)).pendingFile);
    assert(!(await send()).ok);
    await sessionChanged(secret);
    assert.equal(calls.length, 1);
    assert((await serviceAction(secret, 'cancelFile')).ok);
    assert.equal(calls[1].route, '/file_transfer_cancel');
    assert.equal(calls[1].body.session_code, calls[0].body.session_code);
    assert(!(await services(secret)).pendingFile);
    assert((await send()).ok);
    await sessionChanged(null);
    assert.equal(calls[3].route, '/file_transfer_cancel');
    assert.notEqual(calls[3].body.session_code, calls[1].body.session_code);
    reject = true;
    const refused = await send();
    assert(!refused.ok && !JSON.stringify(refused).includes(secret));
    assert.equal(calls[5].route, '/file_transfer_cancel');
    delete device.desktop_session;
    assert(!(await send()).ok);
    assert.equal((await serviceAction(secret, 'filesCheck')).ok, false);
    assert.equal(shown.length, 0);
    assert((await serviceAction(secret, 'notifyTest')).ok);
    assert.equal(shown.length, 1);
    assert(!JSON.stringify(shown).includes(secret));
    supported = false;
    assert.equal((await serviceAction(secret, 'notifyTest')).ok, false);
    device.connected = false;
    assert.equal((await services(secret)).ok, false);
    assert.equal(shown.length, 1);
  } finally {
    fs.lstat = stat;
    linux._dspRequest = request;
    Module._load = load;
    linux.shutdown();
  }
}

test().then(() => console.log('Services Wi-Fi : OK')).catch(error => { console.error(error); process.exitCode = 1; });
