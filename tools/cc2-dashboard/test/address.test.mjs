import test from 'node:test';
import assert from 'node:assert/strict';
import { parseAccessCode, parsePrinterAddress, parseSerial } from '../src/address.js';

const bad = (text) => assert.equal(parsePrinterAddress(text).ok, false, `${JSON.stringify(text)} must be refused`);
const good = (text, expected = text.trim()) => assert.deepEqual(parsePrinterAddress(text), { ok: true, address: expected });

test('private IPv4 addresses are accepted, with whitespace trimmed', () => {
  good('192.168.1.50');
  good('192.168.0.0');
  good('192.168.255.255');
  good('10.0.0.1');
  good('10.255.255.254');
  good('172.16.0.1');
  good('172.31.255.254');
  good('  192.168.1.50\t');
});

test('every other kind of address is refused', () => {
  for (const text of [
    '', ' ', 'printer.local', 'localhost', '127.0.0.1', '127.77.0.1', '0.0.0.0', '8.8.8.8', '1.1.1.1', '169.254.1.1',
    '100.64.0.1', '172.15.255.255', '172.32.0.1', '192.167.1.1', '192.169.1.1', '11.0.0.1', '9.255.255.255',
    '192.168.1', '192.168.1.1.1', '192.168.1.256', '192.168.1.-1', '192.168.01.1', '192.168.1.050', '010.0.0.1',
    '192.168.1.1:80', 'http://192.168.1.1', '192.168.1.1/24', '192.168.1.1.', '.192.168.1.1', '192.168..1',
    '0xC0.0xA8.0x01.0x01', '0300.0250.01.01', '3232235777', '192.168.1.1 192.168.1.2', '192,168,1,1', '::1',
    'fe80::1', '::ffff:192.168.1.1', '[192.168.1.1]', '\u0661\u0669\u0662.168.1.1', '192.168.1.1\u0000',
  ]) bad(text);
  for (const value of [undefined, null, 5, {}, [], true]) assert.equal(parsePrinterAddress(value).ok, false);
});

test('the access code is 1 to 64 printable ASCII characters without spaces', () => {
  assert.equal(parseAccessCode('a').ok, true);
  assert.equal(parseAccessCode('Ab3dEf!~').ok, true);
  assert.equal(parseAccessCode('x'.repeat(64)).ok, true);
  for (const value of ['', 'x'.repeat(65), 'with space', 'tab\t', 'line\n', 'caf\u00e9', '\u0000', ' ', undefined, 12]) {
    assert.equal(parseAccessCode(value).ok, false, JSON.stringify(value));
  }
});

test('the serial number may be empty, or follow the plugin pattern', () => {
  assert.deepEqual(parseSerial(''), { ok: true, serial: '' });
  assert.deepEqual(parseSerial('  '), { ok: true, serial: '' });
  assert.deepEqual(parseSerial(' AB-12_c.d '), { ok: true, serial: 'AB-12_c.d' });
  for (const value of ['-leading', '.dot', 'a b', 'a/b', 'a+b', 'a#b', 'a\u0000b', 'x'.repeat(65), 'caf\u00e9', 7, null]) {
    assert.equal(parseSerial(value).ok, false, JSON.stringify(value));
  }
});
