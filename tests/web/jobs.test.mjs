import test from 'node:test';
import assert from 'node:assert/strict';
import { Workbench } from '../../src/retrieval_graph/web/state.mjs';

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
test('enabled background upload queues once and only GET refreshes completion',async()=>{
  const {board,calls,complete}=fixture();
  try {
    await board.connect('synthetic-access-token');
    assert.equal(board.state.asyncIngest,true);
    await board.upload(new File(['Iris port 8101.'],'notes.txt'));
    assert.equal(calls.filter(c=>c.url==='/api/document-jobs' && c.options.method==='POST').length,1);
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

test('upload during an old poll schedules a fresh snapshot instead of losing the new job',async()=>{
  let resolve;let defer=false;let uploaded=false;let gets=0;
  const gate=new Promise(r=>{resolve=r;});
  const board=new Workbench({fetchImpl:async(url,options)=>{
    if(url==='/api/document-jobs' && options.method==='POST'){uploaded=true;return json({job_id:'new',status:'queued'});}
    if(url==='/api/document-jobs'){
      gets++;
      if(defer){defer=false;await gate;return json({enabled:true,jobs:[{job_id:'old',status:'completed'}]});}
      return json({enabled:true,jobs:uploaded?[{job_id:'new',status:'queued'}]:[]});
    }
    if(url.startsWith('/api/documents'))return json({documents:[]});
    if(url.startsWith('/api/conversations'))return json({conversations:[]});
    return json({status:'ok'});
  }});
  try{
    await board.connect('synthetic-access-token');defer=true;
    const polling=board.refreshJobs();
    await board.upload(new File(['text'],'notes.txt'));
    resolve();await polling;
    await new Promise(r=>setImmediate(r));
    assert.equal(board.state.jobs[0].job_id,'new');
    assert.equal(gets,3);
  }finally{board.disconnect();}
});
