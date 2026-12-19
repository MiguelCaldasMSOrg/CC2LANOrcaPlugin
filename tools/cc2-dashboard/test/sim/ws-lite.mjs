// A minimal server-side WebSocket (RFC 6455) for the printer simulator. It is test infrastructure,
// written independently of the dashboard's own code so that the two can disagree.
import { createHash } from 'node:crypto';

const GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11';
const MAX_MESSAGE = 8 * 1024 * 1024;

export function acceptKey(key) {
  return createHash('sha1').update(key + GUID).digest('base64');
}

export function upgrade(req, socket, { subprotocols = [] } = {}) {
  const key = req.headers['sec-websocket-key'];
  if (req.headers.upgrade?.toLowerCase() !== 'websocket' || !key) {
    socket.end('HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n');
    return null;
  }
  const offered = String(req.headers['sec-websocket-protocol'] ?? '').split(',').map((s) => s.trim()).filter(Boolean);
  const chosen = offered.find((p) => subprotocols.includes(p));
  const lines = [
    'HTTP/1.1 101 Switching Protocols',
    'Upgrade: websocket',
    'Connection: Upgrade',
    `Sec-WebSocket-Accept: ${acceptKey(key)}`,
  ];
  if (chosen) lines.push(`Sec-WebSocket-Protocol: ${chosen}`);
  socket.write(lines.join('\r\n') + '\r\n\r\n');
  return { chosen, offered };
}

export class WsConnection {
  #socket;
  #buffer = Buffer.alloc(0);
  #fragments = [];
  #fragmentOpcode = 0;
  closed = false;

  constructor(socket, { onMessage, onClose, stats }) {
    this.#socket = socket;
    this.onMessage = onMessage;
    this.onClose = onClose;
    this.stats = stats ?? { framesIn: 0, framesOut: 0 };
    socket.on('data', (chunk) => this.#onData(chunk));
    socket.on('close', () => this.#finish());
    socket.on('error', () => this.#finish());
  }

  #finish() {
    if (this.closed) return;
    this.closed = true;
    this.onClose?.();
  }

  #onData(chunk) {
    this.#buffer = Buffer.concat([this.#buffer, chunk]);
    for (;;) {
      const frame = this.#parse();
      if (!frame) return;
      this.#handle(frame);
      if (this.closed) return;
    }
  }

  #parse() {
    const buf = this.#buffer;
    if (buf.length < 2) return null;
    const fin = (buf[0] & 0x80) !== 0;
    const opcode = buf[0] & 0x0f;
    const masked = (buf[1] & 0x80) !== 0;
    let length = buf[1] & 0x7f;
    let offset = 2;
    if (length === 126) {
      if (buf.length < 4) return null;
      length = buf.readUInt16BE(2);
      offset = 4;
    } else if (length === 127) {
      if (buf.length < 10) return null;
      length = Number(buf.readBigUInt64BE(2));
      offset = 10;
    }
    if (length > MAX_MESSAGE) {
      this.destroy();
      return null;
    }
    const need = offset + (masked ? 4 : 0) + length;
    if (buf.length < need) return null;
    let payload = buf.subarray(offset + (masked ? 4 : 0), need);
    if (masked) {
      const mask = buf.subarray(offset, offset + 4);
      payload = Buffer.from(payload);
      for (let i = 0; i < payload.length; i += 1) payload[i] ^= mask[i % 4];
    }
    this.#buffer = buf.subarray(need);
    return { fin, opcode, payload };
  }

  #handle({ fin, opcode, payload }) {
    if (opcode === 8) {
      this.#write(0x8, payload.subarray(0, 2));
      this.destroy();
    } else if (opcode === 9) {
      this.#write(0xa, payload);
    } else if (opcode === 0xa) {
      // pong: nothing to do
    } else if (opcode === 0 || opcode === 1 || opcode === 2) {
      this.stats.framesIn += 1;
      if (opcode !== 0) {
        this.#fragmentOpcode = opcode;
        this.#fragments = [];
      }
      this.#fragments.push(payload);
      if (fin) {
        const message = Buffer.concat(this.#fragments);
        this.#fragments = [];
        this.onMessage?.(message, this.#fragmentOpcode === 1);
      }
    } else {
      this.destroy();
    }
  }

  #write(opcode, payload) {
    if (this.closed || this.#socket.destroyed) return;
    if (opcode === 0x2) this.stats.framesOut += 1;
    let header;
    if (payload.length < 126) {
      header = Buffer.from([0x80 | opcode, payload.length]);
    } else if (payload.length < 65536) {
      header = Buffer.alloc(4);
      header[0] = 0x80 | opcode;
      header[1] = 126;
      header.writeUInt16BE(payload.length, 2);
    } else {
      header = Buffer.alloc(10);
      header[0] = 0x80 | opcode;
      header[1] = 127;
      header.writeBigUInt64BE(BigInt(payload.length), 2);
    }
    this.#socket.write(Buffer.concat([header, payload]));
  }

  sendBinary(payload) {
    this.#write(0x2, Buffer.from(payload));
  }

  // Writes raw bytes as several WebSocket messages, to exercise a client's packet reassembly.
  sendBinaryPieces(payload, sizes) {
    let offset = 0;
    for (const size of sizes) {
      if (offset >= payload.length) break;
      this.#write(0x2, Buffer.from(payload.subarray(offset, offset + size)));
      offset += size;
    }
    if (offset < payload.length) this.#write(0x2, Buffer.from(payload.subarray(offset)));
  }

  sendRawFrame(bytes) {
    if (!this.closed) this.#socket.write(Buffer.from(bytes));
  }

  close(code = 1000) {
    const payload = Buffer.alloc(2);
    payload.writeUInt16BE(code, 0);
    this.#write(0x8, payload);
    this.#socket.end();
  }

  destroy() {
    this.#socket.destroy();
    this.#finish();
  }

  get remoteAddress() {
    return this.#socket.remoteAddress;
  }
}
