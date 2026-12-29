'use strict';

const fs = require('fs');
const fsp = fs.promises;
const path = require('path');
const os = require('os');
const crypto = require('crypto');
const { pipeline } = require('stream/promises');
const { execFile } = require('child_process');

class UsbError extends Error {}

const fallback = 'Opération USB impossible. Vérifiez le câble et réessayez.';
const message = error => error instanceof UsbError ? error.message : fallback;

function failure(error, adb = false) {
  if (error instanceof UsbError) return error;
  const code = error?.code;
  const text = adb ? `${error.stderr || ''}\n${error.stdout || ''}` : '';
  if (adb && code === 'ENOENT') return new UsbError('ADB introuvable. Installez les outils Android platform-tools.');
  if (adb && code === 'ERR_CHILD_PROCESS_STDIO_MAXBUFFER') return new UsbError('Réponse ADB trop longue. Réduisez le nombre de fichiers sur le téléphone.');
  if (error?.killed || code === 'ETIMEDOUT' || /timed out|timeout/i.test(text)) return new UsbError('Délai USB dépassé. Vérifiez le câble et le téléphone.');
  if (/unauthorized/i.test(text)) return new UsbError('Déverrouillez le téléphone et autorisez le débogage USB.');
  if (['EPIPE', 'ECONNRESET', 'ENODEV'].includes(code) || /offline|disconnected|device .*not found|no devices|transport .*not found|closed|broken pipe|connection reset/i.test(text)) return new UsbError('Téléphone déconnecté. Rebranchez le câble USB et actualisez la liste.');
  if (['ENOSPC', 'EDQUOT'].includes(code) || /no space left|quota exceeded/i.test(text)) return new UsbError('Espace insuffisant. Libérez de la place sur le PC ou le téléphone.');
  if (['EACCES', 'EPERM', 'EROFS'].includes(code) || /permission denied|no permissions|not permitted|read-only/i.test(text)) return new UsbError('Accès refusé. Vérifiez les droits sur les fichiers et le périphérique USB.');
  if (['EBUSY', 'EAGAIN'].includes(code) || /busy/i.test(text)) return new UsbError('Ressource USB occupée. Fermez les autres transferts et réessayez.');
  if (code === 'EEXIST' || /file exists|existe déjà/i.test(text)) return new UsbError('Le fichier de destination existe déjà. Choisissez un autre nom.');
  if (code === 'ELOOP' || /Lien USB interdit|too many levels/i.test(text)) return new UsbError('Lien USB interdit. Choisissez un fichier ou un dossier non lié.');
  if (['ENOENT', 'ENOTDIR'].includes(code) || /no such file|Fichier USB absent|does not exist/i.test(text)) return new UsbError('Fichier ou dossier introuvable. Actualisez la liste et vérifiez votre sélection.');
  return new UsbError(fallback);
}

const dir = '/sdcard/Download/OConnect';
const quote = value => `'${value.replace(/'/g, "'\\''")}'`;
const transferTimeout = 10 * 60 * 1000;

async function adb(args, timeout = 15000) {
  try {
    // Le wrapper Electron ne conserve pas util.promisify.custom.
    return await new Promise((resolve, reject) => {
      execFile('adb', args, { timeout, killSignal: 'SIGKILL', maxBuffer: 1024 * 1024 }, (error, stdout, stderr) => {
        if (error) reject(Object.assign(error, { stdout, stderr }));
        else resolve(stdout);
      });
    });
  } catch (e) {
    throw failure(e, true);
  }
}

async function select(serial) {
  const lines = (await adb(['devices', '-l'])).split(/\r?\n/);
  const devices = lines.map(line => line.trim().split(/\s+/))
    .filter(([, , ...fields]) => fields.some(f => /^usb:.+/.test(f)));
  if (!devices.length) throw new UsbError('Branchez un téléphone par câble et activez le débogage USB.');
  if (devices.length > 1) throw new UsbError('Plusieurs appareils USB détectés. Gardez un seul téléphone branché.');
  const [id, state, ...fields] = devices[0];
  if (state === 'unauthorized') throw new UsbError('Déverrouillez le téléphone et autorisez le débogage USB.');
  if (state === 'no' && fields[0] === 'permissions') throw new UsbError('Vérifiez les droits USB et les règles udev sur cet ordinateur.');
  if (state !== 'device') throw new UsbError('Téléphone USB hors ligne. Débranchez puis rebranchez le câble.');
  if (serial !== undefined && id !== serial) throw new UsbError('Le téléphone USB sélectionné a changé. Actualisez la liste.');
  const transport = fields.find(f => /^transport_id:\d+$/.test(f));
  if (!transport) throw new UsbError('Identifiant de transport USB absent. Mettez ADB à jour.');
  const target = ['-t', transport.slice(13)];
  const model = fields.find(f => f.startsWith('model:'));
  return { serial: id, transportId: target[1], model: model?.slice(6).replace(/_/g, ' ') || 'Téléphone Android',
    run: (...args) => adb([...target, ...args], transferTimeout),
    shell: (script, timeout) => adb([...target, 'shell', '-T', script], timeout) };
}

async function transport(serial) {
  if (typeof serial !== 'string' || !serial) throw new UsbError('Sélectionnez un téléphone USB.');
  return (await select(serial)).transportId;
}

async function usbStatus() {
  try {
    const { serial, model, shell } = await select();
    const status = { connected: true, serial, model };
    const [battery, release] = await Promise.allSettled([
      shell('dumpsys battery', 4000), shell('getprop ro.build.version.release', 4000),
    ]);
    if (battery.status === 'fulfilled') {
      const level = Number(battery.value.match(/^\s*level:\s*(\d+)\s*$/m)?.[1]);
      const scale = Number(battery.value.match(/^\s*scale:\s*(\d+)\s*$/m)?.[1] ?? 100);
      if (scale > 0 && level <= scale) status.battery = Math.round(level * 100 / scale);
    }
    if (release.status === 'fulfilled' && /^\d+(?:\.\d+)*$/.test(release.value.trim())) status.android = release.value.trim();
    return status;
  } catch (error) {
    return { connected: false, message: error instanceof UsbError ? error.message : 'Détection USB impossible. Vérifiez ADB et le câble.' };
  }
}

async function device() {
  const { serial, model } = await select();
  return { serial, model };
}

// /sdcard est lui-même un alias Android. Ne suivre aucun lien en dessous.
const guard = `set -e; test ! -L /sdcard/Download && test ! -L ${dir} || { echo 'Lien USB interdit' >&2; exit 1; };`;
function valid(name) {
  return typeof name === 'string' && name && name !== '.' && name !== '..' && !/[\/\x00-\x1f\x7f]/.test(name);
}

async function list(serial) {
  const { shell } = await select(serial);
  const output = await shell(`${guard} test -d ${dir} || exit 0; cd ${dir};
    for f in ./* ./.[!.]* ./..?*; do
      if test -f "$f" && test ! -L "$f"; then
        size=$(stat -c %s "$f"); printf '%s\\0%s\\0' "\${f#./}" "$size";
      fi
    done`);
  const fields = output.split('\0');
  const files = [];
  for (let i = 0; i + 1 < fields.length; i += 2) {
    const name = fields[i], size = Number(fields[i + 1]);
    if (valid(name) && Number.isSafeInteger(size)) files.push({ name, size });
  }
  return files;
}

async function localInfo(file) {
  const hash = crypto.createHash('sha256');
  const stream = fs.createReadStream(file, { flags: fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW });
  for await (const chunk of stream) hash.update(chunk);
  return { size: stream.bytesRead, digest: hash.digest('hex') };
}

function checkFile(remote) {
  return `test ! -L ${remote} || { echo 'Lien USB interdit' >&2; exit 1; }; test -f ${remote} || { echo 'Fichier USB absent' >&2; exit 1; };`;
}

async function verify(shell, remote, local) {
  const { size, digest } = await localInfo(local);
  const result = await shell(`${guard} ${checkFile(remote)} sha256sum < ${remote}`, transferTimeout);
  if (result.trim().split(/\s+/)[0] !== digest) throw new UsbError('Échec de la vérification SHA-256. Vérifiez le câble et réessayez.');
  return size;
}

async function transfer(serial, name, file, sending) {
  if (!valid(name) || typeof file !== 'string' || !path.isAbsolute(file) || file.includes('\0')) throw new UsbError('Nom ou chemin invalide. Choisissez un autre fichier.');
  const { run, shell } = await select(serial);
  const remote = quote(`${dir}/${name}`);
  const parent = sending ? os.tmpdir() : path.dirname(file);
  if (!sending && await fsp.realpath(parent) !== path.resolve(parent)) throw new UsbError('Choisissez un dossier de destination sans lien symbolique.');
  const temp = await fsp.mkdtemp(path.join(parent, '.oconnect-'));
  const local = path.join(temp, 'data');
  try {
    if (!sending) {
      await shell(`${guard} ${checkFile(remote)}`);
      await run('pull', `${dir}/${name}`, local);
      const size = await verify(shell, remote, local);
      await fsp.chmod(local, 0o600);
      await fsp.link(local, file);
      return { name, size };
    }
    if (!(await fsp.lstat(file)).isFile() || await fsp.realpath(file) !== path.resolve(file)) throw new UsbError('Choisissez un fichier ordinaire sans lien symbolique.');
    await pipeline(fs.createReadStream(file, { flags: fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW }),
      fs.createWriteStream(local, { flags: 'wx', mode: 0o600 }));
    const stage = `${dir}/.tmp-${crypto.randomBytes(16).toString('hex')}`;
    const absent = `if test -e ${remote} || test -L ${remote}; then echo 'Le fichier USB existe déjà' >&2; exit 1; fi;`;
    await shell(`${guard} mkdir -p ${dir}; ${absent} mkdir ${stage}`);
    try {
      await run('push', local, `${stage}/data`);
      const size = await verify(shell, `${stage}/data`, local);
      await shell(`${guard} ${absent} mv -n ${stage}/data ${remote}; test ! -e ${stage}/data; test -f ${remote}; test ! -L ${remote}`);
      return { name, size };
    } finally {
      await shell(`${guard} test ! -L ${stage}; rm -f ${stage}/data; rmdir ${stage}`);
    }
  } finally {
    await fsp.rm(temp, { recursive: true, force: true });
  }
}

async function checkedTransfer(...args) {
  try {
    return await transfer(...args);
  } catch (error) {
    throw failure(error);
  }
}

module.exports = { device, list, usbStatus, transport, message,
  push: (serial, file) => checkedTransfer(serial, typeof file === 'string' && path.basename(file), file, true),
  pull: (serial, name, file) => checkedTransfer(serial, name, file, false) };
