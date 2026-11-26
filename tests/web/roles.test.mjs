import test from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import {mkdtemp, writeFile, rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createWebServer} from '../../frontend/server.mjs';
import {mergeOpenAPI} from '../../frontend/server.mjs';

test('merged OpenAPI retains both roles and rejects conflicting definitions', () => {
  const merged = mergeOpenAPI([
    {openapi:'3.1.0', info:{title:'query',version:'1'}, paths:{'/api/chat':{post:{}}}, components:{schemas:{Input:{type:'object'}}}},
    {openapi:'3.1.0', info:{title:'management',version:'1'}, paths:{'/api/v2/jobs':{get:{}}}, components:{schemas:{Input:{type:'object'}}}},
  ]);
  assert.ok(merged.paths['/api/chat'] && merged.paths['/api/v2/jobs']);
  assert.throws(() => mergeOpenAPI([
    {paths:{},components:{schemas:{Input:{type:'string'}}}},
    {paths:{},components:{schemas:{Input:{type:'number'}}}},
  ]), /Conflicting/);
});

test('split gateway routes full paths and methods to their owning API', async t => {
  const folder = await mkdtemp(join(tmpdir(), 'tracemind-roles-'));
  await writeFile(join(folder, 'index.html'), '<main>Test web</main>');
  const query = http.createServer((req, res) => res.end('query'));
  const management = http.createServer((req, res) => res.end('knowledge'));
  await new Promise(resolve => query.listen(0, '127.0.0.1', resolve));
  await new Promise(resolve => management.listen(0, '127.0.0.1', resolve));
  const web = await createWebServer({dist: folder, upstream: `http://127.0.0.1:${management.address().port}`, queryUpstream: `http://127.0.0.1:${query.address().port}`});
  await new Promise(resolve => web.listen(0, '127.0.0.1', resolve));
  t.after(async () => {
    await Promise.all([web, query, management].map(server => new Promise(resolve => server.close(resolve))));
    await rm(folder, {recursive:true, force:true});
  });
  const origin = `http://127.0.0.1:${web.address().port}`;
  for (const [method, path, owner] of [
    ['POST', '/api/chat', 'query'],
    ['POST', '/api/knowledge-bases/k/feedback', 'query'],
    ['GET', '/api/knowledge-bases/k/feedback', 'knowledge'],
    ['GET', '/api/knowledge-bases/k/handoffs/h', 'query'],
    ['POST', '/api/knowledge-bases/k/handoffs/h/admit', 'knowledge'],
    ['PUT', '/api/knowledge-bases/k/members/u/service-access', 'knowledge'],
    ['POST', '/api/v2/knowledge-bases/k/versions/v/check-jobs', 'knowledge'],
  ]) {
    const body = await new Promise((resolve, reject) => {
      const request = http.request(origin + path, {method}, response => {
        let body = '';
        response.setEncoding('utf8');
        response.on('data', chunk => { body += chunk; });
        response.on('end', () => resolve(body));
      });
      request.on('error', reject);
      request.end();
    });
    assert.equal(body, owner, path);
  }
});
