// Status scenarios for the printer simulator.
//
// The idle printer is a real capture (tests/fixtures/cc2_fw_02_02_00_03.json, sanitized). Every other
// state here is SYNTHETIC: it is built from the key names the vendor client and the SDK read, because no
// printing, paused or faulted reply has been captured from the real printer yet.

const clone = (value) => JSON.parse(JSON.stringify(value));

export function idleStatus(fixture) {
  return clone(fixture.replies['1002']);
}

export function printingStatus(fixture, overrides = {}) {
  const status = idleStatus(fixture);
  status.machine_status = { exception_status: [], progress: 37, status: 2, sub_status: 2075, sub_status_reason_code: 0 };
  status.print_status = {
    bed_mesh_detect: true,
    current_layer: 84,
    enable: true,
    filament_detect: true,
    filename: 'sample-01.gcode',
    print_duration: 1720,
    print_task_id: '00000000-0000-4000-8000-0000000000aa',
    remaining_time_sec: 2950,
    state: 'printing',
    total_duration: 1720,
    total_layer: 225,
    uuid: '00000000-0000-4000-8000-0000000000ab',
  };
  status.extruder = { filament_detect_enable: 1, filament_detected: 1, target: 220, temperature: 219.6 };
  status.heater_bed = { target: 60, temperature: 59.8 };
  status.ztemperature_sensor = { measured_max_temperature: 33, measured_min_temperature: 21, temperature: 31 };
  status.fans = {
    fan: { speed: 204 }, aux_fan: { speed: 128 }, box_fan: { speed: 0 },
    heater_fan: { speed: 255 }, controller_fan: { speed: 255 },
  };
  status.gcode_move = { extruder: 1234.5, speed: 6000, speed_mode: 1, x: 120.5, y: 98.2, z: 16.8 };
  status.led = { status: 1 };
  status.tool_head = { homed_axes: 'xyz' };
  return merge(status, overrides);
}

export function pausedStatus(fixture, overrides = {}) {
  const status = printingStatus(fixture);
  status.machine_status.sub_status = 2502;
  status.print_status.state = 'paused';
  status.extruder.temperature = 205.2;
  return merge(status, overrides);
}

export function finishedStatus(fixture, overrides = {}) {
  const status = printingStatus(fixture);
  status.machine_status = { exception_status: [], progress: 100, status: 2, sub_status: 2077, sub_status_reason_code: 0 };
  status.print_status.current_layer = 225;
  status.print_status.remaining_time_sec = 0;
  status.print_status.print_duration = 4746;
  status.extruder.target = 0;
  status.heater_bed.target = 0;
  return merge(status, overrides);
}

export function errorStatus(fixture, overrides = {}) {
  const status = pausedStatus(fixture);
  status.machine_status.exception_status = [1211];
  status.exception = { exception_code: { 1211: { time: 1700060000 } } };
  return merge(status, overrides);
}

export function heatingStatus(fixture, overrides = {}) {
  const status = printingStatus(fixture);
  status.machine_status = { exception_status: [], progress: 0, status: 2, sub_status: 1045, sub_status_reason_code: 0 };
  status.print_status.current_layer = 0;
  status.print_status.print_duration = 0;
  status.extruder.temperature = 143.3;
  status.heater_bed.temperature = 60;
  return merge(status, overrides);
}

// Canvas variants for the 2005 reply (idle fixture: four trays that keep their metadata but hold no filament).
export function loadedCanvas(fixture) {
  const reply = clone(fixture.replies['2005']);
  const trays = reply.canvas_info.canvas_list[0].tray_list;
  trays[0].status = 2;
  trays[1].status = 1;
  trays[2].status = 1;
  reply.canvas_info.active_canvas_id = 0;
  reply.canvas_info.active_tray_id = 0;
  return reply;
}

export function emptyCanvas(fixture) {
  const reply = clone(fixture.replies['2005']);
  reply.canvas_info.canvas_list = [];
  reply.canvas_info.active_tray_id = -1;
  return reply;
}

export function merge(target, patch) {
  for (const [key, value] of Object.entries(patch)) {
    if (value && typeof value === 'object' && !Array.isArray(value) && target[key] && typeof target[key] === 'object' && !Array.isArray(target[key])) {
      merge(target[key], value);
    } else {
      target[key] = clone(value);
    }
  }
  return target;
}

// Names and strings that a hostile or broken printer could send.
export const HOSTILE = {
  filename: '<img src=x onerror=alert(1)>\u202Egcode.exe\u0000\u200B\u2028\u0007' + 'A'.repeat(600),
  hostname: '</script><script>alert(1)</script>\u202E',
  brand: '"><svg onload=alert(1)>',
  color: 'javascript:alert(1)',
};
