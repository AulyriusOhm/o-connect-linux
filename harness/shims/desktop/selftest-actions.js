'use strict';

const assert = require('assert').strict;
const http = require('http');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { once } = require('events');
const actions = require('./actions.js');

function usbFailure(result) {
  assert.deepEqual(result, { ok: false, message: result.message });
  assert.match(result.message, /\S/);
  assert.doesNotMatch(result.message, /USB1|\/pc\/|secret/);
}

async function test() {
  const messages = [], transfers = [];
  let loads = 0, response = 0, saves = 0;
  const dialog = {
    async showOpenDialog() { return { filePaths: ['/pc/source'] }; },
    async showSaveDialog() { saves++; return { filePath: '/pc/target' }; },
    async showMessageBox(opts) { messages.push(opts); return { response }; },
  };
  const files = [{ name: 'photo', size: 23 }];
  const usb = {
    async device() { return { serial: 'USB1', model: 'Phone' }; },
    async list(serial) { assert.equal(serial, 'USB1'); return files; },
    async pull(...args) { transfers.push(args); return { size: 23 }; },
    async push(...args) { transfers.push(args); return { size: 2 }; },
  };
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'actions-'));
  const api = actions(dialog, () => { loads++; return usb; }, { configDir: dir });
  const flags = { autoSearch: false, retry: false, searching: false };
  process.env.NEON_BRIDGE_DSP_IPC = path.join(dir, 'ipc');
  let data = {}, status = 0, commandStatus = 200;
  let stall = false;
  const commands = [];
  const server = http.createServer((req, res) => {
    if (stall) return;
    if (req.url === '/get_remote_device?scope=1&params=') {
      res.end(JSON.stringify({ status, data: JSON.stringify(data) }));
    } else if (req.url === '/get_local_device?scope=2&params=') {
      res.end(JSON.stringify({ status: 200, data: JSON.stringify({ deviceName: 'Bureau' }) }));
    } else {
      commands.push(req.url);
      res.end(JSON.stringify({ status: commandStatus, data: {} }));
    }
  });
  try {
    async function unavailable(pattern) {
      const [state, discovery, disconnect] = await Promise.all([api.lan(), api.discover(), api.disconnect()]);
      const { message } = state;
      assert.match(message, pattern);
      assert.doesNotMatch(message, /actions-|secret|Aucun téléphone/);
      assert.deepEqual(state, { ...flags, connected: false, available: false, message });
      assert.deepEqual(discovery, { ok: false, message });
      assert.deepEqual(disconnect, { ok: false, message });
    }
    await unavailable(/indisponible.*Relancez/);
    const get = http.get;
    try {
      for (const code of ['ECONNREFUSED', 'EACCES', 'EPERM']) {
        http.get = () => { throw Object.assign(new Error('/secret'), { code }); };
        await unavailable(code === 'ECONNREFUSED' ? /indisponible/ : /permissions/);
      }
    } finally { http.get = get; }
    server.listen(process.env.NEON_BRIDGE_DSP_IPC);
    await once(server, 'listening');
    stall = true;
    await unavailable(/tarde.*Réessayez/);
    stall = false;
    const available = { ...flags, available: true, pcName: 'Bureau' };
    assert.deepEqual(await api.lan(), { ...available, connected: false });
    assert.match((await api.disconnect()).message, /Aucun téléphone.*découverte/);
    assert.equal((await api.discover()).ok, true);
    assert.deepEqual(commands, ['/discovery_query?scope=1&params=eyJpcyI6NX0%3D']);
    data = { device_id: 'id', device_name: 'Téléphone', batteryInfo: '{"batteryLevel":0}' };
    assert.equal((await api.lan()).connected, false);
    data.connected = true;
    const first = await api.lan();
    const online = { ...available, token: first.token, knownName: 'Téléphone', connected: true, name: 'Téléphone' };
    assert.deepEqual(first, { ...online, battery: 0 });
    data.batteryInfo = { batteryLevel: 100 };
    assert.equal((await api.lan()).battery, 100);
    data.batteryInfo = 'malformed';
    assert.deepEqual(await api.lan(), online);
    data = { device_id: 'nouveau/+?é', connected: false };
    assert.equal((await api.disconnect()).ok, false);
    data.connected = true;
    status = '0';
    const invalid = await api.lan();
    assert.equal(invalid.available, false);
    assert.match(invalid.message, /invalide.*Relancez/);
    assert.deepEqual(await api.disconnect(), { ok: false, message: invalid.message });
    assert.equal(commands.length, 2);
    assert.equal(commands[1], '/discovery_query?scope=1&params=eyJpcyI6MH0%3D');
    status = 0;
    assert.equal((await api.disconnect('ignored')).ok, true);
    const stop = new URL(commands[2], 'http://localhost');
    assert.equal(stop.pathname, '/stop_connection');
    assert.equal(stop.searchParams.get('scope'), '1');
    assert.deepEqual(JSON.parse(Buffer.from(stop.searchParams.get('params'), 'base64').toString()),
      { device_id: data.device_id, connect_type: 0, add_blacklist: 0, is_sticky: 0 });
    commandStatus = 0;
    assert.deepEqual(await api.disconnect(), { ok: false, message: invalid.message });
    assert.deepEqual(await api.discover(), { ok: false, message: invalid.message });
  } finally {
    server.close();
    fs.rmSync(dir, { recursive: true, force: true });
  }
  assert.equal(loads, 0);
  assert.deepEqual(await api.usb(), { serial: 'USB1', model: 'Phone', files });
  usbFailure(await api.receive('other', 'photo'));
  usbFailure(await api.receive('USB1', '../photo'));
  assert.equal(saves, 0);
  assert.deepEqual(await api.send('USB1'), { ok: false, canceled: true });
  assert.match(messages.pop().detail, /\/pc\/source\nDestination : Phone .*\/OConnect\/source/);
  response = 1;
  usbFailure(await api.send(undefined));
  assert.deepEqual(transfers, []);
  const receiving = api.receive('USB1', 'photo', '/ignored');
  usbFailure(await api.trayItems[0].click());
  assert.deepEqual(await receiving, { ok: true });
  assert(messages.some(m => /\/OConnect\/photo\nDestination : \/pc\/target/.test(m.detail)));
  assert.deepEqual(await api.send('USB1', '/ignored'), { ok: true });
  assert.deepEqual(transfers, [['USB1', 'photo', '/pc/target'], ['USB1', '/pc/source']]);
  usb.device = async () => { throw new Error('/secret USB1'); };
  usbFailure(await api.usb());
  usbFailure(await api.receive('USB1', 'photo'));
  const trayError = await api.trayItems[1].click();
  usbFailure(trayError);
  const notification = messages.pop();
  assert.equal(notification.type, 'error');
  assert.equal(notification.message, trayError.message);
  console.log('Actions USB et LAN simulées : OK');
}

test().catch(error => { console.error(error); process.exitCode = 1; });
