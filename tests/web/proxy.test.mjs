import {test} from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import {mkdtemp,writeFile,mkdir,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {once} from 'node:events';
import {createWebServer} from '../../frontend/server.mjs';

async function fixture(t,handler,options={}) {
  const directory=await mkdtemp(join(tmpdir(),'tracemind-web-'));
  await mkdir(join(directory,'assets'));await writeFile(join(directory,'index.html'),'<html>workbench</html>');
  await writeFile(join(directory,'assets','index-Abcd1234.js'),'export {};');await writeFile(join(directory,'.env'),'private');
  const api=http.createServer(handler);api.listen(0,'127.0.0.1');await once(api,'listening');
  const web=await createWebServer({dist:directory,upstream:`http://127.0.0.1:${api.address().port}`,...options});
  web.listen(0,'127.0.0.1');await once(web,'listening');
  t.after(async()=>{web.closeAllConnections();api.closeAllConnections();await Promise.all([new Promise(r=>web.close(r)),new Promise(r=>api.close(r))]);await rm(directory,{recursive:true,force:true});});
  return `http://127.0.0.1:${web.address().port}`;
}
test('static security/cache and SPA fallback keep unknown API/assets private',async t=>{
  const base=await fixture(t,(_,res)=>{res.writeHead(404);res.end('api missing');});
  const page=await fetch(base+'/workspace',{headers:{Accept:'text/html'}});assert.equal(page.status,200);assert.equal(page.headers.get('cache-control'),'no-store');assert.match(page.headers.get('content-security-policy'),/frame-ancestors 'none'/);
  const js=await fetch(base+'/assets/index-Abcd1234.js');assert.match(js.headers.get('cache-control'),/immutable/);
  for(const path of ['/assets/missing.js','/.env','/assets/%2e%2e%2f.env','/legacy','/settings.py']) assert.equal((await fetch(base+path,{headers:{Accept:'text/html'}})).status,404);
  const missing=await fetch(base+'/api/missing',{headers:{Accept:'text/html'}});assert.equal(missing.status,404);assert.equal(await missing.text(),'api missing');assert.equal(missing.headers.get('cache-control'),'no-store');
});
test('proxy preserves multipart bytes, status, auth, idempotency and event cursor',async t=>{
  let captured;
  const base=await fixture(t,async(req,res)=>{const chunks=[];for await(const c of req)chunks.push(c);captured={headers:req.headers,body:Buffer.concat(chunks).toString()};res.writeHead(204);res.end();});
  const form=new FormData();form.set('file',new Blob(['manual-text']),'manual.txt');
  const result=await fetch(base+'/api/upload',{method:'POST',headers:{Authorization:'Bearer fixture','Idempotency-Key':'same','Last-Event-ID':'7'},body:form});
  assert.equal(result.status,204);assert.equal(await result.text(),'');assert.match(captured.body,/manual-text/);assert.match(captured.headers['content-type'],/boundary=/);
  assert.equal(captured.headers.authorization,'Bearer fixture');assert.equal(captured.headers['idempotency-key'],'same');assert.equal(captured.headers['last-event-id'],'7');
});
test('SSE first frame arrives while upstream remains open and disconnect aborts it',async t=>{
  let finish,closed;const closure=new Promise(r=>closed=r);
  const base=await fixture(t,(req,res)=>{res.writeHead(200,{'Content-Type':'text/event-stream'});res.write('id: 1\ndata: first\n\n');finish=()=>res.end('id: 2\ndata: last\n\n');res.on('close',closed);});
  const abort=new AbortController();const response=await fetch(base+'/api/events',{signal:abort.signal});
  const reader=response.body.getReader();assert.match(new TextDecoder().decode((await reader.read()).value),/first/);
  assert.equal(typeof finish,'function');abort.abort();await Promise.race([closure,new Promise((_,reject)=>{const timer=setTimeout(()=>reject(new Error('upstream not aborted')),1500);timer.unref();})]);
});
test('proxy enforces declared and streamed upload sizes and timeout',async t=>{
  let calls=0;const base=await fixture(t,req=>{calls++;req.resume();},{maxBodyBytes:10,proxyTimeoutMs:80});
  assert.equal((await fetch(base+'/api/upload',{method:'POST',body:'01234567890'})).status,413);assert.equal(calls,0);
  const streamed=await new Promise((resolve,reject)=>{const req=http.request(base+'/api/upload',{method:'POST'},res=>{res.resume();resolve(res.statusCode);});req.on('error',reject);req.write('012345');req.end('67890');});assert.equal(streamed,413);
  assert.equal((await fetch(base+'/api/hang')).status,504);
});
