'use strict';

const path = require('path');
const { pathToFileURL } = require('url');

module.exports = function createDesktop(BrowserWindow, actions, classic, quit, closeMode, log) {
  const file = path.join(__dirname, 'index.html');
  const url = pathToFileURL(file).href;
  const win = new BrowserWindow({
    title: 'O+ Connect', frame: true, show: false,
    icon: path.join(__dirname, 'logo.png'),
    width: 985, height: 680, minWidth: 780, minHeight: 560,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      sandbox: true, nodeIntegration: false, contextIsolation: true,
      partition: 'persist:oconnect-desktop',
    },
  });
  win.setMenu(null);
  win.on('page-title-updated', (event) => event.preventDefault());
  const wc = win.webContents;
  wc.setWindowOpenHandler(() => ({ action: 'deny' }));
  wc.on('will-navigate', (event) => event.preventDefault());
  wc.on('will-frame-navigate', (event) => event.preventDefault());
  wc.on('will-redirect', (event) => event.preventDefault());

  function visibleDesktop() {
    return !win.isDestroyed() && win.isVisible() && !wc.isDestroyed() && wc.getURL() === url;
  }
  const services = require('./services.js')(actions.remote);
  let active;
  function emit(source, payload) {
    if (active?.source !== source) return;
    if (payload.visible) {
      if (visibleDesktop() && !active.stopping) {
        active.presenting = true;
        win.hide();
      }
      return;
    }
    if (payload.error || payload.finished) {
      const session = active;
      active = null;
      restore(session);
    }
    if (visibleDesktop()) wc.send('desktop:mirror', payload);
  }
  const mirror = require('./mirror.js')(payload => emit(mirror, payload), {
    transport: actions.mirrorTransport,
    nativeHeight() {
      const display = require('electron').screen.getDisplayMatching(win.getBounds());
      return Math.min(1200, Math.floor(display.workAreaSize.height * 0.88));
    },
  });
  const wireless = require('./wifi-mirror.js')(actions.remote, payload => emit(wireless, payload));
  async function start(source, target) {
    if (!visibleDesktop()) return { ok: false, message: 'Affichez la fenêtre pour démarrer le miroir.' };
    if (active) return { ok: false, message: 'Un miroir est déjà en cours.' };
    const session = { source, target };
    active = session;
    try {
      const result = await source.start(target);
      if (!result.ok && active === session) active = null;
      return result;
    } catch {
      if (active === session) await stop();
      return { ok: false, message: 'Démarrage du miroir impossible.' };
    }
  }
  function restore(session) {
    if (session.presenting && !win.isDestroyed() && !wc.isDestroyed() && wc.getURL() === url) win.show();
  }
  async function stop() {
    const session = active;
    if (!session) return;
    if (!session.stopping) {
      session.stopping = Promise.resolve(session.source.stop()).finally(() => {
        if (active === session) {
          active = null;
          restore(session);
        }
      });
    }
    return session.stopping;
  }
  const onHide = () => stop().catch(() => log('DESKTOP arrêt du miroir non confirmé'));
  win.on('close', () => services.sessionChanged(null));
  wc.on('render-process-gone', () => services.sessionChanged(null));
  win.on('hide', () => { if (!active?.presenting) onHide(); });
  win.on('show', () => { if (active?.presenting) onHide(); });
  for (const event of ['close', 'closed']) win.on(event, () => {
    if (active) active.presenting = false;
    onHide();
  });
  for (const event of ['did-start-navigation', 'render-process-gone', 'destroyed']) wc.on(event, onHide);

  function handle(method, count, run) {
    wc.ipc.handle('desktop:' + method, (event, ...args) => {
      const frame = event.senderFrame;
      if (event.sender !== wc || !frame || frame !== wc.mainFrame || frame.url !== url ||
          args.length !== count || args.some((arg) => typeof arg !== 'string')) {
        throw new Error('Requête refusée');
      }
      return run(...args);
    });
  }
  handle('lan', 0, async () => {
    const state = await actions.lan();
    if (active?.source === wireless && active.target !== state.token) onHide();
    await services.sessionChanged(state.token);
    return state;
  });
  handle('preferences', 0, actions.preferences);
  handle('preference', 2, actions.preference);
  handle('services', 1, services.services);
  handle('serviceAction', 2, (token, action) => visibleDesktop() ? services.serviceAction(token, action) :
    { ok: false, message: 'Affichez la fenêtre pour continuer.' });
  handle('discover', 0, actions.discover);
  handle('wifiQr', 0, () => visibleDesktop() ? actions.wifiQr() : null);
  handle('disconnect', 0, actions.disconnect);
  handle('usbStatus', 0, actions.usbStatus);
  handle('usb', 0, actions.usb);
  handle('send', 1, actions.send);
  handle('receive', 2, actions.receive);
  handle('mirrorStart', 1, serial => start(mirror, serial));
  handle('wifiMirrorStart', 1, token => start(wireless, token));
  handle('mirrorGesture', 1, raw => active?.source === mirror && !active.stopping &&
    visibleDesktop() && win.isFocused() && mirror.gesture(raw));
  handle('mirrorStop', 0, stop);
  handle('quit', 0, async () => {
    await Promise.all([onHide(), services.sessionChanged(null)]);
    quit();
  });

  win.on('close', (event) => {
    const mode = closeMode();
    if (mode === 'exit') return;
    event.preventDefault();
    if (mode === 'hide') win.hide();
    else quit();
  });
  win.loadFile(file).then(() => win.show()).catch((error) => {
    if (win.isDestroyed()) return;
    log('DESKTOP chargement impossible : ' + error.message);
    win.destroy();
    classic();
  });
  return win;
};
