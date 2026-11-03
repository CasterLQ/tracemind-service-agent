<script setup lang="ts">
import { ref } from 'vue';
import Icon from './Icon.vue';
import type { WorkbenchState } from '../types';
import type { Board } from '../useWorkbench';
const props = defineProps<{ state: WorkbenchState; board: Board }>();
const emit = defineEmits<{ connect: []; create: []; upload: []; selected: []; confirm: [message: string, action: () => void] }>();
const tab = ref('threads');
const date = (value?: string) => value ? new Date(value).toLocaleDateString('zh-CN', { month: 'short', day: 'numeric' }) : '刚刚';
const status = (value: string) => ({ ready: '已就绪', processing: '处理中', indexing: '索引中', deleting: '删除中', failed: '处理失败', pending: '待处理' }[value] || value);
const jobStatus = (value: string) => ({ queued: '排队中', running: '正在解析与索引', completed: '已完成', failed: '导入失败', expired: '文件已过期，请重新上传' }[value] || value);
function select(value: string) { void props.board.selectThread(value); emit('selected'); }
function changeTab(value: string) { tab.value = value; if (value === 'memory') void props.board.refreshMemory(); }
</script>

<template>
  <aside class="sidebar">
    <a class="brand" href="/" aria-label="知迹工作台首页"><span class="brand-mark"><Icon name="layers" /></span><span>知迹服务助手<span class="brand-en">TRACEMIND SERVICE</span></span><span class="brand-dot">.</span></a>
    <button class="new-chat" :disabled="!state.connected || state.busy" @click="emit('create')"><Icon name="plus" />新建对话<span class="key-hint">＋</span></button>
    <div class="nav-tabs" aria-label="工作区导航">
      <button :class="{ active: tab === 'threads' }" @click="changeTab('threads')"><Icon name="message" />会话</button>
      <button :class="{ active: tab === 'documents' }" @click="changeTab('documents')"><Icon name="folder" />资料</button>
      <button :class="{ active: tab === 'memory' }" @click="changeTab('memory')"><Icon name="brain" />记忆</button>
    </div>
    <div class="sidebar-content">
      <template v-if="tab === 'threads'">
        <div class="section-caption"><span>最近会话</span><button class="icon-button" aria-label="刷新会话" :disabled="!state.connected" @click="board.refreshThreads()"><Icon name="refresh" /></button></div>
        <div v-if="!state.threads.length" class="side-empty"><Icon name="message" /><p>让知识有迹可循</p><small>{{ state.connected ? '新建一个对话，开始探索你的资料。' : '连接工作区后，这里会显示你的会话。' }}</small></div>
        <div v-for="thread in state.threads" :key="thread.thread_id" class="thread-row" :class="{ selected: state.activeThread === thread.thread_id }">
          <button class="thread-main" :disabled="state.busy || !!state.pending" @click="select(thread.thread_id)"><Icon name="message" /><span>对话 {{ thread.thread_id.slice(0, 8) }}<small>{{ date(thread.updated_at || thread.created_at) }}</small></span></button>
          <button class="icon-button thread-delete" aria-label="删除会话" :disabled="state.busy" @click="emit('confirm', '删除这个会话及其关联数据？此操作无法在工作台撤销。', () => { void board.deleteThread(thread.thread_id); })"><Icon name="trash" /></button>
        </div>
        <button v-if="state.threadCursor" class="text-button load-more" @click="board.refreshThreads(true)">加载更多会话</button>
        <div v-for="thread in state.deletingThreads" :key="thread" class="cleanup-row"><small>会话删除待完成</small><button class="text-button" :disabled="state.busy" @click="board.deleteThread(thread)">继续清理</button></div>
      </template>
      <template v-else-if="tab === 'documents'">
        <div class="section-caption"><span>知识资料 · {{ state.documents.length }}</span><button class="icon-button" aria-label="刷新资料" :disabled="!state.connected" @click="board.refreshDocuments(); board.refreshJobs()"><Icon name="refresh" /></button></div>
        <button class="upload-card" :disabled="state.documentBusy || state.busy" @click="emit('upload')"><Icon name="upload" /><strong>{{ state.documentBusy ? '正在解析并建立索引…' : '上传资料' }}</strong><small>PDF · Markdown · TXT / 最大10MB</small></button>
        <section v-if="state.asyncIngest && state.jobs.length" class="import-jobs" aria-label="后台导入任务"><div class="section-caption"><span>后台导入任务</span><small>自动更新</small></div><article v-for="job in state.jobs" :key="job.job_id" class="document-card"><div class="document-title"><Icon :name="job.status === 'completed' ? 'check' : 'activity'" /><strong>{{ job.filename }}</strong></div><span class="tiny-status" :class="{ ready: job.status === 'completed' }">{{ jobStatus(job.status) }}</span><p v-if="job.last_error" class="job-error">{{ job.last_error === 'QUEUE_UNAVAILABLE' ? '队列暂不可用，任务已保存，稍后自动投递。' : job.last_error }}</p><button v-if="job.can_retry" class="text-button" :disabled="state.documentBusy || state.busy" @click="board.retryJob(job.job_id)">重试导入（最多3次）</button></article></section>
        <div v-for="doc in state.documents" :key="doc.document_id" class="document-card"><div class="document-title"><Icon name="file" /><strong>{{ doc.filename }}</strong><button class="icon-button" :disabled="state.busy || state.documentBusy" aria-label="删除资料" @click="emit('confirm', '删除这份资料？关联引用将失效。', () => { void board.deleteDocument(doc.document_id); })"><Icon name="trash" /></button></div><span class="tiny-status" :class="{ ready: doc.status === 'ready' }">{{ status(doc.status) }}</span></div>
        <p v-if="!state.documents.length" class="muted side-tip">上传技术文档、项目笔记或操作手册，让回答拥有可验证的依据。</p>
      </template>
      <template v-else>
        <div class="section-caption"><span>跨会话记忆</span><button class="icon-button" aria-label="刷新记忆" :disabled="!state.connected || state.memoryBusy" @click="board.refreshMemory()"><Icon name="refresh" /></button></div>
        <div class="memory-consent"><div><strong>记忆偏好</strong><p>只保存你明确要求记住的信息。</p></div><input aria-label="启用跨会话记忆" type="checkbox" :checked="state.memorySettings?.enabled" :disabled="(!state.memorySettings?.global_enabled && !state.memorySettings?.enabled) || state.memoryBusy || state.busy || !!state.pending" @change="board.changeMemory(($event.target as HTMLInputElement).checked)" /></div>
        <p v-if="!state.memorySettings?.global_enabled" class="muted side-tip">服务端暂未启用记忆。开启后，可在这里查看和撤回。</p>
        <p v-else-if="!state.memories.length" class="muted side-tip">{{ state.memorySettings.effective_enabled ? '还没有保存的记忆。' : '记忆已关闭，已存内容暂不使用和展示。' }}</p>
        <article v-for="memory in state.memories" :key="memory.memory_id" class="memory-card"><span class="eyebrow">{{ memory.type }} / {{ memory.key }}</span><p>{{ memory.value }}</p><small>模型估计置信度 {{ memory.confidence }} · 修订 {{ memory.revision }}</small><small>{{ memory.expires_at ? `到期：${date(memory.expires_at)}` : '未设置到期时间' }}</small><p v-if="memory.source_excerpt" class="memory-excerpt">{{ memory.source_excerpt }}</p><div class="memory-actions"><button v-if="memory.source_thread_id" class="text-button" :disabled="state.busy || !!state.pending" @click="select(memory.source_thread_id)">来源会话</button><button class="text-button danger" :disabled="state.memoryBusy || state.busy || !!state.pending" @click="emit('confirm', '撤回这条记忆？原始会话正文仍会保留。', () => { void board.deleteMemory(memory.memory_id); })">撤回</button></div></article>
        <button v-if="state.memoryCursor" class="text-button load-more" :disabled="state.memoryBusy" @click="board.refreshMemory(true)">加载更多记忆</button>
      </template>
    </div>
    <div class="sidebar-footer"><span class="workspace-avatar"><Icon name="layers" /></span><div><strong>个人知识空间</strong><span><i class="status-dot" :class="{ online: state.connected }"></i>{{ state.connected ? '已连接' : '尚未连接' }}</span></div><button class="icon-button" :aria-label="state.connected ? '连接设置' : '连接工作区'" @click="emit('connect')"><Icon name="link" /></button></div>
  </aside>
</template>
