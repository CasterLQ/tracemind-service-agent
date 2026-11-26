"""Build one graph snapshot with durable extraction reuse and fenced final commit."""

import asyncio
from contextlib import suppress

from retrieval_graph.auth_service import auth_context
from retrieval_graph.contracts.knowledge_graph import GraphProfile
from retrieval_graph.errors import AppError
from retrieval_graph.offline.graph_extraction import ExtractionBudget, GraphExtractor
from retrieval_graph.storage.graph_extractions import GraphExtractionStore
from retrieval_graph.storage.graph_jobs import GraphJobs
from retrieval_graph.storage.graph_snapshots import GraphSnapshots
from retrieval_graph.storage.processing_models import ProcessingJobRow
from retrieval_graph.storage.versions import VersionRow


class BuildExtractionStore(GraphExtractionStore):
    """Fence each charged supplier attempt with both the build and unit leases."""

    def __init__(self, metadata, jobs, lease):
        """Borrow the parent build's durable lease and repository."""
        super().__init__(metadata)
        self.jobs, self.build_lease = jobs, lease

    async def reserve(self, lease, maximum):
        """Authorize the build immediately before charging an HTTP attempt."""
        async with self.metadata.uow() as session:
            await self.jobs.guard(session, self.build_lease)
            await super().reserve(lease, maximum)

    async def claim(self, actor, unit_id):
        """Require the current build owner before claiming a reusable extraction."""
        async with self.metadata.uow() as session:
            await self.jobs.guard(session, self.build_lease)
            return await super().claim(actor, unit_id)

    async def complete(self, lease, result, usage, raw_output=None):
        """Reject responses whose parent build lost execution authority."""
        async with self.metadata.uow() as session:
            await self.jobs.guard(session, self.build_lease)
            await super().complete(lease, result, usage, raw_output)


class GraphBuildExecutor:
    """Keep all provider calls outside transactions and commit after reauthorization."""

    def __init__(self, settings, metadata, provider):
        """Borrow worker-owned adapters for one task execution."""
        self.settings, self.metadata, self.provider = settings, metadata, provider
        self.jobs = GraphJobs(metadata)

    async def execute(self, job_id):
        """Resume authorized units and atomically seal their complete snapshot."""
        identity = auth_context.set(None)
        lease = None
        try:
            lease = await self.jobs.claim(job_id)
            if lease is None:
                return
            async with self.metadata.uow() as session:
                row = await self.jobs.guard(session, lease)
                if row.schema_version != 3 or row.kind != "graph_build":
                    raise AppError(
                        "PROTOCOL_UNSUPPORTED", "图谱Worker只接受图谱构建协议。", 409
                    )
            # Each chunk is bounded by the existing 270s extraction timeout. Renew between chunks.
            store = BuildExtractionStore(self.metadata, self.jobs, lease)
            profile = GraphProfile.model_validate(row.input_data["profile"])
            chunks = await store.chunks(
                row.submitted_by, row.knowledge_base_id, row.input_data["version_id"]
            )
            if not chunks or len(chunks) > row.input_data["limits"]["maximum_units"]:
                raise AppError("GRAPH_UNIT_LIMIT", "图谱分块数量超出预算。", 422)
            units = []
            # Reserve from SQL across restarts, so task retries cannot reset the HTTP cap.
            budget = ExtractionBudget(
                maximum_http=row.input_data["limits"]["maximum_http"], seconds=3600
            )
            options = self.settings.model_copy(
                update={
                    "request_timeout_seconds": min(
                        self.settings.request_timeout_seconds,
                        self.settings.processing_lease_seconds - 10,
                    )
                }
            )
            executor = GraphExtractor(store, self.provider, options, budget)
            for index, chunk_id in enumerate(chunks):
                await self.jobs.stage(lease, f"extracting:{index}/{len(chunks)}")
                unit = await store.prepare(
                    row.submitted_by,
                    row.knowledge_base_id,
                    row.input_data["version_id"],
                    chunk_id,
                    profile,
                )
                units.append(unit)
            used = sum(u["http_calls"] for u in units)
            budget.calls = used
            results = []
            invalid_output = None
            for index, unit in enumerate(units):
                await self.jobs.stage(lease, f"extracting:{index}/{len(units)}")
                try:
                    result = await executor.run(row.submitted_by, unit["unit_id"])
                except AppError as exc:
                    if exc.code != "GRAPH_OUTPUT_INVALID":
                        raise
                    invalid_output = exc
                    continue
                if result["status"] != "completed":
                    raise AppError(
                        "GRAPH_UNIT_INCOMPLETE", "抽取单元未完成，可在恢复后重试。", 409
                    )
                results.append(result)
            if invalid_output is not None:
                raise invalid_output
            async with self.metadata.uow() as session:
                await self.jobs.guard(session, lease)
                version = await session.get(VersionRow, row.input_data["version_id"])
                # Complete first, then seal in the same transaction. A sealing failure rolls both back.
                await self.jobs.complete(lease, {"graph_pending": True})
                manifest = await GraphSnapshots(self.metadata).seal(
                    session, version, results, profile.model_dump()
                )
                task = await session.get(ProcessingJobRow, job_id)
                from retrieval_graph.storage.processing import fingerprint
                from retrieval_graph.storage.processing_models import ArtifactRow

                artifact = await session.get(ArtifactRow, task.result_id)
                artifact.payload, artifact.sha256 = manifest, fingerprint(manifest)
        except BaseException as exc:
            if lease is not None:
                with suppress(Exception):
                    await asyncio.shield(
                        self.jobs.fail(
                            lease,
                            exc.code
                            if isinstance(exc, AppError)
                            else "PROCESSING_FAILED",
                        )
                    )
            if isinstance(exc, asyncio.CancelledError):
                raise
        finally:
            auth_context.reset(identity)
