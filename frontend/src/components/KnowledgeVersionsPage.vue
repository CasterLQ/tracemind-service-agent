<script setup lang="ts">
import VersionPanel from './VersionPanel.vue';
import { useKnowledgeContext } from '../useKnowledgeWorkbench';
const kb = useKnowledgeContext();
</script>

<template>
  <VersionPanel :key="kb.selected" :token="kb.token" :kb="kb.selected" :sources="kb.sources" :can-write="kb.canWrite" :admin="kb.active?.role === 'admin'" @busy="kb.humanWorking" @admitted="kb.run(kb.refreshSources)" />
</template>
