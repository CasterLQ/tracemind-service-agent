/* Independent web runtime. No Python imports, runtime npm packages or user data. */
import http from 'node:http';
import https from 'node:https';
import { readdir, readFile, realpath } from 'node:fs/promises';
import { resolve, join, extname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { Transform } from 'node:stream';

const mime = {'.html':'text/html; charset=utf-8', '.js':'text/javascript; charset=utf-8',
  '.css':'text/css; charset=utf-8', '.svg':'image/svg+xml', '.png':'image/png', '.ico':'image/x-icon', '.woff2':'font/woff2'};
const security = {'X-Content-Type-Options':'nosniff', 'X-Frame-Options':'DENY', 'Referrer-Policy':'no-referrer',
  'Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"};
const hops = new Set(['connection','keep-alive','proxy-authenticate','proxy-authorization','te','trailer','transfer-encoding','upgrade']);
function endToEnd(headers) {
  const excluded = new Set([...hops, ...(headers.connection || '').toLowerCase().split(',').map(s=>s.trim())]);
  return Object.fromEntries(Object.entries(headers).filter(([key]) => !excluded.has(key.toLowerCase())));
}
export const apiPath = path => path === '/api' || path.startsWith('/api/') ||
  ['/health','/docs','/docs/oauth2-redirect','/openapi.json','/redoc'].includes(path);

// BEGIN GENERATED QUERY ROUTES
const queryRoutes = [
  [
    "DELETE",
    "/api/conversations/{thread_id}"
  ],
  [
    "DELETE",
    "/api/knowledge-bases/{kb}/conversations/{thread}"
  ],
  [
    "DELETE",
    "/api/memories/{memory_id}"
  ],
  [
    "GET",
    "/api/conversations"
  ],
  [
    "GET",
    "/api/conversations/{thread_id}/messages"
  ],
  [
    "GET",
    "/api/conversations/{thread_id}/turns/{turn_id}"
  ],
  [
    "GET",
    "/api/conversations/{thread_id}/turns/{turn_id}/citations/{chunk_id}"
  ],
  [
    "GET",
    "/api/conversations/{thread}/turns/{turn}/events"
  ],
  [
    "GET",
    "/api/knowledge-bases/{kb}/conversations"
  ],
  [
    "GET",
    "/api/knowledge-bases/{kb}/conversations/{thread}/handoff"
  ],
  [
    "GET",
    "/api/knowledge-bases/{kb}/conversations/{thread}/messages"
  ],
  [
    "GET",
    "/api/knowledge-bases/{kb}/conversations/{thread}/turns/{turn}"
  ],
  [
    "GET",
    "/api/knowledge-bases/{kb}/conversations/{thread}/turns/{turn}/citations/{chunk}"
  ],
  [
    "GET",
    "/api/knowledge-bases/{kb}/handoffs"
  ],
  [
    "GET",
    "/api/knowledge-bases/{kb}/handoffs/{case}"
  ],
  [
    "GET",
    "/api/knowledge-bases/{kb}/service-access"
  ],
  [
    "GET",
    "/api/memories"
  ],
  [
    "GET",
    "/api/memories/settings"
  ],
  [
    "GET",
    "/api/support/runs"
  ],
  [
    "GET",
    "/api/support/runs/{run_id}"
  ],
  [
    "GET",
    "/api/support/tickets/{ticket_id}"
  ],
  [
    "POST",
    "/api/chat"
  ],
  [
    "POST",
    "/api/chat/stream"
  ],
  [
    "POST",
    "/api/knowledge-bases/{kb}/chat"
  ],
  [
    "POST",
    "/api/knowledge-bases/{kb}/conversations"
  ],
  [
    "POST",
    "/api/knowledge-bases/{kb}/conversations/{thread}/handoff"
  ],
  [
    "POST",
    "/api/knowledge-bases/{kb}/feedback"
  ],
  [
    "POST",
    "/api/knowledge-bases/{kb}/handoffs/{case}/actions"
  ],
  [
    "POST",
    "/api/knowledge-bases/{kb}/versions/{version}/graph/evidence"
  ],
  [
    "POST",
    "/api/knowledge-bases/{kb}/versions/{version}/graph/query"
  ],
  [
    "POST",
    "/api/support/actions/{action_id}/cancel"
  ],
  [
    "POST",
    "/api/support/actions/{action_id}/confirm"
  ],
  [
    "POST",
    "/api/support/runs"
  ],
  [
    "POST",
    "/api/support/runs/{run_id}/reply"
  ],
  [
    "PUT",
    "/api/memories/settings"
  ]
];
// END GENERATED QUERY ROUTES
const queryMatchers = queryRoutes.map(([method, path]) => [method, new RegExp('^' + path.replace(/\{[^}]+\}/g, '[^/]+') + '$')]);
export const apiRole = (method, path) => queryMatchers.some(([verb, pattern]) => method === verb && pattern.test(path)) ? 'query' : 'knowledge';

function parseOrigin(value) {
  const target = new URL(value);
  if (!['http:','https:'].includes(target.protocol) || target.username || target.password ||
      target.pathname !== '/' || target.search || target.hash) throw new Error('Web API upstream must be an HTTP(S) origin');
  return target;
}

export function mergeOpenAPI(documents) {
  const merged = {...documents[0], paths: {}, components: {}};
  for (const document of documents) {
    for (const [path, operations] of Object.entries(document.paths || {})) {
      merged.paths[path] ||= {};
      for (const [method, operation] of Object.entries(operations)) {
        const previous = merged.paths[path][method];
        if (previous && JSON.stringify(previous) !== JSON.stringify(operation)) throw new Error('Conflicting OpenAPI route');
        merged.paths[path][method] = operation;
      }
    }
    for (const [category, definitions] of Object.entries(document.components || {})) {
      merged.components[category] ||= {};
      for (const [name, definition] of Object.entries(definitions)) {
        const previous = merged.components[category][name];
        if (previous && JSON.stringify(previous) !== JSON.stringify(definition)) throw new Error('Conflicting OpenAPI component');
        merged.components[category][name] = definition;
      }
    }
  }
  return merged;
}

export async function createWebServer({dist = new URL('./dist/', import.meta.url), upstream = 'http://127.0.0.1:8001', queryUpstream = upstream,
  maxBodyBytes = 11 * 1024 * 1024, proxyTimeoutMs = 200000, apiOnly = false} = {}) {
  const targets = {knowledge: parseOrigin(upstream), query: parseOrigin(queryUpstream)};
  if (!Number.isSafeInteger(maxBodyBytes) || maxBodyBytes < 1 || !Number.isSafeInteger(proxyTimeoutMs) || proxyTimeoutMs < 1) throw new Error('Invalid proxy limit');
  const assets = new Map();
  async function scan(directory, prefix = '') {
    for (const entry of await readdir(directory, {withFileTypes:true})) {
      if (entry.name.startsWith('.') || entry.isSymbolicLink()) continue;
      const name = prefix + entry.name, path = join(directory, entry.name);
      if (entry.isDirectory()) await scan(path, name + '/');
      else if (entry.isFile() && mime[extname(name)] && (name === 'index.html' || name === 'mark.svg' || name.startsWith('assets/'))) {
        assets.set('/' + name, {body:await readFile(path), type:mime[extname(name)]});
      }
    }
  }
  if (!apiOnly) {
    await scan(await realpath(dist));
    if (!assets.has('/index.html')) throw new Error('Build frontend/dist before starting web');
  }
  const server = http.createServer(async (req, res) => {
    const fail = (status, code) => {
      if (res.destroyed) return;
      if (res.headersSent) {res.destroy();return;}
      res.writeHead(status, {'Content-Type':'application/json', 'Cache-Control':'no-store', 'X-Content-Type-Options':'nosniff'});
      res.end(JSON.stringify({error:{code,message:code,trace_id:null}}));
    };
    let pathname;
    try {
      // Inspect the raw path before URL normalization can erase traversal segments.
      pathname = decodeURIComponent((req.url || '/').split('?')[0]);
      if (!pathname.startsWith('/') || pathname.startsWith('//') || /[\\\x00-\x1f]/.test(pathname) ||
          pathname.split('/').some(s=>s.startsWith('.'))) throw new Error('Invalid path');
    } catch {fail(404,'NOT_FOUND');return;}
    if (pathname === '/openapi.json' && req.method === 'GET' && targets.query.origin !== targets.knowledge.origin) {
      try {
        const documents = await Promise.all(Object.values(targets).map(async target => {
          const response = await fetch(new URL('/openapi.json', target), {signal:AbortSignal.timeout(Math.min(proxyTimeoutMs, 10000)), redirect:'error'});
          if (!response.ok) throw new Error('OpenAPI upstream unavailable');
          const body = await response.text();
          if (Buffer.byteLength(body) > 2 * 1024 * 1024) throw new Error('OpenAPI too large');
          return JSON.parse(body);
        }));
        if (!res.destroyed) {
          res.writeHead(200, {'Content-Type':'application/json','Cache-Control':'no-store','X-Content-Type-Options':'nosniff'});
          res.end(JSON.stringify(mergeOpenAPI(documents)));
        }
      } catch {fail(502,'OPENAPI_UNAVAILABLE');}
      return;
    }
    if (apiPath(pathname)) {
      const target = targets[apiRole(req.method, pathname)];
      if (Number(req.headers['content-length'] || 0) > maxBodyBytes) {fail(413,'UPLOAD_TOO_LARGE');req.resume();return;}
      const headers = endToEnd(req.headers);
      // Only the outer trusted gateway may supply forwarded client identity.
      for (const key of Object.keys(headers)) if (key.startsWith('x-forwarded-') || key === 'forwarded') delete headers[key];
      headers.host = target.host;
      const proxy = (target.protocol === 'https:' ? https : http).request(target, {
        method:req.method, path:req.url, headers, timeout:proxyTimeoutMs,
      });
      let bytes = 0;
      const limit = new Transform({transform(chunk, encoding, callback) {
        bytes += chunk.length;
        if (bytes > maxBodyBytes) {fail(413,'UPLOAD_TOO_LARGE');callback(new Error('Request too large'));}
        else callback(null, chunk);
      }});
      limit.on('error',()=>{req.unpipe(limit);proxy.destroy();req.resume();});
      proxy.on('timeout',()=>{fail(504,'UPSTREAM_TIMEOUT');proxy.destroy();});
      proxy.on('error',()=>fail(502,'UPSTREAM_UNAVAILABLE'));
      req.on('aborted',()=>proxy.destroy());
      res.on('close',()=>{if (!res.writableFinished) proxy.destroy();});
      proxy.on('response', response => {
        if (res.writableEnded || res.destroyed) {response.destroy();return;}
        res.writeHead(response.statusCode, {...endToEnd(response.headers), 'cache-control':'no-store', 'x-accel-buffering':'no'});
        res.flushHeaders();
        response.on('error',()=>res.destroy());
        response.pipe(res);
      });
      req.pipe(limit).pipe(proxy);
      return;
    }
    if (!['GET','HEAD'].includes(req.method)) {fail(405,'METHOD_NOT_ALLOWED');return;}
    let asset = assets.get(pathname === '/' ? '/index.html' : pathname);
    if (!asset && !pathname.startsWith('/assets') && !extname(pathname) && pathname !== '/legacy' &&
        (req.headers.accept || '').includes('text/html')) asset = assets.get('/index.html');
    if (!asset) {fail(404,'NOT_FOUND');return;}
    const immutable = pathname.startsWith('/assets/') && /-[A-Za-z0-9_-]{8,}\./.test(pathname);
    res.writeHead(200, {...security, 'Content-Type':asset.type, 'Content-Length':asset.body.length,
      'Cache-Control':immutable ? 'public, max-age=31536000, immutable' : 'no-store'});
    res.end(req.method === 'HEAD' ? undefined : asset.body);
  });
  server.requestTimeout = proxyTimeoutMs;
  server.headersTimeout = Math.min(60000, proxyTimeoutMs);
  return server;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const server = await createWebServer({dist:process.env.WEB_DIST || new URL('./dist/',import.meta.url),
    upstream:process.env.WEB_API_UPSTREAM || 'http://127.0.0.1:8001',
    queryUpstream:process.env.WEB_QUERY_UPSTREAM || process.env.WEB_API_UPSTREAM || 'http://127.0.0.1:8000',
    maxBodyBytes:Number(process.env.WEB_MAX_BODY_BYTES || 11*1024*1024),
    proxyTimeoutMs:Number(process.env.WEB_PROXY_TIMEOUT_MS || 200000)});
  server.listen(Number(process.env.WEB_PORT || 5173), process.env.WEB_HOST || '127.0.0.1',()=>{
    console.log(`TraceMind web listening on port ${server.address().port}`);
  });
  for (const signal of ['SIGINT','SIGTERM']) process.on(signal,()=>{
    server.close(()=>process.exit(0)); setTimeout(()=>process.exit(0),5000).unref();
  });
}
