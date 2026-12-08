// HARNESS ONLY - logging proxy used for native modules that cannot exist on Linux.
const fs = require('fs');
const path = require('path');
const LOG = process.env.HARNESS_LOG || path.join(__dirname, '..', 'logs', 'harness-internal.log');
const seen = new Set();
function log(line) {
  process.stderr.write('[HARNESS] ' + line + '\n');
  try { fs.appendFileSync(LOG, line + '\n'); } catch (_) {}
}
function makeStub(id) {
  const fn = function () {};
  return new Proxy(fn, {
    get(t, prop) {
      if (prop === 'then' || prop === Symbol.toPrimitive || prop === 'inspect' || prop === 'constructor') return undefined;
      if (prop === Symbol.iterator) return undefined;
      if (prop === 'toString' || prop === 'valueOf') return () => '[harness-stub ' + id + ']';
      const nid = id + '.' + String(prop);
      if (!seen.has(nid)) { seen.add(nid); log('STUB access ' + nid); }
      return makeStub(nid);
    },
    set(t, prop) {
      log('STUB set ' + id + '.' + String(prop));
      return true;
    },
    apply() { return makeStub(id + '()'); },
    construct() { return makeStub('new ' + id); },
  });
}
module.exports = { makeStub, log };
