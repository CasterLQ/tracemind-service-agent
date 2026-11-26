"""Verify durable W3C propagation without leaking source or credential data."""

import pytest

from retrieval_graph.observability import Observer, span


@pytest.mark.anyio
async def test_processing_trace_survives_request_end_and_idempotent_resubmit(runtime):
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    from retrieval_graph.knowledge_service import KnowledgeService, LibraryInput
    from retrieval_graph.offline.pipeline import PipelineExecutor
    from retrieval_graph.storage.processing import ProcessingJobRow, ProcessingJobs

    runtime.settings.observability_enabled = True
    exporter = InMemorySpanExporter()
    api = Observer(runtime.settings, exporter=exporter)
    worker_exporter = InMemorySpanExporter()
    worker = Observer(runtime.settings, exporter=worker_exporter)
    service = KnowledgeService(runtime)
    kb = (await service.create("alice", LibraryInput(name="Trace fixture")))["knowledge_base_id"]
    source = await service.upload("alice", kb, "trace.md", b"# Trace\nPrivate content stays out of telemetry.")
    jobs = ProcessingJobs(runtime.metadata)
    with api.activate(), span("request"):
        task = await jobs.submit("alice", kb, "preview", "a" * 32, source_id=source["source_id"])
    request = exporter.get_finished_spans()[0]
    async with runtime.metadata.uow() as session:
        row = await session.get(ProcessingJobRow, task["job_id"])
        carrier = dict(row.trace_context)
    assert set(carrier) <= {"traceparent", "tracestate"}
    assert carrier["traceparent"].split("-")[1] == f"{request.context.trace_id:032x}"
    with api.activate(), span("another request"):
        assert await jobs.submit("alice", kb, "preview", "a" * 32, source_id=source["source_id"]) == task
    async with runtime.metadata.uow() as session:
        assert (await session.get(ProcessingJobRow, task["job_id"])).trace_context == carrier
    with worker.activate():
        await PipelineExecutor(runtime.settings, runtime.metadata).execute(task["job_id"])
    executed = next(s for s in worker_exporter.get_finished_spans() if s.name == "processing.execute")
    assert executed.context.trace_id == request.context.trace_id
    assert executed.parent.span_id == request.context.span_id
    assert "Private content" not in str(dict(executed.attributes))
    assert (await jobs.detail("alice", kb, task["job_id"]))["status"] == "completed"
    await api.close()
    await worker.close()


def test_capture_is_disabled_without_active_observer():
    from retrieval_graph.observability import capture_trace_context

    assert capture_trace_context() is None
