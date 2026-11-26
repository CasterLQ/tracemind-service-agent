"""Replay the account-based R0 workflow using explicit offline dependencies."""

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from retrieval_graph.auth_service import AuthService
from retrieval_graph.support.service import SupportService

pytestmark = pytest.mark.anyio


async def test_account_workflow_and_compatibility_samples(client, runtime):
    """Keep legacy, implicit, versioned, queued and pending-draft examples usable."""
    # Avoid a background dispatcher. The baseline explicitly invokes execution
    # with SQLite/FakeProvider/FakeVectors; this is not a Celery acceptance test.
    await runtime.ingest_jobs.close()
    runtime.settings.async_ingest_enabled = True
    runtime.settings.support_agent_enabled = True
    legacy, _ = await runtime.ingest('alice', 'r0-legacy.txt', b'Historical maintenance: 30 days.')
    runtime.settings.auth_mode = 'session'
    password = 'Synthetic-r0-' + uuid4().hex
    auth = AuthService(runtime.metadata)
    for user in ('alice', 'bob'):
        await auth.provision(user, password)
    login = await client.post('/api/auth/login', json={'username': 'alice', 'password': password})
    assert login.status_code == 200
    client.headers['Authorization'] = 'Bearer ' + login.json()['access_token']

    legacy_answer = await client.post('/api/chat', json={'message': 'maintenance interval?'})
    assert legacy_answer.status_code == 200 and legacy_answer.json()['citations']
    assert legacy_answer.json()['citations'][0]['document_id'] == legacy['document_id']
    library = await client.post('/api/knowledge-bases', json={'name': 'R0 synthetic compatibility'})
    assert library.status_code == 201
    kb = library.json()['knowledge_base_id']
    base = '/api/knowledge-bases/' + kb
    scope = {'knowledge_model': 'TracePump-Demo', 'knowledge_version': 'demo-v1'}
    uploaded = await client.post(base + '/sources', files={'file': ('r0-manual.md', b'# R0 Manual\nTracePump-Demo E07 filter blocked. Stop before inspection.')}, data=scope)
    assert uploaded.status_code == 201
    source = uploaded.json()
    preview = await client.post(base + '/sources/' + source['source_id'] + '/preview')
    assert preview.status_code == 200
    initial = await client.post(base + '/sources/' + source['source_id'] + '/build', json={'preview_hash': preview.json()['preview_hash']})
    assert initial.status_code == 202
    await runtime.ingest_jobs.execute(initial.json()['job_id'])
    implicit = await client.post(base + '/chat', json={'message': 'E07?', **scope})
    assert implicit.status_code == 200 and implicit.json()['citations']
    created = await client.post(base + '/versions', json={'name': 'r0-v1', 'source_ids': [source['source_id']], 'samples': [{'question': 'E07', 'source_id': source['source_id']}]})
    assert created.status_code == 201
    version = created.json()['version_id']
    path = base + '/versions/' + version
    assert (await client.post(path + '/publish', json={'expected_current': None})).status_code == 409
    version_preview = await client.post(path + '/preview')
    assert version_preview.status_code == 200
    built = await client.post(path + '/build', json={'preview_hash': version_preview.json()['preview_hash']})
    assert built.status_code == 200
    for item in built.json()['sources']:
        await runtime.ingest_jobs.execute(item['job_id'])
    checked = await client.post(path + '/check')
    assert checked.status_code == 200 and checked.json()['check']['passed']
    assert (await client.post(path + '/review', json={'note': 'Synthetic fixture exercises review API; no human semantic acceptance.'})).status_code == 200
    assert (await client.post(path + '/publish', json={'expected_current': None})).status_code == 200
    key = uuid4().hex
    question = {'message': 'E07?', **scope}
    answer = await client.post(base + '/chat', json=question, headers={'Idempotency-Key': key})
    assert answer.status_code == 200 and answer.json()['citations']
    calls = (runtime.provider.chat_calls, runtime.provider.embed_calls)
    repeated = await client.post(base + '/chat', json=question, headers={'Idempotency-Key': key})
    assert repeated.status_code == 200 and repeated.json()['turn_id'] == answer.json()['turn_id']
    assert calls == (runtime.provider.chat_calls, runtime.provider.embed_calls)
    result = answer.json()
    citation_path = base + '/conversations/' + result['thread_id'] + '/turns/' + result['turn_id'] + '/citations/' + result['citations'][0]['chunk_id']
    citation = await client.get(citation_path)
    assert citation.status_code == 200
    old = await client.post(base + '/chat', json={'message': 'E07?', 'thread_id': implicit.json()['thread_id'], **scope})
    assert old.status_code == 200
    assert old.json()['citations'][0]['chunk_id'] == implicit.json()['citations'][0]['chunk_id']
    assert old.json()['citations'][0]['chunk_id'] != result['citations'][0]['chunk_id']

    # Retain a genuinely queued job rather than relabeling a completed sample.
    next_version = (await client.post(base + '/versions', json={'name': 'r0-queued', 'source_ids': [source['source_id']], 'samples': [{'question': 'E07', 'source_id': source['source_id']}]})).json()['version_id']
    next_path = base + '/versions/' + next_version
    next_preview = (await client.post(next_path + '/preview')).json()
    queued = await client.post(next_path + '/build', json={'preview_hash': next_preview['preview_hash']})
    assert queued.status_code == 200
    queued_id = queued.json()['sources'][0]['job_id']
    queued_detail = await runtime.ingest_jobs.store.detail('kb:' + next_version, queued_id)
    assert queued_detail['status'] == 'queued'

    service = SupportService(runtime.metadata)
    await service.seed('alice')
    run, _ = await service.start('alice', uuid4().hex, 'A102 E07', 'A102', kb)
    await service.set_state('alice', run['run_id'], 'running', {})
    from retrieval_graph.knowledge_scope import current_scope, parse_scope
    from retrieval_graph.support.tools import SupportTools

    scope_token = current_scope.set(parse_scope(scope['knowledge_model'], scope['knowledge_version']))
    try:
        support_evidence = await SupportTools(runtime, run['data']).execute('alice', 'search_knowledge', {'query': 'E07'})
    finally:
        current_scope.reset(scope_token)
    assert support_evidence['documents']
    prepared = await service.prepare('alice', run['run_id'], 'R0 synthetic inspection', support_evidence['documents'], [{'kind': 'get_device', 'value': await service.device('alice', 'A102')}])
    pending = await client.get('/api/support/runs/' + run['run_id'])
    assert pending.status_code == 200 and pending.json()['status'] == 'awaiting_confirmation'
    confirm_path = '/api/support/actions/' + prepared['action_id'] + '/confirm'
    confirmed = await client.post(confirm_path)
    replayed = await client.post(confirm_path)
    assert confirmed.status_code == replayed.status_code == 200
    assert confirmed.json()['ticket_id'] == replayed.json()['ticket_id']

    await client.put(base + '/members', json={'user_id': 'bob', 'role': 'reader'})
    bob_login = await client.post('/api/auth/login', json={'username': 'bob', 'password': password})
    assert bob_login.status_code == 200
    bob_headers = {'Authorization': 'Bearer ' + bob_login.json()['access_token']}
    assert (await client.get(base, headers=bob_headers)).status_code == 200
    assert (await client.delete(base + '/members/bob')).status_code == 204
    assert (await client.get(base, headers=bob_headers)).status_code == 404
    assert (await client.get(citation_path, headers=bob_headers)).status_code == 404

    output = os.environ.get('TRACEMIND_R0_EVIDENCE_DIR')
    if output:
        destination = Path(output).resolve()
        assert destination.is_relative_to(Path.cwd() / 'private-evidence')
        destination.mkdir(parents=True, exist_ok=True)
        samples = {
            'synthetic_only': True, 'storage': 'SQLite', 'provider': 'FakeProvider',
            'vectors': 'FakeVectors', 'worker': 'direct executor; no Celery broker',
            'recipe': 'tests/unit_tests/test_r0_compatibility.py',
            'legacy_personal': {'document': legacy, 'answer': legacy_answer.json()},
            'initial_namespace': {'library': library.json(), 'answer': implicit.json()},
            'published_version': {'version': built.json(), 'answer': result, 'citation': citation.json()},
            'queued_job': queued_detail, 'awaiting_confirmation': pending.json(),
            'confirmed_ticket': confirmed.json(), 'review_kind': 'synthetic API exercise only',
        }
        (destination / 'compatibility-samples.json').write_text(json.dumps(samples, ensure_ascii=False, indent=2, default=str) + '\n', encoding='utf-8')
    assert (await client.post('/api/auth/logout')).status_code == 200
    assert (await client.get(base)).status_code == 401
