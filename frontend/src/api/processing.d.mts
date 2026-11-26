export interface ProcessingTask {
  job_id: string;
  schema_version: number;
  kind: 'preview' | 'build' | 'check';
  source_id: string | null;
  version_id: string | null;
  status: string;
  stage: string;
  last_error: string | null;
  can_retry: boolean;
  created_at: string;
}
type ProcessingRequest = (path: string, method?: string, body?: unknown, headers?: HeadersInit) => Promise<any>;
export function createProcessingClient(request: ProcessingRequest): {
  submit(path: string, body?: unknown): Promise<ProcessingTask>;
  list(kb: string): Promise<ProcessingTask[]>;
  result(kb: string, job: string): Promise<any>;
  retry(kb: string, job: string): Promise<ProcessingTask>;
  clear(): void;
};
