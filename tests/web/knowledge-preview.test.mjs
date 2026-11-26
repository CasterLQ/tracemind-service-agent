import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { createProcessingClient } from '../../frontend/src/api/processing.mjs';

const require = createRequire(new URL('../../frontend/package.json', import.meta.url));
const ts = require('typescript');
const vue = require('vue');

test('opening a queued preview follows its result when the same task completes', async () => {
  const source = await readFile(new URL('../../frontend/src/useKnowledgeWorkbench.ts', import.meta.url), 'utf8');
  const ast = ts.createSourceFile('knowledge.ts', source, ts.ScriptTarget.Latest, true);
  const declaration = ast.statements.find(node => ts.isFunctionDeclaration(node) && node.name?.text === 'useKnowledgeWorkbench');
  const code = ts.transpileModule(declaration.getText(ast).replace('export ', ''), { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;
  const item = { source_id: 'source-a', filename: 'manual.md', bytes: 20 };
  const job = { job_id: 'preview-a', source_id: item.source_id, kind: 'preview', status: 'queued', created_at: '2026-11-15T00:00:00Z' };
  const result = { preview_hash: 'fixed', chunks: [{ chunk_index: 0, text: 'Original text' }] };
  const cleanup = [];
  const dependencies = {
    ...vue, createProcessingClient,
    onMounted: () => {}, onBeforeUnmount: callback => cleanup.push(callback), ApiError: class extends Error {},
    apiRequest: async path => {
      if (path === '/api/knowledge-bases') return { knowledge_bases: [{ knowledge_base_id: 'kb-a', role: 'reader' }] };
      if (path.endsWith('/sources')) return { sources: [item], async_ingest_enabled: true };
      if (path.endsWith('/conversations')) return { conversations: [] };
      if (path.endsWith('/service-access')) return { can_handle: false, user_id: 'reader' };
      if (path.endsWith('/jobs')) return { jobs: [job] };
      if (path.endsWith('/result')) return result;
      throw new Error('Unexpected endpoint ' + path);
    },
  };
  const create = new Function(...Object.keys(dependencies), code + '\nreturn useKnowledgeWorkbench;')(...Object.values(dependencies));
  const scope = vue.effectScope();
  try {
    const token = vue.ref('fixture');
    const kb = scope.run(() => create(token, () => {}));
    await new Promise(setImmediate);
    await kb.selectLibrary('kb-a');
    await kb.viewPreview(item);
    assert.equal(kb.preview.value, null);
    job.status = 'completed';
    await kb.run(kb.refreshSources);
    assert.equal(kb.preview.value?.preview_hash, 'fixed');
    assert.equal(kb.previewJob.value, 'preview-a');
  } finally {
    cleanup.forEach(callback => callback());
    scope.stop();
  }
});
