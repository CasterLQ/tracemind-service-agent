import test from 'node:test';
import assert from 'node:assert/strict';
import {createProcessingClient} from '../../frontend/src/api/processing.mjs';

test('uncertain task submission retains the same key for explicit retry', async () => {
  const calls = [];
  const client = createProcessingClient(async (...args) => {
    calls.push(args);
    if (calls.length === 1) throw new Error('uncertain network result');
    return {job_id: 'persisted', status: 'queued'};
  });
  await assert.rejects(client.submit('/api/v2/knowledge-bases/k/sources/s/preview-jobs'));
  assert.equal(calls.length, 1);
  await client.submit('/api/v2/knowledge-bases/k/sources/s/preview-jobs');
  assert.equal(calls[0][3]['Idempotency-Key'], calls[1][3]['Idempotency-Key']);
});

test('refresh and result reads only use GET and recover server tasks', async () => {
  const calls = [];
  const client = createProcessingClient(async (...args) => {
    calls.push(args);
    return args[0].endsWith('/jobs') ? {jobs: [{job_id: 'persisted', status: 'completed'}]} : {chunks: []};
  });
  assert.equal((await client.list('k'))[0].job_id, 'persisted');
  await client.result('k', 'persisted');
  assert.ok(calls.every(call => call[1] === undefined));
});
