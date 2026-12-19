// Small helpers shared by every module: text cleaning, number guards, formatting and a safe delta merge.

const UNSAFE_TEXT = /[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}]|(?! )\p{Zs}/gu;
const BLOCKED_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const HEX_COLOR = /^#([0-9A-Fa-f]{6})$/;
const HEX_COLOR_0X = /^0[xX]([0-9A-Fa-f]{6})$/;

export const DASH = '\u2014';

export function isPlainObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

// Printer-supplied text that is safe to show: printable characters only, bounded in length. Control,
// bidirectional and zero-width format characters, lone surrogates, private-use and unassigned code points,
// line and paragraph separators and every space other than U+0020 are dropped.
export function cleanText(value, limit = 255) {
  if (typeof value !== 'string') return '';
  const head = value.length > limit * 4 ? value.slice(0, limit * 4) : value;
  const cleaned = head.replace(UNSAFE_TEXT, '');
  if (cleaned.length <= limit) return cleaned;
  return Array.from(cleaned).slice(0, limit).join('');
}

export function toInt(value, min, max) {
  return typeof value === 'number' && Number.isInteger(value) && value >= min && value <= max ? value : null;
}

export function toNumber(value, min, max) {
  return typeof value === 'number' && Number.isFinite(value) && value >= min && value <= max ? value : null;
}

export function toSwitch(value) {
  if (typeof value === 'boolean') return value;
  if (value === 0 || value === 1) return value === 1;
  return null;
}

// '#RRGGBB' (or '0xRRGGBB') to '#RRGGBB' in upper case; anything else is null.
export function toHexColor(value) {
  if (typeof value !== 'string') return null;
  const direct = HEX_COLOR.exec(value);
  if (direct) return `#${direct[1].toUpperCase()}`;
  const prefixed = HEX_COLOR_0X.exec(value);
  return prefixed ? `#${prefixed[1].toUpperCase()}` : null;
}

// Merges a printer status delta into the cached status: objects merge key by key, arrays and scalars
// replace, and `exception_code` is replaced whole so that cleared faults disappear. Keys that could
// reach Object.prototype are skipped; depth and size are bounded.
export function mergeDelta(target, delta, depth = 0, budget = { left: 4000 }) {
  if (!isPlainObject(delta) || !isPlainObject(target) || depth > 8) return target;
  for (const key of Object.keys(delta)) {
    if (BLOCKED_KEYS.has(key)) continue;
    budget.left -= 1;
    if (budget.left < 0) break;
    const value = delta[key];
    if (key === 'exception_code' || !isPlainObject(value)) {
      target[key] = value;
    } else {
      if (!isPlainObject(target[key])) target[key] = {};
      mergeDelta(target[key], value, depth + 1, budget);
    }
  }
  return target;
}

export function formatDuration(seconds) {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0 || seconds > 31_536_000) return DASH;
  const total = Math.floor(seconds);
  const days = Math.floor(total / 86_400);
  const hours = Math.floor((total % 86_400) / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (days) return `${days}d ${hours}h`;
  if (hours) return `${hours}h ${String(minutes).padStart(2, '0')}min`;
  if (minutes) return `${minutes}min ${String(secs).padStart(2, '0')}s`;
  return `${secs}s`;
}

export function formatBytes(bytes) {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes < 0 || bytes > 2 ** 53) return DASH;
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  return index === 0 ? `${value}B` : `${value.toFixed(value >= 100 ? 0 : 1)}${units[index]}`;
}

export function formatTemperature(value) {
  if (typeof value !== 'number' || !Number.isFinite(value)) return DASH;
  const rounded = Math.round(value * 10) / 10;
  return `${Number.isInteger(rounded) ? rounded : rounded.toFixed(1)}\u00B0C`;
}

export function formatAge(milliseconds) {
  if (typeof milliseconds !== 'number' || !Number.isFinite(milliseconds) || milliseconds < 0) return DASH;
  const seconds = Math.floor(milliseconds / 1000);
  if (seconds < 2) return 'just now';
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}min ago`;
  const hours = Math.floor(minutes / 60);
  return `${hours}h ${minutes % 60}min ago`;
}

// Epoch seconds on the printer's own clock, shown as UTC because the printer's time zone is not known.
export function formatUtc(epochSeconds) {
  if (typeof epochSeconds !== 'number' || !Number.isFinite(epochSeconds) || epochSeconds < 0 || epochSeconds > 4_102_444_800) {
    return DASH;
  }
  return `${new Date(epochSeconds * 1000).toISOString().slice(0, 16).replace('T', ' ')} UTC`;
}

export function formatClock(date) {
  const pad = (n) => String(n).padStart(2, '0');
  return `${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function randomHex(count, getRandomValues) {
  const bytes = new Uint8Array(Math.ceil(count / 2));
  getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('').slice(0, count);
}
