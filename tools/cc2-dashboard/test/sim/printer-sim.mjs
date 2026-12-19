// A loopback simulator of a Centauri Carbon 2: MQTT over WebSocket (the printer's port 9001), the MJPEG
// camera (port 8080) and /system/info (port 80). It answers from a real, sanitized capture
// (test/fixtures/cc2_fw_02_02_00_03.json) and has switches for the misbehaviour a dashboard must survive.
// Dependencies: none (Node built-ins only).
import http from 'node:http';
import net from 'node:net';
import { EventEmitter } from 'node:events';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { upgrade, WsConnection } from './ws-lite.mjs';
import { PacketReader, T, connack, suback, unsuback, puback, pingresp, publish, topicMatches } from './mqtt-lite.mjs';
import * as scenarios from './scenarios.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const FIXTURES = path.join(here, '..', 'fixtures');
const clone = (value) => JSON.parse(JSON.stringify(value));

export const FIXTURE = JSON.parse(readFileSync(path.join(FIXTURES, 'cc2_fw_02_02_00_03.json'), 'utf8'));
export const FRAMES = [0, 1, 2].map((i) => readFileSync(path.join(FIXTURES, `camera-frame-${i}.jpg`)));

// The only requests a read-only dashboard may send. Anything else is recorded as a violation, unless the simulator is
// told (behavior.acceptControls) that the user unlocked the controls: then the seven commands below are accepted.
export const READ_ONLY_METHODS = new Set([1001, 1002, 1036, 1042, 1044, 1046, 1061, 2005]);
export const CONTROL_METHODS = new Set([1021, 1022, 1023, 1028, 1029, 1030, 1031]);

function defaultBehavior() {
  return {
    replyDelayMs: 5,
    dropAllReplies: false,
    dropMethods: new Set(),
    silentMethods: new Set(),
    ignoreRegistration: false,
    silentConnect: false, // opens the WebSocket but never answers CONNECT
    registrationError: '',
    denyWildcards: false,
    rejectCredentials: false,
    pong: true,
    serverQos: 1,
    fragment: 'none', // 'none' | 'bytes' | 'coalesce'
    omitStatusKeys: [],
    hostile: false,
    dropAfterConnackMs: -1,
    closeOnRegister: false,
    rateLimit: null, // { requests: 3, windowMs: 1000, cooldownMs: 5000 }
    enforceKeepAlive: true,
    cors: 'none', // for /system/info: 'none' | 'star'
    camera: 'normal', // 'normal' | 'stall' | 'refuse' | 'garbage'
    cameraFps: 10,
    pushOnReplyTopic: false,
    sendSerialTopic: true,
    cameraUrl: null, // overrides the address the printer reports for its camera
    // Commands that change the printer (only when acceptControls is on).
    acceptControls: false,
    controlError: 0, // a non-zero error_code answers every command with it and changes nothing
    controlAck: true, // false: the command is carried out (if controlApplies) but never acknowledged
    controlApplies: true, // false: acknowledged with error_code 0, but nothing changes
    controlAckDelayMs: 5,
    controlApplyDelayMs: 5,
    transitionMs: 15, // between the steps of a pause, resume or stop
  };
}

function removePath(object, dotted) {
  const keys = dotted.split('.');
  let node = object;
  for (let i = 0; i < keys.length - 1; i += 1) {
    node = node?.[keys[i]];
    if (!node || typeof node !== 'object') return;
  }
  delete node[keys[keys.length - 1]];
}

function buildFiles() {
  const pages = FIXTURE.replies['1044'];
  const total = pages['0'].total;
  const listed = [...pages['0'].file_list, ...pages['5'].file_list].map(clone);
  const files = [...listed];
  for (let i = listed.length; i < total; i += 1) {
    const template = clone(listed[i % listed.length]);
    template.filename = `sample-${String(i + 1).padStart(2, '0')}.gcode`;
    template.create_time += i * 3600;
    template.layer = 20 + ((i * 37) % 500);
    template.print_time = 600 + ((i * 911) % 9000);
    template.size = 400_000 + i * 123_457;
    files.push(template);
  }
  return files;
}

export class PrinterSim extends EventEmitter {
  constructor(options = {}) {
    super();
    this.options = {
      host: '127.0.0.1', wsPort: 0, httpPort: 0, camPort: 0, accessCode: 'SIMCODE1', maxClients: 4, ...options,
    };
    this.serial = options.serial ?? FIXTURE.system_info.system_info.sn;
    this.behavior = defaultBehavior();
    this.status = scenarios.idleStatus(FIXTURE);
    this.canvas = clone(FIXTURE.replies['2005']);
    this.files = buildFiles();
    this.history = clone(FIXTURE.replies['1036']);
    this.events = [];
    this.requests = [];
    this.violations = [];
    this.controls = []; // every command received while behavior.acceptControls was on: { at, clientId, id, method, params }
    this.badControls = []; // commands whose shape the real printer would refuse (error 1003)
    this.connections = new Set();
    this.registered = new Map();
    this.pushId = 100;
    this.packetId = 0;
    this.rateLog = [];
    this.coolingUntil = 0;
    this.rateLimitTrips = 0;
    this.camera = { active: 0, total: 0, sockets: new Set() };
    this.httpRequests = [];
    this.wsHandshakes = [];
    this.servers = [];
    this.timers = new Set();
    this.counter = 0;
    // WebSocket data frames received from and sent to clients, and replies due within moments. A test harness
    // compares them with its own counts to know when no network traffic is still on its way.
    this.stats = { framesIn: 0, framesOut: 0 };
    this.shortInflight = 0;
  }

  // ---------------------------------------------------------------- lifecycle
  async start() {
    const { host } = this.options;
    const listen = (server, port) => new Promise((resolve, reject) => {
      server.once('error', reject);
      server.listen(port, host, () => resolve(server.address().port));
    });

    this.wsServer = http.createServer((req, res) => {
      this.#note('ws-http', { url: 'redacted', method: req.method });
      res.writeHead(426, { 'Content-Type': 'text/plain' });
      res.end('Upgrade Required');
    });
    this.wsServer.on('upgrade', (req, socket) => this.#onUpgrade(req, socket));
    this.wsPort = await listen(this.wsServer, this.options.wsPort);

    this.httpServer = http.createServer((req, res) => this.#onHttp(req, res));
    this.httpPort = await listen(this.httpServer, this.options.httpPort);

    this.camServer = net.createServer((socket) => this.#onCamera(socket));
    this.camPort = await listen(this.camServer, this.options.camPort);

    this.servers = [this.wsServer, this.httpServer, this.camServer];
    return { host, wsPort: this.wsPort, httpPort: this.httpPort, camPort: this.camPort };
  }

  async stop() {
    for (const timer of this.timers) {
      clearInterval(timer);
      clearTimeout(timer);
    }
    this.timers.clear();
    for (const conn of [...this.connections]) conn.ws.destroy();
    for (const socket of this.camera.sockets) socket.destroy();
    await Promise.all(this.servers.map((server) => new Promise((resolve) => {
      server.close(() => resolve());
      server.closeAllConnections?.();
    })));
  }

  #timer(fn, ms) {
    const timer = setTimeout(() => {
      this.timers.delete(timer);
      fn();
    }, ms);
    this.timers.add(timer);
    return timer;
  }

  // Like #timer, but a reply that is due within moments is counted while it is on its way. A deliberately slow
  // reply (a test of timeouts) is not: the page is meant to wait for it.
  #quickTimer(fn, ms) {
    if (ms > 25) return this.#timer(fn, ms);
    this.shortInflight += 1;
    return this.#timer(() => {
      this.shortInflight -= 1;
      fn();
    }, ms);
  }

  #note(kind, detail = {}) {
    const event = { at: Date.now(), kind, ...detail };
    this.events.push(event);
    this.emit('event', event);
    return event;
  }

  async until(predicate, timeoutMs = 5000, label = 'condition') {
    const started = Date.now();
    for (;;) {
      if (predicate()) return;
      if (Date.now() - started > timeoutMs) throw new Error(`timed out waiting for ${label}`);
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
  }

  get wsUrl() {
    return `ws://${this.options.host}:${this.wsPort}/`;
  }

  // ---------------------------------------------------------------- state helpers
  setStatus(patch) {
    scenarios.merge(this.status, patch);
  }

  replaceStatus(status) {
    this.status = status;
  }

  // Applies a change to the status the printer reports and pushes it as a delta, like the real printer.
  update(patch, { skipIds = 0 } = {}) {
    this.setStatus(patch);
    this.push(patch, { skipIds });
  }

  push(delta, { skipIds = 0 } = {}) {
    this.pushId += 1 + skipIds;
    const body = JSON.stringify({ id: this.pushId, method: 6000, result: delta });
    this.#deliver(`elegoo/${this.serial}/api_status`, body);
    if (this.behavior.pushOnReplyTopic) {
      for (const [clientId] of this.registered) this.#deliver(`elegoo/${this.serial}/${clientId}/api_response`, body);
    }
  }

  startPushes(intervalMs, makeDelta) {
    const timer = setInterval(() => this.push(makeDelta()), intervalMs);
    this.timers.add(timer);
    return () => {
      clearInterval(timer);
      this.timers.delete(timer);
    };
  }

  // Publishes any message on any topic, as another client of the broker could.
  publishRaw(topic, payload) {
    this.#deliver(topic, payload);
  }

  // Writes raw bytes to every connected client, for malformed-data tests.
  injectRaw(bytes) {
    for (const conn of this.connections) conn.ws.sendBinary(Buffer.from(bytes));
  }

  // Ends every connection abruptly, as a printer that went away would.
  killConnections() {
    for (const conn of [...this.connections]) conn.ws.destroy();
  }

  // ---------------------------------------------------------------- MQTT over WebSocket
  #onUpgrade(req, socket) {
    const result = upgrade(req, socket, { subprotocols: ['mqtt'] });
    if (!result) return;
    this.wsHandshakes.push({
      origin: req.headers.origin ?? null, host: req.headers.host, offered: result.offered, chosen: result.chosen ?? null,
      path: req.url,
    });
    this.#note('ws-open', { origin: req.headers.origin ?? null, offered: result.offered, chosen: result.chosen ?? null });
    const conn = {
      id: ++this.counter, filters: [], clientId: null, connected: false, reader: new PacketReader(), keepAlive: 0,
      lastSeen: Date.now(), pending: [], flushing: false,
    };
    conn.ws = new WsConnection(socket, {
      onMessage: (bytes) => this.#onBytes(conn, bytes),
      onClose: () => this.#onClose(conn),
      stats: this.stats,
    });
    this.connections.add(conn);
    if (this.behavior.enforceKeepAlive) {
      const watch = setInterval(() => {
        if (conn.keepAlive > 0 && Date.now() - conn.lastSeen > conn.keepAlive * 1500) {
          this.#note('keepalive-timeout', { clientId: conn.clientId });
          conn.ws.destroy();
        }
      }, 250);
      this.timers.add(watch);
      conn.watch = watch;
    }
  }

  #onClose(conn) {
    if (!this.connections.delete(conn)) return;
    if (conn.watch) {
      clearInterval(conn.watch);
      this.timers.delete(conn.watch);
    }
    for (const [clientId, entry] of [...this.registered]) if (entry.conn === conn) this.registered.delete(clientId);
    this.#note('ws-close', { clientId: conn.clientId });
  }

  #onBytes(conn, bytes) {
    conn.lastSeen = Date.now();
    let packets;
    try {
      packets = conn.reader.feed(bytes);
    } catch (error) {
      this.#note('malformed', { clientId: conn.clientId });
      conn.ws.destroy();
      return;
    }
    for (const pkt of packets) {
      try {
        this.#onPacket(conn, pkt);
      } catch (error) {
        this.#note('packet-error', { message: String(error.message) });
        conn.ws.destroy();
        return;
      }
      if (conn.ws.closed) return;
    }
  }

  #send(conn, bytes) {
    if (conn.ws.closed) return;
    const { fragment } = this.behavior;
    if (fragment === 'bytes') {
      conn.ws.sendBinaryPieces(bytes, [1, 1, 2, 3, 5]);
    } else if (fragment === 'coalesce') {
      conn.pending.push(bytes);
      if (!conn.flushing) {
        conn.flushing = true;
        setImmediate(() => {
          conn.flushing = false;
          const all = Buffer.concat(conn.pending);
          conn.pending = [];
          conn.ws.sendBinary(all);
        });
      }
    } else {
      conn.ws.sendBinary(bytes);
    }
  }

  #onPacket(conn, pkt) {
    if (!conn.connected && pkt.type !== T.CONNECT) {
      conn.ws.destroy();
      return;
    }
    switch (pkt.type) {
      case T.CONNECT: return this.#onConnect(conn, pkt);
      case T.SUBSCRIBE: return this.#onSubscribe(conn, pkt);
      case T.UNSUBSCRIBE: {
        conn.filters = conn.filters.filter((f) => !pkt.filters.some((u) => u.topic === f.topic));
        this.#note('unsubscribe', { clientId: conn.clientId, filters: pkt.filters.map((f) => f.topic) });
        return this.#send(conn, unsuback(pkt.id));
      }
      case T.PUBLISH: return this.#onPublish(conn, pkt);
      case T.PUBACK: return this.#note('client-puback', { id: pkt.id });
      case T.PINGREQ: this.#note('pingreq'); return this.#send(conn, pingresp());
      case T.DISCONNECT:
        this.#note('disconnect', { clientId: conn.clientId, clean: true });
        conn.cleanDisconnect = true;
        return conn.ws.close();
      default:
        throw new Error(`unexpected packet type ${pkt.type}`);
    }
  }

  #onConnect(conn, pkt) {
    if (pkt.protocol !== 'MQTT' || pkt.level !== 4) {
      this.#send(conn, connack(1));
      return conn.ws.close();
    }
    this.#note('mqtt-connect', {
      clientId: pkt.clientId, keepAlive: pkt.keepAlive, cleanSession: pkt.cleanSession, hasUsername: pkt.username !== null,
    });
    if (this.behavior.silentConnect) return undefined;
    if (this.behavior.rejectCredentials || pkt.username !== 'elegoo' || pkt.password !== this.options.accessCode) {
      this.#note('auth-refused', { clientId: pkt.clientId });
      this.#send(conn, connack(5));
      return conn.ws.close();
    }
    for (const other of this.connections) {
      if (other !== conn && other.clientId === pkt.clientId) {
        this.#note('takeover', { clientId: pkt.clientId });
        other.ws.destroy();
      }
    }
    conn.clientId = pkt.clientId;
    conn.keepAlive = pkt.keepAlive;
    conn.connected = true;
    this.#send(conn, connack(0));
    if (this.behavior.dropAfterConnackMs >= 0) this.#timer(() => conn.ws.destroy(), this.behavior.dropAfterConnackMs);
  }

  #onSubscribe(conn, pkt) {
    const codes = pkt.filters.map(({ topic, qos }) => {
      if (this.behavior.denyWildcards && /[+#]/.test(topic)) return 0x80;
      const granted = Math.min(qos, 1);
      conn.filters.push({ topic, qos: granted });
      return granted;
    });
    this.#note('subscribe', { clientId: conn.clientId, filters: pkt.filters.map((f) => f.topic.replace(this.serial, '<sn>')) });
    this.#send(conn, suback(pkt.id, codes));
  }

  #onPublish(conn, pkt) {
    if (pkt.qos === 1) this.#send(conn, puback(pkt.id));
    const topic = pkt.topic;
    const payload = pkt.payload.toString('utf8');
    this.#deliver(topic, pkt.payload);
    const parts = topic.split('/');
    if (parts[0] !== 'elegoo') return this.#note('publish-other', { topic: 'redacted' });
    if (parts.length === 3 && parts[2] === 'api_register') {
      return parts[1] === this.serial ? this.#onRegister(conn, payload) : this.#note('wrong-serial-register');
    }
    if (parts.length === 4 && parts[3] === 'api_request') {
      return parts[1] === this.serial ? this.#onRequest(conn, parts[2], payload) : this.#note('wrong-serial-request');
    }
    return this.#note('publish-other', { topic: 'redacted' });
  }

  #deliver(topic, payload) {
    const body = Buffer.isBuffer(payload) ? payload : Buffer.from(payload, 'utf8');
    for (const conn of this.connections) {
      if (!conn.connected) continue;
      const filter = conn.filters.find((f) => topicMatches(f.topic, topic));
      if (!filter) continue;
      const qos = Math.min(filter.qos, this.behavior.serverQos);
      this.packetId = (this.packetId % 65534) + 1;
      this.#send(conn, publish(topic, body, { qos, id: this.packetId }));
    }
  }

  #onRegister(conn, payload) {
    let message;
    try {
      message = JSON.parse(payload);
    } catch {
      return this.#note('bad-register');
    }
    this.#note('register', { clientId: message.client_id, requestId: message.request_id });
    if (this.behavior.ignoreRegistration) return undefined;
    if (this.behavior.closeOnRegister) return conn.ws.destroy();
    let error = 'ok';
    if (this.behavior.registrationError) {
      error = this.behavior.registrationError;
    } else if (this.registered.has(message.client_id)) {
      error = 'already registered';
    } else if (this.registered.size >= this.options.maxClients) {
      error = 'too many clients';
    } else {
      this.registered.set(message.client_id, { conn, requestId: message.request_id });
    }
    const reply = JSON.stringify({ client_id: message.client_id, error });
    this.#quickTimer(() => this.#deliver(`elegoo/${this.serial}/${message.request_id}/register_response`, reply), 20);
    return undefined;
  }

  #rateLimited(now) {
    const rule = this.behavior.rateLimit;
    if (!rule) return false;
    if (now < this.coolingUntil) return true;
    this.rateLog = this.rateLog.filter((t) => now - t < rule.windowMs);
    this.rateLog.push(now);
    if (this.rateLog.length >= rule.requests) {
      this.coolingUntil = now + rule.cooldownMs;
      this.rateLimitTrips += 1;
      this.#note('rate-limit');
      return true;
    }
    return false;
  }

  #onRequest(conn, clientId, payload) {
    let message;
    try {
      message = JSON.parse(payload);
    } catch {
      return this.#note('bad-request');
    }
    const replyTopic = `elegoo/${this.serial}/${clientId}/api_response`;
    if (message.type === 'PING') {
      this.#note('app-ping', { clientId });
      if (this.behavior.pong) this.#deliver(replyTopic, JSON.stringify({ type: 'PONG' }));
      return undefined;
    }
    if (!this.registered.has(clientId)) return this.#note('request-unregistered', { clientId });
    const { id, method, params } = message;
    const at = Date.now();
    this.requests.push({ at, clientId, id, method, params });
    this.#note('request', { method, id });
    if (!READ_ONLY_METHODS.has(method)) {
      if (this.behavior.acceptControls && CONTROL_METHODS.has(method)) return this.#onControl(replyTopic, { at, clientId, id, method, params });
      this.violations.push({ at, method, params });
      this.#note('violation', { method });
      this.#deliver(replyTopic, JSON.stringify({ id, method, result: { error_code: 1001 } }));
      return undefined;
    }
    if (this.#rateLimited(at)) return undefined;
    if (this.behavior.dropAllReplies || this.behavior.dropMethods.has(method)) return undefined;
    const delay = typeof this.behavior.replyDelayMs === 'function' ? this.behavior.replyDelayMs(method) : this.behavior.replyDelayMs;
    this.#quickTimer(() => {
      const result = this.#resultFor(method, params);
      if (result === null) return;
      this.#deliver(replyTopic, JSON.stringify({ id, method, result }));
    }, delay);
    return undefined;
  }

  // A command that changes the printer, answered the way the real printer does: a shape or a state it cannot accept
  // gets an error code and changes nothing; otherwise the change is applied after a delay, pushed as a status delta
  // and acknowledged. Fan speeds are taken as the 0 to 255 scale of the audited plugin.
  #onControl(replyTopic, { at, clientId, id, method, params }) {
    this.controls.push({ at, clientId, id, method, params });
    this.#note('control', { method, id });
    if (this.#rateLimited(at)) return undefined;
    const { behavior } = this;
    const code = behavior.controlError || this.#controlError(method, params);
    if (behavior.controlAck) {
      this.#quickTimer(() => this.#deliver(replyTopic, JSON.stringify({ id, method, result: { error_code: code } })), behavior.controlAckDelayMs);
    }
    if (code === 0 && behavior.controlApplies) this.#quickTimer(() => this.#applyControl(method, params), behavior.controlApplyDelayMs);
    return undefined;
  }

  #controlError(method, params) {
    const bad = () => {
      this.badControls.push({ method, params });
      return 1003;
    };
    if (params === null || typeof params !== 'object' || Array.isArray(params)) return bad();
    const keys = Object.keys(params);
    const int = (value, low, high) => Number.isInteger(value) && value >= low && value <= high;
    const machine = this.status.machine_status ?? {};
    const state = machine.status;
    const sub = machine.sub_status;
    const settings = state === 1 || state === 2 ? 0 : 1010;
    switch (method) {
      case 1029: return keys.length === 1 && int(params.power, 0, 1) ? settings : bad();
      case 1030: return keys.length === 1 && ['fan', 'aux_fan', 'box_fan'].includes(keys[0]) && int(params[keys[0]], 0, 255) ? settings : bad();
      case 1028: {
        const limits = { extruder: 300, heater_bed: 110 };
        return keys.length === 1 && Object.hasOwn(limits, keys[0]) && int(params[keys[0]], 0, limits[keys[0]]) ? settings : bad();
      }
      case 1031: return keys.length === 1 && int(params.mode, 0, 3) ? (state === 2 && sub === 2075 ? 0 : 1010) : bad();
      case 1021: return keys.length === 0 ? (state === 2 && sub === 2075 ? 0 : 1010) : bad();
      case 1023: return keys.length === 0 ? (state === 2 && (sub === 2502 || sub === 2505) ? 0 : 1010) : bad();
      case 1022: return keys.length === 0 ? (state === 2 && (sub === 2075 || sub === 2502 || sub === 2505) ? 0 : 1010) : bad();
      default: return 1001;
    }
  }

  #applyControl(method, params) {
    const later = (patch) => this.#quickTimer(() => this.update(patch), this.behavior.transitionMs);
    switch (method) {
      case 1029:
        this.update({ led: { status: params.power } });
        break;
      case 1030: {
        const [key] = Object.keys(params);
        this.update({ fans: { [key]: { speed: params[key] } } });
        break;
      }
      case 1028: {
        const [key] = Object.keys(params);
        this.update({ [key]: { target: params[key] } });
        break;
      }
      case 1031:
        this.update({ gcode_move: { speed_mode: params.mode } });
        break;
      case 1021:
        this.update({ machine_status: { sub_status: 2501 } });
        later({ machine_status: { sub_status: 2502 }, print_status: { state: 'paused' } });
        break;
      case 1023:
        this.update({ machine_status: { sub_status: 2401 } });
        later({ machine_status: { sub_status: 2075 }, print_status: { state: 'printing' } });
        break;
      case 1022:
        this.update({ machine_status: { sub_status: 2503 } });
        later({ machine_status: { sub_status: 2504 }, print_status: { state: 'stopped' } });
        break;
      default:
        break;
    }
  }

  #resultFor(method, params = {}) {
    const hostile = this.behavior.hostile;
    switch (method) {
      case 1001: {
        const reply = clone(FIXTURE.replies['1001']);
        reply.sn = this.serial;
        if (hostile) reply.hostname = scenarios.HOSTILE.hostname;
        return reply;
      }
      case 1002: {
        const reply = clone(this.status);
        reply.error_code = 0;
        if (hostile && reply.print_status?.filename) reply.print_status.filename = scenarios.HOSTILE.filename;
        for (const key of this.behavior.omitStatusKeys) removePath(reply, key);
        return reply;
      }
      case 2005: {
        const reply = clone(this.canvas);
        if (hostile) {
          for (const unit of reply.canvas_info?.canvas_list ?? []) {
            for (const tray of unit.tray_list ?? []) {
              tray.brand = scenarios.HOSTILE.brand;
              tray.filament_color = scenarios.HOSTILE.color;
            }
          }
        }
        return reply;
      }
      case 1061: return clone(FIXTURE.replies['1061']);
      case 1036: {
        const reply = clone(this.history);
        if (hostile) for (const row of reply.history_task_list) row.task_name = scenarios.HOSTILE.filename;
        return reply;
      }
      case 1042: return { error_code: 0, url: this.behavior.cameraUrl ?? `http://${this.options.host}:${this.camPort}/?action=stream` };
      case 1044: {
        const offset = Number.isInteger(params.offset) ? params.offset : 0;
        const limit = Number.isInteger(params.limit) ? params.limit : 20;
        const list = this.files.slice(offset, offset + limit).map(clone);
        if (hostile && list[0]) list[0].filename = scenarios.HOSTILE.filename;
        return { error_code: 0, file_list: list, offset, total: this.files.length };
      }
      case 1046: {
        const entry = this.files.find((file) => file.filename === params.filename);
        if (!entry) return { error_code: 1021 };
        const { type, ...detail } = clone(entry);
        return { error_code: 0, ...detail };
      }
      default: return { error_code: 1001 };
    }
  }

  // ---------------------------------------------------------------- HTTP: /system/info
  #onHttp(req, res) {
    const url = new URL(req.url, 'http://placeholder');
    const origin = req.headers.origin ?? null;
    this.httpRequests.push({
      method: req.method, path: url.pathname, origin, hasTokenQuery: url.searchParams.has('X-Token'),
      hasTokenHeader: 'x-token' in req.headers,
    });
    this.#note('http', { method: req.method, path: url.pathname });
    const cors = this.behavior.cors === 'star' ? {
      'Access-Control-Allow-Origin': '*',
      'Access-Control-Allow-Headers': '*',
      'Access-Control-Allow-Methods': 'GET, PUT, POST, OPTIONS',
    } : {};
    if (req.method === 'OPTIONS') {
      res.writeHead(this.behavior.cors === 'star' ? 204 : 404, cors);
      return res.end();
    }
    if (url.pathname !== '/system/info') {
      res.writeHead(404, { 'Content-Type': 'text/plain', ...cors });
      return res.end('not found');
    }
    if (url.searchParams.get('X-Token') !== this.options.accessCode) {
      res.writeHead(401, { 'Content-Type': 'application/json', ...cors });
      return res.end(JSON.stringify({ error_code: 1000 }));
    }
    const body = clone(FIXTURE.system_info);
    body.system_info.sn = this.serial;
    res.writeHead(200, { 'Content-Type': 'application/json', ...cors });
    return res.end(JSON.stringify(body));
  }

  // ---------------------------------------------------------------- the MJPEG camera
  #onCamera(socket) {
    this.camera.total += 1;
    let head = '';
    let started = false;
    socket.on('error', () => {});
    socket.on('data', (chunk) => {
      if (started) return;
      head += chunk.toString('latin1');
      if (!head.includes('\r\n\r\n')) return;
      started = true;
      this.#note('camera-open', { requestLine: head.split('\r\n')[0].replace(/\?.*$/, '?…') });
      if (this.behavior.camera === 'refuse') return socket.destroy();
      this.camera.active += 1;
      this.camera.sockets.add(socket);
      socket.on('close', () => {
        this.camera.active -= 1;
        this.camera.sockets.delete(socket);
        this.#note('camera-close');
      });
      if (this.behavior.camera === 'garbage') {
        socket.write('HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n<html>not a stream</html>');
        return undefined;
      }
      socket.write([
        'HTTP/1.1 200 OK', 'Cache-Control: no-cache', 'Pragma: no-cache', 'Connection: close',
        'Content-Type: multipart/x-mixed-replace; boundary=frame', '', '',
      ].join('\r\n'));
      if (this.behavior.camera === 'stall') return undefined;
      let frame = 0;
      const timer = setInterval(() => {
        const jpeg = FRAMES[frame % FRAMES.length];
        frame += 1;
        socket.write(Buffer.concat([
          Buffer.from(`--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ${jpeg.length}\r\n\r\n`), jpeg, Buffer.from('\r\n'),
        ]));
      }, Math.max(10, Math.round(1000 / this.behavior.cameraFps)));
      socket.on('close', () => clearInterval(timer));
      this.timers.add(timer);
      return undefined;
    });
  }
}

// `node printer-sim.mjs --host <a private address of this computer> --ws 9001 --cam 8080 --http 0 [--scenario printing|paused|finished] [--controls yes]`
// `--controls yes` makes the simulator accept (and act on) the commands the page sends once its controls are unlocked.
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const args = Object.fromEntries(process.argv.slice(2).reduce((pairs, value, index, all) => {
    if (value.startsWith('--')) pairs.push([value.slice(2), all[index + 1]]);
    return pairs;
  }, []));
  const sim = new PrinterSim({
    host: args.host ?? '127.0.0.1', wsPort: Number(args.ws ?? 0), camPort: Number(args.cam ?? 0), httpPort: Number(args.http ?? 0),
  });
  const starts = { printing: scenarios.printingStatus, paused: scenarios.pausedStatus, finished: scenarios.finishedStatus };
  if (Object.hasOwn(starts, args.scenario ?? '')) sim.replaceStatus(starts[args.scenario](FIXTURE));
  if (args.controls === 'yes') sim.behavior.acceptControls = true;
  const ports = await sim.start();
  console.log(JSON.stringify({ ...ports, accessCode: sim.options.accessCode, serial: sim.serial }));
  process.on('SIGINT', async () => {
    await sim.stop();
    process.exit(0);
  });
}
