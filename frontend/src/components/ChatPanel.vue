<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue';
import Icon from './Icon.vue';
import type { Mode, WorkbenchState } from '../types';
import type { Board } from '../useWorkbench';
const props = defineProps<{ state: WorkbenchState; board: Board; knowledgeScope?: {knowledge_model: string; knowledge_version: string}; scopeInvalid?: boolean }>();
const emit = defineEmits<{ connect: []; upload: []; evidence: [] }>();
const draft = defineModel<string>({ required: true });
const mode = ref<Mode>('dense');
const skipMemory = ref(true);
const history = ref<HTMLElement>();
const ready = computed(() => props.state.documents.filter(d => d.status === 'ready').length);
const blocked = computed(() => props.scopeInvalid || props.state.busy || !!props.state.pending || props.state.loadingHistory || !!props.state.messageCursor || props.state.hasUnfinished);
const suggestions = [
  { icon: 'file', title: '读懂一份资料', prompt: '请概括这份资料的核心内容，并指出关键依据。', description: '从概览开始，定位关键观点' },
  { icon: 'layers', title: '串联多个线索', prompt: '请结合资料，梳理相关组件之间的依赖关系。', description: '跨资料检索，找到信息之间的关联' },
  { icon: 'activity', title: '找到具体答案', prompt: '资料中描述的故障恢复流程是什么？请附上引用。', description: '核对操作步骤，追溯原文依据' },
];
watch(() => props.state.connected, () => { mode.value = 'dense'; skipMemory.value = true; });
watch(() => [props.state.messages.length, props.state.busy], async () => { await nextTick(); history.value?.scrollTo({ top: history.value.scrollHeight, behavior: 'smooth' }); });
async function send() {
  if (!props.state.connected) { emit('connect'); return; }
  if (blocked.value || !draft.value.trim()) return;
  const message = draft.value;
  const sent = props.board.send(message, mode.value, skipMemory.value, props.knowledgeScope);
  // send() reserves synchronously; only clear a draft that actually became pending.
  if (props.board.state.pending) draft.value = '';
  await sent;
}
function keydown(event: KeyboardEvent) {
  if (!event.shiftKey && !event.isComposing) { event.preventDefault(); void send(); }
}
async function sources(index: number) { emit('evidence'); await props.board.showResult(index); }
</script>

<template>
  <section class="chat-panel" aria-label="知识问答">
    <div ref="history" class="chat-history" :class="{ 'has-messages': state.messages.length }">
      <div v-if="!state.messages.length" class="welcome">
        <div class="welcome-kicker"><span></span> YOUR KNOWLEDGE, CONNECTED</div>
        <div class="welcome-symbol"><Icon name="layers" /><span class="symbol-small"><Icon name="spark" /></span></div>
        <h1>让知识，<br />成为有依据的答案<span>。</span></h1>
        <p class="welcome-description">连接散落的资料，追溯每一次回答。<br />从一个好问题开始，探索你的知识空间。</p>
        <div class="welcome-actions"><button class="primary-button" @click="state.connected ? emit('upload') : emit('connect')"><Icon :name="state.connected ? 'upload' : 'link'" />{{ state.connected ? '前往知识库上传' : '连接工作区' }}<Icon name="arrow" /></button><span v-if="state.connected" class="ready-count"><i class="status-dot online"></i>{{ ready }} 份资料已就绪</span><span v-else class="welcome-meta">你的资料 · 你的知识空间</span></div>
        <div class="suggestions"><button v-for="item in suggestions" :key="item.title" :disabled="blocked" @click="draft = item.prompt"><Icon :name="item.icon" /><strong>{{ item.title }}</strong><small>{{ item.description }}</small><span class="suggestion-arrow"><Icon name="arrow" /></span></button></div>
      </div>
      <div v-else class="message-list">
        <div v-if="state.loadingHistory" class="loading-note"><span class="spinner"></span>正在读取会话…</div>
        <button v-if="state.messageCursor" class="text-button history-more" :disabled="state.loadingHistory" @click="board.moreMessages()">加载后续记录后继续对话</button>
        <div v-if="state.hasUnfinished" class="inline-note">此会话存在未完成轮次。请在原页面恢复请求，或新建对话。</div>
        <article v-for="(message, index) in state.messages" :key="message.message_id || message.local_id || `${message.turn_id}-${index}`" class="message" :class="message.role">
          <div class="message-avatar"><Icon :name="message.role === 'ai' ? 'layers' : 'message'" /></div>
          <div class="message-main"><div class="message-label">{{ message.role === 'ai' ? '知迹' : '你' }}<span>{{ message.role === 'ai' ? '基于资料的回答' : message.turn_status === 'interrupted' ? '请求已中断' : '提问' }}</span></div><div class="message-body">{{ message.content }}</div><div v-if="message.role === 'ai'" class="message-actions"><button v-if="message.turn_id || message.result?.turn_id" class="text-button" :disabled="state.cardBusy" @click="sources(index)"><Icon name="file" />查看本轮证据</button><span v-if="message.result?.citations.length" class="answer-source-count">{{ message.result.citations.length }} 个引用</span></div></div>
        </article>
        <div v-if="state.busy" class="message ai working-message" role="status"><div class="message-avatar"><Icon name="layers" /></div><div><div class="message-label">知迹<span class="working-dots">正在处理</span></div><p>{{ state.streamStatus === 'reconnecting' ? '正在只读恢复进度连接…' : state.streamStatus === 'reading_result' ? '正在读取已保存的回答…' : '正在检索资料与核对证据…' }}</p><button class="text-button" @click="emit('evidence')">查看实时执行过程 <Icon name="arrow" /></button></div></div>
      </div>
    </div>
    <div class="composer-area">
      <div v-if="state.pending && !state.busy" class="recovery-box"><div><Icon name="activity" /><strong>原请求已保留</strong></div><p>观察只读取状态；同键重试可能继续调用模型。</p><div class="recovery-actions"><button v-if="state.pending.turn" class="secondary-button" @click="board.reconnect()">只读观察</button><button class="secondary-button" @click="board.retry()">原请求重试</button></div></div>
      <form class="composer" :class="{ disabled: !state.connected }" @submit.prevent="send">
        <label class="sr-only" for="question">输入你的问题</label><textarea id="question" v-model="draft" maxlength="8000" rows="2" :placeholder="state.connected ? '向你的资料提问，或继续追问…' : '连接工作区，开始一次有依据的对话…'" :disabled="blocked" @keydown.enter="keydown"></textarea>
        <div class="composer-tools"><div class="composer-options"><button class="icon-button" type="button" aria-label="前往知识库上传" :disabled="state.busy || state.documentBusy" @click="emit('upload')"><Icon name="plus" /></button><label class="sr-only" for="retrieval-mode">检索模式</label><select id="retrieval-mode" v-model="mode" :disabled="blocked"><option value="dense">语义检索</option><option value="hybrid">混合检索</option><option value="hybrid_rerank">混合检索 + 重排</option></select><label class="skip-memory"><input v-model="skipMemory" type="checkbox" :disabled="blocked" />本轮不使用记忆</label></div><button v-if="state.busy" class="send-button stop-button" type="button" aria-label="断开本次进度连接" title="断开连接，保留原请求恢复信息" @click="board.stopStream()"><Icon name="stop" /></button><button v-else class="send-button" type="submit" aria-label="发送问题" :disabled="!state.connected || blocked || !draft.trim()"><Icon name="arrow" /></button></div>
      </form>
      <div class="composer-footer"><span><Icon name="lock" />基于你的资料，引用可回溯</span><span class="keyboard-tip">Enter 发送 <span>·</span> Shift + Enter 换行</span></div>
    </div>
  </section>
</template>
