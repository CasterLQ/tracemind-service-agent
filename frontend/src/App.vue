<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue';
import Sidebar from './components/Sidebar.vue';
import ChatPanel from './components/ChatPanel.vue';
import EvidencePanel from './components/EvidencePanel.vue';
import Icon from './components/Icon.vue';
import SupportPanel from './components/SupportPanel.vue';
import KnowledgePanel from './components/KnowledgePanel.vue';
import { useWorkbench } from './useWorkbench';

const { board, state } = useWorkbench();
const draft = ref(''), accessToken = ref('');
let authEpoch=0;let authAbort:AbortController|null=null;
const authMode=ref('dev'), username=ref(''), password=ref(''), authError=ref(''), authenticating=ref(false);
const knowledgeModel = ref(''), knowledgeVersion = ref('');
const scopeInvalid = computed(() => !!knowledgeModel.value.trim() !== !!knowledgeVersion.value.trim());
const knowledgeScope = computed(() => knowledgeModel.value.trim() && knowledgeVersion.value.trim() ? {knowledge_model: knowledgeModel.value.trim(), knowledge_version: knowledgeVersion.value.trim()} : undefined);
const supportToken = ref(''), workspace = ref<'rag' | 'support' | 'knowledge'>('knowledge');
const knowledgeBusy = ref(false);
const sidebarOpen = ref(false), evidenceOpen = ref(false);
const connectDialog = ref<HTMLDialogElement>(), confirmDialog = ref<HTMLDialogElement>();
const fileInput = ref<HTMLInputElement>();
const confirmation = shallowRef<{ message: string; action: () => void; owner: object } | null>(null);
async function openConnect() { accessToken.value='';password.value='';authError.value='';try {const response=await fetch('/api/auth/config',{cache:'no-store'});if(!response.ok)throw new Error('无法读取登录配置');authMode.value=(await response.json()).mode;}catch(e){authError.value=e instanceof Error?e.message:'无法读取登录配置';}connectDialog.value?.showModal(); }
function closeConnect() { authEpoch++;authAbort?.abort();authAbort=null;authenticating.value=false;password.value=''; if (state.value.connecting) board.disconnect(); accessToken.value = ''; connectDialog.value?.close(); }
async function connect() {
  if(authenticating.value)return;
  authenticating.value=true;const epoch=++authEpoch;authAbort=new AbortController();authError.value='';const previous=supportToken.value;let created=false;let token=accessToken.value;accessToken.value='';
  try {
    if(authMode.value==='session') {
      const response=await fetch('/api/auth/login',{signal:authAbort.signal,method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:username.value,password:password.value})});
      password.value='';const data=await response.json();if(!response.ok)throw new Error(data?.error?.message || '登录失败');token=data.access_token;created=true;if(epoch!==authEpoch)throw new Error('连接已取消');
    }
    if(authMode.value==='session'&&previous&&previous!==token){const old=await fetch('/api/auth/logout',{method:'POST',headers:{Authorization:'Bearer '+previous}});if(!old.ok&&old.status!==401)throw new Error('原会话撤销未确认，请先重试退出。');}
    if(epoch!==authEpoch)throw new Error('连接已取消');
    if(await board.connect(token)){supportToken.value=token;connectDialog.value?.close();sidebarOpen.value=false;}
    else if(authMode.value==='session' && token) await fetch('/api/auth/logout',{method:'POST',headers:{Authorization:'Bearer '+token}});
  } catch(e){if(created&&token){try{await fetch('/api/auth/logout',{method:'POST',headers:{Authorization:'Bearer '+token}});}catch{/* Expiry bounds an unconfirmed network revocation. */}}if(epoch===authEpoch)authError.value=e instanceof Error?e.message:'连接失败';}
  finally{if(epoch===authEpoch){password.value='';authenticating.value=false;authAbort=null;}}
}
async function disconnect(){let message='已退出，本页数据已清除。';if(authMode.value==='session'&&supportToken.value){try{const response=await fetch('/api/auth/logout',{method:'POST',headers:{Authorization:'Bearer '+supportToken.value}});if(!response.ok)message='本地连接已清除；服务端会话撤销未确认。';}catch{message='本地连接已清除；网络恢复前无法确认服务端撤销。';}}board.disconnect(message);closeConnect();}

function confirm(message: string, action: () => void) { confirmation.value = { message, action, owner: board.state }; confirmDialog.value?.showModal(); }
function accept() { const pending = confirmation.value; confirmation.value = null; confirmDialog.value?.close(); if (pending?.owner === board.state && state.value.connected) pending.action(); }
function create() {
  const run = () => { if (board.newThread(true)) { draft.value = ''; sidebarOpen.value = false; } };
  if (state.value.pending) confirm('新建对话会丢弃本页恢复信息，服务端请求可能已产生调用。继续吗？', run);
  else run();
}
function upload() { if (!state.value.connected) openConnect(); else if (!scopeInvalid.value) fileInput.value?.click(); }
async function selectedFile(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0]; input.value = '';
  if (file && !scopeInvalid.value) await board.upload(file, knowledgeScope.value);
}
function escape(event: KeyboardEvent) { if (event.key === 'Escape') { sidebarOpen.value = false; evidenceOpen.value = false; } }
watch(() => state.value.connected, (connected) => {
  draft.value = ''; confirmation.value = null; confirmDialog.value?.close();
  if (!connected) { knowledgeModel.value = ''; knowledgeVersion.value = ''; supportToken.value = ''; sidebarOpen.value = false; evidenceOpen.value = false; }
});
onMounted(async () => { window.addEventListener('keydown', escape); await nextTick(); });
onBeforeUnmount(() => window.removeEventListener('keydown', escape));
</script>

<template>
  <div class="workbench" :class="{ 'sidebar-open': sidebarOpen, 'evidence-open': evidenceOpen, 'knowledge-mode': workspace === 'knowledge' }">
    <button v-if="sidebarOpen || evidenceOpen" class="drawer-backdrop" aria-label="关闭侧栏" @click="sidebarOpen = false; evidenceOpen = false"></button>
    <Sidebar v-if="workspace !== 'knowledge'" :state="state" :board="board" @connect="openConnect" @create="create" @upload="upload" @selected="sidebarOpen = false" @confirm="confirm" />
    <aside v-if="workspace === 'knowledge'" class="sidebar knowledge-sidebar"><a class="brand" href="/"><span class="brand-mark"><Icon name="layers" /></span><span>知迹服务助手<span class="brand-en">TRACEMIND SERVICE</span></span></a><div class="sidebar-content"><span class="eyebrow">知识服务流程</span><ol class="knowledge-guide"><li><b>构建可信知识</b><p>接入原件、检查切分、异步建立索引。</p></li><li><b>有据回答</b><p>Agent检索与核验，引用可以追溯。</p></li><li><b>人工接管</b><p>授权处理人认领、回复并结案。</p></li></ol><p class="side-tip">每个知识库独立授权；成员的AI聊天各自私有。</p></div><div class="sidebar-footer"><span class="workspace-avatar"><Icon name="layers" /></span><div><strong>知识库工作台</strong><span>{{state.connected ? '已连接' : '尚未连接'}}</span></div><button class="icon-button" :aria-label="state.connected ? '连接设置' : '连接工作区'" @click="openConnect"><Icon name="link" /></button></div></aside>
    <main class="main-area">
      <header class="workspace-header"><div class="header-left"><button class="icon-button mobile-menu" aria-label="打开工作区导航" :aria-expanded="sidebarOpen" @click="sidebarOpen = !sidebarOpen; evidenceOpen = false"><Icon name="menu" /></button><span class="header-path">{{workspace==='knowledge' ? '知识服务' : '个人工作区'}}<Icon name="chevron" /><strong>{{ workspace==='knowledge' ? '知识库工作台' : state.activeThread ? `对话 ${state.activeThread.slice(0, 8)}` : '知识问答' }}</strong></span></div><div class="header-right"><span class="service-badge" :class="{ connected: state.connected }"><i class="status-dot" :class="{ online: state.connected && state.health === 'ok' }"></i>{{ state.connected ? (state.health === 'ok' ? '服务就绪' : '服务状态待检查') : '未连接' }}</span><button v-if="workspace !== 'knowledge'" class="icon-button evidence-toggle" aria-label="查看证据与执行过程" :aria-expanded="evidenceOpen" @click="evidenceOpen = !evidenceOpen; sidebarOpen = false"><Icon name="layers" /></button></div></header>
      <div v-if="state.error || state.notice" class="notification" :class="{ error: !!state.error }" role="status"><div><strong v-if="state.error">{{ state.error.code }}</strong><span>{{ state.error?.message || state.notice }}</span><code v-if="state.error?.trace_id">{{ state.error.trace_id }}</code></div><button class="icon-button" aria-label="关闭提示" @click="board.clearError()"><Icon name="close" /></button></div>
      <nav class="support-navigation" aria-label="工作模式"><button class="secondary-button" :aria-pressed="workspace === 'knowledge'" :disabled="knowledgeBusy || state.busy" @click="workspace = 'knowledge'">知识库工作台</button><button class="secondary-button" :aria-pressed="workspace === 'rag'" :disabled="knowledgeBusy || state.busy" @click="workspace = 'rag'">个人知识问答</button><button class="secondary-button" :aria-pressed="workspace === 'support'" :disabled="knowledgeBusy || state.busy" @click="workspace = 'support'">服务助手 · 工单办理</button></nav>
      <div v-if="workspace !== 'knowledge'" class="support-navigation"><label>资料型号 <input v-model="knowledgeModel" maxlength="128" placeholder="可选，如 redis" :disabled="state.busy" /></label><label>资料版本 <input v-model="knowledgeVersion" maxlength="64" placeholder="与型号成对填写" :disabled="state.busy" /></label><small>{{scopeInvalid ? '型号与版本须成对填写' : '用于资料上传和知识问答；服务助手按设备档案匹配'}}</small></div>
      <KnowledgePanel v-if="workspace === 'knowledge' && state.connected && supportToken" :key="supportToken" :token="supportToken" @busy="knowledgeBusy = $event" />
      <div v-else-if="workspace === 'knowledge'" class="support-navigation"><p>连接后创建、构建和管理知识库。</p><button class="primary-button" @click="openConnect">连接工作区</button></div>
      <SupportPanel v-else-if="workspace === 'support' && state.connected && supportToken" :key="supportToken" :token="supportToken" />
      <div v-else-if="workspace === 'support'" class="support-navigation"><p>请先连接知识空间，再使用服务助手。</p><button class="primary-button" @click="openConnect">连接知识空间</button></div>
      <ChatPanel v-else :knowledge-scope="knowledgeScope" :scope-invalid="scopeInvalid" v-model="draft" :state="state" :board="board" @connect="openConnect" @upload="upload" @evidence="evidenceOpen = true; sidebarOpen = false" />
    </main>
    <EvidencePanel v-if="workspace !== 'knowledge'" :state="state" :board="board" />
    <input ref="fileInput" class="sr-only" type="file" accept=".pdf,.md,.txt" aria-label="选择知识资料" @change="selectedFile" />
    <dialog ref="connectDialog" class="modal" @cancel.prevent="closeConnect" @close="accessToken = ''"><form @submit.prevent="connect"><div class="modal-heading"><span class="modal-symbol"><Icon name="link" /></span><button class="icon-button" type="button" aria-label="关闭连接设置" @click="closeConnect"><Icon name="close" /></button></div><span class="eyebrow">YOUR PRIVATE WORKSPACE</span><h2>{{ state.connected ? '连接设置' : '连接你的知识空间' }}</h2><p>{{authMode==='session' ? '使用管理员配置的账号登录。会话仅保留在本页内存，退出会撤销会话。' : '使用服务端开发令牌连接。令牌只保留在本页内存。'}}</p><template v-if="authMode==='session'"><label for="login-user">用户ID</label><input id="login-user" v-model="username" autocomplete="username" pattern="[a-z0-9_-]{1,128}" required :disabled="authenticating" /><label for="login-password">密码</label><input id="login-password" v-model="password" type="password" autocomplete="current-password" maxlength="256" required :disabled="authenticating" /></template><label v-else for="access-token">访问令牌</label><input v-if="authMode==='dev'" id="access-token" v-model="accessToken" type="password" autocomplete="off" placeholder="输入访问令牌" required autofocus :disabled="state.connecting" /><p v-if="authError" class="form-error" role="alert">{{authError}}</p><p v-if="state.error" class="form-error">{{ state.error.message }}</p><button class="primary-button modal-submit" :disabled="state.connecting || authenticating">{{ state.connecting || authenticating ? '正在连接…' : state.connected ? '切换连接' : '连接工作区' }}<Icon name="arrow" /></button><button v-if="state.connected" class="text-button disconnect-button" type="button" @click="disconnect">断开当前连接</button><a class="legacy-link" href="/legacy">打开原版工作台 <Icon name="arrow" /></a></form></dialog>
    <dialog ref="confirmDialog" class="modal confirmation" @cancel="confirmation = null"><span class="eyebrow">请确认操作</span><h2>继续操作？</h2><p>{{ confirmation?.message }}</p><div class="modal-actions"><button class="secondary-button" @click="confirmation = null; confirmDialog?.close()">取消</button><button class="primary-button" @click="accept">确认</button></div></dialog>
  </div>
</template>

<style scoped>
.knowledge-mode{grid-template-columns:236px minmax(0,1fr)}.knowledge-guide{list-style:none;padding:12px 4px;margin:0;counter-reset:step}.knowledge-guide li{counter-increment:step;padding:18px 0;border-bottom:1px solid #dce4d4}.knowledge-guide li:before{content:counter(step,decimal-leading-zero);display:block;color:#879d77;font-size:11px;margin-bottom:8px;letter-spacing:2px}.knowledge-guide b{font-size:14px;color:#426039}.knowledge-guide p{font-size:12px;color:#76816d;line-height:1.8;margin:8px 0}.knowledge-sidebar .side-tip{font-size:11px;line-height:1.8}.support-navigation button[aria-pressed=true]{background:#e6efdf;border-color:#a3b98e;color:#335a32}
@media(max-width:1090px){.knowledge-mode{grid-template-columns:225px minmax(0,1fr)}}@media(max-width:740px){.knowledge-mode{display:flex}.support-navigation{flex-wrap:wrap}}
</style>
