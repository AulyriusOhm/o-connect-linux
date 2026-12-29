'use strict';

const assert = require('node:assert/strict');
const create = require('./android-notifications');

async function run() {
  const alerts = [];
  const keys = ['0|com.android.shell|2020|existing|2000'];
  let serial = 'phone', reads = 0, flags = '0', sensitive = false, text = 'Test Android';
  const relay = create(alert => alerts.push(alert), async (id, command) => {
    assert.equal(id, '7');
    if (command === 'getprop ro.serialno') return serial;
    if (command === 'cmd notification list') return keys.join('\n');
    assert.match(command, /^cmd notification get '0\|com.android.shell\|2020\|test\d+\|2000'$/);
    reads++;
    return `NotificationRecord(x: pkg=com.android.shell importance=3 flags=${flags} vis=PRIVATE)\n  mSensitiveContent=${sensitive}\n  android.title=String (Titre)\n  android.text=String (${text})`;
  });
  const { setTimeout, clearTimeout } = global;
  let tick;
  global.setTimeout = cb => (tick = cb);
  global.clearTimeout = () => { tick = null; };
  const next = async () => {
    keys.push(`0|com.android.shell|2020|test${keys.length}|2000`);
    await tick();
  };
  try {
    const key = await relay.identity('7');
    await relay.follow('7', key, false);
    assert(relay.ready());
    keys.push("0|com.android.shell|2020|' ; exit|2000", '10|com.android.shell|2020|work|2000');
    await tick();
    assert.equal(reads, 0);
    await next();
    await tick();
    assert.deepEqual(alerts, [{ title: 'Android', body: 'Nouvelle notification sur le téléphone' }]);
    await relay.follow('7', key, true);
    await next();
    assert.equal(alerts.at(-1).body, 'Titre — Test Android');
    flags = '0x200';
    await next();
    assert.equal(alerts.length, 2);
    flags = '0';
    sensitive = true;
    await next();
    assert.deepEqual(alerts.at(-1), alerts[0]);
    sensitive = false;
    text = 'Code 123456';
    await next();
    assert.deepEqual(alerts.at(-1), alerts[0]);
    relay.stop();
    assert(!tick && !relay.ready());
    serial = 'other';
    await relay.follow('7', key, true);
    assert(!tick && !relay.ready());
    serial = 'phone';
    await relay.follow('7', key, true);
    const pending = tick();
    relay.stop();
    await pending;
    assert(!tick && !relay.ready());
    console.log('Notifications Android : identité, historique, doublons, confidentialité et arrêt OK');
  } finally { Object.assign(global, { setTimeout, clearTimeout }); }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
