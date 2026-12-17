'use strict';

const fs = require('fs');
const net = require('net');
const os = require('os');
const path = require('path');

const tmpBase = path.join(os.tmpdir(), `neon-bridge-selftest-${process.pid}`);
const dspSock = path.join(tmpBase, 'dsp.sock');
const castSock = path.join(tmpBase, 'cast.sock');
const absentBase = path.join(tmpBase, 'absent');

process.env.DSP_EVENT_SOCKET = dspSock;
process.env.CAST_EVENT_SOCKET = castSock;
process.env.EX_EVENT_SOCKET = absentBase + '-ex.sock';
process.env.RC_EVENT_SOCKET = absentBase + '-rc.sock';
process.env.RCUI_EVENT_SOCKET = absentBase + '-rcui.sock';
process.env.NEON_BRIDGE_REGISTRY_PATH = path.join(tmpBase, 'registry.json');

const bridge = require('./index');

const results = [];
function check(condition, label, detail) {
  const passed = !!condition;
  results.push(passed);
  console.log((passed ? '  OK   ' : '  FAIL ') + label + (detail ? `  [${detail}]` : ''));
  return passed;
}

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitFor(fn, timeoutMs = 5000, label = 'condition') {
  const start = Date.now();
  while (!fn()) {
    if (Date.now() - start > timeoutMs) throw new Error(`timeout waiting for ${label}`);
    await delay(10);
  }
}

function once(timeoutMs = 5000, label = 'event') {
  let settled = false;
  let timer = null;
  let resolveFn;
  let rejectFn;
  const promise = new Promise((resolve, reject) => {
    resolveFn = resolve;
    rejectFn = reject;
    timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        reject(new Error(`timeout waiting for ${label}`));
      }
    }, timeoutMs);
  });
  return {
    promise,
    push(value) {
      if (settled) return;
      settled = true;
      if (timer) clearTimeout(timer);
      resolveFn(value);
    },
  };
}

class TestServer {
  constructor(socketPath) {
    this.path = socketPath;
    this.server = null;
    this.clients = new Set();
    this.onConnect = null;
  }

  listen() {
    return new Promise((resolve, reject) => {
      try {
        fs.mkdirSync(path.dirname(this.path), { recursive: true });
      } catch (_) {}
      try {
        fs.unlinkSync(this.path);
      } catch (_) {}
      const server = net.createServer((sock) => {
        this.clients.add(sock);
        sock.on('close', () => this.clients.delete(sock));
        sock.on('error', () => {});
        sock.setEncoding('utf8');
        sock.on('data', () => {});
        if (typeof this.onConnect === 'function') this.onConnect(sock);
      });
      server.once('error', reject);
      server.listen(this.path, () => {
        server.removeListener('error', reject);
        server.on('error', () => {});
        this.server = server;
        resolve();
      });
    });
  }

  broadcast(message) {
    const line = typeof message === 'string' ? message : JSON.stringify(message);
    const data = line + '\n';
    for (const sock of Array.from(this.clients)) {
      try {
        sock.write(data);
      } catch (_) {}
    }
  }

  destroyClients() {
    for (const sock of Array.from(this.clients)) {
      try {
        sock.destroy();
      } catch (_) {}
    }
    this.clients.clear();
  }

  close() {
    return new Promise((resolve) => {
      this.destroyClients();
      const server = this.server;
      this.server = null;
      if (!server) {
        resolve();
        return;
      }
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        resolve();
      };
      server.close(finish);
      try {
        fs.unlinkSync(this.path);
      } catch (_) {}
      setTimeout(finish, 150);
    });
  }
}

async function main() {
  const unhandled = [];
  process.on('unhandledRejection', (reason) => {
    unhandled.push(reason);
  });

  console.log('== proxy fallback (aucun appel ne lève)');
  {
    const stderrWrite = process.stderr.write;
    let captured = '';
    process.stderr.write = function (chunk, ...rest) {
      captured += String(chunk);
      return true;
    };
    let threw = false;
    try {
      const unknown = bridge.__totally_unknown_method__;
      const returned = bridge.__totally_unknown_method__('x', 1);
      returned.foo.bar();
      String(returned);
      JSON.stringify(returned);
      void unknown;
    } catch (_) {
      threw = true;
    }
    process.stderr.write = stderrWrite;
    check(!threw, 'accès/appel arbitraire au Proxy ne lève pas');
    check(captured.includes('BRIDGE_ACCESS __totally_unknown_method__'), 'BRIDGE_ACCESS journalisé sur stderr', captured.split('\n')[0]);
    let awaited;
    try {
      awaited = await Promise.resolve(bridge.__totally_unknown_method__('y'));
    } catch (_) {
      awaited = 'threw';
    }
    check(awaited === undefined, 'valeur de repli compatible await (résout undefined)');

    const failures = [];
    for (const name of bridge.__apiNames()) {
      try {
        const value = bridge[name];
        if (typeof value === 'function') {
          const r = value();
          if (r && typeof r.then === 'function' && typeof r.catch === 'function') await r;
        }
      } catch (err) {
        failures.push(`${name}: ${err.message}`);
      }
    }
    check(failures.length === 0, 'toutes les méthodes connues appelables sans lever', failures.slice(0, 5).join('; '));
  }

  console.log('\n== implémentations Linux');
  {
    let info = null;
    let threw = false;
    try {
      info = bridge.GetSystemInfo();
    } catch (_) {
      threw = true;
    }
    check(!threw && info && typeof info === 'object', 'GetSystemInfo renvoie un objet');
    check(info && typeof info.Model === 'string' && info.Model.length > 0, 'GetSystemInfo.Model non vide', info && info.Model);
    check(info && typeof info.UUID === 'string' && typeof info.Serial === 'string', 'GetSystemInfo UUID/Serial sont des chaînes');
    check(bridge.isSupportedWindows() === false, 'isSupportedWindows() === false');

    const power = bridge.GetSystemPowerInfo();
    check(power && typeof power.hasBattery === 'boolean' && typeof power.isCharging === 'number' && typeof power.percent === 'number',
      'GetSystemPowerInfo() : {hasBattery, isCharging, percent}');

    check(typeof bridge.wifiInformation() === 'string', 'wifiInformation() renvoie une chaîne');
    const none = bridge.find_processes_by_name('__neon_bridge_no_such_process__');
    check(Array.isArray(none) && none.length === 0, 'find_processes_by_name() renvoie un tableau');
    check(Array.isArray(bridge.find_processes_by_name('node')), 'find_processes_by_name("node") renvoie un tableau');
    const free = bridge.get_volume_free_space('/');
    check(free && typeof free.free === 'number' && free.free >= 0 && typeof free.total === 'number', 'get_volume_free_space("/") : {free,total}', JSON.stringify(free));

    const regKey = 'HKEY_CURRENT_USER\\Software\\OConnect';
    check(bridge.WriteRegistry(regKey, 'deviceClientId', 'TESTID-42') === true, 'WriteRegistry() écrit dans le JSON');
    check(bridge.ReadRegistry(regKey, 'deviceClientId') === 'TESTID-42', 'ReadRegistry() relit la valeur JSON');
    check(Array.isArray(bridge.EnumerateRegistrySubkeys(regKey)), 'EnumerateRegistrySubkeys() renvoie un tableau');
    bridge.WriteRegistry('HKEY_LOCAL_MACHINE\\SOFTWARE\\OConnectPackages', 'Fake.Pkg', 'x');
    const subs = bridge.EnumerateRegistrySubkeys('HKEY_LOCAL_MACHINE\\SOFTWARE\\OConnectPackages');
    check(subs.includes('Fake.Pkg'), 'EnumerateRegistrySubkeys relit les sous-clés', JSON.stringify(subs));
    const guid = bridge.ReadRegistry('HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Cryptography', 'MachineGuid');
    check(typeof guid === 'string' && (guid.length > 0 || !fs.existsSync('/etc/machine-id')), 'MachineGuid lit /etc/machine-id', guid);

    const qs = bridge.QueryServiceStatus('O+Connect Service');
    check(qs && qs.state === 'running', 'QueryServiceStatus() -> state=running');
    check(bridge.ShellExecuteEx('sc.exe', '', '', 'runas', false) === -1223, 'ShellExecuteEx() -> -1223 (annulé)');
    check(bridge.StartMonitorPackagesRegistry('HKLM\\x', () => {}) === true, 'StartMonitorPackagesRegistry() -> true');
    check(bridge.StopMonitorPackagesRegistry() === true, 'StopMonitorPackagesRegistry() -> true');
    check(bridge.DeleteCurrentUserRegistAutoRun('/x') === true, 'DeleteCurrentUserRegistAutoRun() -> true');

    check(bridge.notificationShowToast('k', '{}') === true, 'notificationShowToast() no-op');
    check(bridge.notificationSilentShowToast('k', '{}') === true, 'notificationSilentShowToast() no-op');
    check(bridge.notificationDeleteToast('k') === true, 'notificationDeleteToast() no-op');
    check(bridge.notificationRegisterCallback(() => {}) === true, 'notificationRegisterCallback() no-op');

    const perm = new Promise((resolve, reject) => {
      const t = setTimeout(() => reject(new Error('timeout requestNotificationPermission')), 1000);
      bridge.requestNotificationPermission((v) => {
        clearTimeout(t);
        resolve(v);
      });
    });
    check(await perm === true, 'requestNotificationPermission(cb) -> cb(true)');
    const permRt = new Promise((resolve, reject) => {
      const t = setTimeout(() => reject(new Error('timeout requestNotificationPermissionRealtime')), 1000);
      bridge.requestNotificationPermissionRealtime((v) => {
        clearTimeout(t);
        resolve(v);
      });
    });
    check(await permRt === true, 'requestNotificationPermissionRealtime(cb) -> cb(true)');
    const center = bridge.openNotificationCenter();
    check(center && typeof center.then === 'function', 'openNotificationCenter() renvoie une Promise');
    check(typeof (await center) === 'string', 'openNotificationCenter() résout une chaîne');

    const netPerm = new Promise((resolve, reject) => {
      const t = setTimeout(() => reject(new Error('timeout registerNetworkPermissionCallback')), 1000);
      bridge.registerNetworkPermissionCallback((v) => {
        clearTimeout(t);
        resolve(v);
      });
    });
    check(await netPerm === true, 'registerNetworkPermissionCallback(cb) -> cb(true)');
    let checkNet = null;
    bridge.registerNetworkPermissionCallback((v) => {
      checkNet = v;
    });
    check(bridge.checkLocalNetwork() === true, 'checkLocalNetwork() -> true');
    await delay(60);
    check(checkNet === true, 'checkLocalNetwork() notifie le callback');

    check(bridge.getAgentState() === 'disconnected', 'getAgentState() -> "disconnected"');
    check(bridge.registerAgentCallback(() => {}, () => {}, () => {}) === true, 'registerAgentCallback() no-op');
    check(bridge.createAgent() === true && bridge.connectAgent() === true && bridge.reSetAgent() === true, 'createAgent/connectAgent/reSetAgent no-op');
    check(bridge.sendMsg('{}') === true, 'sendMsg() no-op');
    check(await bridge.uploadLoggerFile('fid', 'feedback', 'ota') === true, 'uploadLoggerFile() résout true');
    check(bridge.initLog('/tmp') === true, 'initLog() -> true');

    check(typeof bridge.getSystemVolume() === 'number', 'getSystemVolume() renvoie un nombre');
    check(typeof bridge.getSystemMute() === 'boolean', 'getSystemMute() renvoie un booléen');
    check(Array.isArray(bridge.listAudioDevices()), 'listAudioDevices() renvoie un tableau');
    check(bridge.storeVolumeSnapshot() === true && bridge.restoreVolumeSnapshot() === true, 'snapshot volume stocké/restauré');
    check(bridge.play_mp3('/tmp/__no_such_audio__.mp3') === false, 'play_mp3(fichier absent) -> false sans lever');

    check(JSON.parse(bridge.getClipboardCopyFilePaths()).filename === '', 'getClipboardCopyFilePaths() JSON officiel');
    check(bridge.initclipboard() === true && bridge.stopClipboardListening() === true, 'clipboard no-op');
    const wall = bridge.getDesktopWallpaper();
    check(wall && typeof wall.code === 'number', 'getDesktopWallpaper() -> {code,data}');
    check(bridge.hasUnreadNotification() === false, 'hasUnreadNotification() -> false');
  }

  console.log('\n== événements cast');
  const cast = new TestServer(castSock);
  await cast.listen();
  {
    const got = once(5000, 'cast_callback');
    const handle = bridge.subscribeCast('cast_callback', (payload) => got.push(payload));
    check(handle === true, 'subscribeCast() accepté');
    await waitFor(() => cast.clients.size > 0, 5000, 'connexion socket cast');
    cast.broadcast({ event: 'onCastSuccess', msg: JSON.stringify({ component: null }) });
    const payload = await got.promise;
    check(typeof payload === 'string', 'cast cb reçoit une chaîne');
    const outer = JSON.parse(payload);
    check(outer.event === 'onCastSuccess', 'cast: outer.event === onCastSuccess');
    const body = JSON.parse(outer.msg);
    check(body && body.component === null, 'cast: double JSON.parse de msg');

    const gotQuality = once(5000, 'onImageQualityChanged');
    bridge.subscribeCast('cast_callback', (p) => {
      try {
        const o = JSON.parse(p);
        if (o.event === 'onImageQualityChanged') gotQuality.push(o);
      } catch (_) {}
    });
    cast.broadcast({ event: 'onImageQualityChanged', msg: '1080' });
    const q = await gotQuality.promise;
    check(q.msg === '1080', 'cast: onImageQualityChanged msg brut conservé');
  }

  console.log('\n== événements dsp');
  let dsp = new TestServer(dspSock);
  await dsp.listen();
  {
    const gotDatabus = once(5000, 'databus_callback');
    bridge.subscribe('databus_callback', (p) => gotDatabus.push(p));
    await waitFor(() => dsp.clients.size > 0, 5000, 'connexion socket dsp');
    const inner = {
      event: 'on_topic_received',
      topic_name: 'Oplus_MacConnect',
      topic_message: JSON.stringify({ key: 'batteryInfo', value: JSON.stringify({ batteryLevel: 77, batteryCharging: 1 }) }),
    };
    dsp.broadcast({ event: 'databus_callback', msg: JSON.stringify(inner) });
    const p = await gotDatabus.promise;
    const parsed = JSON.parse(p);
    check(parsed.event === 'on_topic_received' && parsed.topic_name === 'Oplus_MacConnect', 'databus: enveloppe déballée vers {event:on_topic_received,…}');
    const topicMsg = JSON.parse(parsed.topic_message);
    check(topicMsg.key === 'batteryInfo' && JSON.parse(topicMsg.value).batteryLevel === 77, 'databus: topic_message double-encodé parseable');

    const gotDatabus2 = once(5000, 'databus_callback engine');
    bridge.subscribe('databus_callback', (v) => gotDatabus2.push(v));
    dsp.broadcast({ event: 'databus_callback', msg: JSON.stringify({ topic: 'Oplus_MacConnect', msg: JSON.stringify({ key: 'apInfo', value: 'x' }) }) });
    const p2 = JSON.parse(await gotDatabus2.promise);
    check(p2.event === 'on_topic_received' && p2.topic_name === 'Oplus_MacConnect' && typeof p2.topic_message === 'string',
      'databus: forme {topic,msg} normalisée en on_topic_received');

    const gotDatabus3 = once(5000, 'databus_callback inner event');
    bridge.subscribe('databus_callback', (v) => gotDatabus3.push(v));
    dsp.broadcast({ event: 'on_topic_received', msg: JSON.stringify({ topic_name: 'T', topic_message: '{"key":"x"}' }) });
    const p3 = JSON.parse(await gotDatabus3.promise);
    check(p3.event === 'on_topic_received' && p3.topic_name === 'T', 'databus: événement interne routé et normalisé');

    const gotConnect = once(5000, 'connect_callback');
    bridge.subscribe('connect_callback', (v) => gotConnect.push(v));
    const connectData = { device_id: 'AA0000000003', device_name: 'OnePlus',
      device_type: 1, device_address: '192.168.42.10', is_same_account: false,
      connect_type: 8, lan_ip: '192.168.42.10' };
    dsp.broadcast({ event: 'connect_callback', msg: JSON.stringify({ event: 'onConnected', data: connectData }) });
    const connectRaw = await gotConnect.promise;
    const connectObj = JSON.parse(connectRaw);
    check(typeof connectRaw === 'string' && connectObj.event === 'onConnected'
      && connectObj.data && connectObj.data.device_id === 'AA0000000003'
      && connectObj.data.device_address === '192.168.42.10'
      && connectObj.data.connect_type === 8,
      'connect_callback: chaîne JSON {event:onConnected, data} livrée au main');

    const gotAgent = once(5000, 'onAgentFound');
    bridge.subscribe('onAgentFound', (v) => gotAgent.push(v));
    dsp.broadcast({ event: 'onAgentFound', msg: JSON.stringify({ deviceId: 'ABC123', deviceName: 'Phone', deviceType: 10, ip: '10.0.0.5', isSameAccount: true }) });
    const ag = JSON.parse(await gotAgent.promise);
    check(ag.protcol_device_id === 'ABC123' && ag.device_name === 'Phone' && ag.connect_address === '10.0.0.5' && ag.is_same_account === true && ag.device_type === 10,
      'onAgentFound: device normalisé pour le renderer (protcol_device_id/…)');

    const gotAgentAlias = once(5000, 'onAgentFound alias');
    bridge.subscribe('onAgentFound', (v) => gotAgentAlias.push(v));
    dsp.broadcast({ event: 'agent_found', msg: JSON.stringify({ deviceId: 'ALIAS1', deviceName: 'AliasPhone', ip: '1.2.3.4', isSameAccount: false, deviceType: 3 }) });
    const aliasDev = JSON.parse(await gotAgentAlias.promise);
    check(aliasDev.protcol_device_id === 'ALIAS1' && aliasDev.device_name === 'AliasPhone' && aliasDev.connect_address === '1.2.3.4',
      'onAgentFound: alias moteur agent_found normalisé');

    const gotAccount = once(5000, 'account_status');
    bridge.subscribe('account_status', (v) => gotAccount.push(v));
    await waitFor(() => dsp.clients.size > 0, 5000, 'socket dsp pour ligne fragmentée');
    const dspSockForChunks = Array.from(dsp.clients)[0];
    const accountLine = JSON.stringify({ event: 'account_status', msg: JSON.stringify({ status: 'invalid' }) }) + '\r\n';
    dspSockForChunks.write(accountLine.slice(0, 15));
    await delay(20);
    dspSockForChunks.write(accountLine.slice(15));
    const acc = JSON.parse(await gotAccount.promise);
    check(acc.status === 'invalid', 'dsp: ligne fragmentée (CRLF) reconstituée');

    const gotLost = once(5000, 'onAgentLost');
    bridge.subscribe('onAgentLost', (v) => gotLost.push(v));
    dsp.broadcast({ event: 'onAgentLost', msg: JSON.stringify({ deviceId: 'ABC123' }) });
    const lost = JSON.parse(await gotLost.promise);
    check(lost.protcol_device_id === 'ABC123', 'onAgentLost: protcol_device_id présent');

    const gotBind = once(5000, 'bind_service');
    bridge.subscribe('bind_service', (v) => gotBind.push(v));
    dsp.broadcast({ event: 'bind_service', msg: JSON.stringify({ status: 'service_connected' }) });
    check(JSON.parse(await gotBind.promise).status === 'service_connected', 'bind_service: {status}');

    const gotNet = once(5000, 'onNetworkChange');
    bridge.subscribe('onNetworkChange', (v) => gotNet.push(v));
    dsp.broadcast({ event: 'onNetworkChange', msg: JSON.stringify({ network_status: 'Connected' }) });
    check(JSON.parse(await gotNet.promise).network_status === 'Connected', 'onNetworkChange: {network_status}');

    const gotPeer = once(5000, 'onPeerDeviceInfoChanged');
    bridge.subscribe('onPeerDeviceInfoChanged', (v) => gotPeer.push(v));
    dsp.broadcast({ event: 'onPeerDeviceInfoChanged', msg: JSON.stringify({ batteryLevel: 55, batteryCharging: 1 }) });
    const peer = JSON.parse(await gotPeer.promise);
    check(JSON.parse(peer.batteryInfo).batteryLevel === 55, 'onPeerDeviceInfoChanged: batteryInfo JSON en chaîne');

    const cpValues = [];
    bridge.subscribe('child_process_callback', (v) => cpValues.push(v));
    dsp.broadcast({ event: 'child_process_callback', msg: JSON.stringify({ event: 'OnChildProcessExit', data: { status: 1, pid: 42 } }) });
    dsp.broadcast(JSON.stringify({ event: 'OnChildProcessExit', data: { status: 0, pid: 7 } }));
    await waitFor(() => cpValues.length >= 2, 5000, 'child_process_callback x2');
    const cp1 = JSON.parse(cpValues[0]);
    const cp2 = JSON.parse(cpValues[1]);
    check(cp1.event === 'OnChildProcessExit' && cp1.data.pid === 42, 'child_process_callback: enveloppe {event,msg} déballée');
    check(cp2.event === 'OnChildProcessExit' && cp2.data.status === 0 && cp2.data.pid === 7, 'child_process_callback: forme non double-encodée conservée');

    const gotLog1 = once(5000, 'onLogBroadcast #1');
    let logValues = [];
    bridge.subscribe('onLogBroadcast', (v) => {
      logValues.push(v);
      if (logValues.length === 1) gotLog1.push(v);
    });
    dsp.broadcast({ event: 'onLogBroadcast', msg: JSON.stringify({ randomid: 'first' }) });
    check(JSON.parse(await gotLog1.promise).randomid === 'first', 'onLogBroadcast: avant reconnexion');

    console.log('\n== reconnexion + ré-abonnement');
    await dsp.close();
    const dsp2 = new TestServer(dspSock);
    dsp2.onConnect = (sock) => {
      setTimeout(() => {
        try {
          sock.write(JSON.stringify({ event: 'onLogBroadcast', msg: JSON.stringify({ randomid: 'second' }) }) + '\n');
        } catch (_) {}
      }, 20);
    };
    await dsp2.listen();
    await waitFor(() => logValues.length >= 2, 8000, 'événement après reconnexion');
    check(JSON.parse(logValues[1]).randomid === 'second', 'reconnexion: abonnement rejoué sans ré-enregistrer le callback');
    dsp = dsp2;

    const gotBind2 = once(5000, 'bind_service after reconnect');
    bridge.subscribe('bind_service', (v) => {
      if (JSON.parse(v).status === 'service_connected_again') gotBind2.push(v);
    });
    await waitFor(() => dsp.clients.size > 0, 5000, 'socket dsp après reconnexion');
    dsp.broadcast({ event: 'bind_service', msg: JSON.stringify({ status: 'service_connected_again' }) });
    check(JSON.parse(await gotBind2.promise).status === 'service_connected_again', 'nouvel abonnement opérationnel après reconnexion');
  }

  console.log('\n== sockets ex/rc/rcui absents (tolérance)');
  {
    let threw = false;
    try {
      bridge.subscribeEx('ex_callback', () => {});
      bridge.subscribeRc('remote_control_callback', () => {});
      bridge.subscribeRcUi('privacy_screen_callback', () => {});
    } catch (_) {
      threw = true;
    }
    await delay(300);
    check(!threw, 'subscribeEx/subscribeRc/subscribeRcUi sur socket absent ne lèvent pas');
    check(bridge.unsubscribeEx('ex_callback') === true && bridge.unsubscribeRc('remote_control_callback') === true && bridge.unsubscribeRcUi('privacy_screen_callback') === true,
      'unsubscribe* correspondants');
    check(bridge.subscribe('', null) === false && bridge.subscribeCast('cast_callback', null) === false, 'arguments invalides -> false sans lever');
  }

  check(unhandled.length === 0, 'aucune unhandledRejection', unhandled.map(String).join('; '));

  bridge.__shutdown();
  await dsp.close();
  await cast.close();
  try {
    fs.rmSync(tmpBase, { recursive: true, force: true });
  } catch (_) {}

  const failed = results.filter((x) => !x).length;
  const total = results.length;
  console.log(`\nSELFTEST ${failed === 0 ? 'OK' : 'FAIL'} (${total} vérifications, ${total - failed} ok)`);
  process.exit(failed === 0 ? 0 : 1);
}

main().catch((err) => {
  console.error('SELFTEST FAIL (exception)', err && err.stack ? err.stack : err);
  try {
    bridge.__shutdown();
  } catch (_) {}
  process.exit(1);
});
