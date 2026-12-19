import test from 'node:test';
import assert from 'node:assert/strict';
import {
  MAX_UNACKED, MqttClient, MqttError, MqttProtocolError, PacketParser, PacketType, encodeConnect, encodeDisconnect, encodePingreq,
  encodePublish, encodePuback, encodeSubscribe, encodeUnsubscribe,
} from '../src/mqtt.js';
import * as server from './sim/mqtt-lite.mjs';

// The simulator's reader is an independent implementation, so each side checks the other.
const readByServer = (bytes) => new server.PacketReader().feed(Buffer.from(bytes));
const bytesOf = (buffer) => new Uint8Array(buffer);

test('CONNECT is encoded so that an independent reader understands it', () => {
  const [packet] = readByServer(encodeConnect({ clientId: '0dsh123456', username: 'elegoo', password: 'SIMCODE1', keepAlive: 30 }));
  assert.equal(packet.type, PacketType.CONNECT);
  assert.equal(packet.protocol, 'MQTT');
  assert.equal(packet.level, 4);
  assert.equal(packet.keepAlive, 30);
  assert.equal(packet.clientId, '0dsh123456');
  assert.equal(packet.username, 'elegoo');
  assert.equal(packet.password, 'SIMCODE1');
  assert.equal(packet.cleanSession, true);
  assert.throws(() => encodeConnect({ clientId: 'x', password: 'p' }), MqttProtocolError);
  assert.throws(() => encodeConnect({ clientId: 'bad\u0000id' }), MqttProtocolError);
});

test('SUBSCRIBE, UNSUBSCRIBE, PUBLISH, PUBACK, PINGREQ and DISCONNECT are encoded correctly', () => {
  const [subscribe] = readByServer(encodeSubscribe(7, [{ topic: 'elegoo/+/api_status', qos: 0 }, { topic: 'a/b', qos: 1 }]));
  assert.deepEqual(subscribe.filters, [{ topic: 'elegoo/+/api_status', qos: 0 }, { topic: 'a/b', qos: 1 }]);
  assert.equal(subscribe.id, 7);
  assert.equal(subscribe.flags, 2);
  const [unsubscribe] = readByServer(encodeUnsubscribe(8, ['a/b']));
  assert.deepEqual(unsubscribe.filters, [{ topic: 'a/b' }]);
  assert.equal(unsubscribe.flags, 2);
  const [qos1] = readByServer(encodePublish('t/x', '{"a":1}', { qos: 1, packetId: 513 }));
  assert.deepEqual([qos1.topic, qos1.qos, qos1.id, qos1.payload.toString()], ['t/x', 1, 513, '{"a":1}']);
  const [qos0] = readByServer(encodePublish('t/y', new Uint8Array([1, 2, 3])));
  assert.deepEqual([qos0.topic, qos0.qos, [...qos0.payload]], ['t/y', 0, [1, 2, 3]]);
  assert.equal(readByServer(encodePuback(9))[0].id, 9);
  assert.deepEqual([...encodePingreq()], [0xc0, 0]);
  assert.deepEqual([...encodeDisconnect()], [0xe0, 0]);
  assert.throws(() => encodePublish('a/+', 'x'), MqttProtocolError);
  assert.throws(() => encodePublish('a/#', 'x'), MqttProtocolError);
  assert.throws(() => encodePublish('a', 'x', { qos: 2, packetId: 1 }), MqttProtocolError);
});

test('the parser decodes what an independent writer produces', () => {
  const parser = new PacketParser();
  const stream = Buffer.concat([
    server.connack(0, 1), server.suback(3, [1, 0, 0x80]), server.unsuback(4), server.puback(5), server.pingresp(),
    server.publish('elegoo/x/api_status', '{"id":1}', { qos: 0 }), server.publish('elegoo/x/reply', 'hello', { qos: 1, id: 77, retain: true }),
  ]);
  const packets = parser.feed(bytesOf(stream));
  assert.equal(packets.length, 7);
  assert.deepEqual(packets[0], { type: PacketType.CONNACK, sessionPresent: true, returnCode: 0 });
  assert.deepEqual(packets[1], { type: PacketType.SUBACK, packetId: 3, codes: [1, 0, 0x80] });
  assert.deepEqual(packets[2], { type: PacketType.UNSUBACK, packetId: 4 });
  assert.deepEqual(packets[3], { type: PacketType.PUBACK, packetId: 5 });
  assert.deepEqual(packets[4], { type: PacketType.PINGRESP });
  assert.equal(packets[5].topic, 'elegoo/x/api_status');
  assert.equal(new TextDecoder().decode(packets[5].payload), '{"id":1}');
  assert.deepEqual([packets[6].qos, packets[6].packetId, packets[6].retain], [1, 77, true]);
});

test('the parser copes with packets split at every byte and with several packets in one chunk', () => {
  const stream = bytesOf(Buffer.concat([server.connack(0), server.publish('a/b', 'x'.repeat(300), { qos: 1, id: 2 }), server.pingresp()]));
  const parser = new PacketParser();
  const seen = [];
  for (const byte of stream) seen.push(...parser.feed(Uint8Array.of(byte)));
  assert.deepEqual(seen.map((p) => p.type), [PacketType.CONNACK, PacketType.PUBLISH, PacketType.PINGRESP]);
  assert.equal(seen[1].payload.length, 300);
  assert.equal(new PacketParser().feed(stream).length, 3);
});

test('remaining lengths at the encoding boundaries round-trip', () => {
  for (const size of [0, 1, 100, 120, 121, 16_370, 16_380, 100_000, 2_097_140]) {
    const wire = encodePublish('t', new Uint8Array(size).fill(7));
    const [packet] = new PacketParser({ maxPacketBytes: 3_000_000 }).feed(wire);
    assert.equal(packet.payload.length, size, `payload of ${size}`);
  }
});

test('an oversized packet is refused from its header, before its body is buffered', () => {
  const parser = new PacketParser({ maxPacketBytes: 1000 });
  // PUBLISH header announcing 1 MiB, followed by nothing at all
  assert.throws(() => parser.feed(Uint8Array.of(0x30, 0x80, 0x80, 0x40)), MqttProtocolError);
});

test('malformed or unexpected packets are protocol errors', () => {
  const feed = (...bytes) => new PacketParser().feed(Uint8Array.from(bytes));
  assert.throws(() => feed(0x30, 0xff, 0xff, 0xff, 0xff, 0x01), /remaining length/); // five length bytes
  assert.throws(() => feed(0x36, 0x03, 0, 1, 0x61), /QoS/); // QoS 3
  assert.throws(() => feed(0x34, 0x05, 0, 1, 0x61, 0, 1), /QoS 2/); // QoS 2
  assert.throws(() => feed(0x30, 0x04, 0, 2, 0xc3, 0x28), /UTF-8/); // invalid UTF-8 in the topic
  assert.throws(() => feed(0x30, 0x03, 0, 9, 0x61), /malformed/); // topic longer than the packet
  assert.throws(() => feed(0x21, 0x02, 0, 0), /CONNACK/); // reserved flag set
  assert.throws(() => feed(0x20, 0x01, 0), /CONNACK/); // too short
  assert.throws(() => feed(0x90, 0x03, 0, 1, 0x03), /SUBACK/); // invalid granted code
  assert.throws(() => feed(0xd0, 0x01, 0), /PINGRESP/);
  assert.throws(() => feed(0x10, 0x00), /unexpected packet/); // a CONNECT from the server
  assert.throws(() => feed(0x50, 0x02, 0, 1), /unexpected packet/); // PUBREC
  assert.throws(() => feed(0xe0, 0x00), /unexpected packet/); // DISCONNECT from the server
});

class FakeSocket {
  sent = [];
  closedWith = [];
  binaryType = '';
  send(bytes) {
    this.sent.push(Uint8Array.from(bytes));
  }
  close(code) {
    this.closedWith.push(code);
  }
  open() {
    this.onopen();
  }
  receive(buffer) {
    this.onmessage({ data: new Uint8Array(buffer).buffer });
  }
}

function connected({ keepAlive = 30 } = {}) {
  const socket = new FakeSocket();
  let now = 1000;
  const client = new MqttClient({ socket, now: () => now });
  const ready = client.start({ clientId: '0dsh000001', username: 'elegoo', password: 'pw', keepAlive });
  socket.open();
  socket.receive(server.connack(0));
  return { socket, client, ready, advance: (ms) => { now += ms; } };
}

test('the client sends CONNECT when the socket opens and resolves on CONNACK 0', async () => {
  const { socket, client, ready } = connected();
  await ready;
  assert.equal(client.state, 'connected');
  assert.equal(socket.binaryType, 'arraybuffer');
  assert.equal(readByServer(socket.sent[0])[0].type, PacketType.CONNECT);
});

test('a refused connection rejects with the broker\'s code and closes', async () => {
  const socket = new FakeSocket();
  const client = new MqttClient({ socket });
  const closed = [];
  client.onclose = (error) => closed.push(error);
  const ready = client.start({ clientId: 'x', username: 'u', password: 'p' });
  socket.open();
  socket.receive(server.connack(5));
  await assert.rejects(ready, (error) => error instanceof MqttError && error.kind === 'refused' && error.code === 5);
  assert.equal(client.state, 'closed');
  assert.equal(closed.length, 1);
  assert.deepEqual(socket.closedWith, [1000]); // browsers only allow 1000 or 3000-4999 from a page
});

test('subscribe and publish at QoS 1 resolve on their acknowledgements', async () => {
  const { socket, client, ready } = connected();
  await ready;
  const subscribed = client.subscribe([{ topic: 'a', qos: 1 }, { topic: 'b/#', qos: 0 }]);
  const subscribe = readByServer(socket.sent.at(-1))[0];
  socket.receive(server.suback(subscribe.id, [1, 0]));
  assert.deepEqual(await subscribed, [1, 0]);
  const published = client.publish('t', '{}', 1);
  const publish = readByServer(socket.sent.at(-1))[0];
  assert.equal(publish.qos, 1);
  socket.receive(server.puback(publish.id));
  assert.equal(await published, true);
  assert.equal(await client.publish('t', '{}', 0), true); // QoS 0 resolves at once
  const unsubscribed = client.unsubscribe(['a']);
  socket.receive(server.unsuback(readByServer(socket.sent.at(-1))[0].id));
  assert.equal(await unsubscribed, true);
});

test('incoming QoS 1 messages are acknowledged and delivered; retained and duplicate flags are passed on', async () => {
  const { socket, client, ready } = connected();
  await ready;
  const got = [];
  client.onmessage = (message) => got.push(message);
  socket.receive(server.publish('x/y', '{"a":1}', { qos: 1, id: 42, retain: true }));
  socket.receive(server.publish('x/z', 'q0'));
  assert.equal(readByServer(socket.sent.at(-1))[0].id, 42);
  assert.deepEqual(got.map((m) => [m.topic, m.qos, m.retain]), [['x/y', 1, true], ['x/z', 0, false]]);
});

test('a text frame, a malformed packet or an unexpected PUBLISH ends the session with a protocol error', async () => {
  for (const act of [
    (s) => s.onmessage({ data: 'text' }),
    (s) => s.receive(Uint8Array.of(0x36, 0x03, 0, 1, 0x61)),
    (s) => s.receive(Uint8Array.of(0x50, 0x02, 0, 1)),
  ]) {
    const { socket, client, ready } = connected();
    await ready;
    const errors = [];
    client.onclose = (error) => errors.push(error);
    act(socket);
    assert.equal(client.state, 'closed');
    assert.equal(errors[0].kind, 'protocol');
  }
  const socket = new FakeSocket();
  const client = new MqttClient({ socket });
  const ready = client.start({ clientId: 'x' });
  socket.open();
  socket.receive(server.publish('a', 'b')); // a PUBLISH before CONNACK
  await assert.rejects(ready, (error) => error.kind === 'protocol');
});

test('keepalive: PINGREQ after half the period of silence, and a failure when it is not answered', async () => {
  const { socket, client, ready, advance } = connected({ keepAlive: 30 });
  await ready;
  client.tick();
  assert.equal(socket.sent.length, 1); // nothing yet
  advance(15_000);
  client.tick();
  assert.deepEqual([...socket.sent.at(-1)], [0xc0, 0]);
  const count = socket.sent.length;
  client.tick();
  assert.equal(socket.sent.length, count); // no second PINGREQ while one is outstanding
  socket.receive(server.pingresp());
  advance(16_000);
  client.tick();
  assert.deepEqual([...socket.sent.at(-1)], [0xc0, 0]);
  const errors = [];
  client.onclose = (error) => errors.push(error);
  advance(31_000);
  client.tick();
  assert.equal(errors[0].kind, 'timeout');
});

test('a QoS 1 publish is written exactly once and never retransmitted, however long no PUBACK comes', async () => {
  const { socket, client, ready, advance } = connected({ keepAlive: 30 });
  await ready;
  client.publish('t', '{"id":1,"method":1029,"params":{"power":1}}', 1).catch(() => {});
  const written = () => socket.sent.filter((bytes) => bytes[0] >> 4 === PacketType.PUBLISH);
  assert.equal(written().length, 1);
  for (let step = 0; step < 40; step += 1) {
    advance(1000);
    client.tick();
    socket.receive(server.pingresp());
  }
  assert.equal(written().length, 1, 'no retransmission, with or without the DUP flag');
  const second = connected({ keepAlive: 30 });
  await second.ready;
  const late = second.client.publish('t', 'x', 1);
  const id = readByServer(second.socket.sent.at(-1))[0].id;
  second.advance(120_000);
  second.socket.receive(server.puback(id));
  assert.equal(await late, true, 'a late acknowledgment still resolves it, and sends nothing');
  assert.equal(second.socket.sent.filter((bytes) => bytes[0] >> 4 === PacketType.PUBLISH).length, 1);
});

test('disconnect sends DISCONNECT once and closes the socket cleanly', async () => {
  const { socket, client, ready } = connected();
  await ready;
  const closed = [];
  client.onclose = (error) => closed.push(error);
  client.disconnect();
  client.disconnect();
  assert.deepEqual([...socket.sent.at(-1)], [0xe0, 0]);
  assert.equal(socket.sent.filter((bytes) => bytes[0] === 0xe0).length, 1);
  assert.deepEqual(socket.closedWith, [1000]);
  assert.equal(closed.length, 1);
  assert.equal(closed[0].local, true);
  assert.throws(() => client.publish('t', 'x', 0), MqttError);
});

test('pending operations reject when the connection closes, and unacknowledged publishes are bounded', async () => {
  const { socket, client, ready } = connected();
  await ready;
  const pending = client.subscribe([{ topic: 'a', qos: 0 }]);
  socket.onclose({ code: 1006 });
  await assert.rejects(pending, (error) => error.kind === 'closed' && error.code === 1006);

  const second = connected();
  await second.ready;
  for (let i = 0; i < MAX_UNACKED; i += 1) second.client.publish('t', 'x', 1).catch(() => {});
  assert.throws(() => second.client.publish('t', 'x', 1), (error) => error.kind === 'overflow');
});

test('a write failure closes the client instead of throwing into the caller\'s timer', async () => {
  const { socket, client, ready } = connected();
  await ready;
  socket.send = () => { throw new Error('boom'); };
  const closed = [];
  client.onclose = (error) => closed.push(error);
  client.publish('t', 'x', 0).catch(() => {});
  assert.equal(client.state, 'closed');
  assert.equal(closed[0].kind, 'closed');
});
