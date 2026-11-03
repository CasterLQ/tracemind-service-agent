import { markRaw, onBeforeUnmount, shallowRef } from 'vue';
import { Workbench } from '../../src/retrieval_graph/web/state.mjs';
import type { WorkbenchState } from './types';

const snapshot = (state: WorkbenchState): WorkbenchState => ({
  ...state, messages: [...state.messages], documents: [...state.documents],
  threads: [...state.threads], memories: [...state.memories], progress: [...state.progress],
  deletingThreads: [...state.deletingThreads],
  jobs: [...state.jobs],
});
export function useWorkbench() {
  const board = markRaw(new Workbench({ streaming: true, onChange: value => { state.value = snapshot(value); } }));
  const state = shallowRef(snapshot(board.state));
  onBeforeUnmount(() => board.disconnect());
  return { board, state };
}
export type Board = ReturnType<typeof useWorkbench>['board'];
