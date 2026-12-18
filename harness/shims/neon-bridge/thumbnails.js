'use strict';

const crypto = require('crypto');
const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');
const { spawnSync } = require('child_process');

const IMAGE_MIMES = {
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.png': 'image/png',
  '.webp': 'image/webp',
  '.gif': 'image/gif',
  '.bmp': 'image/bmp',
  '.svg': 'image/svg+xml',
  '.heic': 'image/heic',
  '.avif': 'image/avif',
};

const VIDEO_EXTS = new Set(['.mp4', '.mov', '.mkv', '.webm', '.3gp', '.avi', '.m4v', '.ts']);

function logLine(log, msg) {
  if (typeof log === 'function') {
    try { log(msg); return; } catch (_) {}
  }
  try { process.stderr.write('[neon-bridge] ' + msg + '\n'); } catch (_) {}
}

function dryRunEnabled() {
  return process.env.NEON_BRIDGE_DRY_RUN === '1';
}

function extOf(filePath) {
  try { return path.extname(String(filePath || '')).toLowerCase(); } catch (_) { return ''; }
}

function mimeFor(filePath) {
  return IMAGE_MIMES[extOf(filePath)] || '';
}

function kindOf(filePath) {
  const ext = extOf(filePath);
  if (IMAGE_MIMES[ext]) return 'image';
  if (VIDEO_EXTS.has(ext)) return 'video';
  return '';
}

function decodeBase64Path(raw) {
  if (typeof raw !== 'string' || !raw.trim()) return '';
  let text = raw.trim();
  try { text = decodeURIComponent(text); } catch (_) {}
  text = text.replace(/ /g, '+');
  text = text.replace(/-/g, '+').replace(/_/g, '/');
  text = text.replace(/[^A-Za-z0-9+/=]/g, '');
  if (!text) return '';
  const pad = text.length % 4;
  if (pad === 1) return '';
  if (pad) text += '='.repeat(4 - pad);
  let buf;
  try { buf = Buffer.from(text, 'base64'); } catch (_) { return ''; }
  if (!buf || buf.length === 0) return '';
  return buf.toString('utf8');
}

function normalizeFsPath(filePath) {
  if (typeof filePath !== 'string') return '';
  let p = filePath.trim();
  if (!p || p.includes('\0')) return '';
  if (!p.startsWith('/')) p = '/' + p;
  return p;
}

function statFile(filePath) {
  const p = normalizeFsPath(filePath);
  if (!p) return null;
  try {
    const st = fs.statSync(p);
    if (!st.isFile()) return null;
    return { path: p, size: st.size, mtimeMs: st.mtimeMs };
  } catch (_) {
    return null;
  }
}

function thumbDir() {
  const dir = process.env.NEON_BRIDGE_THUMBNAIL_DIR
    || path.join(os.tmpdir(), 'neon-bridge-thumbs');
  try { fs.mkdirSync(dir, { recursive: true }); } catch (_) {}
  return dir;
}

function findBin(envKey, names) {
  const forced = process.env[envKey];
  if (typeof forced === 'string' && forced.trim()) return forced.trim();
  const dirs = String(process.env.PATH || '/usr/bin:/bin').split(':').filter(Boolean);
  for (const name of names) {
    for (const dir of dirs) {
      try {
        fs.accessSync(path.join(dir, name), fs.constants.X_OK);
        return name;
      } catch (_) {}
    }
  }
  return '';
}

function runTool(bin, args, timeout) {
  if (!bin) return false;
  if (dryRunEnabled()) return false;
  try {
    const r = spawnSync(bin, args, {
      encoding: 'utf8',
      timeout: timeout || 4000,
      stdio: ['ignore', 'pipe', 'pipe'],
      windowsHide: true,
    });
    return !!(r && !r.error && r.status === 0);
  } catch (_) {
    return false;
  }
}

function gstThumbnail(target, width, height, out) {
  const gst = findBin('NEON_BRIDGE_GST_BIN', ['gst-launch-1.0']);
  if (!gst) return false;
  runTool(gst, ['-q', '-e', 'filesrc', 'location=' + target, '!', 'decodebin', '!',
    'videoconvert', '!', 'videoscale', '!', `video/x-raw,width=${width},height=${height}`,
    '!', 'jpegenc', '!', 'multifilesink', 'location=' + out, 'max-files=1'], 6000);
  try {
    return fs.existsSync(out) && fs.statSync(out).size > 0;
  } catch (_) {
    return false;
  }
}

function thumbCachePath(target, width, height, kind) {
  const base = path.basename(target);
  const key = crypto.createHash('sha1')
    .update(`${target}|${base}|${width}x${height}|${kind}|${extOf(target)}`)
    .digest('hex');
  return path.join(thumbDir(), key + '.jpg');
}

function imageThumbnail(target, width, height, log) {
  const out = thumbCachePath(target, width, height, 'image');
  if (fs.existsSync(out)) return { thumbnailPath: out, mime: 'image/jpeg', generated: true };
  const convert = findBin('NEON_BRIDGE_CONVERT_BIN', ['magick', 'convert']);
  const ffmpeg = findBin('NEON_BRIDGE_FFMPEG_BIN', ['ffmpeg']);
  let ok = false;
  if (convert) {
    const args = convert.endsWith('magick')
      ? [target, '-auto-orient', '-thumbnail', `${width}x${height}>`, '-quality', '82', 'jpg:' + out]
      : ['-quiet', target + '[0]', '-auto-orient', '-thumbnail', `${width}x${height}>`, '-quality', '82', 'jpg:' + out];
    ok = runTool(convert, args);
  }
  if (!ok && ffmpeg) {
    ok = runTool(ffmpeg, ['-v', 'error', '-y', '-i', target, '-frames:v', '1',
      '-vf', `scale='min(${width},iw)':'min(${height},ih)':force_original_aspect_ratio=decrease`,
      '-q:v', '4', out]);
  }
  if (!ok) ok = gstThumbnail(target, width, height, out);
  if (ok && fs.existsSync(out)) return { thumbnailPath: out, mime: 'image/jpeg', generated: true };
  const mime = mimeFor(target);
  if (!mime) return null;
  logLine(log, `thumbnail image sans outil de conversion, fichier d'origine servi : ${target}`);
  return { thumbnailPath: target, mime, generated: false };
}

function videoThumbnail(target, width, height, log) {
  const out = thumbCachePath(target, width, height, 'video');
  if (fs.existsSync(out)) return { thumbnailPath: out, mime: 'image/jpeg', generated: true };
  const ffmpeg = findBin('NEON_BRIDGE_FFMPEG_BIN', ['ffmpeg']);
  let ok = false;
  if (ffmpeg) {
    ok = runTool(ffmpeg, ['-v', 'error', '-y', '-ss', '0.5', '-i', target, '-frames:v', '1',
      '-vf', `scale='min(${width},iw)':'min(${height},ih)':force_original_aspect_ratio=decrease`,
      '-q:v', '4', out], 8000);
    if (!ok) {
      ok = runTool(ffmpeg, ['-v', 'error', '-y', '-i', target, '-frames:v', '1',
        '-vf', `scale='min(${width},iw)':'min(${height},ih)':force_original_aspect_ratio=decrease`,
        '-q:v', '4', out], 8000);
    }
  }
  if (ok && fs.existsSync(out)) return { thumbnailPath: out, mime: 'image/jpeg', generated: true };
  if (!ok) {
    const tool = findBin('NEON_BRIDGE_FFTHUMBNAILER_BIN', ['ffmpegthumbnailer']);
    if (tool) {
      ok = runTool(tool, ['-i', target, '-o', out, '-s', String(Math.max(width, height)), '-q', '5'], 8000);
    }
  }
  if (!ok) ok = gstThumbnail(target, width, height, out);
  if (ok && fs.existsSync(out)) return { thumbnailPath: out, mime: 'image/jpeg', generated: true };
  logLine(log, `thumbnail vidéo indisponible (ffmpeg/ffmpegthumbnailer/gst-launch-1.0) : ${target}`);
  return null;
}

function thumbnailFor(filePath, opts = {}) {
  const log = opts.log;
  const info = statFile(filePath);
  if (!info) return null;
  const kind = kindOf(info.path);
  if (!kind) return null;
  const width = Math.max(16, Math.min(2048, parseInt(opts.width, 10) || 200));
  const height = Math.max(16, Math.min(2048, parseInt(opts.height, 10) || 200));
  const res = kind === 'image'
    ? imageThumbnail(info.path, width, height, log)
    : videoThumbnail(info.path, width, height, log);
  if (!res || !res.thumbnailPath) return null;
  return {
    filePath: info.path,
    thumbnailPath: res.thumbnailPath,
    mime: res.mime || 'image/jpeg',
    width,
    height,
    kind,
  };
}

function fileSearchGetThumbnailsImpl(params, log) {
  let p = params;
  if (typeof p === 'string') {
    try { p = JSON.parse(p); } catch (_) { p = {}; }
  }
  if (!p || typeof p !== 'object') p = {};
  let list = p.filePaths;
  if (typeof list === 'string') list = [list];
  if (!Array.isArray(list)) list = [];
  const width = parseInt(p.width, 10) || 100;
  const height = parseInt(p.height, 10) || 100;
  const out = [];
  for (const fp of list) {
    const info = typeof fp === 'string' ? thumbnailFor(fp, { width, height, log }) : null;
    if (info) {
      out.push({
        filePath: info.filePath,
        thumbnailPath: info.thumbnailPath,
        width: info.width,
        height: info.height,
        mime: info.mime,
      });
    } else {
      out.push({ filePath: typeof fp === 'string' ? fp : '', thumbnailPath: '' });
    }
  }
  return out;
}

function sendJson(res, status, obj) {
  const body = JSON.stringify(obj);
  try {
    res.writeHead(status, {
      'Content-Type': 'application/json; charset=utf-8',
      'Content-Length': Buffer.byteLength(body),
      'Cache-Control': 'no-store',
      'Access-Control-Allow-Origin': '*',
    });
    res.end(body);
  } catch (_) {}
}

function serveFile(req, res, target, mime, log) {
  let st;
  try { st = fs.statSync(target); } catch (_) { return sendJson(res, 404, { error: 'thumbnail not found' }); }
  if (!st.isFile()) return sendJson(res, 404, { error: 'thumbnail not found' });
  const headers = {
    'Content-Type': mime || 'application/octet-stream',
    'Content-Length': st.size,
    'Cache-Control': 'public, max-age=86400',
    'Access-Control-Allow-Origin': '*',
  };
  if ((req.method || 'GET').toUpperCase() === 'HEAD') {
    try {
      res.writeHead(200, headers);
      res.end();
    } catch (_) {}
    return;
  }
  let stream;
  try {
    stream = fs.createReadStream(target);
  } catch (err) {
    logLine(log, `thumbnail flux impossible ${target}: ${err && err.message}`);
    return sendJson(res, 500, { error: 'thumbnail read error' });
  }
  stream.on('error', (err) => {
    logLine(log, `thumbnail erreur flux ${target}: ${err && err.message}`);
    try { sendJson(res, 500, { error: 'thumbnail read error' }); } catch (_) {}
  });
  try {
    res.writeHead(200, headers);
    stream.pipe(res);
  } catch (_) {}
}

function handleRequest(req, res, log) {
  const method = (req.method || 'GET').toUpperCase();
  if (method !== 'GET' && method !== 'HEAD') {
    return sendJson(res, 405, { error: 'method not allowed' });
  }
  const rawUrl = req.url || '/';
  const qIndex = rawUrl.indexOf('?');
  let rawPath = qIndex >= 0 ? rawUrl.slice(0, qIndex) : rawUrl;
  let query;
  try { query = new URLSearchParams(qIndex >= 0 ? rawUrl.slice(qIndex + 1) : ''); } catch (_) { query = new URLSearchParams(''); }
  try { rawPath = decodeURIComponent(rawPath); } catch (_) {}
  if (!rawPath.startsWith('/thumbnail')) {
    return sendJson(res, 404, { error: 'not found' });
  }
  const qPath = query.get('path');
  const width = Math.max(16, Math.min(2048, parseInt(query.get('width'), 10) || 200));
  const height = Math.max(16, Math.min(2048, parseInt(query.get('height'), 10) || 200));
  let encoded = '';
  if (rawPath === '/thumbnail' || rawPath === '/thumbnail/') {
    encoded = qPath || '';
  } else if (rawPath.startsWith('/thumbnail/')) {
    const rest = rawPath.slice('/thumbnail/'.length);
    const slash = rest.indexOf('/');
    if (slash < 0) {
      encoded = qPath || rest;
    } else {
      encoded = qPath || rest.slice(slash + 1);
    }
  }
  if (!encoded) return sendJson(res, 400, { error: 'path manquant' });
  const decoded = decodeBase64Path(encoded);
  if (!decoded) return sendJson(res, 400, { error: 'path base64 invalide' });
  const target = normalizeFsPath(decoded);
  if (!target) return sendJson(res, 400, { error: 'path invalide' });
  const kind = kindOf(target);
  if (!kind) return sendJson(res, 404, { error: 'type non pris en charge' });
  const info = thumbnailFor(target, { width, height, log });
  if (!info) return sendJson(res, 404, { error: 'thumbnail introuvable' });
  return serveFile(req, res, info.thumbnailPath, info.mime, log);
}

function createThumbnailServer(opts = {}) {
  const log = opts.log;
  return http.createServer((req, res) => {
    try {
      handleRequest(req, res, log);
    } catch (err) {
      logLine(log, `thumbnail serveur erreur: ${err && err.message}`);
      try { sendJson(res, 500, { error: 'internal error' }); } catch (_) {}
    }
  });
}

let singleton = null;

function startThumbnailServer(opts = {}) {
  const log = opts.log;
  const host = typeof opts.host === 'string' && opts.host ? opts.host : '127.0.0.1';
  const port = Number.isInteger(opts.port) ? opts.port : 0;
  const server = createThumbnailServer({ log });
  return new Promise((resolve, reject) => {
    let done = false;
    server.once('error', (err) => {
      if (done) return;
      done = true;
      reject(err);
    });
    server.listen(port, host, () => {
      if (done) return;
      done = true;
      const addr = server.address();
      const actual = addr && typeof addr === 'object' ? addr.port : port;
      logLine(log, `serveur miniatures http://${host}:${actual}/thumbnail/`);
      resolve({ server, host, port: actual, url: `http://${host}:${actual}` });
    });
  });
}

function stopThumbnailServer() {
  const current = singleton;
  singleton = null;
  if (!current) return Promise.resolve(false);
  return new Promise((resolve) => {
    try {
      current.close(() => resolve(true));
    } catch (_) {
      resolve(false);
    }
  });
}

function ensureThumbnailServer(opts = {}) {
  if (singleton) return Promise.resolve(singleton);
  return startThumbnailServer(opts).then((info) => {
    singleton = info.server;
    return info;
  });
}

function sendprotPayload(port) {
  return { event: 'sendprot', data: Number(port) };
}

const sentPorts = [];

function loadElectron() {
  try {
    const e = require('electron');
    if (e && typeof e === 'object' && (e.app || e.webContents)) return e;
  } catch (_) {}
  return null;
}

function broadcastSendprot(port, opts = {}) {
  const value = Number(port) || 0;
  if (value <= 0) return 0;
  sentPorts.push(value);
  if (sentPorts.length > 32) sentPorts.splice(0, sentPorts.length - 32);
  const electron = opts.electron || loadElectron();
  if (!electron || !electron.webContents || typeof electron.webContents.getAllWebContents !== 'function') {
    return 0;
  }
  let count = 0;
  let contents = [];
  try { contents = electron.webContents.getAllWebContents() || []; } catch (_) { contents = []; }
  for (const wc of contents) {
    try {
      if (wc && typeof wc.isDestroyed === 'function' && wc.isDestroyed()) continue;
      if (wc && typeof wc.send === 'function') {
        wc.send('ipc_renderer_event', sendprotPayload(value));
        count += 1;
      }
    } catch (_) {}
  }
  return count;
}

function writeLocalPortStore(port, opts = {}) {
  const value = Number(port) || 0;
  if (value <= 0) return false;
  if (process.env.NEON_BRIDGE_LOCALPORT_STORE === '0') return false;
  const electron = opts.electron || loadElectron();
  if (!electron || !electron.app || typeof electron.app.getPath !== 'function') return false;
  try {
    const userData = electron.app.getPath('userData');
    if (!userData) return false;
    const file = path.join(userData, 'config.json');
    let obj = {};
    try {
      const parsed = JSON.parse(fs.readFileSync(file, 'utf8'));
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) obj = parsed;
    } catch (_) {}
    obj.localPort = value;
    try { fs.mkdirSync(userData, { recursive: true }); } catch (_) {}
    fs.writeFileSync(file, JSON.stringify(obj));
    logLine(opts.log, `localPort=${value} écrit dans ${file}`);
    return true;
  } catch (err) {
    logLine(opts.log, `localPort non écrit (${err && err.message})`);
    return false;
  }
}

const hookState = { port: 0, appAttached: false, ipcMainAttached: false };

function hookRendererPush(port, opts = {}) {
  const value = Number(port) || 0;
  if (value <= 0) return false;
  const electron = opts.electron || loadElectron();
  if (!electron) return false;
  hookState.port = value;
  broadcastSendprot(value, { electron });
  try {
    if (!hookState.appAttached && electron.app && typeof electron.app.on === 'function') {
      hookState.appAttached = true;
      electron.app.on('web-contents-created', (_event, wc) => {
        try {
          if (wc && typeof wc.on === 'function') {
            wc.on('did-finish-load', () => {
              try {
                if (typeof wc.send === 'function') {
                  wc.send('ipc_renderer_event', sendprotPayload(hookState.port || value));
                }
              } catch (_) {}
            });
          }
        } catch (_) {}
      });
    }
  } catch (_) {}
  try {
    if (!hookState.ipcMainAttached && electron.ipcMain && typeof electron.ipcMain.on === 'function') {
      hookState.ipcMainAttached = true;
      electron.ipcMain.on('ipc_main_event', (event, payload) => {
        if (!payload || typeof payload !== 'object') return;
        if (payload.name !== 'ipc_event_init' || payload.data !== 'sendprot') return;
        try {
          if (event && event.sender && typeof event.sender.send === 'function') {
            event.sender.send('ipc_renderer_event', sendprotPayload(hookState.port));
          }
        } catch (_) {}
      });
    }
  } catch (_) {}
  try {
    const all = electron.webContents && typeof electron.webContents.getAllWebContents === 'function'
      ? electron.webContents.getAllWebContents() || [] : [];
    for (const wc of all) {
      try {
        if (wc && typeof wc.on === 'function') {
          wc.once('did-finish-load', () => {
            try { wc.send('ipc_renderer_event', sendprotPayload(hookState.port || value)); } catch (_) {}
          });
        }
      } catch (_) {}
    }
  } catch (_) {}
  if (electron.app && typeof electron.app.whenReady === 'function') {
    try {
      electron.app.whenReady().then(() => {
        writeLocalPortStore(value, { electron, log: opts.log });
        setTimeout(() => broadcastSendprot(value, { electron }), 1500);
      }).catch(() => {});
    } catch (_) {}
  } else {
    writeLocalPortStore(value, { electron, log: opts.log });
  }
  return true;
}

module.exports = {
  IMAGE_MIMES,
  VIDEO_EXTS,
  decodeBase64Path,
  normalizeFsPath,
  mimeFor,
  kindOf,
  statFile,
  thumbnailFor,
  fileSearchGetThumbnailsImpl,
  createThumbnailServer,
  startThumbnailServer,
  stopThumbnailServer,
  ensureThumbnailServer,
  sendprotPayload,
  broadcastSendprot,
  writeLocalPortStore,
  hookRendererPush,
  sentPorts,
  loadElectron,
};
