<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import Icon from './Icon.vue';
import type { ProgressEvent, WorkbenchState } from '../types';
import type { Board } from '../useWorkbench';
const props = defineProps<{ state: WorkbenchState; board: Board }>();
const tab = ref('sources');
const copied = ref(false);
const citations = computed(() => props.state.result?.citations || []);
watch(() => props.state.busy, busy => { if (busy) tab.value = 'progress'; });
watch(() => props.state.connected, () => { copied.value = false; tab.value = 'sources'; });
function title(event: ProgressEvent) {
  return ({ accepted: '请求已接收', planning: event.payload.stage === 'verify' ? '检查回答依据' : '分析问题与规划', tool_started: event.payload.tool === 'read_chunk' ? '读取原文块' : '检索知识库', tool_finished: '工具执行完成', graph_retrieved: event.payload.status === 'used' ? '图谱路径补查完成' : '采用基础检索结果', evidence_checked: '证据校验完成', terminal: '回答已保存' })[event.type];
}
function detail(event: ProgressEvent) {
  const values = [];
  if (event.payload.step !== undefined) values.push(`第 ${event.payload.step} 步`);
  if (event.payload.count !== undefined) values.push(`${event.payload.count} 条结果`);
  if (event.payload.status === 'sufficient') values.push('证据充分');
  if (event.payload.status === 'insufficient') values.push('需要更多依据');
  return values.join(' · ');
}
const outcome = computed(() => ({ answered: '已回答', needs_clarification: '需要澄清', insufficient_evidence: '资料不足', budget_exhausted: '达到预算', dependency_failed: '服务暂不可用' }[props.state.result?.outcome || ''] || '已完成'));
async function copyTrace() {
  const trace = props.state.result?.trace_id;
  if (!trace) return;
  try { await navigator.clipboard.writeText(trace); copied.value = true; }
  catch { copied.value = false; }
}
</script>

<template>
  <aside class="evidence-panel">
    <div class="panel-heading"><Icon name="layers" /><span>回答的每一步，都有依据</span></div>
    <div class="panel-tabs"><button :class="{ active: tab === 'sources' }" @click="tab = 'sources'">引用来源 <span>{{ citations.length }}</span></button><button :class="{ active: tab === 'progress' }" @click="tab = 'progress'">执行过程 <i v-if="state.busy" class="live-indicator"></i></button></div>
    <div class="evidence-content">
      <template v-if="tab === 'sources'">
        <div v-if="state.cardBusy || state.sourceBusy" class="loading-note"><span class="spinner"></span>正在验证当前来源…</div>
        <div v-if="!citations.length && !state.cardBusy" class="panel-empty"><span class="empty-orbit"><Icon name="file" /></span><h3>{{ state.result ? '本轮没有引用' : '让答案回到原文' }}</h3><p>{{ state.result?.sourcesStale ? '来源状态已变化，相关片段已清除。' : state.result ? '直接说明、澄清或资料不足时，可能不附带引用。' : '提问后，在这里核对引用片段，并打开原文块。' }}</p><span class="empty-caption">有来源 · 可核对 · 可追溯</span></div>
        <article v-for="(citation, index) in citations" :key="citation.chunk_id" class="citation-card"><div class="citation-title"><span class="source-number">{{ index + 1 }}</span><strong>{{ citation.filename }}</strong></div><span class="source-location">{{ citation.page_number ? `第 ${citation.page_number} 页 · ` : '' }}文本块 {{ citation.chunk_index }}<template v-if="citation.section_path?.length"> · {{ citation.section_path.join(' / ') }}</template></span><p v-if="citation.source_status === 'stale'" class="stale-note">来源已失效，原片段不再展示。</p><template v-else><p class="citation-snippet">{{ citation.snippet }}</p><button class="text-button" :disabled="state.sourceBusy" @click="board.openCitation(citation.chunk_id)">查看原文块 <Icon name="arrow" /></button></template></article>
        <section v-if="state.source" class="source-expanded"><div class="section-caption"><strong>{{ state.source.filename }}</strong><button class="icon-button" aria-label="收起原文块" @click="board.closeSource()"><Icon name="close" /></button></div><small>提取后的完整文本块</small><pre>{{ state.source.text }}</pre></section>
        <section v-if="state.result" class="run-summary"><span class="eyebrow">本轮摘要</span><div><span>处理结果</span><strong>{{ outcome }}</strong></div><div><span>实际检索模式</span><strong>{{ state.result.retrieval?.effective_modes?.join(' / ') || '无检索' }}</strong></div><div><span>工具动作</span><strong>{{ state.result.agent_steps ?? '—' }} 次</strong></div><div><span>Chat 输入 / 输出</span><strong>{{ state.result.tokens_in ?? '—' }} / {{ state.result.tokens_out ?? '—' }}</strong></div><p v-if="state.result.retrieval?.fallback_reasons?.length" class="muted">降级：{{ state.result.retrieval.fallback_reasons.join('、') }}</p><p v-if="state.result.memory_state === 'changed'" class="stale-note">相关记忆或版本已变化；历史正文保留。</p><div v-if="state.result.trace_id" class="trace-block"><span>追踪编号 · 用于日志检索</span><code>{{ state.result.trace_id }}</code><button class="text-button" @click="copyTrace"><Icon :name="copied ? 'check' : 'copy'" />{{ copied ? '已复制编号' : '复制追踪编号' }}</button></div></section>
      </template>
      <template v-else>
        <div class="progress-caption"><span><i class="status-dot" :class="{ online: state.busy || state.streamStatus === 'completed' }"></i>{{ state.busy ? (state.streamStatus === 'reconnecting' ? '正在只读重连' : state.streamStatus === 'reading_result' ? '正在读取已保存答案' : '正在执行') : state.streamStatus === 'completed' ? '执行已完成' : state.streamStatus === 'interrupted' ? '连接已中断' : '等待你的提问' }}</span><small>{{ state.progress.length }} 个事件</small></div>
        <ol v-if="state.progress.length" class="timeline"><li v-for="(event, index) in state.progress" :key="`${event.type}-${event.sequence ?? index}`" :class="{ terminal: event.type === 'terminal' }"><span class="timeline-node"><Icon :name="event.type === 'terminal' ? 'check' : event.type === 'tool_started' ? 'search' : 'activity'" /></span><div><h4>{{ title(event) }}</h4><p v-if="detail(event)">{{ detail(event) }}</p><small v-if="event.sequence">事件 #{{ event.sequence }}</small></div></li></ol>
        <div v-else class="panel-empty"><span class="empty-orbit"><Icon name="activity" /></span><h3>看见执行的进展</h3><p>从问题规划、资料检索到证据校验，关键步骤会实时出现在这里。</p></div>
        <p class="process-footnote">这里只展示公开执行状态，最终答案以服务端保存结果为准。</p>
      </template>
    </div>
    <div class="panel-footer"><Icon name="lock" /><span>资料与会话按当前身份隔离</span></div>
  </aside>
</template>
