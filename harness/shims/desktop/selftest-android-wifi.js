'use strict';

const assert = require('node:assert/strict');
const androidWifi = require('./android-wifi');

async function test() {
  const name = 'adb-TEST123-random';
  let address = '192.168.1.7:31234';
  let service = `${name} _adb-tls-connect._tcp ${address}`;
  let transport = '', serial = 'TEST123';
  const attempts = [];
  const api = androidWifi(async (...args) => {
    switch (args[0]) {
      case 'mdns': return service;
      case 'devices': return `TEST123 device usb:1 transport_id:2\n${transport}`;
      case 'connect':
        attempts.push(args[1]);
        transport = `${address} device model:CPH2791 transport_id:42`;
        return 'connected';
      case '-t':
        assert.deepEqual(args, ['-t', '42', 'shell', 'getprop', 'ro.serialno']);
        return serial;
      default: assert.fail('Commande inattendue');
    }
  }, ip => ip.startsWith('192.168.1.'));
  assert.equal(await api.status(null), null);
  assert.equal(await api.enroll('OTHER'), null);
  assert.deepEqual(attempts, []);
  const key = await api.enroll(serial);
  assert.match(key, /^[a-f0-9]{64}$/);
  const phone = await api.status(key);
  assert.deepEqual(phone, { connected: true, serial: 'wifi:42', wireless: true, model: 'CPH2791' });
  assert.equal(await api.transport(phone.serial), '42');
  await assert.rejects(api.transport('wifi:43'));
  serial = 'OTHER';
  await assert.rejects(api.transport(phone.serial));
  serial = 'TEST123';
  api.clear();
  await assert.rejects(api.transport(phone.serial));
  transport = '';
  for (const invalid of [service.replace('connect', 'pairing'), service.replace('192.168.1.', '203.0.113.'), service + '\n' + service]) {
    const old = service;
    service = invalid;
    assert.equal(await api.status(key), null);
    service = old;
  }
  assert.deepEqual(attempts, [address]);
  address = '192.168.1.92:42118';
  service = `${name} _adb-tls-connect._tcp ${address}`;
  assert.deepEqual(await api.status(key), phone);
  assert.deepEqual(attempts, ['192.168.1.7:31234', address]);
  console.log('Reconnexion Android TLS : changement IP et port, cible et refus OK');
}

test().catch(error => { console.error(error); process.exitCode = 1; });
