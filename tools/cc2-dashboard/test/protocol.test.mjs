import test from 'node:test';
import assert from 'node:assert/strict';
import {
  ALLOWED_METHODS, CONTROL_METHODS, CONTROL_REQUESTS, READ_ONLY_REQUESTS, acceptCameraUrl, classify, controlPayload, describeError, localFileName, parseMessage,
  registrationPayload, requestPayload, serialFromStatusTopic, topicsFor,
} from '../src/protocol.js';

const CLIENT = '0dsh0a1b2c';
const topics = topicsFor('FAKE-SERIAL-0001', CLIENT);

test('exactly eight read requests exist, and none of them is a method that changes the printer', () => {
  assert.deepEqual([...ALLOWED_METHODS].sort(), [1001, 1002, 1036, 1042, 1044, 1046, 1061, 2005]);
  // Start, pause, stop, resume, feed, retract, home, move, temperature, light, fans, speed, leveling, vibration,
  // PID, self-check, history delete, update, rename, thumbnail, file delete, time-lapse, external filament write,
  // Canvas load/unload/edit/auto-refill, and the cloud download methods. The storage capacity (1048) is not a read the
  // page makes either: its figures belong to a different volume than the one the touchscreen reports.
  for (const method of [1020, 1021, 1022, 1023, 1024, 1025, 1026, 1027, 1028, 1029, 1030, 1031, 1032, 1033, 1034, 1035, 1038, 1039, 1043,
    1045, 1047, 1048, 1051, 1055, 1057, 1058, 2001, 2002, 2003, 2004]) {
    assert.equal(ALLOWED_METHODS.includes(method), false, `method ${method} must not be allowed`);
  }
});

test('the allow-list cannot be changed at run time', () => {
  assert.equal(Object.isFrozen(READ_ONLY_REQUESTS), true);
  for (const entry of Object.values(READ_ONLY_REQUESTS)) assert.equal(Object.isFrozen(entry), true);
  assert.throws(() => { READ_ONLY_REQUESTS.light = { method: 1029, timeoutMs: 1, params: () => ({ power: 1 }) }; }, TypeError);
  assert.throws(() => { READ_ONLY_REQUESTS.status.method = 1029; }, TypeError);
  assert.throws(() => { ALLOWED_METHODS.push(1029); }, TypeError);
});

test('only table entries produce a request, with the exact parameters the audited plugin sends', () => {
  const parse = (name, args, id = 5) => JSON.parse(requestPayload(name, args, id));
  assert.deepEqual(parse('status'), { id: 5, method: 1002, params: {} });
  assert.deepEqual(parse('attributes'), { id: 5, method: 1001, params: {} });
  assert.deepEqual(parse('canvas'), { id: 5, method: 2005, params: {} });
  assert.deepEqual(parse('externalSpool'), { id: 5, method: 1061, params: {} });
  assert.deepEqual(parse('cameraUrl'), { id: 5, method: 1042, params: {} });
  assert.deepEqual(parse('history'), { id: 5, method: 1036, params: {} });
  assert.deepEqual(parse('files', { offset: 40 }), { id: 5, method: 1044, params: { storage_media: 'local', offset: 40, limit: 20 } });
  assert.deepEqual(parse('fileDetail', { filename: 'a b.gcode' }), { id: 5, method: 1046, params: { storage_media: 'local', filename: 'a b.gcode' } });
  for (const name of ['light', 'start', 'pause', 'home', 'capacity', 'toString', 'constructor', '__proto__', 'hasOwnProperty', '', 'STATUS', undefined, 7]) {
    assert.throws(() => requestPayload(name, {}, 1), /not allowed/, String(name));
  }
  for (const id of [1.5, '5', Number.NaN, 2 ** 60, null]) assert.throws(() => requestPayload('status', {}, id), /not allowed/);
});

test('request parameters are checked', () => {
  for (const offset of [-1, 1.5, '0', 100_001, null, undefined, Number.NaN]) assert.throws(() => requestPayload('files', { offset }, 1), /offset/);
  for (const filename of ['', '.', '..', '../x', 'a/b', '/a', 'a\\b', 'a:b', 'a%20b', 'a\u0000b', 'a\nb', 'x'.repeat(241), null, 5, undefined]) {
    assert.throws(() => requestPayload('fileDetail', { filename }, 1), /file name/, JSON.stringify(filename));
  }
  assert.equal(localFileName('Benchy v2 (final).gcode'), 'Benchy v2 (final).gcode');
  assert.equal(localFileName('x'.repeat(240)), 'x'.repeat(240));
});

test('exactly seven commands exist besides the reads, in a table of their own', () => {
  assert.deepEqual([...CONTROL_METHODS].sort(), [1021, 1022, 1023, 1028, 1029, 1030, 1031]);
  assert.deepEqual(Object.keys(CONTROL_REQUESTS).sort(), ['fan', 'light', 'pause', 'resume', 'speed', 'stop', 'temperature']);
  for (const method of CONTROL_METHODS) assert.equal(ALLOWED_METHODS.includes(method), false, `${method} is a command, not a read`);
  // Start, feed, retract, home, move, leveling, vibration, PID, self-check, history delete, update, rename, file delete,
  // time-lapse export, thumbnail, external filament write and the Canvas operations stay out of the page.
  for (const method of [1020, 1024, 1025, 1026, 1027, 1032, 1033, 1034, 1035, 1038, 1039, 1043, 1045, 1047, 1051, 1055, 1057, 1058, 2001, 2002, 2003, 2004]) {
    assert.equal(CONTROL_METHODS.includes(method), false, `method ${method} must not be a command`);
  }
});

test('the command table cannot be changed at run time', () => {
  assert.equal(Object.isFrozen(CONTROL_REQUESTS), true);
  for (const entry of Object.values(CONTROL_REQUESTS)) assert.equal(Object.isFrozen(entry), true);
  assert.throws(() => { CONTROL_REQUESTS.home = { method: 1026, timeoutMs: 1, params: () => ({}) }; }, TypeError);
  assert.throws(() => { CONTROL_REQUESTS.light.method = 1026; }, TypeError);
  assert.throws(() => { CONTROL_METHODS.push(1026); }, TypeError);
});

test('only table entries produce a command, with the exact parameters the audited plugin sends', () => {
  const parse = (name, args, id = 9) => JSON.parse(controlPayload(name, args, id));
  assert.deepEqual(parse('light', { on: true }), { id: 9, method: 1029, params: { power: 1 } });
  assert.deepEqual(parse('light', { on: false }), { id: 9, method: 1029, params: { power: 0 } });
  assert.deepEqual(parse('fan', { fan: 'fan', percent: 50 }), { id: 9, method: 1030, params: { fan: 128 } });
  assert.deepEqual(parse('fan', { fan: 'aux_fan', percent: 100 }), { id: 9, method: 1030, params: { aux_fan: 255 } });
  assert.deepEqual(parse('fan', { fan: 'box_fan', percent: 0 }), { id: 9, method: 1030, params: { box_fan: 0 } });
  assert.deepEqual(parse('fan', { fan: 'fan', percent: 1 }).params, { fan: 3 });
  assert.deepEqual(parse('temperature', { heater: 'extruder', target: 220 }), { id: 9, method: 1028, params: { extruder: 220 } });
  assert.deepEqual(parse('temperature', { heater: 'heater_bed', target: 60 }), { id: 9, method: 1028, params: { heater_bed: 60 } });
  assert.deepEqual(parse('temperature', { heater: 'extruder', target: 300 }).params, { extruder: 300 });
  assert.deepEqual(parse('temperature', { heater: 'heater_bed', target: 0 }).params, { heater_bed: 0 });
  assert.deepEqual(parse('speed', { mode: 3 }), { id: 9, method: 1031, params: { mode: 3 } });
  assert.deepEqual(parse('pause', {}), { id: 9, method: 1021, params: {} });
  assert.deepEqual(parse('resume', {}), { id: 9, method: 1023, params: {} });
  assert.deepEqual(parse('stop', {}), { id: 9, method: 1022, params: {} });
  assert.deepEqual(parse('stop', undefined), { id: 9, method: 1022, params: {} });
  // Only the fields a command knows are forwarded, whatever else the caller passed.
  assert.deepEqual(parse('light', { on: true, power: 0, extra: 'x', method: 1026 }).params, { power: 1 });
  assert.deepEqual(parse('pause', { mode: 3, power: 1 }).params, {});
  for (const name of ['start', 'home', 'move', 'feed', 'retract', 'level', 'rename', 'fans', 'temp', 'toString', 'constructor', '__proto__', 'hasOwnProperty', '', 'LIGHT', undefined, 7, null, {}]) {
    assert.throws(() => controlPayload(name, {}, 1), /not allowed/, String(name));
  }
  for (const id of [1.5, '5', Number.NaN, 2 ** 60, null, undefined]) assert.throws(() => controlPayload('stop', {}, id), /not allowed/);
});

test('command parameters are checked as strictly as the plugin checks them', () => {
  const refused = (name, args, pattern) => assert.throws(() => controlPayload(name, args, 1), pattern, `${name} ${JSON.stringify(args)}`);
  for (const on of [1, 0, 'true', 'on', null, undefined, {}, []]) refused('light', { on }, /light on or off/);
  for (const fan of ['heater_fan', 'controller_fan', '__proto__', 'constructor', 'FAN', '', 5, null, undefined]) refused('fan', { fan, percent: 10 }, /controllable fan/);
  for (const percent of [-1, 101, 50.5, '50', Number.NaN, Number.POSITIVE_INFINITY, null, undefined, [50]]) refused('fan', { fan: 'fan', percent }, /whole number from 0 to 100/);
  for (const heater of ['extruder2', 'ztemperature_sensor', 'bed', 'nozzle', '__proto__', 5, null, undefined]) refused('temperature', { heater, target: 50 }, /controllable heater/);
  for (const target of [-1, 301, 220.5, '220', Number.NaN, null, undefined]) refused('temperature', { heater: 'extruder', target }, /nozzle target must be a whole number from 0 to 300/);
  for (const target of [-1, 111, 60.5, '60', Number.NaN, null, undefined]) refused('temperature', { heater: 'heater_bed', target }, /bed target must be a whole number from 0 to 110/);
  for (const mode of [-1, 4, 1.5, '1', Number.NaN, null, undefined]) refused('speed', { mode }, /speed mode must be 0, 1, 2 or 3/);
});

test('reads and commands never cross', () => {
  for (const name of Object.keys(CONTROL_REQUESTS)) assert.throws(() => requestPayload(name, {}, 1), /not allowed/, `${name} as a read`);
  for (const name of Object.keys(READ_ONLY_REQUESTS)) assert.throws(() => controlPayload(name, {}, 1), /not allowed/, `${name} as a command`);
});

test('topics follow the printer\'s scheme and refuse anything that could widen a subscription', () => {
  assert.deepEqual({ ...topics }, {
    register: 'elegoo/FAKE-SERIAL-0001/api_register',
    registerReply: `elegoo/FAKE-SERIAL-0001/${CLIENT}_req/register_response`,
    request: `elegoo/FAKE-SERIAL-0001/${CLIENT}/api_request`,
    reply: `elegoo/FAKE-SERIAL-0001/${CLIENT}/api_response`,
    status: 'elegoo/FAKE-SERIAL-0001/api_status',
  });
  for (const serial of ['', 'a/b', 'a+b', 'a#b', '+', '#', 'a b', '-x', 'x'.repeat(65), null]) assert.throws(() => topicsFor(serial, CLIENT));
  for (const id of ['', '1_PC_1234', '0cli123456', '0dsh12345', '0dsh1234567', '0dshZZZZZZ', '0dsh12345/', null]) assert.throws(() => topicsFor('SN1', id));
  assert.deepEqual(JSON.parse(registrationPayload(CLIENT)), { client_id: CLIENT, request_id: `${CLIENT}_req` });
});

test('the serial number can be read only from a three-level status topic', () => {
  assert.equal(serialFromStatusTopic('elegoo/ABC-123/api_status'), 'ABC-123');
  for (const topic of ['elegoo/ABC/api_response', 'elegoo/ABC/x/api_status', 'elegoo/api_status', 'other/ABC/api_status', 'elegoo//api_status',
    'elegoo/a b/api_status', 'elegoo/+/api_status', 'elegoo/#/api_status', '', null, 5]) {
    assert.equal(serialFromStatusTopic(topic), null, String(topic));
  }
});

test('incoming messages are sorted into replies, pushes, pongs and registration answers', () => {
  const ctx = { topics, clientId: CLIENT };
  assert.deepEqual(classify(topics.registerReply, { client_id: CLIENT, error: 'ok' }, ctx), { kind: 'registration', error: 'ok' });
  assert.equal(classify(topics.registerReply, { client_id: 'someone-else', error: 'ok' }, ctx).kind, 'ignored');
  assert.equal(classify(topics.registerReply, { client_id: CLIENT }, ctx).kind, 'ignored');
  assert.deepEqual(classify(topics.reply, { id: 7, method: 1002, result: { error_code: 0 } }, ctx), { kind: 'reply', id: 7, method: 1002, result: { error_code: 0 } });
  assert.equal(classify(topics.reply, { id: 7, method: 1002 }, ctx).kind, 'ignored'); // no result
  assert.equal(classify(topics.reply, { id: '7', method: 1002, result: {} }, ctx).kind, 'ignored'); // id must be an integer
  assert.equal(classify(topics.reply, { id: 7, result: {} }, ctx).kind, 'ignored'); // method missing
  assert.equal(classify(topics.reply, { id: 7, method: 1002, result: [] }, ctx).kind, 'ignored');
  assert.equal(classify(topics.reply, { type: 'PONG' }, ctx).kind, 'pong');
  assert.equal(classify(topics.status, { type: 'PONG' }, ctx).kind, 'ignored');
  for (const topic of [topics.status, topics.reply]) {
    assert.deepEqual(classify(topic, { id: 9, method: 6000, result: { extruder: {} } }, ctx), { kind: 'push', method: 6000, id: 9, result: { extruder: {} } });
  }
  assert.equal(classify(topics.status, { id: 9, method: 1002, result: {} }, ctx).kind, 'ignored'); // a reply on the broadcast topic
  assert.equal(classify('elegoo/other/api_status', { id: 1, method: 6000, result: {} }, ctx).kind, 'ignored');
  assert.equal(classify(topics.reply, null, ctx).kind, 'ignored');
});

test('messages that are not JSON objects are dropped', () => {
  const encode = (text) => new TextEncoder().encode(text);
  assert.deepEqual(parseMessage(encode('{"a":1}')), { a: 1 });
  for (const text of ['', 'nope', '[1]', '5', 'null', '"x"', '{"a":', '{'.repeat(100_000)]) assert.equal(parseMessage(encode(text)), null, text.slice(0, 10));
  assert.equal(parseMessage(Uint8Array.of(0xc3, 0x28)), null);
});

test('the camera address is accepted only when it is the printer\'s own plain MJPEG service', () => {
  const ok = (url) => acceptCameraUrl(url, '192.168.1.50');
  assert.equal(ok('http://192.168.1.50:8080/?action=stream'), 'http://192.168.1.50:8080/?action=stream');
  assert.equal(ok('http://192.168.1.50:8080/video'), 'http://192.168.1.50:8080/video');
  for (const url of [
    'https://192.168.1.50:8080/?action=stream', 'http://192.168.1.51:8080/?action=stream', 'http://192.168.1.50:80/?action=stream',
    'http://192.168.1.50/?action=stream', 'http://user:pw@192.168.1.50:8080/', 'http://192.168.1.50:8080/#frag',
    'http://evil.example:8080/', 'http://192.168.1.50:8080/<script>', 'http://192.168.1.50:8080/a b', 'ftp://192.168.1.50:8080/',
    'javascript:alert(1)', 'data:text/html,x', '', 'x'.repeat(400), null, undefined, 5, '//192.168.1.50:8080/', 'http://192.168.1.50.evil.example:8080/',
  ]) assert.equal(ok(url), null, String(url).slice(0, 50));
});

test('error codes have short descriptions', () => {
  assert.equal(describeError(1021), 'the file does not exist (error 1021)');
  assert.equal(describeError(4242), 'the printer returned error 4242');
  assert.equal(describeError('constructor'), 'the printer returned error constructor');
});
