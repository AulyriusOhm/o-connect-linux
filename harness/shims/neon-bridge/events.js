'use strict';

const net = require('net');

const KINDS = {
  dsp: { env: 'DSP_EVENT_SOCKET', fallback: '/tmp/oplus-dsp-event' },
  cast: { env: 'CAST_EVENT_SOCKET', fallback: '/tmp/oplus-cast-event' },
  ex: { env: 'EX_EVENT_SOCKET', fallback: '/tmp/oplus-ex-event' },
  rc: { env: 'RC_EVENT_SOCKET', fallback: '/tmp/dsprc-event' },
  rcui: { env: 'RCUI_EVENT_SOCKET', fallback: '/tmp/dsprcui-event' },
};

const DSP_IDS = new Set([
  'databus_callback',
  'child_process_callback',
  'account_status',
  'bind_service',
  'ptc_exit',
  'onNetworkChange',
  'onAgentFound',
  'onAgentLost',
  'onPeerDeviceInfoChanged',
  'onLogBroadcast',
  'connect_callback',
  'usb_state_callback',
  'remote_device_name_change_callback',
  'local_device_name_change_callback',
  'onPeerAccountStateChanged',
  'onPeerCellularStateChanged',
]);

const DATABUS_INNER = new Set([
  'on_register_app_result',
  'on_topic_received',
  'on_dbs_status_result',
  'databus_callback_enable',
]);

const DSP_ALIASES = {
  databus: 'databus_callback',
  agent_found: 'onAgentFound',
  agent_lost: 'onAgentLost',
  peer_info: 'onPeerDeviceInfoChanged',
};

function log(line) {
  try {
    process.stderr.write('[neon-bridge] ' + line + '\n');
  } catch (_) {}
}

function safeCall(cb, value, tag) {
  if (typeof cb !== 'function') return;
  try {
    const r = cb(value);
    if (r && typeof r.then === 'function') {
      try {
        r.then(undefined, (err) => log(`callback ${tag} rejected: ${(err && err.stack) || err}`));
      } catch (_) {}
    }
  } catch (err) {
    log(`callback ${tag} threw: ${(err && err.stack) || err}`);
  }
}

function safeParseObject(str) {
  if (typeof str !== 'string') return undefined;
  const t = str.trim();
  if (!t) return undefined;
  const c = t[0];
  if (c !== '{' && c !== '[' && c !== '"') return undefined;
  try {
    return JSON.parse(t);
  } catch (_) {
    return undefined;
  }
}

function firstDefined(...values) {
  for (const v of values) {
    if (v !== undefined && v !== null) return v;
  }
  return undefined;
}

function parseLine(line) {
  let parsed;
  try {
    parsed = JSON.parse(line);
  } catch (_) {
    parsed = undefined;
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return { raw: line, parsed, event: undefined, hasMsg: false, msgAny: undefined, msgStr: undefined };
  }
  const event = typeof parsed.event === 'string'
    ? parsed.event
    : typeof parsed.event_id === 'string' ? parsed.event_id : undefined;
  const hasMsg = Object.prototype.hasOwnProperty.call(parsed, 'msg');
  const msgAny = hasMsg ? parsed.msg : undefined;
  let msgStr;
  if (hasMsg) {
    msgStr = typeof msgAny === 'string' ? msgAny : JSON.stringify(msgAny);
  }
  return { raw: line, parsed, event, hasMsg, msgAny, msgStr };
}

function payloadObject(d) {
  if (d.hasMsg && d.msgAny && typeof d.msgAny === 'object') return d.msgAny;
  if (typeof d.msgStr === 'string') {
    const p = safeParseObject(d.msgStr);
    if (p !== undefined) return p;
  }
  if (d.hasMsg && d.msgAny !== undefined) return d.msgAny;
  return undefined;
}

function parsedObject(d) {
  const p = payloadObject(d);
  if (p && typeof p === 'object' && !Array.isArray(p)) return p;
  if (d.parsed && typeof d.parsed === 'object' && !Array.isArray(d.parsed)) return d.parsed;
  return undefined;
}

function genericValue(d) {
  if (d.hasMsg && typeof d.msgStr === 'string') return d.msgStr;
  return d.raw;
}

function agentFoundValue(d) {
  let p = payloadObject(d);
  if (p && typeof p === 'object' && !Array.isArray(p)) {
    if (p.device && typeof p.device === 'object') p = p.device;
    const o = { ...p };
    const id = firstDefined(o.protcol_device_id, o.protocol_device_id, o.deviceId, o.device_id, o.deviceID);
    if (id !== undefined) o.protcol_device_id = String(id);
    if (o.device_name === undefined) {
      const n = firstDefined(o.deviceName, o.name);
      if (n !== undefined) o.device_name = String(n);
    }
    if (o.is_same_account === undefined && o.isSameAccount !== undefined) {
      o.is_same_account = o.isSameAccount;
    }
    if (o.connect_address === undefined) {
      const a = firstDefined(o.ip, o.deviceIp, o.address, o.device_address, o.lan_ip, o.ipAddress);
      if (a !== undefined) o.connect_address = String(a);
    }
    if (o.device_type === undefined && o.deviceType !== undefined) o.device_type = o.deviceType;
    if (o.protcol_device_type === undefined && o.device_type !== undefined) {
      o.protcol_device_type = o.device_type;
    }
    return JSON.stringify(o);
  }
  if (Array.isArray(p)) return JSON.stringify(p);
  return genericValue(d);
}

function agentLostValue(d) {
  const p = payloadObject(d);
  if (p && typeof p === 'object' && !Array.isArray(p)) {
    const o = { ...p };
    const id = firstDefined(o.protcol_device_id, o.protocol_device_id, o.deviceId, o.device_id, o.deviceID);
    if (id !== undefined) o.protcol_device_id = String(id);
    return JSON.stringify(o);
  }
  if (typeof p === 'string' && p) return JSON.stringify({ protcol_device_id: p });
  return genericValue(d);
}

function peerInfoValue(d) {
  const p = payloadObject(d);
  if (p && typeof p === 'object' && !Array.isArray(p)) {
    const o = { ...p };
    if (o.batteryInfo !== undefined && typeof o.batteryInfo !== 'string') {
      o.batteryInfo = JSON.stringify(o.batteryInfo);
    }
    if (o.batteryInfo === undefined && (o.batteryLevel !== undefined || o.batteryCharging !== undefined)) {
      o.batteryInfo = JSON.stringify({
        batteryLevel: o.batteryLevel,
        batteryCharging: o.batteryCharging,
      });
    }
    return JSON.stringify(o);
  }
  return genericValue(d);
}

function networkChangeValue(d) {
  const p = payloadObject(d);
  if (p && typeof p === 'object' && !Array.isArray(p)) {
    const o = { ...p };
    if (o.network_status === undefined) {
      const st = firstDefined(o.status, o.state);
      if (st !== undefined) o.network_status = st;
    }
    return JSON.stringify(o);
  }
  if (typeof p === 'string') return JSON.stringify({ network_status: p });
  return genericValue(d);
}

function bindServiceValue(d) {
  const p = payloadObject(d);
  if (p && typeof p === 'object' && !Array.isArray(p)) {
    const o = { ...p };
    if (o.status === undefined) {
      const st = firstDefined(o.state, o.value);
      if (st !== undefined) o.status = st;
    }
    return JSON.stringify(o);
  }
  if (typeof p === 'string' && p) return JSON.stringify({ status: p });
  return genericValue(d);
}

function databusValue(d, innerEvent) {
  const p = payloadObject(d);
  if (innerEvent) {
    const base = p && typeof p === 'object' && !Array.isArray(p) ? { ...p } : {};
    if (p !== undefined && (typeof p !== 'object' || Array.isArray(p))) base.value = p;
    if (d.parsed && typeof d.parsed === 'object' && !Array.isArray(d.parsed)) {
      for (const k of Object.keys(d.parsed)) {
        if (k !== 'event' && k !== 'msg' && !(k in base)) base[k] = d.parsed[k];
      }
    }
    const o = { ...base, event: innerEvent };
    if (innerEvent === 'on_topic_received') {
      if (o.topic_name === undefined && o.topic !== undefined) o.topic_name = o.topic;
      if (o.topic_message === undefined && base.msg !== undefined) {
        o.topic_message = typeof base.msg === 'string' ? base.msg : JSON.stringify(base.msg);
      }
      if (o.topic_message !== undefined && typeof o.topic_message !== 'string') {
        o.topic_message = JSON.stringify(o.topic_message);
      }
    }
    return JSON.stringify(o);
  }
  if (p && typeof p === 'object' && !Array.isArray(p)) {
    if (typeof p.event === 'string') return JSON.stringify(p);
    if ('topic' in p && 'msg' in p) {
      return JSON.stringify({
        event: 'on_topic_received',
        topic_name: p.topic,
        topic_message: typeof p.msg === 'string' ? p.msg : JSON.stringify(p.msg),
      });
    }
    if ('topic_name' in p || 'topic_message' in p) {
      const o = { event: 'on_topic_received', ...p };
      if (o.topic_message !== undefined && typeof o.topic_message !== 'string') {
        o.topic_message = JSON.stringify(o.topic_message);
      }
      return JSON.stringify(o);
    }
    if ('dbs_status' in p) return JSON.stringify({ event: 'on_dbs_status_result', ...p });
    if ('app_id' in p) return JSON.stringify({ event: 'on_register_app_result', ...p });
    return JSON.stringify(p);
  }
  if (typeof p === 'string') {
    const again = safeParseObject(p);
    if (again && typeof again === 'object' && !Array.isArray(again)) return JSON.stringify(again);
    return p;
  }
  return genericValue(d);
}

function dspValueForId(id, d) {
  switch (id) {
    case 'databus_callback':
      return databusValue(d, undefined);
    case 'onAgentFound':
      return agentFoundValue(d);
    case 'onAgentLost':
      return agentLostValue(d);
    case 'onPeerDeviceInfoChanged':
      return peerInfoValue(d);
    case 'onNetworkChange':
      return networkChangeValue(d);
    case 'bind_service':
      return bindServiceValue(d);
    default:
      return genericValue(d);
  }
}

function childProcessValue(d) {
  const p = payloadObject(d);
  if (p && typeof p === 'object' && !Array.isArray(p) && typeof p.event === 'string') {
    return JSON.stringify(p);
  }
  if (d.hasMsg && typeof d.msgStr === 'string') return d.msgStr;
  if (d.parsed && typeof d.parsed === 'object' && d.parsed.data !== undefined) {
    return JSON.stringify({ event: 'OnChildProcessExit', data: d.parsed.data });
  }
  return d.raw;
}

function dispatchDsp(client, d) {
  const rawEv = d.event;
  if (!rawEv) return;
  const ev = DSP_ALIASES[rawEv] || rawEv;
  if (ev === 'OnChildProcessExit') {
    client.emitTo('child_process_callback', d.raw);
    return;
  }
  if (ev === 'child_process_callback') {
    client.emitTo('child_process_callback', childProcessValue(d));
    return;
  }
  if (DATABUS_INNER.has(ev)) {
    client.emitTo('databus_callback', databusValue(d, ev));
    return;
  }
  if (DSP_IDS.has(ev)) {
    client.emitTo(ev, dspValueForId(ev, d));
    return;
  }
  if (client.hasSub(ev)) {
    client.emitTo(ev, genericValue(d));
  }
}

function innerEventValue(d, ev) {
  const p = payloadObject(d);
  const o = {};
  if (p && typeof p === 'object' && !Array.isArray(p)) Object.assign(o, p);
  else if (d.hasMsg && d.msgAny !== undefined) o.msg = d.msgAny;
  if (d.parsed && typeof d.parsed === 'object' && !Array.isArray(d.parsed)) {
    for (const k of Object.keys(d.parsed)) {
      if (k !== 'event' && k !== 'msg' && !(k in o)) o[k] = d.parsed[k];
    }
  }
  o.event = ev;
  return JSON.stringify(o);
}

function dispatchCast(client, d) {
  const ev = d.event;
  if (ev && client.hasSub(ev)) {
    let value = d.raw;
    if (d.hasMsg) {
      const p = payloadObject(d);
      if (p && typeof p === 'object' && !Array.isArray(p) && typeof p.event === 'string') {
        value = JSON.stringify(p);
      } else {
        value = d.msgStr || d.raw;
      }
    }
    client.emitTo(ev, value);
    return;
  }
  if (ev) {
    client.emitShared(d.raw);
    return;
  }
  const again = safeParseObject(d.raw);
  if (again && typeof again === 'object' && typeof again.event === 'string') {
    client.emitShared(d.raw);
  }
}

function dispatchRc(client, d) {
  const ev = d.event;
  if (ev && client.hasSub(ev)) {
    let value;
    if (d.hasMsg) {
      const p = payloadObject(d);
      if (typeof p === 'string') value = p;
      else if (p && typeof p === 'object') value = JSON.stringify(p);
      else value = d.msgStr || d.raw;
    } else {
      value = d.raw;
    }
    client.emitTo(ev, value);
    return;
  }
  if (ev) {
    client.emitShared(innerEventValue(d, ev));
    return;
  }
  if (d.raw && d.raw.trim()) client.emitShared(d.raw);
}

class EventClient {
  constructor(kind) {
    this.kind = kind;
    this.subs = new Map();
    this.socket = null;
    this.connected = false;
    this.connecting = false;
    this.buffer = '';
    this.reconnectTimer = null;
    this.attempt = 0;
    this.lastError = '';
    this.closed = false;
  }

  path() {
    const def = KINDS[this.kind];
    const v = process.env[def.env];
    return typeof v === 'string' && v.length > 0 ? v : def.fallback;
  }

  hasSub(id) {
    const set = this.subs.get(id);
    return !!(set && set.size > 0);
  }

  subscribe(id, cb) {
    if (typeof id !== 'string' || !id) return false;
    if (typeof cb !== 'function') return false;
    let set = this.subs.get(id);
    if (!set) {
      set = new Set();
      this.subs.set(id, set);
    }
    set.add(cb);
    this.closed = false;
    this.ensureConnected();
    return true;
  }

  unsubscribe(id, cb) {
    if (typeof id !== 'string') return false;
    const set = this.subs.get(id);
    if (!set) return false;
    if (typeof cb === 'function') set.delete(cb);
    else set.clear();
    if (set.size === 0) this.subs.delete(id);
    if (this.subs.size === 0) this.destroy();
    return true;
  }

  emitTo(id, value) {
    const set = this.subs.get(id);
    if (!set) return;
    for (const cb of Array.from(set)) safeCall(cb, value, `${this.kind}:${id}`);
  }

  emitShared(value) {
    for (const id of Array.from(this.subs.keys())) this.emitTo(id, value);
  }

  ensureConnected() {
    if (this.socket || this.connecting) return;
    if (this.subs.size === 0) return;
    this.connect();
  }

  connect() {
    const path = this.path();
    this.connecting = true;
    let sock;
    try {
      sock = net.createConnection({ path });
    } catch (err) {
      this.connecting = false;
      this.noteError(err);
      this.scheduleReconnect();
      return;
    }
    this.socket = sock;
    try {
      sock.setEncoding('utf8');
    } catch (_) {}
    try {
      if (typeof sock.unref === 'function') sock.unref();
    } catch (_) {}

    sock.on('connect', () => {
      if (this.socket !== sock) return;
      this.connecting = false;
      this.connected = true;
      this.attempt = 0;
      this.lastError = '';
      this.buffer = '';
      if (process.env.NEON_BRIDGE_SEND_SUBSCRIBE === '1') {
        for (const id of this.subs.keys()) {
          try {
            sock.write(JSON.stringify({ action: 'subscribe', event_id: id, event: id }) + '\n');
          } catch (_) {}
        }
      }
      log(`event ${this.kind} connected ${path} (${this.subs.size} subscription(s))`);
    });

    sock.on('data', (chunk) => {
      if (this.socket !== sock) return;
      this.buffer += chunk;
      if (this.buffer.length > 4 * 1024 * 1024) this.buffer = this.buffer.slice(-1024 * 1024);
      let idx;
      while ((idx = this.buffer.indexOf('\n')) >= 0) {
        let line = this.buffer.slice(0, idx);
        this.buffer = this.buffer.slice(idx + 1);
        if (line.endsWith('\r')) line = line.slice(0, -1);
        if (!line.trim()) continue;
        this.onLine(line);
      }
    });

    sock.on('error', (err) => {
      if (this.socket !== sock) return;
      this.noteError(err);
    });

    sock.on('close', () => {
      if (this.socket !== sock) return;
      this.socket = null;
      this.connecting = false;
      this.connected = false;
      this.buffer = '';
      this.scheduleReconnect();
    });
  }

  noteError(err) {
    const code = err && (err.code || err.message) ? err.code || err.message : String(err);
    const msg = `${this.kind} socket ${this.path()}: ${code} (retrying)`;
    if (msg !== this.lastError) {
      this.lastError = msg;
      log(msg);
    }
  }

  scheduleReconnect() {
    if (this.closed) return;
    if (this.subs.size === 0) return;
    if (this.reconnectTimer) return;
    const delay = Math.min(5000, 200 * Math.pow(2, Math.min(this.attempt, 5)));
    this.attempt += 1;
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      if (this.closed || this.subs.size === 0) return;
      if (this.socket || this.connecting) return;
      this.connect();
    }, delay);
    if (typeof this.reconnectTimer.unref === 'function') this.reconnectTimer.unref();
  }

  destroy() {
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    const sock = this.socket;
    this.socket = null;
    this.connecting = false;
    this.connected = false;
    this.buffer = '';
    if (sock) {
      try {
        sock.removeAllListeners();
        sock.destroy();
      } catch (_) {}
    }
  }

  close() {
    this.closed = true;
    this.destroy();
  }

  onLine(line) {
    const d = parseLine(line);
    switch (this.kind) {
      case 'dsp':
        dispatchDsp(this, d);
        break;
      case 'cast':
      case 'ex':
        dispatchCast(this, d);
        break;
      case 'rc':
      case 'rcui':
        dispatchRc(this, d);
        break;
      default:
        break;
    }
  }
}

class EventHub {
  constructor() {
    this.clients = new Map();
  }

  client(kind) {
    let c = this.clients.get(kind);
    if (!c) {
      c = new EventClient(kind);
      this.clients.set(kind, c);
    }
    return c;
  }

  subscribe(kind, id, cb) {
    if (typeof id !== 'string' || !id || typeof cb !== 'function') return false;
    return this.client(kind).subscribe(id, cb);
  }

  unsubscribe(kind, id, cb) {
    const c = this.clients.get(kind);
    return c ? c.unsubscribe(id, cb) : false;
  }

  closeAll() {
    for (const c of this.clients.values()) c.close();
    this.clients.clear();
  }
}

module.exports = {
  EventHub,
  KINDS,
  parseLine,
  dispatchDsp,
  dispatchCast,
  dispatchRc,
};
