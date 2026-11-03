"""Check tracing isolation and fail-open export without external services."""

import asyncio

import pytest

from retrieval_graph.observability import Observer, safe_attributes, span


@pytest.mark.anyio
async def test_spans_keep_async_parentage_and_redact(runtime):
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    exporter = InMemorySpanExporter()
    runtime.settings.observability_enabled = True
    observer = Observer(runtime.settings, exporter=exporter)

    async def request():
        with (
            observer.activate(),
            span("request", attributes={"request_id": "x", "body": "secret-body"}),
        ):
            await asyncio.sleep(0)
            with span(
                "agent.verify",
                attributes={"stage": "verify", "password": "secret-password"},
            ):
                await asyncio.sleep(0)

    await asyncio.gather(request(), request())
    spans = exporter.get_finished_spans()
    roots = [s for s in spans if s.parent is None]
    assert len(roots) == 2 and len({s.context.trace_id for s in roots}) == 2
    assert all(
        s.parent.span_id in {r.context.span_id for r in roots}
        for s in spans
        if s.parent
    )
    assert "secret" not in str([dict(s.attributes) for s in spans])
    assert safe_attributes({"stage": "x" * 300, "password": "bad"}) == {
        "stage": "x" * 128
    }
    await observer.close()


@pytest.mark.anyio
async def test_export_failure_does_not_replace_business_error(runtime):
    pytest.importorskip("opentelemetry.sdk")

    class BrokenExporter:
        def export(self, spans):
            raise RuntimeError("private exporter error")

        def shutdown(self):
            raise RuntimeError("private shutdown error")

    runtime.settings.observability_enabled = True
    observer = Observer(runtime.settings, exporter=BrokenExporter())
    with observer.activate(), span("request"):
        answer = "business finished"
    assert answer == "business finished"
    await observer.close()
