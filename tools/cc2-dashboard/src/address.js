// Validation of what the user types. The rules mirror the plugin's lan.validate_address and validate_target.

const OCTET = /^(0|[1-9][0-9]{0,2})$/;
const SERIAL = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/;

// Private IPv4 only (10/8, 172.16/12, 192.168/16): four decimal octets without leading zeros. No hostname,
// no port, no scheme, no IPv6, no hexadecimal, octal or single-number forms.
export function parsePrinterAddress(text) {
  const message = "Enter the printer's private IPv4 address (10.x, 172.16-31.x or 192.168.x) without a port or URL.";
  if (typeof text !== 'string') return { ok: false, message };
  const parts = text.trim().split('.');
  if (parts.length !== 4 || !parts.every((part) => OCTET.test(part))) return { ok: false, message };
  const [a, b, c, d] = parts.map(Number);
  if ([a, b, c, d].some((n) => n > 255)) return { ok: false, message };
  const privateRange = a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168);
  if (!privateRange) return { ok: false, message };
  return { ok: true, address: `${a}.${b}.${c}.${d}` };
}

export function parseAccessCode(text) {
  const message = "Enter the printer's LAN access code without spaces or control characters.";
  if (typeof text !== 'string' || text.length < 1 || text.length > 64) return { ok: false, message };
  for (let i = 0; i < text.length; i += 1) {
    const code = text.charCodeAt(i);
    if (code < 0x21 || code > 0x7e) return { ok: false, message };
  }
  return { ok: true, accessCode: text };
}

// The serial number is optional input; an empty string means "try to learn it".
export function parseSerial(text) {
  if (typeof text !== 'string') return { ok: false, message: 'Enter the serial number as shown on the printer.' };
  const trimmed = text.trim();
  if (trimmed === '') return { ok: true, serial: '' };
  if (!SERIAL.test(trimmed)) return { ok: false, message: 'The serial number may contain letters, digits and . _ - only.' };
  return { ok: true, serial: trimmed };
}

export function isValidSerial(value) {
  return typeof value === 'string' && SERIAL.test(value);
}
