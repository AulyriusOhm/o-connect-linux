// HARNESS ONLY - Linux replacement for resources/neon-bridge/index.node (8 MB Windows N-API DLL).
// Logging proxy: any property access / call is recorded so the real bridge API surface is discovered.
const { makeStub } = require('../proxy-stub');
module.exports = makeStub('neon-bridge');
