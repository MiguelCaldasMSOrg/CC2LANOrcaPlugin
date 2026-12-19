import test from 'node:test';
import assert from 'node:assert/strict';
import { StatusStore, describeFault, describeState, stateKind, summarizeFiles } from '../src/status.js';
import { FIXTURE } from './sim/printer-sim.mjs';
import * as scenarios from './sim/scenarios.mjs';

const clone = (value) => JSON.parse(JSON.stringify(value));
const store = (status) => {
  const s = new StatusStore();
  assert.equal(s.applyFull(status, 1000), true);
  return s;
};
const idle = () => scenarios.idleStatus(FIXTURE);

test('fan speeds become whole percentages (the 0 to 255 reading times 100 over 255, rounded), and no raw value is kept', () => {
  const withSpeeds = (speeds) => {
    const status = idle();
    for (const [key, speed] of Object.entries(speeds)) status.fans[key] = { speed };
    return store(status).view();
  };
  // 127 and 128 are both half speed, 255 is full speed and 0 is off: the cases the real printer showed
  const view = withSpeeds({ fan: 127, aux_fan: 128, box_fan: 255, heater_fan: 0, controller_fan: 127.0 });
  assert.deepEqual(view.fans.map((f) => f.percent), [50, 50, 100]);
  assert.deepEqual(view.internalFans.map((f) => f.percent), [0, 50]);
  for (const fan of [...view.fans, ...view.internalFans]) assert.deepEqual(Object.keys(fan).sort(), ['key', 'label', 'percent'], 'only the percentage is kept');
  for (const [speed, percent] of [[0, 0], [1, 0], [2, 1], [64, 25], [127, 50], [127.5, 50], [128, 50], [191, 75], [204, 80], [254, 100], [255, 100], [300, 100]]) {
    assert.equal(withSpeeds({ fan: speed }).fans[0].percent, percent, `speed ${speed}`);
  }
  // a fan without a usable speed keeps its unknown state
  const unknown = withSpeeds({ fan: 'fast', aux_fan: null, box_fan: -3 });
  assert.deepEqual(unknown.fans.map((f) => f.percent), [null, null, null]);
});

test('the real idle status of a printer on firmware 02.02.00.03 becomes the expected view', () => {
  const s = store(idle());
  const view = s.view();
  assert.deepEqual([view.stateLabel, view.kind, view.stateCode, view.subCode], ['Idle', 'idle', 1, 0]);
  assert.deepEqual(view.job, { active: false, fileName: '', requestName: '', progress: null, layer: null, totalLayers: null, elapsed: null, remaining: null });
  assert.deepEqual(view.temps.nozzle, { current: 25, target: 0 });
  assert.deepEqual(view.temps.bed, { current: 21, target: 0 });
  assert.deepEqual(view.temps.chamber, { current: 21, target: null });
  assert.deepEqual(view.fans.map((f) => [f.label, f.percent]), [['Model fan', 0], ['Auxiliary fan', 0], ['Case fan', 0]]);
  assert.deepEqual(view.internalFans.map((f) => f.label), ['Heat-break fan', 'Mainboard fan']);
  assert.equal(view.light, false);
  assert.deepEqual(view.speed, { mode: 1, label: 'Balanced', factor: 100, moveSpeedMmS: 25 });
  assert.deepEqual(view.position, { x: 5, y: 5, z: -0.171788 });
  assert.equal(view.homed, '');
  assert.deepEqual([view.usb, view.camera, view.canvasPresent, view.filamentDetected], [false, true, true, false]);
  assert.deepEqual(view.faults, []);
  assert.equal(view.canvas, null); // the Canvas comes from its own request
});

test('the real Canvas reply: four empty trays that keep their metadata, and a tray without any', () => {
  const s = store(idle());
  assert.equal(s.applyCanvas(FIXTURE.replies['2005']), true);
  const canvas = s.view().canvas;
  assert.equal(canvas.units.length, 1);
  assert.equal(canvas.units[0].connected, true);
  assert.deepEqual(canvas.units[0].trays.map((t) => t.state), ['Empty', 'Empty', 'Empty', 'Empty']);
  assert.deepEqual(canvas.units[0].trays.map((t) => t.needsSetup), [false, false, false, true]);
  assert.deepEqual(canvas.units[0].trays[0], {
    id: 0, state: 'Empty', loaded: false, material: 'PLA', name: 'PLA', brand: 'ELEGOO', color: '#FFFFFF', minTemp: 190, maxTemp: 230, needsSetup: false,
  });
  assert.equal(canvas.activeTray, -1);
  assert.equal(canvas.autoRefill, false);
  const loaded = store(idle());
  loaded.applyCanvas(scenarios.loadedCanvas(FIXTURE));
  assert.deepEqual(loaded.view().canvas.units[0].trays.map((t) => t.state), ['Loaded', 'Pre-loaded', 'Pre-loaded', 'Empty']);
  assert.equal(loaded.view().canvas.activeTray, 0);
  const none = store(idle());
  none.applyCanvas(scenarios.emptyCanvas(FIXTURE));
  assert.deepEqual(none.view().canvas.units, []);
});

test('printing, paused, finished, heating and faulted states', () => {
  const printing = store(scenarios.printingStatus(FIXTURE)).view();
  assert.deepEqual([printing.stateLabel, printing.kind], ['Printing', 'printing']);
  assert.deepEqual(printing.job, {
    active: true, fileName: 'sample-01.gcode', requestName: 'sample-01.gcode', progress: 37, layer: 84, totalLayers: 225, elapsed: 1720, remaining: 2950,
  });
  assert.deepEqual(printing.fans.map((f) => f.percent), [80, 50, 0]);
  assert.equal(printing.light, true);
  assert.equal(printing.homed, 'xyz');
  assert.equal(printing.speed.moveSpeedMmS, 100);
  assert.deepEqual(printing.temps.nozzle, { current: 219.6, target: 220 });

  const paused = store(scenarios.pausedStatus(FIXTURE)).view();
  assert.deepEqual([paused.stateLabel, paused.kind], ['Paused', 'paused']);
  const finished = store(scenarios.finishedStatus(FIXTURE)).view();
  assert.deepEqual([finished.stateLabel, finished.kind, finished.job.progress], ['Finished', 'finished', 100]);
  const heating = store(scenarios.heatingStatus(FIXTURE)).view();
  assert.deepEqual([heating.stateLabel, heating.kind], ['Heating the nozzle', 'printing']);
  const faulted = store(scenarios.errorStatus(FIXTURE)).view();
  assert.deepEqual(faulted.faults, [{ code: 1211, label: 'Canvas: filament ran out' }]);
});

test('state and fault names, with unknown codes shown honestly', () => {
  assert.equal(describeState(1, 0), 'Idle');
  assert.equal(describeState(2, 2075), 'Printing');
  assert.equal(describeState(2, 99999), 'Printing');
  assert.equal(describeState(3, 1150), 'Loading filament: Canvas load: starting');
  assert.equal(describeState(14, 0), 'Emergency stop');
  assert.equal(describeState(77, 0), 'Unknown state (77)');
  assert.equal(describeState(-1, 0), 'Offline');
  assert.equal(stateKind(1, 0), 'idle');
  assert.equal(stateKind(10, 2801), 'busy');
  assert.equal(stateKind(14, 0), 'error');
  assert.equal(stateKind(2, 2503), 'stopped');
  assert.equal(stateKind(0, 0), 'offline');
  assert.equal(describeFault(109), 'Filament ran out (external spool)');
  assert.equal(describeFault(704), 'Printer fault 704');
  assert.equal(describeFault(424242), 'Printer fault 424242');
  assert.equal(describeFault('__proto__'), 'Printer fault __proto__');
});

test('faults come from both places the printer reports them, once each', () => {
  const status = scenarios.printingStatus(FIXTURE);
  status.machine_status.exception_status = [109, 1211, 'x', -5, 1.5, 1211];
  status.exception = { exception_code: { 1211: { time: 5 }, 1301: { time: 6 }, '0': {}, '__proto__': {}, 'a1': {}, '1234567': {} } };
  assert.deepEqual(store(status).view().faults.map((f) => f.code), [109, 1211, 1301]);
});

test('pushed deltas merge into the last full status, and a delta without a baseline is ignored', () => {
  const s = new StatusStore();
  assert.equal(s.applyDelta({ extruder: { temperature: 99 } }, 1), false);
  assert.equal(s.view(), null);
  s.applyFull(scenarios.printingStatus(FIXTURE), 1000);
  assert.equal(s.applyDelta({ extruder: { temperature: 221.5 }, machine_status: { progress: 38 }, print_status: { current_layer: 85 } }, 2000), true);
  const view = s.view();
  assert.deepEqual(view.temps.nozzle, { current: 221.5, target: 220 });
  assert.equal(view.job.progress, 38);
  assert.equal(view.job.layer, 85);
  assert.equal(view.job.totalLayers, 225); // kept from the full status
  assert.equal(s.statusAt, 2000);
  assert.equal(s.fullAt, 1000);
  s.applyDelta({ machine_status: { exception_status: [1211] }, exception: { exception_code: { 1211: { time: 1 } } } }, 3000);
  assert.deepEqual(s.view().faults.map((f) => f.code), [1211]);
  s.applyDelta({ machine_status: { exception_status: [] }, exception: { exception_code: {} } }, 4000);
  assert.deepEqual(s.view().faults, []);
});

test('Canvas changes arrive as deltas too', () => {
  const s = store(idle());
  s.applyCanvas(FIXTURE.replies['2005']);
  const changed = clone(FIXTURE.replies['2005'].canvas_info.canvas_list);
  changed[0].tray_list[1].status = 2;
  s.applyDelta({ canvas_info: { active_tray_id: 1, canvas_list: changed } }, 2000);
  const canvas = s.view().canvas;
  assert.equal(canvas.activeTray, 1);
  assert.equal(canvas.units[0].trays[1].state, 'Loaded');
  assert.equal(canvas.autoRefill, false); // kept from the 2005 reply
});

test('a reply without a machine state is not a status', () => {
  const s = new StatusStore();
  for (const bad of [{}, { machine_status: {} }, { machine_status: { status: 'idle' } }, { machine_status: { status: 1.5 } }, { machine_status: { status: 1000 } }, { machine_status: [] }]) {
    assert.equal(s.applyFull(bad, 1), false, JSON.stringify(bad));
  }
  assert.equal(s.hasStatus(), false);
});

test('missing, invalid and enormous fields give dashes, never old values or exceptions', () => {
  const status = idle();
  for (const key of ['extruder', 'heater_bed', 'fans', 'gcode_move', 'led', 'external_device', 'tool_head', 'ztemperature_sensor', 'print_status']) delete status[key];
  const view = store(status).view();
  assert.deepEqual([view.temps.nozzle, view.temps.bed, view.temps.chamber], [null, null, null]);
  assert.deepEqual([view.fans, view.light, view.speed.label, view.usb, view.homed, view.filamentDetected], [[], null, null, null, null, null]);
  assert.deepEqual(view.position, { x: null, y: null, z: null });

  const odd = scenarios.printingStatus(FIXTURE);
  odd.extruder.temperature = 1e308;
  odd.heater_bed.temperature = '60';
  odd.machine_status.progress = 1000;
  odd.print_status.current_layer = 1e30;
  odd.print_status.total_layer = -4;
  odd.print_status.print_duration = 'long';
  odd.print_status.remaining_time_sec = null;
  odd.fans.fan.speed = 'fast';
  odd.fans.aux_fan.speed = 1e9;
  odd.gcode_move.speed_mode = 9;
  odd.gcode_move.x = Number.MAX_VALUE;
  const v = store(odd).view();
  assert.equal(v.temps.nozzle.current, null);
  assert.equal(v.temps.bed.current, null);
  assert.deepEqual([v.job.progress, v.job.layer, v.job.totalLayers, v.job.elapsed, v.job.remaining], [null, null, null, null, null]);
  assert.deepEqual(v.fans.map((f) => f.percent), [null, null, 0]);
  assert.equal(v.speed.label, null);
  assert.equal(v.position.x, null);
});

test('hostile strings are cleaned; hostile colours are not used', () => {
  const status = scenarios.printingStatus(FIXTURE);
  status.print_status.filename = scenarios.HOSTILE.filename;
  const s = store(status);
  const view = s.view();
  assert.doesNotMatch(view.job.fileName, /[\u0000-\u001f\u007f\u202e\u200b\u2028]/);
  assert.ok(view.job.fileName.length <= 240);
  assert.equal(view.job.requestName, ''); // cleaning changed the name, so it is never sent back to the printer

  const canvas = clone(FIXTURE.replies['2005']);
  canvas.canvas_info.canvas_list[0].tray_list[0].filament_color = scenarios.HOSTILE.color;
  canvas.canvas_info.canvas_list[0].tray_list[0].brand = scenarios.HOSTILE.brand;
  s.applyCanvas(canvas);
  const tray = s.view().canvas.units[0].trays[0];
  assert.equal(tray.color, null);
  assert.equal(tray.needsSetup, true);
  assert.equal(tray.brand, scenarios.HOSTILE.brand); // kept as text; it is only ever shown with textContent
});

test('the attributes never keep the serial number or the address', () => {
  const s = new StatusStore();
  s.applyAttributes(FIXTURE.replies['1001']);
  s.applyAttributes({ software_version: { ota_version: '02.02.00.04' }, sn: 'SECRET', ip: '10.1.2.3' });
  assert.deepEqual(s.attributesView(), { name: 'Centauri Carbon 2', model: 'Centauri Carbon 2', firmware: '02.02.00.04' });
  assert.equal(JSON.stringify(s.attributes).includes('SECRET'), false);
  assert.equal('sn' in s.attributes, false);
  assert.equal('ip' in s.attributes, false);
  assert.equal(JSON.stringify(s.attributes).includes('192.168'), false);
});

test('external spool, files and history from the real replies', () => {
  const s = new StatusStore();
  assert.equal('capacity' in s, false, 'the storage capacity is not kept');
  assert.equal('applyCapacity' in s, false);

  assert.equal(s.applyExternalSpool(FIXTURE.replies['1061']), true);
  assert.deepEqual(s.externalSpool, { brand: '', name: '', material: '', color: null, minTemp: 0, maxTemp: 0 });

  assert.equal(s.applyFiles(0, FIXTURE.replies['1044']['0']), true);
  assert.deepEqual([s.files.entries.length, s.files.total, s.files.nextOffset, s.files.more], [5, 24, 5, true]);
  assert.equal(s.files.entries[0].name, 'sample-04.gcode');
  assert.deepEqual(s.files.entries[0].tools.map((t) => [t.tool, t.color]), [[0, '#000000'], [1, '#FFFFFF']]);
  assert.equal(s.applyFiles(5, FIXTURE.replies['1044']['5']), true);
  assert.deepEqual([s.files.entries.length, s.files.nextOffset], [10, 10]);
  assert.equal(s.applyFiles(5, FIXTURE.replies['1044']['5']), true); // the same page again adds nothing
  assert.equal(s.files.entries.length, 10);
  assert.equal(s.applyFiles(0, { file_list: 'nope' }), false);
  s.applyFiles(0, { file_list: [{ filename: 'x'.repeat(300) }, { filename: 5 }, null, { filename: 'dir', type: 'folder' }, { filename: 'ok.gcode', size: -4, layer: 1.5 }], total: 1 });
  assert.deepEqual(s.files.entries.map((e) => [e.name, e.size, e.layers]), [['ok.gcode', null, null]]);

  assert.equal(s.applyHistory(FIXTURE.replies['1036']), true);
  assert.deepEqual(s.history.map((r) => r.name), ['sample-03.gcode', 'sample-02.gcode', 'sample-01.gcode']);
  assert.deepEqual(s.history.map((r) => [r.status, r.timelapse]), [[2, 0], [1, 0], [1, 1]]);
  assert.equal(s.history[0].id, '00000000-0000-4000-8000-000000000003');
  s.applyHistory({ history_task_list: [{ task_id: '../x' }, { task_id: 7, task_name: 'n', begin_time: 5 }, { task_id: -1 }, 'x'] });
  assert.deepEqual(s.history.map((r) => r.id), ['7']);
  assert.equal(s.applyHistory({}), false);
});

test('the file-list summary counts what the printer says and adds up the sizes read so far', () => {
  const s = new StatusStore();
  assert.equal(summarizeFiles(s.files), null);
  const pages = FIXTURE.replies['1044'];
  s.applyFiles(0, clone(pages['0']));
  const first = pages['0'].file_list.reduce((sum, entry) => sum + entry.size, 0);
  assert.deepEqual(summarizeFiles(s.files), { total: pages['0'].total, loaded: 5, bytes: first, more: true, missing: 0 });
  s.applyFiles(5, clone(pages['5']));
  const both = first + pages['5'].file_list.reduce((sum, entry) => sum + entry.size, 0);
  assert.deepEqual(summarizeFiles(s.files), { total: pages['0'].total, loaded: 10, bytes: both, more: true, missing: 0 });

  // a list read to its end is complete; folders are not counted as files, and an entry without a size is reported
  const complete = new StatusStore();
  complete.applyFiles(0, { file_list: [{ filename: 'a.gcode', size: 1024 }, { filename: 'b.gcode', size: 2048 }, { filename: 'dir', type: 'folder', size: 5 }], total: 2 });
  assert.deepEqual(summarizeFiles(complete.files), { total: 2, loaded: 2, bytes: 3072, more: false, missing: 0 });
  const gap = new StatusStore();
  gap.applyFiles(0, { file_list: [{ filename: 'a.gcode', size: 1024 }, { filename: 'b.gcode' }, { filename: 'c.gcode', size: -1 }], total: 3 });
  assert.deepEqual(summarizeFiles(gap.files), { total: 3, loaded: 3, bytes: 1024, more: false, missing: 2 });
  const empty = new StatusStore();
  empty.applyFiles(0, { file_list: [], total: 0 });
  assert.deepEqual(summarizeFiles(empty.files), { total: 0, loaded: 0, bytes: 0, more: false, missing: 0 });
});

test('file detail keeps the creation time, layers and tools of the running file', () => {
  const s = new StatusStore();
  const detail = clone(FIXTURE.replies['1046'][0]);
  assert.equal(s.applyFileDetail('sample-04.gcode', detail), true);
  const kept = s.details.get('sample-04.gcode');
  assert.deepEqual([kept.created, kept.layers, kept.printSeconds, kept.size], [1_700_025_200, 30, 1268, 919_559]);
  for (let i = 0; i < 80; i += 1) s.applyFileDetail(`f${i}.gcode`, { ...detail, filename: `f${i}.gcode` });
  assert.ok(s.details.size <= 50);
});

test('errors are remembered per data kind and cleared by a success', () => {
  const s = new StatusStore();
  s.setError('files', 'busy');
  assert.deepEqual(s.errors, { files: 'busy' });
  s.setError('files', null);
  assert.deepEqual(s.errors, {});
});
