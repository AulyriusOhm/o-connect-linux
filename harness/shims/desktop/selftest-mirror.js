'use strict';

const assert = require('assert').strict;
const { EventEmitter } = require('events');
const { PassThrough } = require('stream');
const mirror = require('./mirror.js');

async function test() {
  const events = [], children = [];
  let resolve, power = 'mWakefulness=Awake\nmWakefulness=1', probe;
  const timers = new Map();
  const { setTimeout, clearTimeout } = global;
  global.setTimeout = (fn, delay) => timers.set(fn, delay) && fn;
  global.clearTimeout = fn => timers.delete(fn);
  function expire(delay) {
    const matches = [...timers.keys()].filter(fn => timers.get(fn) === delay);
    assert.equal(matches.length, 1);
    timers.delete(matches[0]);
    matches[0]();
  }
  const usb = { async transport(serial) {
    if (serial === 'pending') return new Promise(done => { resolve = done; });
    if (serial === 'missing') throw new Error('/private/path');
    return serial === 'phone' ? '42' : '42 -s other';
  } };
  function launch(command, args, options) {
    assert(!options.shell);
    const child = Object.assign(new EventEmitter(), {
      stderr: options.stdio[2] === 'pipe' ? new PassThrough() : null,
      command, args, stdout: new PassThrough(), stdin: command === 'adb' ? null : new PassThrough(),
      exitCode: null, signalCode: null, kill(signal) { this.signalCode = signal; },
    });
    if (args.includes('dumpsys')) {
      assert.equal(command, 'adb');
      assert.deepEqual(args, ['-t', '42', 'shell', 'dumpsys', 'power']);
      probe = child;
      if (power !== null) queueMicrotask(() => {
        child.stdout.write(power);
        child.exitCode = 0;
        child.emit('close', 0);
      });
    } else children.push(child);
    return child;
  }
  const gestures = [];
  let screenshot;
  function execute(bin, args, options, done) {
    assert.equal(bin, 'adb');
    if (args.includes('screencap')) {
      assert.deepEqual(args, ['-t', '42', 'exec-out', 'screencap', '-p']);
      assert.equal(options.encoding, 'buffer');
      queueMicrotask(() => done(null, screenshot));
      return {};
    }
    assert.deepEqual(args.slice(0, 3), ['-t', '42', 'shell']);
    const cmd = args.slice(3);
    if (cmd[0] === 'input') gestures.push(cmd);
    queueMicrotask(() => done(null, cmd[0] === 'wm' ? 'Physical size: 1272x2772' : ''));
    return {};
  }
  const api = mirror(event => events.push(event), usb, launch, execute);
  try {
    for (const serial of ['', undefined, 'missing', 'invalid']) {
      const result = await api.start(serial);
      assert.equal(result.ok, false);
      assert(!result.message.includes('/private'));
    }
    const pending = api.start('pending');
    api.stop();
    resolve('42');
    assert.equal((await pending).ok, false);
    for (const state of ['Dozing\nmWakefulness=3', 'Asleep', '0', '3']) {
      power = `mWakefulness=${state}`;
      const result = await api.start('phone');
      assert.equal(result.ok, false);
      assert.match(result.message, /veille/);
    }
    power = null;
    const large = api.start('phone');
    await Promise.resolve();
    probe.stdout.write('Power Manager State:\r\n  mWakeful');
    probe.stdout.write('ness=Doz');
    assert.equal(probe.signalCode, null);
    probe.stdout.write('ing\r\nmWakefulness=1\n' + 'x'.repeat(530000));
    assert.equal(probe.signalCode, 'SIGKILL');
    assert.match((await large).message, /veille/);
    const stopped = api.start('phone');
    await Promise.resolve();
    api.stop();
    assert.equal((await stopped).ok, false);
    assert.equal(probe.signalCode, 'SIGKILL');
    assert.equal(children.length, 0);
    power = 'mWakefulness=Awake\nmWakefulness=1';
    assert((await api.start('phone')).ok);
    const tap = JSON.stringify([0.5, 0.5, 0.5, 0.5, 0, 1272 / 2772]);
    assert.equal(await api.gesture(tap), false);
    const [adb, video] = children;
    assert.equal(adb.command, 'adb');
    assert.deepEqual(adb.args, ['-t', '42', 'exec-out', 'screenrecord', '--output-format=h264', '-']);
    assert.equal(video.command, 'ffmpeg');
    assert(video.args.includes('libopenh264'));
    adb.stdout.write('sample');
    assert.equal(video.stdin.read().toString(), 'sample');
    const jpeg = Buffer.from([255, 216, 1, 255, 217]);
    video.stdout.write(jpeg.subarray(0, 4));
    assert.equal(events.length, 0);
    video.stdout.write(Buffer.concat([jpeg.subarray(4), jpeg]));
    assert.deepEqual(events, [{ jpeg: new Uint8Array(jpeg) }]);
    assert.equal(await api.gesture(tap), true);
    assert.equal(await api.gesture('[1,0,0,1,250,0.46]'), true);
    for (const raw of ['{}', 'null', '[1,0,0,2,100,0.46]', '[1,0,0,1,0,2]', 'shell input']) {
      assert.equal(await api.gesture(raw), false);
    }
    assert.deepEqual(gestures, [['input', 'tap', '636', '1386'],
      ['input', 'swipe', '1271', '0', '0', '2771', '250']]);
    assert.deepEqual([...timers.values()], [185000, 12000]);
    expire(12000);
    await new Promise(setImmediate);
    assert.deepEqual([...timers.values()], [185000]);
    assert((await api.start('phone')).ok);
    assert(children.slice(0, 2).every(c => c.signalCode === 'SIGKILL'));
    adb.emit('close', 1);
    assert.equal(events.length, 1);
    children[3].emit('error', Object.assign(new Error(), { code: 'ENOENT' }));
    children[2].emit('close', 1);
    await new Promise(setImmediate);
    assert.equal(events.length, 2);
    assert.match(events[1].error, /FFmpeg introuvable/);
    await api.start('phone');
    children[5].stdout.write(Buffer.alloc(2 * 1024 * 1024 + 1));
    await new Promise(setImmediate);
    assert.match(events[2].error, /Décodage/);
    await api.start('phone');
    children[6].emit('close', 0);
    assert.match(events[3].error, /avant la première image/);
    power = null;
    const timeout = api.start('phone');
    await Promise.resolve();
    expire(3000);
    assert((await timeout).ok);
    assert.equal(probe.signalCode, 'SIGKILL');
    expire(10000);
    assert.match(events[4].error, /Aucune vidéo/);
    assert.equal(timers.size, 0);
    power = 'unknown';
    assert((await api.start('phone')).ok);
    children[10].stdout.write('sample');
    expire(10000);
    await new Promise(setImmediate);
    assert.match(events[5].error, /secours indisponible/);
    await api.start('phone');
    children[13].emit('close', 1);
    await new Promise(setImmediate);
    assert.match(events[6].error, /libopenh264/);
    await api.start('phone');
    children[14].emit('error', Object.assign(new Error('/private/path'), { code: 'ENOENT' }));
    assert.match(events[7].error, /^ADB introuvable/);
    await api.start('phone');
    children[17].stdout.write(jpeg);
    expire(185000);
    assert.match(events[9].error, /terminée/);
    await api.start('phone');
    api.stop();
    assert(children.every(c => c.signalCode === 'SIGKILL'));
    assert.equal(events.length, 10);
    for (const [text, pattern] of [['unknown option', /incompatible/], ['unable to create encoder', /encodeur/], ['Permission denied', /refusée/], ['x'.repeat(8192) + 'unknown option', /ADB/]]) {
      await api.start('phone');
      const capture = children.at(-2);
      capture.stderr.write('/private/ ' + text.slice(0, 4));
      capture.stderr.write(text.slice(4));
      capture.emit('close', 1);
      assert.match(events.at(-1).error, pattern);
      assert(!events.at(-1).error.includes('/private'));
    }
    for (const reason of ['sleep', 'offline', 'stop']) {
      power = 'unknown';
      await api.start('phone');
      const stream = children.at(-1);
      power = null;
      stream.stdout.write(jpeg);
      expire(12000);
      expire(3000);
      await new Promise(setImmediate);
      assert.deepEqual([...timers.values()], [185000]);
      stream.stdout.write(jpeg);
      expire(12000);
      const stale = probe;
      stream.stdout.write(jpeg);
      assert.equal(stale.signalCode, 'SIGKILL');
      expire(12000);
      stale.emit('close', 1);
      assert.equal(probe.signalCode, null);
      if (reason === 'sleep') probe.stdout.write('mWakefulness=Asleep\n');
      else if (reason === 'offline') {
        probe.stderr.write('adb: device offline /private');
        probe.emit('close', 1);
      } else api.stop();
      await new Promise(setImmediate);
      if (reason === 'stop') assert(events.at(-1).jpeg);
      else {
        assert.match(events.at(-1).error, reason === 'sleep' ? /veille/ : /déconnecté/);
        assert(!events.at(-1).error.includes('/private'));
      }
      assert.equal(stream.signalCode, 'SIGKILL');
      assert.equal(timers.size, 0);
    }
    power = 'Awake';
    screenshot = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=', 'base64');
    await api.start('phone');
    const decoder = children.at(-1);
    decoder.stdout.write(jpeg);
    decoder.emit('close', 1);
    await new Promise(setImmediate);
    assert.deepEqual(events.at(-1).png, new Uint8Array(screenshot));
    assert.equal(await api.gesture(tap), true);
    power = 'mWakefulness=Dozing';
    expire(100);
    await new Promise(setImmediate);
    assert.match(events.at(-1).error, /veille/);
    assert.equal(timers.size, 0);

    power = 'mWakefulness=Awake';
    let player;
    const native = mirror(event => events.push(event), { ...usb, nativeHeight: () => 900 },
      (bin, args, options) => {
        if (bin === 'adb') return launch(bin, args, options);
        assert.equal(bin, 'scrcpy');
        assert(args.includes('--serial=phone') && args.includes('--window-height=900'));
        assert(args.includes('--audio-source=playback') && !args.includes('--no-audio') && !args.includes('--audio-dup'));
        assert(args.includes('--no-clipboard-autosync') && args.includes('--no-power-on'));
        player = new EventEmitter();
        queueMicrotask(() => player.emit('spawn'));
        return player;
      }, (bin, args, options, done) => {
        assert.deepEqual(args, ['-t', '42', 'get-serialno']);
        queueMicrotask(() => done(null, 'phone\n'));
        return {};
      });
    assert((await native.start('phone')).ok);
    assert.deepEqual(events.at(-1), { visible: true });
    player.emit('close', 0);
    assert.deepEqual(events.at(-1), { finished: true });
    assert.equal(timers.size, 0);
  } finally {
    api.stop();
    Object.assign(global, { setTimeout, clearTimeout });
  }
}

test().catch(error => { console.error(error); process.exitCode = 1; });
