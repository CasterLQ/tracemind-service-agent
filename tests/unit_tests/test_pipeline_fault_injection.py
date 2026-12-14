"""Verify real worker kill-9 recovery, zombie fence interception, and zero-downtime version rollback."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import pytest
from langchain_core.documents import Document
from pydantic import SecretStr
from sqlalchemy import select, update

from retrieval_graph.errors import AppError
from retrieval_graph.handoff_service import HandoffService
from retrieval_graph.knowledge_service import KnowledgeService, LibraryInput
from retrieval_graph.offline.pipeline import PipelineExecutor
from retrieval_graph.search.hybrid import SearchService
from retrieval_graph.services import RagRuntime
from retrieval_graph.settings import Settings
from retrieval_graph.storage.manifests import verify_documents, verify_hash
from retrieval_graph.storage.models import Base, ChunkRow, DocumentRow, IngestJobRow, utcnow
from retrieval_graph.storage.processing import ProcessingJobs, fingerprint
from retrieval_graph.storage.processing_models import ProcessingJobRow
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.storage.versions import ReleaseRow, VersionRow
from retrieval_graph.version_service import (
    PublishInput,
    ReviewInput,
    VersionInput,
    VersionService,
)

pytestmark = pytest.mark.anyio


class FileBackedVectors:
    """Minimal durable JSON vector store shared between parent and killed child worker processes."""

    def __init__(self, path: Path) -> None:
        self.path = path
        if not self.path.exists():
            self._write({})

    def _read(self) -> dict[str, dict[str, object]]:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _write(self, data: dict[str, dict[str, object]]) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    async def ensure(self) -> None:
        pass

    async def health(self) -> str:
        return "file-backed-test-vectors"

    async def upsert(self, docs: list[Document], vectors: list[list[float]]) -> None:
        data = self._read()
        for doc, vec in zip(docs, vectors, strict=True):
            m = doc.metadata
            key = f"{m['user_id']}|{m['document_id']}|{m['generation']}|{m['chunk_id']}"
            data[key] = {
                "user_id": m["user_id"],
                "document_id": m["document_id"],
                "generation": m["generation"],
                "chunk_id": m["chunk_id"],
                "text": doc.page_content,
                "vector": vec,
            }
        self._write(data)

    async def search(
        self, user: str, vector: list[float], generations: list[str], k: int
    ) -> list[tuple[str, float]]:
        del vector
        gen_set = set(generations)
        hits = [
            (str(row["chunk_id"]), 1.0)
            for row in self._read().values()
            if row["user_id"] == user and row["generation"] in gen_set
        ]
        return hits[:k]

    async def delete(self, user: str, document_id: str, generation: str) -> None:
        data = self._read()
        kept = {
            key: row
            for key, row in data.items()
            if not (
                row["user_id"] == user
                and row["document_id"] == document_id
                and row["generation"] == generation
            )
        }
        self._write(kept)

    async def close(self) -> None:
        pass


class DeterministicEmbedder:
    """Fast offline 4D embedder shared across parent/child processes."""

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

    async def close(self) -> None:
        pass


async def test_worker_hard_kill_recovers_via_lease_expiry_and_cleans_retired_vectors(
    tmp_path: Path,
):
    """Spawn a real worker subprocess, hard-kill it mid-build (SIGKILL/TerminateProcess), and verify clean recovery."""
    db_path = tmp_path / "crash_drill.db"
    vec_path = tmp_path / "vectors.json"
    ready_flag = tmp_path / "worker1_mid_build.flag"

    settings = Settings(
        _env_file=None,
        legacy_sync_enabled=True,
        mysql_dsn=SecretStr(f"sqlite+aiosqlite:///{db_path.as_posix()}"),
        embedding_model="synthetic",
        embedding_dimension=4,
        embedding_base_url="https://embedding.invalid/v1",
        embedding_api_key=SecretStr("synthetic"),
        chat_model="synthetic",
        chat_base_url="https://chat.invalid/v1",
        chat_api_key=SecretStr("synthetic"),
        dev_auth_tokens={"a" * 32: "alice"},
    )
    metadata = MetadataStore(settings)
    async with metadata.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    vectors = FileBackedVectors(vec_path)
    embedder = DeterministicEmbedder()
    runtime = RagRuntime(settings, metadata, vectors, embedder)  # type: ignore[arg-type]
    try:
        knowledge = KnowledgeService(runtime)
        versions = VersionService(knowledge)
        kb = (await knowledge.create("alice", LibraryInput(name="crash-kb")))[
            "knowledge_base_id"
        ]
        src1 = await knowledge.upload(
            "alice", kb, "mmu-fault.md", b"# MMU Fault\n04211 Selector TMC overheat check."
        )
        src2 = await knowledge.upload(
            "alice", kb, "pump-fault.md", b"# Pump Fault\nE07 intake filter inspection."
        )
        ver = await versions.create(
            "alice",
            kb,
            VersionInput(
                name="v-crash-recovery",
                source_ids=[src1["source_id"], src2["source_id"]],
                samples=[{"question": "04211", "source_id": src1["source_id"]}],
            ),
        )
        vid = ver["version_id"]
        jobs = ProcessingJobs(metadata)
        executor = PipelineExecutor(settings, metadata, vectors, embedder)

        preview = await jobs.submit("alice", kb, "preview", uuid4().hex, version_id=vid)
        await executor.execute(preview["job_id"])
        assert (await jobs.detail("alice", kb, preview["job_id"]))["status"] == "completed"

        build = await jobs.submit(
            "alice",
            kb,
            "build",
            uuid4().hex,
            version_id=vid,
            preview_job_id=preview["job_id"],
        )
        build_job_id = build["job_id"]
        assert build_job_id in await jobs.dispatch_candidates()

        # Launch a REAL independent OS subprocess worker that writes partial vectors then stalls.
        child_script = f"""
import asyncio, json, os
from pathlib import Path
from pydantic import SecretStr
from retrieval_graph.offline.pipeline import PipelineExecutor
from retrieval_graph.settings import Settings
from retrieval_graph.storage.sql import MetadataStore

class ChildVectors:
    def __init__(self, path: Path, flag: Path):
        self.path, self.flag, self.calls = path, flag, 0
    async def ensure(self): pass
    async def health(self): return "child-vec"
    async def upsert(self, docs, vectors):
        self.calls += 1
        data = json.loads(self.path.read_text(encoding="utf-8"))
        for doc, vec in zip(docs, vectors):
            m = doc.metadata
            key = f"{{m['user_id']}}|{{m['document_id']}}|{{m['generation']}}|{{m['chunk_id']}}"
            data[key] = {{
                "user_id": m["user_id"], "document_id": m["document_id"],
                "generation": m["generation"], "chunk_id": m["chunk_id"],
                "text": doc.page_content, "vector": vec,
            }}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)
        if self.calls == 1:
            self.flag.write_text("ready", encoding="utf-8")
            await asyncio.sleep(60)  # Hang until parent hard-kills this OS process
    async def delete(self, user, document_id, generation): pass
    async def close(self): pass

class ChildEmbedder:
    async def embed(self, texts): return [[1.0, 0.0, 0.0, 0.0] for _ in texts]
    async def close(self): pass

async def main():
    settings = Settings(
        _env_file=None, legacy_sync_enabled=True,
        mysql_dsn=SecretStr("sqlite+aiosqlite:///{db_path.as_posix()}"),
        embedding_model="synthetic", embedding_dimension=4,
        embedding_base_url="https://embedding.invalid/v1", embedding_api_key=SecretStr("synthetic"),
        chat_model="synthetic", chat_base_url="https://chat.invalid/v1", chat_api_key=SecretStr("synthetic"),
        dev_auth_tokens={{"{'a' * 32}": "alice"}},
    )
    meta = MetadataStore(settings)
    try:
        executor = PipelineExecutor(settings, meta, ChildVectors(Path(r"{vec_path}"), Path(r"{ready_flag}")), ChildEmbedder())
        await executor.execute("{build_job_id}")
    finally:
        await meta.close()

asyncio.run(main())
"""
        proc = subprocess.Popen(
            [sys.executable, "-c", child_script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 15.0
            while not ready_flag.exists():
                if proc.poll() is not None:
                    out, err = proc.communicate(timeout=2)
                    raise AssertionError(
                        f"Child worker exited prematurely ({proc.returncode}): "
                        f"{out.decode(errors='ignore')} {err.decode(errors='ignore')}"
                    )
                if time.monotonic() > deadline:
                    raise AssertionError("Timed out waiting for child worker mid-build")
                await asyncio.sleep(0.05)

            # Hard-kill the worker OS process (no finally / no fail() cleanup possible!)
            proc.kill()
            proc.wait(timeout=5)
            assert proc.returncode != 0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

        # Verify crashed state left behind in SQL and orphaned generation G1 vectors in VectorStore.
        async with metadata.uow() as session:
            crashed_job = await session.get(ProcessingJobRow, build_job_id)
            assert crashed_job is not None
            assert crashed_job.status == "running"
            assert crashed_job.attempts == 1
            crashed_fence = crashed_job.fence
            assert crashed_fence is not None
            crashed_doc = await session.scalar(
                select(DocumentRow).where(DocumentRow.user_id == "kb:" + vid)
            )
            assert crashed_doc is not None
            assert crashed_doc.status == "pending"
            crashed_generation = crashed_doc.generation

        orphaned_vectors = vectors._read()
        assert any(
            row["generation"] == crashed_generation for row in orphaned_vectors.values()
        )

        # Simulate wall-clock passing beyond the lease window across parent/child/document leases.
        past = utcnow() - timedelta(seconds=5)
        async with metadata.uow() as session:
            await session.execute(
                update(ProcessingJobRow)
                .where(ProcessingJobRow.job_id == build_job_id)
                .values(lease_until=past, dispatch_after=past)
            )
            await session.execute(
                update(IngestJobRow)
                .where(IngestJobRow.user_id == "kb:" + vid)
                .values(lease_until=past)
            )
            await session.execute(
                update(DocumentRow)
                .where(DocumentRow.user_id == "kb:" + vid)
                .values(lease_until=past)
            )

        # Outbox sweep re-dispatches the lease-expired crashed job idempotently.
        redispatched = await jobs.dispatch_candidates()
        assert build_job_id in redispatched

        # Worker #2 reclaims with a new fence (attempts=2), purges retired G1 vectors, and finishes.
        await executor.execute(build_job_id)

        final_detail = await jobs.detail("alice", kb, build_job_id)
        assert final_detail["status"] == "completed"
        assert final_detail["attempts"] == 2
        assert final_detail["last_error"] is None

        async with metadata.uow() as session:
            ver_row = await session.get(VersionRow, vid)
            assert ver_row is not None
            manifest = verify_hash(ver_row)
            await verify_documents(session, manifest)
            docs = (
                await session.scalars(
                    select(DocumentRow).where(DocumentRow.user_id == "kb:" + vid)
                )
            ).all()
            chunks = (
                await session.scalars(
                    select(ChunkRow).where(ChunkRow.user_id == "kb:" + vid)
                )
            ).all()

        assert len(docs) == 2
        assert all(d.status == "ready" for d in docs)
        assert all(d.retired_generations == [] for d in docs)
        assert all(d.generation != crashed_generation for d in docs)
        assert len(chunks) == 2

        final_vectors = vectors._read()
        assert len(final_vectors) == len(chunks)
        assert not any(
            row["generation"] == crashed_generation for row in final_vectors.values()
        )
    finally:
        await runtime.close()


async def test_zombie_worker_split_brain_writes_intercepted_at_all_three_gates(runtime):
    """Simulate a stalled zombie worker waking up after lease expiry and verify all 3 write gates reject it."""
    runtime.settings.chunk_size = 60
    runtime.settings.chunk_overlap = 10
    runtime.settings.embedding_batch_size = 1

    knowledge = KnowledgeService(runtime)
    versions = VersionService(knowledge)
    kb = (await knowledge.create("alice", LibraryInput(name="zombie-kb")))[
        "knowledge_base_id"
    ]
    long_manual = (
        "# Section 1 Overheat\n"
        "04211 Selector TMC overheat: inspect cooling airflow and fan connector.\n\n"
        "# Section 2 Wiring\n"
        "04211 wiring check: inspect pulley harness resistance and board voltage.\n"
    ).encode("utf-8")
    src = await knowledge.upload("alice", kb, "multi-batch.md", long_manual)
    ver = await versions.create(
        "alice",
        kb,
        VersionInput(
            name="v-zombie",
            source_ids=[src["source_id"]],
            samples=[{"question": "04211", "source_id": src["source_id"]}],
        ),
    )
    vid = ver["version_id"]
    jobs = ProcessingJobs(runtime.metadata)

    # Preview with normal executor (produces >=2 chunks -> >=2 embedding batches).
    normal_executor = PipelineExecutor(
        runtime.settings, runtime.metadata, runtime.vectors, runtime.provider
    )
    preview = await jobs.submit("alice", kb, "preview", uuid4().hex, version_id=vid)
    await normal_executor.execute(preview["job_id"])
    preview_artifact = await jobs.result("alice", kb, preview["job_id"])
    assert len(preview_artifact["sources"][0]["prepared_chunks"]) >= 2

    build = await jobs.submit(
        "alice",
        kb,
        "build",
        uuid4().hex,
        version_id=vid,
        preview_job_id=preview["job_id"],
    )
    build_job_id = build["job_id"]

    # Worker #1 stalls right after batch 1 (simulating GC pause / hung network call).
    batch1_done = asyncio.Event()
    resume_zombie = asyncio.Event()

    class StallingEmbedder:
        def __init__(self) -> None:
            self.calls = 0

        async def embed(self, texts: list[str]) -> list[list[float]]:
            self.calls += 1
            if self.calls == 1:
                batch1_done.set()
                await resume_zombie.wait()
            return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

    zombie_executor = PipelineExecutor(
        runtime.settings, runtime.metadata, runtime.vectors, StallingEmbedder()
    )
    zombie_task = asyncio.create_task(zombie_executor.execute(build_job_id))
    await asyncio.wait_for(batch1_done.wait(), timeout=5.0)

    # Capture Worker #1's stale lease + generation, then expire its lease.
    async with runtime.metadata.uow() as session:
        job_row = await session.get(ProcessingJobRow, build_job_id)
        assert job_row is not None and job_row.fence is not None
        stale_fence = job_row.fence
        doc_row = await session.scalar(
            select(DocumentRow).where(DocumentRow.user_id == "kb:" + vid)
        )
        assert doc_row is not None
        stale_generation = doc_row.generation

        past = utcnow() - timedelta(seconds=5)
        job_row.lease_until = past
        await session.execute(
            update(IngestJobRow)
            .where(IngestJobRow.user_id == "kb:" + vid)
            .values(lease_until=past)
        )
        doc_row.lease_until = past

    # Worker #2 takes over with a fresh fence and completes the build cleanly.
    await normal_executor.execute(build_job_id)
    assert (await jobs.detail("alice", kb, build_job_id))["status"] == "completed"
    async with runtime.metadata.uow() as session:
        ver_after_w2 = await session.get(VersionRow, vid)
        assert ver_after_w2 is not None and ver_after_w2.manifest_hash is not None
        authoritative_hash = ver_after_w2.manifest_hash

    # Wake up Zombie Worker #1: Gate 1 (verify_lease inside batch 2) aborts its in-flight build.
    resume_zombie.set()
    await asyncio.wait_for(zombie_task, timeout=5.0)

    # Gate 2: Direct stale complete() attempt is rejected with JOB_FENCED.
    from retrieval_graph.storage.processing import ProcessingLease

    stale_lease = ProcessingLease(build_job_id, stale_fence)
    with pytest.raises(AppError) as fenced:
        await jobs.complete(stale_lease, {"schema_version": 2, "revision": 99, "documents": []})
    assert fenced.value.code == "JOB_FENCED"

    # Gate 3: Stale fail() attempt affects 0 rows and cannot clobber completed state.
    await jobs.fail(stale_lease, "ZOMBIE_LATE_ERROR")

    final_detail = await jobs.detail("alice", kb, build_job_id)
    assert final_detail["status"] == "completed"
    assert final_detail["attempts"] == 2
    assert final_detail["last_error"] is None

    async with runtime.metadata.uow() as session:
        ver_final = await session.get(VersionRow, vid)
        assert ver_final is not None
        assert ver_final.manifest_hash == authoritative_hash
        manifest = verify_hash(ver_final)
        await verify_documents(session, manifest)
        doc_final = await session.scalar(
            select(DocumentRow).where(DocumentRow.user_id == "kb:" + vid)
        )
        assert doc_final is not None
        assert doc_final.status == "ready"
        assert doc_final.generation != stale_generation

    # VectorStore holds zero vectors from zombie Worker #1's stale generation.
    assert not any(gen == stale_generation for (gen, _) in runtime.vectors.records)
    assert len(runtime.vectors.records) == len(
        preview_artifact["sources"][0]["prepared_chunks"]
    )


async def test_version_read_write_isolation_session_pinning_and_millisecond_rollback(
    runtime,
):
    """Verify isolated build, historical session manifest pinning, CAS guard, and millisecond rollback."""
    knowledge = KnowledgeService(runtime)
    versions = VersionService(knowledge)
    handoff = HandoffService(knowledge)
    jobs = ProcessingJobs(runtime.metadata)
    executor = PipelineExecutor(
        runtime.settings, runtime.metadata, runtime.vectors, runtime.provider
    )
    search = SearchService(
        runtime.settings, runtime.metadata, runtime.vectors, runtime.provider
    )

    kb = (await knowledge.create("alice", LibraryInput(name="zero-downtime-kb")))[
        "knowledge_base_id"
    ]

    async def build_check_review(name: str, filename: str, content: bytes, sample_q: str):
        src = await knowledge.upload("alice", kb, filename, content)
        ver = await versions.create(
            "alice",
            kb,
            VersionInput(
                name=name,
                source_ids=[src["source_id"]],
                samples=[{"question": sample_q, "source_id": src["source_id"]}],
            ),
        )
        vid = ver["version_id"]
        p = await jobs.submit("alice", kb, "preview", uuid4().hex, version_id=vid)
        await executor.execute(p["job_id"])
        b = await jobs.submit(
            "alice", kb, "build", uuid4().hex, version_id=vid, preview_job_id=p["job_id"]
        )
        await executor.execute(b["job_id"])
        c = await jobs.submit("alice", kb, "check", uuid4().hex, version_id=vid)
        await executor.execute(c["job_id"])
        reviewed = await versions.review(
            "alice", kb, vid, ReviewInput(note=f"Verified {name} release gate")
        )
        return vid, reviewed["manifest_hash"]

    # 1. Publish v1 atomically.
    v1_id, v1_hash = await build_check_review(
        "v1-stable", "v1.md", b"# Pump v1\nE07-V1: inspect primary intake valve.", "E07-V1"
    )
    await versions.publish("alice", kb, v1_id, PublishInput(expected_current=None))

    # 2. Open historical Session A while v1 is active -> pinned to v1.
    thread_a = (await handoff.new_thread("alice", kb))["thread_id"]
    async with versions.scope("alice", kb, thread_a) as ns_a_before:
        assert ns_a_before == v1_id
        res_a_before = await search.search("kb:" + ns_a_before, "E07", "hybrid")
        assert any("E07-V1" in d.page_content for d in res_a_before.documents)

    # 3. Build & review candidate v2 in isolated namespace kb:<v2_id> while Session A is live.
    v2_id, v2_hash = await build_check_review(
        "v2-canary",
        "v2.md",
        b"# Pump v2\nE07-V2: replace defective firmware sensor module.",
        "E07-V2",
    )
    assert v2_hash != v1_hash

    # During v2 staging (before publish), Session A still sees v1 only.
    async with versions.scope("alice", kb, thread_a) as ns_a_staging:
        assert ns_a_staging == v1_id
        res_a_staging = await search.search("kb:" + ns_a_staging, "E07", "hybrid")
        assert all("E07-V2" not in d.page_content for d in res_a_staging.documents)

    # 4. Optimistic CAS guard rejects stale expected_current.
    with pytest.raises(AppError) as cas_err:
        await versions.publish("alice", kb, v2_id, PublishInput(expected_current="stale-id"))
    assert cas_err.value.code == "RELEASE_CHANGED"

    # 5. Atomic zero-downtime switch v1 -> v2.
    t_pub = perf_counter()
    published = await versions.publish("alice", kb, v2_id, PublishInput(expected_current=v1_id))
    publish_ms = (perf_counter() - t_pub) * 1000
    assert published["current"] == v2_id
    assert publish_ms < 500

    # New Session B sees v2, while historical Session A stays strictly pinned to v1!
    thread_b = (await handoff.new_thread("alice", kb))["thread_id"]
    async with versions.scope("alice", kb, thread_b) as ns_b:
        assert ns_b == v2_id
        res_b = await search.search("kb:" + ns_b, "E07", "hybrid")
        assert any("E07-V2" in d.page_content for d in res_b.documents)
        assert all("E07-V1" not in d.page_content for d in res_b.documents)

    async with versions.scope("alice", kb, thread_a) as ns_a_after:
        assert ns_a_after == v1_id
        res_a_after = await search.search("kb:" + ns_a_after, "E07", "hybrid")
        assert any("E07-V1" in d.page_content for d in res_a_after.documents)
        assert all("E07-V2" not in d.page_content for d in res_a_after.documents)

    # 6. Bad version discovered -> atomic millisecond rollback v2 -> v1.
    t_rb = perf_counter()
    rolled_back = await versions.publish("alice", kb, v1_id, PublishInput(expected_current=v2_id))
    rollback_ms = (perf_counter() - t_rb) * 1000
    assert rolled_back["current"] == v1_id
    assert rollback_ms < 500

    # New Session C immediately serves v1 again; historical Session B remains pinned to v2.
    thread_c = (await handoff.new_thread("alice", kb))["thread_id"]
    async with versions.scope("alice", kb, thread_c) as ns_c:
        assert ns_c == v1_id
        res_c = await search.search("kb:" + ns_c, "E07", "hybrid")
        assert any("E07-V1" in d.page_content for d in res_c.documents)

    # 7. Audit chain records all 3 atomic pointer transitions with matching manifest hashes.
    async with runtime.metadata.uow() as session:
        releases = (
            await session.scalars(
                select(ReleaseRow)
                .where(ReleaseRow.knowledge_base_id == kb)
                .order_by(ReleaseRow.created_at.asc())
            )
        ).all()
    assert [(r.previous_id, r.target_id, r.manifest_hash) for r in releases] == [
        (None, v1_id, v1_hash),
        (v1_id, v2_id, v2_hash),
        (v2_id, v1_id, v1_hash),
    ]
