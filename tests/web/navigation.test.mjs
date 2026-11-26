import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';

const require = createRequire(new URL('../../frontend/package.json', import.meta.url));
const ts = require('typescript');
const { createRouter, createMemoryHistory } = require('vue-router');

async function applicationGuard(context) {
  const source = await readFile(new URL('../../frontend/src/App.vue', import.meta.url), 'utf8');
  const script = source.split('<script setup lang="ts">')[1].split('</script>')[0];
  const ast = ts.createSourceFile('App.ts', script, ts.ScriptTarget.Latest, true);
  let callback;
  function visit(node) {
    if (ts.isCallExpression(node) && node.expression.getText(ast) === 'router.beforeEach') callback = node.arguments[0];
    ts.forEachChild(node, visit);
  }
  visit(ast);
  assert.ok(callback, 'application registers its navigation guard');
  const output = ts.transpileModule(`const guard = ${callback.getText(ast)};`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  return new Function(...Object.keys(context), `${output}\nreturn guard;`)(...Object.values(context));
}

test('navigation validation does not mutate knowledge selection before route commit', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat', component: {}, meta: { knowledge: true } }] });
  await router.push('/chat?kb=a');
  let release;
  let selections = 0;
  const waiting = new Promise(resolve => { release = resolve; });
  const knowledge = {
    ready: true, selected: 'a', blocked: false, pending: null,
    async selectLibrary(id) {
      selections++;
      knowledge.selected = id;
      await waiting;
      return true;
    },
  };
  const guard = await applicationGuard({
    knowledge, state: { value: { connected: true } }, supportBusy: { value: false },
    requestedLibrary: value => typeof value === 'string' ? value : '', board: {},
  });
  router.beforeEach(guard);
  const navigation = router.push('/chat?kb=b');
  try {
    await new Promise(setImmediate);
    assert.equal(selections, 0, 'selection is applied by the committed-route observer');
    assert.equal(knowledge.selected, 'a');
  } finally {
    release();
    await navigation;
  }
  assert.equal(router.currentRoute.value.query.kb, 'b');
});
