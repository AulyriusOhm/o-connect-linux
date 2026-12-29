'use strict';

const assert = require('assert').strict;
const fs = require('fs');
const os = require('os');
const path = require('path');
const cp = require('child_process');
const original = cp.execFile;
let simulated;
cp.execFile = function (...args) {
  if (simulated) return args.at(-1)(Object.assign(new Error('/secret ABC'), simulated), '', simulated.stderr);
  return original.apply(this, args);
};
const usb = require('./usb-transfer');
cp.execFile = original;

async function test(root) {
  const adb = path.join(root, 'adb');
  fs.writeFileSync(adb, `#!${process.execPath}
const fs = require('fs');
const args = process.argv.slice(2);
if (args[0] === 'devices') {
  console.log('List of devices attached\\nTLS device model:Phone transport_id:5');
  if (!process.env.NONE) console.log('ABC ' + (process.env.USB_STATE || 'device') + ' usb:1-1 model:Test_Phone' + (process.env.NO_ID ? '' : ' transport_id:42'));
  if (process.env.MULTIPLE) console.log('XYZ device usb:1-2 transport_id:6');
  process.exit();
}
require('assert').deepStrictEqual(args.splice(0, 2), ['-t', '42']);
const map = s => s.replaceAll('/sdcard', __dirname + '/sdcard');
if (args[0] === 'shell') {
  require('assert').strictEqual(args[1], '-T');
  if (args[2] === 'dumpsys battery') return console.log('  level: 37\\r\\n  scale: 50');
  if (args[2] === 'getprop ro.build.version.release') return console.log('15');
  fs.writeFileSync(__dirname + '/folder-access', args[2]);
  process.exit(require('child_process').spawnSync('/bin/sh', ['-c', map(args[2])], {stdio:'inherit', cwd:__dirname, env:{PATH:'/bin:/usr/bin'}}).status);
}
require('assert')(['push','pull'].includes(args[0]));
fs.copyFileSync(map(args[1]), map(args[2]));
if (process.env.CORRUPT) fs.appendFileSync(map(args[2]), 'bad');
`, { mode: 0o700 });
  process.env.PATH = root;
  process.env.TMPDIR = root;
  for (const [error, pattern] of [
    [{ killed: true }, /Délai/], [{ code: 'ENOENT' }, /ADB introuvable/],
    [{ stderr: 'device ABC not found' }, /déconnecté/], [{ stderr: 'Permission denied' }, /refusé/],
    [{ stderr: 'Device or resource busy' }, /occupée/], [{ stderr: 'No space left on device' }, /Espace/],
    [{ stderr: 'unknown' }, /impossible/],
  ]) {
    simulated = { ...error, stderr: `${error.stderr || ''} /secret ABC` };
    await assert.rejects(usb.device(), e => {
      assert.match(usb.message(e), pattern);
      assert.doesNotMatch(e.message, /secret|ABC/);
      return true;
    });
  }
  simulated = undefined;
  process.env.NONE = '1';
  assert.match((await usb.usbStatus()).message, /Branchez/);
  delete process.env.NONE;
  process.env.USB_STATE = 'unauthorized';
  assert.match((await usb.usbStatus()).message, /autorisez/);
  process.env.USB_STATE = 'offline';
  assert.match((await usb.usbStatus()).message, /hors ligne/);
  delete process.env.USB_STATE;
  process.env.MULTIPLE = '1';
  await assert.rejects(usb.device(), /un seul/);
  assert.match((await usb.usbStatus()).message, /Plusieurs/);
  delete process.env.MULTIPLE;
  process.env.NO_ID = '1';
  await assert.rejects(usb.device(), /transport USB absent/);
  delete process.env.NO_ID;
  assert.deepEqual(await usb.device(), { serial: 'ABC', model: 'Test Phone' });
  assert.deepEqual(await usb.usbStatus(), { connected: true, serial: 'ABC', model: 'Test Phone', battery: 74, android: '15' });
  assert.equal(await usb.transport('ABC'), '42');
  await assert.rejects(usb.transport('XYZ'), /changé/);
  await assert.rejects(usb.transport(), /Sélectionnez/);
  assert(!fs.existsSync(path.join(root, 'folder-access')));
  await assert.rejects(usb.list('XYZ'), /changé/);
  assert.deepEqual(await usb.list('ABC'), []);
  const name = "L'été à Paris '$(touch bad) b";
  const src = path.join(root, name), dst = path.join(root, 'dst');
  const dir = path.join(root, 'sdcard/Download/OConnect');
  const data = Buffer.alloc(123456, 0xff);
  const info = { name, size: data.length };
  await assert.rejects(usb.push('ABC', src), /introuvable/);
  await assert.rejects(usb.pull('ABC', name, path.join(root, 'absent', 'dst')), /introuvable/);
  await assert.rejects(usb.pull('ABC', name, dst), /introuvable/);
  fs.writeFileSync(src, data);
  process.env.CORRUPT = '1';
  await assert.rejects(usb.push('ABC', src), /SHA-256/);
  assert.deepEqual(fs.readdirSync(dir), []);
  delete process.env.CORRUPT;
  assert.deepEqual(await usb.push('ABC', src), info);
  await assert.rejects(usb.push('ABC', src), /existe/);
  fs.symlinkSync(src, path.join(dir, 'link'));
  await assert.rejects(usb.push('ABC', path.join(dir, 'link')), /lien/);
  assert.deepEqual(await usb.list('ABC'), [info]);
  await assert.rejects(usb.pull('ABC', '../x', dst), /invalide/);
  await assert.rejects(usb.pull('ABC', 'link', dst), /lié/);
  process.env.CORRUPT = '1';
  await assert.rejects(usb.pull('ABC', name, dst), /SHA-256/);
  assert(!fs.existsSync(dst));
  delete process.env.CORRUPT;
  assert.deepEqual(await usb.pull('ABC', name, dst), info);
  await assert.rejects(usb.pull('ABC', name, dst), /existe/);
  assert.deepEqual(fs.readFileSync(dst), data);
  assert(!fs.existsSync(path.join(root, 'bad')));
  assert(!fs.readdirSync(root).some(n => n.startsWith('.oconnect-')));
  console.log('USB : tests ADB simulés réussis');
}

const root = fs.mkdtempSync(path.join(os.tmpdir(), 'usb-test-'));
test(root).finally(() => fs.rmSync(root, { recursive: true, force: true }));
