"""Execute v2 offline work with explicit identity, immutable input and fencing."""

import asyncio
from contextlib import suppress
from hashlib import sha256
from time import perf_counter

from sqlalchemy import select

from retrieval_graph.auth_service import auth_context
from retrieval_graph.errors import AppError
from retrieval_graph.ingestion.profiles import IngestProfile
from retrieval_graph.observability import span
from retrieval_graph.offline.ingestion import IngestionService
from retrieval_graph.offline.preview import prepare_source
from retrieval_graph.offline.quality import QualityChecker
from retrieval_graph.search.hybrid import SearchService
from retrieval_graph.storage.graph_snapshots import verify_graph
from retrieval_graph.storage.jobs import JobStore
from retrieval_graph.storage.knowledge import SourceRow
from retrieval_graph.storage.manifests import build_manifest, verify_documents
from retrieval_graph.storage.models import DocumentRow, IngestJobRow
from retrieval_graph.storage.processing import ProcessingJobs, fingerprint
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.storage.versions import VersionRow
from retrieval_graph.telemetry import event, trace_id_var


class PipelineExecutor:
    """Borrow worker adapters while keeping task authority entirely in SQL."""

    def __init__(self, settings, metadata, vectors=None, embedding=None):
        """Borrow adapters owned by the worker execution lifecycle."""
        self.settings, self.metadata = settings, metadata
        self.vectors, self.embedding = vectors, embedding
        self.jobs = ProcessingJobs(metadata)

    async def execute(self, job_id):
        """Claim durable work and run with its trusted trace and task authority."""
        identity = auth_context.set(None)
        lease = None
        trace_token = None
        started = perf_counter()
        try:
            lease = await self.jobs.claim(job_id)
            if lease is None:
                return
            async with self.metadata.uow() as session:
                row = await self.jobs.guard(session, lease)
            trace_token = trace_id_var.set(row.trace_id)
            with span("processing.execute", parent_context=row.trace_context, attributes={"kind": row.kind}):
                async with asyncio.timeout(self.settings.processing_lease_seconds - 5):
                    if row.kind == "preview":
                        payload = await self._preview(row, lease)
                    elif row.kind == "build":
                        payload = await self._build(row, lease)
                    else:
                        payload = await self._check(row, lease)
                    if row.kind != "check":
                        await self.jobs.complete(lease, payload)
                event("processing_finished", role="ingestion-worker", kind=row.kind, status="completed", latency_ms=round((perf_counter() - started) * 1000, 2))
        except BaseException as exc:
            if lease is not None:
                code = exc.code if isinstance(exc, AppError) else "PROCESSING_FAILED"
                with suppress(Exception):
                    await asyncio.shield(self.jobs.fail(lease, code))
                event("processing_finished", role="ingestion-worker", status="failed", code=code)
            if isinstance(exc, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
                raise
        finally:
            if trace_token is not None:
                trace_id_var.reset(trace_token)
            auth_context.reset(identity)

    async def _preview(self, row, lease):
        await self.jobs.stage(lease, "parsing")
        results = []
        for item in row.input_data["sources"]:
            async with self.metadata.uow() as session:
                await self.jobs.guard(session, lease)
                source = await session.get(SourceRow, item["source_id"])
            result = await asyncio.to_thread(prepare_source, source, self.settings)
            if result["sha256"] != item["sha256"] or result["profile_hash"] != fingerprint(item["profile"]):
                raise AppError("SOURCE_CHANGED", "原件或处理配置校验失败。", 409)
            results.append(result)
        return {"preview_hash": row.input_fingerprint, "sources": results}

    async def _build(self, row, lease):
        if self.vectors is None or self.embedding is None:
            raise AppError("CONFIG_REQUIRED", "构建Worker未配置向量及Embedding。", 503)
        preview = await self.jobs.result(row.submitted_by, row.knowledge_base_id, row.input_data["preview_job_id"])
        namespace = row.input_data.get("version_id") or row.knowledge_base_id
        owner = "kb:" + namespace
        documents = []
        for item in row.input_data["sources"]:
            prepared = next((source for source in preview["sources"] if source["source_id"] == item["source_id"]), None)
            if prepared is None or prepared["sha256"] != item["sha256"] or prepared["profile_hash"] != fingerprint(item["profile"]):
                raise AppError("ARTIFACT_INVALID", "预览与构建输入不匹配。", 409)
            await self.jobs.stage(lease, "embedding")
            async with self.metadata.uow() as session:
                await self.jobs.guard(session, lease)
                source = await session.get(SourceRow, item["source_id"])
                if sha256(source.content).hexdigest() != item["sha256"]:
                    raise AppError("SOURCE_CHANGED", "原件哈希校验失败。", 409)
                legacy = await JobStore(self.metadata).submit(owner, item["filename"], source.content, item["profile"])
                if row.input_data.get("version_id"):
                    version = await session.get(VersionRow, namespace)
                    version.sources = [entry | {"job_id": legacy["job_id"]} if entry["source_id"] == source.source_id else entry for entry in version.sources]
                else:
                    source.job_id = legacy["job_id"]
            legacy_store = JobStore(self.metadata)
            async with self.metadata.uow() as session:
                current = await self.jobs.guard(session, lease)
                lease_deadline = current.lease_until
                if legacy["status"] == "failed":
                    await legacy_store.retry(owner, legacy["job_id"])
                legacy_claim = await legacy_store.claim(legacy["job_id"])
                if legacy_claim is not None:
                    child_job = await session.get(IngestJobRow, legacy["job_id"])
                    child_job.lease_until = min(child_job.lease_until, lease_deadline)
            if legacy_claim is None:
                existing = await legacy_store.detail(owner, legacy["job_id"])
                if existing["status"] != "completed":
                    raise AppError("TASK_BUSY", "原件构建执行权尚未释放。", 409)
                document_id = existing["document_id"]
            else:
                options = IngestProfile.model_validate(item["profile"]).settings_for(self.settings)
                child_metadata = MetadataStore(options)

                async def authorize_commit(session):
                    await self.jobs.guard(session, lease)

                try:
                    ingestion = IngestionService(options, child_metadata, self.vectors, self.embedding)
                    document, _ = await ingestion.ingest(owner, source.filename, source.content, job=(legacy_claim.job_id, legacy_claim.fence), knowledge_model=item["profile"].get("knowledge_model"), knowledge_version=item["profile"].get("knowledge_version"), prepared_chunks=prepared["prepared_chunks"], authorize_commit=authorize_commit, lease_deadline=lease_deadline, processing_lease=lease)
                    document_id = document["document_id"]
                    async with self.metadata.uow() as session:
                        await self.jobs.guard(session, lease)
                        await legacy_store.finish(legacy_claim.job_id, legacy_claim.fence, "completed", document=document_id)
                except BaseException as exc:
                    code = exc.code if isinstance(exc, AppError) else "PROCESSING_FAILED"
                    await legacy_store.finish(legacy_claim.job_id, legacy_claim.fence, "failed", error=code)
                    raise
                finally:
                    await child_metadata.close()
            async with self.metadata.uow() as session:
                await self.jobs.guard(session, lease)
                document = await session.get(DocumentRow, document_id)
                if document is None or document.status != "ready":
                    raise AppError("VERSION_NOT_READY", "构建索引尚未就绪。", 409)
                documents.append({"source_id": item["source_id"], "document_id": document_id, "generation": document.generation, "embedding_version": document.embedding_version, "job_id": legacy["job_id"]})
        async with self.metadata.uow() as session:
            await self.jobs.guard(session, lease)
            version = await session.get(VersionRow, namespace) if row.input_data.get("version_id") else None
            sources = version.sources if version else [item | {"job_id": next(d["job_id"] for d in documents if d["source_id"] == item["source_id"])} for item in row.input_data["sources"]]
            return await build_manifest(session, namespace, sources, self.settings, revision=(version.manifest_revision or 0) + 1 if version else 1, documents=documents)

    async def _check(self, row, lease):
        await self.jobs.stage(lease, "checking")
        if self.vectors is None or self.embedding is None:
            raise AppError("CONFIG_REQUIRED", "检查Worker未配置向量及Embedding。", 503)
        built = await self.jobs.result(row.submitted_by, row.knowledge_base_id, row.input_data["build_job_id"])
        if fingerprint(built) != row.input_data["manifest_hash"]:
            raise AppError("ARTIFACT_INVALID", "候选清单校验失败。", 409)
        await self._verify_documents(built)
        options = IngestProfile.model_validate(row.input_data["sources"][0]["profile"]).settings_for(self.settings)
        search = SearchService(options, self.metadata, self.vectors, self.embedding)
        documents = {item["source_id"]: item["document_id"] for item in built["documents"]}
        results = await QualityChecker(search).check("kb:" + built["namespace"], row.input_data["sources"], row.input_data["samples"], documents)
        await self._verify_documents(built)
        report = {"schema_version": 2, "passed": bool(results) and all(item["hit"] for item in results), "samples": results, "kind": "retrieval_source_hit", "manifest_hash": row.input_data["manifest_hash"], "attempt": row.job_id,
                  "dataset_hash": fingerprint(row.input_data["samples"]), "evaluator": "source-hit-v1", "mode": "dense", "semantic_review": None}
        async with self.metadata.uow() as session:
            await self.jobs.guard(session, lease)
            await verify_documents(session, built)
            version = await session.get(VersionRow, row.input_data["version_id"])
            await verify_graph(session, version)
            version.check = report
            await self.jobs.complete(lease, {"check": report})
        return {"check": report}

    async def _verify_documents(self, built):
        async with self.metadata.uow() as session:
            if built.get("schema_version") in (2, 3):
                await verify_documents(session, built)
                if built["schema_version"] == 3:
                    version = await session.get(VersionRow, built["namespace"])
                    if version is None or version.manifest_hash != fingerprint(built):
                        raise AppError("CHECK_CHANGED", "图谱清单已变化。", 409)
                    await verify_graph(session, version)
                return
            for item in built["documents"]:
                document = await session.scalar(select(DocumentRow).where(DocumentRow.document_id == item["document_id"]))
                if document is None or document.user_id != "kb:" + built["namespace"] or document.status != "ready" or document.generation != item["generation"] or document.embedding_version != item["embedding_version"]:
                    raise AppError("CHECK_CHANGED", "候选文档或代次已变化。", 409)
