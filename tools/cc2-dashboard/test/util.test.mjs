import test from 'node:test';
import assert from 'node:assert/strict';
import {
  DASH, cleanText, formatAge, formatBytes, formatDuration, formatTemperature, formatUtc, isPlainObject, mergeDelta, randomHex,
  toHexColor, toInt, toNumber, toSwitch,
} from '../src/util.js';

test('cleanText drops control, format, separator and private characters, and bounds the length', () => {
  assert.equal(cleanText('Benchy.gcode'), 'Benchy.gcode');
  assert.equal(cleanText('a\u0000b\u0007c\u001bd\u007fe'), 'abcde');
  assert.equal(cleanText('gcode\u202Egpj.exe'), 'gcodegpj.exe'); // right-to-left override removed
  assert.equal(cleanText('a\u200Bb\u200Dc\uFEFFd\u2066e'), 'abcde'); // zero-width and isolate marks removed
  assert.equal(cleanText('a\u2028b\u2029c'), 'abc');
  assert.equal(cleanText('a\u00A0b\u2003c'), 'abc'); // only the ordinary space survives
  assert.equal(cleanText('a b'), 'a b');
  assert.equal(cleanText('lone\uD800surrogate'), 'lonesurrogate');
  assert.equal(cleanText('private\uE000use'), 'privateuse');
  assert.equal(cleanText('caf\u00e9 \u{1F600}'), 'caf\u00e9 \u{1F600}');
  assert.equal(cleanText('x'.repeat(1000), 10), 'x'.repeat(10));
  assert.equal(cleanText('\u{1F600}'.repeat(50), 5), '\u{1F600}'.repeat(5));
  for (const value of [undefined, null, 5, {}, ['a']]) assert.equal(cleanText(value), '');
});

test('number guards accept only what is in range', () => {
  assert.equal(toInt(5, 0, 10), 5);
  assert.equal(toInt(5.5, 0, 10), null);
  assert.equal(toInt('5', 0, 10), null);
  assert.equal(toInt(11, 0, 10), null);
  assert.equal(toInt(Number.NaN, 0, 10), null);
  assert.equal(toNumber(5.5, 0, 10), 5.5);
  assert.equal(toNumber(Infinity, 0, Infinity), null);
  assert.equal(toNumber(Number.NaN, 0, 10), null);
  assert.equal(toNumber(1e12, 0, 1e9), null);
  assert.equal(toSwitch(1), true);
  assert.equal(toSwitch(0), false);
  assert.equal(toSwitch(true), true);
  assert.equal(toSwitch(2), null);
  assert.equal(toSwitch('1'), null);
});

test('colours must be #RRGGBB (or 0xRRGGBB) before they are used', () => {
  assert.equal(toHexColor('#ff00aa'), '#FF00AA');
  assert.equal(toHexColor('0x00FF00'), '#00FF00');
  for (const value of ['#fff', 'red', 'javascript:alert(1)', '#GGGGGG', '#ff00aa;background:url(x)', '', null, 12]) {
    assert.equal(toHexColor(value), null, JSON.stringify(value));
  }
});

test('mergeDelta merges objects, replaces arrays and scalars, and never reaches the prototype', () => {
  const base = { a: { b: 1, c: 2 }, list: [1, 2], keep: 'x', exception: { exception_code: { 109: { time: 1 } } } };
  mergeDelta(base, { a: { b: 9 }, list: [3], added: { deep: { er: 1 } }, exception: { exception_code: {} } });
  assert.deepEqual(base, { a: { b: 9, c: 2 }, list: [3], keep: 'x', added: { deep: { er: 1 } }, exception: { exception_code: {} } });

  const hostile = JSON.parse('{"__proto__":{"polluted":true},"constructor":{"prototype":{"polluted":true}},"a":{"__proto__":{"polluted":true}}}');
  const target = { a: {} };
  mergeDelta(target, hostile);
  assert.equal({}.polluted, undefined);
  assert.equal(target.a.polluted, undefined);
  assert.equal(Object.getPrototypeOf(target), Object.prototype);

  let deep = {};
  const root = deep;
  for (let i = 0; i < 100; i += 1) deep = deep.n = {};
  mergeDelta({}, root);
  mergeDelta({}, 'not an object');
  mergeDelta('not an object', {});
  assert.equal(isPlainObject([]), false);
});

test('mergeDelta bounds the amount of work for a huge delta', () => {
  const big = {};
  for (let i = 0; i < 20_000; i += 1) big[`k${i}`] = i;
  const target = {};
  mergeDelta(target, big);
  assert.ok(Object.keys(target).length <= 4001);
});

test('durations, sizes, temperatures, ages and printer clock times are formatted, and nonsense becomes a dash', () => {
  assert.equal(formatDuration(0), '0s');
  assert.equal(formatDuration(59), '59s');
  assert.equal(formatDuration(61), '1min 01s');
  assert.equal(formatDuration(3600), '1h 00min');
  assert.equal(formatDuration(4746), '1h 19min');
  assert.equal(formatDuration(90_000), '1d 1h');
  for (const value of [-1, Number.NaN, Infinity, 1e12, '5', null, undefined]) assert.equal(formatDuration(value), DASH);
  assert.equal(formatBytes(0), '0B');
  assert.equal(formatBytes(1023), '1023B');
  assert.equal(formatBytes(511_647_744), '488MiB');
  assert.equal(formatBytes(18_276_352), '17.4MiB');
  assert.equal(formatBytes(2 ** 60), DASH);
  assert.equal(formatBytes(-1), DASH);
  assert.equal(formatTemperature(25), '25\u00B0C');
  assert.equal(formatTemperature(219.64), '219.6\u00B0C');
  assert.equal(formatTemperature(Number.NaN), DASH);
  assert.equal(formatAge(500), 'just now');
  assert.equal(formatAge(5000), '5s ago');
  assert.equal(formatAge(125_000), '2min ago');
  assert.equal(formatAge(3_900_000), '1h 5min ago');
  assert.equal(formatAge(-5), DASH);
  assert.equal(formatUtc(1_700_000_000), '2023-11-14 22:13 UTC');
  assert.equal(formatUtc(-1), DASH);
  assert.equal(formatUtc(1e15), DASH);
  assert.equal(formatUtc('x'), DASH);
});

test('randomHex gives the requested number of hexadecimal digits', () => {
  const fill = (bytes) => bytes.fill(0xab);
  assert.equal(randomHex(6, fill), 'ababab');
  assert.equal(randomHex(5, fill), 'ababa');
});
