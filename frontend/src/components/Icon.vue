<script setup lang="ts">
defineProps<{ name: string }>();
const paths: Record<string, string> = {
  plus: 'M12 5v14M5 12h14', arrow: 'M5 12h14m-6-6 6 6-6 6',
  search: 'm16 16 5 5M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14Z',
  message: 'M4 4h16v12H9l-5 4V4Z', folder: 'M3 6h7l2 2h9v12H3V6Z',
  brain: 'M9 4a3 3 0 0 0-5 3 4 4 0 0 0-1 7 4 4 0 0 0 6 5m6-15a3 3 0 0 1 5 3 4 4 0 0 1 1 7 4 4 0 0 1-6 5M12 3v18M5 10l4 2m10-2-4 2M6 16l3-1m9 1-3-1',
  file: 'M6 3h8l4 4v14H6V3Zm8 0v5h4M9 12h6m-6 4h6',
  upload: 'M12 16V3m-4 4 4-4 4 4M4 15v6h16v-6', close: 'm6 6 12 12M6 18 18 6',
  check: 'm5 12 4 4L19 6', copy: 'M8 8h12v12H8V8ZM4 16V4h12',
  layers: 'm12 3 10 5-10 5L2 8l10-5ZM2 12l10 5 10-5M2 16l10 5 10-5',
  activity: 'M3 12h4l3-8 4 16 3-8h4', trash: 'M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7',
  link: 'm10 13 4-4M8 15l-2 2a3 3 0 0 1-4-4l5-5a3 3 0 0 1 4 0m2 5a3 3 0 0 0 4 0l5-5a3 3 0 0 0-4-4l-2 2',
  menu: 'M4 6h16M4 12h16M4 18h16', refresh: 'M20 10a8 8 0 0 0-14-5L3 8m0-5v5h5m-4 6a8 8 0 0 0 14 5l3-3m0 5v-5h-5',
  spark: 'm12 2 3 7 7 3-7 3-3 7-3-7-7-3 7-3 3-7Z', stop: 'M6 6h12v12H6V6Z',
  chevron: 'm9 5 7 7-7 7', lock: 'M5 10h14v11H5V10Zm3 0V6a4 4 0 0 1 8 0v4',
};
</script>
<template><svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path :d="paths[name] || paths.file" /></svg></template>
