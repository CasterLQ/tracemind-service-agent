import {test} from 'node:test';
import assert from 'node:assert/strict';
import {request, ApiError} from '../../frontend/src/api/client.mjs';

test('JSON, bearer, idempotency and null fields preserve the request contract',async()=>{
  const result=await request('/api/chat',{token:'fixture',method:'POST',json:{message:'x',thread_id:null},headers:{'Idempotency-Key':'same'},fetchImpl:async(path,init)=>{
    assert.equal(path,'/api/chat');assert.equal(init.headers.get('Authorization'),'Bearer fixture');
    assert.equal(init.headers.get('Idempotency-Key'),'same');assert.equal(init.headers.get('Content-Type'),'application/json');
    assert.equal(init.cache,'no-store');assert.equal(JSON.parse(init.body).thread_id,null);
    return Response.json({answer:'ok',citations:[]});
  }});assert.equal(result.answer,'ok');
});
test('multipart lets the browser choose its boundary; delete 204 has no JSON body',async()=>{
  const form=new FormData();form.set('file',new Blob(['manual']),'manual.txt');
  assert.equal(await request('/api/knowledge-bases/k/sources',{method:'POST',body:form,headers:{'Content-Type':'wrong'},fetchImpl:async(_,init)=>{
    assert.equal(init.body,form);assert.equal(init.headers.has('Content-Type'),false);return new Response(null,{status:204});
  }}),null);
});
test('structured errors keep status/code/trace and never retry writes',async()=>{
  let calls=0;
  await assert.rejects(request('/api/chat',{method:'POST',fetchImpl:async()=>{calls++;return Response.json({error:{code:'TURN_INTERRUPTED',message:'stopped',trace_id:'trace'}},{status:503});}}),e=>e instanceof ApiError&&e.status===503&&e.code==='TURN_INTERRUPTED'&&e.trace_id==='trace'&&!e.retryable);
  assert.equal(calls,1);
});
test('late body completion cannot populate another identity',async()=>{
  let active=true;
  await assert.rejects(request('/api/documents',{isCurrent:()=>active,fetchImpl:async()=>({ok:true,status:200,json:async()=>{active=false;return {private:'old'};}})}),{code:'STALE_VIEW'});
});
test('non-JSON unauthorized response clears identity before parsing',async()=>{
  let cleared=false;
  await assert.rejects(request('/api/documents',{onUnauthorized:()=>{cleared=true;},fetchImpl:async()=>new Response('bad',{status:401})}),e=>e.status===401);
  assert.equal(cleared,true);
});
test('abort and SSE observation use the common transport without replaying a POST',async()=>{
  const abort=new AbortController();let calls=0;
  await assert.rejects(request('/api/chat',{signal:abort.signal,fetchImpl:async(_,init)=>{abort.abort();init.signal.throwIfAborted();}}),{name:'AbortError'});
  assert.equal(await request('/api/conversations/t/turns/u/events?after=1',{headers:{'Last-Event-ID':'1'},stream:async r=>r.text(),fetchImpl:async(_,init)=>{calls++;assert.equal(init.headers.get('Last-Event-ID'),'1');return new Response('id: 2\ndata: {}\n\n');}}),'id: 2\ndata: {}\n\n');
  assert.equal(calls,1);
});
