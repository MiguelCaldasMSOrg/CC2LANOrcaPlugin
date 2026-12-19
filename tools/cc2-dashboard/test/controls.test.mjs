import test from 'node:test';
import assert from 'node:assert/strict';
import { FIXTURE } from './sim/printer-sim.mjs';
import * as scenarios from './sim/scenarios.mjs';
import { HEATERS } from '../src/protocol.js';
import { HARDWARE, HARDWARE_NOTE, STOP_WORD, availability, captureGuard, describe, expectation, guardRefusal, refusal } from '../src/controls.js';
import { StatusStore } from '../src/status.js';

const viewOf = (status) => {
  const store = new StatusStore();
  assert.equal(store.applyFull(JSON.parse(JSON.stringify(status)), 1), true);
  return store.view();
};
const idle = () => viewOf(scenarios.idleStatus(FIXTURE));
const printing = (overrides) => viewOf(scenarios.printingStatus(FIXTURE, overrides));
const paused = () => viewOf(scenarios.pausedStatus(FIXTURE));
const finished = () => viewOf(scenarios.finishedStatus(FIXTURE));
const heating = () => viewOf(scenarios.heatingStatus(FIXTURE));
const inState = (state, sub = 0) => viewOf({ ...scenarios.idleStatus(FIXTURE), machine_status: { exception_status: [], progress: 0, status: state, sub_status: sub, sub_status_reason_code: 0 } });

const LIGHT_ON = { on: true };
const FAN_50 = { fan: 'fan', percent: 50 };
const NOZZLE_200 = { heater: 'extruder', target: 200 };
const SPORT = { mode: 2 };

test('light, fans and heaters are offered while idle or in any print state, and not while the printer is busy with something else', () => {
  for (const view of [idle(), printing(), paused(), finished(), heating()]) {
    assert.equal(refusal('light', LIGHT_ON, { ...view, light: false }), null, view.stateLabel);
    assert.equal(refusal('fan', { fan: 'aux_fan', percent: 33 }, view), null, view.stateLabel);
    assert.equal(refusal('temperature', { heater: 'heater_bed', target: 55 }, view), null, view.stateLabel);
  }
  // loading filament (3), bed leveling (5), self-check (8), homing (10), receiving a file (11), an emergency stop (14), starting up (0), offline (-1)
  for (const state of [0, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, -1]) {
    const view = inState(state);
    for (const [name, args] of [['light', { on: !view.light }], ['fan', FAN_50], ['temperature', NOZZLE_200]]) {
      assert.match(refusal(name, args, view), /does not accept this now/, `${name} in state ${state}`);
    }
  }
});

test('speed, pause, resume and stop need a print in the right sub-state, as in the plugin', () => {
  const cases = [
    [printing(), { speed: null, pause: null, resume: /needs a paused print/, stop: null }],
    [paused(), { speed: /needs a running print/, pause: /needs a running print/, resume: null, stop: null }],
    [heating(), { speed: /needs a running print/, pause: /needs a running print/, resume: /needs a paused print/, stop: /needs a running or paused print/ }],
    [finished(), { speed: /needs a running print/, pause: /needs a running print/, resume: /needs a paused print/, stop: /needs a running or paused print/ }],
    [idle(), { speed: /needs a running print/, pause: /needs a running print/, resume: /needs a paused print/, stop: /needs a running or paused print/ }],
    [viewOf(scenarios.pausedStatus(FIXTURE, { machine_status: { sub_status: 2505 } })), { speed: /needs a running print/, pause: /needs a running print/, resume: null, stop: null }],
  ];
  for (const [view, expected] of cases) {
    for (const [name, outcome] of Object.entries(expected)) {
      const result = refusal(name, name === 'speed' ? { mode: 3 } : {}, view);
      if (outcome === null) assert.equal(result, null, `${name} in ${view.stateLabel}`);
      else assert.match(result, outcome, `${name} in ${view.stateLabel}`);
    }
  }
});

test('a print command is refused when the printer did not report the job\'s file name', () => {
  const view = viewOf(scenarios.printingStatus(FIXTURE, { print_status: { filename: '' } }));
  for (const name of ['pause', 'stop']) assert.match(refusal(name, {}, view), /file name/);
});

test('a command that would change nothing is refused: the page cannot tell a no-op from a result', () => {
  assert.match(refusal('light', { on: false }, idle()), /already off/);
  assert.match(refusal('light', { on: true }, printing()), /already on/);
  assert.match(refusal('fan', { fan: 'fan', percent: 80 }, printing()), /model fan is already at 80%/);
  assert.match(refusal('temperature', { heater: 'extruder', target: 220 }, printing()), /nozzle target is already 220/);
  assert.match(refusal('temperature', { heater: 'heater_bed', target: 0 }, idle()), /bed target is already 0/);
  assert.match(refusal('speed', { mode: 1 }, printing()), /already Balanced/);
});

test('a fan or heater the printer does not report is refused, and so is a missing status', () => {
  const noFans = viewOf(scenarios.printingStatus(FIXTURE, { fans: {} }));
  const noHeaters = (() => {
    const status = scenarios.printingStatus(FIXTURE);
    delete status.extruder;
    delete status.heater_bed;
    return viewOf(status);
  })();
  assert.match(refusal('fan', FAN_50, { ...noFans, fans: [] }), /did not report that fan/);
  assert.match(refusal('temperature', NOZZLE_200, noHeaters), /did not report that heater/);
  assert.match(refusal('fan', { fan: 'box_fan', percent: 10 }, { ...printing(), fans: printing().fans.filter((fan) => fan.key !== 'box_fan') }), /did not report that fan/);
  for (const name of ['light', 'fan', 'temperature', 'speed', 'pause', 'resume', 'stop']) assert.match(refusal(name, {}, null), /not reported its state/);
  assert.match(refusal('home', {}, printing()), /does not exist/);
});

test('availability tells the page what to offer, command by command', () => {
  const states = { idle: availability(idle()), printing: availability(printing()), paused: availability(paused()), none: availability(null) };
  assert.deepEqual(Object.keys(states.idle).sort(), ['fan', 'light', 'pause', 'resume', 'speed', 'stop', 'temperature']);
  const flags = (a) => Object.fromEntries(Object.entries(a).map(([name, value]) => [name, value.ok]));
  assert.deepEqual(flags(states.idle), { light: true, fan: true, temperature: true, speed: false, pause: false, resume: false, stop: false });
  assert.deepEqual(flags(states.printing), { light: true, fan: true, temperature: true, speed: true, pause: true, resume: false, stop: true });
  assert.deepEqual(flags(states.paused), { light: true, fan: true, temperature: true, speed: false, pause: false, resume: true, stop: true });
  assert.deepEqual(flags(states.none), { light: false, fan: false, temperature: false, speed: false, pause: false, resume: false, stop: false });
  assert.equal(states.printing.pause.why, '');
  assert.match(states.idle.pause.why, /needs a running print/);
});

test('a print command is tied to the print it was prepared for', () => {
  const before = printing();
  const guard = captureGuard('stop', before);
  assert.deepEqual(guard, { fileName: 'sample-01.gcode', elapsed: 1720 });
  assert.equal(guardRefusal(guard, before), null);
  assert.equal(guardRefusal(guard, printing({ print_status: { print_duration: 1900 } })), null, 'time moved on');
  assert.equal(guardRefusal(guard, printing({ print_status: { print_duration: 1720 } })), null, 'a paused print keeps its elapsed time');
  assert.match(guardRefusal(guard, printing({ print_status: { filename: 'other.gcode' } })), /no longer the one/);
  assert.match(guardRefusal(guard, printing({ print_status: { print_duration: 12 } })), /restarted/);
  assert.match(guardRefusal(guard, viewOf(scenarios.printingStatus(FIXTURE, { print_status: { print_duration: null } }))), /restarted/);
  assert.equal(guardRefusal({ fileName: 'sample-01.gcode', elapsed: null }, printing({ print_status: { print_duration: 0 } })), null);
  for (const name of ['light', 'fan', 'temperature']) assert.equal(captureGuard(name, before), null, name);
  for (const name of ['speed', 'pause', 'resume', 'stop']) assert.notEqual(captureGuard(name, before), null, name);
  assert.equal(guardRefusal(null, before), null);
  assert.equal(captureGuard('stop', null), null);
});

test('the confirmation says what will happen, shows the exact request and asks for a typed word only for Stop', () => {
  const idleView = idle();
  const live = printing();
  const light = describe('light', LIGHT_ON, idleView);
  assert.equal(light.title, 'Turn the chamber light on');
  assert.deepEqual(light.lines, ['The printer reports the light off.']);
  assert.equal(light.request, 'Method 1029, parameters {"power":1}');
  assert.equal(light.hardware, 'verified');
  assert.match(light.hardwareNote, /^Verified on this printer: the chamber light switched on and off, from this page and from the OrcaSlicer plugin\.$/);
  assert.equal(light.typedWord, '');

  const fan = describe('fan', FAN_50, live);
  assert.equal(fan.title, 'Set the model fan to 50%');
  assert.equal(fan.request, 'Method 1030, model fan 50%');
  assert.deepEqual(fan.lines, ['The printer reports the model fan at 80%.']);
  assert.doesNotMatch(JSON.stringify([fan.title, fan.lines, fan.warning, fan.request]), /raw|255|128/i, 'no raw fan value anywhere in the box');
  assert.equal(fan.hardware, 'verified');
  assert.equal(fan.hardwareNote, HARDWARE_NOTE.fan);
  assert.doesNotMatch(fan.hardwareNote, /raw|255|128/i, 'no raw fan value in the hardware note');

  const heat = describe('temperature', NOZZLE_200, idleView);
  assert.equal(heat.title, 'Heat the nozzle to 200\u00B0C');
  assert.equal(heat.request, 'Method 1028, parameters {"extruder":200}');
  assert.equal(heat.hardware, 'verified');
  assert.equal(heat.hardwareNote, HARDWARE_NOTE.temperature);
  assert.match(heat.warning, /start heating/);
  const off = describe('temperature', { heater: 'heater_bed', target: 0 }, live);
  assert.equal(off.title, 'Turn the bed heater off');
  assert.equal(off.warning, '');

  const speed = describe('speed', SPORT, live);
  assert.equal(speed.title, 'Set the print speed to Sport (130%)');
  assert.equal(speed.request, 'Method 1031, parameters {"mode":2}');
  assert.match(speed.lines.join(' '), /sample-01\.gcode.*37%.*layer 84 of 225.*Balanced/);
  assert.match(speed.warning, /return to Balanced/);

  const pause = describe('pause', {}, live);
  assert.equal(pause.request, 'Method 1021, parameters {}');
  assert.equal(describe('resume', {}, paused()).request, 'Method 1023, parameters {}');
  assert.match(describe('resume', {}, paused()).warning, /move and print again/);
  const stop = describe('stop', {}, live);
  assert.equal(stop.request, 'Method 1022, parameters {}');
  assert.equal(stop.typedWord, STOP_WORD);
  assert.match(stop.warning, /cannot be resumed/);
  for (const name of ['pause', 'resume']) assert.equal(describe(name, {}, live).typedWord, '');

  assert.throws(() => describe('home', {}, live), /not allowed/);
  assert.throws(() => describe('fan', { fan: 'heater_fan', percent: 10 }, live), /controllable fan/);
  for (const [name, args, view] of [['speed', SPORT, live], ['pause', {}, live], ['resume', {}, paused()], ['stop', {}, live]]) {
    const unverified = describe(name, args, view);
    assert.equal(unverified.hardware, 'unverified', name);
    assert.equal(unverified.hardwareNote, "Not verified on a real printer yet. Keep the printer's touchscreen within reach.", name);
  }
});

test('the commands seen to work on the printer are marked verified with what was observed, and the others are not', () => {
  assert.deepEqual({ ...HARDWARE }, { light: 'verified', fan: 'verified', temperature: 'verified', speed: 'unverified', pause: 'unverified', resume: 'unverified', stop: 'unverified' });
  assert.equal(Object.isFrozen(HARDWARE), true);
  assert.equal(Object.isFrozen(HARDWARE_NOTE), true);
  assert.deepEqual(Object.keys(HARDWARE_NOTE), Object.keys(HARDWARE));
  for (const [name, status] of Object.entries(HARDWARE)) {
    const note = HARDWARE_NOTE[name];
    assert.match(note, status === 'verified' ? /^Verified on this printer/ : /^Not verified on a real printer yet\./, name);
    assert.doesNotMatch(note, /\d{4}-\d\d-\d\d|earlier|previously|raw|255|reached/i, `${name}: no date, no history, no raw value, no claim about temperatures reached`);
  }
  assert.match(HARDWARE_NOTE.fan, /50%.*touchscreen agreed/);
  assert.match(HARDWARE_NOTE.temperature, /100\u00B0C.*40\u00B0C.*touchscreen agreed/);
});

test('printer-supplied text in a confirmation is already cleaned', () => {
  const hostile = viewOf(scenarios.printingStatus(FIXTURE, { print_status: { filename: scenarios.HOSTILE.filename } }));
  const text = describe('stop', {}, hostile).lines.join('\n');
  assert.doesNotMatch(text, /[\u0000-\u0008\u000b-\u001f\u202e\u200b\u2028]/);
  assert.ok(text.length < 600);
});

test('what a command must show afterwards is stated per command, and only the printer\'s own status can satisfy it', () => {
  const on = viewOf(scenarios.printingStatus(FIXTURE, { led: { status: 1 } }));
  const off = viewOf(scenarios.printingStatus(FIXTURE, { led: { status: 0 } }));
  assert.equal(expectation('light', { on: true }).met(on), true);
  assert.equal(expectation('light', { on: true }).met(off), false);
  assert.equal(expectation('light', { on: false }).met(off), true);
  assert.equal(expectation('light', { on: true }).reading(off), 'the light is off');

  const fans = (speed) => viewOf(scenarios.printingStatus(FIXTURE, { fans: { fan: { speed } } }));
  const fan = expectation('fan', FAN_50);
  for (const [raw, met] of [[128, true], [127.5, true], [127, true], [125, true], [130, true], [123, false], [133, false], [0, false], [255, false]]) assert.equal(fan.met(fans(raw)), met, `reading ${raw}`);
  assert.equal(fan.reading(fans(204)), 'the model fan is at 80%');
  assert.equal(fan.reading(fans(127)), 'the model fan is at 50%');
  assert.doesNotMatch(fan.waiting + fan.reading(fans(204)), /raw|255/i);
  assert.equal(expectation('fan', { fan: 'box_fan', percent: 50 }).met(fans(128)), false, 'the case fan is a different fan');

  const targets = (extruder, bed) => viewOf(scenarios.printingStatus(FIXTURE, { extruder: { target: extruder }, heater_bed: { target: bed } }));
  assert.equal(expectation('temperature', NOZZLE_200).met(targets(200, 60)), true);
  assert.equal(expectation('temperature', NOZZLE_200).met(targets(200.2, 60)), true);
  assert.equal(expectation('temperature', NOZZLE_200).met(targets(220, 200)), false);
  assert.equal(expectation('temperature', { heater: 'heater_bed', target: 60 }).met(targets(0, 60)), true);
  assert.equal(expectation('temperature', { heater: 'heater_bed', target: 60 }).reading(targets(0, 55)), 'the bed target is 55\u00B0C');

  const mode = (value) => viewOf(scenarios.printingStatus(FIXTURE, { gcode_move: { speed_mode: value } }));
  assert.equal(expectation('speed', SPORT).met(mode(2)), true);
  assert.equal(expectation('speed', SPORT).met(mode(1)), false);
  assert.equal(expectation('speed', SPORT).reading(mode(1)), 'the speed mode is Balanced');

  const sub = (code) => viewOf(scenarios.printingStatus(FIXTURE, { machine_status: { sub_status: code } }));
  for (const [name, accepted, rejected] of [['pause', [2501, 2502], [2075, 2503]], ['resume', [2401, 2402, 2075], [2502, 2501]], ['stop', [2503, 2504], [2075, 2502]]]) {
    for (const code of accepted) assert.equal(expectation(name, {}).met(sub(code)), true, `${name} ${code}`);
    for (const code of rejected) assert.equal(expectation(name, {}).met(sub(code)), false, `${name} ${code}`);
  }
  assert.equal(expectation('stop', {}).met(idle()), true, 'a stopped print may already be back at idle');
  assert.equal(expectation('pause', {}).met(idle()), false);
  assert.equal(expectation('pause', {}).reading(sub(2502)), 'the state is "Paused"');
  assert.throws(() => expectation('home', {}), /not allowed/);
});

test('heater limits are the plugin\'s', () => {
  assert.deepEqual(Object.fromEntries(Object.entries(HEATERS).map(([key, value]) => [key, value.max])), { extruder: 300, heater_bed: 110 });
});
