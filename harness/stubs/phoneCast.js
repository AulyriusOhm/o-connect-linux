#!/usr/bin/env node
// HARNESS ONLY - Linux stand-in for app_process/phoneCast.exe (windows x64, closed source).
// Logs argv + cwd + stdout/stderr plumbing then exits 0, so the main process can continue
// past Object(spawn)(phoneCast.exe, ["1","0"]) without a Windows PE.
const fs = require('fs');
const path = require('path');

const LOG = process.env.PHONECAST_LOG || path.resolve(__dirname, '..', 'logs', 'phonecast-stub.log');

fs.appendFileSync(
  LOG,
  new Date().toISOString() +
    ' pid=' + process.pid +
    ' argv=' + JSON.stringify(process.argv.slice(2)) +
    ' cwd=' + process.cwd() +
    ' execArgv=' + JSON.stringify(process.execArgv) +
    '\n'
);

setTimeout(() => process.exit(0), Number(process.env.PHONECAST_STUB_MS || 0));
