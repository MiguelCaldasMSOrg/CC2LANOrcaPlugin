// `npm run build`: writes cc2-dashboard.html next to package.json. Deterministic: no clock, no randomness.
import { readFileSync, writeFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { ARTIFACT, buildHtml, lintArtifact, lintSource, sourceFiles } from './lib.mjs';

const problems = sourceFiles().flatMap(([name, text]) => lintSource(name, text));
const { html } = buildHtml();
problems.push(...lintArtifact(html));
if (problems.length > 0) {
  process.stderr.write(`Build refused:\n${problems.map((problem) => `  ${problem}`).join('\n')}\n`);
  process.exit(1);
}
writeFileSync(ARTIFACT, html, { encoding: 'utf8' });
const bytes = readFileSync(ARTIFACT);
process.stdout.write(`${ARTIFACT}\n${bytes.length} bytes, SHA-256 ${createHash('sha256').update(bytes).digest('hex')}\n`);
