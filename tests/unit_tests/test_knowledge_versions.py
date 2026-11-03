"""Check isolated builds, release gates and retained conversation bindings."""

import pytest

pytestmark = pytest.mark.anyio

async def build_version(client,path):
    preview=(await client.post(path+'/preview')).json()
    return await client.post(path+'/build',json={'preview_hash':preview['preview_hash']})


async def test_version_release_and_old_session_binding(client, runtime):
    runtime.settings.async_ingest_enabled = True
    kb = (await client.post('/api/knowledge-bases', json={'name':'版本测试'})).json()['knowledge_base_id']
    base = '/api/knowledge-bases/' + kb
    old = (await client.post(base+'/conversations')).json()['thread_id']
    sid = (await client.post(base+'/sources', files={'file':('v1.md',b'# Iris\nMaintenance interval is 30 days.')})).json()['source_id']
    created = await client.post(base+'/versions', json={'name':'v1','source_ids':[sid], 'samples':[{'question':'maintenance interval','source_id':sid}]})
    assert created.status_code == 201, created.text
    version = created.json()['version_id']
    path = base+'/versions/'+version
    assert (await client.post(path+'/publish', json={'expected_current':None})).status_code == 409
    building = (await build_version(client,path)).json()
    for item in building['sources']:
        await runtime.ingest_jobs.execute(item['job_id'])
    checked = await client.post(path+'/check')
    assert checked.status_code == 200 and checked.json()['check']['passed'], checked.text
    assert (await client.post(path+'/publish', json={'expected_current':None})).status_code == 409
    assert (await client.post(path+'/review', json={'note':'已检查样本与原文适用范围。'})).status_code == 200
    assert (await client.post(path+'/publish', json={'expected_current':None})).status_code == 200
    from uuid import uuid4
    implicit_key=uuid4().hex
    implicit=await client.post(base+'/chat',json={'message':'maintenance interval'},headers={'Idempotency-Key':implicit_key})
    assert implicit.status_code == 200
    new = (await client.post(base+'/conversations')).json()['thread_id']
    response = await client.post(base+'/chat',json={'message':'maintenance interval','thread_id':new})
    assert response.status_code == 200 and response.json()['citations'], response.text
    previous = await client.post(base+'/chat',json={'message':'maintenance interval','thread_id':old})
    assert previous.status_code == 200 and not previous.json()['citations']
    assert (await client.delete(base+'/sources/'+sid)).status_code == 409
    feedback = await client.post(base+'/feedback',json={'thread_id':new,'turn_id':response.json()['turn_id'],'rating':'incorrect','comment':'请核对维护条件。'})
    assert feedback.status_code == 201, feedback.text
    assert len((await client.get(base+'/feedback')).json()['feedback']) == 1
    second=(await client.post(base+'/versions',json={'name':'v2','source_ids':[sid],'samples':[{'question':'maintenance','source_id':sid}]})).json()['version_id']
    nextpath=base+'/versions/'+second
    jobs=(await build_version(client,nextpath)).json()['sources']
    for item in jobs:
        await runtime.ingest_jobs.execute(item['job_id'])
    await client.post(nextpath+'/check')
    await client.post(nextpath+'/review',json={'note':'已检查新版来源。'})
    assert (await client.post(nextpath+'/publish',json={'expected_current':None})).status_code == 409
    assert (await client.post(nextpath+'/publish',json={'expected_current':version})).status_code == 200
    from retrieval_graph.conversation_service import ConversationService
    from retrieval_graph.knowledge_identity import index_scope, session_owner
    from retrieval_graph.schemas.models import ChatRequest
    token=index_scope.set((kb,second))
    try:
        replay=await ConversationService(runtime).chat(session_owner(kb,'alice'),ChatRequest(message='maintenance interval',memory_enabled=False),implicit_key,uuid4().hex)
        assert replay.citations[0].chunk_id == implicit.json()['citations'][0]['chunk_id']
    finally:
        index_scope.reset(token)
    cid=response.json()['citations'][0]['chunk_id']
    assert (await client.get(base+f"/conversations/{new}/turns/{response.json()['turn_id']}/citations/{cid}")).status_code == 200
    assert (await client.post(path+'/publish',json={'expected_current':second})).status_code == 200
    assert len((await client.get(base+'/versions')).json()['releases']) == 3


async def test_failed_check_and_reviewed_human_solution(client, runtime):
    from uuid import uuid4

    kb=(await client.post('/api/knowledge-bases',json={'name':'知识审核'})).json()['knowledge_base_id']
    base='/api/knowledge-bases/'+kb
    thread=(await client.post(base+'/conversations')).json()['thread_id']
    case=(await client.post(base+f'/conversations/{thread}/handoff',json={'request_key':uuid4().hex,'content':'请核对维护安排'})).json()
    await client.put(base+'/members/alice/service-access',json={'enabled':True})
    for action,content in [('claim',''),('close','经原文核对，30天维护一次。')]:
        case=(await client.post(base+f"/handoffs/{case['case_id']}/actions",json={'request_key':uuid4().hex,'expected_version':case['version'],'action':action,'content':content})).json()
    body={'title':'维护安排','content':'经核验每30天维护。','note':'已核对原文适用条件。'}
    admitted=await client.post(base+f"/handoffs/{case['case_id']}/admit",json=body)
    assert admitted.status_code == 200, admitted.text
    repeated=await client.post(base+f"/handoffs/{case['case_id']}/admit",json=body)
    assert repeated.json()['source_id'] == admitted.json()['source_id']
    sid=admitted.json()['source_id']
    runtime.settings.async_ingest_enabled=True
    version=(await client.post(base+'/versions',json={'name':'故障版','source_ids':[sid],'samples':[{'question':'维护','source_id':sid}]})).json()['version_id']
    path=base+'/versions/'+version
    assert (await client.post(path+'/check')).status_code == 409
    assert not (await client.get(base+'/versions')).json()['versions'][0]['check']['passed']
    assert (await client.post(path+'/review',json={'note':'不能绕过失败门禁'})).status_code == 409


async def test_version_permissions(client):
    kb = (await client.post('/api/knowledge-bases',json={'name':'权限测试'})).json()['knowledge_base_id']
    base='/api/knowledge-bases/'+kb
    headers={'Authorization':'Bearer '+'b'*32}
    assert (await client.get(base+'/versions',headers=headers)).status_code == 404
    await client.put(base+'/members',json={'user_id':'bob','role':'reader'})
    assert (await client.post(base+'/versions',headers=headers,json={'name':'bad','source_ids':[],'samples':[]})).status_code in {403,422}
    assert (await client.get(base+'/feedback',headers=headers)).status_code == 403
