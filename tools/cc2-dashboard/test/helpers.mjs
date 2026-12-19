// Shared by the session tests: a clock the test advances by hand, and a harness that connects a Session to the
// simulator through Node's built-in WebSocket client. The session sees only fake time, so its real pacing
// (2.5 s between messages, 10 s pings, 30 s safety reads) runs in a fraction of a second.
import assert from 'node:assert/strict';
import { Session } from '../src/session.js';
import { PrinterSim } from './sim/printer-sim.mjs';

export const ADDRESS = '192.168.1.50';
export const CODE = 'SIMCODE1';
export const realSleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

export class FakeClock {
  #now;
  #seq = 0;
  #timers = new Map();

  constructor(start = 1_800_000_000_000) {
    this.#now = start;
  }

  now = () => this.#now;

  setTimeout = (fn, ms) => this.#add(fn, ms, null);
  setInterval = (fn, ms) => this.#add(fn, ms, ms);
  clearTimeout = (id) => { this.#timers.delete(id); };
  clearInterval = (id) => { this.#timers.delete(id); };

  get pending() {
    return this.#timers.size;
  }

  #add(fn, ms, every) {
    this.#seq += 1;
    this.#timers.set(this.#seq, { fn, at: this.#now + Math.max(ms, 0), every });
    return this.#seq;
  }

  advance(ms) {
    const end = this.#now + ms;
    for (;;) {
      let next = null;
      for (const [id, timer] of this.#timers) {
        if (timer.at <= end && (next === null || timer.at < next.timer.at)) next = { id, timer };
      }
      if (next === null) break;
      this.#now = Math.max(this.#now, next.timer.at);
      if (next.timer.every) next.timer.at += next.timer.every;
      else this.#timers.delete(next.id);
      next.timer.fn();
    }
    this.#now = end;
  }
}

export async function harness({ behavior = {}, simOptions = {}, serial } = {}) {
  const sim = new PrinterSim({ accessCode: CODE, ...simOptions });
  Object.assign(sim.behavior, behavior);
  await sim.start();
  const clock = new FakeClock();
  const sockets = [];
  const changes = [];

  // The fake clock must never run ahead of traffic that is still on its way: otherwise a message would be seen
  // one or more steps later than it was sent, and times measured at the printer would jitter with the load of
  // the machine. Every WebSocket data frame is counted on both sides, and time only advances once they match.
  let pageSent = 0;
  let pageReceived = 0;
  let forgivenIn = 0;
  let forgivenOut = 0;
  const unreadIn = () => pageSent - sim.stats.framesIn - forgivenIn;
  const unreadOut = () => sim.stats.framesOut - pageReceived - forgivenOut;
  const quiet = () => unreadIn() <= 0 && unreadOut() <= 0 && sim.shortInflight <= 0;
  const track = (socket) => {
    const send = socket.send.bind(socket);
    socket.send = (data) => {
      send(data);
      pageSent += 1;
    };
    socket.addEventListener('message', () => { pageReceived += 1; });
    socket.addEventListener('close', () => { forgivenOut += Math.max(0, unreadOut()); });
    return socket;
  };
  // Lets real network traffic finish. Frames that can never arrive (a connection the printer cut) are forgiven
  // after a generous wait, so one lost frame costs one wait and not one per step.
  const settleIo = async (floorMs = 8, capMs = 400) => {
    const started = Date.now();
    await realSleep(floorMs);
    while (!quiet()) {
      if (Date.now() - started > capMs) {
        forgivenIn += Math.max(0, unreadIn());
        forgivenOut += Math.max(0, unreadOut());
        return;
      }
      await realSleep(1);
    }
  };

  const session = new Session({
    openSocket: (url) => {
      assert.equal(url, `ws://${ADDRESS}:9001/`, 'the page must open exactly ws://<ip>:9001/');
      const socket = track(new WebSocket(sim.wsUrl, ['mqtt']));
      sockets.push(socket);
      return socket;
    },
    now: clock.now,
    timers: clock,
    onChange: () => changes.push(clock.now()),
  });
  // What the printer saw from the page, stamped with the page's own (fake) clock.
  const wire = [];
  sim.on('event', (event) => {
    if (['register', 'request', 'app-ping'].includes(event.kind)) wire.push({ at: clock.now(), kind: event.kind, method: event.method });
  });
  const api = {
    sim, clock, session, sockets, changes, wire, track,
    connect: (overrides = {}) => session.connect({ address: ADDRESS, accessCode: CODE, serial: serial ?? sim.serial, ...overrides }),
    // Advances fake time in steps, letting real network I/O finish after each one.
    async run(ms, { step = 250, settle = 8, each } = {}) {
      for (let elapsed = 0; elapsed < ms; elapsed += step) {
        clock.advance(step);
        await settleIo(settle);
        if (each) await each();
      }
    },
    async until(predicate, { limit = 120_000, step = 250, label = 'condition', each } = {}) {
      for (let elapsed = 0; elapsed <= limit; elapsed += step) {
        if (predicate()) return elapsed;
        clock.advance(step);
        await settleIo();
        if (each) await each();
      }
      throw new Error(`timed out (fake time) waiting for ${label}; phase ${session.phase}`);
    },
    async online(options) {
      assert.deepEqual(api.connect(), { ok: true });
      await api.until(() => session.phase === 'online', { label: 'online', ...options });
    },
    // Advances time until a promise (a queued request) has an answer.
    async resolve(promise, options = {}) {
      let done = false;
      let value;
      promise.then((result) => {
        done = true;
        value = result;
      });
      await api.until(() => done, { label: 'an answer', ...options });
      return value;
    },
    async stop() {
      session.goodbye();
      for (const socket of sockets) {
        try { socket.close(); } catch { /* already closed */ }
      }
      await realSleep(20);
      await sim.stop();
    },
  };
  return api;
}
