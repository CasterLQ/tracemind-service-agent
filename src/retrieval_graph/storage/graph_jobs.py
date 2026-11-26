"""Extend durable processing with the independently routed graph-build protocol."""

import re
from datetime import timedelta
from hashlib import sha256
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from retrieval_graph.contracts.knowledge_graph import GraphProfile
from retrieval_graph.errors import AppError
from retrieval_graph.observability import capture_trace_context
from retrieval_graph.storage.manifests import verify_documents, verify_hash
from retrieval_graph.storage.models import utcnow
from retrieval_graph.storage.processing import ProcessingJobs, fingerprint, public_task
from retrieval_graph.storage.processing_models import ProcessingJobRow
from retrieval_graph.storage.versions import VersionRow


class GraphJobs(ProcessingJobs):
    """Reuse task locks, ownership and artifacts while fencing the source manifest."""

    @staticmethod
    def supports(row):
        """Accept v2 management tasks and the isolated graph protocol."""
        return ProcessingJobs.supports(row) or (
            row.schema_version == 3 and row.kind == "graph_build"
        )

    async def submit_graph(
        self, user, kb, version_id, key, body, *, trace_id=None, _conflict_retries=1
    ):
        """Freeze authorized source, model configuration and explicit build limits."""
        if not re.fullmatch(r"[a-f0-9]{32}", key):
            raise AppError("INVALID_TASK_INPUT", "幂等键无效。", 422)
        settings = self.metadata.settings
        profile = GraphProfile(
            model=settings.chat_model,
            endpoint_hash=sha256(settings.chat_base_url.encode()).hexdigest(),
            chat_thinking=settings.chat_thinking,
            json_mode=settings.chat_json_mode,
            scope_confirmed=True,
            prompt_version="manual-extract-v12"
            if body.profile == "mmu-v12"
            else "manual-extract-v14",
            normalization="reviewed-mmu-v2"
            if body.profile == "mmu-v12"
            else "exact-whitespace-v1",
            corpus_kind="technical_manual",
        )
        try:
            async with self.metadata.uow() as session:
                credential = await self._account(session, user)
                inputs, version = await self._inputs(
                    session, user, kb, None, version_id
                )
                # Idempotent retries resolve the originally frozen source after successful sealing.
                existing = await session.scalar(
                    select(ProcessingJobRow).where(
                        ProcessingJobRow.submitted_by == user,
                        ProcessingJobRow.knowledge_base_id == kb,
                        ProcessingJobRow.kind == "graph_build",
                        ProcessingJobRow.request_key == key,
                    )
                )
                config = {"profile": profile.model_dump(), "limits": body.model_dump()}
                if existing:
                    if any(
                        existing.input_data.get(k) != v
                        for k, v in (inputs | config).items()
                    ):
                        raise AppError(
                            "IDEMPOTENCY_CONFLICT", "同一幂等键已绑定其他输入。", 409
                        )
                    return public_task(existing)
                await self._unsealed(session, kb, version_id)
                manifest = verify_hash(version)
                await verify_documents(session, manifest)
                if manifest["chunk_count"] > body.maximum_units:
                    raise AppError(
                        "GRAPH_UNIT_LIMIT", "本版本分块数超过本次图谱预算。", 422
                    )
                peers = await session.scalars(
                    select(ProcessingJobRow).where(
                        ProcessingJobRow.knowledge_base_id == kb,
                        ProcessingJobRow.kind.in_(["build", "check", "graph_build"]),
                        ProcessingJobRow.status.in_(["queued", "running"]),
                    )
                )
                if any(p.input_data.get("version_id") == version_id for p in peers):
                    raise AppError("TASK_BUSY", "该版本已有进行中的任务。", 409)
                inputs |= config | {"manifest_hash": version.manifest_hash}
                now = utcnow()
                row = ProcessingJobRow(
                    job_id=uuid4().hex,
                    schema_version=3,
                    kind="graph_build",
                    knowledge_base_id=kb,
                    submitted_by=user,
                    credential_version=credential,
                    request_key=key,
                    input_fingerprint=fingerprint(inputs),
                    input_data=inputs,
                    status="queued",
                    stage="queued",
                    attempts=0,
                    trace_id=trace_id or uuid4().hex,
                    trace_context=capture_trace_context(),
                    created_at=now,
                    updated_at=now,
                    dispatch_after=now,
                    expires_at=now + timedelta(hours=24),
                )
                version.check = {"passed": False, "attempt": row.job_id}
                session.add(row)
                await session.flush()
                return public_task(row)
        except IntegrityError:
            if _conflict_retries == 0:
                raise AppError(
                    "TASK_BUSY", "任务登记冲突，请使用原幂等键重试。", 409
                ) from None
            return await self.submit_graph(
                user,
                kb,
                version_id,
                key,
                body,
                trace_id=trace_id,
                _conflict_retries=_conflict_retries - 1,
            )

    async def guard(self, session, lease):
        """Recheck current input facts and the exact source-manifest revision."""
        row = await super().guard(session, lease)
        if row.kind == "graph_build":
            version = await session.get(VersionRow, row.input_data["version_id"])
            verify_hash(version)
            if version.manifest_hash != row.input_data["manifest_hash"]:
                raise AppError("CHECK_CHANGED", "图谱构建期间来源清单已变化。", 409)
            await verify_documents(session, version.manifest)
        return row
