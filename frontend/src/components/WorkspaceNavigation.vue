<script setup lang="ts">
import { computed } from 'vue';
import { useRoute } from 'vue-router';
import { workspaceRoutes } from '../router';
import { useKnowledgeContext } from '../useKnowledgeWorkbench';
import Icon from './Icon.vue';

defineProps<{ collapsed: boolean }>();
const emit = defineEmits<{ selected: [] }>();
const route = useRoute();
const kb = useKnowledgeContext();
const items = computed(() => workspaceRoutes.filter(item => (!item.meta.admin || kb.active?.role === 'admin') && (!item.meta.handler || kb.capability.can_handle)));
function destination(path: string, knowledge?: boolean) {
  return { path, query: knowledge && kb.selected ? { kb: kb.selected } : {} };
}
</script>

<template>
  <nav class="workspace-navigation" aria-label="主导航">
    <template v-for="item in items" :key="item.path">
      <div v-if="item.path === '/knowledge/sources' && !collapsed" class="navigation-group">知识管理</div>
      <RouterLink :to="destination(item.path, item.meta.knowledge)" custom v-slot="{ href, navigate }">
        <a :href="href" class="workspace-nav-item" :class="{ active: route.path === item.path, secondary: item.meta.secondary }" :aria-current="route.path === item.path ? 'page' : undefined" :title="collapsed ? item.meta.title : undefined" @click="navigate($event).then(() => emit('selected'))">
          <Icon :name="item.meta.icon || 'file'" /><span>{{ item.meta.title }}</span><i v-if="route.path === item.path" class="navigation-indicator"></i>
        </a>
      </RouterLink>
    </template>
  </nav>
</template>
