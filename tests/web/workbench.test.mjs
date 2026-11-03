import test from 'node:test';
import assert from 'node:assert/strict';
import { Workbench } from '../../src/retrieval_graph/web/state.mjs';

const response = (value, status = 200) => ({ ok: status >= 200 && status < 300, status, headers: new Headers(), json: async () => value });
const gate = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; };
function fixture(chat) {
  const calls = [];
  const board = new Workbench({ keyFactory: () => 'c'.repeat(32), fetchImpl: async (url, options) => {
    calls.push({ url, options });
    if (url === '/api/chat') return chat(url, options);
    if (url.startsWith('/api/documents')) return response({ documents: [] });
    if (url.startsWith('/api/conversations')) return response({ conversations: [], messages: [], next_cursor: null });
    return response({ status: 'ok' });
  }});
  return { board, calls };
}
const answer = { answer: '合成回答', citations: [], thread_id: 'd'.repeat(32), retrieval: { requested_mode: 'dense', effective_modes: ['dense'], fallback_reasons: [] }, tokens_in: null, tokens_out: null };

test('duplicate submission waits; unknown network result retries identical key and body', async () => {
  const pending = gate(); let count = 0;
  const { board, calls } = fixture(() => ++count === 1 ? pending.promise : Promise.resolve(response(answer)));
  await board.connect('synthetic-token-one');
  const first = board.send('资料是什么？', 'dense', true);
  await board.send('重复点击', 'hybrid', false);
  assert.equal(count, 1);
  pending.resolve(Promise.reject(new TypeError('network lost')));
  await first;
  assert.equal(board.state.pending.key, 'c'.repeat(32));
  await board.retry();
  const requests = calls.filter(c => c.url === '/api/chat');
  assert.equal(requests.length, 2);
  assert.equal(requests[0].options.body, requests[1].options.body);
  assert.equal(requests[0].options.headers['Idempotency-Key'], requests[1].options.headers['Idempotency-Key']);
  assert.equal(board.state.messages.filter(m => m.role === 'human').length, 1);
  assert.equal(board.state.pending, null);
  assert.equal(board.state.result.tokens_in, null);
});

test('late answer from old identity cannot populate a new connection', async () => {
  const pending = gate();
  const { board } = fixture(() => pending.promise);
  await board.connect('synthetic-token-one');
  const request = board.send('old identity', 'dense', true);
  await board.connect('synthetic-token-two');
  pending.resolve(response(answer));
  await request;
  assert.equal(board.state.connected, true);
  assert.equal(board.state.messages.length, 0);
  assert.equal(board.state.result, null);
  assert.equal(board.state.busy, false);
  assert.ok(!JSON.stringify(board.state).includes('synthetic-token'));
});

test('unauthorized response clears all private views', async () => {
  const { board } = fixture(() => response({ error: { code: 'UNAUTHENTICATED', message: '令牌无效' } }, 401));
  await board.connect('synthetic-token-one');
  await board.send('secret question', 'dense', true);
  assert.equal(board.state.connected, false);
  assert.deepEqual(board.state.messages, []);
  assert.deepEqual(board.state.documents, []);
  assert.equal(board.state.pending, null);
});

test('stale or changed memory result is terminal, not automatically resubmitted', async () => {
  const { board, calls } = fixture(() => response({ error: { code: 'MEMORY_CHANGED', message: '记忆已变化', trace_id: 'trace' } }, 409));
  await board.connect('synthetic-token-one');
  await board.send('question', 'dense', false);
  assert.equal(board.state.pending, null);
  assert.equal(board.state.messages[0].turn_status, 'interrupted');
  assert.equal(board.state.error.code, 'MEMORY_CHANGED');
  assert.equal(calls.filter(c => c.url === '/api/chat').length, 1);
});

test('old history response cannot overwrite a newly selected conversation', async () => {
  const slow = gate();
  const { board } = fixture(() => response(answer));
  await board.connect('synthetic-token-one');
  board.fetchImpl = async (url) => url.includes('/a/messages') ? slow.promise : response({ messages: [{ role: 'human', content: 'new thread', sequence: 1, turn_status: 'completed' }], next_cursor: null });
  const previous = board.selectThread('a');
  await board.selectThread('b');
  slow.resolve(response({ messages: [{ role: 'human', content: 'old thread', sequence: 1 }], next_cursor: null }));
  await previous;
  assert.equal(board.state.activeThread, 'b');
  assert.equal(board.state.messages[0].content, 'new thread');
});

test('a pending server turn blocks another send after loading history', async () => {
  const { board, calls } = fixture(() => response(answer));
  await board.connect('synthetic-token-one');
  board.fetchImpl = async () => response({ messages: [{ role: 'human', content: 'unfinished', sequence: 1, turn_status: 'running' }], next_cursor: null });
  await board.selectThread('a');
  await board.send('do not repeat', 'dense', true);
  assert.equal(calls.filter(c => c.url === '/api/chat').length, 0);
  assert.equal(board.state.hasUnfinished, true);
});

test('unauthorized non-JSON response still clears the identity', async () => {
  const { board } = fixture(() => ({ status: 401, json: async () => { throw new Error('HTML'); } }));
  await board.connect('synthetic-token-one');
  await board.send('question');
  assert.equal(board.state.connected, false);
  assert.equal(board.state.pending, null);
  assert.deepEqual(board.state.messages, []);
});

for (const status of [429, 503]) test(`HTTP ${status} retains the frozen request for explicit retry`, async () => {
  let attempts = 0;
  const { board, calls } = fixture(() => ++attempts === 1 ? response({ error: { code: 'TEMPORARY', message: '稍后重试' } }, status) : response(answer));
  await board.connect('synthetic-token-one');
  await board.send('固定请求', 'hybrid', false);
  assert.equal(attempts, 1);
  assert.ok(board.state.pending);
  await board.retry();
  const requests = calls.filter(c => c.url === '/api/chat');
  assert.equal(requests[0].options.body, requests[1].options.body);
  assert.equal(requests[0].options.headers['Idempotency-Key'], requests[1].options.headers['Idempotency-Key']);
});

test('document deletion immediately invalidates every displayed citation, including on failure', async () => {
  const { board } = fixture(() => response({ ...answer, citations: [{ document_id: 'doc', snippet: 'old text' }] }));
  await board.connect('synthetic-token-one');
  await board.send('question');
  board.fetchImpl = async () => { throw new TypeError('unknown deletion result'); };
  await board.deleteDocument('doc');
  assert.deepEqual(board.state.result.citations, []);
  assert.equal(board.state.result.sourcesStale, true);
  assert.deepEqual(board.state.messages.at(-1).result.citations, []);
});

test('202 and uncertain thread deletion remain visible for explicit cleanup retry', async () => {
  const { board } = fixture(() => response(answer));
  await board.connect('synthetic-token-one');
  board.fetchImpl = async () => response({ status: 'deleting' }, 202);
  await board.deleteThread('old');
  assert.deepEqual(board.state.deletingThreads, ['old']);
  board.fetchImpl = async () => { throw new TypeError('network'); };
  await board.deleteThread('old');
  assert.deepEqual(board.state.deletingThreads, ['old']);
});

test('remaining ascending history must be loaded before a follow-up can be appended', async () => {
  const { board } = fixture(() => response(answer));
  await board.connect('synthetic-token-one');
  let requests = 0;
  board.fetchImpl = async () => ++requests === 1 ? response({ messages: [{ role: 'human', content: 'first', turn_status: 'completed' }], next_cursor: 50 }) : response({ messages: [{ role: 'ai', content: 'last', turn_status: 'completed' }], next_cursor: null });
  await board.selectThread('old');
  assert.equal(await board.send('blocked'), false);
  assert.equal(requests, 1);
  await board.moreMessages();
  assert.equal(board.state.messageCursor, null);
  assert.equal(board.state.messages.length, 2);
});

test('late card and full source cannot cross conversation or identity boundaries', async () => {
  const { board } = fixture(() => response(answer));
  await board.connect('one');
  board.state.activeThread = 'thread'; board.state.messages = [{role:'ai',turn_id:'turn'}];
  const slow = gate(); board.fetchImpl = async () => slow.promise;
  const card = board.showResult(0); board.newThread();
  slow.resolve(response({summary:{trace_id:'old'},citations:[]})); await card;
  assert.equal(board.state.result, null); assert.equal(board.state.cardBusy, false);
  board.state.result = {thread_id:'thread',turn_id:'turn',citations:[]};
  const source = gate(); board.fetchImpl = async () => source.promise;
  const reading = board.openCitation('chunk'); board.disconnect();
  source.resolve(response({text:'old source'})); await reading;
  assert.equal(board.state.source, null); assert.equal(board.state.sourceBusy, false);
});

test('deletion blocks a late full-block response from reviving deleted content', async () => {
  const { board } = fixture(() => response(answer)); await board.connect('one');
  board.state.result = {thread_id:'thread',turn_id:'turn',citations:[{document_id:'doc',chunk_id:'chunk'}]};
  const slow = gate(); board.fetchImpl = async (url, options) => options.method === 'DELETE' ? response({status:'deleted'}) : url.includes('/citations/') ? slow.promise : response({documents:[]});
  const reading = board.openCitation('chunk'); await board.deleteDocument('doc');
  slow.resolve(response({text:'deleted source'})); await reading;
  assert.equal(board.state.source, null); assert.deepEqual(board.state.result.citations, []);
});

test('every block expansion revalidates; stale sources lose snippets', async () => {
  const { board } = fixture(() => response(answer)); await board.connect('one');
  board.state.result = {thread_id:'thread',turn_id:'turn',citations:[{chunk_id:'chunk',snippet:'old'}]};
  let reads = 0; board.fetchImpl = async () => ++reads === 1 ? response({text:'current'}) : response({error:{code:'CITATION_STALE',message:'deleted'}},409);
  await board.openCitation('chunk'); assert.equal(board.state.source.text,'current');
  await board.openCitation('chunk');
  assert.equal(reads,2); assert.equal(board.state.source,null); assert.equal(board.state.result.citations[0].snippet, undefined);
});

test('late memory list cannot enter a new identity', async () => {
  const { board } = fixture(() => response(answer)); await board.connect('one');
  const slow = gate(); board.fetchImpl = async url => url.endsWith('/settings') ? response({global_enabled:true,enabled:true,effective_enabled:true,version:1}) : slow.promise;
  const loading = board.refreshMemory(); await Promise.resolve(); board.disconnect();
  slow.resolve(response({memories:[{memory_id:'old',value:'private'}],version:1,next_cursor:null})); await loading;
  assert.deepEqual(board.state.memories, []); assert.equal(board.state.memorySettings,null);
});

test('disabled memory does not read content; mutation invalidates current card and block', async () => {
  const { board } = fixture(() => response(answer)); await board.connect('one');
  const calls=[]; board.fetchImpl=async(url,options)=>{ calls.push({url,options}); return response({global_enabled:false,enabled:false,effective_enabled:false,version:1}); };
  await board.refreshMemory(); assert.deepEqual(calls.map(c=>c.url),['/api/memories/settings']);
  board.state.result={citations:[]}; board.state.source={text:'old'};
  await board.deleteMemory('id');
  assert.equal(board.state.result,null); assert.equal(board.state.source,null); assert.deepEqual(board.state.memories,[]);
});

test('memory pagination refuses to merge pages from different revisions', async () => {
  const { board } = fixture(() => response(answer)); await board.connect('one');
  board.state.memories=[{memory_id:'old',value:'old'}]; board.state.memoryListVersion=1; board.state.memoryCursor='cursor';
  board.fetchImpl=async url => url.endsWith('/settings') ? response({global_enabled:true,enabled:true,effective_enabled:true,version:2}) : response({version:2,status:'enabled',memories:[{memory_id:'new',value:'new'}],next_cursor:'another'});
  await board.refreshMemory(true);
  assert.deepEqual(board.state.memories,[]); assert.equal(board.state.memoryCursor,null); assert.match(board.state.notice,/版本已变化/);
});
