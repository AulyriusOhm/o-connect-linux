'use strict';

const assert = require('assert').strict;
const menu = require('./usb-menu');

async function test() {
  const messages = [], answers = [], calls = [];
  let files = [], canceled = true, loads = 0;
  const dialog = {
    async showOpenDialog() { return { canceled, filePaths: ['/pc/a'] }; },
    async showSaveDialog({ defaultPath }) { return { canceled, filePath: '/pc/' + defaultPath }; },
    async showMessageBox(options) {
      messages.push(options);
      if (!options.buttons) return {};
      assert.equal(options.cancelId, 0);
      assert.equal(options.defaultId, 0);
      const response = options.buttons.indexOf(answers.shift());
      assert(response >= 0);
      return { response };
    },
  };
  const usb = {
    async device() { calls.push('device'); return { model: 'Phone', serial: 'USB1' }; },
    async list(serial) { assert.equal(serial, 'USB1'); return files; },
    async push(...args) { calls.push(args); return { name: 'a', size: 2 }; },
    async pull(...args) { calls.push(args); return { name: args[1], size: 3 }; },
  };
  const status = { connected: false, message: 'Téléphone absent' };
  const actions = menu.create(dialog, () => ({ async usbStatus() { return status; } }));
  assert.deepEqual(await actions.usbStatus(), status);
  assert.deepEqual(messages, []);
  const [send, receive] = menu(dialog, () => { loads++; return usb; });
  assert.equal(loads, 0);
  await send.click();
  assert.deepEqual(calls, []);
  await receive.click();
  assert.match(messages.pop().message, /Aucun fichier/);
  canceled = false;
  answers.push('Annuler', 'Envoyer');
  await send.click();
  assert.match(messages.pop().detail, /Phone \(USB1\).*Download\/OConnect\/a/);
  await Promise.all([send.click(), receive.click()]);
  assert(messages.some(m => /déjà en cours/.test(m.message)));
  assert.deepEqual(calls.splice(0), ['device', 'device', 'device', ['USB1', '/pc/a']]);
  files = Array.from({ length: 5 }, (_, i) => ({ name: `f${i}`, size: 3 }));
  answers.push('Annuler', '1', '1', 'Annuler', 'Suivant', 'Précédent', 'Suivant', '1', 'Recevoir');
  await receive.click();
  canceled = true;
  await receive.click();
  canceled = false;
  await receive.click();
  await receive.click();
  assert.deepEqual(calls, ['device', 'device', 'device', 'device', ['USB1', 'f4', '/pc/f4']]);
  assert.equal(answers.length, 0);
  const desktop = menu.create(dialog, () => usb);
  assert.deepEqual(await desktop.usb(), { serial: 'USB1', model: 'Phone', files });
  canceled = true;
  const cancel = { ok: false, canceled: true };
  assert.deepEqual(await desktop.send('USB1'), cancel);
  assert.deepEqual(await desktop.receive('USB1', 'f0'), cancel);
  canceled = false;
  answers.push('Annuler', 'Envoyer');
  assert.deepEqual(await desktop.send('USB1'), cancel);
  assert.deepEqual(await desktop.send('USB1'), { ok: true });
  messages.length = 0;
  assert.match((await desktop.receive('USB1', 'absent')).message, /introuvable/);
  assert.match((await desktop.send('USB2')).message, /changé/);
  usb.device = async () => { throw new Error('/secret USB1'); };
  const failed = { ok: false, message: 'Opération USB impossible. Vérifiez le câble et réessayez.' };
  assert.deepEqual(await desktop.usb(), failed);
  assert.deepEqual(await desktop.receive('USB1', 'f0'), failed);
  assert.deepEqual(await desktop.send('USB1'), failed);
  assert.deepEqual(messages, []);
  await receive.click();
  assert.equal(messages.pop().message, failed.message);
  await send.click();
  assert.equal(messages.pop().type, 'error');
  console.log('Menu USB : OK');
}

test().catch(error => { console.error(error); process.exitCode = 1; });
