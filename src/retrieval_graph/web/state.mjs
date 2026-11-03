/* Page-memory state only. This module never writes credentials or data to storage. */
import { consumeEvents } from './stream.mjs';
class ApiError extends Error {
  constructor(code, message, trace = null, retryable = false) {
    super(message);
    this.code = code;
    this.trace_id = trace;
    this.retryable = retryable;
  }
}
const stale = () => new ApiError('STALE_VIEW', '');
const initial = () => ({ connected: false, connecting: false, health: 'unknown', documents: [], threads: [], threadCursor: null,
  messages: [], messageCursor: null, activeThread: null, busy: false, documentBusy: false, loadingHistory: false,
  hasUnfinished: false, pending: null, result: null, error: null, notice: null, deletingThreads: [],
  cardBusy: false, cardTurn: null, source: null, sourceBusy: false,
  memories: [], memorySettings: null, memoryCursor: null, memoryBusy: false,
  progress: [], streamStatus: 'idle', jobs: [], asyncIngest: false, jobsBusy: false });
const retryCodes = new Set(['TURN_BUSY', 'TURN_INTERRUPTED', 'MODEL_UNAVAILABLE', 'MODEL_EMPTY_RESPONSE',
  'CHECKPOINT_UNAVAILABLE', 'STORAGE_UNAVAILABLE', 'REQUEST_TIMEOUT', 'THREAD_LIMIT']);
const messageFor = (error) => ({ code: error.code || 'NETWORK_UNCERTAIN', message: error.message || '连接中断，请重试。', trace_id: error.trace_id || null });

export class Workbench {
  #token = '';
  #epoch = 0;
  #view = 0;
  #documents = 0;
  #threads = 0;
  #controllers = new Set();
  #cards = 0;
  #sources = 0;
  #memory = 0;
  #streamController = null;
  #streamStopped = false;
  #jobTimer = null;
  #jobs = 0;
  #jobRefreshRequested = false;
  constructor({ fetchImpl = globalThis.fetch.bind(globalThis), onChange = () => {}, keyFactory = null, streaming = false } = {}) {
    this.fetchImpl = fetchImpl;
    this.onChange = onChange;
    this.streaming = streaming;
    this.keyFactory = keyFactory || (() => Array.from(globalThis.crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join(''));
    this.state = initial();
  }
  emit() { this.onChange(this.state); }
  #current(epoch, view = this.#view) { return epoch === this.#epoch && view === this.#view; }
  #fail(error, epoch) {
    if (epoch !== this.#epoch || error.code === 'STALE_VIEW') return;
    this.state.error = messageFor(error);
    this.emit();
  }
  clearError() { this.state.error = null; this.state.notice = null; this.emit(); }
  async showResult(index) {
    const message = this.state.messages[index];
    const turn = message?.turn_id || message?.result?.turn_id;
    const thread = this.state.activeThread;
    if (!turn || !thread) return;
    const epoch = this.#epoch, view = this.#view, ticket = ++this.#cards;
    this.#sources += 1;
    Object.assign(this.state, { result: null, source: null, sourceBusy: false, cardBusy: true, cardTurn: turn }); this.emit();
    try {
      const value = await this.#request(`/api/conversations/${encodeURIComponent(thread)}/turns/${encodeURIComponent(turn)}`, {}, epoch);
      if (!this.#current(epoch, view) || ticket !== this.#cards) return;
      this.state.result = value.summary ? { ...value.summary, thread_id: thread, turn_id: turn, citations: value.citations, historical: true, memory_state: value.memory_state } : null;
      if (!value.summary) this.state.notice = `此轮次状态为 ${value.status}，没有已完成的回答卡片。`;
    } catch (error) { if (this.#current(epoch, view) && ticket === this.#cards) this.#fail(error, epoch); }
    finally { if (this.#current(epoch, view) && ticket === this.#cards) { this.state.cardBusy = false; this.emit(); } }
  }
  async openCitation(chunk) {
    const result = this.state.result;
    if (!result?.turn_id || !result.thread_id) return;
    const epoch = this.#epoch, view = this.#view, ticket = ++this.#sources;
    this.state.source = null; this.state.sourceBusy = true; this.emit();
    try {
      const value = await this.#request(`/api/conversations/${encodeURIComponent(result.thread_id)}/turns/${encodeURIComponent(result.turn_id)}/citations/${encodeURIComponent(chunk)}`, {}, epoch);
      if (this.#current(epoch, view) && ticket === this.#sources) this.state.source = value;
    } catch (error) {
      if (!this.#current(epoch, view) || ticket !== this.#sources) return;
      if (error.code === 'CITATION_STALE' || error.code === 'NOT_FOUND') {
        this.state.result = { ...result, citations: result.citations.map(c => c.chunk_id === chunk ? { ...c, snippet: undefined, source_status: 'stale' } : c) };
      }
      this.#fail(error, epoch);
    } finally { if (this.#current(epoch, view) && ticket === this.#sources) { this.state.sourceBusy = false; this.emit(); } }
  }
  closeSource() { this.#sources += 1; this.state.source = null; this.state.sourceBusy = false; this.emit(); }
  disconnect(message = null) {
    clearTimeout(this.#jobTimer); this.#jobTimer = null; this.#jobs += 1; this.#jobRefreshRequested = false;
    this.#epoch += 1; this.#view += 1; this.#documents += 1; this.#threads += 1;
    this.#cards += 1; this.#sources += 1; this.#memory += 1;
    for (const controller of this.#controllers) controller.abort();
    this.#controllers.clear(); this.#token = '';
    this.state = initial(); this.state.notice = message; this.emit();
  }
  async #request(url, options = {}, epoch = this.#epoch, acceptFailure = false, streamHandler = null) {
    const controller = new AbortController();
    this.#controllers.add(controller);
    if (streamHandler) this.#streamController = controller;
    const timeout = setTimeout(() => controller.abort(), streamHandler || (options.method && options.method !== 'GET') ? 190000 : 15000);
    const token = this.#token;
    try {
      const response = await this.fetchImpl(url, { ...options, cache: 'no-store', signal: controller.signal,
        headers: { ...options.headers, Authorization: `Bearer ${token}` } });
      if (epoch !== this.#epoch) throw stale();
      if (response.status === 401) {
        this.disconnect('访问令牌无效或已失效，请重新连接。');
        throw stale();
      }
      if (response.ok && streamHandler) return await streamHandler(response);
      let value;
      try { value = await response.json(); } catch { throw new ApiError('INVALID_RESPONSE', '服务返回了无法识别的响应；请检查服务状态后重试。', null, true); }
      if (epoch !== this.#epoch) throw stale();
      if (!response.ok && !acceptFailure) {
        const error = value.error || {};
        throw new ApiError(error.code || `HTTP_${response.status}`, error.message || '服务暂不可用，请稍后重试。', error.trace_id || response.headers.get('x-trace-id'), error.code !== 'TURN_INTERRUPTED' && (retryCodes.has(error.code) || response.status >= 500 || response.status === 429));
      }
      return value;
    } catch (error) {
      if (epoch !== this.#epoch) throw stale();
      if (error instanceof ApiError) throw error;
      throw new ApiError('NETWORK_UNCERTAIN', '连接超时或网络中断。服务端可能仍在处理，请使用原请求重试，不要重复发送。', null, true);
    } finally {
      clearTimeout(timeout); this.#controllers.delete(controller);
      if (this.#streamController === controller) this.#streamController = null;
    }
  }
  async connect(token) {
    this.disconnect();
    const epoch = this.#epoch;
    if (!token.trim()) { this.#fail(new ApiError('TOKEN_REQUIRED', '请输入访问令牌。'), epoch); return false; }
    this.#token = token.trim(); this.state.connecting = true; this.emit();
    try {
      const [documents, threads, health, jobs] = await Promise.all([
        this.#request('/api/documents', {}, epoch), this.#request('/api/conversations?limit=25', {}, epoch),
        this.#request('/health', {}, epoch, true).catch(() => ({ status: 'unavailable' })),
        this.#request('/api/document-jobs', {}, epoch),
      ]);
      if (!this.#current(epoch)) return false;
      Object.assign(this.state, { connected: true, connecting: false, documents: documents.documents,
        threads: threads.conversations, threadCursor: threads.next_cursor, health: health.status,
        asyncIngest: jobs.enabled === true, jobs: Array.isArray(jobs.jobs) ? jobs.jobs : [] });
      this.#scheduleJobs();
      this.emit(); return true;
    } catch (error) {
      if (epoch !== this.#epoch) return false;
      this.disconnect(); this.state.error = messageFor(error); this.emit(); return false;
    }
  }
  async refreshDocuments() {
    if (!this.state.connected) return;
    const epoch = this.#epoch, ticket = ++this.#documents;
    try {
      const value = await this.#request('/api/documents', {}, epoch);
      if (epoch === this.#epoch && ticket === this.#documents) { this.state.documents = value.documents; this.emit(); }
    } catch (error) { this.#fail(error, epoch); }
  }
  #scheduleJobs() {
    clearTimeout(this.#jobTimer); this.#jobTimer = null;
    if (this.state.connected && this.state.asyncIngest && this.state.jobs.some(j => ['queued', 'running'].includes(j.status))) {
      this.#jobTimer = setTimeout(() => { void this.refreshJobs(); }, 3000);
    }
  }
  async refreshJobs() {
    if (!this.state.connected) return;
    if (this.state.jobsBusy) { this.#jobRefreshRequested = true; return; }
    const epoch = this.#epoch, ticket = ++this.#jobs;
    this.state.jobsBusy = true; this.emit();
    try {
      const value = await this.#request('/api/document-jobs', {}, epoch);
      if (epoch !== this.#epoch || ticket !== this.#jobs) return;
      const previous = new Map(this.state.jobs.map(j => [j.job_id, j.status]));
      this.state.asyncIngest = value.enabled === true;
      this.state.jobs = Array.isArray(value.jobs) ? value.jobs : [];
      if (this.state.jobs.some(j => j.status === 'completed' && previous.get(j.job_id) !== 'completed')) await this.refreshDocuments();
    } catch (error) { this.#fail(error, epoch); }
    finally {
      if (epoch === this.#epoch && ticket === this.#jobs) {
        this.state.jobsBusy = false; this.emit();
        if (this.#jobRefreshRequested) { this.#jobRefreshRequested = false; await this.refreshJobs(); }
        else this.#scheduleJobs();
      }
    }
  }
  async retryJob(job) {
    if (!this.state.connected || this.state.documentBusy || this.state.busy) return;
    const epoch = this.#epoch;
    this.state.documentBusy = true; this.emit();
    try {
      await this.#request(`/api/document-jobs/${encodeURIComponent(job)}/retry`, { method: 'POST' }, epoch);
      if (epoch !== this.#epoch) return;
      this.state.notice = '导入任务已重新排队。'; await this.refreshJobs();
    } catch (error) { this.#fail(error, epoch); }
    finally { if (epoch === this.#epoch) { this.state.documentBusy = false; this.emit(); } }
  }
  async refreshThreads(more = false) {
    if (!this.state.connected) return;
    const epoch = this.#epoch, ticket = ++this.#threads;
    const cursor = more ? this.state.threadCursor : null;
    if (more && !cursor) return;
    try {
      const value = await this.#request('/api/conversations?limit=25' + (cursor ? `&after=${encodeURIComponent(cursor)}` : ''), {}, epoch);
      if (epoch !== this.#epoch || ticket !== this.#threads) return;
      const rows = more ? [...this.state.threads, ...value.conversations] : value.conversations;
      this.state.threads = Array.from(new Map(rows.map(r => [r.thread_id, r])).values());
      this.state.threadCursor = value.next_cursor; this.emit();
    } catch (error) { this.#fail(error, epoch); }
  }
  newThread(discard = false) {
    if (!this.state.connected || this.state.busy) return false;
    if (this.state.pending && !discard) return false;
    this.#view += 1;
    this.#cards += 1; this.#sources += 1;
    Object.assign(this.state, { activeThread: null, messages: [], result: null, pending: null, messageCursor: null,
      hasUnfinished: false, loadingHistory: false, error: null, notice: null, cardBusy: false, cardTurn: null, source: null, sourceBusy: false, progress: [], streamStatus: 'idle' });
    this.emit(); return true;
  }
  async selectThread(thread) {
    if (!this.state.connected || this.state.busy || this.state.pending) return;
    this.#view += 1;
    this.#cards += 1; this.#sources += 1;
    Object.assign(this.state, { activeThread: thread, messages: [], result: null, messageCursor: null,
      hasUnfinished: false, error: null, loadingHistory: true, cardBusy: false, cardTurn: null, source: null, sourceBusy: false, progress: [], streamStatus: 'idle' });
    this.emit(); await this.#loadMessages(false);
  }
  async moreMessages() {
    if (this.state.loadingHistory || !this.state.messageCursor) return;
    this.state.loadingHistory = true; this.emit(); await this.#loadMessages(true);
  }
  async #loadMessages(more) {
    const epoch = this.#epoch, view = this.#view, thread = this.state.activeThread;
    const cursor = more ? this.state.messageCursor : 0;
    try {
      const value = await this.#request(`/api/conversations/${encodeURIComponent(thread)}/messages?limit=50&after=${cursor || 0}`, {}, epoch);
      if (!this.#current(epoch, view)) return;
      this.state.messages = more ? [...this.state.messages, ...value.messages] : value.messages;
      this.state.messageCursor = value.next_cursor;
      this.state.hasUnfinished = this.state.messages.some(m => m.turn_status === 'running');
    } catch (error) { if (this.#current(epoch, view)) this.#fail(error, epoch); }
    finally { if (this.#current(epoch, view)) { this.state.loadingHistory = false; this.emit(); } }
  }
  async send(message, mode = 'dense', skipMemory = true, scope = {}) {
    if (!this.state.connected || this.state.busy || this.state.pending) return false;
    if (this.state.loadingHistory || this.state.messageCursor || this.state.hasUnfinished) {
      this.#fail(new ApiError('HISTORY_NOT_READY', '请先加载剩余记录；会话有未完成请求时，可回到原页面重试或另开对话。'), this.#epoch); return false;
    }
    message = message.trim();
    if (!message) return false;
    const body = { message, retrieval_mode: mode };
    if (this.state.activeThread) body.thread_id = this.state.activeThread;
    if (skipMemory) body.memory_enabled = false;
    if (scope.knowledge_model && scope.knowledge_version) Object.assign(body, scope);
    const pending = { key: this.keyFactory(), body: JSON.stringify(body), after: Math.max(0, ...this.state.messages.map(m => m.sequence || 0)), cursor: 0 };
    this.#cards += 1; this.#sources += 1;
    Object.assign(this.state, { result: null, source: null, cardBusy: false, sourceBusy: false, cardTurn: null, progress: [], streamStatus: 'idle' });
    this.state.pending = pending;
    this.state.messages.push({ local_id: pending.key, role: 'human', content: message, turn_status: 'running' });
    await this.#chat(pending); return true;
  }
  async retry() { if (this.state.pending && !this.state.busy) await this.#chat(this.state.pending); }
  async reconnect() {
    if (this.state.pending?.thread && this.state.pending?.turn && !this.state.busy) await this.#chat(this.state.pending, true);
  }
  stopStream() { this.#streamStopped = true; this.#streamController?.abort(); }
  async #streamChat(pending, epoch, view, observeOnly) {
    this.#streamStopped = false;
    let observed = observeOnly;
    const current = () => this.#current(epoch, view) && this.state.pending === pending;
    const read = async (observe) => {
      if (observe) observed = true;
      this.state.streamStatus = observe ? 'reconnecting' : 'connecting'; this.emit();
      const path = observe ? `/api/conversations/${pending.thread}/turns/${pending.turn}/events?after=${pending.cursor}` : '/api/chat/stream';
      const options = observe ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': pending.key }, body: pending.body };
      return await this.#request(path, options, epoch, false, response => consumeEvents(response, event => {
        if (!current()) throw stale();
        const { payload, type, sequence } = event;
        if (type === 'error') {
          if (payload.status === 401) { this.disconnect('访问令牌失效，请重新连接。'); throw stale(); }
          const retryable = payload.new_request_required !== true && (payload.may_resume_with_same_key === true || retryCodes.has(payload.code) || payload.status >= 500);
          throw new ApiError(payload.code || 'STREAM_ERROR', payload.new_request_required ? '原请求已不可恢复，请另开请求。' : payload.code === 'TURN_INTERRUPTED' ? '执行已中断。可只读观察状态，或使用原请求重试。' : '执行状态已变化，请查看错误编号并重新确认来源或会话。', null, retryable);
        }
        if (type === 'accepted') {
          if (!/^[a-f0-9]{32}$/.test(payload.thread_id) || !/^[a-f0-9]{32}$/.test(payload.turn_id) || (pending.turn && (pending.turn !== payload.turn_id || pending.thread !== payload.thread_id))) throw new ApiError('INVALID_STREAM', '轮次标识不一致，请重新连接。');
          pending.thread = payload.thread_id; pending.turn = payload.turn_id;
          this.state.activeThread = pending.thread;
        }
        if (sequence !== undefined && sequence <= pending.cursor) return false;
        if (sequence !== undefined) pending.cursor = sequence;
        // Keep at most one handshake alongside 199 journal stages and terminal.
        if (!(type === 'accepted' && this.state.progress.some(e => e.type === 'accepted'))) {
          this.state.progress = [...this.state.progress, event].slice(-200);
        }
        this.state.streamStatus = type === 'terminal' ? 'reading_result' : 'running'; this.emit();
        return type === 'terminal';
      }));
    };
    let completed;
    try { completed = await read(observeOnly); }
    catch (error) {
      if (!current() || this.#streamStopped || !error.retryable || error.code !== 'NETWORK_UNCERTAIN' || observeOnly || !pending.turn) throw error;
      completed = await read(true);
    }
    if (!completed && !observed && pending.turn) completed = await read(true);
    if (!current()) throw stale();
    if (!pending.thread || !pending.turn) throw new ApiError('NETWORK_UNCERTAIN', '连接在确认轮次前中断，请使用原请求重试。', null, true);
    // A consumed terminal may be absent on a read-only reconnect; the committed card is authoritative.
    const path = `/api/conversations/${pending.thread}/turns/${pending.turn}`;
    const detail = await this.#request(path, {}, epoch);
    if (!current()) throw stale();
    if (detail.status !== 'completed' || !detail.summary) throw new ApiError('TURN_INTERRUPTED', '轮次尚未完成，请稍后观察或使用原请求重试。', null, true);
    let after = pending.after;
    for (let page = 0; page < 100; page++) {
      const messages = await this.#request(`/api/conversations/${pending.thread}/messages?limit=100&after=${after}`, {}, epoch);
      if (!current()) throw stale();
      const saved = messages.messages.find(m => m.turn_id === pending.turn && m.role === 'ai');
      if (saved) {
        pending.savedSequence = saved.sequence;
        return { ...detail.summary, answer: saved.content, thread_id: pending.thread, turn_id: pending.turn, citations: detail.citations, memory_state: detail.memory_state };
      }
      if (!messages.next_cursor || messages.next_cursor <= after) break;
      after = messages.next_cursor;
    }
    throw new ApiError('INVALID_RESPONSE', '已提交轮次的消息暂不可读，请只读重连后再查看。', null, true);
  }
  async #chat(pending, observeOnly = false) {
    const epoch = this.#epoch, view = this.#view;
    this.state.busy = true; this.state.error = null; this.state.notice = null; this.emit();
    try {
      const value = this.streaming ? await this.#streamChat(pending, epoch, view, observeOnly) : await this.#request('/api/chat', { method: 'POST', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': pending.key }, body: pending.body }, epoch);
      if (!this.#current(epoch, view) || this.state.pending !== pending) return;
      this.state.activeThread = value.thread_id;
      const user = this.state.messages.find(m => m.local_id === pending.key);
      if (user) user.turn_status = 'completed';
      this.state.messages.push({ role: 'ai', content: value.answer, turn_status: 'completed', turn_id: value.turn_id, sequence: pending.savedSequence, result: value });
      this.state.result = value; this.state.pending = null;
      if (this.streaming) this.state.streamStatus = 'completed';
      if (!this.state.threads.some(t => t.thread_id === value.thread_id)) this.state.threads.unshift({ thread_id: value.thread_id });
    } catch (error) {
      if (!this.#current(epoch, view)) return;
      if (this.streaming) this.state.streamStatus = 'interrupted';
      if (!error.retryable) {
        this.state.pending = null;
        const user = this.state.messages.find(m => m.local_id === pending.key);
        if (user) user.turn_status = 'interrupted';
      }
      this.#fail(error, epoch);
    } finally { if (this.#current(epoch, view)) { this.state.busy = false; this.emit(); } }
  }
  #invalidateCitations(document) {
    this.#cards += 1; this.#sources += 1;
    this.state.source = null; this.state.sourceBusy = false; this.state.cardBusy = false;
    const invalidate = result => result && result.citations?.some(c => c.document_id === document) ? { ...result, citations: [], sourcesStale: true } : result;
    this.state.result = invalidate(this.state.result);
    this.state.messages = this.state.messages.map(m => ({ ...m, result: invalidate(m.result) }));
  }
  async upload(file, scope = {}) {
    if (!this.state.connected || this.state.documentBusy || this.state.busy || !file) return;
    const epoch = this.#epoch;
    this.state.documentBusy = true; this.state.error = null; this.emit();
    try {
      const form = new FormData(); form.append('file', file);
      if (scope.knowledge_model && scope.knowledge_version) {form.append('knowledge_model', scope.knowledge_model); form.append('knowledge_version', scope.knowledge_version);}
      const value = await this.#request(this.state.asyncIngest ? '/api/document-jobs' : '/api/documents', { method: 'POST', body: form }, epoch);
      if (epoch !== this.#epoch) return;
      this.state.notice = value.status === 'ready' ? '资料已就绪，可以开始提问。重复文件会复用已有索引。' : this.state.asyncIngest ? '上传已保存，后台任务将完成解析和索引。' : '已提交资料，请刷新列表查看状态。';
      if (this.state.asyncIngest) await this.refreshJobs();
      else await this.refreshDocuments();
    } catch (error) { this.#fail(error, epoch); }
    finally { if (epoch === this.#epoch) { this.state.documentBusy = false; this.emit(); } }
  }
  async deleteDocument(document) {
    if (!this.state.connected || this.state.documentBusy || this.state.busy) return;
    const epoch = this.#epoch;
    this.state.documentBusy = true; this.#documents += 1; this.#invalidateCitations(document); this.emit();
    try {
      await this.#request(`/api/documents/${encodeURIComponent(document)}`, { method: 'DELETE' }, epoch);
      if (epoch !== this.#epoch) return;
      this.state.documents = this.state.documents.filter(d => d.document_id !== document);
      this.state.notice = '资料已删除，相关引用片段已从本页移除。';
      await this.refreshDocuments();
    } catch (error) { this.#fail(error, epoch); }
    finally { if (epoch === this.#epoch) { this.state.documentBusy = false; this.emit(); } }
  }
  async deleteThread(thread) {
    if (!this.state.connected || this.state.busy) return;
    const epoch = this.#epoch;
    if (thread === this.state.activeThread) this.newThread(true);
    this.#threads += 1;
    this.#memory += 1; this.state.memories = []; this.state.memorySettings = null; this.state.memoryCursor = null; this.state.memoryBusy = false;
    this.state.deletingThreads = Array.from(new Set([...this.state.deletingThreads, thread]));
    this.state.threads = this.state.threads.filter(t => t.thread_id !== thread); this.emit();
    try {
      const value = await this.#request(`/api/conversations/${encodeURIComponent(thread)}`, { method: 'DELETE' }, epoch);
      if (epoch !== this.#epoch) return;
      this.state.deletingThreads = this.state.deletingThreads.filter(t => t !== thread);
      if (value.status === 'deleting') this.state.deletingThreads.push(thread);
      this.state.notice = value.status === 'deleting' ? '会话已隐藏，仍在清理。稍后可继续完成删除。' : '会话及其关联数据已删除。';
      await this.refreshThreads();
      await this.refreshMemory();
    } catch (error) {
      if (epoch === this.#epoch && error.code === 'NOT_FOUND') this.state.deletingThreads = this.state.deletingThreads.filter(t => t !== thread);
      this.#fail(error, epoch);
    }
    finally { if (epoch === this.#epoch) this.emit(); }
  }

  async refreshMemory(more = false) {
    if (!this.state.connected) return;
    const epoch = this.#epoch, ticket = ++this.#memory;
    const cursor = more ? this.state.memoryCursor : null;
    if (more && !cursor) return;
    this.state.memoryBusy = true; this.emit();
    try {
      const settings = await this.#request('/api/memories/settings', {}, epoch);
      const value = settings.effective_enabled ? await this.#request('/api/memories?limit=25' + (cursor ? `&after=${encodeURIComponent(cursor)}` : ''), {}, epoch) : { memories: [], next_cursor: null };
      if (epoch !== this.#epoch || ticket !== this.#memory) return;
      // A concurrent consent/content change must never merge an old page into a newer list.
      if (settings.effective_enabled && value.status === 'disabled') {
        this.state.memorySettings = null; this.state.memories = []; this.state.memoryCursor = null;
        this.state.notice = '记忆设置已变化，请刷新记忆列表。';
      } else {
        this.state.memorySettings = settings;
        const compatible = more && value.version === settings.version && this.state.memoryListVersion === value.version;
        if (more && !compatible) {
          this.state.memories = []; this.state.memoryCursor = null;
          this.state.notice = '记忆版本已变化，请刷新后从第一页查看。'; return;
        }
        this.state.memories = compatible ? Array.from(new Map([...this.state.memories, ...value.memories].map(m => [m.memory_id, m])).values()) : value.memories;
        this.state.memoryListVersion = value.version;
        this.state.memoryCursor = value.next_cursor;
      }
    } catch (error) { if (epoch === this.#epoch && ticket === this.#memory) { this.state.memories = []; this.state.memorySettings = null; this.state.memoryCursor = null; this.#fail(error, epoch); } }
    finally { if (epoch === this.#epoch && ticket === this.#memory) { this.state.memoryBusy = false; this.emit(); } }
  }
  async changeMemory(enabled) { await this.#memoryMutation('/api/memories/settings', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled }) }); }
  async deleteMemory(memory) { await this.#memoryMutation(`/api/memories/${encodeURIComponent(memory)}`, { method: 'DELETE' }); }
  async #memoryMutation(url, options) {
    if (!this.state.connected || this.state.memoryBusy || this.state.busy || this.state.pending) return;
    const epoch = this.#epoch;
    this.#memory += 1; this.#cards += 1; this.#sources += 1;
    Object.assign(this.state, { memories: [], memoryCursor: null, memorySettings: null, memoryBusy: true, result: null, source: null, sourceBusy: false, cardBusy: false }); this.emit();
    try {
      await this.#request(url, options, epoch);
      if (epoch !== this.#epoch) return;
      this.state.notice = options.method === 'DELETE' ? '记忆已撤回。原始会话正文仍保留；相关历史卡片需重新验证。' : '记忆设置已更新。关闭会保留已存内容，但停止使用和展示。';
      await this.refreshMemory();
    } catch (error) { this.#fail(error, epoch); }
    finally { if (epoch === this.#epoch) { this.state.memoryBusy = false; this.emit(); } }
  }
}
