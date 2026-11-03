import { copyFile, readdir } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';

const dist = new URL('../dist/', import.meta.url);
const target = new URL('../../src/retrieval_graph/web/', import.meta.url);
const assets = await readdir(new URL('assets/', dist));
if (assets.length !== 2 || !assets.includes('workbench.js') || !assets.includes('workbench.css')) {
  throw new Error('Build must emit exactly the two fixed, whitelisted workbench assets');
}
for (const [from, to] of [['index.html', 'workbench.html'], ['assets/workbench.js', 'workbench.js'], ['assets/workbench.css', 'workbench.css']]) {
  await copyFile(new URL(from, dist), new URL(to, target));
}
console.log(`Workbench assets synced to ${fileURLToPath(target)}`);
