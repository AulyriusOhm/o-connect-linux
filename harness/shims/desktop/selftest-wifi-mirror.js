'use strict';

const assert = require('node:assert/strict');
const http = require('node:http');
const { EventEmitter } = require('node:events');
const mirror = require('./wifi-mirror');

const phone = { connected: true, online: true, device_id: 'P1', lan_ip: '192.0.2.1', desktop_session: 'a'.repeat(32) };
const calls = [];
let respond = 200;
let state;
let hold;
const original = http.get;
http.get = (options, callback) => {
  assert.equal(options.socketPath, '/mock/cast');
  const [route, encoded] = options.path.split('?scope=1&params=');
  const params = JSON.parse(Buffer.from(encoded, 'base64'));
  calls.push({ route, params });
  const request = new EventEmitter();
  const reply = () => {
    const response = Object.assign(new EventEmitter(), { setEncoding() {}, statusCode: respond });
    callback(response);
    response.emit('data', JSON.stringify({ status: respond, data: { desktop_owner: params.desktop_owner, state } }));
    response.emit('end');
    request.emit('close');
  };
  if (hold) hold(reply);
  else queueMicrotask(reply);
  return request;
};

async function run() {
  process.env.CAST_IPC_SOCKET = '/mock/cast';
  let device = phone;
  const api = mirror(async token => token === 'current' ? device : null, () => assert.fail('aucune image locale'));
  assert.ok((await api.stop()).ok);
  assert.equal((await api.start('old')).ok, false);
  for (const change of [{ online: false }, { connected: false }, { device_id: '' }, { device_address: '192.0.2.2' }, { desktop_session: undefined }]) {
    device = { ...phone, ...change };
    assert.equal((await api.start('current')).ok, false);
  }
  device = phone;
  const before = api.start('current');
  await api.stop();
  assert.equal((await before).ok, false);
  assert.equal(calls.length, 0);
  const started = await api.start('current');
  assert.ok(started.ok);
  assert.match(started.message, /attente du partage/);
  assert.equal((await api.start('current')).ok, false);
  await Promise.all([api.stop(), api.stop()]);
  assert.deepEqual(calls.map(c => c.route), ['/desktop/start_mirror', '/desktop/stop_mirror']);
  assert.deepEqual(calls[0].params, calls[1].params);
  assert.equal(calls[0].params.deviceId, 'P1');
  assert.equal(calls[0].params.desktop_session, phone.desktop_session);
  respond = 404;
  assert.equal((await api.start('current')).ok, false);
  await api.stop();
  assert.equal(calls.length, 3);
  respond = 200;
  const held = new Promise(resolve => { hold = resolve; });
  const pending = api.start('current');
  const reply = await held;
  hold = null;
  const stopping = api.stop();
  reply();
  assert.equal((await pending).ok, false);
  assert.ok((await stopping).ok);
  assert.deepEqual(calls[3].params, calls[4].params);
  let n = 0;
  const changed = mirror(async () => ++n === 1 ? phone : null);
  assert.equal((await changed.start('current')).ok, false);
  assert.equal(calls[6].route, '/desktop/stop_mirror');
  assert.equal(calls.length, 7);
  const notices = [];
  const watched = mirror(async () => phone, payload => {
    notices.push(payload);
    state = 'closed';
  });
  state = 'visible';
  assert.ok((await watched.start('current')).ok);
  await new Promise(resolve => setTimeout(resolve, 1250));
  assert.deepEqual(notices, [{ visible: true }, { error: 'Miroir terminé.' }]);
  assert.equal(calls.at(-1).route, '/desktop/stop_mirror');
  console.log('Miroir Wi-Fi : ciblage, annulation et arrêt isolés OK');
}

run().finally(() => { http.get = original; }).catch(error => { console.error(error); process.exitCode = 1; });
