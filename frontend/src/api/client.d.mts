export class ApiError extends Error {
  constructor(code: string, message: string, trace?: string | null, retryable?: boolean, status?: number);
  code: string; trace_id: string | null; retryable: boolean; status: number;
}
export interface ApiOptions extends RequestInit {
  token?: string; json?: unknown; fetchImpl?: typeof fetch;
  isCurrent?: () => boolean; onUnauthorized?: () => void; acceptFailure?: boolean;
  responseType?: 'json' | 'blob'; stream?: (response: Response) => Promise<unknown>; timeoutMs?: number;
}
// Untyped legacy dict responses remain explicit at component boundaries.
export function request<T = any>(path: string, options?: ApiOptions): Promise<T>;
