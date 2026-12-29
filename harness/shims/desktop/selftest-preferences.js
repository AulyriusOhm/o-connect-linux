'use strict';

const assert = require('assert').strict;
const fs = require('fs');
const os = require('os');
const path = require('path');
const actions = require('./actions.js');

async function test(configDir) {
  const commands = [];
  let device = {}, autostart = false, missing = false;
  const options = {
    configDir, duration: 100, probeInterval: 5,
    async exec(file, args) {
      assert.equal(file, '/usr/bin/oconnect');
      assert.equal(args[0], 'autostart');
      if (missing) throw new Error('secret');
      if (args[1] !== 'status') autostart = args[1] === 'on';
      return { stdout: `Démarrage automatique : ${autostart ? 'activé' : 'désactivé'}\nFichier : secret` };
    },
    async request(endpoint, params) {
      if (endpoint === 'get_remote_device') return device;
      if (endpoint === 'get_local_device') return {};
      commands.push([endpoint, params]);
      return {};
    },
  };
  let api = actions({}, null, options);
  assert.deepEqual(await api.preferences(), { autoSearch: false, retry: false, androidWifi: false, phoneNotifications: false, notificationPreview: null, notificationReady: false, autostart: false });
  await api.lan();
  assert.deepEqual(commands, []);
  for (const key of ['autoSearch', 'retry', 'autostart']) assert((await api.preference(key, 'on')).ok);
  assert.equal((await api.preferences()).autostart, true);
  assert((await api.preference('autostart', 'off')).ok);
  assert.equal((await api.preferences()).autostart, false);
  assert(!(await api.preference('autostart', 'anything')).ok);
  assert(!(await api.preference('unknown', 'on')).ok);
  missing = true;
  assert.equal((await api.preferences()).autostart, null);
  assert.doesNotMatch((await api.preference('autostart', 'on')).message, /secret/);
  api = actions({}, null, options);
  const start = ['discovery_query', { is: 5 }], stop = ['discovery_query', { is: 0 }];
  assert((await api.lan()).searching);
  await Promise.all([api.discover(), api.discover()]);
  assert.deepEqual(commands, [start]);
  await new Promise(resolve => setTimeout(resolve, 150));
  assert(!(await api.lan()).searching);
  assert.deepEqual(commands.splice(0), [start, stop]);
  device = { connected: true, device_id: 'secret', device_name: 'Téléphone', lan_ip: '192.168.1.7' };
  const { token, knownName } = await api.lan();
  assert.equal(knownName, device.device_name);
  assert(token && !token.includes(device.device_id));
  assert.equal(await api.remote(token), device);
  const file = path.join(configDir, 'desktop.json');
  assert.equal(fs.statSync(file).mode & 0o777, 0o600);
  assert.doesNotMatch(fs.readFileSync(file, 'utf8'), /secret|192\.168/);
  device = { ...device, desktop_session: 'new' };
  assert.equal(await api.remote(token), null);
  const renewed = (await api.lan()).token;
  device = { ...device, device_id: 'other' };
  assert.equal(await api.remote(renewed), null);
  const next = (await api.lan()).token;
  assert.notEqual(next, token);
  device = {};
  await Promise.all([api.lan(), api.lan()]);
  assert.equal(await api.remote(next), null);
  await new Promise(resolve => setTimeout(resolve, 35));
  const probe = ['probe_devices', { devices: ['192.168.1.7'] }];
  assert.deepEqual(commands.splice(0), [start, probe, probe, probe]);
  device = { connected: true, device_id: 'other', device_name: 'Téléphone', lan_ip: '203.0.113.8' };
  assert.notEqual((await api.lan()).token, next);
  assert.deepEqual(commands.splice(0), [stop]);
  device = {};
  await api.lan();
  await api.preference('retry', 'off');
  assert.deepEqual(commands.splice(0), [start, stop]);
  await api.preference('retry', 'on');
  device = { connected: true, device_id: 'other', device_name: 'Téléphone' };
  await api.lan();
  assert((await api.preference('forget', 'on')).ok);
  assert.equal((await api.lan()).knownName, undefined);
  assert.equal((await api.preferences()).knownName, undefined);
  assert((await api.disconnect()).ok);
  await api.lan();
  device = {};
  await api.lan();
  assert.deepEqual(commands.map(([key]) => key), ['stop_connection']);
  commands.length = 0;
  device = { connected: true, device_id: 'known', device_name: 'Téléphone' };
  await api.lan();
  await api.preference('forget', 'on');
  device = {};
  await api.lan();
  assert.deepEqual(commands, []);
  console.log('Préférences, sessions et recherche Wi-Fi simulées : OK');
}

const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'preferences-'));
test(dir).finally(() => fs.rmSync(dir, { recursive: true, force: true }))
  .catch(error => { console.error(error); process.exitCode = 1; });
