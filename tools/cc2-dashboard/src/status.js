// The printer's state as the page keeps it: merged status, Canvas, lists, and the view model built from them.
import { cleanText, isPlainObject, mergeDelta, toHexColor, toInt, toNumber, toSwitch } from './util.js';

const MACHINE_STATES = Object.freeze({
  '-1': 'Offline', 0: 'Starting up', 1: 'Idle', 2: 'Printing', 3: 'Loading filament', 4: 'Unloading filament',
  5: 'Bed leveling', 6: 'Temperature calibration', 7: 'Resonance test', 8: 'Self-check', 9: 'Updating',
  10: 'Homing', 11: 'Receiving a file', 12: 'Making a time-lapse video', 13: 'External filament operation',
  14: 'Emergency stop', 15: 'Recovering after a power loss', 16: 'Updating a component', 17: 'Foreign object check',
});

const SUBSTATES = Object.freeze({
  1041: 'Waiting: room too cold', 1045: 'Heating the nozzle', 1405: 'Heating the bed', 1096: 'Cooling the nozzle',
  1906: 'Cooling the bed', 1133: 'Heating the nozzle', 1134: 'Insert the filament by hand', 1135: 'Gripping the filament',
  1136: 'Filament gripped', 1143: 'Cutting the filament', 1144: 'Ejecting the filament', 1145: 'Filament ejected',
  1150: 'Canvas load: starting', 1151: 'Canvas load: heating', 1152: 'Canvas load: insert the filament',
  1153: 'Canvas load: cutting', 1154: 'Canvas load: drawing in', 1155: 'Canvas load: pushing', 1156: 'Canvas load: flushing',
  1157: 'Canvas load: done', 1158: 'Canvas load: failed', 1160: 'Canvas unload: starting', 1161: 'Canvas unload: heating',
  1162: 'Canvas unload: checking', 1163: 'Canvas unload: cutting', 1164: 'Canvas unload: drawing back',
  1165: 'Canvas unload: done', 1166: 'Canvas unload: failed',
  2075: 'Printing', 2077: 'Finished', 2401: 'Resuming', 2402: 'Resuming', 2405: 'Recovering after a power loss',
  2406: 'Recovered after a power loss', 2501: 'Pausing', 2502: 'Paused', 2503: 'Stopping', 2504: 'Stopped',
  2505: 'Paused: filament problem', 2801: 'Homing', 2802: 'Homing', 2901: 'Leveling the bed', 2902: 'Leveling the bed',
  3000: 'Receiving a file', 3001: 'File received', 3020: 'Making a time-lapse video', 3021: 'Time-lapse video ready',
  3022: 'Time-lapse video failed', 3046: 'Foreign object detected',
});

const FAULTS = Object.freeze({
  101: 'Bed heating failed', 102: 'Bed temperature sensor disconnected', 103: 'Nozzle heating failed',
  104: 'Nozzle temperature sensor disconnected', 105: 'Nozzle temperature sensor shorted', 106: 'Bed temperature sensor shorted',
  107: 'Nozzle overheat protection', 108: 'Bed overheat protection', 109: 'Filament ran out (external spool)',
  205: 'Chamber temperature sensor disconnected', 206: 'Chamber temperature sensor shorted', 302: 'X motor error',
  303: 'Y motor error', 304: 'Z homing failed', 401: 'Accelerometer error', 502: 'Bed tilt or leveling sensor problem',
  605: 'Pressure sensor data error', 701: 'Mainboard fan error', 702: 'Heat-break fan error', 703: 'Model fan error',
  705: 'Auxiliary fan error', 706: 'Case fan error', 707: 'Tool head front cover detached', 708: 'Cutter handle not released',
  709: 'Filament cut failed', 801: 'Extruder communication error', 802: 'Leveling sensor communication error',
  803: 'Critical system error', 901: 'Chamber too hot', 902: 'Chamber overheat protection',
  903: 'Mainboard driver overheat protection', 904: 'USB storage full', 905: 'USB read error', 906: 'Update failed',
  907: 'Chamber too hot: print paused', 1101: 'Exhaust vent failed to open', 1102: 'Exhaust vent failed to close',
  1103: 'X motor driver error', 1104: 'Y motor driver error', 1105: 'Z motor driver error', 1106: 'Extruder motor driver error',
  1202: 'Canvas: filament ran out', 1203: 'Canvas: filament feed failed (tangled)', 1204: 'Canvas: filament feed failed (PTFE tube)',
  1205: 'Extrusion failed (clogged)', 1206: 'Extrusion failed (tangled)', 1207: 'Extrusion failed (tangled or clogged)',
  1208: 'Filament unload failed (clogged)', 1209: 'Filament unload failed (Canvas jam)', 1210: 'Canvas communication error',
  1211: 'Canvas: filament ran out', 1212: 'Canvas preload failed', 1220: 'Extruder error', 1231: 'Filament cut failed',
  1232: 'Cutter handle not released', 1241: 'Filament loading error', 1242: 'Filament unload failed', 1243: 'Extrusion failed',
  1251: 'Extrusion failed', 1252: 'Filament unload failed', 1261: 'Tool head front cover detached',
  1262: 'Cutter handle not released', 1263: 'Extrusion failed', 1264: 'Extrusion failed', 1265: 'Extrusion failed',
  1266: 'Abnormal filament signal at the tool head', 1267: 'No filament detected at the tool head', 1300: 'Print file unavailable',
  1301: 'Spaghetti detected', 1302: 'Foreign object detected', 1303: 'Foreign-object area setting failed',
  1304: 'Foreign-object area reset failed',
});

const TRAY_STATES = Object.freeze({ 0: 'Empty', 1: 'Pre-loaded', 2: 'Loaded' });
export const SPEED_MODES = Object.freeze([['Silent', 50], ['Balanced', 100], ['Sport', 130], ['Ludicrous', 160]]);
const FANS = Object.freeze([['fan', 'Model fan'], ['aux_fan', 'Auxiliary fan'], ['box_fan', 'Case fan']]);
const INTERNAL_FANS = Object.freeze([['heater_fan', 'Heat-break fan'], ['controller_fan', 'Mainboard fan']]);
const LIMITS = Object.freeze({ units: 4, trays: 8, files: 200, history: 100, tools: 16, faults: 16, details: 50 });

export function describeState(state, sub) {
  const main = Object.hasOwn(MACHINE_STATES, state) ? MACHINE_STATES[state] : `Unknown state (${state})`;
  const detail = Object.hasOwn(SUBSTATES, sub) ? SUBSTATES[sub] : null;
  if (state === 2) return detail ?? 'Printing';
  return detail ? `${main}: ${detail}` : main;
}

// idle | printing | paused | finished | stopped | busy | offline | error
export function stateKind(state, sub) {
  if (state === 1) return 'idle';
  if (state === 14) return 'error';
  if (state === 0 || state === -1) return 'offline';
  if (state === 2) {
    if (sub === 2077) return 'finished';
    if (sub === 2502 || sub === 2505) return 'paused';
    if (sub === 2503 || sub === 2504) return 'stopped';
    return 'printing';
  }
  return 'busy';
}

export function describeFault(code) {
  return Object.hasOwn(FAULTS, code) ? FAULTS[code] : `Printer fault ${code}`;
}

// The file list in numbers: `total` is how many entries the printer says its list holds, `bytes` adds up the sizes of
// the entries read so far. It describes the list only (it is not the storage capacity or the free space), and it is
// partial while pages are still to be read (`more`) or while some entries carry no size (`missing`).
export function summarizeFiles(files) {
  if (!files) return null;
  let bytes = 0;
  let missing = 0;
  for (const entry of files.entries) {
    if (entry.size === null) missing += 1;
    else bytes += entry.size;
  }
  return { total: files.total, loaded: files.entries.length, bytes, more: files.more, missing };
}

function percent(speed) {
  const value = toNumber(speed, 0, 1000);
  return value === null ? null : Math.max(0, Math.min(100, Math.round((value * 100) / 255)));
}

function parseTray(raw) {
  if (!isPlainObject(raw)) return null;
  const id = toInt(raw.tray_id, 0, 15);
  if (id === null) return null;
  const color = toHexColor(raw.filament_color);
  const material = cleanText(raw.filament_type, 32);
  const status = toInt(raw.status, 0, 9);
  return {
    id,
    state: status !== null && Object.hasOwn(TRAY_STATES, status) ? TRAY_STATES[status] : 'Unknown',
    loaded: status === 2,
    material,
    name: cleanText(raw.filament_name, 48),
    brand: cleanText(raw.brand, 48),
    color,
    minTemp: toNumber(raw.min_nozzle_temp, 0, 500),
    maxTemp: toNumber(raw.max_nozzle_temp, 0, 500),
    // The touchscreen marks a tray whose parameters are missing or invalid with a "?" (matrix row 18).
    needsSetup: material === '' || color === null,
  };
}

function parseCanvas(info) {
  if (!isPlainObject(info) || !Array.isArray(info.canvas_list)) return null;
  const units = [];
  for (const unit of info.canvas_list.slice(0, LIMITS.units)) {
    if (!isPlainObject(unit)) continue;
    const id = toInt(unit.canvas_id, 0, 15);
    if (id === null) continue;
    const trays = (Array.isArray(unit.tray_list) ? unit.tray_list.slice(0, LIMITS.trays) : []).map(parseTray).filter(Boolean);
    units.push({ id, connected: toSwitch(unit.connected) !== false, trays });
  }
  return {
    units,
    activeCanvas: toInt(info.active_canvas_id, -1, 15),
    activeTray: toInt(info.active_tray_id, -1, 15),
    autoRefill: toSwitch(info.auto_refill),
  };
}

function parseFault(code) {
  return { code, label: describeFault(code) };
}

function parseFaults(status) {
  const codes = new Set();
  const machine = isPlainObject(status.machine_status) ? status.machine_status : {};
  if (Array.isArray(machine.exception_status)) {
    for (const item of machine.exception_status.slice(0, LIMITS.faults * 2)) {
      const code = toInt(item, 1, 99_999);
      if (code !== null) codes.add(code);
    }
  }
  const reported = isPlainObject(status.exception) && isPlainObject(status.exception.exception_code) ? status.exception.exception_code : {};
  for (const key of Object.keys(reported).slice(0, LIMITS.faults * 2)) {
    if (/^[0-9]{1,5}$/.test(key) && Number(key) > 0) codes.add(Number(key));
  }
  return [...codes].sort((a, b) => a - b).slice(0, LIMITS.faults).map(parseFault);
}

function parseColorMap(raw) {
  if (!Array.isArray(raw)) return [];
  const tools = [];
  for (const row of raw.slice(0, LIMITS.tools)) {
    if (!isPlainObject(row)) continue;
    const tool = typeof row.t === 'string' && /^[0-9]{1,2}$/.test(row.t) ? Number(row.t) : toInt(row.t, 0, 31);
    if (tool === null) continue;
    tools.push({ tool, name: cleanText(row.name, 32), color: toHexColor(row.color) });
  }
  return tools;
}

function parseFileEntry(raw) {
  if (!isPlainObject(raw) || typeof raw.filename !== 'string') return null;
  const name = cleanText(raw.filename, 240);
  if (name === '' || raw.filename.length > 240) return null;
  return {
    name,
    rawName: raw.filename,
    folder: raw.type === 'folder',
    size: toInt(raw.size, 0, 2 ** 53 - 1),
    created: toInt(raw.create_time, 0, 2 ** 53 - 1),
    layers: toInt(raw.layer, 0, 10_000_000),
    printSeconds: toInt(raw.print_time, 0, 100_000_000),
    tools: parseColorMap(raw.color_map),
  };
}

const TASK_ID = /^[A-Za-z0-9_-]{1,80}$/;

function parseHistoryRow(raw) {
  if (!isPlainObject(raw)) return null;
  const task = raw.task_id;
  const id = Number.isSafeInteger(task) && task >= 0 ? String(task) : (typeof task === 'string' && TASK_ID.test(task) ? task : null);
  if (id === null) return null;
  return {
    id,
    name: cleanText(raw.task_name, 120),
    began: toInt(raw.begin_time, 0, 2 ** 53 - 1),
    ended: toInt(raw.end_time, 0, 2 ** 53 - 1),
    status: toInt(raw.task_status, 0, 99),
    timelapse: toInt(raw.time_lapse_video_status, 0, 99),
  };
}

export class StatusStore {
  constructor() {
    this.reset();
  }

  reset() {
    this.status = null; // the merged 1002 result
    this.canvasInfo = null;
    this.attributes = null;
    this.externalSpool = null;
    this.files = null;
    this.details = new Map();
    this.history = null;
    this.errors = {}; // per data kind: text when the last read failed
    this.fullAt = 0;
    this.statusAt = 0;
  }

  hasStatus() {
    return this.status !== null;
  }

  // A full 1002 reply. It must carry an integer machine state, otherwise it is not a status at all.
  applyFull(result, at) {
    const machine = isPlainObject(result.machine_status) ? result.machine_status : null;
    if (!machine || toInt(machine.status, -1, 99) === null) return false;
    const fresh = JSON.parse(JSON.stringify(result));
    delete fresh.error_code;
    if (isPlainObject(fresh.canvas_info)) this.canvasInfo = fresh.canvas_info;
    delete fresh.canvas_info;
    this.status = fresh;
    this.fullAt = at;
    this.statusAt = at;
    return true;
  }

  applyDelta(result, at) {
    if (this.status === null) return false;
    const { canvas_info: canvas, ...rest } = result;
    mergeDelta(this.status, rest);
    if (isPlainObject(canvas)) this.canvasInfo = mergeDelta(isPlainObject(this.canvasInfo) ? this.canvasInfo : {}, canvas);
    this.statusAt = at;
    return true;
  }

  applyCanvas(result) {
    if (!isPlainObject(result.canvas_info)) return false;
    this.canvasInfo = JSON.parse(JSON.stringify(result.canvas_info));
    return true;
  }

  // The serial number and the address in these replies are never kept.
  applyAttributes(result) {
    const incoming = JSON.parse(JSON.stringify(result));
    delete incoming.sn;
    delete incoming.ip;
    delete incoming.error_code;
    this.attributes = mergeDelta(isPlainObject(this.attributes) ? this.attributes : {}, incoming);
    return true;
  }

  applyExternalSpool(result) {
    const info = isPlainObject(result.mono_filament_info) ? result.mono_filament_info : result;
    this.externalSpool = {
      brand: cleanText(info.brand, 48),
      name: cleanText(info.filament_name, 48),
      material: cleanText(info.filament_type, 32),
      color: toHexColor(info.filament_color),
      minTemp: toNumber(info.min_nozzle_temp, 0, 500),
      maxTemp: toNumber(info.max_nozzle_temp, 0, 500),
    };
    return true;
  }

  applyFiles(offset, result) {
    if (!Array.isArray(result.file_list)) return false;
    const entries = result.file_list.slice(0, LIMITS.files).map(parseFileEntry).filter((entry) => entry && !entry.folder);
    const total = toInt(result.total, 0, 10_000_000);
    const previous = offset > 0 && this.files ? this.files.entries : [];
    const seen = new Set(previous.map((entry) => entry.rawName));
    const merged = [...previous, ...entries.filter((entry) => !seen.has(entry.rawName))].slice(0, LIMITS.files * 5);
    this.files = { entries: merged, total: total ?? merged.length, nextOffset: offset + result.file_list.length, more: total !== null ? offset + result.file_list.length < total : false };
    return true;
  }

  applyFileDetail(name, result) {
    const entry = parseFileEntry({ ...result, filename: typeof result.filename === 'string' ? result.filename : name });
    if (!entry) return false;
    if (this.details.size >= LIMITS.details) this.details.delete(this.details.keys().next().value);
    this.details.set(name, entry);
    return true;
  }

  applyHistory(result) {
    if (!Array.isArray(result.history_task_list)) return false;
    const rows = result.history_task_list.slice(0, 1000).map(parseHistoryRow).filter(Boolean);
    rows.sort((a, b) => (b.began ?? 0) - (a.began ?? 0));
    this.history = rows.slice(0, LIMITS.history);
    return true;
  }

  setError(kind, text) {
    if (text) this.errors[kind] = text;
    else delete this.errors[kind];
  }

  // The data the page shows, as plain values. Missing or invalid fields are null, never an old value.
  view() {
    const status = this.status;
    if (status === null) return null;
    const machine = isPlainObject(status.machine_status) ? status.machine_status : {};
    const job = isPlainObject(status.print_status) ? status.print_status : {};
    const state = toInt(machine.status, -1, 99);
    const sub = toInt(machine.sub_status, 0, 99_999);
    const motion = isPlainObject(status.gcode_move) ? status.gcode_move : (isPlainObject(status.gcode_move_inf) ? status.gcode_move_inf : {});
    const head = isPlainObject(status.tool_head) ? status.tool_head : (isPlainObject(status.toolhead) ? status.toolhead : {});
    const external = isPlainObject(status.external_device) ? status.external_device : {};
    const fans = isPlainObject(status.fans) ? status.fans : {};
    const printing = state === 2;
    const progress = toNumber(machine.progress, 0, 100);
    const heat = (key, min, max) => {
      const device = isPlainObject(status[key]) ? status[key] : null;
      return device ? { current: toNumber(device.temperature, min, max), target: toNumber(device.target, min, max) } : null;
    };
    const fanView = ([key, label]) => {
      const fan = isPlainObject(fans[key]) ? fans[key] : null;
      return fan ? { key, label, percent: percent(fan.speed) } : null;
    };
    const mode = toInt(motion.speed_mode, 0, 3);
    const moveSpeed = toNumber(motion.speed, 0, 100_000);
    const homed = typeof head.homed_axes === 'string' ? [...'xyz'].filter((axis) => cleanText(head.homed_axes, 8).toLowerCase().includes(axis)).join('') : null;
    return {
      stateCode: state,
      subCode: sub,
      stateLabel: state === null ? 'Unknown' : describeState(state, sub),
      kind: state === null ? 'offline' : stateKind(state, sub),
      job: {
        active: printing,
        fileName: printing ? cleanText(job.filename, 240) : '',
        // The raw name, only when cleaning changed nothing: it is what a file-detail request may carry.
        requestName: printing && typeof job.filename === 'string' && cleanText(job.filename, 240) === job.filename ? job.filename : '',
        progress: printing ? progress : null,
        layer: printing ? toInt(job.current_layer, 0, 10_000_000) : null,
        totalLayers: printing ? toInt(job.total_layer, 0, 10_000_000) : null,
        elapsed: printing ? toInt(job.print_duration, 0, 100_000_000) : null,
        remaining: printing ? toInt(job.remaining_time_sec, 0, 100_000_000) : null,
      },
      temps: { nozzle: heat('extruder', -50, 500), bed: heat('heater_bed', -50, 250), chamber: heat('ztemperature_sensor', -50, 250) },
      fans: FANS.map(fanView).filter(Boolean),
      internalFans: INTERNAL_FANS.map(fanView).filter(Boolean),
      light: isPlainObject(status.led) ? toSwitch(status.led.status) : null,
      speed: {
        mode,
        label: mode === null ? null : SPEED_MODES[mode][0],
        factor: mode === null ? null : SPEED_MODES[mode][1],
        moveSpeedMmS: moveSpeed === null ? null : Math.round((moveSpeed / 60) * 10) / 10,
      },
      position: { x: toNumber(motion.x, -10_000, 10_000), y: toNumber(motion.y, -10_000, 10_000), z: toNumber(motion.z, -10_000, 10_000) },
      homed,
      usb: toSwitch(external.u_disk),
      camera: toSwitch(external.camera),
      canvasPresent: typeof external.type === 'string' ? external.type !== '' && external.type !== '0' : null,
      filamentDetected: isPlainObject(status.extruder) ? toSwitch(status.extruder.filament_detected) : null,
      faults: parseFaults(status),
      canvas: parseCanvas(this.canvasInfo),
    };
  }

  attributesView() {
    const raw = this.attributes;
    if (!isPlainObject(raw)) return null;
    const versions = isPlainObject(raw.software_version) ? raw.software_version : {};
    return {
      name: cleanText(raw.hostname, 80),
      model: cleanText(raw.machine_model, 80),
      firmware: cleanText(versions.ota_version, 40),
    };
  }
}
