// HARNESS ONLY - proves harness/app/resources/app/background.js == official/asar/background.js
// plus exactly the patches listed in apply.js, and nothing else.
// Run: node harness/patches/verify.js
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');

const ROOT = path.resolve(__dirname, '..', '..');
const COPY = path.join(ROOT, 'harness', 'app', 'resources', 'app', 'background.js');
const OFFICIAL = path.join(ROOT, 'official', 'asar', 'background.js');

const patches = require('./patches');

let work = fs.readFileSync(COPY, 'utf8');
const official = fs.readFileSync(OFFICIAL, 'utf8');

for (const p of patches) {
  const n = work.split(p.replace).length - 1;
  console.log((n === 1 ? 'REVERT ' : 'ABSENT ') + p.id + ' occurrences=' + n);
  work = work.split(p.replace).join(p.find);
}

const sha = (s) => crypto.createHash('sha256').update(s).digest('hex').slice(0, 16);
console.log('official sha256(16) = ' + sha(official) + ' len=' + official.length);
console.log('reverted sha256(16) = ' + sha(work) + ' len=' + work.length);
console.log(work === official ? 'OK: copy == official + patches only' : 'MISMATCH');
process.exitCode = work === official ? 0 : 1;
