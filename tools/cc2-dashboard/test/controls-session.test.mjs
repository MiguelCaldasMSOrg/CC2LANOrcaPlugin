import test from 'node:test';
import assert from 'node:assert/strict';
import { CONTROL_METHODS, FIXTURE, READ_ONLY_METHODS } from './sim/printer-sim.mjs';
import * as scenarios from './sim/scenarios.mjs';
import { ADDRESS, CODE, harness } from './helpers.mjs';
import { CONFIRMATION_MS, IDLE_LOCK_MS } from '../src/session.js';

const noSecrets = (h, snapshot) => {
  const copy = { ...snapshot, cameraUrl: null };
  const text = JSON.stringify({ ...copy, details: [...copy.details.entries()] });
  for (const secret of [CODE, h.sim.serial, ADDRESS]) assert.equal(text.includes(secret), false, `the snapshot must not contain ${secret.slice(0, 3)}...`);
};

// A connected page whose first status has arrived and whose controls are unlocked (unless said otherwise).
async function ready({ behavior = {}, scenario = null, unlock = true } = {}) {
  const h = await harness({ behavior: { acceptControls: true, ...behavior } });
  if (scenario) h.sim.replaceStatus(scenario);
  await h.online();
  await h.until(() => h.session.snapshot().view !== null, { label: 'first status' });
  if (unlock) assert.deepEqual(h.session.unlockControls(), { ok: true });
  return h;
}

const printing = () => scenarios.printingStatus(FIXTURE);
const paused = () => scenarios.pausedStatus(FIXTURE);
const status = (h) => h.session.snapshot().controls.status;
const busy = (h) => h.session.snapshot().controls.busy;

// Prepares a command and confirms it; resolves with what confirmControl answered once the command is on the wire.
async function send(h, name, args, options) {
  const prepared = h.session.prepareControl(name, args);
  assert.equal(prepared.ok, true, prepared.message);
  const result = await h.resolve(h.session.confirmControl(prepared.token, options), { limit: 40_000 });
  return { prepared, result };
}

async function carryOut(h, name, args, options) {
  const { result } = await send(h, name, args, options);
  assert.deepEqual(result, { ok: true });
  await h.until(() => !busy(h), { limit: 200_000, label: 'an outcome' });
  return status(h);
}

const onlyKnownTraffic = (h) => {
  assert.equal(h.sim.violations.length, 0);
  assert.equal(h.sim.badControls.length, 0, 'the printer would have refused the shape of a command');
  assert.ok(h.sim.requests.every((r) => READ_ONLY_METHODS.has(r.method) || CONTROL_METHODS.has(r.method)));
};

test('the controls are locked at every start, and nothing is sent while they are', async (t) => {
  const h = await ready({ unlock: false, behavior: { acceptControls: false } });
  t.after(() => h.stop());
  assert.equal(h.session.controlsUnlocked, false);
  const { controls } = h.session.snapshot();
  assert.equal(controls.unlocked, false);
  assert.equal(controls.busy, false);
  assert.equal(controls.status, null);
  for (const [name, args] of [['light', { on: true }], ['fan', { fan: 'fan', percent: 50 }], ['temperature', { heater: 'extruder', target: 200 }],
    ['speed', { mode: 2 }], ['pause', {}], ['resume', {}], ['stop', {}]]) {
    assert.deepEqual(h.session.prepareControl(name, args), { ok: false, message: 'The controls are locked.' }, name);
  }
  assert.deepEqual(await h.session.confirmControl('anything'), { ok: false, message: 'This confirmation is no longer valid. Open it again.' });
  await h.run(40_000);
  assert.equal(h.sim.controls.length, 0);
  assert.equal(h.sim.violations.length, 0);
  assert.ok(h.sim.requests.every((r) => READ_ONLY_METHODS.has(r.method)));
});

test('the controls can be unlocked only while connected and receiving current data', async (t) => {
  const h = await harness();
  t.after(() => h.stop());
  assert.deepEqual(h.session.unlockControls(), { ok: false, message: 'Connect to the printer first.' });
  await h.online();
  await h.run(10_000);
  h.sim.behavior.dropAllReplies = true;
  h.sim.behavior.pong = false;
  await h.until(() => h.session.health() === 'stale', { label: 'stale' });
  assert.match(h.session.unlockControls().message, /not receiving current data/);
  assert.equal(h.session.controlsUnlocked, false);
});

test('Light on: a confirmation, a fresh read, one command at least 2.5 s later, and the result judged from the printer\'s own status', async (t) => {
  const h = await ready();
  t.after(() => h.stop());
  await h.run(20_000);
  const prepared = h.session.prepareControl('light', { on: true });
  assert.equal(prepared.ok, true);
  assert.equal(prepared.preview.title, 'Turn the chamber light on');
  assert.equal(prepared.preview.request, 'Method 1029, parameters {"power":1}');
  assert.equal(prepared.preview.hardware, 'verified');
  assert.match(prepared.token, /^[0-9a-f]{32}$/);
  await h.run(15_000);
  assert.equal(h.sim.controls.length, 0, 'preparing, and waiting with the box open, sends nothing');

  const result = await h.resolve(h.session.confirmControl(prepared.token), { limit: 40_000 });
  assert.deepEqual(result, { ok: true });
  assert.equal(h.sim.controls.length, 1);
  assert.equal(h.sim.controls[0].method, 1029);
  assert.deepEqual(h.sim.controls[0].params, { power: 1 });
  const at = h.sim.requests.findIndex((r) => r.method === 1029);
  assert.equal(h.sim.requests[at - 1].method, 1002, 'a fresh status read comes right before the command');

  await h.run(3000);
  assert.deepEqual(status(h), {
    kind: 'confirmed', title: 'Turn the chamber light on', at: status(h).at, busy: false,
    text: "Confirmed by the printer's status: the light is on.",
  });
  assert.equal(h.sim.requests.slice(at + 1).filter((r) => r.method === 1002).length, 0, 'the printer\'s own push confirmed it: no extra polling');
  assert.equal(h.sim.status.led.status, 1);
  const gaps = h.wire.slice(1).map((entry, i) => entry.at - h.wire[i].at);
  assert.ok(Math.min(...gaps) >= 2500, `closest messages were ${Math.min(...gaps)} ms apart`);
  assert.equal(h.sim.rateLimitTrips, 0);
  onlyKnownTraffic(h);
  noSecrets(h, h.session.snapshot());
});

test('the page re-reads the printer before sending: a change made at the printer meanwhile cancels the command', async (t) => {
  const h = await ready();
  t.after(() => h.stop());
  await h.run(20_000);
  const prepared = h.session.prepareControl('light', { on: true });
  h.sim.setStatus({ led: { status: 1 } }); // someone pressed the light on the touchscreen; no push reaches the page
  const result = await h.resolve(h.session.confirmControl(prepared.token), { limit: 40_000 });
  assert.equal(result.ok, false);
  assert.match(result.message, /The light is already on\. Nothing was sent\./);
  assert.equal(status(h).kind, 'refused');
  await h.run(20_000);
  assert.equal(h.sim.controls.length, 0);
});

test('a print command is void when the print changed after the box was opened', async (t) => {
  const cases = [
    ['stop', { typed: 'STOP' }, { print_status: { filename: 'other.gcode' } }, /no longer the one this was prepared for/],
    ['pause', undefined, { print_status: { print_duration: 3 } }, /restarted/],
    ['pause', undefined, { machine_status: { sub_status: 2502 } }, /Pause needs a running print/],
    ['resume', undefined, { machine_status: { sub_status: 2075 } }, /Resume needs a paused print/],
    ['stop', { typed: 'STOP' }, { machine_status: { status: 1, sub_status: 0 } }, /Stop needs a running or paused print/],
  ];
  for (const [name, options, change, pattern] of cases) {
    const h = await ready({ scenario: name === 'resume' ? paused() : printing() });
    t.after(() => h.stop());
    await h.run(10_000);
    const prepared = h.session.prepareControl(name, {});
    assert.equal(prepared.ok, true, `${name}: ${prepared.message}`);
    h.sim.setStatus(change);
    const result = await h.resolve(h.session.confirmControl(prepared.token, options), { limit: 40_000 });
    assert.equal(result.ok, false, name);
    assert.match(result.message, pattern, name);
    assert.match(result.message, /Nothing was sent\.$/);
    await h.run(15_000);
    assert.equal(h.sim.controls.length, 0, name);
  }
});

test('the state is checked again at the moment of sending: a change while the command waits for its slot cancels it', async (t) => {
  const h = await ready();
  t.after(() => h.stop());
  await h.run(20_000);
  const box = h.session.prepareControl('light', { on: true });
  const promise = h.session.confirmControl(box.token);
  await h.until(() => status(h)?.kind === 'queued', { label: 'queued', step: 50 });
  h.sim.update({ led: { status: 1 } }); // someone switches the light on at the printer, and the push reaches the page
  const result = await h.resolve(promise, { limit: 20_000 });
  assert.equal(result.ok, false);
  assert.match(result.message, /The light is already on\. Nothing was sent\./);
  assert.equal(status(h).kind, 'refused');
  await h.run(20_000);
  assert.equal(h.sim.controls.length, 0);
});

test('a confirmation works once, and a newer confirmation replaces an older one', async (t) => {
  const h = await ready();
  t.after(() => h.stop());
  await h.run(20_000);
  const first = h.session.prepareControl('light', { on: true });
  const second = h.session.prepareControl('fan', { fan: 'fan', percent: 40 });
  assert.notEqual(first.token, second.token);
  const invalid = { ok: false, message: 'This confirmation is no longer valid. Open it again.' };
  assert.deepEqual(await h.session.confirmControl(first.token), invalid, 'the older box is void');
  for (const token of [null, undefined, 5, {}, '', 'not-a-token', second.token.toUpperCase()]) assert.deepEqual(await h.session.confirmControl(token), invalid, String(token));
  assert.deepEqual(await h.resolve(h.session.confirmControl(second.token), { limit: 40_000 }), { ok: true });
  assert.deepEqual(await h.session.confirmControl(second.token), invalid, 'a token cannot be used twice');
  await h.until(() => !busy(h), { label: 'an outcome' });
  await h.run(20_000);
  assert.equal(h.sim.controls.length, 1);
  assert.deepEqual(h.sim.controls[0].params, { fan: 102 });
});

test('an open confirmation expires after a minute', async (t) => {
  const h = await ready();
  t.after(() => h.stop());
  await h.run(20_000);
  const prepared = h.session.prepareControl('light', { on: true });
  await h.run(CONFIRMATION_MS + 1000, { step: 1000 });
  assert.equal(h.session.controlsUnlocked, true, 'the controls are still unlocked; only the box expired');
  assert.deepEqual(await h.session.confirmControl(prepared.token), { ok: false, message: 'This confirmation has expired. Open it again.' });
  await h.run(10_000);
  assert.equal(h.sim.controls.length, 0);
});

test('Stop needs the word STOP typed, and a wrong word leaves the box open', async (t) => {
  const h = await ready({ scenario: printing() });
  t.after(() => h.stop());
  await h.run(20_000);
  const prepared = h.session.prepareControl('stop', {});
  assert.equal(prepared.preview.typedWord, 'STOP');
  assert.match(prepared.preview.warning, /cannot be resumed/);
  for (const typed of [undefined, '', 'stop now', 'STO', 'no', 'STOPP', null, 5]) {
    assert.deepEqual(await h.session.confirmControl(prepared.token, { typed }), { ok: false, message: 'Type STOP to confirm.' }, String(typed));
  }
  await h.run(10_000);
  assert.equal(h.sim.controls.length, 0);
  const result = await h.resolve(h.session.confirmControl(prepared.token, { typed: ' stop ' }), { limit: 40_000 });
  assert.deepEqual(result, { ok: true });
  assert.equal(h.sim.controls.length, 1);
  assert.deepEqual({ method: h.sim.controls[0].method, params: h.sim.controls[0].params }, { method: 1022, params: {} });
  await h.until(() => !busy(h), { label: 'an outcome' });
  assert.equal(status(h).kind, 'confirmed');
  assert.match(status(h).text, /the state is "Stopping"/);
  onlyKnownTraffic(h);
});

test('every command goes out in the shape the audited plugin sends, and the printer\'s status confirms it', async (t) => {
  const cases = [
    { name: 'light', args: { on: false }, scenario: printing(), wire: { method: 1029, params: { power: 0 } }, text: /the light is off/ },
    { name: 'fan', args: { fan: 'fan', percent: 50 }, scenario: printing(), wire: { method: 1030, params: { fan: 128 } }, text: /the model fan is at 50%\.$/ },
    { name: 'fan', args: { fan: 'aux_fan', percent: 100 }, scenario: printing(), wire: { method: 1030, params: { aux_fan: 255 } }, text: /auxiliary fan is at 100%\.$/ },
    { name: 'fan', args: { fan: 'box_fan', percent: 30 }, scenario: null, wire: { method: 1030, params: { box_fan: 77 } }, text: /case fan is at 30%\.$/ },
    { name: 'temperature', args: { heater: 'extruder', target: 200 }, scenario: null, wire: { method: 1028, params: { extruder: 200 } }, text: /the nozzle target is 200/ },
    { name: 'temperature', args: { heater: 'heater_bed', target: 60 }, scenario: null, wire: { method: 1028, params: { heater_bed: 60 } }, text: /the bed target is 60/ },
    { name: 'temperature', args: { heater: 'extruder', target: 0 }, scenario: printing(), wire: { method: 1028, params: { extruder: 0 } }, text: /the nozzle target is 0/ },
    { name: 'speed', args: { mode: 2 }, scenario: printing(), wire: { method: 1031, params: { mode: 2 } }, text: /the speed mode is Sport/ },
    { name: 'pause', args: {}, scenario: printing(), wire: { method: 1021, params: {} }, text: /the state is "Pausing"/ },
    { name: 'resume', args: {}, scenario: paused(), wire: { method: 1023, params: {} }, text: /the state is "Resuming"/ },
  ];
  for (const { name, args, scenario, wire, text } of cases) {
    const h = await ready({ scenario });
    t.after(() => h.stop());
    await h.run(10_000);
    const outcome = await carryOut(h, name, args);
    assert.equal(outcome.kind, 'confirmed', `${name} ${JSON.stringify(args)}: ${outcome.text}`);
    assert.match(outcome.text, text);
    assert.doesNotMatch(outcome.text, /raw/i, 'no raw fan value in a result line');
    assert.equal(h.sim.controls.length, 1, name);
    assert.deepEqual({ method: h.sim.controls[0].method, params: h.sim.controls[0].params }, wire, name);
    onlyKnownTraffic(h);
  }
});

test('Pause, Resume and Stop follow a real print through its states', async (t) => {
  const h = await ready({ scenario: printing() });
  t.after(() => h.stop());
  await h.run(10_000);
  assert.equal((await carryOut(h, 'pause', {})).kind, 'confirmed');
  await h.run(1000);
  assert.equal(h.session.snapshot().view.stateLabel, 'Paused');
  assert.equal((await carryOut(h, 'resume', {})).kind, 'confirmed');
  await h.run(1000);
  assert.equal(h.session.snapshot().view.stateLabel, 'Printing');
  assert.equal((await carryOut(h, 'stop', {}, { typed: 'STOP' })).kind, 'confirmed');
  await h.run(1000);
  assert.equal(h.session.snapshot().view.stateLabel, 'Stopped');
  assert.deepEqual(h.sim.controls.map((c) => c.method), [1021, 1023, 1022]);
  const gaps = h.wire.slice(1).map((entry, i) => entry.at - h.wire[i].at);
  assert.ok(Math.min(...gaps) >= 2500);
  onlyKnownTraffic(h);
});

test('a command is sent once, whatever the printer does: nothing is retried', async (t) => {
  const cases = [
    ['the printer refuses it', { controlError: 1009 }, 'rejected', /The printer refused the command: the printer is busy \(error 1009\)\./],
    ['the printer says it is in the wrong state', { controlError: 1010 }, 'rejected', /not in a state that accepts this \(error 1010\)/],
    ['it is acknowledged but nothing changes', { controlApplies: false }, 'unconfirmed', /acknowledged the command, but its status has not shown the result \(the light is off\)\. It may take longer: check the printer\./],
    ['it is carried out but never acknowledged', { controlAck: false }, 'confirmed', /Confirmed by the printer's status: the light is on\. The printer did not acknowledge the command, but its status shows the result\./],
    ['it is neither acknowledged nor carried out', { controlAck: false, controlApplies: false }, 'unconfirmed', /did not acknowledge the command, and its status has not shown the result.*check the printer before trying again/],
  ];
  for (const [label, behavior, kind, pattern] of cases) {
    const h = await ready({ behavior });
    t.after(() => h.stop());
    await h.run(10_000);
    const outcome = await carryOut(h, 'light', { on: true });
    assert.equal(outcome.kind, kind, `${label}: ${outcome.text}`);
    assert.match(outcome.text, pattern, label);
    await h.run(90_000, { step: 1000 });
    assert.equal(h.sim.controls.length, 1, `${label}: the command must not be repeated`);
    assert.equal(status(h).kind, kind, `${label}: the verdict stays`);
    noSecrets(h, h.session.snapshot());
  }
});

test('while one command is being handled no other can start, and the next can start once it has an outcome', async (t) => {
  // Nothing acknowledges or applies the first command, so it stays in progress until its time is up.
  const h = await ready({ behavior: { controlAck: false, controlApplies: false } });
  t.after(() => h.stop());
  await h.run(20_000);
  const prepared = h.session.prepareControl('light', { on: true });
  const sent = h.session.confirmControl(prepared.token);
  assert.equal(busy(h), true);
  assert.equal(status(h).kind, 'checking');
  assert.match(status(h).text, /re-reading the printer's status first/);
  const another = { ok: false, message: 'Another command is still being handled.' };
  assert.deepEqual(h.session.prepareControl('fan', { fan: 'fan', percent: 40 }), another);
  assert.deepEqual(await h.session.confirmControl(prepared.token), { ok: false, message: 'This confirmation is no longer valid. Open it again.' });
  assert.deepEqual(await h.resolve(sent, { limit: 40_000 }), { ok: true });
  assert.equal(busy(h), true);
  assert.deepEqual(h.session.prepareControl('fan', { fan: 'fan', percent: 40 }), another);
  assert.deepEqual(h.session.prepareControl('light', { on: false }), another);
  await h.until(() => !busy(h), { limit: 200_000, label: 'an outcome' });
  assert.equal(status(h).kind, 'unconfirmed');
  const next = h.session.prepareControl('fan', { fan: 'fan', percent: 40 });
  assert.equal(next.ok, true);
  assert.deepEqual(await h.resolve(h.session.confirmControl(next.token), { limit: 40_000 }), { ok: true });
  assert.equal(h.sim.controls.length, 2);
});

test('Lock drops an open confirmation and abandons a command that is not on the wire yet', async (t) => {
  // an open box
  const open = await ready();
  t.after(() => open.stop());
  await open.run(20_000);
  const prepared = open.session.prepareControl('light', { on: true });
  open.session.lockControls();
  assert.equal(open.session.controlsUnlocked, false);
  assert.equal(open.session.snapshot().controls.lockNote, 'The controls are locked.');
  assert.deepEqual(await open.session.confirmControl(prepared.token), { ok: false, message: 'This confirmation is no longer valid. Open it again.' });
  assert.deepEqual(open.session.prepareControl('light', { on: true }), { ok: false, message: 'The controls are locked.' });

  // while the status is being re-read, and while waiting for the send slot
  for (const phase of ['checking', 'queued']) {
    const h = await ready();
    t.after(() => h.stop());
    await h.run(20_000);
    const box = h.session.prepareControl('light', { on: true });
    const promise = h.session.confirmControl(box.token);
    if (phase === 'queued') await h.until(() => status(h)?.kind === 'queued', { label: 'queued', step: 50 });
    assert.equal(status(h).kind, phase);
    h.session.lockControls();
    assert.deepEqual(await h.resolve(promise), { ok: false, message: 'The controls were locked. Nothing was sent.' }, phase);
    assert.equal(status(h).kind, 'cancelled');
    await h.run(30_000);
    assert.equal(h.sim.controls.length, 0, `${phase}: nothing may be sent after Lock`);
  }
});

test('a command that was already sent keeps being watched when the controls lock', async (t) => {
  // The printer applies the command a moment after it acknowledges it, so the controls lock while the page is waiting.
  const h = await ready({ behavior: { controlApplyDelayMs: 60 } });
  t.after(() => h.stop());
  await h.run(20_000);
  const prepared = h.session.prepareControl('light', { on: true });
  assert.deepEqual(await h.resolve(h.session.confirmControl(prepared.token), { limit: 40_000 }), { ok: true });
  h.session.lockControls();
  await h.run(3000);
  assert.equal(status(h).kind, 'confirmed');
  assert.equal(h.sim.controls.length, 1);
});

test('the controls lock themselves after ten minutes without use, and use keeps them open', async (t) => {
  const h = await ready();
  t.after(() => h.stop());
  await h.run(IDLE_LOCK_MS - 60_000, { step: 5000 });
  assert.equal(h.session.controlsUnlocked, true);
  const box = h.session.prepareControl('light', { on: true });
  assert.equal(box.ok, true, 'preparing counts as use');
  h.session.cancelControl();
  await h.run(IDLE_LOCK_MS - 60_000, { step: 5000 });
  assert.equal(h.session.controlsUnlocked, true, 'the ten minutes run from the last use');
  assert.ok(h.session.snapshot().controls.lockInMs > 0 && h.session.snapshot().controls.lockInMs <= 60_000);
  await h.run(70_000, { step: 5000 });
  assert.equal(h.session.controlsUnlocked, false);
  assert.match(h.session.snapshot().controls.lockNote, /locked themselves after 10 minutes/);
  assert.deepEqual(h.session.prepareControl('light', { on: true }), { ok: false, message: 'The controls are locked.' });
  assert.equal(h.sim.controls.length, 0);
});

test('a lost connection, Disconnect and page unload all lock the controls', async (t) => {
  const lost = await ready();
  t.after(() => lost.stop());
  await lost.run(10_000);
  lost.sim.killConnections();
  await lost.until(() => lost.session.phase === 'ended', { label: 'ended' });
  assert.equal(lost.session.controlsUnlocked, false);
  assert.match(lost.session.snapshot().controls.lockNote, /connection ended/);
  assert.equal(lost.session.prepareControl('light', { on: true }).ok, false);
  assert.equal(lost.session.unlockControls().ok, false);

  const left = await ready();
  t.after(() => left.stop());
  await left.run(10_000);
  const outcome = await carryOut(left, 'light', { on: true });
  assert.equal(outcome.kind, 'confirmed');
  left.session.disconnect();
  assert.equal(left.session.controlsUnlocked, false);
  assert.equal(left.session.snapshot().controls.status, null, 'Disconnect forgets the last result');
  assert.equal(left.session.snapshot().controls.lockNote, '');

  const gone = await ready();
  t.after(() => gone.stop());
  gone.session.goodbye();
  assert.equal(gone.session.controlsUnlocked, false);
  assert.equal(gone.session.prepareControl('light', { on: true }).ok, false);
});

test('a connection that ends after a command was sent is reported as unconfirmed, not as a success', async (t) => {
  const h = await ready({ behavior: { controlAck: false, controlApplies: false } });
  t.after(() => h.stop());
  await h.run(10_000);
  const { result } = await send(h, 'light', { on: true });
  assert.deepEqual(result, { ok: true });
  h.sim.killConnections();
  await h.until(() => h.session.phase === 'ended', { label: 'ended' });
  assert.equal(status(h).kind, 'interrupted');
  assert.match(status(h).text, /may or may not have been carried out: check the printer/);
  assert.equal(h.sim.controls.length, 1);
});

test('a connection that ends before the command is on the wire sends nothing', async (t) => {
  const h = await ready();
  t.after(() => h.stop());
  await h.run(20_000);
  const box = h.session.prepareControl('light', { on: true });
  const promise = h.session.confirmControl(box.token);
  await h.until(() => status(h)?.kind === 'queued', { label: 'queued', step: 50 });
  h.sim.killConnections();
  const result = await h.resolve(promise);
  assert.equal(result.ok, false);
  assert.match(result.message, /Nothing was sent/);
  assert.equal(h.sim.controls.length, 0);
});

test('Cancel abandons a command before it is sent, and cannot call back one that was', async (t) => {
  const open = await ready();
  t.after(() => open.stop());
  await open.run(20_000);
  const box = open.session.prepareControl('light', { on: true });
  open.session.cancelControl();
  assert.deepEqual(await open.session.confirmControl(box.token), { ok: false, message: 'This confirmation is no longer valid. Open it again.' });

  for (const phase of ['checking', 'queued']) {
    const h = await ready();
    t.after(() => h.stop());
    await h.run(20_000);
    const prepared = h.session.prepareControl('light', { on: true });
    const promise = h.session.confirmControl(prepared.token);
    if (phase === 'queued') await h.until(() => status(h)?.kind === 'queued', { label: 'queued', step: 50 });
    h.session.cancelControl();
    assert.deepEqual(await h.resolve(promise), { ok: false, message: 'Cancelled. Nothing was sent.' }, phase);
    assert.equal(status(h).kind, 'cancelled');
    await h.run(30_000);
    assert.equal(h.sim.controls.length, 0, phase);
  }

  const late = await ready();
  t.after(() => late.stop());
  await late.run(20_000);
  const outcome = await carryOut(late, 'light', { on: true });
  assert.equal(outcome.kind, 'confirmed');
  late.session.cancelControl();
  assert.equal(status(late).kind, 'confirmed');
  assert.equal(late.sim.controls.length, 1);
});

test('a status that cannot be re-read, or data that is not current, means nothing is sent', async (t) => {
  const silent = await ready();
  t.after(() => silent.stop());
  await silent.run(20_000);
  const box = silent.session.prepareControl('light', { on: true });
  silent.sim.behavior.dropMethods = new Set([1002]);
  const result = await silent.resolve(silent.session.confirmControl(box.token), { limit: 60_000 });
  assert.equal(result.ok, false);
  assert.match(result.message, /status could not be re-read \(the printer did not answer in time\)\. Nothing was sent\./);
  await silent.run(20_000);
  assert.equal(silent.sim.controls.length, 0);

  const stale = await ready();
  t.after(() => stale.stop());
  await stale.run(10_000);
  stale.sim.behavior.dropAllReplies = true;
  stale.sim.behavior.pong = false;
  await stale.until(() => stale.session.health() === 'stale', { label: 'stale' });
  assert.deepEqual(stale.session.prepareControl('light', { on: true }), { ok: false, message: 'The page is not receiving current data from the printer.' });
  assert.equal(stale.sim.controls.length, 0);
});

test('a command the printer\'s state does not allow is refused before any box opens', async (t) => {
  const idle = await ready();
  t.after(() => idle.stop());
  await idle.run(10_000);
  for (const name of ['pause', 'resume', 'stop']) assert.match(idle.session.prepareControl(name, {}).message, /needs a (running|paused|running or paused) print/, name);
  assert.match(idle.session.prepareControl('speed', { mode: 3 }).message, /Changing the speed mode needs a running print/);
  assert.match(idle.session.prepareControl('light', { on: false }).message, /already off/);

  const emergency = await ready({ scenario: { ...scenarios.idleStatus(FIXTURE), machine_status: { exception_status: [], progress: 0, status: 14, sub_status: 0, sub_status_reason_code: 0 } } });
  t.after(() => emergency.stop());
  await emergency.run(10_000);
  for (const [name, args] of [['light', { on: true }], ['fan', { fan: 'fan', percent: 10 }], ['temperature', { heater: 'extruder', target: 100 }]]) {
    assert.match(emergency.session.prepareControl(name, args).message, /Emergency stop.*does not accept this now/, name);
  }
  assert.equal(idle.sim.controls.length + emergency.sim.controls.length, 0);
});

test('values the printer could not take are refused before any box opens', async (t) => {
  const h = await ready({ scenario: printing() });
  t.after(() => h.stop());
  await h.run(10_000);
  for (const [name, args, pattern] of [
    ['fan', { fan: 'fan', percent: 101 }, /whole number from 0 to 100/], ['fan', { fan: 'heater_fan', percent: 10 }, /controllable fan/],
    ['fan', { fan: 'fan', percent: 12.5 }, /whole number/], ['temperature', { heater: 'extruder', target: 301 }, /nozzle target must be a whole number from 0 to 300/],
    ['temperature', { heater: 'heater_bed', target: 111 }, /bed target must be a whole number from 0 to 110/], ['temperature', { heater: 'chamber', target: 40 }, /controllable heater/],
    ['speed', { mode: 4 }, /speed mode must be 0, 1, 2 or 3/], ['light', { on: 'yes' }, /light on or off/], ['light', {}, /light on or off/],
    ['home', {}, /does not exist/], ['start', {}, /does not exist/], ['__proto__', {}, /does not exist/], [7, {}, /does not exist/],
  ]) {
    const result = h.session.prepareControl(name, args);
    assert.equal(result.ok, false, `${name} ${JSON.stringify(args)}`);
    assert.match(result.message, pattern, `${name} ${JSON.stringify(args)}`);
  }
  await h.run(10_000);
  assert.equal(h.sim.controls.length, 0);
});

test('a hostile file name from the printer cannot get into a confirmation as anything but plain text', async (t) => {
  const h = await ready({ behavior: { hostile: true }, scenario: printing() });
  t.after(() => h.stop());
  await h.run(10_000);
  const prepared = h.session.prepareControl('pause', {});
  assert.equal(prepared.ok, true, prepared.message);
  const text = prepared.preview.lines.join('\n');
  assert.doesNotMatch(text, /[\u0000-\u0008\u000b-\u001f\u202e\u200b\u2028]/);
  assert.ok(text.length < 600);
  const outcome = await carryOut(h, 'pause', {});
  assert.equal(outcome.kind, 'confirmed');
  noSecrets(h, h.session.snapshot());
});

test('reads still cannot be turned into commands, and commands never go through the read path', async (t) => {
  const h = await ready();
  t.after(() => h.stop());
  for (const name of ['light', 'fan', 'temperature', 'speed', 'pause', 'resume', 'stop']) {
    assert.deepEqual(await h.session.request(name, { on: true, power: 1 }), { ok: false, message: 'Request not allowed.' }, name);
  }
  await h.run(40_000);
  assert.equal(h.sim.controls.length, 0);
});
