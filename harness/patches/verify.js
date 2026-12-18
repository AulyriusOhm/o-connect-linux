// HARNESS ONLY - proves every patched file of harness/app/resources/app equals its
// official/asar counterpart plus exactly the patches listed in patches.js, and nothing else.
// Run: node harness/patches/verify.js
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');

const ROOT = path.resolve(__dirname, '..', '..');
const COPY = path.join(ROOT, 'harness', 'app', 'resources', 'app');
const OFFICIAL = path.join(ROOT, 'official', 'asar');

const patches = require('./patches');
const sha = (s) => crypto.createHash('sha256').update(s).digest('hex').slice(0, 16);

let ok = true;
const files = [...new Set(patches.map((p) => p.file))];
for (const file of files) {
  const official = fs.readFileSync(path.join(OFFICIAL, file), 'utf8');
  let work = fs.readFileSync(path.join(COPY, file), 'utf8');
  console.log(file + ' patched sha256(16) = ' + sha(work) + ' len=' + work.length);
  for (const p of patches.filter((x) => x.file === file)) {
    const n = work.split(p.replace).length - 1;
    console.log((n === 1 ? 'REVERT ' : 'ABSENT ') + p.id + ' [' + file + '] occurrences=' + n);
    work = work.split(p.replace).join(p.find);
  }
  console.log(file + ' official sha256(16) = ' + sha(official) + ' len=' + official.length);
  console.log(file + ' reverted sha256(16) = ' + sha(work) + ' len=' + work.length);
  if (work === official) {
    console.log('OK: ' + file + ' == official + patches only');
  } else {
    console.log('MISMATCH: ' + file);
    ok = false;
  }
}
process.exitCode = ok ? 0 : 1;
