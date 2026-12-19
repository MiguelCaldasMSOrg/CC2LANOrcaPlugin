import test from 'node:test';
import assert from 'node:assert/strict';
import { READ_ONLY_METHODS } from './sim/printer-sim.mjs';
import * as scenarios from './sim/scenarios.mjs';
import { ADDRESS, CODE, harness, realSleep } from './helpers.mjs';
import { FIXTURE } from './sim/printer-sim.mjs';
import { LOST_AFTER_MS, STALE_AFTER_MS } from '../src/session.js';

const secrets = (h) => [CODE, h.sim.serial, ADDRESS];
// The camera address is shown only as an image source, so it is the one snapshot field allowed to contain the address.
const noSecrets = (h, snapshot) => {
  const copy = { ...snapshot, cameraUrl: null };
  const text = JSON.stringify({ ...copy, details: [...copy.details.entries()] });
  for (const secret of secrets(h)) assert.equal(text.includes(secret), false, `the snapshot must not contain ${secret.slice(0, 3)}...`);
};

test('connect, register, then read: only read requests, at least 2.5 s apart, in order of importance', async (t) => {
  const h = await harness();
  t.after(() => h.stop());
  await h.online();
  assert.equal(h.session.health(), 'live');
  await h.run(40_000);

  const requests = h.sim.requests.map((r) => r.method);
  assert.deepEqual(requests.slice(0, 6), [1002, 2005, 1001, 1061, 1044, 1036]);
  assert.equal(requests.includes(1048), false, 'the storage capacity is not read: its figures disagree with the touchscreen');
  assert.ok(requests.every((method) => READ_ONLY_METHODS.has(method)));
  assert.equal(h.sim.violations.length, 0);
  assert.deepEqual(h.sim.requests[4].params, { storage_media: 'local', offset: 0, limit: 20 });

  const gaps = h.wire.slice(1).map((entry, i) => entry.at - h.wire[i].at);
  assert.ok(h.wire.length > 8);
  assert.ok(Math.min(...gaps) >= 2500, `closest messages were ${Math.min(...gaps)} ms apart`);
  assert.equal(h.sim.rateLimitTrips, 0);

  const snap = h.session.snapshot();
  assert.equal(snap.view.stateLabel, 'Idle');
  assert.deepEqual(snap.attributes, { name: 'Centauri Carbon 2', model: 'Centauri Carbon 2', firmware: '02.02.00.03' });
  assert.equal(snap.capacity, undefined, 'no storage figures are offered to the page');
  assert.equal(snap.files.entries.length, 20);
  assert.equal(snap.files.total, 24);
  assert.equal(snap.history.length, 3);
  assert.equal(snap.view.canvas.units[0].trays.length, 4);
  assert.deepEqual(snap.errors, {});
  noSecrets(h, snap);
});

test('the page uses its own client-id namespace, a clean session and the printer\'s credentials', async (t) => {
  const h = await harness();
  t.after(() => h.stop());
  await h.online();
  const connect = h.sim.events.find((e) => e.kind === 'mqtt-connect');
  assert.match(connect.clientId, /^0dsh[0-9a-f]{6}$/);
  assert.equal(connect.cleanSession, true);
  assert.equal(connect.keepAlive, 30);
  const register = h.sim.events.find((e) => e.kind === 'register');
  assert.equal(register.clientId, connect.clientId);
  assert.equal(register.requestId, `${connect.clientId}_req`);
  const open = h.sim.events.find((e) => e.kind === 'ws-open');
  assert.deepEqual(open.offered, ['mqtt']);
  assert.equal(h.sim.wsHandshakes[0].path, '/');
});

test('a keepalive PING goes out every 10 seconds, and the PONGs keep the session live', async (t) => {
  const h = await harness();
  t.after(() => h.stop());
  await h.online();
  await h.run(60_000);
  const pings = h.wire.filter((e) => e.kind === 'app-ping');
  assert.ok(pings.length >= 4, `pings: ${pings.length}`);
  for (let i = 1; i < pings.length; i += 1) assert.ok(pings[i].at - pings[i - 1].at >= 10_000);
  assert.equal(h.session.health(), 'live');
});

test('the printer\'s own pushes keep the data current without polling, until the safety read is due', async (t) => {
  const h = await harness();
  t.after(() => h.stop());
  await h.online();
  await h.until(() => h.session.snapshot().view !== null, { label: 'first status' });
  const first = h.session.snapshot().statusAt;
  const polls = () => h.sim.requests.filter((r) => r.method === 1002).length;
  assert.equal(polls(), 1);
  let n = 0;
  await h.run(20_000, { each: async () => { if (h.clock.now() % 2000 === 0) h.sim.update({ extruder: { temperature: 30 + (n += 1) } }); } });
  assert.equal(polls(), 1, 'pushes must replace polling');
  const snap = h.session.snapshot();
  assert.ok(snap.statusAt > first);
  assert.equal(snap.view.temps.nozzle.current, 30 + n);
  await h.run(20_000);
  assert.equal(polls(), 2, 'a slow safety read follows');
});

test('a gap in the push ids means a missed push, and the full status is read again', async (t) => {
  const h = await harness();
  t.after(() => h.stop());
  await h.online();
  await h.run(30_000);
  const before = h.sim.requests.filter((r) => r.method === 1002).length;
  h.sim.update({ extruder: { temperature: 40 } });
  await h.run(1000);
  h.sim.update({ extruder: { temperature: 41 } }, { skipIds: 3 });
  await h.run(6000);
  assert.equal(h.sim.requests.filter((r) => r.method === 1002).length, before + 1);
  h.sim.update({ extruder: { temperature: 42 } }, { skipIds: 0 });
  await h.run(1000);
  assert.equal(h.session.snapshot().view.temps.nozzle.current, 42);
});

test('a push that arrives on two topics is applied once', async (t) => {
  const h = await harness({ behavior: { pushOnReplyTopic: true } });
  t.after(() => h.stop());
  await h.online();
  await h.run(20_000);
  const before = h.sim.requests.filter((r) => r.method === 1002).length;
  for (let i = 0; i < 5; i += 1) {
    h.sim.update({ extruder: { temperature: 50 + i } });
    await h.run(500);
  }
  assert.equal(h.sim.requests.filter((r) => r.method === 1002).length, before, 'no gap, so no extra full read');
  assert.equal(h.session.snapshot().view.temps.nozzle.current, 54);
});

test('silence makes the data stale after 25 s and ends the session after 65 s; nothing is retried', async (t) => {
  const h = await harness({ behavior: { pong: true } });
  t.after(() => h.stop());
  await h.online();
  await h.run(30_000);
  assert.equal(h.session.health(), 'live');
  h.sim.behavior.dropAllReplies = true;
  h.sim.behavior.pong = false;
  const silentSince = h.clock.now();
  await h.until(() => h.session.health() === 'stale', { label: 'stale' });
  const staleAfter = h.clock.now() - silentSince;
  assert.ok(staleAfter >= STALE_AFTER_MS - 10_000 && staleAfter <= STALE_AFTER_MS + 3000, `stale after ${staleAfter} ms`);
  const snapshotStale = h.session.snapshot();
  assert.equal(snapshotStale.phase, 'online');
  assert.notEqual(snapshotStale.view, null, 'the last values stay available, to be shown as old');
  await h.until(() => h.session.phase === 'ended', { label: 'ended' });
  const silentFor = h.clock.now() - silentSince;
  assert.ok(silentFor <= LOST_AFTER_MS + 12_000, `ended after ${silentFor} ms`);
  assert.equal(h.session.snapshot().reason.kind, 'silent');
  assert.equal(h.session.health(), 'disconnected');
  assert.equal(h.sockets.length, 1, 'no automatic reconnect');
  assert.ok(h.sim.events.some((e) => e.kind === 'disconnect'), 'the printer was told goodbye');
});

test('three unanswered requests in a row mark the data stale even while the connection is up', async (t) => {
  const h = await harness();
  t.after(() => h.stop());
  await h.online();
  await h.run(20_000);
  h.sim.behavior.dropAllReplies = true;
  await h.until(() => h.session.health() === 'stale', { label: 'stale from timeouts' });
  assert.equal(h.session.phase, 'online');
  assert.ok(Object.keys(h.session.snapshot().errors).length > 0);
  h.sim.behavior.dropAllReplies = false;
  await h.until(() => h.session.health() === 'live', { label: 'recovery' });
});

test('no more than two requests wait for an answer at once, however many are queued', async (t) => {
  const h = await harness();
  t.after(() => h.stop());
  await h.online();
  await h.run(20_000);
  h.sim.behavior.dropAllReplies = true;
  const before = h.sim.requests.length;
  // File-list pages wait up to 30 s for an answer, so nothing times out inside the window.
  for (const offset of [0, 20, 40, 60]) h.session.request('files', { offset });
  await h.run(12_000);
  assert.equal(h.sim.requests.length - before, 2, 'the third request waits until one of the first two is answered or has timed out');
});

test('a printer that opens the WebSocket but never answers CONNECT ends in "failed" after 20 s, without a retry', async (t) => {
  const h = await harness({ behavior: { silentConnect: true } });
  t.after(() => h.stop());
  assert.deepEqual(h.connect(), { ok: true });
  const waited = await h.until(() => h.session.phase === 'failed', { label: 'failed' });
  assert.equal(h.session.snapshot().reason.kind, 'unreachable');
  assert.ok(waited >= 19_500 && waited <= 22_000, `gave up after ${waited} ms`);
  await h.run(10_000);
  assert.equal(h.sockets.length, 1, 'no automatic retry');
  assert.equal(h.sim.events.filter((e) => e.kind === 'mqtt-connect').length, 1);
});

test('a wrong access code ends in "failed", and the code is forgotten', async (t) => {
  const h = await harness();
  t.after(() => h.stop());
  assert.deepEqual(h.connect({ accessCode: 'WRONG-CODE' }), { ok: true });
  await h.until(() => h.session.phase === 'failed', { label: 'failed' });
  const snap = h.session.snapshot();
  assert.equal(snap.reason.kind, 'auth');
  assert.equal(snap.canReconnect, false);
  assert.equal(h.session.holdsAccessCode, false);
  assert.equal(h.session.reconnect().ok, false);
  assert.ok(h.sim.events.some((e) => e.kind === 'auth-refused'));
  noSecrets(h, snap);
});

test('registration problems are reported, bounded to four attempts, and never retried afterwards', async (t) => {
  const crowded = await harness({ behavior: { registrationError: 'too many clients' } });
  t.after(() => crowded.stop());
  assert.deepEqual(crowded.connect(), { ok: true });
  await crowded.until(() => crowded.session.phase === 'failed', { label: 'too many' });
  assert.equal(crowded.session.snapshot().reason.kind, 'too-many');

  const refused = await harness({ behavior: { registrationError: 'something else' } });
  t.after(() => refused.stop());
  refused.connect();
  await refused.until(() => refused.session.phase === 'failed');
  assert.equal(refused.session.snapshot().reason.kind, 'register');

  const silent = await harness({ behavior: { ignoreRegistration: true } });
  t.after(() => silent.stop());
  silent.connect();
  const took = await silent.until(() => silent.session.phase === 'failed', { label: 'timeout' });
  assert.equal(silent.session.snapshot().reason.kind, 'register-timeout');
  assert.equal(silent.sim.events.filter((e) => e.kind === 'register').length, 4);
  assert.ok(took >= 11_500 && took <= 14_000, `gave up after ${took} ms`);
  assert.equal(silent.sockets.length, 1);
});

test('without a serial number the page learns it from the status topic, then narrows its subscription', async (t) => {
  const h = await harness({ serial: '' });
  t.after(() => h.stop());
  assert.deepEqual(h.connect({ serial: '' }), { ok: true });
  await h.until(() => h.session.phase === 'online', { label: 'online', each: async () => h.sim.push({ extruder: { temperature: 25 } }) });
  const subscribes = h.sim.events.filter((e) => e.kind === 'subscribe').map((e) => e.filters);
  assert.deepEqual(subscribes[0], ['elegoo/+/api_status']);
  assert.equal(subscribes[1].length, 3);
  assert.ok(subscribes[1].every((topic) => topic.startsWith('elegoo/<sn>/')));
  assert.ok(h.sim.events.some((e) => e.kind === 'unsubscribe' && e.filters[0] === 'elegoo/+/api_status'));
  await h.run(12_000);
  assert.ok(h.sim.requests.length >= 3);
  noSecrets(h, h.session.snapshot());
});

test('serial discovery fails cleanly when wildcards are refused, when nothing is published, and ignores hostile topics', async (t) => {
  const refused = await harness({ behavior: { denyWildcards: true } });
  t.after(() => refused.stop());
  refused.connect({ serial: '' });
  await refused.until(() => refused.session.phase === 'failed');
  assert.equal(refused.session.snapshot().reason.kind, 'serial');

  const quiet = await harness();
  t.after(() => quiet.stop());
  quiet.connect({ serial: '' });
  const waited = await quiet.until(() => quiet.session.phase === 'failed');
  assert.equal(quiet.session.snapshot().reason.kind, 'serial');
  assert.ok(waited >= 89_500 && waited <= 92_000, `waited ${waited} ms`);

  const hostile = await harness();
  t.after(() => hostile.stop());
  hostile.connect({ serial: '' });
  await hostile.until(() => hostile.sim.events.some((e) => e.kind === 'subscribe'), { label: 'the wildcard subscription' });
  for (const topic of ['elegoo/a b/api_status', 'elegoo/../api_status', 'elegoo/x/y/api_status', 'elegoo//api_status', 'elegoo/\u0000/api_status']) {
    hostile.sim.publishRaw(topic, '{}');
  }
  await hostile.run(2000);
  assert.equal(hostile.session.phase, 'discovering', 'invalid serials are ignored');
  hostile.sim.publishRaw('elegoo/REAL-1/api_status', '{}');
  await hostile.run(2000);
  assert.equal(hostile.session.phase, 'registering', 'a valid one is used (and nobody answers for it)');
});

test('a lost connection ends in "disconnected"; reconnecting is manual and uses a fresh client id', async (t) => {
  const h = await harness();
  t.after(() => h.stop());
  await h.online();
  await h.run(10_000);
  const firstId = h.sim.events.find((e) => e.kind === 'mqtt-connect').clientId;
  h.sim.killConnections();
  await h.until(() => h.session.phase === 'ended', { label: 'ended' });
  assert.equal(h.session.snapshot().reason.kind, 'lost');
  assert.equal(h.session.health(), 'disconnected');
  assert.notEqual(h.session.snapshot().view, null, 'old values remain for display, marked as old');
  await h.run(60_000);
  assert.equal(h.sockets.length, 1, 'nothing reconnects by itself');
  assert.equal(h.session.canReconnect, true);
  assert.deepEqual(h.session.reconnect(), { ok: true });
  assert.equal(h.session.snapshot().view, null, 'a new connection starts without the old values');
  await h.until(() => h.session.phase === 'online', { label: 'online again' });
  assert.equal(h.sockets.length, 2);
  const ids = h.sim.events.filter((e) => e.kind === 'mqtt-connect').map((e) => e.clientId);
  assert.equal(ids.length, 2);
  assert.notEqual(ids[1], firstId);
  await h.run(12_000);
  assert.equal(h.session.snapshot().view.stateLabel, 'Idle');
});

test('a reconnect storm leaves no timers, sockets or sessions behind, and connecting again too soon is refused', async (t) => {
  const h = await harness({ behavior: { dropAfterConnackMs: 0 } });
  t.after(() => h.stop());
  for (let i = 0; i < 15; i += 1) {
    assert.equal(h.session.connect({ address: ADDRESS, accessCode: CODE, serial: h.sim.serial }).ok, true, `attempt ${i}`);
    await h.run(500);
    assert.deepEqual(h.session.connect({ address: ADDRESS, accessCode: CODE, serial: h.sim.serial }).ok, false, 'a second press right away is refused');
    await h.run(3000);
    assert.notEqual(h.session.phase, 'online');
  }
  await h.run(5000);
  assert.equal(h.sockets.length, 15);
  assert.equal(h.sim.connections.size, 0);
  assert.equal(h.clock.pending, 0, 'no timer survives a failed session');
  assert.ok(['ended', 'failed'].includes(h.session.phase));
});

test('connecting twice at once, or too soon, is refused', async (t) => {
  const h = await harness();
  t.after(() => h.stop());
  assert.deepEqual(h.connect(), { ok: true });
  assert.deepEqual(h.connect(), { ok: false, message: 'Already connected.' });
  assert.equal(h.sockets.length, 1);
});

test('Disconnect says goodbye, forgets every secret and keeps none of them in what the page can show', async (t) => {
  const h = await harness();
  t.after(() => h.stop());
  await h.online();
  await h.run(15_000);
  noSecrets(h, h.session.snapshot());
  assert.equal(h.session.holdsAccessCode, true, 'the code is kept while connected, so that a lost connection can be re-opened by hand');
  h.session.disconnect();
  await h.run(500);
  assert.equal(h.session.holdsAccessCode, false, 'Disconnect forgets the access code');
  const kinds = h.sim.events.map((e) => e.kind);
  assert.ok(kinds.includes('disconnect'));
  assert.ok(kinds.indexOf('disconnect') < kinds.lastIndexOf('ws-close'));
  const snap = h.session.snapshot();
  assert.equal(snap.phase, 'ended');
  assert.equal(snap.canReconnect, false);
  assert.equal(h.session.reconnect().ok, false);
  assert.deepEqual([snap.view, snap.files, snap.history, snap.attributes, snap.cameraUrl], [null, null, null, null, null], 'the printer\'s readings are forgotten too');
  noSecrets(h, snap);
  assert.equal(h.clock.pending, 0);
});

test('page unload sends DISCONNECT at once', async (t) => {
  const h = await harness();
  t.after(() => h.stop());
  await h.online();
  h.session.goodbye();
  await realSleep(50);
  assert.ok(h.sim.events.some((e) => e.kind === 'disconnect'));
});

test('requests outside the allow-list are never sent', async (t) => {
  const h = await harness();
  t.after(() => h.stop());
  await h.online();
  for (const name of ['light', 'start', 'pause', 'home', 'move', 'temperature', 'fans', 'speed', 'delete', 'capacity', 'canvasLoad', '__proto__', 'constructor']) {
    assert.deepEqual(await h.session.request(name, { power: 1 }), { ok: false, message: 'Request not allowed.' });
  }
  const invalid = h.session.request('files', { offset: -5 }); // a known request with a parameter that is refused when it is built
  assert.deepEqual(await h.resolve(invalid), { ok: false, message: 'Request not allowed.' });
  await h.run(30_000);
  assert.equal(h.sim.violations.length, 0);
  assert.ok(h.sim.requests.every((r) => READ_ONLY_METHODS.has(r.method) && ![1029, 1021, 1022, 1020].includes(r.method)));
});

test('the printer\'s answers survive hostile text, missing fields and a Canvas that is not there', async (t) => {
  const h = await harness({ behavior: { hostile: true, omitStatusKeys: ['extruder', 'fans', 'print_status.filename'] } });
  t.after(() => h.stop());
  h.sim.replaceStatus(scenarios.printingStatus(FIXTURE));
  h.sim.canvas = scenarios.emptyCanvas(FIXTURE);
  await h.online();
  await h.run(30_000);
  const snap = h.session.snapshot();
  assert.equal(snap.phase, 'online');
  assert.equal(snap.view.temps.nozzle, null);
  assert.equal(snap.view.job.fileName, '');
  assert.deepEqual(snap.view.canvas.units, []);
  assert.doesNotMatch(snap.attributes.name, /[\u202e]/);
  assert.ok(snap.attributes.name.includes('<script>'), 'markup is kept as plain text; the page only ever shows it with textContent');
  assert.doesNotMatch(snap.files.entries[0].name, /[\u0000-\u001f\u202e\u200b\u2028]/);
  assert.ok(snap.files.entries[0].name.length <= 240);
});

test('malformed MQTT data and an oversized packet end the session with a protocol error', async (t) => {
  for (const bytes of [Uint8Array.of(0x36, 0x03, 0, 1, 0x61), Uint8Array.of(0x30, 0xff, 0xff, 0xff, 0xff, 0x01), Uint8Array.of(0x30, 0x80, 0x80, 0x80, 0x04)]) {
    const h = await harness();
    t.after(() => h.stop());
    await h.online();
    h.sim.injectRaw(bytes);
    await h.until(() => h.session.phase === 'ended', { label: 'ended' });
    assert.equal(h.session.snapshot().reason.kind, 'protocol');
    assert.equal(h.sockets.length, 1);
  }
});

test('a duplicate client id elsewhere ends the session with no automatic reply', async (t) => {
  const h = await harness();
  t.after(() => h.stop());
  await h.online();
  const id = h.sim.events.find((e) => e.kind === 'mqtt-connect').clientId;
  const str = (s) => { const b = Buffer.from(s); return Buffer.concat([Buffer.from([b.length >> 8, b.length & 255]), b]); };
  const body = Buffer.concat([str('MQTT'), Buffer.from([4, 0xc2, 0, 30]), str(id), str('elegoo'), str(CODE)]);
  const ws = h.track(new WebSocket(h.sim.wsUrl, ['mqtt']));
  await new Promise((resolve) => { ws.onopen = resolve; });
  ws.send(Buffer.concat([Buffer.from([0x10, body.length]), body]));
  await h.until(() => h.session.phase === 'ended', { label: 'taken over' });
  ws.close();
  assert.ok(h.sim.events.some((e) => e.kind === 'takeover'));
  assert.equal(h.sockets.length, 1);
});

test('packets split into single bytes, or glued together, make no difference', async (t) => {
  for (const fragment of ['bytes', 'coalesce']) {
    const h = await harness({ behavior: { fragment } });
    t.after(() => h.stop());
    await h.online();
    await h.run(30_000);
    assert.equal(h.session.snapshot().view.stateLabel, 'Idle', fragment);
    assert.equal(h.session.snapshot().files.entries.length, 20, fragment);
  }
});

test('the page copes with a printer that publishes at QoS 0 and at QoS 1', async (t) => {
  for (const serverQos of [0, 1]) {
    const h = await harness({ behavior: { serverQos } });
    t.after(() => h.stop());
    await h.online();
    await h.run(20_000);
    assert.equal(h.session.snapshot().view.stateLabel, 'Idle', `QoS ${serverQos}`);
  }
});

test('slow replies are waited for, and a reply to a request that already timed out is ignored', async (t) => {
  const h = await harness({ behavior: { replyDelayMs: 40 } });
  t.after(() => h.stop());
  await h.online();
  await h.run(30_000);
  assert.equal(h.session.snapshot().view.stateLabel, 'Idle');
  assert.deepEqual(h.session.snapshot().errors, {});
});

test('the camera address is accepted only for the configured printer', async (t) => {
  const good = await harness({ behavior: { cameraUrl: `http://${ADDRESS}:8080/?action=stream` } });
  t.after(() => good.stop());
  await good.online();
  assert.deepEqual(await good.resolve(good.session.request('cameraUrl')), { ok: true });
  assert.equal(good.session.snapshot().cameraUrl, `http://${ADDRESS}:8080/?action=stream`);

  const other = await harness({ behavior: { cameraUrl: 'http://203.0.113.9:8080/?action=stream' } });
  t.after(() => other.stop());
  await other.online();
  const answer = await other.resolve(other.session.request('cameraUrl'));
  assert.equal(answer.ok, false);
  assert.equal(other.session.snapshot().cameraUrl, null);
  assert.ok(other.session.snapshot().errors.cameraUrl);
});

test('when a print ends, the history and the file list are read again; a new file is looked up once', async (t) => {
  const h = await harness();
  t.after(() => h.stop());
  h.sim.replaceStatus(scenarios.printingStatus(FIXTURE));
  await h.online();
  await h.run(30_000);
  assert.equal(h.sim.requests.filter((r) => r.method === 1046).length, 1);
  assert.deepEqual(h.sim.requests.find((r) => r.method === 1046).params, { storage_media: 'local', filename: 'sample-01.gcode' });
  const snap = h.session.snapshot();
  assert.equal(snap.details.get('sample-01.gcode').layers, 225);
  const lists = () => h.sim.requests.filter((r) => r.method === 1036 || r.method === 1044).length;
  const before = lists();
  h.sim.update({ machine_status: { status: 1, sub_status: 0 }, print_status: { filename: '' } });
  await h.run(12_000);
  assert.ok(lists() >= before + 2);
});

test('the connect form data are validated again inside the session', async (t) => {
  const h = await harness();
  t.after(() => h.stop());
  for (const address of ['8.8.8.8', 'printer.local', '127.0.0.1', '192.168.1.50:9001', '169.254.1.1']) {
    assert.equal(h.connect({ address }).ok, false, address);
  }
  assert.equal(h.connect({ accessCode: '' }).ok, false);
  assert.equal(h.connect({ accessCode: 'has space' }).ok, false);
  assert.equal(h.connect({ serial: 'a/b' }).ok, false);
  assert.equal(h.sockets.length, 0, 'no socket is opened for input that failed validation');
});
