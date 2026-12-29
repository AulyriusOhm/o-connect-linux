'use strict';

const path = require('path');
const folder = '/sdcard/Download/OConnect';
const errorMessage = error => require('./usb-transfer.js').message(error);
const title = 'O+ Connect — USB';
const display = value => String(value).replace(/[\p{Cc}\p{Cf}]/gu, '�');

function create(dialog, load = () => require('./usb-transfer.js')) {
  let busy = false;
  const notify = (message, type = 'info') => dialog.showMessageBox({ title, type, message });

  async function choose(phone, files) {
    if (!files.length) {
      await notify('Aucun fichier USB disponible sur le téléphone.');
      return;
    }
    let offset = 0;
    for (;;) {
      const page = files.slice(offset, offset + 4);
      const buttons = ['Annuler', ...page.map((_, i) => String(i + 1))];
      const back = offset ? buttons.push('Précédent') - 1 : -1;
      if (offset + 4 < files.length) buttons.push('Suivant');
      const { response } = await dialog.showMessageBox({
        title, buttons, cancelId: 0, defaultId: 0,
        message: `Recevoir depuis ${phone} (${offset + 1}–${offset + page.length} sur ${files.length})`,
        detail: page.map((f, i) => `${i + 1}. ${display(f.name)} (${f.size} octets)`).join('\n'),
      });
      if (response <= 0) return;
      if (response <= page.length) return page[response - 1];
      offset += response === back ? -4 : 4;
    }
  }

  async function transfer(send, selection) {
    const canceled = { ok: false, canceled: true };
    async function fail(message) {
      if (!selection) await notify(message, 'error');
      return { ok: false, message };
    }
    if (busy) return fail('Un transfert USB est déjà en cours. Attendez sa fin.');
    busy = true;
    try {
      const usb = load();
      let local, file;
      if (send) {
        const result = await dialog.showOpenDialog({ title: 'Envoyer par USB', properties: ['openFile'] });
        if (result.canceled) return canceled;
        local = result.filePaths[0];
      }
      const { model, serial } = await usb.device();
      if (selection && selection.serial !== serial) return fail('Le téléphone USB sélectionné a changé. Actualisez la liste.');
      const phone = `${display(model)} (${display(serial)})`;
      if (!send) {
        const files = await usb.list(serial);
        if (selection) {
          file = files.find(item => item.name === selection.name);
          if (!file) return fail('Fichier USB introuvable. Actualisez la liste.');
        } else {
          file = await choose(phone, files);
          if (!file) return canceled;
        }
        const result = await dialog.showSaveDialog({ title: 'Recevoir par USB — choisir un nouveau fichier', defaultPath: file.name });
        if (result.canceled) return canceled;
        local = result.filePath;
      }
      const remote = `${phone} : ${folder}/${display(send ? path.basename(local) : file.name)}`;
      const [source, target] = send ? [display(local), remote] : [remote, display(local)];
      const { response } = await dialog.showMessageBox({
        title, type: 'question', buttons: ['Annuler', send ? 'Envoyer' : 'Recevoir'], cancelId: 0, defaultId: 0,
        message: 'Confirmer le transfert USB ?', detail: `Source : ${source}\nDestination : ${target}\nAucun fichier ne sera remplacé.`,
      });
      if (response !== 1) return canceled;
      const result = send ? await usb.push(serial, local) : await usb.pull(serial, file.name, local);
      await notify(`Transfert USB vérifié (${result.size} octets).`);
      return { ok: true };
    } catch (error) {
      return fail(errorMessage(error));
    } finally {
      busy = false;
    }
  }

  return {
    async usbStatus() { return load().usbStatus(); },
    async usb() {
      try {
        const usb = load();
        const { serial, model } = await usb.device();
        return { serial, model, files: await usb.list(serial) };
      } catch (error) {
        return { ok: false, message: errorMessage(error) };
      }
    },
    send: serial => transfer(true, { serial }),
    receive: (serial, name) => transfer(false, { serial, name }),
    trayItems: [
      { label: 'Envoyer par USB…', click: () => transfer(true) },
      { label: 'Recevoir par USB…', click: () => transfer(false) },
    ],
  };
}

module.exports = (dialog, load) => create(dialog, load).trayItems;
module.exports.create = create;
