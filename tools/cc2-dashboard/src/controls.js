// What each command means to the user, when it may be sent, and what the printer's status must show afterwards.
// Pure functions of the status view (status.js): nothing here talks to the printer or to the page. The state
// rules are the audited plugin's (device.py execute_control and telemetry.py _status_view / run_action).
import { CONTROL_REQUESTS, CONTROLLABLE_FANS, HEATERS } from './protocol.js';
import { SPEED_MODES } from './status.js';
import { DASH, formatTemperature } from './util.js';

export const STOP_WORD = 'STOP';

// What has been seen on the real printer. A command is 'verified' only when the printer itself has been seen to carry it
// out, and its note says what was tried and observed; the notes claim nothing more.
export const HARDWARE = Object.freeze({
  light: 'verified', fan: 'verified', temperature: 'verified', speed: 'unverified', pause: 'unverified', resume: 'unverified', stop: 'unverified',
});

const NOT_VERIFIED = "Not verified on a real printer yet. Keep the printer's touchscreen within reach.";
export const HARDWARE_NOTE = Object.freeze({
  light: 'Verified on this printer: the chamber light switched on and off, from this page and from the OrcaSlicer plugin.',
  fan: 'Verified on this printer while idle: the model, auxiliary and case fans were each set to 50% and to 0 from this page; the page showed 50%, the touchscreen agreed and the fans ran.',
  temperature: 'Verified on this printer while idle: the nozzle target was set to 100\u00B0C and to 0, and the bed target to 40\u00B0C and to 0, from this page; the page and the touchscreen agreed.',
  speed: NOT_VERIFIED,
  pause: NOT_VERIFIED,
  resume: NOT_VERIFIED,
  stop: NOT_VERIFIED,
});

// Light, fans and heaters work while the printer is idle or in any print state; the rest need a print of the right kind.
const SETTINGS_STATES = Object.freeze([1, 2]);
const PRINT_SUBSTATES = Object.freeze({ speed: [2075], pause: [2075], resume: [2502, 2505], stop: [2075, 2502, 2505] });
const NEEDS = Object.freeze({
  speed: 'Changing the speed mode needs a running print',
  pause: 'Pause needs a running print',
  resume: 'Resume needs a paused print',
  stop: 'Stop needs a running or paused print',
});
// What the printer's status shows once each print command has taken effect.
const AFTER = Object.freeze({ pause: [2501, 2502], resume: [2401, 2402, 2075], stop: [2503, 2504] });

const heaterOf = (view, key) => (key === 'extruder' ? view.temps.nozzle : view.temps.bed);
const fanOf = (view, key) => view.fans.find((fan) => fan.key === key) ?? null;
const onOff = (value) => (value === null ? 'unknown' : (value ? 'on' : 'off'));
const degrees = (value) => formatTemperature(value);

// Why a command cannot be sent now, or null. `args` is what the user chose; without it the question is only
// whether the command could be offered at all.
export function refusal(name, args, view) {
  if (!view) return 'The printer has not reported its state yet.';
  const where = `The printer reports "${view.stateLabel}".`;
  switch (name) {
    case 'light':
      if (!SETTINGS_STATES.includes(view.stateCode)) return `${where} It does not accept this now.`;
      return args && view.light === args.on ? `The light is already ${onOff(args.on)}.` : null;
    case 'fan': {
      if (!SETTINGS_STATES.includes(view.stateCode)) return `${where} It does not accept this now.`;
      const fan = args ? fanOf(view, args.fan) : view.fans[0];
      if (!fan) return 'The printer did not report that fan.';
      return args && fan.percent === args.percent ? `The ${CONTROLLABLE_FANS[args.fan]} is already at ${args.percent}%.` : null;
    }
    case 'temperature': {
      if (!SETTINGS_STATES.includes(view.stateCode)) return `${where} It does not accept this now.`;
      const heater = args ? heaterOf(view, args.heater) : (view.temps.nozzle ?? view.temps.bed);
      if (!heater) return 'The printer did not report that heater.';
      return args && heater.target === args.target ? `The ${HEATERS[args.heater].label} target is already ${args.target}\u00B0C.` : null;
    }
    case 'speed':
    case 'pause':
    case 'resume':
    case 'stop':
      if (view.stateCode !== 2 || !view.job.active) return `${NEEDS[name]}. ${where}`;
      if (view.job.fileName === '') return "The printer did not report the print's file name.";
      if (!PRINT_SUBSTATES[name].includes(view.subCode)) return `${NEEDS[name]}. ${where}`;
      return name === 'speed' && args && view.speed.mode === args.mode ? `The speed mode is already ${SPEED_MODES[args.mode][0]}.` : null;
    default:
      return 'That command does not exist.';
  }
}

// For every command: { ok, why }, which the page uses to enable or disable its buttons.
export function availability(view) {
  const result = {};
  for (const name of Object.keys(CONTROL_REQUESTS)) {
    const why = refusal(name, null, view);
    result[name] = { ok: why === null, why: why ?? '' };
  }
  return result;
}

// A print command is tied to the job it was prepared for: if the file changed, or the elapsed time went
// backwards (a new print), the confirmation is void.
export function captureGuard(name, view) {
  if (!view || !Object.hasOwn(PRINT_SUBSTATES, name)) return null;
  return { fileName: view.job.fileName, elapsed: view.job.elapsed };
}

export function guardRefusal(guard, view) {
  if (guard === null) return null;
  if (view.job.fileName !== guard.fileName) return 'The print is no longer the one this was prepared for.';
  if (guard.elapsed !== null && (view.job.elapsed === null || view.job.elapsed < guard.elapsed)) return 'The print has restarted since this was prepared.';
  return null;
}

function jobLines(view) {
  const job = view.job;
  const lines = [`Print: ${job.fileName || DASH}`];
  const bits = [];
  if (job.progress !== null) bits.push(`${Math.round(job.progress)}%`);
  if (job.layer !== null) bits.push(job.totalLayers === null ? `layer ${job.layer}` : `layer ${job.layer} of ${job.totalLayers}`);
  bits.push(`state: ${view.stateLabel}`);
  lines.push(bits.join(', '));
  return lines;
}

// The words of the confirmation box: a title, the facts as the printer reports them now, a warning, the word to
// type (only for Stop) and the exact request.
export function describe(name, args, view) {
  if (typeof name !== 'string' || !Object.hasOwn(CONTROL_REQUESTS, name)) throw new Error('command not allowed');
  const entry = CONTROL_REQUESTS[name];
  const params = entry.params(args);
  // A fan's parameter is on the printer's own 0 to 255 scale, which the page never shows: its request line says percent.
  const request = name === 'fan'
    ? `Method ${entry.method}, ${CONTROLLABLE_FANS[args.fan]} ${args.percent}%`
    : `Method ${entry.method}, parameters ${JSON.stringify(params)}`;
  const base = { name, request, hardware: HARDWARE[name], hardwareNote: HARDWARE_NOTE[name], typedWord: '', warning: '' };
  switch (name) {
    case 'light':
      return { ...base, title: `Turn the chamber light ${onOff(args.on)}`, lines: [`The printer reports the light ${onOff(view.light)}.`] };
    case 'fan': {
      const fan = fanOf(view, args.fan);
      const now = fan && fan.percent !== null ? `${fan.percent}%` : 'not reported';
      return {
        ...base,
        title: `Set the ${CONTROLLABLE_FANS[args.fan]} to ${args.percent}%`,
        lines: [`The printer reports the ${CONTROLLABLE_FANS[args.fan]} at ${now}.`],
      };
    }
    case 'temperature': {
      const heater = heaterOf(view, args.heater);
      const label = HEATERS[args.heater].label;
      const now = heater ? `${degrees(heater.current)}, target ${heater.target === null ? DASH : degrees(heater.target)}` : 'not reported';
      return {
        ...base,
        title: args.target > 0 ? `Heat the ${label} to ${args.target}\u00B0C` : `Turn the ${label} heater off`,
        lines: [`The printer reports the ${label} at ${now}.`],
        warning: args.target > 0 ? 'The printer will start heating. Keep the build plate clear and do not touch hot parts.' : '',
      };
    }
    case 'speed': {
      const [label, factor] = SPEED_MODES[args.mode];
      return {
        ...base,
        title: `Set the print speed to ${label} (${factor}%)`,
        lines: [...jobLines(view), `The printer reports speed mode ${view.speed.label ?? 'unknown'}.`],
        warning: 'The printer may return to Balanced at the next filament change or when the print ends.',
      };
    }
    case 'pause':
      return { ...base, title: 'Pause the print', lines: jobLines(view) };
    case 'resume':
      return { ...base, title: 'Resume the print', lines: jobLines(view), warning: 'The printer will move and print again. Make sure nothing is in its way.' };
    case 'stop':
      return { ...base, title: 'Stop the print', lines: jobLines(view), warning: 'A stopped print cannot be resumed.', typedWord: STOP_WORD };
    default:
      throw new Error('command not allowed');
  }
}

// What to wait for after a command: `waiting` completes "Waiting for the printer's status to show ...", `met` says
// whether the status shows it, and `reading` states what the status shows now.
export function expectation(name, args) {
  switch (name) {
    case 'light':
      return {
        waiting: `the light ${onOff(args.on)}`,
        met: (view) => view.light === args.on,
        reading: (view) => `the light is ${onOff(view.light)}`,
      };
    case 'fan':
      return {
        waiting: `the ${CONTROLLABLE_FANS[args.fan]} at ${args.percent}%`,
        met: (view) => {
          const fan = fanOf(view, args.fan);
          return fan !== null && fan.percent !== null && Math.abs(fan.percent - args.percent) <= 1;
        },
        reading: (view) => {
          const fan = fanOf(view, args.fan);
          return fan && fan.percent !== null ? `the ${CONTROLLABLE_FANS[args.fan]} is at ${fan.percent}%` : `the ${CONTROLLABLE_FANS[args.fan]} is not reported`;
        },
      };
    case 'temperature': {
      const label = HEATERS[args.heater].label;
      return {
        waiting: `the ${label} target at ${args.target}\u00B0C`,
        met: (view) => {
          const heater = heaterOf(view, args.heater);
          return heater !== null && heater.target !== null && Math.abs(heater.target - args.target) < 0.5;
        },
        reading: (view) => {
          const heater = heaterOf(view, args.heater);
          return heater && heater.target !== null ? `the ${label} target is ${degrees(heater.target)}` : `the ${label} target is not reported`;
        },
      };
    }
    case 'speed':
      return {
        waiting: `speed mode ${SPEED_MODES[args.mode][0]}`,
        met: (view) => view.speed.mode === args.mode,
        reading: (view) => `the speed mode is ${view.speed.label ?? 'not reported'}`,
      };
    case 'pause':
    case 'resume':
    case 'stop': {
      const waiting = { pause: 'the print paused', resume: 'the print running again', stop: 'the print stopped' }[name];
      return {
        waiting,
        met: (view) => (view.stateCode === 2 && AFTER[name].includes(view.subCode)) || (name === 'stop' && view.stateCode === 1),
        reading: (view) => `the state is "${view.stateLabel}"`,
      };
    }
    default:
      throw new Error('command not allowed');
  }
}
