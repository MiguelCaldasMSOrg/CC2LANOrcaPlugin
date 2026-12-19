import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import {
  ARTIFACT, FORBIDDEN, bundleScript, buildHtml, contentSecurityPolicy, lintArtifact, lintSource, moduleOrder, scanForSecrets, sha256, sourceFiles,
} from '../scripts/lib.mjs';

const built = () => buildHtml();

test('the build is deterministic', () => {
  assert.equal(built().html, built().html);
});

test('the committed cc2-dashboard.html is a fresh build', () => {
  assert.equal(readFileSync(ARTIFACT, 'utf8'), built().html, 'run `npm run build`');
});

test('the built file passes its own checks', () => {
  assert.deepEqual(lintArtifact(built().html), []);
  for (const [name, text] of sourceFiles()) assert.deepEqual(lintSource(name, text), [], name);
});

test('a unit symbol follows its number directly, in the sources and in the README: "50%", "100\u00B0C", "21min", never "50 %"', () => {
  // The words keep their space ("24 files", "3 seconds"); only a unit symbol after a digit, with a space or a no-break space between, is wrong.
  const spaced = /[0-9][ \u00A0](?:%|\u00B0C|mm|ms|min|MiB|KiB|GiB|TiB|fps|s|h|d|B)(?![A-Za-z])/g;
  const texts = [...sourceFiles(), ...['README.md', 'src/index.template.html'].map((file) => [file, readFileSync(new URL(`../${file}`, import.meta.url), 'utf8')])];
  for (const [name, text] of texts) {
    const found = [...text.matchAll(spaced)].map((match) => text.slice(Math.max(0, match.index - 15), match.index + 12).replace(/\s+/g, ' '));
    assert.deepEqual(found, [], `${name}: a space before a unit`);
  }
});

test('the bundled script is valid JavaScript with no module syntax left', () => {
  const { script } = built();
  assert.doesNotThrow(() => new vm.Script(script));
  assert.doesNotMatch(script, /^\s*(import|export)\s/m);
  assert.doesNotMatch(script, /<\/script|<!--/i);
});

test('modules are ordered so that every module follows what it imports', () => {
  const order = moduleOrder().map((module) => module.name);
  assert.equal(order.at(-1), 'main');
  for (const module of moduleOrder()) {
    for (const dependency of module.imports) assert.ok(order.indexOf(dependency.from) < order.indexOf(module.name), `${dependency.from} before ${module.name}`);
  }
  assert.deepEqual([...order].sort(), sourceFiles().map(([file]) => file.replace(/\.js$/, '')).sort(), 'every source file is part of the bundle');
});

test('the Content-Security-Policy allows only the inline code by hash, one WebSocket port and one image port', () => {
  const { html, script, style, csp } = built();
  const policy = /content="([^"]*)"/.exec(csp)[1];
  assert.equal(policy, contentSecurityPolicy(script, style));
  assert.deepEqual(policy.split('; '), [
    "default-src 'none'", `script-src ${sha256(script)}`, `style-src ${sha256(style)}`, 'connect-src ws://*:9001', 'img-src http://*:8080',
    'frame-src http://*:8080', "base-uri 'none'", "form-action 'none'",
  ]);
  assert.ok(html.indexOf('charset') < html.indexOf('Content-Security-Policy'), 'the charset comes first');
  assert.ok(html.indexOf('Content-Security-Policy') < html.indexOf('<style>'), 'the policy comes before any content');
  assert.doesNotMatch(policy, /unsafe-|\*\s|https?:\/\/\*[^:]|ws:\/\/\*[^:]/);
  assert.ok(html.slice(0, 1024).includes('<meta charset="utf-8">'));
});

test('the file has no external reference, inline handler, inline style attribute, image, font or import', () => {
  const { html, style } = built();
  assert.doesNotMatch(style, /url\(|@import|@font-face/i);
  const markup = html.replace(/<script>[\s\S]*<\/script>/, '').replace(/<style>[\s\S]*<\/style>/, '');
  assert.doesNotMatch(markup, /\son[a-z]+\s*=/i);
  assert.doesNotMatch(markup, /\sstyle\s*=/i);
  assert.doesNotMatch(markup, /<(img|link|iframe|object|embed|video|audio|source|base|form[^>]*action)\b/i);
  assert.doesNotMatch(markup, /\s(src|srcset|action|formaction|data)\s*=/i);
  assert.equal((markup.match(/href=/g) ?? []).length, 2); // the skip link and the camera link, both placeholders
  assert.doesNotMatch(html, /https:\/\//);
  assert.equal(html.includes('\r'), false);
  assert.equal(html.charCodeAt(0), 0x3c, 'no byte-order mark');
});

test('every address in the file is one the policy allows', () => {
  const found = [...built().html.matchAll(/\b(?:https?|wss?|ftp|file):\/\/[^\s'"`)]*/g)].map((m) => m[0]);
  assert.ok(found.length > 0);
  for (const address of found) assert.ok(['ws://*:9001', 'http://*:8080', 'ws://${', 'http://${'].some((p) => address.startsWith(p)), address);
});

test('the checks catch what they are meant to catch', () => {
  const html = built().html;
  const tamper = (from, to) => html.replace(from, to);
  assert.ok(lintArtifact(tamper("'use strict';", "'use strict';\nvoid 0;")).some((p) => /hashes/.test(p)));
  assert.ok(lintArtifact(tamper('</body>', '<img src="https://example.test/x.png"></body>')).some((p) => /external|unexpected/.test(p)));
  assert.ok(lintArtifact(tamper('<footer>', '<a href="https://example.test/">x</a><footer>')).length > 0);
  assert.ok(lintArtifact(html.replace(/<script>/, '<script>fetch("http://x");')).length > 0);
  assert.ok(lintArtifact(html.replaceAll('\n', '\r\n')).some((p) => /carriage/.test(p)));
  assert.ok(lintArtifact('<html></html>').length > 0);
  for (const code of ['x.innerHTML = y', 'eval("1")', 'new Function("a")', 'localStorage.x', 'sessionStorage.x', 'document.cookie', 'console.log(1)', 'fetch("/")',
    'new XMLHttpRequest()', 'navigator.sendBeacon("/")', 'window.open("x")', 'location.href = "x"', 'el.setAttribute("style", "x")', 'el.insertAdjacentHTML("a","b")',
    'document.write("x")', 'new Worker("w.js")', 'import("x.js")', 'x = "</script>"', 'new EventSource("x")', 'indexedDB.open("x")', 'importScripts("x")']) {
    assert.ok(lintSource('t.js', code).length > 0, code);
  }
  assert.deepEqual(lintSource('t.js', '// innerHTML is mentioned only in a comment\nconst a = 1;'), []);
  assert.ok(FORBIDDEN.length >= 20);
});

test('the secret scan finds credentials, addresses and keys, and nothing in the shipped sources', () => {
  assert.ok(scanForSecrets('x', 'const ip = "192.168.7.23";').length > 0);
  assert.ok(scanForSecrets('x', 'host 10.1.2.3').length > 0);
  assert.ok(scanForSecrets('x', 'host 172.20.0.9').length > 0);
  assert.ok(scanForSecrets('x', 'access_code = "ABCDEF"').length > 0);
  assert.ok(scanForSecrets('x', '-----BEGIN RSA PRIVATE KEY-----').length > 0);
  assert.ok(scanForSecrets('x', 'aa:bb:cc:dd:ee:ff').length > 0);
  assert.deepEqual(scanForSecrets('x', 'a 8.8.8.8 and 172.15.0.1 are not private'), []);
  for (const [name, text] of [...sourceFiles(), ['cc2-dashboard.html', built().html]]) assert.deepEqual(scanForSecrets(name, text), [], name);
});

test('the bundle exposes nothing on the page\'s global scope', () => {
  const script = bundleScript();
  assert.match(script, /^\s*\(\(\) => \{\s*'use strict';/);
  assert.match(script, /\}\)\(\);\s*$/);
});
