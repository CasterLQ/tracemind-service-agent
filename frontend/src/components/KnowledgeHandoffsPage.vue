<script setup lang="ts">
import HandoffPanel from './HandoffPanel.vue';
import { useKnowledgeContext } from '../useKnowledgeWorkbench';
const kb = useKnowledgeContext();
</script>

<template>
  <HandoffPanel :key="kb.selected" :token="kb.token" :kb="kb.selected" :user-id="kb.capability.user_id" :can-handle="kb.capability.can_handle" queue @busy="kb.humanWorking" @control="kb.changedControl" />
</template>
