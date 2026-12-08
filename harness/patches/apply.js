// HARNESS ONLY - minimal, idempotent patches applied to the COPY harness/app/asar (never to official/asar).
// Each entry = one documented entry of docs/HARNESS-REPORT.md.
// Run: node harness/patches/apply.js   (verify afterwards with node harness/patches/verify.js)
const fs = require('fs');
const path = require('path');

const ROOT = path.resolve(__dirname, '..', 'app', 'resources', 'app');

const patches = require('./patches');

let changed = 0;
for (const p of patches) {
  const abs = path.join(ROOT, p.file);
  let src = fs.readFileSync(abs, 'utf8');
  if (src.includes(p.replace)) {
    console.log('SKIP  ' + p.id + ' (already applied)');
    continue;
  }
  const n = src.split(p.find).length - 1;
  if (n !== 1) {
    console.log('ERROR ' + p.id + ' expected exactly 1 occurrence, found ' + n);
    process.exitCode = 1;
    continue;
  }
  src = src.replace(p.find, p.replace);
  fs.writeFileSync(abs, src);
  changed++;
  console.log('APPLY ' + p.id + ' -> ' + p.file);
}
console.log(changed + ' patch(es) applied, ' + (patches.length - changed) + ' skipped');
