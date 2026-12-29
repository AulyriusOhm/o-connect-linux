'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');
const { app, BrowserWindow, ipcMain } = require('electron');

assert.equal(app.commandLine.getSwitchValue('ozone-platform'), 'headless', 'Utilisez --ozone-platform=headless');
const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'oconnect-journey-'));
app.setPath('userData', profile);
app.setPath('sessionData', profile);
app.on('quit', () => fs.rmSync(profile, { recursive: true, force: true, maxRetries: 3 }));

async function run() {
  const phone = { connected: true, serial: 'TEST-USB-001', model: 'Mobile USB', battery: 62 };
  let usb = { connected: false };
  let lan = { available: true, connected: false, pcName: 'DeepPurple' };
  const prefs = { autoSearch: false, retry: false, autostart: false, knownName: 'Mobile mémorisé' };
  const calls = [];
  let pendingCheck;
  let canSend = false;
  let pendingFile = false;
  const actions = {
    usbStatus: () => usb,
    lan: () => lan,
    wifiQr: () => [[true, false], [false, true]],
    preferences: () => prefs,
    preference: (key, value) => {
      if (key === 'forget') delete prefs.knownName;
      else prefs[key] = value === 'on';
      return { ok: true, message: 'Enregistré' };
    },
    services: () => ({ ok: true, canSend: canSend && !pendingFile, pendingFile, files: 'Dossier à vérifier', notifications: 'Test local', clipboard: 'Partage désactivé', calls: 'Appels indisponibles' }),
    serviceAction: (_token, action) => {
      if (action === 'sendFile') pendingFile = true;
      if (action === 'cancelFile') pendingFile = false;
      return pendingCheck || { ok: true, message: `Action ${action}` };
    },
    wifiMirrorStart: () => ({ ok: true, message: 'Demande transmise' }),
    usb: () => ({ ok: true, serial: phone.serial, files: [{ name: 'Voyage.pdf', size: 420 }] }),
    mirrorStart: () => ({ ok: true }),
    mirrorStop: () => ({ ok: true }),
  };
  for (const [name, action] of Object.entries(actions)) {
    ipcMain.handle(`desktop:${name}`, (_event, ...args) => {
      calls.push([name, ...args]);
      return action(...args);
    });
  }
  const operations = () => calls.filter(([name]) => !['usbStatus', 'lan', 'preferences'].includes(name));
  const win = new BrowserWindow({
    show: false, width: 780, height: 560,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'), sandbox: true,
      nodeIntegration: false, contextIsolation: true, backgroundThrottling: false,
    },
  });
  const wc = win.webContents;
  const size = { width: 780, height: 560 };
  wc.session.webRequest.onBeforeRequest({ urls: ['http://*/*', 'https://*/*'] }, (_request, done) => done({ cancel: true }));
  const load = async () => {
    await win.loadFile(path.join(__dirname, 'index.html'));
    // Ozone headless peut limiter la fenêtre masquée à 1 × 1 px.
    wc.enableDeviceEmulation({
      screenPosition: 'desktop', screenSize: size, viewPosition: { x: 0, y: 0 },
      viewSize: size, deviceScaleFactor: 1, scale: 1,
    });
  };
  const evaluate = code => wc.executeJavaScript(`(() => {
    const el = id => document.getElementById(id);
    const visible = id => el(id).checkVisibility();
    ${code}
  })()`);
  async function wait(condition, message) {
    const end = Date.now() + 3000;
    while (!await condition()) {
      if (Date.now() >= end) assert.fail(message);
      await delay(20);
    }
  }
  const expect = expression => wait(() => evaluate(`return ${expression}`), expression);
  async function view(id) {
    await expect(`document.body.dataset.view === '${id}' && visible('${id}')`);
    assert.deepEqual(await evaluate('return [...document.querySelectorAll("section[data-view]")].filter(s => s.checkVisibility()).map(s => s.id)'), [id]);
  }
  async function click(id, destination) {
    await expect(`visible('${id}') && !el('${id}').disabled`);
    await evaluate(`el('${id}').click()`);
    if (destination) await view(destination);
  }

  await load();
  await wait(() => ['usbStatus', 'lan'].every(name => calls.some(([method]) => method === name)), 'Vérifications initiales absentes');
  await view('welcome');
  await expect(`el('start').textContent.includes('Commencer') && !visible('theme') && !visible('back')`);
  await click('start', 'choice');
  await click('settingsButton', 'settings');
  await expect(`visible('theme') && visible('quit')`);
  await evaluate(`el('theme').value = 'acier'; el('theme').dispatchEvent(new Event('change'))`);
  await expect(`document.body.dataset.mode === 'acier'`);
  await click('back', 'choice');
  await click('back', 'welcome');
  await load();
  await view('welcome');
  await expect(`el('theme').value === 'acier' && document.body.dataset.mode === 'acier'`);
  await click('start', 'choice');
  await click('chooseWifi', 'wifi');
  await expect(`el('pcName').textContent.includes('DeepPurple')`);
  await click('showQr');
  await expect(`visible('qrPanel') && el('qrCanvas').width === 40`);
  assert.deepEqual(calls.splice(calls.findIndex(([name]) => name === 'wifiQr'), 1), [['wifiQr']]);
  await click('back', 'choice');
  await expect(`el('qrCanvas').width === 0 && el('qrPanel').hidden`);
  await click('chooseUsb', 'usbGuide');
  await expect(`visible('checkUsb') && !el('checkUsb').disabled`);
  const before = calls.length;
  usb = phone;
  await click('checkUsb', 'home');
  assert(calls.slice(before).some(([name]) => name === 'usbStatus'));
  await expect(`el('model').textContent.includes('Mobile USB') && !visible('addUsb')`);
  assert.deepEqual(operations(), []);
  await click('openFiles', 'files');
  await expect(`el('rows').innerText.includes('Voyage.pdf')`);
  assert.deepEqual(operations(), [['usb']]);
  await click('back', 'home');
  await click('openMirror', 'mirrorView');
  assert.deepEqual(operations(), [['usb']]);
  await click('mirror');
  await wait(() => operations().length === 2, 'Démarrage du miroir absent');
  await click('back', 'home');
  await wait(() => operations().length === 3, 'Arrêt du miroir absent');
  assert.deepEqual(operations(), [['usb'], ['mirrorStart', phone.serial], ['mirrorStop']]);

  lan = { ...lan, connected: true, token: 'test-wifi', name: 'Mobile réseau', battery: 35 };
  await load();
  await view('home');
  await click('manage', 'connections');
  await expect(`el('usbSummary').innerText.includes('Mobile USB') && el('wifiSummary').innerText.includes('Mobile réseau')`);
  await click('back', 'home');
  await expect(`visible('openFiles') && visible('openWifiTools') && !visible('wifiFiles')`);
  await click('openWifiTools', 'wifiTools');
  await click('wifiClipboard', 'service');
  await expect(`el('serviceTarget').textContent.includes('Mobile réseau') && el('serviceStatus').textContent === 'Partage désactivé'`);
  assert.deepEqual(operations().slice(3), [['services', lan.token]]);
  await click('back', 'wifiTools');
  await click('back', 'home');
  usb = { connected: false };
  await load();
  await view('home');
  await expect(`el('model').textContent.includes('Mobile réseau') && visible('addUsb') && !visible('openFiles') && !visible('openMirror') && !visible('usbStatus')`);
  assert.equal(operations().length, 4);
  assert.deepEqual(await evaluate('return [innerWidth, innerHeight]'), [780, 560]);
  await expect(`el('manage').getBoundingClientRect().bottom <= innerHeight`);
  for (const [button, message, action] of [
    ['wifiFiles', 'Dossier à vérifier', 'filesCheck'],
    ['wifiNotifications', 'Test local', 'notifyTest'],
    ['wifiCalls', 'Appels indisponibles'],
  ]) {
    await click(button, 'service');
    await expect(`el('serviceStatus').textContent === '${message}'`);
    if (action) {
      await click(action);
      await expect(`el('serviceFeedback').textContent === 'Action ${action}'`);
      assert.deepEqual(operations().filter(([name]) => name === 'serviceAction').at(-1), ['serviceAction', lan.token, action]);
    }
    await click('back', 'home');
  }
  await click('wifiFiles', 'service');
  await expect(`!el('refreshService').disabled && !visible('sendFile') && !visible('cancelFile')`);
  canSend = true;
  await click('refreshService');
  await click('sendFile');
  await expect(`visible('cancelFile') && !visible('sendFile')`);
  await click('cancelFile');
  await expect(`visible('sendFile') && !visible('cancelFile')`);
  assert.deepEqual(operations().filter(([name]) => name === 'serviceAction').slice(-2), [
    ['serviceAction', lan.token, 'sendFile'], ['serviceAction', lan.token, 'cancelFile'],
  ]);
  await click('back', 'home');
  await click('wifiMirror', 'mirrorView');
  await click('mirror');
  await expect(`el('mirrorNotice').textContent === 'Demande transmise' && !visible('mirrorFrame')`);
  await click('back', 'home');
  await wait(() => operations().at(-1)[0] === 'mirrorStop', 'Arrêt Wi-Fi absent');
  assert.deepEqual(operations().slice(-2), [['wifiMirrorStart', lan.token], ['mirrorStop']]);
  await click('settingsButton', 'settings');
  await expect(`el('knownName').textContent === 'Mobile mémorisé'`);
  for (const key of ['autoSearch', 'retry', 'autostart']) {
    await click(key);
    await expect(`el('${key}').checked && !el('${key}').disabled`);
    assert.deepEqual(operations().at(-1), ['preference', key, 'on']);
  }
  await click('forget');
  await expect(`!visible('remembered')`);
  await click('back', 'home');
  let release;
  pendingCheck = new Promise(resolve => { release = resolve; });
  await click('wifiFiles', 'service');
  await click('filesCheck');
  await wait(() => operations().at(-1)[0] === 'serviceAction', 'Vérification absente');
  lan = { ...lan, token: 'next-wifi', name: 'Autre téléphone' };
  await evaluate('return updateNetwork()');
  await view('home');
  await click('wifiCalls', 'service');
  release({ ok: true, message: 'Ancien résultat' });
  await expect(`el('serviceStatus').textContent === 'Appels indisponibles' && !el('serviceFeedback').textContent`);
  assert.deepEqual(operations().at(-1), ['services', lan.token]);
  usb = { connected: true, serial: 'wifi:42', wireless: true, model: 'CPH2791' };
  lan = { available: true, connected: false };
  await load();
  await view('home');
  await expect(`visible('openMirror') && !visible('openFiles') && el('homeLink').textContent.includes('Android')`);
  await click('openMirror', 'mirrorView');
  await expect(`el('mirrorTitle').textContent === 'Miroir Android Wi-Fi'`);
  console.log('Parcours simulés : accueil, thème, USB, Wi-Fi, services, miroir et paramètres OK');
}

app.whenReady().then(run).then(() => app.exit(0), error => {
  console.error(error);
  app.exit(1);
});
