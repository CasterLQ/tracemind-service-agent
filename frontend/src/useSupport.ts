import { onBeforeUnmount, ref } from 'vue';
import { request as apiRequest } from './api/client.mjs';

export interface SupportRun {
  run_id: string; status: string; message: string; asset_code: string | null;
  chat_attempts: number; embedding_attempts: number; tool_calls: number;
  data: { answer?: string; error?: string; citations?: { filename: string; chunk_id: string; section_path?: string[] }[]; observations?: {kind: string; value?: unknown}[] };
  action?: { action_id: string; status: string; expires_at: string; ticket_id: string | null; payload: { asset_code: string; model: string; summary: string; citations: {filename: string}[] } } | null;
}
export function useSupport(token: string, onUnauthorized: () => void = () => {}) {
  const run = ref<SupportRun | null>(null), error = ref(''), busy = ref(false);
  const libraries = ref<{knowledge_base_id: string; name: string}[]>([]);
  const recent = ref<{run_id: string; message: string; status: string}[]>([]);
  const ticket = ref<{ticket_id: string; status: string; summary: string} | null>(null);
  const controller = new AbortController();
  let alive = true, requestKey = '', pendingInput = '', timer: ReturnType<typeof setTimeout> | undefined;
  function dispose() {
    alive = false;
    controller.abort();
    clearTimeout(timer);
    run.value = null; ticket.value = null; recent.value = []; libraries.value = [];
    requestKey = ''; pendingInput = ''; busy.value = false;
  }
  async function request(path: string, options: RequestInit = {}) {
    return apiRequest(path.startsWith('/') ? path : '/api/support/' + path, {
      ...options, token, signal: controller.signal, isCurrent: () => alive,
      onUnauthorized: () => { dispose(); onUnauthorized(); },
      headers: {'Content-Type': 'application/json', ...options.headers}});
  }
  async function execute(fn: () => Promise<void>) {
    if (busy.value || !alive) return;
    error.value = ''; busy.value = true;
    try { await fn(); } catch (e) { if (alive) error.value = e instanceof Error ? e.message : '请求失败'; }
    finally { if (alive) busy.value = false; }
  }
  async function refreshRecent() { recent.value = await request('runs'); }
  async function refreshLibraries() { libraries.value = (await request('/api/knowledge-bases')).knowledge_bases; }
  async function load(id: string) {
    const value: SupportRun = await request('runs/' + id);
    run.value = value; ticket.value = null;
    if (value.action?.ticket_id) ticket.value = await request('tickets/' + value.action.ticket_id);
    clearTimeout(timer);
    if (value.status === 'running' || value.status === 'pending') timer = setTimeout(() => execute(() => load(id)), 2000);
  }
  async function submit(message: string, asset: string, knowledgeBase: string) {
    await execute(async () => {
      clearTimeout(timer);
      const payload = JSON.stringify({message, knowledge_base_id: knowledgeBase, ...(asset.trim() ? {asset_code: asset.trim()} : {})});
      if (!requestKey || pendingInput !== payload) { requestKey = crypto.randomUUID().replaceAll('-', ''); pendingInput = payload; }
      run.value = await request('runs', {method: 'POST', body: payload, headers: {'Idempotency-Key': requestKey}});
      requestKey = ''; ticket.value = null; await refreshRecent();
    });
  }
  async function reply(asset: string, message: string) {
    await execute(async () => { if (run.value) { run.value = await request('runs/' + run.value.run_id + '/reply', {method: 'POST', body: JSON.stringify({...(asset.trim() ? {asset_code: asset.trim()} : {}), message})}); await refreshRecent(); } });
  }
  async function action(confirm: boolean) {
    await execute(async () => {
      const current = run.value;
      if (!current?.action) return;
      const value = await request('actions/' + current.action.action_id + (confirm ? '/confirm' : '/cancel'), {method: 'POST'});
      await load(current.run_id);
      if (confirm) ticket.value = value;
      await refreshRecent();
    });
  }
  onBeforeUnmount(dispose);
  return {run, recent, ticket, error, busy, libraries, submit, reply, action, restore: (id: string) => execute(async () => {clearTimeout(timer); await load(id);}), refresh: () => execute(async () => {await refreshLibraries();await refreshRecent();})};
}
