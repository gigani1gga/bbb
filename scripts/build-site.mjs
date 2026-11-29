// Assemble the static site into _site/ (used locally and by the Pages workflow).
import { cpSync, rmSync, mkdirSync, writeFileSync, existsSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const out = join(root, '_site');
rmSync(out, { recursive: true, force: true });
mkdirSync(join(out, 'engine'), { recursive: true });

for (const f of ['index.html', 'coi-serviceworker.js']) cpSync(join(root, 'web', f), join(out, f));
cpSync(join(root, 'web', 'js'), join(out, 'js'), { recursive: true });
for (const f of ['stockfish-19-lite.js', 'stockfish-19-lite.wasm']) {
  const src = join(root, 'engine', 'fallback', f);
  if (!existsSync(src)) throw new Error(`missing ${src}`);
  cpSync(src, join(out, 'engine', f));
}
cpSync(join(root, 'LICENSE'), join(out, 'LICENSE'));
writeFileSync(join(out, '.nojekyll'), '');
writeFileSync(join(out, 'version.json'), JSON.stringify({ built: new Date().toISOString(), commit: process.env.GITHUB_SHA || 'local' }));
console.log('site built in', out);
