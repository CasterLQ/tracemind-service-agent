"""Provide opt-in, content-free spans without a global tracer provider."""

import asyncio
import logging
import math
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from threading import Thread
from typing import (
    TYPE_CHECKING,
    Any,
    Awaitable,
    Callable,
    Iterator,
    ParamSpec,
    TypeVar,
    cast,
)

from retrieval_graph.errors import AppError

if TYPE_CHECKING:
    from retrieval_graph.settings import Settings

logger = logging.getLogger("tracemind")
P = ParamSpec("P")
T = TypeVar("T")
active_observer: ContextVar["Observer | None"] = ContextVar(
    "tracemind_observer", default=None
)
ALLOWED = frozenset(
    {
        "stage",
        "tool",
        "model",
        "attempt",
        "kind",
        "status",
        "outcome",
        "method",
        "requested_mode",
        "effective_mode",
        "turn_id",
        "request_id",
        "tokens_in",
        "tokens_out",
        "count",
        "policy",
        "code",
        "success",
    }
)


def safe_attributes(fields: dict[str, object]) -> dict[str, str | int | float | bool]:
    """Drop unapproved properties and bound each allowed primitive value."""
    result: dict[str, str | int | float | bool] = {}
    for key, value in fields.items():
        if key not in ALLOWED:
            continue
        if isinstance(value, str):
            result[key] = value[:128]
        elif isinstance(value, (int, bool)):
            result[key] = value
        elif isinstance(value, float) and math.isfinite(value):
            result[key] = value
    return result


class SpanHandle:
    """Expose safe attributes without arbitrary payload attachment."""

    def __init__(self, inner: Any = None) -> None:
        """Wrap an SDK span or a disabled no-op."""
        self.inner = inner

    def set(self, **attributes: object) -> None:
        """Attach only whitelisted primitives."""
        if self.inner is not None:
            self.inner.set_attributes(safe_attributes(attributes))


class SafeExporter:
    """Keep exporter failures outside application outcomes."""

    def __init__(self, exporter: Any) -> None:
        """Retain an explicitly configured exporter."""
        self.exporter = exporter

    def export(self, spans: Any) -> Any:
        """Return a controlled failure instead of exporter exceptions."""
        try:
            return self.exporter.export(spans)
        except Exception:
            from opentelemetry.sdk.trace.export import SpanExportResult

            logger.warning("telemetry_export_unavailable")
            return SpanExportResult.FAILURE

    def shutdown(self) -> None:
        """Hide dependency exception details during shutdown."""
        try:
            self.exporter.shutdown()
        except Exception:
            logger.warning("telemetry_shutdown_unavailable")

    def force_flush(self, timeout_millis: int = 3000) -> bool:
        """Leave flushing to the owning span processor."""
        return True


class Observer:
    """Own an optional SDK and bounded exporter lifecycle for one runtime."""

    def __init__(self, settings: "Settings", *, exporter: Any = None, component: str = "rag") -> None:
        """Initialize only the requested optional SDK without global registration."""
        self.provider: Any = None
        self.tracer: Any = None
        self.closed = False
        if not settings.observability_enabled:
            return
        try:
            from opentelemetry.sdk.resources import Resource
            from opentelemetry.sdk.trace import SpanLimits, TracerProvider
            from opentelemetry.sdk.trace.export import (
                BatchSpanProcessor,
                SimpleSpanProcessor,
            )
            from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

            self.provider = TracerProvider(
                resource=Resource({"service.name": "tracemind-" + component}),
                sampler=ParentBased(
                    TraceIdRatioBased(settings.observability_sample_ratio)
                ),
                span_limits=SpanLimits(max_attributes=32, max_attribute_length=128),
                shutdown_on_exit=False,
            )
            if exporter is None:
                import requests
                from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                    OTLPSpanExporter,
                )

                session = requests.Session()
                session.trust_env = False
                exporter = OTLPSpanExporter(
                    endpoint=settings.observability_endpoint,
                    timeout=1,
                    headers={"User-Agent": "tracemind-otel"},
                    session=session,
                )
                processor: Any = BatchSpanProcessor(
                    cast(Any, SafeExporter(exporter)),
                    max_queue_size=2048,
                    max_export_batch_size=512,
                    schedule_delay_millis=500,
                    export_timeout_millis=1000,
                )
            else:
                processor = SimpleSpanProcessor(cast(Any, SafeExporter(exporter)))
            self.provider.add_span_processor(processor)
            self.tracer = self.provider.get_tracer("tracemind.manual", "1")
        except ImportError:
            raise AppError(
                "OBSERVABILITY_DEPENDENCY", "请安装 observability 额外依赖。"
            ) from None

    @contextmanager
    def activate(self) -> Iterator[None]:
        """Associate spans with this runtime in the current async context."""
        token = active_observer.set(self)
        try:
            yield
        finally:
            active_observer.reset(token)

    async def close(self) -> None:
        """Bound shutdown to three seconds without blocking the event loop."""
        if self.closed:
            return
        self.closed = True
        if self.provider is not None:
            worker = Thread(target=self.provider.shutdown, daemon=True)
            worker.start()
            await asyncio.to_thread(worker.join, 3)


@contextmanager
def span(
    name: str, *, attributes: dict[str, object] | None = None,
    parent_context: dict[str, str] | None = None,
) -> Iterator[SpanHandle]:
    """Create a span without recording exception messages or stack traces."""
    observer = active_observer.get()
    if observer is None or observer.tracer is None or observer.closed:
        yield SpanHandle()
        return
    options = {}
    if parent_context:
        from opentelemetry.trace.propagation.tracecontext import (
            TraceContextTextMapPropagator,
        )

        options["context"] = TraceContextTextMapPropagator().extract(parent_context)
    with observer.tracer.start_as_current_span(
        name,
        **options,
        attributes=safe_attributes(attributes or {}),
        record_exception=False,
        set_status_on_exception=False,
    ) as inner:
        handle = SpanHandle(inner)
        try:
            yield handle
        except BaseException as exc:
            from opentelemetry.trace import Status, StatusCode

            inner.set_status(Status(StatusCode.ERROR))
            handle.set(code=exc.code if isinstance(exc, AppError) else "INTERNAL_ERROR")
            raise


def traced(
    name: str,
) -> Callable[[Callable[P, Awaitable[T]]], Callable[P, Awaitable[T]]]:
    """Wrap an async operation without inspecting its arguments or output."""

    def decorate(function: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
        @wraps(function)
        async def wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
            with span(name):
                return await function(*args, **kwargs)

        return wrapped

    return decorate


def current_trace_id() -> str | None:
    """Expose an OTel identifier for safe JSON log correlation."""
    observer = active_observer.get()
    if observer is None or observer.tracer is None:
        return None
    from opentelemetry.trace import get_current_span

    context = get_current_span().get_span_context()
    return f"{context.trace_id:032x}" if context.is_valid else None


def capture_trace_context() -> dict[str, str] | None:
    """Persist only the active local W3C parent, excluding baggage and payloads."""
    if current_trace_id() is None:
        return None
    from opentelemetry.trace.propagation.tracecontext import (
        TraceContextTextMapPropagator,
    )

    carrier: dict[str, str] = {}
    TraceContextTextMapPropagator().inject(carrier)
    return {key: value for key, value in carrier.items() if key in {"traceparent", "tracestate"}}


def annotate(**attributes: object) -> None:
    """Attach safe details to the current operation when tracing is enabled."""
    observer = active_observer.get()
    if observer is not None and observer.tracer is not None:
        from opentelemetry.trace import get_current_span

        SpanHandle(get_current_span()).set(**attributes)
