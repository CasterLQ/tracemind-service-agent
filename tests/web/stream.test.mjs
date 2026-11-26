import test from 'node:test';
import assert from 'node:assert/strict';
import { Workbench } from '../../frontend/src/state/state.mjs';
import { consumeEvents } from '../../frontend/src/state/stream.mjs';

const thread = 'a'.repeat(32), turn = 'b'.repeat(32), key = 'c'.repeat(32);
const json = value => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } });
const event = (type, payload = {}, sequence = undefined) => ({ type, payload, ...(sequence ? { sequence } : {}) });
const accepted = event('accepted', { thread_id: thread, turn_id: turn });
const terminal = event('terminal', { status: 'completed', outcome: 'answered' }, 4);
const complete = [accepted, event('planning', { stage: 'route', status: 'running' }, 2), event('evidence_checked', { status: 'sufficient', count: 1 }, 3), terminal];
test('graph retrieval progress is accepted before the terminal event', async () => {
  const seen = [];
  await consumeEvents(stream([event('graph_retrieved', { status: 'used', count: 2 }, 1), terminal]), value => { seen.push(value); return value.type === 'terminal'; });
  assert.equal(seen[0].type, 'graph_retrieved');
  assert.equal(seen[0].payload.count, 2);
});
function stream(events) {
  const bytes = new TextEncoder().encode(': heartbeat\r\n\r\n' + events.map(e => `${e.sequence ? `id: ${e.sequence}\r\n` : ''}event: ${e.type}\r\ndata: ${JSON.stringify(e)}\r\n\r\n`).join(''));
  return new Response(new ReadableStream({ start(controller) {
    for (let i = 0; i < bytes.length; i += 7) controller.enqueue(bytes.slice(i, i + 7));
    controller.close();
  }}), { headers: { 'Content-Type': 'text/event-stream' } });
}
function fixture(handle) {
  const calls = [];
  const board = new Workbench({ streaming: true, keyFactory: () => key, fetchImpl: async (url, options) => {
    calls.push({ url, options });
    if (url === '/api/chat/stream' || url.includes('/events')) return handle(url, options);
    if (url === '/api/chat') return json({ answer: '旧非流式回答', thread_id: thread, turn_id: turn, citations: [] });
    if (url.includes(`/turns/${turn}`)) return json({ status: 'completed', summary: { trace_id: 'request-trace', outcome: 'answered', agent_steps: 1 }, citations: [], memory_state: 'disabled' });
    if (url.includes('/messages')) return json({ messages: [{ role: 'ai', content: '已保存的回答：中文', turn_id: turn, sequence: 2, turn_status: 'completed' }], next_cursor: null });
    if (url.startsWith('/api/documents')) return json({ documents: [] });
    if (url.startsWith('/api/conversations')) return json({ conversations: [], next_cursor: null });
    return json({ status: 'ok' });
  }});
  return { board, calls };
}

test('streaming waits for terminal then reads the same saved turn without another POST', async () => {
  const { board, calls } = fixture(() => stream(complete));
  await board.connect('synthetic-access-token');
  await board.send('资料是什么？');
  assert.equal(calls.filter(c => c.url === '/api/chat/stream').length, 1);
  assert.equal(calls.filter(c => c.url === '/api/chat').length, 0);
  assert.equal(board.state.messages.at(-1).content, '已保存的回答：中文');
  assert.equal(board.state.result.trace_id, 'request-trace');
  assert.equal(board.state.progress.at(-1).type, 'terminal');
  assert.equal(board.state.streamStatus, 'completed');
  assert.equal(board.state.pending, null);
  assert.ok(calls.some(c => c.url.includes(`/turns/${turn}`)));
});

test('broken POST reconnects with GET; explicit retry retains identical original key and body', async () => {
  let posts = 0;
  const interrupted = event('error', { code: 'TURN_INTERRUPTED', may_resume_with_same_key: true, new_request_required: false });
  const { board, calls } = fixture(url => url.includes('/events') ? stream([interrupted]) : stream(++posts === 1 ? complete.slice(0, 2) : complete));
  await board.connect('synthetic-access-token');
  await board.send('保留原始请求');
  assert.equal(posts, 1);
  assert.equal(calls.filter(c => c.url.includes('/events')).length, 1);
  assert.equal(board.state.pending.key, key);
  await board.reconnect();
  assert.equal(posts, 1);
  await board.retry();
  assert.equal(posts, 2);
  const requests = calls.filter(c => c.url === '/api/chat/stream');
  assert.equal(requests[0].options.body, requests[1].options.body);
  assert.equal(requests[0].options.headers['Idempotency-Key'], requests[1].options.headers['Idempotency-Key']);
  assert.equal(board.state.messages.filter(m => m.role === 'human').length, 1);
  assert.equal(board.state.messages.filter(m => m.role === 'ai').length, 1);
});

test('late stream from an old identity cannot restore progress or answer', async () => {
  let resolve;
  const gate = new Promise(r => { resolve = r; });
  const { board } = fixture(async () => { await gate; return stream(complete); });
  await board.connect('synthetic-access-token');
  const sending = board.send('旧身份的消息');
  await board.connect('synthetic-second-token');
  resolve();
  await sending;
  assert.deepEqual(board.state.messages, []);
  assert.deepEqual(board.state.progress, []);
  assert.equal(board.state.pending, null);
  assert.equal(board.state.result, null);
});

test('a network error followed by an empty completed GET observes at most once', async () => {
  const bytes = new TextEncoder().encode(`event: accepted\ndata: ${JSON.stringify(accepted)}\n\n`);
  let first = true;
  const { board, calls } = fixture(url => {
    if (url.includes('/events')) return stream([]);
    return new Response(new ReadableStream({ pull(controller) {
      if (first) { first = false; controller.enqueue(bytes); }
      else controller.error(new TypeError('connection lost'));
    }}), { headers: { 'Content-Type': 'text/event-stream' } });
  });
  await board.connect('synthetic-access-token');
  await board.send('原连接中断但后台已提交');
  assert.equal(calls.filter(c => c.url.includes('/events')).length, 1);
  assert.equal(board.state.messages.at(-1).content, '已保存的回答：中文');
});

test('decoder preserves split UTF-8, ignores comments, and rejects unbounded or mismatched frames', async () => {
  const seen = [];
  await consumeEvents(stream([event('planning', { stage: 'route', label: '中文分片' }, 1), terminal]), e => { seen.push(e); return e.type === 'terminal'; });
  assert.equal(seen[0].payload.label, '中文分片');
  assert.equal(seen.length, 2);
  await assert.rejects(consumeEvents(stream([event('planning', { label: 'x'.repeat(17000) }, 1)]), () => {}), /STREAM_FRAME_TOO_LARGE/);
  const bad = new Response(`id: 2\nevent: terminal\ndata: ${JSON.stringify(terminal)}\n\n`, { headers: { 'Content-Type': 'text/event-stream' } });
  await assert.rejects(consumeEvents(bad, () => {}), /INVALID_STREAM/);
});

test('explicit disconnect of progress does not automatically open another connection', async () => {
  const { board, calls } = fixture((url, options) => {
    if (url.includes('/events')) return stream([]);
    return new Response(new ReadableStream({ start(controller) {
      controller.enqueue(new TextEncoder().encode(`event: accepted\ndata: ${JSON.stringify(accepted)}\n\n`));
      options.signal.addEventListener('abort', () => controller.error(new DOMException('Aborted', 'AbortError')));
    }}), { headers: { 'Content-Type': 'text/event-stream' } });
  });
  await board.connect('synthetic-access-token');
  const sending = board.send('断开进度连接');
  await new Promise(resolve => setImmediate(resolve));
  board.stopStream();
  await sending;
  assert.equal(calls.filter(c => c.url.includes('/events')).length, 0);
  assert.equal(board.state.pending.key, key);
});

test('HTTP expired-turn response ends same-key retry eligibility', async () => {
  const { board } = fixture(() => new Response(JSON.stringify({ error: { code: 'TURN_INTERRUPTED', message: '原请求已超时，请用新请求键重新提交。' } }), { status: 409, headers: { 'Content-Type': 'application/json' } }));
  await board.connect('synthetic-access-token');
  await board.send('已过期的请求');
  assert.equal(board.state.pending, null);
  assert.equal(board.state.messages[0].turn_status, 'interrupted');
});

test('a successful stream retains saved sequence as the next message-read cursor', async () => {
  const { board, calls } = fixture(() => stream(complete));
  await board.connect('synthetic-access-token');
  await board.send('第一轮');
  await board.send('第二轮');
  const reads = calls.filter(c => c.url.includes('/messages'));
  assert.equal(reads[0].url.endsWith('after=0'), true);
  assert.equal(reads[1].url.endsWith('after=2'), true);
  assert.equal(board.state.messages.at(-1).sequence, 2);
});
