// A minimal MQTT 3.1.1 codec and client for use over a WebSocket (binary frames, subprotocol "mqtt").
// Packets: CONNECT, CONNACK, SUBSCRIBE, SUBACK, UNSUBSCRIBE, UNSUBACK, PUBLISH (QoS 0 and 1), PUBACK,
// PINGREQ, PINGRESP, DISCONNECT. Anything else from the server is a protocol error.

export const PacketType = Object.freeze({
  CONNECT: 1, CONNACK: 2, PUBLISH: 3, PUBACK: 4, SUBSCRIBE: 8, SUBACK: 9,
  UNSUBSCRIBE: 10, UNSUBACK: 11, PINGREQ: 12, PINGRESP: 13, DISCONNECT: 14,
});

export const DEFAULT_MAX_PACKET_BYTES = 4 * 1024 * 1024;
export const MAX_UNACKED = 10;

export class MqttProtocolError extends Error {
  constructor(message) {
    super(message);
    this.name = 'MqttProtocolError';
  }
}

const encoder = new TextEncoder();
const decoder = new TextDecoder('utf-8', { fatal: true });

function utf8String(text) {
  const bytes = encoder.encode(text);
  if (bytes.length > 65_535 || text.includes('\u0000')) throw new MqttProtocolError('invalid MQTT string');
  const out = new Uint8Array(2 + bytes.length);
  out[0] = bytes.length >> 8;
  out[1] = bytes.length & 255;
  out.set(bytes, 2);
  return out;
}

function remainingLength(length) {
  if (length < 0 || length > 268_435_455) throw new MqttProtocolError('packet too large');
  const out = [];
  let value = length;
  do {
    let digit = value % 128;
    value = Math.floor(value / 128);
    if (value > 0) digit |= 0x80;
    out.push(digit);
  } while (value > 0);
  return Uint8Array.from(out);
}

function concat(parts) {
  const total = parts.reduce((sum, part) => sum + part.length, 0);
  const out = new Uint8Array(total);
  let offset = 0;
  for (const part of parts) {
    out.set(part, offset);
    offset += part.length;
  }
  return out;
}

function frame(firstByte, parts) {
  const body = concat(parts);
  return concat([Uint8Array.of(firstByte), remainingLength(body.length), body]);
}

const idBytes = (id) => Uint8Array.of(id >> 8, id & 255);

export function encodeConnect({ clientId, username, password, keepAlive = 30, cleanSession = true }) {
  if (password !== undefined && username === undefined) throw new MqttProtocolError('password needs a user name');
  const flags = (username !== undefined ? 0x80 : 0) | (password !== undefined ? 0x40 : 0) | (cleanSession ? 0x02 : 0);
  const parts = [utf8String('MQTT'), Uint8Array.of(4, flags, keepAlive >> 8, keepAlive & 255), utf8String(clientId)];
  if (username !== undefined) parts.push(utf8String(username));
  if (password !== undefined) parts.push(utf8String(password));
  return frame(0x10, parts);
}

export function encodeSubscribe(packetId, filters) {
  const parts = [idBytes(packetId)];
  for (const { topic, qos } of filters) parts.push(utf8String(topic), Uint8Array.of(qos));
  return frame(0x82, parts);
}

export function encodeUnsubscribe(packetId, topics) {
  return frame(0xa2, [idBytes(packetId), ...topics.map(utf8String)]);
}

export function encodePublish(topic, payload, { qos = 0, packetId = 0, retain = false } = {}) {
  if (/[+#]/.test(topic)) throw new MqttProtocolError('wildcards are not allowed in a topic name');
  if (qos !== 0 && qos !== 1) throw new MqttProtocolError('only QoS 0 and 1 are supported');
  const body = typeof payload === 'string' ? encoder.encode(payload) : payload;
  const parts = [utf8String(topic)];
  if (qos > 0) parts.push(idBytes(packetId));
  parts.push(body);
  return frame(0x30 | (qos << 1) | (retain ? 1 : 0), parts);
}

export const encodePuback = (packetId) => frame(0x40, [idBytes(packetId)]);
export const encodePingreq = () => Uint8Array.of(0xc0, 0);
export const encodeDisconnect = () => Uint8Array.of(0xe0, 0);

// Splits a byte stream into decoded packets. Data may arrive in pieces, or several packets at once.
export class PacketParser {
  #buffer = new Uint8Array(0);
  #max;

  constructor({ maxPacketBytes = DEFAULT_MAX_PACKET_BYTES } = {}) {
    this.#max = maxPacketBytes;
  }

  feed(chunk) {
    this.#buffer = this.#buffer.length === 0 ? chunk : concat([this.#buffer, chunk]);
    const packets = [];
    for (;;) {
      const buf = this.#buffer;
      if (buf.length < 2) break;
      let length = 0;
      let multiplier = 1;
      let index = 1;
      let complete = false;
      while (index < buf.length && index <= 4) {
        const digit = buf[index];
        index += 1;
        length += (digit & 127) * multiplier;
        multiplier *= 128;
        if ((digit & 128) === 0) {
          complete = true;
          break;
        }
      }
      if (!complete) {
        if (index > 4) throw new MqttProtocolError('malformed remaining length');
        break;
      }
      if (length > this.#max) throw new MqttProtocolError('packet too large');
      const total = index + length;
      if (buf.length < total) break;
      packets.push(decode(buf[0], buf.subarray(index, total)));
      this.#buffer = buf.subarray(total);
    }
    return packets;
  }
}

function decode(first, body) {
  const type = first >> 4;
  const flags = first & 15;
  const view = new DataView(body.buffer, body.byteOffset, body.byteLength);
  switch (type) {
    case PacketType.CONNACK:
      if (flags !== 0 || body.length !== 2) throw new MqttProtocolError('malformed CONNACK');
      return { type, sessionPresent: (body[0] & 1) === 1, returnCode: body[1] };
    case PacketType.PUBLISH: {
      const qos = (flags >> 1) & 3;
      if (qos === 3) throw new MqttProtocolError('invalid QoS');
      if (qos === 2) throw new MqttProtocolError('QoS 2 is not supported');
      if (body.length < 2) throw new MqttProtocolError('malformed PUBLISH');
      const topicLength = view.getUint16(0);
      let offset = 2 + topicLength;
      if (offset > body.length) throw new MqttProtocolError('malformed PUBLISH');
      let topic;
      try {
        topic = decoder.decode(body.subarray(2, offset));
      } catch {
        throw new MqttProtocolError('topic is not valid UTF-8');
      }
      let packetId = 0;
      if (qos > 0) {
        if (offset + 2 > body.length) throw new MqttProtocolError('malformed PUBLISH');
        packetId = view.getUint16(offset);
        offset += 2;
      }
      return { type, qos, retain: (flags & 1) === 1, dup: (flags & 8) !== 0, topic, packetId, payload: body.slice(offset) };
    }
    case PacketType.PUBACK:
    case PacketType.UNSUBACK:
      if (flags !== 0 || body.length !== 2) throw new MqttProtocolError('malformed acknowledgement');
      return { type, packetId: view.getUint16(0) };
    case PacketType.SUBACK: {
      if (flags !== 0 || body.length < 3) throw new MqttProtocolError('malformed SUBACK');
      const codes = Array.from(body.subarray(2));
      if (codes.some((code) => code > 2 && code !== 0x80)) throw new MqttProtocolError('invalid SUBACK code');
      return { type, packetId: view.getUint16(0), codes };
    }
    case PacketType.PINGRESP:
      if (flags !== 0 || body.length !== 0) throw new MqttProtocolError('malformed PINGRESP');
      return { type };
    default:
      throw new MqttProtocolError(`unexpected packet type ${type} from the server`);
  }
}

export class MqttError extends Error {
  constructor(kind, message, detail = {}) {
    super(message);
    this.name = 'MqttError';
    this.kind = kind; // 'refused' | 'closed' | 'protocol' | 'timeout' | 'overflow'
    Object.assign(this, detail);
  }
}

// The client owns one WebSocket-like object: { send(bytes), close(code), onopen, onmessage, onerror, onclose, binaryType }.
export class MqttClient {
  #socket;
  #now;
  #parser = new PacketParser();
  #state = 'connecting';
  #keepAlive = 30;
  #nextId = 1;
  #pending = new Map(); // packet id -> { resolve, reject, kind }
  #connect = null;
  #lastSent = 0;
  #pingSentAt = 0;
  onmessage = () => {};
  onclose = () => {};

  constructor({ socket, now = () => Date.now() }) {
    this.#socket = socket;
    this.#now = now;
  }

  get state() {
    return this.#state;
  }

  // Resolves when the broker accepts the connection (CONNACK 0).
  start({ clientId, username, password, keepAlive = 30 }) {
    this.#keepAlive = keepAlive;
    const socket = this.#socket;
    socket.binaryType = 'arraybuffer';
    socket.onopen = () => {
      this.#state = 'handshake';
      this.#write(encodeConnect({ clientId, username, password, keepAlive }));
    };
    socket.onmessage = (event) => this.#receive(event.data);
    socket.onerror = () => {};
    socket.onclose = (event) => this.#shutdown(new MqttError('closed', 'The connection was closed.', { code: event?.code ?? 0 }));
    return new Promise((resolve, reject) => {
      this.#connect = { resolve, reject };
    });
  }

  #write(bytes) {
    try {
      this.#socket.send(bytes);
      this.#lastSent = this.#now();
    } catch {
      this.#shutdown(new MqttError('closed', 'The connection could not be written to.'));
    }
  }

  #receive(data) {
    if (this.#state === 'closed') return;
    if (!(data instanceof ArrayBuffer)) {
      this.#fail(new MqttError('protocol', 'The printer sent a text frame instead of MQTT data.'));
      return;
    }
    let packets;
    try {
      packets = this.#parser.feed(new Uint8Array(data));
    } catch (error) {
      this.#fail(new MqttError('protocol', error.message));
      return;
    }
    for (const packet of packets) {
      if (this.#state === 'closed') return;
      this.#handle(packet);
    }
  }

  #handle(packet) {
    switch (packet.type) {
      case PacketType.CONNACK:
        if (this.#state !== 'handshake' || !this.#connect) {
          this.#fail(new MqttError('protocol', 'Unexpected CONNACK.'));
        } else if (packet.returnCode === 0) {
          this.#state = 'connected';
          const { resolve } = this.#connect;
          this.#connect = null;
          resolve();
        } else {
          this.#fail(new MqttError('refused', 'The broker refused the connection.', { code: packet.returnCode }));
        }
        break;
      case PacketType.PINGRESP:
        this.#pingSentAt = 0;
        break;
      case PacketType.PUBACK:
      case PacketType.SUBACK:
      case PacketType.UNSUBACK: {
        const wanted = { [PacketType.PUBACK]: 'publish', [PacketType.SUBACK]: 'subscribe', [PacketType.UNSUBACK]: 'unsubscribe' }[packet.type];
        const entry = this.#pending.get(packet.packetId);
        if (!entry || entry.kind !== wanted) break;
        this.#pending.delete(packet.packetId);
        entry.resolve(packet.codes ?? true);
        break;
      }
      case PacketType.PUBLISH:
        if (this.#state !== 'connected') {
          this.#fail(new MqttError('protocol', 'Unexpected PUBLISH.'));
          break;
        }
        if (packet.qos === 1) this.#write(encodePuback(packet.packetId));
        this.onmessage({ topic: packet.topic, payload: packet.payload, qos: packet.qos, retain: packet.retain, dup: packet.dup });
        break;
      default:
        this.#fail(new MqttError('protocol', 'Unexpected packet.'));
    }
  }

  #allocate(kind) {
    if (this.#pending.size >= MAX_UNACKED) throw new MqttError('overflow', 'The printer stopped acknowledging MQTT messages.');
    for (let i = 0; i < 65_535; i += 1) {
      const id = this.#nextId;
      this.#nextId = this.#nextId === 65_535 ? 1 : this.#nextId + 1;
      if (!this.#pending.has(id)) return { id, promise: new Promise((resolve, reject) => this.#pending.set(id, { resolve, reject, kind })) };
    }
    throw new MqttError('overflow', 'No free packet id.');
  }

  #ensureConnected() {
    if (this.#state !== 'connected') throw new MqttError('closed', 'Not connected.');
  }

  subscribe(filters) {
    this.#ensureConnected();
    const { id, promise } = this.#allocate('subscribe');
    this.#write(encodeSubscribe(id, filters));
    return promise;
  }

  unsubscribe(topics) {
    this.#ensureConnected();
    const { id, promise } = this.#allocate('unsubscribe');
    this.#write(encodeUnsubscribe(id, topics));
    return promise;
  }

  // QoS 0 resolves once written; QoS 1 resolves when the broker acknowledges it.
  publish(topic, payload, qos = 0) {
    this.#ensureConnected();
    if (qos === 0) {
      this.#write(encodePublish(topic, payload, { qos: 0 }));
      return Promise.resolve(true);
    }
    const { id, promise } = this.#allocate('publish');
    this.#write(encodePublish(topic, payload, { qos: 1, packetId: id }));
    return promise;
  }

  // Sends PINGREQ when nothing was sent for half the keepalive period; reports a missing PINGRESP.
  tick() {
    if (this.#state !== 'connected') return;
    const now = this.#now();
    if (this.#pingSentAt !== 0 && now - this.#pingSentAt > this.#keepAlive * 1000) {
      this.#fail(new MqttError('timeout', 'The broker did not answer a ping.'));
    } else if (this.#pingSentAt === 0 && now - this.#lastSent >= this.#keepAlive * 500) {
      this.#pingSentAt = now;
      this.#write(encodePingreq());
    }
  }

  // A clean goodbye: DISCONNECT, then close the socket. Safe to call more than once.
  disconnect() {
    if (this.#state === 'closed') return;
    if (this.#state === 'connected') {
      try {
        this.#socket.send(encodeDisconnect());
      } catch {
        // the socket is already gone
      }
    }
    this.#shutdown(new MqttError('closed', 'Disconnected.', { local: true }), 1000);
  }

  // Browsers only allow close codes 1000 and 3000-4999 from a page.
  #fail(error) {
    this.#shutdown(error, 1000);
  }

  #shutdown(error, closeCode) {
    if (this.#state === 'closed') return;
    this.#state = 'closed';
    if (closeCode !== undefined) {
      try {
        this.#socket.close(closeCode);
      } catch {
        // already closed
      }
    }
    this.#socket.onopen = null;
    this.#socket.onmessage = null;
    this.#socket.onerror = null;
    this.#socket.onclose = null;
    if (this.#connect) {
      this.#connect.reject(error);
      this.#connect = null;
    }
    for (const entry of this.#pending.values()) entry.reject(error);
    this.#pending.clear();
    this.onclose(error);
  }
}
