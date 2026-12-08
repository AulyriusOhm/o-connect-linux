#!/usr/bin/env node
// HARNESS ONLY - Linux stand-in for the Windows DSP named pipe `\\.\pipe\dspipc`
// (bin/dsp.exe, .NET). The app speaks plain HTTP/1.1 over the pipe; on macOS the same code
// uses the unix socket /tmp/oplus-dsp-ipc, so a unix socket is a drop-in transport on Linux.
// Every request is logged (method, path, body) to harness/logs/dsp-stub.log and answered with JSON.
const http = require('http');
const fs = require('fs');
const path = require('path');

const SOCK = process.env.DSP_SOCKET || '/tmp/oplus-dsp-ipc';
const LOG = process.env.DSP_LOG || path.resolve(__dirname, '..', 'logs', 'dsp-stub.log');

const answers = {
  '/get_local_device': { code: 0, client_device_id: 'linux-harness-device', local_device_id: 'linux-harness-device' },
};

function log(line) {
  try {
    fs.mkdirSync(path.dirname(LOG), { recursive: true });
    fs.appendFileSync(LOG, line + '\n');
  } catch (_) {}
  process.stdout.write('[dsp-stub] ' + line + '\n');
}

try { fs.unlinkSync(SOCK); } catch (_) {}

const server = http.createServer((req, res) => {
  let body = '';
  req.on('data', (c) => (body += c));
  req.on('end', () => {
    const url = req.url || '';
    const pathname = url.split('?')[0];
    log(req.method + ' ' + url.slice(0, 400) + (body ? ' body=' + body.slice(0, 800) : ''));
    const payload = answers[pathname] || { code: 0 };
    const out = JSON.stringify(payload);
    res.writeHead(200, { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(out) });
    res.end(out);
  });
});

server.on('error', (e) => log('SERVER ERROR ' + e.message));
server.listen(SOCK, () => log('listening on unix:' + SOCK));
