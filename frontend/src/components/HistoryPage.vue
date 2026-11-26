<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import Sidebar from './Sidebar.vue';
import ChatPanel from './ChatPanel.vue';
import EvidencePanel from './EvidencePanel.vue';
import Icon from './Icon.vue';
import type { WorkbenchState } from '../types';
import type { Board } from '../useWorkbench';

const props = defineProps<{ state: WorkbenchState; board: Board }>();
const emit = defineEmits<{ connect: [] }>();
const router = useRouter();
const draft = ref('');
const model = ref('');
const version = ref('');
const evidenceOpen = ref(false);
const historyOpen = ref(false);
const scopeInvalid = computed(() => !!model.value.trim() !== !!version.value.trim());
const scope = computed(() => model.value.trim() && version.value.trim() ? { knowledge_model: model.value.trim(), knowledge_version: version.value.trim() } : undefined);
function confirm(message: string, action: () => void) {
  if (window.confirm(message) && props.state.connected) action();
}
function create() {
  if (props.state.pending && !window.confirm('新建对话会清除本页恢复信息，服务端可能仍在处理。继续吗？')) return;
  if (props.board.newThread(true)) draft.value = '';
}
watch(() => props.state.connected, () => { draft.value = ''; model.value = ''; version.value = ''; });
function escape(event: KeyboardEvent) {
  if (event.key === 'Escape') { evidenceOpen.value = false; historyOpen.value = false; }
}
onMounted(() => window.addEventListener('keydown', escape));
onBeforeUnmount(() => window.removeEventListener('keydown', escape));
</script>

<template>
  <section class="history-workspace" :class="{ 'evidence-open': evidenceOpen, 'history-list-open': historyOpen }">
    <button v-if="evidenceOpen || historyOpen" class="history-backdrop" aria-label="关闭历史侧栏" @click="evidenceOpen = false; historyOpen = false"></button>
    <Sidebar class="history-sidebar" :state="state" :board="board" @connect="emit('connect')" @create="create" @upload="router.push('/knowledge/sources')" @selected="historyOpen = false" @confirm="confirm" />
    <div class="history-chat-area"><div class="history-toolbar"><button class="secondary-button history-list-toggle" @click="historyOpen = !historyOpen; evidenceOpen = false"><Icon name="history" />历史会话</button><label>资料型号<input v-model="model" placeholder="可选，与版本成对填写" :disabled="state.busy" maxlength="128" /></label><label>资料版本<input v-model="version" placeholder="精确匹配" :disabled="state.busy" maxlength="64" /></label><button class="icon-button" aria-label="查看证据与执行过程" :aria-expanded="evidenceOpen" @click="evidenceOpen = !evidenceOpen; historyOpen = false"><Icon name="layers" /></button></div>
      <ChatPanel v-model="draft" :state="state" :board="board" :knowledge-scope="scope" :scope-invalid="scopeInvalid" @connect="emit('connect')" @upload="router.push('/knowledge/sources')" @evidence="evidenceOpen = true; historyOpen = false" />
    </div>
    <EvidencePanel :state="state" :board="board" />
  </section>
</template>
