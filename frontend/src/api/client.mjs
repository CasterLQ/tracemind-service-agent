/* Same-origin transport only. Tokens stay with callers; writes never auto-retry. */
const retryCodes = new Set(['TURN_BUSY', 'MODEL_UNAVAILABLE', 'MODEL_EMPTY_RESPONSE',
  'CHECKPOINT_UNAVAILABLE', 'STORAGE_UNAVAILABLE', 'REQUEST_TIMEOUT', 'THREAD_LIMIT']);

export class ApiError extends Error {
  constructor(code, message, trace = null, retryable = false, status = 0) {
    super(message);
    this.name = 'ApiError'; this.code = code; this.trace_id = trace;
    this.retryable = retryable; this.status = status;
  }
}

export async function request(path, options = {}) {
  const { token = '', json, fetchImpl = globalThis.fetch.bind(globalThis),
    isCurrent = () => true, onUnauthorized, acceptFailure = false,
    responseType = 'json', stream, timeoutMs = 190000, ...init } = options;
  if (!/^\/(?:api(?:\/|$|\?)|health(?:$|\?))/.test(path) || path.includes('\\')) {
    throw new ApiError('INVALID_ENDPOINT', '只允许访问当前服务的API。');
  }
  const controller = new AbortController();
  const abort = () => controller.abort(init.signal?.reason);
  if (init.signal?.aborted) abort();
  else init.signal?.addEventListener('abort', abort, { once: true });
  const timeout = timeoutMs > 0 ? setTimeout(() => controller.abort(), timeoutMs) : null;
  const current = () => {
    if (!isCurrent()) throw new ApiError('STALE_VIEW', '');
  };
  try {
    const headers = new Headers(init.headers);
    if (token) headers.set('Authorization', 'Bearer ' + token);
    if (json !== undefined) headers.set('Content-Type', 'application/json');
    else if (init.body instanceof FormData) headers.delete('Content-Type');
    const response = await fetchImpl(path, { ...init, cache: 'no-store', headers,
      signal: controller.signal, body: json !== undefined ? JSON.stringify(json) : init.body });
    current();
    if (response.status === 401 && onUnauthorized) {
      onUnauthorized(); current();
    }
    if (response.ok && stream) {const result = await stream(response); current(); return result;}
    if (response.ok && responseType === 'blob') {
      const blob = await response.blob(); current(); return blob;
    }
    if (response.status === 204) return null;
    let value;
    try { value = await response.json(); }
    catch { throw new ApiError('INVALID_RESPONSE', '服务返回了无法识别的响应，请检查服务状态。', null, true, response.status); }
    current();
    if (!response.ok && !acceptFailure) {
      const error = value?.error || {};
      throw new ApiError(error.code || `HTTP_${response.status}`, error.message || '服务暂不可用，请稍后重试。',
        error.trace_id || response.headers.get('x-trace-id'),
        error.code !== 'TURN_INTERRUPTED' && (retryCodes.has(error.code) || response.status >= 500 || response.status === 429), response.status);
    }
    return value;
  } catch (error) {
    current();
    if (error instanceof ApiError || (init.signal?.aborted && error?.name === 'AbortError')) throw error;
    throw new ApiError('NETWORK_UNCERTAIN', '连接超时或网络中断。服务端可能仍在处理，请使用原请求重试。', null, true);
  } finally {
    if (timeout) clearTimeout(timeout);
    init.signal?.removeEventListener('abort', abort);
  }
}
