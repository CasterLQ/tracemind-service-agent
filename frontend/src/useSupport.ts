import { onBeforeUnmount, ref } from 'vue';

export interface SupportRun {
  run_id: string; status: string; message: string; asset_code: string | null;
  chat_attempts: number; embedding_attempts: number; tool_calls: number;
  data: { answer?: string; error?: string; citations?: { filename: string; chunk_id: string; section_path?: string[] }[]; observations?: {kind: string; value?: unknown}[] };
  action?: { action_id: string; status: string; expires_at: string; ticket_id: string | null; payload: { asset_code: string; model: string; summary: string; citations: {filename: string}[] } } | null;
}
export function useSupport(token: string) {
  const run = ref<SupportRun | null>(null), error = ref(''), busy = ref(false);
  const recent = ref<{run_id: string; message: string; status: string}[]>([]);
  const ticket = ref<{ticket_id: string; status: string; summary: string} | null>(null);
  const controller = new AbortController();
  let alive = true, requestKey = '', pendingInput = '', timer: ReturnType<typeof setTimeout> | undefined;
  async function request(path: string, options: RequestInit = {}) {
    const response = await fetch('/api/support/' + path, { ...options, signal: controller.signal, headers: { 'Content-Type': 'application/json', ...options.headers, Authorization: 'Bearer ' + token }});
    const body = await response.json();
    if (!alive) throw new Error('连接已切换');
    if (!response.ok) throw new Error(body.error?.message || '业务请求失败');
    return body;
  }
  async function execute(fn: () => Promise<void>) {
    if (busy.value || !alive) return;
    error.value = ''; busy.value = true;
    try { await fn(); } catch (e) { if (alive) error.value = e instanceof Error ? e.message : '请求失败'; }
    finally { if (alive) busy.value = false; }
  }
  async function refreshRecent() { recent.value = await request('runs'); }
  async function load(id: string) {
    const value: SupportRun = await request('runs/' + id);
    run.value = value; ticket.value = null;
    if (value.action?.ticket_id) ticket.value = await request('tickets/' + value.action.ticket_id);
    clearTimeout(timer);
    if (value.status === 'running' || value.status === 'pending') timer = setTimeout(() => execute(() => load(id)), 2000);
  }
  async function submit(message: string, asset: string) {
    await execute(async () => {
      clearTimeout(timer);
      const payload = JSON.stringify({message, ...(asset.trim() ? {asset_code: asset.trim()} : {})});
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
  onBeforeUnmount(() => { alive = false; controller.abort(); clearTimeout(timer); run.value = null; ticket.value = null; recent.value = []; });
  return {run, recent, ticket, error, busy, submit, reply, action, restore: (id: string) => execute(async () => {clearTimeout(timer); await load(id);}), refresh: () => execute(refreshRecent)};
}
