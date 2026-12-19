// One connection to one printer: the MQTT session, registration, the paced request queue, pushes,
// freshness, and the data the page shows. Nothing here touches the DOM.
import { MqttClient } from './mqtt.js';
import { parseAccessCode, parsePrinterAddress, parseSerial } from './address.js';
import {
  CLIENT_PREFIX, CONTROL_REQUESTS, PING_INTERVAL_MS, PING_PAYLOAD, READ_ONLY_REQUESTS, REGISTER_ATTEMPTS, REGISTER_TIMEOUT_MS,
  SERIAL_DISCOVERY_FILTER, SPACING_MS, WS_PORT, acceptCameraUrl, classify, controlPayload, describeError, localFileName, parseMessage,
  registrationPayload, requestPayload, serialFromStatusTopic, topicsFor,
} from './protocol.js';
import { availability, captureGuard, describe, expectation, guardRefusal, refusal } from './controls.js';
import { StatusStore } from './status.js';
import { randomHex, toInt } from './util.js';

export const STALE_AFTER_MS = 25_000;
export const LOST_AFTER_MS = 65_000;
const TICK_MS = 250;
// The WebSocket opening and the broker's CONNACK together. A first connection over a routed (VPN) path took 0.7 to 2.4s
// to open, and once did not complete in 8s, so the page waits a good while before it calls the printer unreachable.
const WS_CONNECT_MS = 20_000;
// An idle printer publishes status only when a value changes, and its pushes come in bursts up to 45s apart (measured on
// firmware 02.02.00.03), so the serial number may take a while to show up in the passive subscription.
const DISCOVERY_MS = 90_000;
const STATUS_REFRESH_MS = 30_000;
const CANVAS_REFRESH_MS = 60_000;
const TIMEOUT_HOLD_MS = 5000;
const RECONNECT_COOLDOWN_MS = 3000;
const MAX_OUTSTANDING = 2;
const LOG_LIMIT = 60;
const BUSY_PHASES = ['connecting', 'discovering', 'registering', 'online'];

// Controls: how long they stay unlocked without use, how long an open confirmation stays valid, and how long the
// printer's status is watched for a command to show.
export const IDLE_LOCK_MS = 10 * 60_000;
export const CONFIRMATION_MS = 60_000;
const VERIFY_MS = 30_000;
const VERIFY_PRINT_MS = 60_000;
const VERIFY_READ_MS = 5000;
const LOCK_NOTES = Object.freeze({
  user: 'The controls are locked.',
  idle: 'The controls locked themselves after 10 minutes without use.',
  hidden: 'The controls locked because the page was hidden.',
  connection: 'The controls are locked because the connection ended.',
});

// Lower numbers are sent first.
const PRIORITY = Object.freeze({
  status: 1, canvas: 2, attributes: 3, cameraUrl: 3, fileDetail: 4, externalSpool: 5, files: 6, history: 7,
});

const FAILURES = Object.freeze({
  unreachable: "There was no answer from the printer's WebSocket port (9001). Check the address, that LAN Only is on and that the printer is awake.",
  auth: 'The printer refused the access code.',
  serial: 'The serial number could not be learned from the printer within 90 seconds. Enter it (it is shown on the printer, and never stored).',
  'too-many': 'The printer refused registration: too many clients are connected. Close another client and reconnect.',
  register: 'The printer refused registration.',
  'register-timeout': 'The printer did not acknowledge registration.',
  subscribe: 'The printer refused the subscriptions.',
  protocol: 'The printer sent data that is not valid MQTT.',
  closed: 'The connection closed before the printer was ready.',
  lost: 'The connection to the printer was lost.',
  silent: 'The printer stopped answering.',
  overflow: 'The printer stopped acknowledging messages.',
  user: 'Disconnected.',
});

// Only these fields of what the page asks for ever reach a command.
const ARG_KEYS = Object.freeze(['on', 'fan', 'percent', 'heater', 'target', 'mode']);

function pickArgs(args) {
  const chosen = {};
  if (args !== null && typeof args === 'object') {
    for (const key of ARG_KEYS) if (Object.hasOwn(args, key)) chosen[key] = args[key];
  }
  return chosen;
}

export class Session {
  #openSocket;
  #now;
  #timers;
  #getRandomValues;
  #onChange;
  #store = new StatusStore();

  #phase = 'idle'; // idle | connecting | discovering | registering | online | ended | failed
  #reason = null; // { kind, message }
  #client = null;
  #topics = null;
  #clientId = '';
  #address = '';
  #accessCode = '';
  #serial = '';
  #generation = 0;
  #lastConnectAt = -Infinity;

  #queue = [];
  #pending = new Map();
  #requestId = 0;
  #lastSentAt = -Infinity;
  #holdUntil = 0;
  #lastPingAt = 0;
  #lastHeardAt = 0;
  #lastCanvasAt = 0;
  #lastPushId = null;
  #lastHealth = '';
  #needsRefresh = false;
  #consecutiveTimeouts = 0;
  #cameraUrl = null;
  #lastKind = null;
  #lastDetailName = '';
  #tickTimer = null;
  #connectTimer = null;
  #discoveryTimer = null;
  #registrationTimer = null;
  #notifyTimer = null;
  #registrationWaiter = null;
  #serialWaiter = null;
  #log = [];

  // Controls. Locked at every start; `#unlockedUntil` is the moment they lock themselves again.
  #unlockedUntil = 0;
  #lockNote = '';
  #prepared = null; // what the open confirmation box will send: { token, name, args, title, guard, typedWord, expiresAt }
  #control = null; // the one command being handled, from the fresh read until its outcome is known
  #outcome = null; // the last command's result: { kind, title, text, at }
  #freshTag = 0;

  constructor({ openSocket, now = () => Date.now(), timers = globalThis, getRandomValues, onChange = () => {} }) {
    this.#openSocket = openSocket;
    this.#now = now;
    this.#timers = timers;
    this.#getRandomValues = getRandomValues ?? ((bytes) => globalThis.crypto.getRandomValues(bytes));
    this.#onChange = onChange;
  }

  // ------------------------------------------------------------------ public API
  get phase() {
    return this.#phase;
  }

  get canReconnect() {
    return this.#address !== '' && this.#accessCode !== '' && (this.#phase === 'ended' || this.#phase === 'failed');
  }

  // True while the access code is held in memory: from Connect until the user disconnects or the printer refuses it.
  get holdsAccessCode() {
    return this.#accessCode !== '';
  }

  // Validates what the user typed and opens the connection. Returns { ok } or { ok: false, message }.
  connect({ address, accessCode, serial }) {
    if (BUSY_PHASES.includes(this.#phase)) return { ok: false, message: 'Already connected.' };
    if (this.#now() - this.#lastConnectAt < RECONNECT_COOLDOWN_MS) return { ok: false, message: 'Wait a moment before connecting again.' };
    const ip = parsePrinterAddress(address);
    if (!ip.ok) return { ok: false, message: ip.message };
    const code = parseAccessCode(accessCode);
    if (!code.ok) return { ok: false, message: code.message };
    const sn = parseSerial(serial);
    if (!sn.ok) return { ok: false, message: sn.message };
    this.#address = ip.address;
    this.#accessCode = code.accessCode;
    this.#serial = sn.serial;
    this.#open();
    return { ok: true };
  }

  reconnect() {
    if (!this.canReconnect) return { ok: false, message: 'Enter the connection details again.' };
    return this.connect({ address: this.#address, accessCode: this.#accessCode, serial: this.#serial });
  }

  // The user's Disconnect: a clean goodbye, then every secret and every reading of the printer is forgotten.
  disconnect() {
    this.#abandon('ended', 'user');
    this.#store.reset();
    this.#cameraUrl = null;
    this.#outcome = null;
    this.#lockNote = '';
    this.#accessCode = '';
    this.#serial = '';
    this.#address = '';
    this.#topics = null;
    this.#clientId = '';
    this.#changed();
  }

  // For page unload: send DISCONNECT at once; nothing else is awaited.
  goodbye() {
    this.#stopTimers();
    this.#unlockedUntil = 0;
    this.#prepared = null;
    const client = this.#client;
    this.#client = null;
    if (client) {
      client.onclose = () => {};
      client.disconnect();
    }
    if (BUSY_PHASES.includes(this.#phase)) this.#phase = 'ended';
  }

  // Queues a read. Resolves { ok } or { ok: false, message }; never rejects. Duplicates share one answer.
  request(name, args = {}) {
    if (!Object.hasOwn(READ_ONLY_REQUESTS, name)) return Promise.resolve({ ok: false, message: 'Request not allowed.' });
    if (this.#phase !== 'online') return Promise.resolve({ ok: false, message: 'Not connected.' });
    const key = `${name}:${JSON.stringify(args)}`;
    const existing = this.#queue.find((item) => item.key === key) ?? [...this.#pending.values()].find((item) => item.key === key);
    if (existing) return existing.promise;
    let resolve;
    const promise = new Promise((done) => {
      resolve = done;
    });
    this.#queue.push({ key, name, args, resolve, promise, priority: PRIORITY[name] ?? 9 });
    this.#queue.sort((a, b) => a.priority - b.priority);
    return promise;
  }

  // ------------------------------------------------------------------ controls
  // Commands that change the printer. Nothing here sends one unless the user unlocked the controls, asked for the
  // command and confirmed it in a box that says what will happen (prepareControl, then confirmControl). A
  // confirmation sends one command, once, after a fresh status read shows it is still sensible. A command is never
  // repeated or queued behind another one, and its success is judged only from the printer's own status.
  get controlsUnlocked() {
    return this.#phase === 'online' && this.#now() < this.#unlockedUntil;
  }

  unlockControls() {
    if (this.#phase !== 'online') return { ok: false, message: 'Connect to the printer first.' };
    if (this.health() !== 'live') return { ok: false, message: 'The page is not receiving current data from the printer.' };
    this.#unlockedUntil = this.#now() + IDLE_LOCK_MS;
    this.#lockNote = '';
    this.#changed();
    return { ok: true };
  }

  // Locks the controls and drops any open confirmation. A command that is not on the wire yet is abandoned; one that
  // was already sent keeps being watched.
  lockControls(reason = 'user') {
    const wasUnlocked = this.#unlockedUntil > 0;
    this.#unlockedUntil = 0;
    this.#prepared = null;
    const control = this.#control;
    if (control !== null && (control.phase === 'checking' || control.phase === 'queued')) {
      this.#abort(control, 'cancelled', 'The controls were locked. Nothing was sent.');
    }
    if (wasUnlocked) {
      this.#lockNote = LOCK_NOTES[reason] ?? LOCK_NOTES.user;
      this.#changed();
    }
  }

  // Step one: checks a command against the printer's current state and returns what the confirmation box shows.
  prepareControl(name, args = {}) {
    if (!this.controlsUnlocked) return this.#refused('The controls are locked.');
    if (this.#control !== null) return this.#refused('Another command is still being handled.');
    if (this.health() !== 'live') return this.#refused('The page is not receiving current data from the printer.');
    if (typeof name !== 'string' || !Object.hasOwn(CONTROL_REQUESTS, name)) return this.#refused('That command does not exist.');
    const chosen = pickArgs(args);
    try {
      CONTROL_REQUESTS[name].params(chosen);
    } catch (error) {
      return this.#refused(`That value cannot be sent: ${error.message}.`);
    }
    const view = this.#store.view();
    const why = refusal(name, chosen, view);
    if (why !== null) return this.#refused(why);
    const preview = describe(name, chosen, view);
    const now = this.#now();
    const token = randomHex(32, this.#getRandomValues);
    this.#prepared = {
      token, name, args: chosen, title: preview.title, guard: captureGuard(name, view), typedWord: preview.typedWord, expiresAt: now + CONFIRMATION_MS,
    };
    this.#unlockedUntil = now + IDLE_LOCK_MS;
    return { ok: true, token, preview };
  }

  // Closes the confirmation box without sending. A command that is still being checked or is waiting for its send
  // slot is abandoned too; one that was already sent cannot be called back.
  cancelControl() {
    this.#prepared = null;
    const control = this.#control;
    if (control !== null && (control.phase === 'checking' || control.phase === 'queued')) this.#abort(control, 'cancelled', 'Cancelled. Nothing was sent.');
  }

  // Step two: the user pressed Send. Resolves { ok: true } once the command is on the wire, or { ok: false, message }
  // when it was refused or abandoned, in which case nothing was sent. What happens next shows in snapshot().controls.status.
  async confirmControl(token, { typed = '' } = {}) {
    const prepared = this.#prepared;
    if (prepared === null || typeof token !== 'string' || token !== prepared.token) {
      return this.#refused('This confirmation is no longer valid. Open it again.');
    }
    if (this.#now() > prepared.expiresAt) {
      this.#prepared = null;
      return this.#refused('This confirmation has expired. Open it again.');
    }
    if (!this.controlsUnlocked) {
      this.#prepared = null;
      return this.#refused('The controls are locked. Nothing was sent.');
    }
    if (prepared.typedWord !== '' && String(typed).trim().toUpperCase() !== prepared.typedWord) {
      return { ok: false, message: `Type ${prepared.typedWord} to confirm.` };
    }
    if (this.#control !== null) return this.#refused('Another command is still being handled.');
    this.#prepared = null; // one confirmation sends at most one command
    this.#outcome = null;
    this.#unlockedUntil = this.#now() + IDLE_LOCK_MS;
    const generation = this.#generation;
    const control = {
      name: prepared.name, args: prepared.args, title: prepared.title, guard: prepared.guard,
      phase: 'checking', text: '', cancelText: '', acked: null, expect: null, deadline: 0, nextRead: 0, sent: null,
    };
    this.#control = control;
    this.#progress(control, 'checking', `${control.title}: re-reading the printer's status first\u2026`);
    const read = await this.request('status', { fresh: (this.#freshTag += 1) });
    if (this.#control !== control || generation !== this.#generation) {
      return { ok: false, message: control.cancelText || 'The connection changed. Nothing was sent.' };
    }
    if (!read.ok) return this.#unsent(control, `The printer's status could not be re-read (${String(read.message).replace(/\.$/, '').toLowerCase()}). Nothing was sent.`);
    const why = this.#sendRefusal(control);
    if (why !== null) return this.#unsent(control, `${why} Nothing was sent.`);
    const sent = new Promise((resolve) => {
      control.sent = resolve;
    });
    this.#queue.push({ control, key: `control:${control.name}`, name: control.name, args: control.args, priority: 0, resolve: control.sent, promise: sent });
    this.#queue.sort((a, b) => a.priority - b.priority);
    this.#progress(control, 'queued', `${control.title}: waiting for the next send slot\u2026`);
    return sent;
  }

  // Everything that allowed a command must still hold: asked right after the fresh read, and again at the moment of sending.
  #sendRefusal(control) {
    if (!this.controlsUnlocked) return 'The controls are locked.';
    if (this.health() !== 'live') return 'The page is not receiving current data from the printer.';
    const view = this.#store.view();
    return refusal(control.name, control.args, view) ?? guardRefusal(control.guard, view);
  }

  #sendControl(item, now) {
    const control = item.control;
    const why = this.#sendRefusal(control);
    if (why !== null) {
      this.#abort(control, 'refused', `${why} Nothing was sent.`);
      return;
    }
    const id = this.#nextId();
    let payload;
    try {
      payload = controlPayload(control.name, control.args, id);
    } catch {
      this.#abort(control, 'refused', 'The command was not valid. Nothing was sent.');
      return;
    }
    const spec = CONTROL_REQUESTS[control.name];
    this.#pending.set(id, { ...item, method: spec.method, id, deadline: now + spec.timeoutMs });
    this.#lastSentAt = now;
    try {
      this.#client.publish(this.#topics.request, payload, 1).catch(() => {});
    } catch (error) {
      this.#pending.delete(id);
      this.#abort(control, 'refused', 'The connection failed before the command was sent. Nothing was sent.');
      throw error;
    }
    this.#note(`Sent: ${control.title}.`);
    this.#progress(control, 'sent', `${control.title}: sent. Waiting for the printer to acknowledge it\u2026`);
    control.sent({ ok: true });
  }

  #onControlReply(control, code) {
    if (this.#control !== control) return;
    if (code !== null && code !== 0) {
      this.#finishControl(control, 'rejected', `The printer refused the command: ${describeError(code)}.`);
      return;
    }
    control.acked = code === 0;
    this.#watch(control);
  }

  // After a command was sent: watch the printer's status (its own pushes, and a few paced reads) until it shows the result.
  #watch(control) {
    const now = this.#now();
    control.expect = expectation(control.name, control.args);
    control.deadline = now + (control.name === 'pause' || control.name === 'resume' || control.name === 'stop' ? VERIFY_PRINT_MS : VERIFY_MS);
    control.nextRead = now + VERIFY_READ_MS;
    const waiting = control.expect.waiting;
    this.#progress(
      control, 'waiting',
      control.acked
        ? `${control.title}: the printer acknowledged it. Waiting for its status to show ${waiting}\u2026`
        : `${control.title}: no acknowledgment from the printer. Watching its status for ${waiting}\u2026`,
    );
    this.#verify();
  }

  #verify() {
    const control = this.#control;
    if (control === null || control.phase !== 'waiting') return;
    const view = this.#store.view();
    if (view === null || !control.expect.met(view)) return;
    const tail = control.acked ? '' : ' The printer did not acknowledge the command, but its status shows the result.';
    this.#finishControl(control, 'confirmed', `Confirmed by the printer's status: ${control.expect.reading(view)}.${tail}`);
  }

  #verifyOnTime(now, queued) {
    const control = this.#control;
    if (control === null || control.phase !== 'waiting') return;
    if (now >= control.deadline) {
      const view = this.#store.view();
      const reading = view === null ? 'there is no status' : control.expect.reading(view);
      this.#finishControl(
        control, 'unconfirmed',
        control.acked
          ? `The printer acknowledged the command, but its status has not shown the result (${reading}). It may take longer: check the printer.`
          : `The printer did not acknowledge the command, and its status has not shown the result (${reading}). It may or may not have been carried out: check the printer before trying again.`,
      );
    } else if (now >= control.nextRead && !queued('status')) {
      control.nextRead = now + VERIFY_READ_MS;
      this.request('status');
    }
  }

  #progress(control, phase, text) {
    control.phase = phase;
    control.text = text;
    this.#changed();
  }

  #finishControl(control, kind, text) {
    if (this.#control !== control) return;
    control.phase = kind;
    this.#control = null;
    this.#outcome = { kind, title: control.title, text, at: this.#now() };
    this.#note(`${control.title}: ${kind}.`);
    this.#changed();
  }

  // Ends a command that was not sent: out of the queue, its confirmation answered, its outcome recorded.
  #abort(control, kind, text) {
    control.cancelText = text;
    const index = this.#queue.findIndex((item) => item.control === control);
    if (index >= 0) this.#queue.splice(index, 1);
    if (control.sent !== null) control.sent({ ok: false, message: text });
    this.#finishControl(control, kind, text);
  }

  #unsent(control, text) {
    this.#abort(control, 'refused', text);
    return { ok: false, message: text };
  }

  #refused(text) {
    this.#outcome = { kind: 'refused', title: '', text, at: this.#now() };
    this.#changed();
    return { ok: false, message: text };
  }

  #controlsSnapshot(view) {
    const now = this.#now();
    const unlocked = this.controlsUnlocked;
    const control = this.#control;
    let status = null;
    if (control !== null) status = { kind: control.phase, title: control.title, text: control.text, busy: true };
    else if (this.#outcome !== null) status = { ...this.#outcome, busy: false };
    return {
      unlocked,
      lockNote: unlocked ? '' : this.#lockNote,
      lockInMs: unlocked ? Math.max(0, this.#unlockedUntil - now) : 0,
      busy: control !== null,
      available: availability(view),
      status,
    };
  }

  snapshot() {
    const now = this.#now();
    const view = this.#store.view();
    return {
      phase: this.#phase,
      reason: this.#reason,
      health: this.health(now),
      now,
      lastHeardAt: this.#lastHeardAt,
      statusAt: this.#store.statusAt,
      view,
      controls: this.#controlsSnapshot(view),
      attributes: this.#store.attributesView(),
      externalSpool: this.#store.externalSpool,
      files: this.#store.files,
      details: this.#store.details,
      history: this.#store.history,
      errors: { ...this.#store.errors },
      cameraUrl: this.#cameraUrl,
      canReconnect: this.canReconnect,
      log: this.#log.slice(),
    };
  }

  // live | stale | connecting | disconnected
  health(now = this.#now()) {
    if (this.#phase === 'ended' || this.#phase === 'failed') return 'disconnected';
    if (this.#phase !== 'online') return 'connecting';
    return now - this.#lastHeardAt > STALE_AFTER_MS || this.#consecutiveTimeouts >= 3 ? 'stale' : 'live';
  }

  // ------------------------------------------------------------------ connecting
  #open() {
    this.#stopTimers();
    this.#generation += 1;
    const generation = this.#generation;
    this.#lastConnectAt = this.#now();
    this.#store.reset();
    this.#queue = [];
    this.#pending.clear();
    this.#cameraUrl = null;
    this.#reason = null;
    this.#lastPushId = null;
    this.#lastHealth = '';
    this.#needsRefresh = false;
    this.#consecutiveTimeouts = 0;
    this.#lastKind = null;
    this.#lastDetailName = '';
    this.#holdUntil = 0;
    this.#lastSentAt = -Infinity;
    this.#log = [];
    this.#unlockedUntil = 0;
    this.#lockNote = '';
    this.#prepared = null;
    this.#control = null;
    this.#outcome = null;
    this.#topics = null;
    this.#phase = 'connecting';
    this.#clientId = `${CLIENT_PREFIX}${randomHex(6, this.#getRandomValues)}`;
    this.#note('Opening the connection.');
    this.#changed();

    let socket;
    try {
      socket = this.#openSocket(`ws://${this.#address}:${WS_PORT}/`);
    } catch {
      this.#end('failed', 'unreachable');
      return;
    }
    const client = new MqttClient({ socket, now: this.#now });
    this.#client = client;
    client.onclose = (error) => {
      if (generation === this.#generation) this.#onClosed(error);
    };
    client.onmessage = (message) => {
      if (generation === this.#generation) this.#onMessage(message);
    };
    this.#connectTimer = this.#timers.setTimeout(() => {
      if (generation === this.#generation && this.#phase === 'connecting') this.#abandon('failed', 'unreachable');
    }, WS_CONNECT_MS);
    client
      .start({ clientId: this.#clientId, username: 'elegoo', password: this.#accessCode, keepAlive: 30 })
      .then(() => {
        if (generation === this.#generation) this.#afterConnect(generation);
      })
      .catch(() => {
        // the client's onclose reports why
      });
  }

  async #afterConnect(generation) {
    this.#timers.clearTimeout(this.#connectTimer);
    this.#connectTimer = null;
    this.#note('Connected to the broker.');
    try {
      if (this.#serial === '') await this.#discoverSerial(generation);
      if (generation !== this.#generation) return;
      await this.#register(generation);
    } catch (error) {
      if (generation === this.#generation && BUSY_PHASES.includes(this.#phase)) this.#abandon('failed', error?.failure ?? 'closed');
    }
  }

  async #discoverSerial(generation) {
    this.#phase = 'discovering';
    this.#note('Looking for the serial number.');
    this.#changed();
    const codes = await this.#client.subscribe([{ topic: SERIAL_DISCOVERY_FILTER, qos: 0 }]);
    if (generation !== this.#generation) return;
    if (codes[0] === 0x80) throw Object.assign(new Error('wildcard refused'), { failure: 'serial' });
    await new Promise((resolve, reject) => {
      this.#discoveryTimer = this.#timers.setTimeout(() => {
        this.#discoveryTimer = null;
        this.#serialWaiter = null;
        reject(Object.assign(new Error('no serial'), { failure: 'serial' }));
      }, DISCOVERY_MS);
      this.#serialWaiter = (serial) => {
        this.#timers.clearTimeout(this.#discoveryTimer);
        this.#discoveryTimer = null;
        this.#serialWaiter = null;
        this.#serial = serial;
        resolve();
      };
    });
    if (generation !== this.#generation) return;
    await this.#client.unsubscribe([SERIAL_DISCOVERY_FILTER]);
  }

  async #register(generation) {
    this.#phase = 'registering';
    this.#topics = topicsFor(this.#serial, this.#clientId);
    this.#changed();
    const codes = await this.#client.subscribe([
      { topic: this.#topics.reply, qos: 1 }, { topic: this.#topics.registerReply, qos: 1 }, { topic: this.#topics.status, qos: 1 },
    ]);
    if (generation !== this.#generation) return;
    if (codes.length !== 3 || codes.includes(0x80)) throw Object.assign(new Error('subscribe refused'), { failure: 'subscribe' });
    for (let attempt = 1; attempt <= REGISTER_ATTEMPTS; attempt += 1) {
      this.#note(`Registering (attempt ${attempt}).`);
      const answer = new Promise((resolve) => {
        this.#registrationTimer = this.#timers.setTimeout(() => {
          this.#registrationTimer = null;
          this.#registrationWaiter = null;
          resolve(null);
        }, REGISTER_TIMEOUT_MS);
        this.#registrationWaiter = (error) => {
          this.#timers.clearTimeout(this.#registrationTimer);
          this.#registrationTimer = null;
          this.#registrationWaiter = null;
          resolve(error);
        };
      });
      this.#client.publish(this.#topics.register, registrationPayload(this.#clientId), 1).catch(() => {});
      this.#lastSentAt = this.#now();
      const error = await answer;
      if (generation !== this.#generation) return;
      if (error === 'ok' || error === 'already registered') {
        this.#goOnline();
        return;
      }
      if (error !== null) {
        throw Object.assign(new Error('registration refused'), { failure: error.includes('too many clients') ? 'too-many' : 'register' });
      }
    }
    throw Object.assign(new Error('registration timed out'), { failure: 'register-timeout' });
  }

  #goOnline() {
    const now = this.#now();
    this.#phase = 'online';
    this.#lastHeardAt = now;
    this.#lastPingAt = now;
    this.#lastCanvasAt = now;
    this.#note('Registered. Reading the printer.');
    for (const name of ['status', 'attributes', 'canvas', 'files', 'history', 'externalSpool']) {
      this.request(name, name === 'files' ? { offset: 0 } : {});
    }
    this.#tickTimer = this.#timers.setInterval(() => this.#tick(), TICK_MS);
    this.#changed();
  }

  // ------------------------------------------------------------------ the paced loop
  #tick() {
    if (this.#phase !== 'online') return;
    const now = this.#now();
    this.#client.tick();
    if (this.#phase !== 'online') return;
    let changed = this.#expire(now);
    if (now - this.#lastHeardAt > LOST_AFTER_MS) {
      this.#abandon('ended', 'silent');
      return;
    }
    if (this.#unlockedUntil > 0 && now >= this.#unlockedUntil) this.lockControls('idle');
    this.#schedule(now);
    if (now >= Math.max(this.#lastSentAt + SPACING_MS, this.#holdUntil)) this.#sendDue(now);
    const health = this.health(now);
    if (health !== this.#lastHealth) {
      this.#lastHealth = health;
      changed = true;
    }
    if (changed) this.#changed();
  }

  #expire(now) {
    let changed = false;
    for (const [id, entry] of [...this.#pending]) {
      if (now < entry.deadline) continue;
      this.#pending.delete(id);
      this.#consecutiveTimeouts += 1;
      this.#holdUntil = now + TIMEOUT_HOLD_MS;
      if (entry.control) {
        this.#note(`No acknowledgment of the ${entry.name} command.`);
        if (this.#control === entry.control) {
          entry.control.acked = false;
          this.#watch(entry.control);
        }
        changed = true;
        continue;
      }
      this.#store.setError(entry.name, 'the printer did not answer in time');
      this.#note(`No answer to a ${entry.name} request.`);
      entry.resolve({ ok: false, message: 'The printer did not answer in time.' });
      changed = true;
    }
    return changed;
  }

  #schedule(now) {
    const queued = (name) => this.#queue.some((item) => item.name === name) || [...this.#pending.values()].some((item) => item.name === name);
    if ((this.#needsRefresh || now - this.#store.fullAt >= STATUS_REFRESH_MS) && !queued('status')) {
      this.#needsRefresh = false;
      this.request('status');
    }
    if (now - this.#lastCanvasAt >= CANVAS_REFRESH_MS && !queued('canvas')) {
      this.#lastCanvasAt = now;
      this.request('canvas');
    }
    this.#verifyOnTime(now, queued);
  }

  // Sends the keepalive message if it is due, otherwise the next queued request.
  #sendDue(now) {
    try {
      if (now - this.#lastPingAt >= PING_INTERVAL_MS) {
        this.#lastPingAt = now;
        this.#lastSentAt = now;
        this.#client.publish(this.#topics.request, PING_PAYLOAD, 1).catch(() => {});
        return;
      }
      if (this.#pending.size >= MAX_OUTSTANDING) return;
      const item = this.#queue.shift();
      if (!item) return;
      if (item.control) {
        this.#sendControl(item, now);
        return;
      }
      const id = this.#nextId();
      let payload;
      try {
        payload = requestPayload(item.name, item.args, id);
      } catch {
        item.resolve({ ok: false, message: 'Request not allowed.' });
        return;
      }
      const spec = READ_ONLY_REQUESTS[item.name];
      this.#pending.set(id, { ...item, method: spec.method, id, deadline: now + spec.timeoutMs });
      this.#lastSentAt = now;
      this.#client.publish(this.#topics.request, payload, 1).catch(() => {});
    } catch (error) {
      this.#abandon('ended', error?.kind === 'overflow' ? 'overflow' : 'lost');
    }
  }

  #nextId() {
    if (this.#requestId === 0) {
      const bytes = new Uint8Array(4);
      this.#getRandomValues(bytes);
      this.#requestId = (new DataView(bytes.buffer).getUint32(0) % 900_000_000) + 1;
    }
    this.#requestId += 1;
    return this.#requestId;
  }

  // ------------------------------------------------------------------ incoming messages
  #onMessage({ topic, payload, retain }) {
    if (retain) return;
    if (this.#phase === 'discovering' && this.#serialWaiter) {
      const serial = serialFromStatusTopic(topic);
      if (serial) this.#serialWaiter(serial);
      return;
    }
    if (!this.#topics) return;
    const message = classify(topic, parseMessage(payload), { topics: this.#topics, clientId: this.#clientId });
    if (message.kind === 'ignored') return;
    this.#lastHeardAt = this.#now();
    if (message.kind === 'registration') this.#registrationWaiter?.(message.error);
    else if (message.kind === 'reply') this.#onReply(message);
    else if (message.kind === 'push') this.#onPush(message);
    this.#changed();
  }

  #onReply({ id, method, result }) {
    const entry = this.#pending.get(id);
    if (!entry || entry.method !== method) return;
    this.#pending.delete(id);
    this.#consecutiveTimeouts = 0;
    const code = toInt(result.error_code, 0, 1_000_000);
    if (entry.control) {
      this.#onControlReply(entry.control, code);
      return;
    }
    let message = null;
    if (code === null) message = 'the printer sent a reply without a result code';
    else if (code !== 0) message = describeError(code);
    else if (!this.#apply(entry, result, this.#now())) message = 'the printer sent an unexpected reply';
    this.#store.setError(entry.name, message);
    if (message) this.#note(`The ${entry.name} request failed.`);
    entry.resolve(message ? { ok: false, message } : { ok: true });
    if (!message && entry.name === 'status') this.#afterStatus();
  }

  #apply(entry, result, now) {
    switch (entry.name) {
      case 'status': return this.#store.applyFull(result, now);
      case 'attributes': return this.#store.applyAttributes(result);
      case 'canvas':
        this.#lastCanvasAt = now;
        return this.#store.applyCanvas(result);
      case 'externalSpool': return this.#store.applyExternalSpool(result);
      case 'files': return this.#store.applyFiles(entry.args.offset, result);
      case 'fileDetail': return this.#store.applyFileDetail(entry.args.filename, result);
      case 'history': return this.#store.applyHistory(result);
      case 'cameraUrl':
        this.#cameraUrl = acceptCameraUrl(result.url, this.#address);
        return this.#cameraUrl !== null;
      default: return false;
    }
  }

  #onPush({ method, id, result }) {
    if (method === 6008) {
      this.#store.applyAttributes(result);
      return;
    }
    if (!this.#store.hasStatus()) return;
    if (this.#lastPushId !== null) {
      if (id === this.#lastPushId) return; // the same push arriving on two topics
      if (id !== this.#lastPushId + 1 && id !== 0) this.#needsRefresh = true;
    }
    this.#lastPushId = id;
    if (this.#store.applyDelta(result, this.#now())) this.#afterStatus();
  }

  // Follow-up reads that a change of state calls for.
  #afterStatus() {
    this.#verify();
    const view = this.#store.view();
    if (!view) return;
    const wasBusy = ['printing', 'paused', 'finished', 'stopped'].includes(this.#lastKind);
    if (wasBusy && view.kind === 'idle') {
      this.request('history');
      this.request('files', { offset: 0 });
    }
    this.#lastKind = view.kind;
    const name = view.job.requestName;
    if (view.job.active && name && name !== this.#lastDetailName && localFileName(name) !== null) {
      this.#lastDetailName = name;
      this.request('fileDetail', { filename: name });
    }
  }

  // ------------------------------------------------------------------ ending
  // The socket closed by itself (or the broker refused us).
  #onClosed(error) {
    if (this.#phase === 'ended' || this.#phase === 'failed') return;
    this.#client = null;
    const online = this.#phase === 'online';
    if (error?.kind === 'refused') {
      this.#accessCode = '';
      this.#end('failed', 'auth');
    } else if (error?.kind === 'protocol') {
      this.#end(online ? 'ended' : 'failed', 'protocol');
    } else {
      this.#end(online ? 'ended' : 'failed', online ? 'lost' : 'closed');
    }
  }

  // We decided to stop: say goodbye on the wire, then record why.
  #abandon(phase, kind) {
    const client = this.#client;
    this.#client = null;
    if (client) {
      client.onclose = () => {};
      client.disconnect();
    }
    this.#end(phase, kind);
  }

  #end(phase, kind) {
    this.#stopTimers();
    this.#phase = phase;
    this.#reason = { kind, message: FAILURES[kind] ?? FAILURES.closed };
    this.#note(this.#reason.message);
    const control = this.#control;
    if (control !== null) {
      if (control.phase === 'checking' || control.phase === 'queued') {
        this.#abort(control, 'cancelled', 'The connection ended. Nothing was sent.');
      } else {
        this.#finishControl(
          control, 'interrupted',
          "The connection ended before the printer's status could confirm the command. It may or may not have been carried out: check the printer.",
        );
      }
    }
    if (this.#unlockedUntil > 0) this.#lockNote = LOCK_NOTES.connection;
    this.#unlockedUntil = 0;
    this.#prepared = null;
    for (const entry of [...this.#queue, ...this.#pending.values()]) entry.resolve({ ok: false, message: 'Disconnected.' });
    this.#queue = [];
    this.#pending.clear();
    this.#changed();
  }

  #stopTimers() {
    for (const timer of [this.#tickTimer, this.#connectTimer, this.#discoveryTimer, this.#registrationTimer]) {
      if (timer !== null) {
        this.#timers.clearTimeout(timer);
        this.#timers.clearInterval(timer);
      }
    }
    this.#tickTimer = null;
    this.#connectTimer = null;
    this.#discoveryTimer = null;
    this.#registrationTimer = null;
    this.#serialWaiter = null;
    this.#registrationWaiter = null;
  }

  // ------------------------------------------------------------------ notification and log
  #changed() {
    if (this.#notifyTimer !== null) return;
    this.#notifyTimer = this.#timers.setTimeout(() => {
      this.#notifyTimer = null;
      this.#onChange();
    }, 0);
  }

  #note(text) {
    let clean = String(text);
    for (const secret of [this.#accessCode, this.#serial, this.#address]) {
      if (secret.length >= 3) clean = clean.split(secret).join('\u2022\u2022\u2022');
    }
    this.#log.push({ at: this.#now(), text: clean });
    if (this.#log.length > LOG_LIMIT) this.#log.shift();
  }
}
