import test from 'node:test';
import assert from 'node:assert/strict';
import { Workbench } from '../../frontend/src/state/state.mjs';

const json = value => new Response(JSON.stringify(value),{headers:{'Content-Type':'application/json'}});
function fixture() {
  const calls=[]; let status='queued';
  const board=new Workbench({fetchImpl:async(url,options)=>{
    calls.push({url,options});
    if (url==='/api/document-jobs' && options.method==='POST') return json({job_id:'a'.repeat(32),status:'queued'});
    if (url.startsWith('/api/document-jobs')) return json({enabled:true,jobs:[{job_id:'a'.repeat(32),filename:'notes.txt',status,can_retry:false}]});
    if (url.startsWith('/api/documents')) return json({documents:[]});
    if (url.startsWith('/api/conversations')) return json({conversations:[],next_cursor:null});
    return json({status:'ok'});
  }});
  return {board,calls,complete:()=>{status='completed';}};
}
test('retired personal upload and retry never POST while historical polling works',async()=>{
  const {board,calls,complete}=fixture();
  try {
    await board.connect('synthetic-access-token');
    assert.equal(board.state.asyncIngest,true);
    await board.upload(new File(['Iris port 8101.'],'notes.txt'));
    await board.retryJob('a'.repeat(32));
    assert.equal(calls.filter(c=>c.options.method==='POST').length,0);
    assert.match(board.state.notice,/知识库/);
    assert.equal(calls.filter(c=>c.url==='/api/documents' && c.options.method==='POST').length,0);
    complete();await board.refreshJobs();
    assert.equal(board.state.jobs[0].status,'completed');
    assert.equal(board.state.documentBusy,false);
  } finally {board.disconnect();}
});
test('disconnect clears jobs and capability together',async()=>{
  const {board}=fixture();
  await board.connect('synthetic-access-token');
  board.disconnect();
  assert.deepEqual(board.state.jobs,[]);
  assert.equal(board.state.asyncIngest,false);
});
