import type { Server } from 'node:http';

export function apiPath(path: string): boolean;
export function apiRole(method: string | undefined, path: string): 'query' | 'knowledge';
export function createWebServer(options?: {
  dist?: string | URL;
  upstream?: string;
  queryUpstream?: string;
  maxBodyBytes?: number;
  proxyTimeoutMs?: number;
  apiOnly?: boolean;
}): Promise<Server>;
export function mergeOpenAPI(documents: Record<string, any>[]): Record<string, any>;
