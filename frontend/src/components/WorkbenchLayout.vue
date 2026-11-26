<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useKnowledgeContext } from '../useKnowledgeWorkbench';
import WorkspaceNavigation from './WorkspaceNavigation.vue';
import Icon from './Icon.vue';

const props = defineProps<{ connected: boolean; health: string; connecting: boolean }>();
const emit = defineEmits<{ connect: []; disconnect: [] }>();
const kb = useKnowledgeContext();
const route = useRoute();
const router = useRouter();
const collapsed = ref(false);
const drawer = ref(false);
const knowledgePage = computed(() => !!route.meta.knowledge);
const title = computed(() => route.meta.title || '智能问答');
const descriptions: Record<string, string> = {
  '/chat': '基于知识库资料提问，查看回答依据并核验原文。',
  '/knowledge/sources': '管理原件、检查切分并跟踪索引构建。',
  '/knowledge/versions': '管理知识版本、质量检查和发布记录。',
  '/service/handoffs': '查看待处理事项，认领并跟进人工服务。',
  '/support': '查询设备和故障资料，确认后创建工单。',
  '/settings/members': '管理当前知识库的成员角色和人工处理权限。',
  '/history': '查看历史个人资料、会话、引用和执行过程。',
};
async function selectLibrary(event: Event) {
  const select = event.target as HTMLSelectElement;
  try {
    await router.push({ path: route.path, query: select.value ? { kb: select.value } : {} });
  } finally {
    select.value = kb.selected;
  }
}
async function refreshLibraries() {
  await kb.run(async () => {
    await kb.refreshLibraries();
    if (kb.selected) {
      await kb.refreshCapability();
      await kb.refreshMembers();
    }
  });
  const requested = typeof route.query.kb === 'string' ? route.query.kb : '';
  if (!kb.selected && requested) await kb.selectLibrary(requested);
}
function escape(event: KeyboardEvent) {
  if (event.key === 'Escape') drawer.value = false;
}
onMounted(() => window.addEventListener('keydown', escape));
onBeforeUnmount(() => window.removeEventListener('keydown', escape));
</script>

<template>
  <div class="workspace-app" :class="{ 'navigation-collapsed': collapsed, 'navigation-open': drawer }">
    <button v-if="drawer" class="navigation-backdrop" aria-label="关闭导航" @click="drawer = false"></button>
    <aside class="workspace-sidebar">
      <RouterLink :to="{ path: '/chat', query: kb.selected ? { kb: kb.selected } : {} }" class="workspace-brand" aria-label="知迹服务工作台"><span class="workspace-logo"><Icon name="layers" /></span><span class="workspace-brand-text"><strong>知迹</strong><small>服务工作台</small></span></RouterLink>
      <WorkspaceNavigation :collapsed="collapsed" @selected="drawer = false" />
      <div class="workspace-sidebar-bottom"><span class="connection-dot" :class="{ online: connected }"></span><span class="sidebar-connection">{{ connected ? '工作区已连接' : '工作区未连接' }}</span><button class="icon-button desktop-collapse" :aria-label="collapsed ? '展开导航' : '折叠导航'" :aria-expanded="!collapsed" @click="collapsed = !collapsed"><Icon name="panel" /></button></div>
    </aside>
    <div class="workspace-shell">
      <header class="workspace-topbar">
        <div class="topbar-location"><button class="icon-button workspace-mobile-menu" aria-label="打开导航" :aria-expanded="drawer" @click="drawer = !drawer"><Icon name="menu" /></button><span>工作空间</span><Icon name="chevron" /><strong>{{ title }}</strong></div>
        <div class="topbar-actions">
          <div v-if="connected && knowledgePage" class="topbar-library"><Icon name="folder" /><select aria-label="当前知识库" :value="kb.selected" :disabled="kb.blocked || !kb.ready" @change="selectLibrary"><option value="">选择知识库</option><option v-for="library in kb.libraries" :key="library.knowledge_base_id" :value="library.knowledge_base_id">{{ library.name }}</option></select><button class="icon-button" aria-label="刷新知识库列表" :disabled="kb.blocked || !kb.ready" @click="refreshLibraries"><Icon name="refresh" /></button></div>
          <span v-else-if="connected && route.path === '/support'" class="topbar-context">知识库在工单表单中选择</span>
          <span v-else-if="connected && route.path === '/history'" class="topbar-context">个人历史资料</span>
          <span class="topbar-health"><i class="connection-dot" :class="{ online: connected && health === 'ok' }"></i>{{ connected ? health === 'ok' ? '服务就绪' : '服务待检查' : '未连接' }}</span>
          <button class="account-button" :aria-label="connected ? '连接设置' : '连接工作区'" :disabled="connecting" @click="emit('connect')"><span class="account-avatar"><Icon name="user" /></span><span>{{ connected ? '连接设置' : '连接工作区' }}</span></button>
          <button v-if="connected" class="icon-button logout-button" aria-label="退出登录" @click="emit('disconnect')"><Icon name="logout" /></button>
        </div>
      </header>
      <main class="workspace-content" :class="{ 'history-content': route.path === '/history' }">
        <div class="workspace-page-heading"><div><div v-if="route.meta.group" class="page-breadcrumb">{{ route.meta.group }}<Icon name="chevron" />{{ title }}</div><h1>{{ title }}</h1><p v-if="descriptions[route.path]">{{ descriptions[route.path] }}</p></div><span v-if="knowledgePage && kb.active" class="workspace-role">{{ kb.roleLabel[kb.active.role] }}</span></div>
        <slot />
      </main>
    </div>
  </div>
</template>
