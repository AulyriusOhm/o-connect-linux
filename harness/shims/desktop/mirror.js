'use strict';

const { spawn, execFile } = require('child_process');
const { performance } = require('perf_hooks');

const usbError = 'Vérifiez ADB, la connexion USB et l’autorisation du téléphone.';
const videoError = 'Décodage impossible. Vérifiez FFmpeg et son décodeur libopenh264.';
const missingAdb = 'ADB introuvable. Installez les outils Android platform-tools.';
const missingVideo = 'FFmpeg introuvable. Installez FFmpeg avec le décodeur libopenh264.';
const asleep = 'Écran en veille. Réveillez et déverrouillez le téléphone, puis relancez le miroir.';
const early = 'Capture arrêtée avant la première image. Déverrouillez le téléphone et vérifiez la connexion ADB.';
const ended = 'Capture terminée. Relancez le miroir pour continuer.';
const cancelled = 'Démarrage annulé.';

const disconnected = 'Téléphone déconnecté. Rebranchez le câble USB et relancez le miroir.';

function readErrors(child) {
  let text = '';
  child.stderr.on('error', () => {});
  child.stderr.on('data', chunk => {
    if (text.length < 8192) text += chunk.subarray(0, 8192 - text.length).toString('latin1');
  });
  return () => text;
}

function captureError(text) {
  if (/permission denied|securityexception|not permitted|permission denial/i.test(text)) return 'Capture refusée. Vérifiez les autorisations de capture du téléphone.';
  if (/(unknown|invalid|unrecognized|unsupported) option/i.test(text)) return 'Option screenrecord incompatible. Vérifiez les mises à jour Android.';
  if (/encoder|mediacodec|configure codec/i.test(text)) return 'Échec de l’encodeur vidéo. Fermez les autres captures sur le téléphone et réessayez.';
}

module.exports = function mirror(emit, usb = require('../neon-bridge/usb-transfer.js'), launch = spawn, execute = execFile) {
  let current;

  function stop() {
    const session = current;
    if (!session) return;
    current = undefined;
    clearTimeout(session.timer);
    clearTimeout(session.idle);
    clearTimeout(session.first);
    session.cancelProbe?.();
    for (const child of session.children) {
      child.stdout?.destroy();
      child.stderr?.destroy();
      child.stdin?.destroy();
      if (child.exitCode === null && child.signalCode === null) child.kill('SIGKILL');
    }
  }

  function checkPower(session, id) {
    return new Promise(resolve => {
      const child = launch('adb', ['-t', id, 'shell', 'dumpsys', 'power'], { stdio: ['ignore', 'pipe', 'pipe'] });
      const stderr = readErrors(child);
      session.children.push(child);
      let output = '', remaining = 256 * 1024;
      const timer = setTimeout(() => finish(), 3000);
      function finish(message) {
        if (session.cancelProbe !== finish) return;
        clearTimeout(timer);
        delete session.cancelProbe;
        session.children = session.children.filter(c => c !== child);
        child.stderr.destroy();
        child.stdout?.destroy();
        if (child.exitCode === null && child.signalCode === null) child.kill('SIGKILL');
        resolve(message);
      }
      session.cancelProbe = finish;
      child.on('error', e => finish(e.code === 'ENOENT' ? missingAdb : usbError));
      child.stdout.on('error', () => finish());
      function inspect(lines) {
        const state = lines.match(/\bmWakefulness[ \t]*=[ \t]*(\w+)/i)?.[1];
        if (state) finish(/^(Asleep|Dozing|0|3)$/i.test(state) ? asleep : undefined);
      }
      child.stdout.on('data', chunk => {
        output += chunk.subarray(0, remaining).toString('latin1');
        remaining -= chunk.length;
        const end = output.lastIndexOf('\n');
        if (end >= 0) {
          inspect(output.slice(0, end));
          output = output.slice(end + 1);
        }
        if (remaining <= 0) finish();
      });
      child.once('close', code => {
        if (code === 0) inspect(output);
        const lost = code && /device offline|device (?:'[^'\n]+' )?not found|no devices\/emulators found|no device with transport id|transport (?:id )?\d+ not found/i.test(stderr());
        finish(lost ? disconnected : undefined);
      });
    });
  }

  function command(session, ...args) {
    return new Promise(resolve => {
      const child = execute('adb', ['-t', session.id, ...args], { timeout: 3000 }, (error, stdout) => {
        session.children = session.children.filter(c => c !== child);
        resolve(error ? null : stdout);
      });
      session.children.push(child);
    });
  }

  async function gesture(raw) {
    const session = current;
    if (!session?.ready || session.busy || raw.length > 200) return false;
    let values;
    try { values = JSON.parse(raw); } catch { return false; }
    if (!Array.isArray(values) || values.length !== 6 ||
        !values.every(Number.isFinite) || values.slice(0, 4).some(v => v < 0 || v > 1)) return false;
    const [x, y, endX, endY, duration, ratio] = values;
    session.busy = true;
    try {
      const output = await command(session, 'shell', 'wm', 'size');
      const match = output?.match(/(\d+)x(\d+)/g)?.at(-1);
      if (current !== session || !match) return false;
      let [width, height] = match.split('x').map(Number);
      if ((ratio > 1) !== (width > height)) [width, height] = [height, width];
      if (!width || !height || Math.abs(width / height - ratio) > 0.03) return false;
      const point = (a, b) => [String(Math.round(a * (width - 1))), String(Math.round(b * (height - 1)))];
      const args = duration === 0 ? ['tap', ...point(x, y)] :
        ['swipe', ...point(x, y), ...point(endX, endY), String(Math.min(1200, Math.max(50, Math.round(duration))))];
      return await command(session, 'shell', 'input', ...args) !== null;
    } finally { session.busy = false; }
  }

  async function nativeMirror(session, serial) {
    const target = (await command(session, 'get-serialno'))?.trim();
    if (current !== session) return false;
    if (!target || /\s/.test(target) || target === 'unknown' ||
        (serial !== target && serial !== 'wifi:' + session.id)) throw new Error(disconnected);
    const child = launch('scrcpy', [
      '--serial=' + target, '--window-title=O+ Connect · Miroir',
      '--window-height=' + usb.nativeHeight(), '--max-size=1600', '--max-fps=60',
      '--no-power-on', '--audio-source=playback', '--no-clipboard-autosync',
    ], { stdio: 'ignore' });
    session.children.push(child);
    return new Promise((resolve, reject) => {
      let started = false;
      child.once('error', error => {
        if (error.code === 'ENOENT') resolve(false);
        else reject(error);
      });
      child.once('spawn', () => {
        started = true;
        if (current === session) emit({ visible: true });
        resolve(true);
      });
      child.once('close', code => {
        if (!started || current !== session) return;
        stop();
        emit(code === 0 ? { finished: true } : { error: 'Miroir interrompu. Vérifiez la connexion Android et scrcpy.' });
      });
    });
  }

  function snapshots(id, reason, deadline) {
    stop();
    const session = current = { id, children: [] };
    function finish(error) {
      if (current !== session) return;
      stop();
      emit({ error });
    }
    async function capture() {
      const warning = await checkPower(session, id);
      if (current !== session) return;
      if (warning) return finish(warning);
      const child = execute('adb', ['-t', id, 'exec-out', 'screencap', '-p'], {
        encoding: 'buffer', timeout: 6000, maxBuffer: 24 * 1024 * 1024,
      }, (error, png) => {
        if (current !== session) return;
        session.children = session.children.filter(c => c !== child);
        if (error || !Buffer.isBuffer(png) || png.length < 45 || png.readUInt32BE(0) !== 0x89504e47 ||
            png.readUInt32BE(png.length - 8) !== 0x49454e44) {
          return finish(reason + ' Capture Android de secours indisponible.');
        }
        session.ready = true;
        emit({ png: new Uint8Array(png) });
        if (current === session) session.idle = setTimeout(next, 100);
      });
      session.children.push(child);
    }
    session.timer = setTimeout(() => finish(ended), Math.max(0, deadline - performance.now()));
    function next() { capture().catch(() => finish(usbError)); }
    next();
  }

  async function start(serial) {
    stop();
    const session = current = { children: [] };
    function fail(error) {
      if (current !== session) return;
      if (error === videoError || error === missingVideo) {
        console.warn('[mirror] Repli Android :', error === missingVideo ? 'FFmpeg absent' :
          received ? 'flux interrompu' : bytes ? 'aucune image décodable' : 'décodeur indisponible');
        return snapshots(session.id, error, session.deadline);
      }
      stop();
      emit({ error });
    }
    let bytes = false, received = false;
    function run(command, args, error) {
      const child = launch(command, args, { stdio: [command === 'adb' ? 'ignore' : 'pipe', 'pipe', command === 'adb' ? 'pipe' : 'ignore'] });
      const stderr = command === 'adb' ? readErrors(child) : undefined;
      session.children.push(child);
      child.on('error', e => fail(e.code === 'ENOENT' ? (command === 'adb' ? missingAdb : missingVideo) : error));
      child.stdout?.on('error', () => fail(error));
      child.stdin?.on('error', () => fail(error));
      child.once('close', code => {
        const diagnosis = stderr && captureError(stderr());
        if (diagnosis && (!received || code !== 0)) return fail(diagnosis);
        if (command === 'ffmpeg' && code === 0 && received && performance.now() < session.deadline - 10000) return fail(videoError);
        if (!received && code === 0) return fail(command === 'adb' ? early : videoError);
        fail(code === 0 ? ended : error);
      });
      return child;
    }

    let error = usbError;
    try {
      if (typeof serial !== 'string' || !serial.trim()) throw new Error();
      const id = await usb.transport(serial);
      if (current !== session) return { ok: false, message: cancelled };
      if (typeof id !== 'string' || !/^\d+$/.test(id)) throw new Error();
      session.id = id;
      const warning = await checkPower(session, id);
      if (current !== session) return { ok: false, message: cancelled };
      if (warning) {
        stop();
        return { ok: false, message: warning };
      }
      if (usb.nativeHeight) {
        const native = await nativeMirror(session, serial);
        if (current !== session) return { ok: false, message: cancelled };
        if (native) return { ok: true };
      }
      session.deadline = performance.now() + 185000;
      const adb = run('adb', ['-t', id, 'exec-out', 'screenrecord', '--output-format=h264', '-'], usbError);
      error = videoError;
      const video = run('ffmpeg', ['-nostdin', '-loglevel', 'error', '-probesize', '32', '-analyzeduration', '1',
        '-f', 'h264', '-c:v', 'libopenh264', '-i', 'pipe:0', '-vf',
        'scale=960:960:force_original_aspect_ratio=decrease:force_divisible_by=2',
        '-fps_mode', 'passthrough', '-flush_packets', '1',
        '-q:v', '5', '-c:v', 'mjpeg', '-threads:v', '1', '-f', 'image2pipe', 'pipe:1'], videoError);
      const frame = Buffer.allocUnsafe(2 * 1024 * 1024);
      let size = 0, last = -Infinity;
      video.stdout.on('data', chunk => {
        if (current !== session) return;
        for (const byte of chunk) {
          if (size === frame.length) return fail(videoError);
          frame[size++] = byte;
          if (size < 2 || byte !== 0xd9 || frame[size - 2] !== 0xff) continue;
          if (frame[0] !== 0xff || frame[1] !== 0xd8) return fail(videoError);
          clearTimeout(session.idle);
          session.cancelProbe?.();
          const idle = session.idle = setTimeout(async () => {
            const message = await checkPower(session, id).catch(() => undefined);
            if (session.idle === idle && (message === asleep || message === disconnected)) fail(message);
          }, 12000);
          const now = performance.now();
          if (now - last >= 80) {
            if (!received) {
              received = session.ready = true;
              clearTimeout(session.first);
            }
            last = now;
            emit({ jpeg: new Uint8Array(frame.subarray(0, size)) });
            if (current !== session) return;
          }
          size = 0;
        }
      });
      session.timer = setTimeout(() => fail(ended), 185000);
      session.first = setTimeout(() => fail(bytes ? videoError :
        'Aucune vidéo reçue après 10 s. Réveillez le téléphone, vérifiez le câble USB et relancez le miroir.'), 10000);
      adb.stdout.once('data', () => { bytes = true; });
      adb.stdout.pipe(video.stdin);
      return { ok: true };
    } catch (cause) {
      if (current !== session) return { ok: false, message: cancelled };
      if (error === usbError && (cause?.code === 'ENOENT' || cause?.message?.startsWith('ADB introuvable'))) {
        error = missingAdb;
      } else if (error === videoError && cause?.code === 'ENOENT') {
        error = missingVideo;
      }
      stop();
      return { ok: false, message: error };
    }
  }
  return { start, stop, gesture };
};
