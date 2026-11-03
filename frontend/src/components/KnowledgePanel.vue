<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import HandoffPanel from './HandoffPanel.vue';
import VersionPanel from './VersionPanel.vue';

type Library = { knowledge_base_id: string; name: string; description: string; role: 'admin' | 'editor' | 'reader'; owner_id: string; recipe: {chunk_strategy: string; chunk_size: number; chunk_overlap: number} };
type Source = {source_id: string; filename: string; bytes: number; job_id?: string; job?: {status: string; document_id?: string; last_error?: string; can_retry: boolean}};
type Preview = {preview_hash: string; pages: number; characters: number; chunk_count: number; warnings: string[]; preview_truncated: boolean; chunks: {text: string; page_number?: number; chunk_index: number; section_path: string[]}[]};
type Answer = {answer: string; thread_id: string; turn_id: string; outcome?: string; decision?: {message: string; category: string; handoff_recommended: boolean}; citations: {chunk_id: string; filename: string; snippet: string}[]};
type Message = {message_id: string; role: string; content: string; turn_id: string; sequence: number};
const props = defineProps<{token: string}>();
const emit = defineEmits<{busy: [value: boolean]}>();
const libraries = ref<Library[]>([]), selected = ref('');
const active = computed(() => libraries.value.find(item => item.knowledge_base_id === selected.value));
const canWrite = computed(() => active.value?.role === 'admin' || active.value?.role === 'editor');
const sources = ref<Source[]>([]), members = ref<{user_id: string; role: string; can_handle: boolean}[]>([]);
const section = ref<'chat'|'sources'|'queue'|'members'|'versions'>('chat');
const capability = ref({can_handle:false,user_id:''}), humanBusy = ref(false), control = ref('ai');
const readyCount = computed(() => sources.value.filter(s => s.job?.status === 'completed').length);
const blocked = computed(() => busy.value || humanBusy.value);
const roleLabel: Record<string,string> = {reader:'阅读者',editor:'编辑者',admin:'管理员'};
const controlLabel: Record<string,string> = {ai:'AI处理',waiting:'等待人工',human:'人工处理中',closed:'已结案',unavailable:'权限待确认'};
const busy = ref(false), error = ref(''), notice = ref(''), asyncEnabled = ref(false);
const name = ref(''), description = ref(''), strategy = ref('structure'), chunkSize = ref(1000), overlap = ref(150);
const memberId = ref(''), memberRole = ref('reader');
const preview = ref<Preview | null>(null), previewSource = ref('');
const question = ref(''), mode = ref('dense'), answer = ref<Answer | null>(null), thread = ref('');
const threads = ref<{thread_id: string; updated_at: string}[]>([]), messages = ref<Message[]>([]);
const sourceText = ref('');
const auditRows=ref<{actor:string;action:string;created_at:string;details:Record<string,unknown>}[]>([]);
async function loadAudit(){await run(async()=>{auditRows.value=(await request(base()+'/audit')).audit;});}
const feedbackComment=ref('');
async function submitFeedback(rating:string){if(!answer.value)return;await run(async()=>{await request(base()+'/feedback','POST',{thread_id:answer.value!.thread_id,turn_id:answer.value!.turn_id,rating,comment:feedbackComment.value});notice.value='反馈已提交给本库管理员，将共享本题与回答摘要。';feedbackComment.value='';});}
const createDetails = ref<HTMLDetailsElement>();
const pending = ref<{key: string; body: {message: string; retrieval_mode: string; thread_id?: string}} | null>(null);
const abort = new AbortController();
let alive = true;
let polling: ReturnType<typeof setInterval> | undefined;
const base = () => '/api/knowledge-bases/' + selected.value;
function clearContent() { auditRows.value=[]; sources.value = []; members.value = []; preview.value = null; previewSource.value = ''; answer.value = null; thread.value = ''; messages.value = []; threads.value = []; sourceText.value = ''; pending.value = null; question.value = ''; capability.value={can_handle:false,user_id:''};control.value='ai'; }
function humanWorking(value: boolean) {humanBusy.value=value;emit('busy',busy.value || value);}
function changedControl(value: string) {if(value==='unavailable'){clearContent();error.value='访问权限已变化，请重新选择有权访问的知识库。';}control.value=value;if(value!=='ai'){pending.value=null;answer.value=null;}}
async function request(path: string, method = 'GET', body?: unknown, raw = false) {
  const form = body instanceof FormData;
  const response = await fetch(path, {method, signal: abort.signal, headers: {Authorization: 'Bearer ' + props.token, ...(body && !form ? {'Content-Type': 'application/json'} : {})}, body: body ? form ? body : JSON.stringify(body) : undefined});
  if (!response.ok) {
    if ([401,403,404].includes(response.status)) clearContent();
    const data = await response.json().catch(() => null);
    throw new Error((data?.error?.code || response.status) + '：' + (data?.error?.message || '请求失败'));
  }
  if (!alive) throw new Error('已切换连接');
  if (raw) return response.blob();
  return response.status === 204 ? null : response.json();
}
async function run(action: () => Promise<void>) {
  if (blocked.value) return;
  busy.value = true; emit('busy', true); error.value = ''; notice.value = '';
  try { await action(); } catch (reason) { if (alive) error.value = reason instanceof Error ? reason.message : '操作失败'; }
  finally { busy.value = false; emit('busy', humanBusy.value); }
}
async function refreshLibraries() { libraries.value = (await request('/api/knowledge-bases')).knowledge_bases; }
async function refreshSources() {
  const data = await request(base() + '/sources'); sources.value = data.sources; asyncEnabled.value = data.async_ingest_enabled;
}
async function refreshThreads() { threads.value = (await request(base() + '/conversations')).conversations; }
async function refreshMembers() { members.value = active.value?.role === 'admin' ? (await request(base() + '/members')).members : []; }
async function refreshCapability() { capability.value=await request(base()+'/service-access'); }
async function grantHandler(user: string, enabled: boolean) {await run(async()=>{await request(base()+`/members/${encodeURIComponent(user)}/service-access`,'PUT',{enabled});await refreshMembers();await refreshCapability();});}
async function selectLibrary(id: string) {
  if (blocked.value) return;
  if (pending.value && !window.confirm('有尚未确认结果的请求，切换后本页恢复信息将清除。继续？')) return;
  await run(async () => { clearContent(); selected.value = id;section.value='chat'; if (id) { await refreshSources(); await refreshThreads(); await refreshMembers(); await refreshCapability(); } });
}
async function createLibrary() {
  await run(async () => {
    const created = await request('/api/knowledge-bases', 'POST', {name: name.value, description: description.value, recipe: {chunk_strategy: strategy.value, chunk_size: chunkSize.value, chunk_overlap: overlap.value}});
    clearContent(); selected.value = created.knowledge_base_id;section.value='sources'; name.value = ''; description.value = '';if(createDetails.value) createDetails.value.open=false; await refreshLibraries(); await refreshSources(); await refreshMembers(); await refreshCapability();
  });
}
async function upload(event: Event) {
  const input = event.target as HTMLInputElement; const files = Array.from(input.files || []); input.value = '';
  await run(async () => { for (const file of files) { const form = new FormData(); form.append('file', file); await request(base() + '/sources', 'POST', form); } await refreshSources(); notice.value = '原文件已保存，请预览后构建。'; });
}
async function inspect(source: Source) { await run(async () => { preview.value = null; previewSource.value = source.source_id; preview.value = await request(base() + `/sources/${source.source_id}/preview`, 'POST'); }); }
async function build() { if (!preview.value) return; await run(async () => { await request(base() + `/sources/${previewSource.value}/build`, 'POST', {preview_hash: preview.value!.preview_hash}); await refreshSources(); notice.value = '构建任务已保存，等待后台处理。'; }); }
async function retry(source: Source) { await run(async () => { await request(base() + `/jobs/${source.job_id}/retry`, 'POST'); await refreshSources(); }); }
async function download(source: Source) { await run(async () => { const blob = await request(base() + `/sources/${source.source_id}/original`, 'GET', undefined, true); const url = URL.createObjectURL(blob); const a = document.createElement('a'); a.href = url; a.download = source.filename; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000); }); }
async function removeSource(source: Source) {
  if (!window.confirm('删除此原文件及索引？已有回答的引用将失效。')) return;
  await run(async () => {
    if (source.job?.document_id) await request(base() + '/documents/' + source.job.document_id, 'DELETE');
    await request(base() + '/sources/' + source.source_id, 'DELETE'); preview.value = null; sourceText.value = ''; answer.value = null; await refreshSources();
  });
}
async function setMember() { await run(async () => { await request(base() + '/members', 'PUT', {user_id: memberId.value, role: memberRole.value}); memberId.value = ''; await refreshMembers(); }); }
async function revoke(user: string) { if (!window.confirm('撤销该用户对此知识库的访问权限？')) return; await run(async () => { await request(base() + '/members/' + encodeURIComponent(user), 'DELETE'); await refreshMembers(); }); }
async function removeLibrary() { if (!window.confirm('归档此空知识库？')) return; await run(async () => { await request(base(), 'DELETE'); selected.value = ''; clearContent(); await refreshLibraries(); }); }
async function ask() {
  if(control.value!=='ai') return;
  await run(async () => {
    if(!thread.value) thread.value=(await request(base()+'/conversations','POST')).thread_id;
    if (!pending.value) pending.value = {key: crypto.randomUUID().replaceAll('-', ''), body: {message: question.value, retrieval_mode: mode.value, thread_id: thread.value}};
    const saved = pending.value!;
    const response = await fetch(base() + '/chat', {method: 'POST', signal: abort.signal, headers: {Authorization: 'Bearer ' + props.token, 'Content-Type': 'application/json', 'Idempotency-Key': saved.key}, body: JSON.stringify(saved.body)});
    if (!response.ok) { const data = await response.json().catch(() => null); if ([401,403,404].includes(response.status)) clearContent(); if(data?.error?.code==='HUMAN_CONTROL'){pending.value=null;control.value='waiting';} throw new Error((data?.error?.code || response.status) + '：' + (data?.error?.message || '请求失败，可用原请求重试')); }
    const result = await response.json(); if (!alive) return;
    if(control.value==='ai') answer.value = result; thread.value = result.thread_id; pending.value = null; question.value = ''; sourceText.value = ''; await refreshThreads(); await loadMessages(thread.value);
  });
}
async function loadMessages(id: string) {
  const collected: Message[] = []; let after = 0;
  do { const page = await request(base() + `/conversations/${id}/messages?after=${after}`); collected.push(...page.messages); after = page.next_cursor || 0; } while (after && collected.length < 500);
  thread.value = id; messages.value = collected;
}
async function restore(id: string) { await run(async () => { answer.value = null; sourceText.value = ''; control.value=(await request(base()+`/conversations/${id}/handoff`)).control_mode;await loadMessages(id); }); }
async function newThread() { if (pending.value && !window.confirm('保留的请求可能已执行。确定清除恢复信息并新建会话？')) return; await run(async()=>{const created=await request(base()+'/conversations','POST');pending.value = null; thread.value = created.thread_id;control.value='ai'; messages.value = []; answer.value = null; sourceText.value = '';await refreshThreads();}); }
async function citation(chunk: string) { if (!answer.value) return; await run(async () => { const data = await request(base() + `/conversations/${answer.value!.thread_id}/turns/${answer.value!.turn_id}/citations/${chunk}`); sourceText.value = data.text; }); }
const statuses: Record<string,string> = {queued:'排队中', running:'构建中', completed:'构建完成', failed:'构建失败', expired:'任务过期，请重新预览构建'};
onMounted(() => { void run(refreshLibraries); polling = setInterval(() => { if (!busy.value && selected.value && sources.value.some(item => ['queued','running'].includes(item.job?.status || ''))) void run(refreshSources); }, 5000); });
onBeforeUnmount(() => { alive = false; abort.abort(); clearInterval(polling); clearContent(); emit('busy', false); });
</script>

<template>
  <section class="kb-panel" aria-label="知识库工作台">
    <header class="kb-hero"><div><span class="eyebrow">KNOWLEDGE · AGENT · SERVICE</span><h1>知识与服务工作台</h1><p>从可信资料到有据回答，让需要确认的问题得到人工跟进。</p></div><span class="kb-count">{{libraries.length}} 个知识库</span></header>
    <p v-if="error" role="alert" class="kb-alert kb-error">{{error}}</p><p v-if="notice" role="status" class="kb-alert">{{notice}}</p>
    <div class="kb-selection"><label>当前知识库<select :value="selected" :disabled="blocked" @change="selectLibrary(($event.target as HTMLSelectElement).value)"><option value="">选择知识库</option><option v-for="item in libraries" :key="item.knowledge_base_id" :value="item.knowledge_base_id">{{item.name}} · {{roleLabel[item.role]}}</option></select></label><button class="secondary-button" :disabled="blocked" @click="run(refreshLibraries)">刷新列表</button></div>
    <details ref="createDetails" class="kb-create"><summary>＋ 创建知识库</summary><form @submit.prevent="createLibrary" class="kb-form-grid"><label>名称<input v-model="name" required maxlength="120" :disabled="blocked" /></label><label>切分策略<select v-model="strategy" :disabled="blocked"><option value="structure">按章节结构切分</option><option value="chars">固定字符切分</option></select></label><label class="span-all">说明<textarea v-model="description" maxlength="2000" :disabled="blocked"></textarea></label><label>块大小（字符）<input v-model.number="chunkSize" type="number" min="100" max="8000" required :disabled="blocked" /></label><label>重叠字符<input v-model.number="overlap" type="number" min="0" :max="chunkSize-1" required :disabled="blocked" /></label><p class="span-all">创建后配置固定。基础清洗统一换行并移除行尾空白；暂不支持扫描PDF和复杂表格。</p><button class="primary-button" :disabled="blocked || !!pending">创建私有知识库</button></form></details>
    <template v-if="active">
      <div class="kb-overview"><div><h2>{{active.name}}</h2><p>{{active.description || '共享知识资料，每位成员的AI会话独立保存。'}}</p></div><div class="kb-metrics"><span><b>{{sources.length}}</b>份资料</span><span><b>{{readyCount}}</b>已构建</span><span><b>{{roleLabel[active.role]}}</b>当前角色</span></div></div>
      <nav class="kb-tabs" aria-label="知识库功能"><button :class="{active:section==='chat'}" :aria-pressed="section==='chat'" :disabled="blocked" @click="section='chat'">问答与人工服务</button><button :class="{active:section==='sources'}" :aria-pressed="section==='sources'" :disabled="blocked" @click="section='sources'">资料与构建 <span>{{sources.length}}</span></button><button :class="{active:section==='versions'}" :aria-pressed="section==='versions'" :disabled="blocked" @click="section='versions'">版本与质量</button><button v-if="capability.can_handle" :class="{active:section==='queue'}" :aria-pressed="section==='queue'" :disabled="blocked" @click="section='queue'">人工处理队列</button><button v-if="active.role==='admin'" :class="{active:section==='members'}" :aria-pressed="section==='members'" :disabled="blocked" @click="section='members'">成员与权限</button></nav>
      <section v-show="section==='chat'" class="kb-chat" aria-label="知识库问答">
        <div class="kb-heading"><div><h2>向知识库提问</h2><p>只检索此库资料；人工接管时暂停自动回答。</p></div><span class="kb-badge" :class="{human:control!=='ai'}" role="status">{{controlLabel[control] || control}}</span></div>
        <div class="kb-toolbar"><button class="secondary-button" :disabled="blocked" @click="newThread">新建会话</button><select :disabled="blocked || !!pending" :value="thread" aria-label="我的知识库会话" @change="restore(($event.target as HTMLSelectElement).value)"><option value="" disabled>我的历史会话</option><option v-for="item in threads" :key="item.thread_id" :value="item.thread_id">{{item.thread_id.slice(0,8)}} · {{new Date(item.updated_at).toLocaleString('zh-CN')}}</option></select></div>
        <div class="kb-messages" aria-live="polite"><p v-if="!messages.length" class="kb-empty">{{readyCount ? '资料已就绪。可以询问操作步骤、技术参数，或核对适用条件。' : '先在「资料与构建」接入并构建资料，也可以直接申请人工协助。'}}</p><article v-for="message in messages" :key="message.message_id" class="kb-message" :class="{mine:message.role==='human'}"><strong>{{message.role==='human' ? '我' : '知迹 · AI'}}</strong><p>{{message.content}}</p></article><p v-if="busy" role="status">正在处理，请稍候…</p></div>
        <form class="kb-composer" @submit.prevent="ask"><label class="sr-only" for="kb-question">知识库问题</label><textarea id="kb-question" v-model="question" :disabled="blocked || !!pending || control!=='ai'" :required="!pending" maxlength="8000" :placeholder="control==='ai' ? '输入与此知识库有关的问题…' : '人工服务中，请在下方补充消息；结案后可恢复AI。'"></textarea><div class="kb-toolbar"><select v-model="mode" aria-label="检索策略" :disabled="blocked || !!pending"><option value="dense">语义检索</option><option value="hybrid">混合检索</option><option value="hybrid_rerank">混合检索＋重排</option></select><button class="primary-button" :disabled="blocked || control!=='ai' || (!pending && !question.trim())">{{busy ? '处理中…' : pending ? '用原请求重试' : '发送问题'}}</button></div></form>
        <article v-if="answer" class="kb-result"><p v-if="answer.decision" :class="{'kb-advice':answer.decision.handoff_recommended}">{{answer.decision.message}}</p><details v-if="answer.citations.length" open><summary>回答依据 · {{answer.citations.length}} 条引用</summary><div v-for="cite in answer.citations" :key="cite.chunk_id" class="kb-citation"><strong>{{cite.filename}}</strong><p>{{cite.snippet}}</p><button class="text-button" :disabled="blocked" @click="citation(cite.chunk_id)">核验原文</button></div></details><pre v-if="sourceText">{{sourceText}}</pre><details><summary>反馈此回答</summary><p>提交即同意向本库管理员分享本题、回答摘要与反馈。</p><label>补充说明<input v-model="feedbackComment" maxlength="2000" :disabled="blocked" /></label><button type="button" class="secondary-button" :disabled="blocked" @click="submitFeedback('helpful')">有帮助</button><button type="button" class="secondary-button" :disabled="blocked" @click="submitFeedback('incorrect')">内容有误</button><button type="button" class="secondary-button" :disabled="blocked" @click="submitFeedback('missing')">资料缺失</button></details></article>
        <HandoffPanel :key="selected+':'+thread" :token="token" :kb="selected" :thread="thread" :user-id="capability.user_id" :can-handle="capability.can_handle" @control="changedControl" @busy="humanWorking" />
      </section>
      <section v-show="section==='sources'" aria-label="资料构建">
        <div class="kb-heading"><div><h2>资料与索引构建</h2><p>接入原件 → 检查切分 → 确认构建 → 用于问答</p></div><button class="secondary-button" :disabled="blocked" @click="run(refreshSources)">刷新构建状态</button></div>
        <p class="kb-recipe">切分方案：{{active.recipe.chunk_strategy==='structure' ? '按章节结构' : '固定字符'}} · {{active.recipe.chunk_size}} 字符 / 重叠 {{active.recipe.chunk_overlap}}</p><p v-if="!asyncEnabled" class="kb-alert kb-error">后台导入未启用。可上传和预览；构建需启用Linux Worker。</p>
        <label v-if="canWrite" class="kb-upload"><strong>批量接入资料</strong><small>文本PDF、Markdown、TXT · 每库最多100份 / 100MiB</small><input type="file" accept=".pdf,.md,.txt" multiple :disabled="blocked" @change="upload" /></label>
        <p v-if="!sources.length" class="kb-empty">尚未接入资料。原文件会保留，可随时下载核对。</p>
        <div class="kb-sources"><article v-for="source in sources" :key="source.source_id" class="kb-card"><div class="kb-heading"><strong>{{source.filename}}</strong><span class="kb-badge">{{source.job ? statuses[source.job.status] || source.job.status : '待构建'}}</span></div><p>{{Math.ceil(source.bytes/1024)}} KiB</p><p v-if="source.job?.last_error" class="kb-error">{{source.job.last_error}}</p><div class="kb-toolbar"><button class="secondary-button" :disabled="blocked" @click="inspect(source)">切分预览</button><button class="text-button" :disabled="blocked" @click="download(source)">下载原件</button><button v-if="canWrite && source.job?.can_retry" class="secondary-button" :disabled="blocked" @click="retry(source)">重试任务</button><button v-if="canWrite" class="text-button danger" :disabled="blocked || ['queued','running'].includes(source.job?.status || '')" @click="removeSource(source)">删除资料及索引</button></div></article></div>
        <section v-if="preview" class="kb-card" aria-label="切分预览"><h3>构建预览</h3><p>{{preview.pages}} 页 · {{preview.characters}} 字符 · {{preview.chunk_count}} 个块</p><p v-for="warning in preview.warnings" :key="warning" class="kb-error">{{warning}}</p><p v-if="preview.preview_truncated">仅展示前20块，构建将处理全部文本。</p><details v-for="chunk in preview.chunks" :key="chunk.chunk_index"><summary>块 {{chunk.chunk_index}} · {{chunk.page_number ? `第${chunk.page_number}页` : ''}} {{chunk.section_path.join(' / ')}}</summary><pre>{{chunk.text}}</pre></details><button v-if="canWrite" class="primary-button" :disabled="blocked || !asyncEnabled" @click="build">确认并构建索引</button></section>
      </section>
      <HandoffPanel v-if="section==='queue' && capability.can_handle" :key="selected+':queue'" :token="token" :kb="selected" :user-id="capability.user_id" :can-handle="capability.can_handle" queue @busy="humanWorking" @control="changedControl" />
      <VersionPanel v-if="section==='versions'" :key="selected+':versions'" :token="token" :kb="selected" :sources="sources" :can-write="canWrite" :admin="active.role==='admin'" @busy="humanWorking" @admitted="run(refreshSources)" />
      <section v-if="section==='members' && active.role==='admin'" aria-label="成员权限管理"><div class="kb-heading"><div><h2>成员与权限</h2><p>资料角色与人工处理能力分别授权。管理员默认无法查看其他成员的私人会话。</p></div></div><form class="kb-toolbar" @submit.prevent="setMember"><label>服务端已配置的用户ID<input v-model="memberId" required maxlength="128" :disabled="blocked" /></label><label>资料角色<select v-model="memberRole" :disabled="blocked"><option value="reader">阅读者：资料和问答</option><option value="editor">编辑者：接入与构建</option><option value="admin">管理员：成员管理</option></select></label><button class="secondary-button" :disabled="blocked">保存角色</button></form><article v-for="member in members" :key="member.user_id" class="kb-member"><div><strong>{{member.user_id}}</strong><p>{{roleLabel[member.role]}} {{member.user_id===active.owner_id ? '· 创建者' : ''}}</p></div><label><input type="checkbox" :checked="member.can_handle" :disabled="blocked" @change="grantHandler(member.user_id,($event.target as HTMLInputElement).checked)" />人工处理权限</label><button v-if="member.user_id!==active.owner_id" class="text-button danger" :disabled="blocked" @click="revoke(member.user_id)">撤销成员权限</button></article><details><summary>权限与发布审计</summary><button class="secondary-button" :disabled="blocked" @click="loadAudit">读取最近审计</button><p v-for="(item,i) in auditRows" :key="i">{{new Date(item.created_at).toLocaleString('zh-CN')}} · {{item.actor}} · {{item.action}}<br />{{JSON.stringify(item.details)}}</p></details><button class="text-button danger" :disabled="blocked || !!sources.length" @click="removeLibrary">归档空知识库</button></section>
    </template>
    <div v-else class="kb-empty"><h2>先选择或创建知识库</h2><p>资料权限、会话和人工处理事项都以知识库为边界。</p></div>
  </section>
</template>

<style scoped>
.kb-panel{overflow:auto;padding:28px 32px;flex:1;min-height:0;color:var(--text,#273729)}.kb-hero,.kb-overview,.kb-heading,.kb-selection,.kb-toolbar{display:flex;justify-content:space-between;align-items:center;gap:16px}.kb-hero{margin-bottom:24px}.kb-hero h1{font-size:27px;margin:8px 0;font-weight:650;letter-spacing:-.5px}.kb-panel h2{font-size:19px;margin:0 0 8px}.kb-panel p{line-height:1.75;color:#64715f;font-size:13px}.kb-count{white-space:nowrap;font-size:12px;color:#63725a;background:#eef2e9;border:1px solid #dce5d5;border-radius:20px;padding:8px 12px}.kb-selection{justify-content:flex-start;margin-bottom:14px}.kb-selection label{flex:1;max-width:520px}.kb-panel label{display:block;font-size:12px;color:#52604e}.kb-panel input:not([type=checkbox]),.kb-panel textarea,.kb-panel select{display:block;width:100%;padding:10px 12px;margin-top:6px;border:1px solid #cdd7c7;border-radius:8px;background:#fff;color:inherit;min-width:0}.kb-panel input[type=checkbox]{accent-color:#416a48;margin-right:7px}.kb-panel textarea{min-height:80px;resize:vertical}.kb-panel select{width:auto;max-width:100%}.kb-selection select{width:100%}.kb-create{border:1px dashed #cdd7c7;border-radius:10px;padding:14px 16px!important}.kb-form-grid{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-top:16px}.span-all{grid-column:1/-1}.kb-overview{padding:24px 0 18px}.kb-overview p{margin:0;max-width:540px}.kb-metrics{display:flex;gap:24px;flex-shrink:0}.kb-metrics span{display:flex;flex-direction:column;gap:5px;font-size:11px;color:#77816e}.kb-metrics b{font-size:18px;color:#35513a;font-weight:600}.kb-tabs{display:flex;gap:6px;border-bottom:1px solid #dce3d7;margin-bottom:24px;overflow:auto}.kb-tabs button{padding:12px 16px;font-size:13px;white-space:nowrap;border-bottom:3px solid transparent;color:#6b7665}.kb-tabs button.active{color:#315a3b;border-color:#476d44;background:#edf3e8;border-radius:8px 8px 0 0;font-weight:600}.kb-tabs span{margin-left:5px;font-size:10px}.kb-heading p{margin:0 0 12px}.kb-badge{font-size:11px;white-space:nowrap;color:#43683c;background:#eaf2e3;border-radius:20px;padding:6px 10px}.kb-badge.human{background:#fff0d8;color:#976521}.kb-toolbar{justify-content:flex-start;flex-wrap:wrap;margin:12px 0}.kb-toolbar select{margin:0}.kb-messages{max-height:460px;overflow:auto;padding:12px 0}.kb-message{padding:16px 20px;border:1px solid #e2e7dc;border-radius:12px;margin:10px 0;background:#fff}.kb-message.mine{background:#f0f4eb;border-color:transparent;margin-left:32px}.kb-message strong{font-size:12px;color:#43603d}.kb-message p{white-space:pre-wrap;overflow-wrap:anywhere;color:#33402e}.kb-composer{padding:12px;border:1px solid #cdd8c6;border-radius:14px;background:white;margin-bottom:18px}.kb-composer textarea{border:0;margin:0}.kb-composer .kb-toolbar{justify-content:space-between;margin:8px 0 0}.kb-result{margin:18px 0}.kb-citation{padding:12px;border-left:3px solid #a6ba93;margin:12px 0}.kb-advice{padding:12px 16px;border-radius:8px;background:#fff3dc;color:#825e26!important}.kb-empty{text-align:center;padding:38px 20px;color:#7b8774}.kb-card{border:1px solid #dce3d7;border-radius:12px;padding:18px;margin:12px 0;background:white;min-width:0}.kb-card strong{overflow-wrap:anywhere}.kb-sources{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(360px,100%),1fr));gap:14px}.kb-upload{display:flex!important;flex-direction:column;gap:10px;padding:24px;border:1px dashed #9bb48d;border-radius:12px;background:#f1f6eb;margin:20px 0}.kb-upload input{background:transparent!important;border:0!important;padding:0!important}.kb-recipe{padding:10px 14px;background:#f2f4ed;border-radius:8px}.kb-panel details{padding:12px 0}.kb-panel summary{cursor:pointer;font-size:13px;font-weight:600}.kb-panel pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:300px;overflow:auto;background:#f3f6ee;padding:14px;font-size:12px;border-radius:8px}.kb-alert{padding:12px 16px;border-radius:9px;background:#edf4e8}.kb-panel .kb-error{color:#aa3434;background:#fff1ec}.kb-panel button:disabled{opacity:.5;cursor:not-allowed}.kb-member{display:flex;align-items:center;gap:20px;justify-content:space-between;padding:18px 0;border-top:1px solid #e2e7dc}.kb-member p{margin:4px 0}.kb-member label{display:flex;align-items:center}.danger{color:#9d4a36}@media(max-width:850px){.kb-panel{padding:20px}.kb-overview{align-items:flex-start;flex-direction:column}.kb-metrics{gap:28px}.kb-hero{align-items:flex-start}.kb-count{display:none}.kb-form-grid{grid-template-columns:1fr}.kb-member{flex-wrap:wrap}.kb-hero h1{font-size:23px}.kb-tabs button{padding:10px 12px}.kb-heading{align-items:flex-start}.kb-selection{align-items:flex-end}}
</style>
