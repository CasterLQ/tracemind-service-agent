"""Exercise the retired upload boundary and knowledge-bound business evidence."""

import json
from uuid import uuid4

import pytest

from retrieval_graph.providers.base import Completion
from retrieval_graph.support.service import SupportService

pytestmark = pytest.mark.anyio


async def test_personal_ingestion_retired_without_provider_calls(client, runtime):
    for path in ('/api/documents', '/api/document-jobs', '/api/document-jobs/' + 'a'*32 + '/retry'):
        result = await client.post(path, files={'file': ('guide.txt', b'private source')})
        assert result.status_code == 410, result.text
        assert result.json()['error']['code'] == 'KNOWLEDGE_BASE_REQUIRED'
    assert runtime.provider.embed_calls == 0
    document, _ = await runtime.ingest('alice', 'old.txt', b'old historical source')
    assert (await client.get('/api/documents')).json()['documents']
    assert (await client.delete('/api/documents/' + document['document_id'])).status_code == 200


async def test_source_scope_is_frozen_and_conflicts_are_explicit(client):
    kb = (await client.post('/api/knowledge-bases', json={'name': 'manuals'})).json()['knowledge_base_id']
    path = '/api/knowledge-bases/' + kb + '/sources'
    assert (await client.post(path, files={'file': ('a.txt', b'manual')}, data={'knowledge_model': 'pump'})).status_code == 422
    response = await client.post(path, files={'file': ('a.txt', b'manual')}, data={'knowledge_model': 'pump', 'knowledge_version': 'v1'})
    assert response.status_code == 201, response.text
    assert response.json()['profile']['knowledge_model'] == 'pump'
    response = await client.post(path, files={'file': ('a.txt', b'manual')}, data={'knowledge_model': 'pump', 'knowledge_version': 'v2'})
    assert response.status_code == 409


async def test_support_uses_shared_library_and_rechecks_confirmation(client, runtime):
    runtime.settings.support_agent_enabled = True
    runtime.settings.async_ingest_enabled = True
    service = SupportService(runtime.metadata)
    await service.seed('alice')
    kb = (await client.post('/api/knowledge-bases', json={'name': 'device manuals'})).json()['knowledge_base_id']
    base = '/api/knowledge-bases/' + kb
    source = (await client.post(base+'/sources', files={'file': ('guide.txt', b'TracePump-Demo E07 filter blocked.')}, data={'knowledge_model': 'TracePump-Demo', 'knowledge_version': 'demo-v1'})).json()['source_id']
    preview = (await client.post(base+f'/sources/{source}/preview')).json()
    job = await client.post(base+f'/sources/{source}/build', json={'preview_hash': preview['preview_hash']})
    await runtime.ingest_jobs.execute(job.json()['job_id'])
    sequence = iter([
        {'tool': 'get_device', 'arguments': {'asset_code': 'A102'}},
        {'tool': 'get_device_history', 'arguments': {'asset_code': 'A102'}},
        {'tool': 'search_knowledge', 'arguments': {'query': 'TracePump-Demo E07'}},
        {'tool': 'prepare_service_ticket', 'arguments': {'summary': 'E07 filter check'}},
    ])

    # Simulate a later publication during model execution: this run must keep
    # its original index rather than silently using the newly published one.
    version = (await client.post(base+'/versions', json={'name': 'next', 'source_ids': [source], 'samples': [{'question': 'E07', 'source_id': source}]})).json()['version_id']
    async def complete(**kwargs):
        from retrieval_graph.storage.knowledge import LibraryRow
        async with runtime.metadata.session() as session:
            row = await session.get(LibraryRow, kb)
            row.published_index = version
        return Completion(json.dumps(next(sequence)), 1, 1)

    runtime.complete = complete
    headers = {'Idempotency-Key': uuid4().hex}
    body = {'message': 'A102 E07', 'asset_code': 'A102', 'knowledge_base_id': kb}
    # Another user cannot select this library, even before any model execution.
    denied = await client.post('/api/support/runs', json=body, headers={**headers, 'Authorization': 'Bearer '+'b'*32})
    assert denied.status_code == 404
    response = await client.post('/api/support/runs', json=body, headers=headers)
    assert response.status_code == 200, response.text
    run = response.json()
    assert run['status'] == 'awaiting_confirmation', run
    assert run['action']['payload']['citations']
    other = (await client.post('/api/knowledge-bases', json={'name': 'other'})).json()['knowledge_base_id']
    assert (await client.post('/api/support/runs', json={**body, 'knowledge_base_id': other}, headers=headers)).status_code == 409
    assert (await client.post('/api/support/actions/'+run['action']['action_id']+'/confirm')).status_code == 200

    # A reader can use shared evidence, but revocation invalidates a pending
    # draft at the same transaction boundary as the actual ticket write.
    await client.put(base+'/members', json={'user_id': 'bob', 'role': 'reader'})
    await service.seed('bob')
    from retrieval_graph.storage.knowledge import LibraryRow
    async with runtime.metadata.session() as session:
        library = await session.get(LibraryRow, kb)
        library.published_index = None
    pending, _ = await service.start('bob', uuid4().hex, 'A102 E07', 'A102', kb)
    await service.set_state('bob', pending['run_id'], 'running', {})
    proposal = await service.prepare('bob', pending['run_id'], 'check shared manual', run['action']['payload']['citations'], [{'kind': 'get_device', 'value': await service.device('bob', 'A102')}])
    bob = {'Authorization': 'Bearer '+'b'*32}
    assert (await client.get('/api/support/runs/'+pending['run_id'], headers=bob)).status_code == 200
    executed, _ = await service.start('bob', uuid4().hex, 'A102 E07 confirmed', 'A102', kb)
    await service.set_state('bob', executed['run_id'], 'running', {})
    done = await service.prepare('bob', executed['run_id'], 'confirmed shared manual', run['action']['payload']['citations'], [{'kind': 'get_device', 'value': await service.device('bob', 'A102')}])
    await service.confirm('bob', done['action_id'])
    await client.delete(base+'/members/bob')
    assert (await client.get('/api/support/runs/'+pending['run_id'], headers=bob)).status_code == 404
    assert (await client.post('/api/support/actions/'+proposal['action_id']+'/confirm', headers=bob)).status_code == 404
    assert (await client.post('/api/support/actions/'+proposal['action_id']+'/cancel', headers=bob)).status_code == 404
    assert (await client.post('/api/support/actions/'+done['action_id']+'/confirm', headers=bob)).status_code == 404


async def test_scoped_source_version_can_be_checked_published_and_queried(client, runtime):
    runtime.settings.async_ingest_enabled = True
    kb = (await client.post('/api/knowledge-bases', json={'name': 'scoped release'})).json()['knowledge_base_id']
    base = '/api/knowledge-bases/' + kb
    scope = {'knowledge_model': 'TracePump-Demo', 'knowledge_version': 'demo-v1'}
    source = (await client.post(base+'/sources', files={'file': ('manual.txt', b'E07 filter blocked.')}, data=scope)).json()['source_id']
    version = (await client.post(base+'/versions', json={'name': 'v1', 'source_ids': [source], 'samples': [{'question': 'E07', 'source_id': source}]})).json()['version_id']
    path = base+'/versions/'+version
    preview = (await client.post(path+'/preview')).json()
    built = (await client.post(path+'/build', json={'preview_hash': preview['preview_hash']})).json()
    for item in built['sources']:
        await runtime.ingest_jobs.execute(item['job_id'])
    checked = await client.post(path+'/check')
    assert checked.json()['check']['passed'], checked.text
    assert (await client.post(path+'/review', json={'note': 'Checked source and scope.'})).status_code == 200
    assert (await client.post(path+'/publish', json={'expected_current': None})).status_code == 200
    answer = await client.post(base+'/chat', json={'message': 'E07?', **scope})
    assert answer.status_code == 200 and answer.json()['citations'], answer.text
    # A support run pins the published namespace, independently of personal data.
    service = SupportService(runtime.metadata)
    run, _ = await service.start('alice', uuid4().hex, 'E07', 'A102', kb)
    assert run['data']['index_namespace'] == version
    from retrieval_graph.knowledge_scope import current_scope, parse_scope
    from retrieval_graph.support.tools import SupportTools
    token = current_scope.set(parse_scope(scope['knowledge_model'], scope['knowledge_version']))
    try:
        evidence = await SupportTools(runtime, run['data']).execute('alice', 'search_knowledge', {'query': 'E07'})
        assert evidence['documents'] and evidence['documents'][0]['knowledge_version'] == 'demo-v1'
    finally:
        current_scope.reset(token)
