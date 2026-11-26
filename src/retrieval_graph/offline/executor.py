"""Execute immutable job profiles through an injected offline application."""

import asyncio
from time import perf_counter

from retrieval_graph.errors import AppError
from retrieval_graph.ingestion.loaders import validate_file
from retrieval_graph.ingestion.profiles import IngestProfile
from retrieval_graph.telemetry import event


class JobExecutor:
    """Own claim/finish fencing; composition owns external resources."""

    def __init__(self, settings, store, application_factory):
        self.settings, self.store, self.application_factory = (
            settings,
            store,
            application_factory,
        )

    async def execute(self, job: str) -> None:
        """Never renew expired work or let duplicate messages reserve a second lease."""
        claim = await self.store.claim(job)
        if claim is None:
            return
        started = perf_counter()
        try:
            if claim.profile is None:
                raise AppError(
                    "INGEST_PROFILE_MISSING",
                    "旧任务缺少处理快照，请显式重新上传。",
                    409,
                )
            try:
                profile = IngestProfile.model_validate(claim.profile)
                options = profile.settings_for(self.settings)
                _, kind = validate_file(claim.filename, claim.content, options)
                if profile.source_type != kind:
                    raise AppError(
                        "INGEST_PROFILE_MISMATCH", "任务快照文件格式不同。", 409
                    )
            except ValueError:
                raise AppError(
                    "INGEST_PROFILE_INVALID", "任务配置快照格式无效。", 409
                ) from None
            limit = (
                self.settings.request_timeout_seconds
                + self.settings.call_timeout_seconds
                + 10
            )
            async with self.application_factory(options) as child:
                async with asyncio.timeout(limit):
                    document, _ = await child.ingest(
                        claim.user,
                        claim.filename,
                        claim.content,
                        job=(job, claim.fence),
                        knowledge_model=profile.knowledge_model,
                        knowledge_version=profile.knowledge_version,
                    )
            await self.store.finish(
                job, claim.fence, "completed", document=document["document_id"]
            )
            event(
                "ingest_job_finished",
                status="completed",
                latency_ms=round((perf_counter() - started) * 1000, 2),
            )
        except Exception as exc:
            # Exception strings and provider bodies are deliberately never persisted.
            code = exc.code if isinstance(exc, AppError) else "INGEST_FAILED"
            await self.store.finish(job, claim.fence, "failed", error=code)
            event(
                "ingest_job_finished",
                status="failed",
                code=code,
                latency_ms=round((perf_counter() - started) * 1000, 2),
            )
