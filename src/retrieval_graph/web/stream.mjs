/* Bounded SSE decoding. No credentials, storage or generation retries live here. */
const allowed = new Set(['accepted', 'planning', 'tool_started', 'tool_finished', 'graph_retrieved', 'evidence_checked', 'terminal', 'error']);
export async function consumeEvents(response, onEvent) {
  if (!response.body || !response.headers.get('content-type')?.includes('text/event-stream')) {
    throw new Error('INVALID_STREAM');
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8', { fatal: true });
  let line = '', parts = [], type = '', identifier = '', size = 0, skipLF = false;
  const dispatch = () => {
    if (!parts.length) { type = ''; identifier = ''; size = 0; return false; }
    const value = JSON.parse(parts.join('\n'));
    if (!value || typeof value !== 'object' || !allowed.has(value.type) || (type && type !== value.type) || !value.payload || typeof value.payload !== 'object' || Array.isArray(value.payload)) throw new Error('INVALID_STREAM');
    if (identifier && (!/^(?:[1-9]\d?|1\d\d|200)$/.test(identifier) || value.sequence !== Number(identifier))) throw new Error('INVALID_STREAM');
    if (value.sequence !== undefined && (!Number.isInteger(value.sequence) || value.sequence < 1 || value.sequence > 200)) throw new Error('INVALID_STREAM');
    const stop = onEvent(value) === true;
    parts = []; type = ''; identifier = ''; size = 0;
    return stop;
  };
  const acceptLine = () => {
    const current = line; line = '';
    if (!current) return dispatch();
    size += current.length;
    if (size > 16384) throw new Error('STREAM_FRAME_TOO_LARGE');
    if (current.startsWith(':')) return false;
    const colon = current.indexOf(':');
    const field = colon === -1 ? current : current.slice(0, colon);
    let value = colon === -1 ? '' : current.slice(colon + 1);
    if (value.startsWith(' ')) value = value.slice(1);
    if (field === 'data') parts.push(value);
    if (field === 'event') type = value;
    if (field === 'id') identifier = value;
    return false;
  };
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) { decoder.decode(); return false; }
      const text = decoder.decode(value, { stream: true });
      for (const char of text) {
        if (skipLF && char === '\n') { skipLF = false; continue; }
        skipLF = char === '\r';
        if (char === '\r' || char === '\n') { if (acceptLine()) return true; }
        else {
          line += char;
          if (line.length + size > 16384) throw new Error('STREAM_FRAME_TOO_LARGE');
        }
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}
