// Builds the single-file dashboard from src/ and checks the result. Node built-ins only.
import { createHash } from 'node:crypto';
import { readFileSync, readdirSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
export const SRC = path.join(ROOT, 'src');
export const ARTIFACT = path.join(ROOT, 'cc2-dashboard.html');

const read = (file) => readFileSync(file, 'utf8').replace(/\r\n/g, '\n').replace(/\r/g, '\n');
const IMPORT_STATEMENT = /^import\s+(?:\{([^}]*)\}|\*\s+as\s+(\w+))\s+from\s+'\.\/([\w-]+)\.js';[ \t]*$/gm;

// Source patterns that must not appear in the code that ships (dynamic code, HTML injection, storage,
// network APIs other than the one WebSocket, logging).
export const FORBIDDEN = Object.freeze([
  [/\binnerHTML\b/, 'innerHTML'], [/\bouterHTML\b/, 'outerHTML'], [/\binsertAdjacentHTML\b/, 'insertAdjacentHTML'],
  [/\bdocument\.write/, 'document.write'], [/\beval\s*\(/, 'eval'], [/\bnew\s+Function\b/, 'new Function'],
  [/\bFunction\s*\(/, 'Function()'], [/\blocalStorage\b/, 'localStorage'], [/\bsessionStorage\b/, 'sessionStorage'],
  [/\bindexedDB\b/, 'indexedDB'], [/\bdocument\.cookie\b/, 'document.cookie'], [/\bconsole\./, 'console'],
  [/\bfetch\s*\(/, 'fetch'], [/\bXMLHttpRequest\b/, 'XMLHttpRequest'], [/\bsendBeacon\b/, 'sendBeacon'],
  [/\bimportScripts\b/, 'importScripts'], [/\bnew\s+Worker\b/, 'Worker'], [/\bnew\s+EventSource\b/, 'EventSource'],
  [/\bwindow\.open\b/, 'window.open'], [/\blocation\s*=[^=]/, 'location assignment'], [/\blocation\.(href|assign|replace)\b/, 'location navigation'],
  [/\bsetAttribute\(\s*['"]style['"]/, 'style attribute'], [/\bon[a-z]+\s*=\s*['"]/, 'inline event attribute'],
  [/<\/script/i, 'script end tag'], [/<!--/, 'HTML comment opener'], [/\bimport\s*\(/, 'dynamic import'], [/\bimport\.meta\b/, 'import.meta'],
]);

export function lintSource(name, text) {
  const problems = [];
  for (const [pattern, label] of FORBIDDEN) {
    const stripped = text.replace(/\/\/[^\n]*/g, '');
    if (pattern.test(stripped)) problems.push(`${name}: uses ${label}`);
  }
  return problems;
}

function parseModule(name) {
  const file = path.join(SRC, `${name}.js`);
  let text = read(file);
  const imports = [];
  text = text.replace(IMPORT_STATEMENT, (_whole, named, namespace, from) => {
    imports.push({ named, namespace, from });
    return '';
  });
  if (/^import\b/m.test(text)) throw new Error(`${name}.js: unsupported import syntax`);
  const exports = [];
  const body = [];
  for (const line of text.split('\n')) {
    if (/^export\s+default\b|^export\s*\{|^export\s*\*/.test(line)) throw new Error(`${name}.js: unsupported export: ${line}`);
    const exported = /^export\s+(?:async\s+)?(?:function\*?|class|const|let)\s+(\w+)/.exec(line);
    if (exported) {
      exports.push(exported[1]);
      body.push(line.replace(/^export\s+/, ''));
    } else {
      if (/^export\b/.test(line)) throw new Error(`${name}.js: unsupported export: ${line}`);
      body.push(line);
    }
  }
  return { name, imports, exports, body: body.join('\n') };
}

export function moduleOrder(entry = 'main') {
  const modules = new Map();
  const order = [];
  const visiting = new Set();
  const visit = (name) => {
    if (modules.has(name)) return;
    if (visiting.has(name)) throw new Error(`import cycle through ${name}`);
    visiting.add(name);
    const module = parseModule(name);
    for (const dependency of module.imports) visit(dependency.from);
    visiting.delete(name);
    modules.set(name, module);
    order.push(module);
  };
  visit(entry);
  return order;
}

function bindings(imp) {
  if (imp.namespace) return `const ${imp.namespace} = __m_${imp.from.replace(/-/g, '_')};`;
  const names = imp.named.split(',').map((part) => part.trim()).filter(Boolean).map((part) => {
    const [original, alias] = part.split(/\s+as\s+/);
    return alias ? `${original}: ${alias}` : original;
  });
  return `const { ${names.join(', ')} } = __m_${imp.from.replace(/-/g, '_')};`;
}

export function bundleScript() {
  const parts = ["'use strict';"];
  for (const module of moduleOrder()) {
    const id = `__m_${module.name.replace(/-/g, '_')}`;
    const imports = module.imports.map(bindings).join('\n');
    const tail = module.exports.length ? `return { ${module.exports.join(', ')} };` : '';
    parts.push(`const ${id} = (() => {\n${imports}${imports ? '\n' : ''}${module.body.trim()}\n${tail}\n})();`);
  }
  return `\n(() => {\n${parts.join('\n')}\n})();\n`;
}

export const sha256 = (text) => `'sha256-${createHash('sha256').update(text, 'utf8').digest('base64')}'`;

export function contentSecurityPolicy(scriptText, styleText) {
  return [
    "default-src 'none'", `script-src ${sha256(scriptText)}`, `style-src ${sha256(styleText)}`, 'connect-src ws://*:9001',
    'img-src http://*:8080', 'frame-src http://*:8080', "base-uri 'none'", "form-action 'none'",
  ].join('; ');
}

export function version() {
  return JSON.parse(readFileSync(path.join(ROOT, 'package.json'), 'utf8')).version;
}

export function buildHtml() {
  const script = bundleScript();
  const style = `\n${read(path.join(SRC, 'styles.css')).trim()}\n`;
  const template = read(path.join(SRC, 'index.template.html'));
  const csp = `<meta http-equiv="Content-Security-Policy" content="${contentSecurityPolicy(script, style)}">`;
  const html = template
    .replace('%%CSP%%', () => csp)
    .replace('%%STYLE%%', () => style)
    .replace('%%SCRIPT%%', () => script)
    .replace('%%VERSION%%', () => version());
  return { html, script, style, csp };
}

export function sourceFiles() {
  return readdirSync(SRC).filter((file) => file.endsWith('.js')).map((file) => [file, read(path.join(SRC, file))]);
}

// Checks of the finished file: every address it contains is one the policy allows, and the policy's hashes match.
export function lintArtifact(html) {
  const problems = [];
  const script = /<script>([\s\S]*?)<\/script>/.exec(html);
  const style = /<style>([\s\S]*?)<\/style>/.exec(html);
  const policy = /<meta http-equiv="Content-Security-Policy" content="([^"]*)">/.exec(html);
  if (!script || !style || !policy) return ['the file lacks its inline script, style or policy'];
  if (policy[1] !== contentSecurityPolicy(script[1], style[1])) problems.push('the Content-Security-Policy hashes do not match the inline code');
  if (html.includes('\r')) problems.push('the file contains carriage returns');
  if ((html.match(/<script/g) ?? []).length !== 1 || (html.match(/<style/g) ?? []).length !== 1) problems.push('more than one script or style element');
  if (/\s(?:src|href)\s*=\s*(?!["']?#)/i.test(html.replace(/<script>[\s\S]*?<\/script>/, ''))) problems.push('an element loads or links an external address');
  const allowed = ['ws://*:9001', 'http://*:8080', 'ws://${', 'http://${'];
  for (const match of html.matchAll(/\b(?:https?|wss?|ftp|file):\/\/[^\s'"`)]*/g)) {
    if (!allowed.some((prefix) => match[0].startsWith(prefix))) problems.push(`unexpected address in the file: ${match[0].slice(0, 40)}`);
  }
  for (const [pattern, label] of FORBIDDEN) if (pattern.test(script[1].replace(/\/\/[^\n]*/g, ''))) problems.push(`the script uses ${label}`);
  return problems;
}

// A scan for anything that looks like a credential, a serial number or an address of the user's.
export function scanForSecrets(name, text) {
  const findings = [];
  const patterns = [
    [/\b(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b/g, 'private IPv4 address'],
    [/access[_-]?code\s*[:=]\s*['"][^'"]{3,}['"]/gi, 'access code literal'],
    [/-----BEGIN [A-Z ]*PRIVATE KEY-----/g, 'private key'],
    [/\b(?:ghp|gho|github_pat)_[A-Za-z0-9_]{20,}/g, 'GitHub token'],
    [/\bAKIA[0-9A-Z]{16}\b/g, 'AWS key id'],
    [/\b[A-Fa-f0-9]{2}(?::[A-Fa-f0-9]{2}){5}\b/g, 'MAC address'],
  ];
  for (const [pattern, label] of patterns) {
    for (const match of text.matchAll(pattern)) findings.push(`${name}: ${label}: ${match[0].slice(0, 30)}`);
  }
  return findings;
}
