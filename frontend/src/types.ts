export type Mode = 'dense' | 'hybrid' | 'hybrid_rerank' | 'graph_hybrid';
export interface Citation {
  document_id: string; chunk_id: string; filename: string;
  page_number?: number | null; chunk_index: number; snippet?: string; source_status?: 'current' | 'stale';
  knowledge_model?: string | null; knowledge_version?: string | null; section_path?: string[]; chunking_strategy?: 'chars' | 'structure' | null; chunking_version?: string | null;
}
export interface Result {
  answer?: string; thread_id: string; turn_id?: string; trace_id?: string;
  tokens_in?: number | null; tokens_out?: number | null; reason?: string | null;
  outcome?: string | null; agent_steps?: number;
  citations: Citation[]; historical?: boolean; sourcesStale?: boolean; memory_state?: string;
  retrieval?: { requested_mode?: string; effective_modes?: string[]; fallback_reasons?: string[]; graph_context_paths?: number };
  memory?: { status?: string };
}
export interface Message {
  role: 'human' | 'ai'; content: string; turn_id?: string; message_id?: number;
  sequence?: number; local_id?: string; turn_status: string; result?: Result;
}
export interface ProgressEvent {
  type: 'accepted' | 'planning' | 'tool_started' | 'tool_finished' | 'graph_retrieved' | 'evidence_checked' | 'terminal';
  sequence?: number; payload: { stage?: string; tool?: string; status?: string; step?: number; count?: number; outcome?: string };
}
export interface Memory {
  memory_id: string; type: string; key: string; value: string;
  confidence: number; revision: number; expires_at?: string | null;
  source_thread_id?: string; source_excerpt?: string;
}
export interface WorkbenchState {
  jobs: { job_id: string; filename: string; status: string; attempts: number; document_id?: string; last_error?: string; can_retry: boolean }[];
  asyncIngest: boolean; jobsBusy: boolean;
  connected: boolean; connecting: boolean; health: string;
  documents: { document_id: string; filename: string; status: string; chunk_count?: number; created_at?: string }[];
  threads: { thread_id: string; created_at?: string; updated_at?: string }[];
  threadCursor: string | null; messages: Message[]; messageCursor: number | null;
  activeThread: string | null; busy: boolean; documentBusy: boolean; loadingHistory: boolean;
  hasUnfinished: boolean; pending: { key: string; body: string; thread?: string; turn?: string } | null;
  result: Result | null; error: { code: string; message: string; trace_id?: string | null } | null;
  notice: string | null; deletingThreads: string[]; cardBusy: boolean; cardTurn: string | null;
  source: { filename: string; text: string; page_number?: number; chunk_index?: number } | null;
  sourceBusy: boolean; memories: Memory[];
  memorySettings: { global_enabled: boolean; enabled: boolean; effective_enabled: boolean; version: number } | null;
  memoryCursor: string | null; memoryBusy: boolean; progress: ProgressEvent[];
  streamStatus: 'idle' | 'connecting' | 'running' | 'reconnecting' | 'reading_result' | 'completed' | 'interrupted';
}
