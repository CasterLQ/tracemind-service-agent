import { Workbench } from './state.mjs';

const $ = id => document.getElementById(id);
const el = (tag, className = '', text = null) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== null) node.textContent = String(text);
  return node;
};
const icon = name => {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.classList.add('icon'); svg.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
  use.setAttribute('href', `#i-${name}`); svg.append(use); return svg;
};
const button = (label, className, action, iconName = null) => {
  const node = el('button', className); node.type = 'button'; node.setAttribute('aria-label', label);
  if (iconName) node.append(icon(iconName)); else node.textContent = label;
  node.addEventListener('click', action); return node;
};
const number = value => value === null || value === undefined ? '未知' : String(value);
const formatDate = value => {
  if (!value) return '本次会话';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '历史会话' : date.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
};
const documentStatus = { ready: '已就绪', pending: '导入中', failed: '导入失败', deleting: '删除中', deleted: '已删除' };
const errorTitles = { NETWORK_UNCERTAIN: '连接中断，结果尚未确认', TURN_BUSY: '请求仍在处理', TURN_PENDING: '会话有待恢复请求', TURN_INTERRUPTED: '请求中断', MEMORY_CHANGED: '记忆状态已变化', RESULT_STALE: '回答来源已变化', CONTEXT_LIMIT: '问题超出上下文预算', FILE_TOO_LARGE: '文件超过大小限制', THREAD_LIMIT: '服务繁忙，请稍后重试', HISTORY_NOT_READY: '会话尚不能继续提问' };
let sideView = 'threads';
let lastMessages = '';
let board;
let pendingConfirmation = null;
function confirmAction(message, action) {
  pendingConfirmation = { state: board.state, action };
  $('confirm-text').textContent = message;
  if (!$('confirm-dialog').open) $('confirm-dialog').showModal();
  $('confirm-cancel').focus();
}

function sideTab(view) {
  sideView = view;
  for (const name of ['threads', 'documents', 'memory']) {
    $(`tab-${name}`).setAttribute('aria-selected', String(view === name));
    $(`${name}-panel`).hidden = view !== name;
  }
}

function renderMemory(state) {
  const settings = state.memorySettings;
  $('memory-status').textContent = !state.connected ? '连接后查看记忆设置。' : state.memoryBusy ? '正在读取或更新记忆…' : !settings ? '点击刷新读取当前设置。' : `全局：${settings.global_enabled ? '开启' : '关闭'} · 用户：${settings.enabled ? '开启' : '关闭'} · 实际：${settings.effective_enabled ? '启用' : '未启用'}`;
  $('memory-enabled').checked = Boolean(settings?.enabled);
  $('memory-enabled').disabled = !settings || (!settings.global_enabled && !settings.enabled) || state.memoryBusy || state.busy || Boolean(state.pending);
  $('refresh-memory').disabled = !state.connected || state.memoryBusy;
  const rows = state.memories.map(memory => {
    const card = el('article', 'memory-card');
    card.append(el('h3', '', `${memory.type} / ${memory.key}`), el('p', 'memory-value', memory.value));
    card.append(el('p', '', `置信度 ${memory.confidence}（模型估计） · revision ${memory.revision}`), el('p', '', `期限：${memory.expires_at || '未设置到期时间'}`), el('p', '', `来源摘录：${memory.source_excerpt}`));
    if (memory.source_thread_id) {
      const source = button('打开来源会话', 'quiet', () => { void board.selectThread(memory.source_thread_id); closeSidebar(); });
      source.disabled = state.busy || Boolean(state.pending); card.append(source);
    }
    const remove = button('删除这条记忆', 'quiet', () => confirmAction('撤回这条记忆？原始会话正文仍会保留。', () => { void board.deleteMemory(memory.memory_id); }));
    remove.disabled = state.memoryBusy || state.busy || Boolean(state.pending); card.append(remove); return card;
  });
  if (!rows.length) rows.push(el('p', 'side-empty', settings?.effective_enabled ? '暂无有效记忆。只有明确的“请记住”指令才会尝试保存。' : '记忆未启用，内容不在此展示。'));
  $('memory-list').replaceChildren(...rows);
  $('more-memory').hidden = !state.memoryCursor; $('more-memory').disabled = state.memoryBusy;
}
function syncSidebar() { $('sidebar').inert = window.matchMedia('(max-width: 680px)').matches && !$('sidebar').classList.contains('open'); }
function closeSidebar() { $('sidebar').classList.remove('open'); $('menu-toggle').setAttribute('aria-expanded', 'false'); syncSidebar(); }
function connectDialog() {
  $('access-token').value = '';
  if (!$('connect-dialog').open) $('connect-dialog').showModal();
  $('access-token').focus();
}

function renderThreads(state) {
  const rows = [];
  for (const thread of state.threads) {
    const item = el('div', 'side-item' + (state.activeThread === thread.thread_id ? ' selected' : ''));
    const select = button(`打开会话 ${thread.thread_id.slice(0, 8)}`, 'side-item-main', () => { void board.selectThread(thread.thread_id); closeSidebar(); });
    select.replaceChildren(icon('chat'));
    const text = el('span', 'item-text', `对话 ${thread.thread_id.slice(0, 8)}`);
    text.append(el('span', 'item-detail', formatDate(thread.updated_at || thread.created_at)));
    select.append(text); select.disabled = !state.connected || state.busy || Boolean(state.pending);
    const remove = button('删除此会话', 'icon-button', () => {
      confirmAction('删除这个会话及其关联数据？此操作不能在工作台撤销。', () => { void board.deleteThread(thread.thread_id); });
    }, 'trash');
    remove.disabled = !state.connected || state.busy;
    item.append(select, remove); rows.push(item);
  }
  if (!rows.length) rows.push(el('div', 'side-empty', state.connected ? '还没有会话。\n从一个问题开始吧。' : '连接知识空间后，\n在这里查看你的会话。'));
  $('thread-list').replaceChildren(...rows);
  $('more-threads').hidden = !state.threadCursor;
  const deleting = state.deletingThreads.map(thread => {
    const node = el('div', 'side-item');
    node.append(el('span', 'item-detail', `会话 ${thread.slice(0, 8)} 删除待确认`), button('继续清理', 'quiet', () => { void board.deleteThread(thread); }));
    return node;
  });
  $('deleting-threads').replaceChildren(...deleting);
}

function renderDocuments(state) {
  const rows = state.documents.map(doc => {
    const node = el('div', 'side-item');
    node.append(icon('file'));
    const text = el('div', 'item-text', doc.filename); text.title = doc.filename;
    text.append(el('div', 'item-detail', `${documentStatus[doc.status] || doc.status} · ${number(doc.chunk_count)} 块`));
    if (doc.last_error) text.append(el('div', 'item-detail', `错误：${doc.last_error}`));
    const remove = button(`删除资料 ${doc.filename}`, 'icon-button', () => {
      confirmAction(`删除资料“${doc.filename}”及其索引？已有回答将保留为历史记录。`, () => { void board.deleteDocument(doc.document_id); });
    }, 'trash');
    remove.disabled = state.documentBusy || state.busy;
    node.append(text, remove); return node;
  });
  if (!rows.length) rows.push(el('div', 'side-empty', state.connected ? '知识库还是空的。\n上传PDF、Markdown或TXT开始。' : '连接后可上传和查看资料。'));
  $('document-list').replaceChildren(...rows);
  $('upload-label').textContent = state.documentBusy ? '正在处理，请稍候…' : '选择资料上传';
  $('knowledge-count').textContent = state.connected ? `${state.documents.filter(d => d.status === 'ready').length} 份资料已就绪` : '连接后查看知识库';
  $('upload').disabled = !state.connected || state.documentBusy || state.busy;
  $('welcome-upload').disabled = state.documentBusy || state.busy;
  $('welcome-upload').replaceChildren(icon(state.connected ? 'upload' : 'link'), document.createTextNode(state.connected ? '上传第一份资料' : '连接知识空间'));
}

function renderMessages(state) {
  // Only rerender message content when that content changes, preserving selections elsewhere.
  const signature = JSON.stringify(state.messages);
  if (signature === lastMessages) return;
  lastMessages = signature;
  const rows = state.messages.map((message, index) => {
    const ai = message.role === 'ai';
    const node = el('article', 'message ' + (ai ? 'ai' : 'human'));
    node.append(el('div', 'avatar', ai ? '知' : '我'));
    const main = el('div', 'message-content');
    const label = el('div', 'message-label', ai ? '知迹' : '你');
    if (message.turn_status !== 'completed') label.append(el('small', '', message.turn_status === 'running' ? '未完成' : '已中断'));
    else if (!message.result && !message.local_id) label.append(el('small', '', '历史记录'));
    main.append(label, el('div', 'message-body', message.content));
    if (message.result) {
      const meta = el('div', 'message-meta');
      const result = message.result;
      for (const value of [result.retrieval?.effective_modes?.join(' / ') || '无检索', `${number(result.agent_steps)} 次工具动作`, `Chat Token ${number(result.tokens_in)} / ${number(result.tokens_out)}`]) meta.append(el('span', 'meta-chip', value));
      main.append(meta);
    }
    if (ai && (message.turn_id || message.result?.turn_id)) main.append(button('查看本轮证据', 'quiet', () => { void board.showResult(index); document.querySelector('.sources').scrollIntoView({ behavior: 'smooth', block: 'nearest' }); }));
    node.append(main); return node;
  });
  $('messages').replaceChildren(...rows);
}

function renderSources(state) {
  const result = state.result;
  const citations = result?.citations || [];
  $('source-count').textContent = citations.length;
  const rows = citations.map((citation, index) => {
    const node = el('article', 'source-card');
    const title = el('div', 'source-card-title'); title.append(el('span', 'source-number', index + 1), el('span', '', citation.filename));
    node.append(title, el('p', 'source-location', citation.page_number ? `第 ${citation.page_number} 页 · 块 ${citation.chunk_index}` : `文本块 ${citation.chunk_index}`));
    if (citation.source_status === 'stale') node.append(el('p', 'source-stale', '来源已失效，旧片段不再展示。'));
    else {
      node.append(el('p', 'source-snippet', citation.snippet));
      if (result.turn_id) node.append(button('查看原文块', 'quiet', () => { void board.openCitation(citation.chunk_id); }));
    }
    node.append(el('div', 'source-caption', result.historical ? '历史回答的引用，本次读取已复核' : '回答所附的引用片段'));
    return node;
  });
  if (!rows.length) {
    const empty = el('div', 'source-empty'); empty.append(icon('file'));
    const title = state.cardBusy ? '正在验证本轮证据…' : result?.sourcesStale ? '相关来源状态已变化' : result ? '本轮没有可展示的引用' : state.activeThread ? '选择回答，查看证据' : '答案的依据，会在这里';
    const detail = result?.sourcesStale ? '已清除本页相关片段。重新提问可取得当前可用的来源。' : result ? '直接说明或证据不足时不会生成引用，请结合回答内容判断。' : state.activeThread ? '点击回答下方“查看本轮证据”，读取历史摘要并验证当前来源。' : '回答引用资料时，这里会展示文件、页码或块号，以及对应片段。';
    empty.append(el('h3', '', title), el('p', '', detail)); rows.push(empty);
  }
  $('source-list').replaceChildren(...rows);
  $('source-detail').hidden = !state.source && !state.sourceBusy;
  const sourceNodes = [button('收起原文块', 'quiet', () => board.closeSource())];
  if (state.sourceBusy) sourceNodes.push(el('p', '', '正在验证并读取原文块…'));
  if (state.source) sourceNodes.push(el('h3', '', state.source.filename), el('p', 'source-caption', '提取后的完整文本块；不包含原文件预览。'), el('pre', '', state.source.text));
  $('source-detail').replaceChildren(...sourceNodes);
  $('request-summary').hidden = !result;
  if (result) {
    const summary = [];
    if (result.historical) summary.push(el('p', 'historical-label', '以下为当时保存的执行摘要；来源状态已按本次读取复核。'));
    if (result.memory_state === 'changed') summary.push(el('p', 'source-stale', '相关记忆、权限或版本已变化。历史正文保留，不能作为当前记忆继续回放。'));
    const mode = result.retrieval || {};
    const memory = { disabled: '本轮未启用', not_requested: '未请求写入', saved: '已保存明确指令', rejected: '未保存', extraction_failed: '提取未完成' }[result.memory?.status] || '按服务端设置';
    for (const [label, value] of [['请求模式', mode.requested_mode || '—'], ['实际模式', mode.effective_modes?.join(' / ') || '无检索'], ['工具动作', number(result.agent_steps)], ['Chat 输入 / 输出', `${number(result.tokens_in)} / ${number(result.tokens_out)}`], ['记忆状态', memory]]) {
      const line = el('div', 'summary-line'); line.append(el('span', '', label), el('span', '', value)); summary.push(line);
    }
    if (mode.fallback_reasons?.length) summary.push(el('p', '', `降级原因：${mode.fallback_reasons.join('、')}`));
    if (result.reason && result.reason !== 'direct') summary.push(el('p', '', `处理结果：${result.reason}`));
    if (result.trace_id) summary.push(el('div', 'trace', `追踪编号 ${result.trace_id}`));
    $('request-summary').replaceChildren(...summary);
  } else $('request-summary').replaceChildren();
}

function render(state) {
  if (pendingConfirmation && pendingConfirmation.state !== state) { pendingConfirmation = null; $('confirm-dialog').close(); }
  renderThreads(state); renderDocuments(state); renderMemory(state); renderMessages(state); renderSources(state);
  if (!state.connected) $('question').value = '';
  $('new-thread').disabled = !state.connected || state.busy;
  $('thread-label').textContent = state.activeThread ? `对话 ${state.activeThread.slice(0, 8)}` : '新的对话';
  $('connection-label').textContent = state.connecting ? '正在连接…' : state.connected ? '已连接知识空间' : '未连接知识空间';
  $('connection-dot').classList.toggle('connected', state.connected);
  $('health').textContent = state.connected ? state.health === 'ok' ? '服务就绪' : '服务状态需检查' : '尚未连接';
  $('health').classList.toggle('ok', state.connected && state.health === 'ok');
  $('welcome').hidden = Boolean(state.activeThread) || state.messages.length > 0;
  $('history-banner').hidden = !state.activeThread || !state.messages.some(m => m.message_id && !m.result);
  $('more-messages').hidden = !state.messageCursor;
  $('more-messages').disabled = state.loadingHistory;
  $('waiting').hidden = !state.busy && !state.loadingHistory;
  $('waiting').lastChild.textContent = state.loadingHistory ? '正在读取历史会话…' : '正在检索与生成回答，请稍候';
  const unavailable = !state.connected || state.busy || state.pending || state.loadingHistory || state.messageCursor || state.hasUnfinished || state.documentBusy;
  for (const id of ['question', 'mode', 'skip-memory', 'send']) $(id).disabled = Boolean(unavailable);
  $('question').placeholder = !state.connected ? '连接知识空间后，就可以向资料提问…' : state.messageCursor ? '请先加载剩余历史记录，再继续提问。' : state.hasUnfinished ? '此会话有未完成请求，可在原页面重试或新建对话。' : '向你的资料提问，每个答案都从依据开始…';
  $('retry-panel').hidden = !state.pending || state.busy;
  $('retry').disabled = state.busy;
  $('notice').hidden = !state.notice; $('notice').textContent = state.notice || '';
  $('error').hidden = !state.error;
  $('error-title').textContent = state.error ? errorTitles[state.error.code] || '请求未完成' : '';
  $('error-message').textContent = state.error?.message || '';
  $('error-trace').textContent = state.error?.trace_id ? `追踪编号：${state.error.trace_id}` : '';
  $('connect').disabled = state.connecting;
  $('connect').textContent = state.connecting ? '正在验证连接…' : state.connected ? '使用新令牌连接' : '连接工作台';
  $('disconnect').hidden = !state.connected;
  $('connect-message').textContent = state.error?.message || (state.connected ? '当前已连接。切换令牌将清空本页视图。' : state.notice || '');
  for (const id of ['refresh-threads', 'refresh-documents']) $(id).disabled = !state.connected;
}

board = new Workbench({ onChange: render });
render(board.state);
syncSidebar();
window.matchMedia('(max-width: 680px)').addEventListener('change', syncSidebar);
$('tab-threads').addEventListener('click', () => sideTab('threads'));
$('tab-documents').addEventListener('click', () => sideTab('documents'));
$('tab-memory').addEventListener('click', () => { sideTab('memory'); void board.refreshMemory(); });
$('refresh-memory').addEventListener('click', () => { void board.refreshMemory(); });
$('more-memory').addEventListener('click', () => { void board.refreshMemory(true); });
$('memory-enabled').addEventListener('change', event => { void board.changeMemory(event.target.checked); });
$('menu-toggle').addEventListener('click', () => { const open = $('sidebar').classList.toggle('open'); $('menu-toggle').setAttribute('aria-expanded', String(open)); syncSidebar(); });
$('close-sidebar').addEventListener('click', closeSidebar);
document.addEventListener('keydown', event => { if (event.key === 'Escape') closeSidebar(); });
$('connection-settings').addEventListener('click', connectDialog);
$('close-connect').addEventListener('click', () => $('connect-dialog').close());
$('connect-form').addEventListener('submit', async event => {
  event.preventDefault();
  const token = $('access-token').value; $('access-token').value = '';
  $('question').value = ''; $('skip-memory').checked = true;
  const connected = await board.connect(token);
  if (connected) { $('connect-dialog').close(); closeSidebar(); $('question').focus(); }
});
$('disconnect').addEventListener('click', () => { board.disconnect('已断开连接，并清除本页数据。'); $('access-token').value = ''; $('question').value = ''; $('skip-memory').checked = true; });
$('new-thread').addEventListener('click', () => {
  const create = () => { board.newThread(true); $('question').value = ''; closeSidebar(); $('question').focus(); };
  if (board.state.pending) confirmAction('另开对话会丢弃本页的原请求重试信息，但不代表取消服务端请求，它仍可能产生模型调用。继续吗？', create);
  else create();
});
$('confirm-cancel').addEventListener('click', () => { pendingConfirmation = null; $('confirm-dialog').close(); });
$('confirm-dialog').addEventListener('cancel', () => { pendingConfirmation = null; });
$('confirm-accept').addEventListener('click', () => { const pending = pendingConfirmation; pendingConfirmation = null; $('confirm-dialog').close(); if (pending?.state === board.state && board.state.connected) pending.action(); });
for (const id of ['upload', 'welcome-upload']) $(id).addEventListener('click', () => { if (!board.state.connected) { connectDialog(); return; } sideTab('documents'); $('file-input').click(); });
$('file-input').addEventListener('change', () => { const file = $('file-input').files[0]; $('file-input').value = ''; if (file) void board.upload(file); });
$('refresh-documents').addEventListener('click', () => { void board.refreshDocuments(); });
$('refresh-threads').addEventListener('click', () => { void board.refreshThreads(); });
$('more-threads').addEventListener('click', () => { void board.refreshThreads(true); });
$('more-messages').addEventListener('click', () => { void board.moreMessages(); });
$('retry').addEventListener('click', () => { void board.retry(); });
$('dismiss-error').addEventListener('click', () => board.clearError());
document.querySelectorAll('[data-question]').forEach(node => node.addEventListener('click', () => {
  if (!board.state.connected) { connectDialog(); return; }
  $('question').value = node.dataset.question; $('question').focus();
}));
$('chat-form').addEventListener('submit', event => {
  event.preventDefault(); if ($('send').disabled || !$('question').value.trim()) return;
  const question = $('question').value;
  const task = board.send(question, $('mode').value, $('skip-memory').checked);
  $('question').value = '';
  void task.catch(() => { $('notice').textContent = '页面无法建立请求，请刷新后重新连接。'; $('notice').hidden = false; });
});
$('question').addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); $('chat-form').requestSubmit(); }
});
window.addEventListener('beforeunload', event => { if (board.state.pending) { event.preventDefault(); event.returnValue = ''; } });
