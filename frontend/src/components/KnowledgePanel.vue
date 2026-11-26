<script setup lang="ts">
import { computed, toRefs } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useKnowledgeContext } from '../useKnowledgeWorkbench';
const route = useRoute();
const router = useRouter();
const kb = useKnowledgeContext();
const { active, selected, blocked, error, notice, ready, name, description, strategy, chunkSize, overlap, pending, createDetails } = toRefs(kb);
const permitted = computed(() => (!route.meta.handler || kb.capability.can_handle) && (!route.meta.admin || kb.active?.role === 'admin'));
async function createAndOpen() {
  await kb.createLibrary();
  if (kb.selected) await router.push({ path: '/knowledge/sources', query: { kb: kb.selected } });
}
</script>

<template>
  <section class="kb-panel" :class="{ 'source-workspace': route.path === '/knowledge/sources', 'business-workspace': route.path !== '/knowledge/sources' }" aria-label="知识库工作区">
    <p v-if="error" role="alert" class="kb-alert kb-error">{{ error }}</p>
    <p v-if="notice" role="status" class="kb-alert">{{ notice }}</p>
    <div v-if="!ready" class="workspace-empty" role="status">正在加载知识库…</div>
    <slot v-else-if="route.path === '/knowledge/sources'" />
    <template v-else>
      <div v-if="!active" class="workspace-empty"><h2>选择一个知识库</h2><p>从顶部选择知识库，或创建一个知识库接入资料。</p></div>
      <template v-if="!active || route.path === '/knowledge/sources'">
    <details ref="createDetails" class="kb-create"><summary>＋ 创建知识库</summary><form @submit.prevent="createAndOpen" class="kb-form-grid"><label>名称<input v-model="name" required maxlength="120" :disabled="blocked" /></label><label>切分策略<select v-model="strategy" :disabled="blocked"><option value="structure">按章节结构切分</option><option value="chars">固定字符切分</option></select></label><label class="span-all">说明<textarea v-model="description" maxlength="2000" :disabled="blocked"></textarea></label><label>块大小（字符）<input v-model.number="chunkSize" type="number" min="100" max="8000" required :disabled="blocked" /></label><label>重叠字符<input v-model.number="overlap" type="number" min="0" :max="chunkSize-1" required :disabled="blocked" /></label><p class="span-all">创建后配置固定。基础清洗统一换行并移除行尾空白；暂不支持扫描PDF和复杂表格。</p><button class="primary-button" :disabled="blocked || !!pending">创建私有知识库</button></form></details>

      </template>
      <template v-if="active">
        <div class="kb-context"><span>{{ active.name }}</span><span>{{ kb.roleLabel[active.role] }}</span><span>{{ kb.sources.length }} 份资料</span></div>
        <slot v-if="permitted" />
        <div v-else class="workspace-empty" role="alert"><h2>当前角色无法访问此模块</h2><p>请切换有相应权限的知识库，或联系管理员授权。</p></div>
      </template>
    </template>
  </section>
</template>
