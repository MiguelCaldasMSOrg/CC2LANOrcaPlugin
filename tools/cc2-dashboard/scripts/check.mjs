// `npm run check`: static checks of the sources and of the built file, a secret scan, and "the file is up to date".
import { readFileSync, readdirSync, statSync } from 'node:fs';
import path from 'node:path';
import { ARTIFACT, ROOT, buildHtml, lintArtifact, lintSource, scanForSecrets, sourceFiles } from './lib.mjs';

const problems = sourceFiles().flatMap(([name, text]) => lintSource(name, text));
const built = readFileSync(ARTIFACT, 'utf8');
problems.push(...lintArtifact(built));
if (built !== buildHtml().html) problems.push('cc2-dashboard.html is not a fresh build: run `npm run build`');

const SKIP = new Set(['node_modules', '.vs', 'bin', 'obj']);
const walk = (dir) => readdirSync(dir).flatMap((entry) => {
  if (SKIP.has(entry)) return [];
  const full = path.join(dir, entry);
  return statSync(full).isDirectory() ? walk(full) : [full];
});
for (const file of walk(ROOT)) {
  if (/\.(jpg|png|gif)$/i.test(file)) continue;
  const text = readFileSync(file, 'utf8');
  const relative = path.relative(ROOT, file).replaceAll('\\', '/');
  // The simulator and its tests bind to the machine's own addresses and use fake serials and codes by design.
  if (relative.startsWith('test/')) continue;
  problems.push(...scanForSecrets(relative, text));
}
if (problems.length > 0) {
  process.stderr.write(`Check failed:\n${problems.map((problem) => `  ${problem}`).join('\n')}\n`);
  process.exit(1);
}
process.stdout.write('Static checks, artifact check and secret scan passed.\n');
