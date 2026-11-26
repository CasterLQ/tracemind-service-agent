import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { request } from '../../frontend/src/api/client.mjs';

const require = createRequire(new URL('../../frontend/package.json', import.meta.url));
const ts = require('typescript');
const vue = require('vue');

test('support authorization expiry clears private data and disconnects the active workspace', async () => {
  const source = await readFile(new URL('../../frontend/src/useSupport.ts', import.meta.url), 'utf8');
  const ast = ts.createSourceFile('support.ts', source, ts.ScriptTarget.Latest, true);
  const declaration = ast.statements.find(node => ts.isFunctionDeclaration(node) && node.name?.text === 'useSupport');
  const code = ts.transpileModule(declaration.getText(ast).replace('export ', ''), {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const cleanup = [];
  const dependencies = {
    ...vue,
    onBeforeUnmount: callback => cleanup.push(callback),
    apiRequest: (path, options) => request(path, {
      ...options,
      fetchImpl: async () => new Response(JSON.stringify({error:{code:'UNAUTHORIZED',message:'Expired'}}), {status:401}),
    }),
  };
  const create = new Function(...Object.keys(dependencies), code + '\nreturn useSupport;')(...Object.values(dependencies));
  let disconnected = 0;
  const support = create('expired-fixture', () => { disconnected++; });
  support.run.value = {run_id:'private-run'};
  support.recent.value = [{run_id:'private-history'}];
  support.ticket.value = {ticket_id:'private-ticket'};
  support.libraries.value = [{knowledge_base_id:'private-library'}];
  try {
    await support.refresh();
    assert.equal(disconnected, 1);
    assert.equal(support.run.value, null);
    assert.equal(support.ticket.value, null);
    assert.deepEqual(support.recent.value, []);
    assert.deepEqual(support.libraries.value, []);
    assert.equal(support.busy.value, false);
  } finally {
    cleanup.forEach(callback => callback());
  }
});
