from datetime import timedelta

import pytest
from sqlalchemy import select, update

from retrieval_graph.errors import AppError
from retrieval_graph.storage.models import utcnow

pytestmark = pytest.mark.anyio


async def test_jobs_persist_deduplicate_and_clear_bytes_after_execution(runtime):
    from retrieval_graph.storage.models import IngestJobRow

    runtime.settings.async_ingest_enabled = True
    service = runtime.ingest_jobs
    first = await service.submit('alice', 'notes.txt', b'Project Iris port 8101.')
    duplicate = await service.submit('alice', 'notes.txt', b'Project Iris port 8101.')
    assert first['job_id'] == duplicate['job_id']
    assert first['status'] == 'queued'
    assert runtime.provider.embed_calls == 0
    with pytest.raises(AppError) as error:
        await service.store.detail('bob', first['job_id'])
    assert error.value.status == 404
    await service.execute(first['job_id'])
    await service.execute(first['job_id'])
    result = await service.store.detail('alice', first['job_id'])
    assert result['status'] == 'completed' and result['document_id']
    assert runtime.provider.embed_calls == 1
    async with runtime.metadata.session() as session:
        row = await session.get(IngestJobRow, first['job_id'])
        assert row.content is None


async def test_job_fencing_failed_retry_and_expiration(runtime):
    from retrieval_graph.storage.models import IngestJobRow

    runtime.settings.async_ingest_enabled = True
    service = runtime.ingest_jobs
    job = await service.submit('alice', 'notes.txt', b'Project Iris port 8101.')
    claim = await service.store.claim(job['job_id'])
    assert claim is not None
    assert await service.store.claim(job['job_id']) is None
    await service.store.finish(job['job_id'], 'incorrect-fence', 'failed', error='INGEST_FAILED')
    assert (await service.store.detail('alice', job['job_id']))['status'] == 'running'
    await service.store.finish(job['job_id'], claim.fence, 'failed', error='INGEST_FAILED')
    await service.retry('alice', job['job_id'])
    runtime.provider.fail_embed = True
    await service.execute(job['job_id'])
    assert (await service.store.detail('alice', job['job_id']))['status'] == 'failed'
    await service.retry('alice', job['job_id'])
    await service.execute(job['job_id'])
    assert (await service.store.detail('alice', job['job_id']))['status'] == 'completed'
    expired = await service.submit('alice', 'expired.txt', b'Another document')
    async with runtime.metadata.session() as session:
        await session.execute(update(IngestJobRow).where(IngestJobRow.job_id == expired['job_id']).values(expires_at=utcnow()-timedelta(seconds=1)))
    await service.dispatch_once()
    assert (await service.store.detail('alice', expired['job_id']))['status'] == 'expired'
    async with runtime.metadata.session() as session:
        assert await session.scalar(select(IngestJobRow.content).where(IngestJobRow.job_id == expired['job_id'])) is None


async def test_queue_failure_preserves_sql_job_and_bounded_dispatch(runtime, monkeypatch):
    runtime.settings.async_ingest_enabled = True
    service = runtime.ingest_jobs
    job = await service.submit('alice', 'notes.txt', b'Project Iris port 8101.')
    def unavailable(job_id):
        raise OSError('synthetic transport failure')
    monkeypatch.setattr(service, 'publish', unavailable)
    await service.dispatch_once()
    saved = await service.store.detail('alice', job['job_id'])
    assert saved['status'] == 'queued'
    assert saved['last_error'] == 'QUEUE_UNAVAILABLE'
    assert saved['attempts'] == 0


async def test_async_api_requires_auth_and_returns_owned_jobs_only(client, runtime):
    runtime.settings.async_ingest_enabled = True
    response = await client.post('/api/document-jobs', files={'file': ('notes.txt', b'Iris port 8101.', 'text/plain')})
    assert response.status_code == 410
    job = await runtime.ingest_jobs.submit('alice', 'notes.txt', b'Iris port 8101.')
    assert 'content' not in job
    listing = (await client.get('/api/document-jobs')).json()
    assert listing['enabled'] and len(listing['jobs']) == 1
    assert (await client.get('/api/document-jobs/'+job['job_id'], headers={'Authorization':'Bearer '+'b'*32})).status_code == 404
    assert (await client.post('/api/document-jobs', files={'file': ('bad.exe', b'bad', 'text/plain')})).status_code == 410


async def test_crashed_job_does_not_restore_a_deleted_document(runtime):
    from retrieval_graph.storage.models import IngestJobRow

    runtime.settings.async_ingest_enabled = True
    service = runtime.ingest_jobs
    job = await service.submit('alice', 'notes.txt', b'Project Iris port 8101.')
    claim = await service.store.claim(job['job_id'])
    assert claim is not None
    doc, _ = await runtime.ingest(claim.user, claim.filename, claim.content, job=(job['job_id'], claim.fence))
    await runtime.delete_document('alice', doc['document_id'])
    async with runtime.metadata.session() as session:
        await session.execute(update(IngestJobRow).where(IngestJobRow.job_id == job['job_id']).values(lease_until=utcnow()-timedelta(seconds=1)))
    await service.execute(job['job_id'])
    assert runtime.provider.embed_calls == 1
    result = await service.store.detail('alice', job['job_id'])
    assert result['status'] == 'failed' and result['last_error'] == 'DOCUMENT_REMOVED'
    assert result['can_retry'] is False
    with pytest.raises(AppError):
        await service.retry('alice', job['job_id'])
    assert runtime.provider.embed_calls == 1
    uploaded = await service.submit('alice', 'notes.txt', b'Project Iris port 8101.')
    assert uploaded['status'] == 'queued'
    await service.execute(uploaded['job_id'])
    assert runtime.provider.embed_calls == 2
    assert (await service.store.detail('alice', uploaded['job_id']))['status'] == 'completed'


async def test_payload_cleanup_remains_available_with_dispatch_disabled(runtime):
    from retrieval_graph.storage.models import IngestJobRow

    runtime.settings.async_ingest_enabled = True
    job = await runtime.ingest_jobs.submit('alice', 'notes.txt', b'private retained upload')
    async with runtime.metadata.session() as session:
        await session.execute(update(IngestJobRow).where(IngestJobRow.job_id == job['job_id']).values(expires_at=utcnow()-timedelta(seconds=1)))
    runtime.settings.async_ingest_enabled = False
    await runtime.ingest_jobs.store.expire()
    result = await runtime.ingest_jobs.store.detail('alice', job['job_id'])
    assert result['status'] == 'expired'
    async with runtime.metadata.session() as session:
        assert await session.scalar(select(IngestJobRow.content).where(IngestJobRow.job_id == job['job_id'])) is None
