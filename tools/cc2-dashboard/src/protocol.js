// What the page says to the printer, and how it reads the answers.
import { isValidSerial } from './address.js';
import { isPlainObject, toInt } from './util.js';

export const WS_PORT = 9001;
export const CAMERA_PORT = 8080;
export const CLIENT_PREFIX = '0dsh';
export const SPACING_MS = 2500; // at least this long between any two messages sent to the printer
export const PING_INTERVAL_MS = 10_000;
export const REGISTER_TIMEOUT_MS = 3000;
export const REGISTER_ATTEMPTS = 4;
export const FILE_PAGE_SIZE = 20;

const CLIENT_ID = /^0dsh[0-9a-f]{6}$/;

export function topicsFor(serial, clientId) {
  if (!isValidSerial(serial) || !CLIENT_ID.test(clientId)) throw new Error('invalid serial number or client id');
  return Object.freeze({
    register: `elegoo/${serial}/api_register`,
    registerReply: `elegoo/${serial}/${clientId}_req/register_response`,
    request: `elegoo/${serial}/${clientId}/api_request`,
    reply: `elegoo/${serial}/${clientId}/api_response`,
    status: `elegoo/${serial}/api_status`,
  });
}

export const SERIAL_DISCOVERY_FILTER = 'elegoo/+/api_status';

// The serial number is the second level of a three-level status topic.
export function serialFromStatusTopic(topic) {
  const parts = typeof topic === 'string' ? topic.split('/') : [];
  if (parts.length === 3 && parts[0] === 'elegoo' && parts[2] === 'api_status' && isValidSerial(parts[1])) return parts[1];
  return null;
}

// A file name on the printer's internal storage: one printable segment, no separators or escapes.
export function localFileName(value) {
  if (
    typeof value !== 'string' || value === '' || value.length > 240
    || /[\u0000-\u001f\u007f\\:%/]/.test(value) || value === '.' || value === '..'
  ) {
    return null;
  }
  return value;
}

// The complete list of requests the page may send. Every entry reads; none changes the printer. This is the
// only place a method number is written down, and send paths accept nothing that is not in this table.
export const READ_ONLY_REQUESTS = Object.freeze({
  attributes: Object.freeze({ method: 1001, timeoutMs: 8000, params: () => ({}) }),
  status: Object.freeze({ method: 1002, timeoutMs: 8000, params: () => ({}) }),
  history: Object.freeze({ method: 1036, timeoutMs: 30_000, params: () => ({}) }),
  cameraUrl: Object.freeze({ method: 1042, timeoutMs: 5000, params: () => ({}) }),
  files: Object.freeze({
    method: 1044,
    timeoutMs: 30_000,
    params: ({ offset }) => {
      const start = toInt(offset, 0, 100_000);
      if (start === null) throw new Error('invalid file list offset');
      return { storage_media: 'local', offset: start, limit: FILE_PAGE_SIZE };
    },
  }),
  fileDetail: Object.freeze({
    method: 1046,
    timeoutMs: 10_000,
    params: ({ filename }) => {
      const name = localFileName(filename);
      if (name === null) throw new Error('invalid file name');
      return { storage_media: 'local', filename: name };
    },
  }),
  externalSpool: Object.freeze({ method: 1061, timeoutMs: 8000, params: () => ({}) }),
  canvas: Object.freeze({ method: 2005, timeoutMs: 8000, params: () => ({}) }),
});

export const ALLOWED_METHODS = Object.freeze(Object.values(READ_ONLY_REQUESTS).map((entry) => entry.method));

export function requestPayload(name, args, id) {
  const entry = Object.hasOwn(READ_ONLY_REQUESTS, name) ? READ_ONLY_REQUESTS[name] : undefined;
  if (!entry || !ALLOWED_METHODS.includes(entry.method) || !Number.isSafeInteger(id)) throw new Error('request not allowed');
  return JSON.stringify({ id, method: entry.method, params: entry.params(args ?? {}) });
}

// The controllable heaters and fans, with the plugin's bounds (src/centauri_canvas/device.py, _THERMALS and _FANS).
export const HEATERS = Object.freeze({
  extruder: Object.freeze({ label: 'nozzle', max: 300 }),
  heater_bed: Object.freeze({ label: 'bed', max: 110 }),
});
export const CONTROLLABLE_FANS = Object.freeze({ fan: 'model fan', aux_fan: 'auxiliary fan', box_fan: 'case fan' });

const SIMPLE_ACK_MS = 8000;
const PRINT_ACK_MS = 60_000;

// The complete list of commands that change the printer, apart from the reads above. Nothing in the page sends
// one on its own: session.js sends one only after the user unlocked the controls, asked for it and confirmed it
// in a box that states what will happen, and then only once. The shapes and the bounds are the audited plugin's
// (device.py, make_control), which match the vendor panel's; the acknowledgement times are lan.py's.
export const CONTROL_REQUESTS = Object.freeze({
  light: Object.freeze({
    method: 1029,
    timeoutMs: SIMPLE_ACK_MS,
    params: ({ on }) => {
      if (typeof on !== 'boolean') throw new Error('choose light on or off');
      return { power: on ? 1 : 0 };
    },
  }),
  fan: Object.freeze({
    method: 1030,
    timeoutMs: SIMPLE_ACK_MS,
    params: ({ fan, percent }) => {
      if (typeof fan !== 'string' || !Object.hasOwn(CONTROLLABLE_FANS, fan)) throw new Error('choose a controllable fan');
      if (!Number.isInteger(percent) || percent < 0 || percent > 100) throw new Error('the fan speed must be a whole number from 0 to 100');
      return { [fan]: Math.round((percent * 255) / 100) };
    },
  }),
  temperature: Object.freeze({
    method: 1028,
    timeoutMs: SIMPLE_ACK_MS,
    params: ({ heater, target }) => {
      const limit = typeof heater === 'string' && Object.hasOwn(HEATERS, heater) ? HEATERS[heater] : null;
      if (limit === null) throw new Error('choose a controllable heater');
      if (!Number.isInteger(target) || target < 0 || target > limit.max) {
        throw new Error(`the ${limit.label} target must be a whole number from 0 to ${limit.max}`);
      }
      return { [heater]: target };
    },
  }),
  speed: Object.freeze({
    method: 1031,
    timeoutMs: SIMPLE_ACK_MS,
    params: ({ mode }) => {
      if (!Number.isInteger(mode) || mode < 0 || mode > 3) throw new Error('the speed mode must be 0, 1, 2 or 3');
      return { mode };
    },
  }),
  pause: Object.freeze({ method: 1021, timeoutMs: PRINT_ACK_MS, params: () => ({}) }),
  stop: Object.freeze({ method: 1022, timeoutMs: PRINT_ACK_MS, params: () => ({}) }),
  resume: Object.freeze({ method: 1023, timeoutMs: PRINT_ACK_MS, params: () => ({}) }),
});

export const CONTROL_METHODS = Object.freeze(Object.values(CONTROL_REQUESTS).map((entry) => entry.method));

export function controlPayload(name, args, id) {
  const entry = typeof name === 'string' && Object.hasOwn(CONTROL_REQUESTS, name) ? CONTROL_REQUESTS[name] : undefined;
  if (!entry || !CONTROL_METHODS.includes(entry.method) || !Number.isSafeInteger(id)) throw new Error('command not allowed');
  return JSON.stringify({ id, method: entry.method, params: entry.params(args ?? {}) });
}

export function registrationPayload(clientId) {
  return JSON.stringify({ client_id: clientId, request_id: `${clientId}_req` });
}

export const PING_PAYLOAD = '{"type":"PING"}';

const decoder = new TextDecoder('utf-8');

export function parseMessage(bytes) {
  try {
    const parsed = JSON.parse(decoder.decode(bytes));
    return isPlainObject(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

// Sorts one incoming message into what it is. Anything unexpected is 'ignored'.
export function classify(topic, message, { topics, clientId }) {
  if (!message) return { kind: 'ignored' };
  if (topic === topics.registerReply) {
    if (message.client_id === clientId && typeof message.error === 'string') {
      return { kind: 'registration', error: message.error.slice(0, 120) };
    }
    return { kind: 'ignored' };
  }
  if (topic !== topics.reply && topic !== topics.status) return { kind: 'ignored' };
  if (message.type === 'PONG' && topic === topics.reply) return { kind: 'pong' };
  const id = toInt(message.id, 0, 2 ** 53 - 1);
  const method = toInt(message.method, 0, 100_000);
  if ((method === 6000 || method === 6008) && isPlainObject(message.result) && id !== null) {
    return { kind: 'push', method, id, result: message.result };
  }
  if (topic === topics.reply && id !== null && method !== null && isPlainObject(message.result)) {
    return { kind: 'reply', id, method, result: message.result };
  }
  return { kind: 'ignored' };
}

const ERROR_TEXT = Object.freeze({
  1000: 'the access code was not accepted',
  1001: 'the printer does not know this request',
  1003: 'the printer rejected the request parameters',
  1009: 'the printer is busy',
  1010: 'the printer is not in a state that accepts this',
  1012: 'the task was not found',
  1017: 'no USB drive was detected',
  1021: 'the file does not exist',
});

export function describeError(code) {
  const text = Object.hasOwn(ERROR_TEXT, code) ? ERROR_TEXT[code] : null;
  return text ? `${text} (error ${code})` : `the printer returned error ${code}`;
}

// The camera address must be the printer's own plain-HTTP MJPEG service on port 8080. The raw text is checked,
// not a normalised copy, so nothing the URL parser would quietly rewrite can slip through.
export function acceptCameraUrl(url, address) {
  if (typeof url !== 'string' || url.length === 0 || url.length > 300) return null;
  const prefix = `http://${address}:${CAMERA_PORT}`;
  if (!url.startsWith(prefix)) return null;
  const target = url.slice(prefix.length);
  return /^\/[A-Za-z0-9_./%=&+-]{0,200}(\?[A-Za-z0-9_./%=&+-]{0,100})?$/.test(target) ? url : null;
}
