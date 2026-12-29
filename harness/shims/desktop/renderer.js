'use strict';

const $ = id => document.getElementById(id);
const api = window.oconnect;
const theme = $('theme');
const dark = matchMedia('(prefers-color-scheme: dark)');
function applyTheme() {
  document.body.dataset.mode = theme.value === 'auto' ? (dark.matches ? 'signal' : 'argile') : theme.value;
}
theme.value = localStorage.getItem('theme') || 'auto';
if (!theme.value) theme.value = 'auto';
applyTheme();
dark.addEventListener('change', applyTheme);
theme.addEventListener('change', () => {
  applyTheme();
  localStorage.setItem('theme', theme.value);
});

let device = null;
let listing = null;
let listFailed = false;
let networkBusy = false;
let mirrorToken = null;
let mirrorActive = false;
let mirrorStopping = false;
let mirrorRevision = 0;
let mirrorFailed = false;
let unsubscribe;
let frameURL;
let selected = null;
let transferring = false;
let reading = false;
let listRevision = 0;
const search = $('search');
const rows = $('rows');
const statusLine = $('status');
const collator = new Intl.Collator('fr', { numeric: true });
const numbers = new Intl.NumberFormat('fr', { maximumFractionDigits: 2 });
function formatSize(bytes) {
  const units = ['o', 'ko', 'Mo', 'Go', 'To'];
  let i = 0;
  while (bytes >= 1000 && i < units.length - 1) {
    bytes /= 1000;
    i++;
  }
  return `${numbers.format(bytes)} ${units[i]}`;
}

function connection(id, connected, message) {
  $(id).textContent = connected ? 'Connecté' : message;
  $(id).classList.toggle('connected', connected);
}

function charge(value) {
  return Number.isFinite(value) && value >= 0 && value <= 100 ? `${value} %` : '';
}

let network = {};
let lastMethod = localStorage.getItem('lastMethod');
let disconnected = false;
let path = ['welcome'];
const view = () => path.at(-1);
const labels = {
  welcome: 'Accueil', choice: 'Choix de la connexion', home: 'Mon téléphone',
  usbGuide: 'Connexion USB', wifi: 'Connexion Wi-Fi', connections: 'Connexions',
  mirrorView: 'Miroir', files: 'Fichiers', settings: 'Paramètres',
  wifiTools: 'Services Wi-Fi', service: 'Service Wi-Fi',
};

function show(next) {
  const previous = view();
  if (previous !== next.at(-1)) {
    document.body.dataset.direction = next.at(-1) === path.at(-2) ? 'back' : 'forward';
  }
  path = next;
  if (previous === 'mirrorView' && view() !== previous) stopIfActive();
  if (previous !== view()) {
    serviceRevision++;
    if (previous === 'wifi') clearQr();
    if (view() === 'service') checkService();
    if (view() === 'settings') loadPreferences();
    if (view() === 'wifiTools' || view() === 'home') placeWifiActions();
    document.querySelector('main').scrollTop = 0;
  }
  if (!path.includes('files') && previous === 'files') clearFiles('');
  document.body.dataset.view = view();
  for (const section of document.querySelectorAll('section[data-view]')) section.hidden = section.id !== view();
  $('back').hidden = path.length === 1;
  $('back').title = path.length > 1 ? `Retour : ${labels[path.at(-2)]}` : '';
  $('back').setAttribute('aria-label', $('back').title);
  $('settingsButton').hidden = view() === 'settings';
  statusLine.hidden = view() !== 'files';
  controls();
  if (previous !== view()) {
    const heading = $(view()).querySelector('h1, h2') || $(view());
    heading.tabIndex = -1;
    heading.focus();
  }
}

function back() {
  if (path.length > 1) show(path.slice(0, -1));
}
$('back').addEventListener('click', back);
document.addEventListener('keydown', event => {
  if (event.defaultPrevented || event.target.matches('select') || path.length === 1) return;
  if (event.key === 'Escape' && event.target === search && search.value) return;
  if (event.key === 'Escape' || (event.altKey && event.key === 'ArrowLeft')) {
    event.preventDefault();
    back();
  }
});
document.addEventListener('click', event => {
  const button = event.target.closest('button[data-go]');
  if (!button || button.disabled || button.closest('[hidden]')) return;
  const destination = button.dataset.go;
  if (!Object.hasOwn(labels, destination) || destination === view()) return;
  if (destination === 'files' && (!device || device.wireless)) return;
  if (destination === 'wifiTools' && !wifiToken()) return;
  if (destination === 'mirrorView') {
    const wifi = button.id === 'wifiMirror';
    if (wifi ? !wifiToken() : !device) return;
    mirrorToken = wifi ? wifiToken() : null;
    clearMirror();
    $('mirrorTitle').textContent = wifi ? `Miroir Wi-Fi · ${wifiName()}` : device?.wireless ? 'Miroir Android Wi-Fi' : 'Miroir USB';
    $('mirrorIntro').textContent = wifi ? 'Si les clics ne répondent pas en Wi-Fi, branchez ce téléphone par USB avec le débogage USB autorisé.' : 'L’écran du téléphone sera visible sur ce PC. Cliquez ou faites glisser sur l’image pour le contrôler.';
  }
  if (destination === 'choice') show([path[0], 'choice']);
  else show([...path, destination]);
  if (destination === 'files') {
    if (transferring) clearFiles('Après le transfert, actualisez la liste.');
    else connect();
  }
});

function displayName(value) {
  return typeof value === 'string' ? value.replace(/[\p{Cc}\p{Cf}]/gu, '').trim().slice(0, 80) : '';
}

const wifiToken = () => network.connected && network.token || null;
const wifiName = () => displayName(network.name) || 'Téléphone Wi-Fi';
function placeWifiActions() {
  const slot = view() === 'wifiTools' ? $('wifiTools') : $('wifiSlot');
  if ($('wifiActions').parentElement !== slot) slot.append($('wifiActions'));
  $('wifiActions').hidden = !wifiToken() || (view() === 'home' && !!device);
}

function refreshPhone(joined) {
  const usbName = displayName(device?.model) || 'Téléphone USB';
  const wifiName = displayName(network.name) || 'Téléphone Wi-Fi';
  const connected = device || network.connected;
  if (connected) {
    disconnected = false;
    const method = device && !device.wireless ? 'usbGuide' : 'wifi';
    if (method !== lastMethod) {
      lastMethod = method;
      localStorage.setItem('lastMethod', method);
    }
  }
  const known = lastMethod === 'usbGuide' || lastMethod === 'wifi';
  $('welcomeTitle').textContent = disconnected ? 'Téléphone déconnecté' : known ? 'Reconnecter un téléphone' : 'Connecter votre téléphone';
  $('welcomeText').textContent = known ? (lastMethod === 'usbGuide' ? 'Rebranchez votre téléphone par câble USB.' : 'Reconnectez votre téléphone par Wi-Fi.') : 'Retrouvez votre écran et vos fichiers sur ce PC.';
  $('start').dataset.go = known ? lastMethod : 'choice';
  $('start').textContent = known ? 'Reconnecter' : 'Commencer';
  $('changeMethod').hidden = !known;
  $('model').textContent = device ? usbName : wifiName;
  $('stats').textContent = device ? [device.android && `Android ${device.android}`, charge(device.battery)].filter(Boolean).join(' · ') : charge(network.battery);
  $('usbStatus').hidden = !device;
  $('homeLink').textContent = device?.wireless ? 'Miroir Android disponible par Wi-Fi' : device ? 'Connecté par USB' : 'Connecté par Wi-Fi';
  $('usbSummary').textContent = device && !device.wireless ? `${usbName} · Connecté` : 'Déconnecté';
  $('wifiSummary').textContent = network.connected ? `${wifiName} · Connecté` : network.available ? 'Déconnecté' : 'Indisponible';
  $('openFiles').hidden = !device || !!device.wireless;
  $('openMirror').hidden = !device;
  $('addUsb').hidden = !!device && !device.wireless;
  $('openWifiTools').hidden = !device || !wifiToken();
  $('otherPhone').textContent = $('wifiModel').textContent = wifiName;
  if (view() === 'wifiTools' || view() === 'home') placeWifiActions();
  const settings = view() === 'settings';
  const current = settings ? path.at(-2) : view();
  const root = connected ? 'home' : 'welcome';
  if ((path[0] === 'home' && !connected) || (!device && (current === 'files' || (current === 'mirrorView' && !mirrorToken))) ||
      (connected && ['welcome', 'choice'].includes(current)) || (joined && current === joined)) {
    show(settings ? [root, 'settings'] : [root]);
  } else if (root !== path[0]) {
    show([root, ...path.slice(1).filter(id => id !== 'connections' && id !== 'choice')]);
  }
}

let networkRevision = 0;
async function updateNetwork() {
  const revision = ++networkRevision;
  let state;
  try { state = await api.lan(); } catch { state = {}; }
  if (revision !== networkRevision) return;
  const { connected, available, name, battery, pcName } = state;
  const joined = connected && !network.connected;
  if (network.connected && !connected && !device) disconnected = true;
  const previousToken = wifiToken();
  network = state;
  if (previousToken && previousToken !== wifiToken() &&
      (path.includes('wifiTools') || path.includes('service') || (path.includes('mirrorView') && mirrorToken))) {
    const root = connected || device ? 'home' : 'welcome';
    show(view() === 'settings' ? [root, 'settings'] : [root]);
  }
  const previous = $('lanStatus').textContent;
  connection('lanStatus', !!connected, available ? 'Déconnecté' : 'Indisponible');
  if (previous !== $('lanStatus').textContent || !available) $('lanFeedback').textContent = '';
  $('lanDevice').textContent = connected ? [displayName(name), charge(battery)].filter(Boolean).join(' · ') : '';
  $('pcName').textContent = pcName ? `Ce PC : ${displayName(pcName)}` : '';
  $('lanHelp').textContent = connected ? '' : available
    ? `${state.phoneSeen ? 'Téléphone détecté sur le réseau. ' : state.searching ? 'Recherche en cours… ' : ''}Sur le téléphone OPPO, sélectionnez ce PC dans O+ Connect 17.x pour lancer la connexion.`
    : state.message || 'Vérifiez votre connexion au réseau local.';
  $('recheck').hidden = !!available;
  $('recheck').disabled = networkBusy;
  $('showQr').hidden = $('discover').hidden = !!connected || !available;
  if (connected || !available) clearQr();
  $('disconnect').hidden = !connected;
  $('discover').disabled = networkBusy || !available || !!state.searching;
  $('disconnect').disabled = networkBusy;
  refreshPhone(joined && 'wifi');
}

let qrRevision = 0;
function clearQr() {
  qrRevision++;
  $('qrPanel').hidden = true;
  $('qrCanvas').width = 0;
  $('showQr').textContent = 'Afficher le QR code';
  $('showQr').setAttribute('aria-expanded', 'false');
  $('showQr').disabled = false;
}

$('showQr').addEventListener('click', async () => {
  if (!$('qrPanel').hidden) return clearQr();
  const revision = ++qrRevision;
  $('showQr').disabled = true;
  const rows = await api.wifiQr().catch(() => null);
  if (revision !== qrRevision || view() !== 'wifi') return;
  $('showQr').disabled = false;
  if (!rows) {
    $('lanFeedback').textContent = 'QR code indisponible. Vérifiez le réseau local et relancez O+ Connect.';
    return;
  }
  $('lanFeedback').textContent = '';
  const canvas = $('qrCanvas');
  canvas.width = canvas.height = (rows.length + 8) * 4;
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = '#fff';
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.fillStyle = '#000';
  rows.forEach((row, y) => row.forEach((dark, x) => {
    if (dark) ctx.fillRect(16 + x * 4, 16 + y * 4, 4, 4);
  }));
  $('qrPanel').hidden = false;
  $('showQr').textContent = 'Masquer le QR code';
  $('showQr').setAttribute('aria-expanded', 'true');
  $('qrPanel').scrollIntoView({ block: 'nearest' });
});

async function networkAction(action) {
  networkBusy = true;
  networkRevision++;
  $('recheck').disabled = $('disconnect').disabled = $('discover').disabled = true;
  const feedback = $('lanFeedback');
  if (action === 'recheck') {
    $('lanHelp').textContent = 'Vérification du réseau local…';
  } else {
    feedback.textContent = action === 'discover' ? 'Recherche sur le réseau local…' : 'Déconnexion…';
    try {
      const result = await api[action]();
      feedback.textContent = result.message;
    } catch {
      feedback.textContent = 'Action réseau impossible. Réessayez.';
    }
  }
  networkBusy = false;
  await updateNetwork();
}

let serviceRevision = 0;
let serviceKey;
$('wifiActions').addEventListener('click', event => {
  const button = event.target.closest('button[data-service]');
  if (!button || !wifiToken() || button.closest('[hidden]')) return;
  serviceKey = button.dataset.service;
  $('serviceTitle').textContent = button.textContent;
  $('serviceTarget').textContent = `Wi-Fi · ${wifiName()}`;
  $('filesCheck').hidden = serviceKey !== 'files';
  $('notifyTest').hidden = serviceKey !== 'notifications';
  show([...path, 'service']);
});
async function checkService(action) {
  const token = wifiToken();
  if (!token || view() !== 'service') return;
  const revision = ++serviceRevision;
  const current = () => revision === serviceRevision && token === wifiToken();
  const feedback = $('serviceFeedback');
  const status = $('serviceStatus');
  feedback.textContent = action ? 'Demande en cours…' : '';
  if (!action) status.textContent = 'Vérification en cours…';
  const buttons = $('service').querySelectorAll('button');
  for (const button of buttons) button.disabled = true;
  $('sendFile').hidden = $('cancelFile').hidden = true;
  let confirmed = false;
  try {
    if (action) {
      const result = await api.serviceAction(token, action);
      if (!current()) return;
      feedback.textContent = result.message;
      confirmed = true;
    }
    const result = await api.services(token);
    if (!current()) return;
    status.textContent = result[serviceKey] || result.message || 'État indisponible.';
    if (serviceKey === 'files' && result.ok) {
      $('sendFile').hidden = result.canSend !== true || !!result.pendingFile;
      $('cancelFile').hidden = result.pendingFile !== true;
    }
  } catch {
    if (!current()) return;
    if (action && !confirmed) feedback.textContent = 'Action non confirmée.';
    status.textContent = 'État indisponible. Vérifiez la connexion Wi-Fi.';
  } finally {
    if (current()) for (const button of buttons) button.disabled = false;
  }
}
$('refreshService').addEventListener('click', () => checkService());
for (const action of ['filesCheck', 'notifyTest', 'sendFile', 'cancelFile']) {
  $(action).addEventListener('click', () => {
    if (!$(action).hidden) checkService(action);
  });
}

const switches = ['autoSearch', 'retry', 'androidWifi', 'autostart', 'phoneNotifications', 'notificationPreview'];
let savingPreference = false;
let preferenceRevision = 0;
async function loadPreferences(key) {
  if (savingPreference) return;
  const revision = ++preferenceRevision;
  const status = $('preferenceStatus');
  status.textContent = '';
  for (const id of [...switches, 'forget']) $(id).disabled = true;
  if (key) {
    savingPreference = true;
    try {
      const result = await api.preference(key, key === 'forget' || $(key).checked ? 'on' : 'off');
      status.textContent = result.message;
    } catch { status.textContent = 'Modification non confirmée.'; }
    savingPreference = false;
  }
  try {
    const prefs = await api.preferences();
    if (revision !== preferenceRevision) return;
    for (const id of switches) {
      $(id).checked = prefs[id] === true;
      $(id).disabled = typeof prefs[id] !== 'boolean';
    }
    $('relayState').textContent = prefs.phoneNotifications
      ? (prefs.notificationReady ? 'Relais actif · Nouvelles alertes uniquement, même sans miroir.' : 'En attente du téléphone Android associé.')
      : 'Connectez le téléphone en USB ou Wi-Fi. Le texte des messages est masqué par défaut.';
    $('startupHelp').hidden = !$('autostart').disabled;
    $('knownName').textContent = displayName(prefs.knownName);
    $('remembered').hidden = !$('knownName').textContent;
    $('forget').disabled = false;
  } catch {
    if (revision === preferenceRevision) status.textContent = 'Paramètres de connexion indisponibles.';
  }
}
for (const key of switches) $(key).addEventListener('change', () => loadPreferences(key));
$('forget').addEventListener('click', () => loadPreferences('forget'));

function controls() {
  const busy = transferring || reading;
  $('transferNotice').hidden = !transferring || view() === 'files';
  $('mirror').disabled = (mirrorToken ? mirrorToken !== wifiToken() : !device) || mirrorStopping;
  $('mirrorLabel').textContent = mirrorActive ? 'Arrêter le miroir' : mirrorFailed ? 'Réessayer' : mirrorToken ? 'Demander le miroir' : 'Démarrer le miroir';
  $('usb').disabled = busy || !device;
  $('usb').textContent = listFailed ? 'Réessayer' : 'Actualiser';
  $('send').disabled = busy || !device;
  $('get').disabled = busy || !selected;
  search.disabled = busy || !listing;
  rows.inert = busy;
}

function fileRow(file) {
  const row = document.createElement('button');
  row.className = 'row';
  row.title = file.name;
  const label = document.createElement('span');
  const icon = document.createElement('b');
  const ext = file.name.match(/\.([a-z0-9]{1,4})$/i)?.[1].toUpperCase() || '';
  icon.className = 'kind';
  if (['PDF', 'PNG', 'JPG'].includes(ext)) icon.classList.add(ext);
  icon.setAttribute('aria-hidden', 'true');
  icon.textContent = ext;
  const name = document.createElement('i');
  name.textContent = file.name;
  label.append(icon, name);
  const size = document.createElement('span');
  size.textContent = formatSize(file.size);
  row.append(label, size);
  row.setAttribute('aria-pressed', String(file === selected));
  row.classList.toggle('sel', file === selected);
  row.addEventListener('click', () => {
    const previous = rows.querySelector('.sel');
    previous?.classList.remove('sel');
    previous?.setAttribute('aria-pressed', 'false');
    selected = file;
    row.classList.add('sel');
    row.setAttribute('aria-pressed', 'true');
    controls();
  });
  return row;
}

function render() {
  const query = search.value.toLowerCase();
  const files = listing.filter(file => file.name.toLowerCase().includes(query));
  if (!files.includes(selected)) selected = null;
  const fragment = document.createDocumentFragment();
  files.forEach(file => fragment.append(fileRow(file)));
  rows.replaceChildren(fragment);
  $('empty').hidden = files.length > 0;
  $('empty').textContent = query ? 'Aucun résultat. Effacez le filtre pour voir tous les fichiers.' : 'Placez un fichier dans Download/OConnect sur votre téléphone, puis actualisez.';
  $('summary').textContent = `${files.length} fichier${files.length > 1 ? 's' : ''}`;
  controls();
}

function clearFiles(message) {
  listRevision++;
  reading = false;
  listing = selected = null;
  search.value = '';
  rows.replaceChildren();
  $('summary').textContent = '';
  $('empty').hidden = false;
  $('empty').textContent = message;
}

async function updateUSB() {
  if ($('checkUsb').disabled) return;
  $('checkUsb').disabled = true;
  let state;
  try { state = await api.usbStatus(); } catch { state = { message: 'Vérification USB impossible. Réessayez.' }; }
  $('checkUsb').disabled = false;
  const connected = !!(state.connected && state.serial);
  const joined = connected && device?.serial !== state.serial;
  if (device && (!connected || joined)) {
    disconnected = !network.connected;
    device = null;
    if (!mirrorToken) stopIfActive();
    clearFiles('');
    statusLine.textContent = '';
    if (path.includes('files') || (path.includes('mirrorView') && !mirrorToken)) {
      const root = connected || network.connected ? 'home' : 'welcome';
      show(view() === 'settings' ? [root, 'settings'] : [root]);
    }
  }
  if (connected) {
    if (joined) {
      device = { serial: state.serial, wireless: !!state.wireless };
      if (mirrorFailed && !mirrorToken) clearMirror();
    }
    device.model = state.model === state.serial ? '' : state.model;
    device.android = state.android;
    device.battery = state.battery;
  }
  $('usbHelp').textContent = connected && !device.wireless ? 'Téléphone connecté par USB.' : state.message || 'Déverrouillez votre téléphone et branchez un câble de données.';
  connection('usbStatus', connected && !device.wireless, 'Déconnecté');
  refreshPhone(joined && 'usbGuide');
  controls();
}

function listError(message, sent) {
  listFailed = true;
  clearFiles(message || 'Impossible de lire le dossier USB. Vérifiez la connexion puis réessayez.');
  controls();
  statusLine.textContent = sent ? 'Fichier envoyé. Impossible d’actualiser la liste.' : 'Lecture impossible. Cliquez sur « Réessayer ».';
}

async function connect(sent = false) {
  if (!device || transferring || !path.includes('files')) return;
  const target = device;
  clearFiles('Lecture du dossier…');
  const revision = listRevision;
  listFailed = false;
  reading = true;
  controls();
  statusLine.textContent = 'Lecture du dossier USB…';
  try {
    const response = await api.usb();
    if (revision !== listRevision) return;
    if (response.ok === false) return listError(response.message, sent);
    if (response.serial !== target.serial) return listError('Le téléphone USB a changé. Vérifiez la connexion.', sent);
    listFailed = false;
    listing = [...response.files].sort((a, b) => collator.compare(a.name, b.name));
    search.value = '';
    render();
    statusLine.textContent = sent ? 'Envoi terminé.' : 'Transferts par câble USB';
  } catch {
    if (revision === listRevision) listError('', sent);
  } finally {
    if (revision === listRevision) {
      reading = false;
      controls();
    }
  }
}

async function transfer(send) {
  const target = device;
  if (!target || transferring || reading || (!send && !selected)) return;
  transferring = true;
  controls();
  statusLine.textContent = send ? 'Envoi en cours…' : 'Enregistrement en cours…';
  try {
    const result = send ? await api.send(device.serial) : await api.receive(device.serial, selected.name);
    if (target !== device) return;
    if (!result.ok) {
      if (!result.canceled && listing) {
        selected = null;
        render();
      }
      statusLine.textContent = result.canceled ? 'Transfert annulé.' : result.message || 'Échec du transfert USB. Réessayez.';
      return;
    }
    if (send && listing && path.includes('files')) {
      transferring = false;
      return connect(true);
    }
    statusLine.textContent = send ? 'Envoi terminé.' : 'Fichier enregistré sur le PC.';
  } catch {
    if (target === device) statusLine.textContent = 'Échec du transfert USB. Vérifiez la connexion puis réessayez.';
  } finally {
    transferring = false;
    controls();
  }
}

$('usb').addEventListener('click', () => connect());
search.addEventListener('input', render);
$('send').addEventListener('click', () => transfer(true));
$('get').addEventListener('click', () => transfer(false));
const screenImage = $('mirrorFrame');
let press;
function imagePoint(event) {
  const box = screenImage.getBoundingClientRect();
  const ratio = screenImage.naturalWidth / screenImage.naturalHeight;
  const w = Math.min(box.width, box.height * ratio);
  const h = w / ratio;
  const x = (event.clientX - box.left - (box.width - w) / 2) / w;
  const y = (event.clientY - box.top - (box.height - h) / 2) / h;
  return x >= 0 && x <= 1 && y >= 0 && y <= 1 ? { x, y, ratio } : null;
}
screenImage.addEventListener('pointerdown', event => {
  if (!event.isPrimary || event.button !== 0 || mirrorToken || !mirrorActive) return;
  const point = imagePoint(event);
  if (!point) return;
  event.preventDefault();
  screenImage.setPointerCapture(event.pointerId);
  press = { ...point, id: event.pointerId, time: event.timeStamp };
});
screenImage.addEventListener('lostpointercapture', () => { press = null; });
screenImage.addEventListener('pointerup', async event => {
  if (!press || press.id !== event.pointerId) return;
  const start = press;
  press = null;
  const end = imagePoint(event);
  if (!end || start.ratio !== end.ratio || !mirrorActive || mirrorToken) return;
  const elapsed = event.timeStamp - start.time;
  const tap = elapsed < 450 && Math.hypot(start.x - end.x, start.y - end.y) < 0.012;
  const revision = mirrorRevision;
  const ok = await api.mirrorGesture([start.x, start.y, end.x, end.y, tap ? 0 : elapsed, end.ratio]).catch(() => false);
  if (revision === mirrorRevision) $('mirrorTitle').textContent = ok
    ? (device?.wireless ? 'Miroir Android Wi-Fi' : 'Miroir USB') : 'Geste non transmis. Réessayez.';
});
function clearMirror(error = '') {
  press = null;
  mirrorRevision++;
  mirrorFailed = !!error;
  $('mirrorNotice').textContent = error;
  mirrorActive = false;
  unsubscribe?.();
  unsubscribe = null;
  document.body.classList.remove('live');
  $('mirrorFrame').hidden = true;
  $('mirrorFrame').removeAttribute('src');
  if (frameURL) URL.revokeObjectURL(frameURL);
  frameURL = null;
  controls();
}

async function stopMirror(error = '') {
  mirrorStopping = true;
  clearMirror(error);
  try {
    const result = await api.mirrorStop();
    if (result?.ok === false) $('mirrorNotice').textContent = result.message;
  } catch { $('mirrorNotice').textContent = 'Arrêt du miroir non confirmé.'; }
  mirrorStopping = false;
  controls();
}

async function startMirror() {
  const revision = ++mirrorRevision;
  mirrorFailed = false;
  mirrorActive = true;
  $('mirrorNotice').textContent = mirrorToken ? 'Demande de partage en cours…' : 'Démarrage du miroir Android…';
  controls();
  let decoding = false;
  const listener = async ({ jpeg, png, error, finished }) => {
    if (revision !== mirrorRevision) return;
    if (finished) {
      clearMirror();
      if (view() === 'mirrorView') back();
      return;
    }
    if (error || (!jpeg && !png)) {
      clearMirror(error || 'Miroir interrompu. Vérifiez la connexion.');
      return;
    }
    if (decoding) return;
    decoding = true;
    const frame = $('mirrorFrame');
    try {
      if (frameURL) URL.revokeObjectURL(frameURL);
      frameURL = URL.createObjectURL(new Blob([png || jpeg], { type: png ? 'image/png' : 'image/jpeg' }));
      frame.src = frameURL;
      await frame.decode();
    } catch {
      if (revision === mirrorRevision) stopMirror('Image du miroir illisible. Relancez le miroir.');
      return;
    }
    if (revision !== mirrorRevision) return;
    decoding = false;
    if (png) $('mirrorTitle').textContent = 'Miroir Android · Mode de secours';
    if (frame.hidden) {
      $('mirrorNotice').textContent = '';
      document.body.classList.add('live');
      $('mirrorFrame').hidden = false;
    }
  };
  try {
    unsubscribe = api.onMirror(listener);
    const result = mirrorToken ? await api.wifiMirrorStart(mirrorToken) : await api.mirrorStart(device.serial);
    if (revision !== mirrorRevision) return;
    if (!result.ok) clearMirror(result.message || 'Miroir indisponible.');
    else if (mirrorToken && $('mirrorFrame').hidden) $('mirrorNotice').textContent = result.message || 'Demande envoyée. Vérifiez le téléphone.';
  } catch {
    if (revision !== mirrorRevision) return;
    stopMirror('Miroir indisponible. Vérifiez le téléphone puis réessayez.');
  }
}

$('mirror').addEventListener('click', () => mirrorActive ? stopMirror() : startMirror());
$('recheck').addEventListener('click', () => networkAction('recheck'));
$('discover').addEventListener('click', () => networkAction('discover'));
$('disconnect').addEventListener('click', () => networkAction('disconnect'));
$('quit').addEventListener('click', async () => {
  if (transferring && !window.confirm('Un transfert est en cours. Quitter et interrompre la copie ?')) return;
  try { await api.quit(); } catch { window.alert('Impossible de quitter.'); }
});
function stopIfActive() {
  if (mirrorActive) stopMirror();
}
window.addEventListener('pagehide', stopIfActive);
document.addEventListener('visibilitychange', () => {
  if (document.hidden && !mirrorToken && !screenImage.hidden) stopIfActive();
});
$('checkUsb').addEventListener('click', updateUSB);
show(['welcome']);
refreshPhone();
updateUSB();
updateNetwork();
setInterval(() => {
  updateUSB();
  if (!networkBusy) updateNetwork();
}, 5000);
