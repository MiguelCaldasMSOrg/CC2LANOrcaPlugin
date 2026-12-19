// Server-side MQTT 3.1.1 packet reading and writing for the printer simulator. Test infrastructure,
// written independently of the dashboard's own codec.

export const T = {
  CONNECT: 1, CONNACK: 2, PUBLISH: 3, PUBACK: 4, SUBSCRIBE: 8, SUBACK: 9,
  UNSUBSCRIBE: 10, UNSUBACK: 11, PINGREQ: 12, PINGRESP: 13, DISCONNECT: 14,
};

function varint(n) {
  const out = [];
  do {
    let digit = n % 128;
    n = Math.floor(n / 128);
    if (n > 0) digit |= 0x80;
    out.push(digit);
  } while (n > 0);
  return Buffer.from(out);
}

function str(s) {
  const b = Buffer.from(s, 'utf8');
  const head = Buffer.alloc(2);
  head.writeUInt16BE(b.length, 0);
  return Buffer.concat([head, b]);
}

export function packet(firstByte, body = Buffer.alloc(0)) {
  return Buffer.concat([Buffer.from([firstByte]), varint(body.length), body]);
}

export const connack = (code, sessionPresent = 0) => packet(0x20, Buffer.from([sessionPresent, code]));
export const suback = (id, codes) => packet(0x90, Buffer.concat([Buffer.from([id >> 8, id & 255]), Buffer.from(codes)]));
export const unsuback = (id) => packet(0xb0, Buffer.from([id >> 8, id & 255]));
export const puback = (id) => packet(0x40, Buffer.from([id >> 8, id & 255]));
export const pingresp = () => packet(0xd0);

export function publish(topic, payload, { qos = 0, id = 0, retain = false, dup = false } = {}) {
  const parts = [str(topic)];
  if (qos > 0) parts.push(Buffer.from([id >> 8, id & 255]));
  parts.push(Buffer.isBuffer(payload) ? payload : Buffer.from(payload, 'utf8'));
  return packet(0x30 | (dup ? 8 : 0) | (qos << 1) | (retain ? 1 : 0), Buffer.concat(parts));
}

// Splits a byte stream into packets. `feed` returns every complete packet; partial data is kept.
export class PacketReader {
  #buffer = Buffer.alloc(0);

  feed(chunk) {
    this.#buffer = Buffer.concat([this.#buffer, chunk]);
    const packets = [];
    for (;;) {
      const buf = this.#buffer;
      if (buf.length < 2) break;
      let length = 0;
      let multiplier = 1;
      let index = 1;
      let complete = false;
      for (;;) {
        if (index >= buf.length) break;
        const digit = buf[index];
        index += 1;
        length += (digit & 127) * multiplier;
        multiplier *= 128;
        if ((digit & 128) === 0) {
          complete = true;
          break;
        }
        if (index > 4) throw new Error('malformed remaining length');
      }
      if (!complete || buf.length < index + length) break;
      packets.push(parse(buf[0], buf.subarray(index, index + length)));
      this.#buffer = buf.subarray(index + length);
    }
    return packets;
  }
}

function readString(body, offset) {
  const length = body.readUInt16BE(offset);
  return [body.toString('utf8', offset + 2, offset + 2 + length), offset + 2 + length];
}

function parse(first, body) {
  const type = first >> 4;
  const flags = first & 15;
  if (type === T.CONNECT) {
    let [protocol, o] = readString(body, 0);
    const level = body[o];
    const connectFlags = body[o + 1];
    const keepAlive = body.readUInt16BE(o + 2);
    o += 4;
    let clientId;
    [clientId, o] = readString(body, o);
    const will = (connectFlags & 4) !== 0;
    if (will) {
      let topic;
      [topic, o] = readString(body, o);
      const len = body.readUInt16BE(o);
      o += 2 + len;
    }
    let username = null;
    let password = null;
    if (connectFlags & 0x80) [username, o] = readString(body, o);
    if (connectFlags & 0x40) [password, o] = readString(body, o);
    return { type, protocol, level, connectFlags, keepAlive, clientId, username, password, cleanSession: (connectFlags & 2) !== 0 };
  }
  if (type === T.PUBLISH) {
    const qos = (flags >> 1) & 3;
    let [topic, o] = readString(body, 0);
    let id = 0;
    if (qos > 0) {
      id = body.readUInt16BE(o);
      o += 2;
    }
    return { type, qos, retain: (flags & 1) !== 0, dup: (flags & 8) !== 0, topic, id, payload: body.subarray(o) };
  }
  if (type === T.SUBSCRIBE || type === T.UNSUBSCRIBE) {
    const id = body.readUInt16BE(0);
    let o = 2;
    const filters = [];
    while (o < body.length) {
      let topic;
      [topic, o] = readString(body, o);
      if (type === T.SUBSCRIBE) {
        filters.push({ topic, qos: body[o] });
        o += 1;
      } else {
        filters.push({ topic });
      }
    }
    return { type, flags, id, filters };
  }
  if (type === T.PUBACK) return { type, id: body.readUInt16BE(0) };
  return { type, flags };
}

export function topicMatches(filter, topic) {
  const f = filter.split('/');
  const t = topic.split('/');
  for (let i = 0; i < f.length; i += 1) {
    if (f[i] === '#') return true;
    if (i >= t.length) return false;
    if (f[i] !== '+' && f[i] !== t[i]) return false;
  }
  return f.length === t.length;
}
