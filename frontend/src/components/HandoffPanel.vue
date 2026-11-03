<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';

type EventItem = {event_id: string; version: number; actor_id: string; action: string; content: string; created_at: string};
type Case = {case_id: string; thread_id: string; status: string; control_mode: string; version: number; requester_id: string; assignee_id: string | null; lease_until: string | null; overdue: boolean; summary: {issue: string; latest_question: string; last_answer: string; evidence_notice: string; citations: {filename: string; snippet: string}[]}; events?: EventItem[]; next_cursor?: number | null};
const props = defineProps<{token: string; kb: string; thread?: string; userId: string; canHandle: boolean; queue?: boolean}>();
const emit = defineEmits<{control: [mode: string]; busy: [value: boolean]}>();
const selected = ref<Case | null>(null), cases = ref<Case[]>([]), cursor = ref<string | null>(null);
const statusFilter = ref('all');
const visibleCases = computed(() => cases.value.filter(item=>statusFilter.value==='all' || item.status===statusFilter.value));
const error = ref(''), text = ref(''), consent = ref(false), working = ref(false), loading = ref(false), control = ref('ai');
const pending = ref<{path: string; body: Record<string, unknown>} | null>(null);
const abort = new AbortController(); let alive = true; let generation = 0;
const base = () => `/api/knowledge-bases/${props.kb}`;
const labels: Record<string,string> = {ai:'AI处理', waiting:'等待人工', human:'人工处理中', closed:'已结案', request:'提交交接', claim:'认领 / 续期', reply:'消息', close:'结案', reopen:'重开', resume_ai:'恢复AI'};
const own = computed(() => selected.value?.requester_id === props.userId);
const assigned = computed(() => props.canHandle && selected.value?.assignee_id === props.userId);
const date = (value: string | null) => value ? new Date(value).toLocaleString('zh-CN', {hour12:false}) : '—';

async function request(path: string, method = 'GET', body?: unknown) {
  const response = await fetch(path, {method, signal:abort.signal, headers:{Authorization:'Bearer '+props.token, ...(body ? {'Content-Type':'application/json'} : {})}, body:body ? JSON.stringify(body) : undefined});
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    if ([401,403,404].includes(response.status)) { selected.value=null; cases.value=[]; text.value=''; control.value='unavailable'; emit('control','unavailable'); }
    if (response.status < 500) pending.value=null;
    throw new Error((data?.error?.code || response.status)+'：'+(data?.error?.message || '请求失败'));
  }
  return data;
}
async function refresh(more = false) {
  if (working.value || loading.value || pending.value) return;
  loading.value=true; const epoch=generation;
  try {
    if (props.queue) {
      const data=await request(base()+'/handoffs'+(more && cursor.value ? '?after='+cursor.value : ''));
      if (!alive || epoch !== generation) return;
      cases.value=more ? [...cases.value,...data.cases] : data.cases; cursor.value=data.next_cursor;
      if(selected.value) await open(selected.value.case_id,epoch);
    } else if (props.thread) {
      const data=await request(base()+`/conversations/${props.thread}/handoff`);
      if (!alive || epoch !== generation) return;
      control.value=data.control_mode; emit('control',control.value);
      if (data.handoff) await open(data.handoff.case_id, epoch); else selected.value=null;
    }
  } catch (e) { if (alive && epoch===generation) error.value=e instanceof Error ? e.message : '读取失败'; }
  finally { loading.value=false; }
}
async function open(id: string, epoch = generation) {
  try { const data=await request(base()+'/handoffs/'+id); if (alive && epoch===generation) { selected.value=data; if (!props.queue) {control.value=data.control_mode;emit('control',control.value);} } }
  catch(e) { if (alive) error.value=e instanceof Error ? e.message : '读取失败'; }
}
async function moreEvents() {
  if (!selected.value?.next_cursor) return;
  const current=selected.value;
  try { const data=await request(base()+`/handoffs/${current.case_id}?after=${current.next_cursor}`); if(selected.value?.case_id===current.case_id) selected.value={...data,events:[...(current.events || []),...data.events]}; }
  catch(e) {error.value=e instanceof Error ? e.message : '读取失败';}
}
async function submit(action = 'request') {
  if (working.value || loading.value) return;
  if (!pending.value) {
    if(action==='request' && (!consent.value || !text.value.trim() || !props.thread)) return;
    if(['reply','close'].includes(action) && !text.value.trim()) {error.value='请填写回复或结案内容。';return;}
    pending.value={path:action==='request' ? base()+`/conversations/${props.thread}/handoff` : base()+`/handoffs/${selected.value!.case_id}/actions`, body:{request_key:crypto.randomUUID().replaceAll('-',''),content:text.value.trim(),...(action==='request' ? {} : {action,expected_version:selected.value!.version})}};
  }
  working.value=true;emit('busy',true);error.value='';
  try {
    const saved=pending.value!; const data=await request(saved.path,'POST',saved.body);
    if(!alive) return;
    selected.value=data;cases.value=cases.value.map(item=>item.case_id===data.case_id ? data : item);pending.value=null;text.value='';consent.value=false;
    if(!props.queue) {control.value=data.control_mode;emit('control',control.value);}
    await open(data.case_id);
  } catch(e) {if(alive) error.value=e instanceof Error ? e.message : '操作失败';}
  finally {working.value=false;emit('busy',!!pending.value);}
}
watch(() => [props.kb,props.thread,props.queue], () => {generation++;selected.value=null;cases.value=[];cursor.value=null;error.value='';text.value='';consent.value=false;pending.value=null;control.value='ai';void refresh();}, {immediate:true});
const poll=setInterval(() => {if(!working.value && !pending.value) void refresh();},5000);
onBeforeUnmount(() => {alive=false;abort.abort();clearInterval(poll);emit('busy',false);});
</script>

<template>
  <section class="human-panel" :aria-label="queue ? '人工处理队列' : '人工服务'">
    <div class="human-heading"><div><span class="eyebrow">HUMAN SERVICE</span><h3>{{queue ? '人工处理队列' : '人工服务'}}</h3></div><button class="secondary-button" :disabled="working || loading || !!pending" @click="refresh()">刷新状态</button></div>
    <p v-if="error" role="alert" class="human-error">{{error}}</p>
    <p v-if="pending" role="status">操作结果尚未确认，请用原操作重试。<button class="secondary-button" :disabled="working" @click="submit()">重试原操作</button></p>
    <template v-if="queue">
      <p class="human-muted">仅展示用户同意交接的事项，不包含完整私人会话。等待超过30分钟将标记提醒。</p>
      <label>筛选已加载的 {{cases.length}} 个事项 <select v-model="statusFilter" :disabled="working || !!pending"><option value="all">全部状态</option><option value="waiting">等待人工</option><option value="human">人工处理中</option><option value="closed">已结案</option></select></label>
      <div class="case-list"><button v-for="item in visibleCases" :key="item.case_id" :disabled="working || !!pending" :class="{'case-selected':selected?.case_id===item.case_id}" @click="open(item.case_id)"><span class="case-state">{{labels[item.status]}}</span><strong>{{item.summary.issue}}</strong><small>{{item.requester_id}} · {{item.assignee_id || '未认领'}} <b v-if="item.overdue">· 等待超时</b></small></button></div>
      <p v-if="!visibleCases.length && !loading" class="human-empty">当前已加载事项中没有符合筛选条件的记录。</p><button v-if="cursor" :disabled="loading || working" class="text-button" @click="refresh(true)">加载更多事项</button>
    </template>
    <div v-if="selected" class="case-detail">
      <div class="human-heading"><h4>{{labels[selected.control_mode]}}</h4><small>处理人：{{selected.assignee_id || '待认领'}} · 修订 {{selected.version}}</small></div>
      <p v-if="selected.lease_until" class="human-muted">认领有效至 {{date(selected.lease_until)}}；到期需重新认领。回复会续期30分钟。</p>
      <details><summary>查看已授权交接摘要</summary><p>事项ID：{{selected.case_id}}</p><p><b>问题：</b>{{selected.summary.issue}}</p><p v-if="selected.summary.latest_question"><b>最近提问：</b>{{selected.summary.latest_question}}</p><p v-if="selected.summary.last_answer"><b>最近一次AI回答：</b>{{selected.summary.last_answer}}</p><blockquote v-for="(cite,i) in selected.summary.citations" :key="i">{{cite.filename}}<p>{{cite.snippet}}</p></blockquote><small>{{selected.summary.evidence_notice}}</small></details>
      <div class="case-events"><article v-for="event in selected.events" :key="event.event_id" :class="{reply:event.action==='reply'}"><small>{{event.actor_id}} · {{labels[event.action]}} · {{date(event.created_at)}}</small><p v-if="event.content">{{event.content}}</p></article></div>
      <button v-if="selected.next_cursor" class="text-button" @click="moreEvents">加载后续记录</button>
      <template v-if="['waiting','human'].includes(selected.control_mode)">
        <button v-if="canHandle" class="secondary-button" :disabled="working || !!pending" @click="submit('claim')">{{assigned ? '续期认领' : '认领处理'}}</button>
        <form v-if="own || assigned" @submit.prevent="submit('reply')"><label>补充说明 / 人工回复<textarea v-model="text" maxlength="4000" :disabled="working || !!pending" placeholder="填写回复，结案时请说明处理结论"></textarea></label><button class="primary-button" :disabled="working || !!pending || !text.trim()">发送消息</button><button v-if="assigned" type="button" class="secondary-button" :disabled="working || !!pending || !text.trim()" @click="submit('close')">回复并结案</button></form>
      </template>
      <div v-if="own && selected.control_mode==='closed'" class="human-actions"><button class="secondary-button" :disabled="working || !!pending" @click="submit('reopen')">问题未解决，重开</button><button class="primary-button" :disabled="working || !!pending" @click="submit('resume_ai')">结束人工处理，恢复AI</button><p class="human-muted">人工记录保留；不会自动作为知识或AI上下文。</p></div>
    </div>
    <form v-if="!queue && thread && control==='ai'" class="handoff-form" @submit.prevent="submit()"><label>需要人工处理的问题<textarea v-model="text" required maxlength="2000" :disabled="working || !!pending" placeholder="描述待确认事项，避免填写密码等敏感信息"></textarea></label><label class="consent"><input v-model="consent" type="checkbox" required :disabled="working || !!pending" />同意将本问题、最近提问/回答及引用摘要交给本库已授权处理人员。</label><button class="secondary-button" :disabled="working || !!pending || !consent || !text.trim()">转人工并停止AI</button></form>
    <p v-if="!queue && !thread" class="human-empty">新建会话或先提问，即可申请人工协助。</p>
  </section>
</template>

<style scoped>
.human-panel{border:1px solid var(--line,#dce3d9);border-radius:14px;padding:20px;background:#fbfcf9}.human-heading{display:flex;align-items:center;justify-content:space-between;gap:12px}.human-heading h3,.human-heading h4{margin:6px 0}.human-muted,.case-events small{color:#697565;font-size:12px;line-height:1.7}.human-error{color:#aa3434}.human-panel textarea{display:block;width:100%;min-height:80px;padding:12px;border:1px solid #ccd5c8;border-radius:8px;background:white;color:inherit}.human-panel label{display:block;margin:14px 0}.human-panel button{margin:4px}.human-panel button:disabled{opacity:.5;cursor:not-allowed}.human-panel p{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.7}.consent{display:flex!important;gap:8px;font-size:12px;align-items:flex-start}.consent input{margin-top:3px}.case-list{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(220px,100%),1fr));gap:10px;margin:16px 0}.case-list>button{text-align:left;padding:14px;border:1px solid #dce3d9;border-radius:9px;background:white;min-width:0}.case-list strong{display:block;margin:10px 0;overflow-wrap:anywhere;font-size:13px;max-height:60px;overflow:hidden}.case-selected{outline:2px solid #477657}.case-state{background:#edf2e5;border-radius:12px;padding:3px 8px;font-size:11px}.case-list small{color:#697565}.case-list b{color:#9c5822}.case-detail{border-top:1px solid #dce3d9;margin-top:16px;padding-top:16px}.case-events{max-height:400px;overflow:auto;margin:16px 0}.case-events article{padding:10px 12px;border-left:2px solid #dce3d9;margin:8px 0}.case-events .reply{border-color:#7d9b69;background:#f0f5eb}.human-empty{padding:20px;color:#71806a;text-align:center}.handoff-form{border-top:1px solid #dce3d9;margin-top:16px;padding-top:8px}.human-panel summary{cursor:pointer;font-weight:600}.human-panel blockquote{border-left:3px solid #dce3d9;padding-left:12px;margin:12px}.human-actions{margin-top:14px}@media(max-width:650px){.human-panel{padding:14px}.human-heading{align-items:flex-start;flex-direction:column}}
</style>
