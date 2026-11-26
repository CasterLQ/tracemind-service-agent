declare module '*state/state.mjs' {
  export class Workbench {
    constructor(options?: { streaming?: boolean; fetchImpl?: typeof fetch; onChange?: (state: import('./types').WorkbenchState) => void; keyFactory?: () => string });
    state: import('./types').WorkbenchState;
    connect(token: string): Promise<boolean>;
    disconnect(message?: string): void;
    clearError(): void;
    newThread(discard?: boolean): boolean;
    selectThread(thread: string): Promise<void>;
    refreshThreads(more?: boolean): Promise<void>;
    moreMessages(): Promise<void>;
    send(message: string, mode?: import('./types').Mode, skipMemory?: boolean, scope?: {knowledge_model?: string; knowledge_version?: string}): Promise<boolean>;
    retry(): Promise<void>;
    reconnect(): Promise<void>;
    stopStream(): void;
    upload(file: File, scope?: {knowledge_model?: string; knowledge_version?: string}): Promise<void>;
    refreshDocuments(): Promise<void>;
    refreshJobs(): Promise<void>;
    retryJob(job: string): Promise<void>;
    deleteDocument(document: string): Promise<void>;
    deleteThread(thread: string): Promise<void>;
    showResult(index: number): Promise<void>;
    openCitation(chunk: string): Promise<void>;
    closeSource(): void;
    refreshMemory(more?: boolean): Promise<void>;
    changeMemory(enabled: boolean): Promise<void>;
    deleteMemory(memory: string): Promise<void>;
  }
}
