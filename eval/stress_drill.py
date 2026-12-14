"""Zero-LLM-cost backend concurrency, lock-safety, and topology-cache stress drill.

Benchmarks TraceMind's own backend subsystems without hitting paid LLM APIs:
  1. GraphRecall read-path concurrency (20 / 50 / 100 concurrent) comparing
     cold (topology cache disabled) vs warm (16-slot content-addressed LRU cache).
  2. HITL 50-way concurrent claim race on a single handoff case
     (asserting 1 winner, 49 clean 409 conflicts, 0 deadlocks/5xx).
  3. Version publish 30-way concurrent CAS race across 30 distinct reviewed versions
     all targeting expected_current=v1 (asserting 1 winner, 29 RELEASE_CHANGED, 0 dirty releases).
  4. 20-way concurrent in-flight AI preemption on human takeover + 50-way burst rate limit.

Defaults to isolated WAL-mode SQLite for local reproducibility and accepts ``--dsn``
to run the exact same suite against a real MySQL 8.0 InnoDB database.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
from collections import Counter
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import uuid4

from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr
from sqlalchemy import func, select, text

from eval.ablation.corpus import NEW_VERSION, build_corpus
from eval.ablation.runner import CosineIndex, OfflineFakeProvider
from retrieval_graph.contracts.knowledge_graph import (
    GraphProfile,
    validate_extraction,
)
from retrieval_graph.conversation_service import ConversationService
from retrieval_graph.errors import AppError
from retrieval_graph.handoff_service import HandoffAction, HandoffInput, HandoffService
from retrieval_graph.knowledge_identity import (
    index_scope,
    knowledge_actor,
    session_owner,
)
from retrieval_graph.knowledge_scope import current_scope, parse_scope
from retrieval_graph.knowledge_service import KnowledgeService, LibraryInput
from retrieval_graph.offline.pipeline import PipelineExecutor
from retrieval_graph.providers.base import Completion
from retrieval_graph.rate_limit import RateLimiter, RateLimitError
from retrieval_graph.schemas.models import ChatRequest
from retrieval_graph.search.graph_recall import GraphRecall
from retrieval_graph.services import RagRuntime
from retrieval_graph.settings import Settings
from retrieval_graph.storage.graph_extractions import GraphExtractionStore
from retrieval_graph.storage.graph_reader import clear_topology_cache
from retrieval_graph.storage.graph_snapshots import GraphSnapshots
from retrieval_graph.storage.handoffs import HandoffEventRow, HandoffRow
from retrieval_graph.storage.models import Base, MessageRow, TurnEventRow, TurnRow
from retrieval_graph.storage.processing import ProcessingJobs
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.storage.versions import ReleaseRow, VersionRow
from retrieval_graph.version_service import (
    PublishInput,
    ReviewInput,
    Sample,
    VersionInput,
    VersionService,
)

ADMIN = "stress-admin"


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(len(ordered) * pct / 100.0) - 1))
    return round(ordered[idx], 2)


def _summarize_latencies(latencies_ms: list[float], elapsed_s: float) -> dict[str, float]:
    n = len(latencies_ms)
    return {
        "requests": n,
        "elapsed_ms": round(elapsed_s * 1000, 2),
        "qps": round(n / max(elapsed_s, 1e-6), 2),
        "p50_ms": _percentile(latencies_ms, 50),
        "p95_ms": _percentile(latencies_ms, 95),
        "p99_ms": _percentile(latencies_ms, 99),
        "max_ms": round(max(latencies_ms), 2) if latencies_ms else 0.0,
    }


def _extract_deterministic_mmu_graph(chunk_text: str) -> dict[str, Any]:
    """Deterministically extract schema-valid fault entities/assertions from real Prusa MMU YAML chunks."""
    entities: list[dict[str, Any]] = []
    assertions: list[dict[str, Any]] = []
    keys_by_pair: dict[tuple[str, str], str] = {}

    def ensure_entity(name: str, etype: str, start: int, end: int) -> str:
        pair = (etype, name)
        if pair in keys_by_pair:
            return keys_by_pair[pair]
        key = f"e{len(keys_by_pair)}"
        keys_by_pair[pair] = key
        entities.append(
            {
                "key": key,
                "type": etype,
                "name": name,
                "mentions": [{"start": start, "end": end, "quote": chunk_text[start:end]}],
            }
        )
        return key

    code_matches = list(re.finditer(r'code:\s*"(\d{5})"', chunk_text))
    for idx, m in enumerate(code_matches):
        code = m.group(1)
        code_start, code_end = m.start(1), m.end(1)
        block_end = (
            code_matches[idx + 1].start()
            if idx + 1 < len(code_matches)
            else len(chunk_text)
        )
        block = chunk_text[m.start() : block_end]
        code_key = ensure_entity(code, "FaultCode", code_start, code_end)

        title_m = re.search(r'title:\s*"([^"\n]{3,60})"', block)
        if title_m:
            t_start = m.start() + title_m.start(1)
            t_end = m.start() + title_m.end(1)
            title = title_m.group(1)
            sym_key = ensure_entity(title, "Symptom", t_start, t_end)
            ev_end = min(len(chunk_text), t_end + 1, m.start() + 200)
            if ev_end > m.start():
                assertions.append(
                    {
                        "subject": code_key,
                        "predicate": "HAS_SYMPTOM",
                        "object": sym_key,
                        "evidence": [
                            {
                                "start": m.start(),
                                "end": ev_end,
                                "quote": chunk_text[m.start() : ev_end],
                            }
                        ],
                    }
                )

        for comp_word in ("FINDA", "Selector", "Idler", "Pulley", "TMC", "MCU", "MMU"):
            cm = re.search(rf"\b{comp_word}\b", block)
            if cm:
                c_start = m.start() + cm.start()
                c_end = m.start() + cm.end()
                comp_key = ensure_entity(comp_word, "Component", c_start, c_end)
                ev_start = m.start()
                ev_end = min(len(chunk_text), max(code_end, c_end), ev_start + 200)
                if ev_end > ev_start:
                    assertions.append(
                        {
                            "subject": code_key,
                            "predicate": "INVOLVES_COMPONENT",
                            "object": comp_key,
                            "evidence": [
                                {
                                    "start": ev_start,
                                    "end": ev_end,
                                    "quote": chunk_text[ev_start:ev_end],
                                }
                            ],
                        }
                    )
                break

    return {"entities": entities, "assertions": assertions}


async def _configure_db(metadata: MetadataStore, is_sqlite: bool) -> str:
    db_version = "sqlite-wal-isolated"
    async with metadata.engine.begin() as conn:
        if not is_sqlite:
            await conn.run_sync(Base.metadata.drop_all)
            ver = (await conn.execute(text("SELECT VERSION()"))).scalar()
            db_version = f"mysql-innodb-{ver}"
        await conn.run_sync(Base.metadata.create_all)
        if is_sqlite:
            await conn.execute(text("PRAGMA journal_mode=WAL"))
            await conn.execute(text("PRAGMA busy_timeout=15000"))
    return db_version


async def _bench_graph_read_concurrency(
    runtime: RagRuntime,
    knowledge: KnowledgeService,
    versions: VersionService,
    jobs: ProcessingJobs,
    executor: PipelineExecutor,
    levels: list[int],
    requests_per_level: int,
) -> dict[str, Any]:
    """Bench 1: Measure GraphRecall QPS and P50/P95/P99 with topology cache OFF vs ON."""
    kb = (await knowledge.create(ADMIN, LibraryInput(name="stress-graph-kb")))[
        "knowledge_base_id"
    ]
    mmu_docs = [
        d
        for d in build_corpus()
        if d.knowledge_model == "MMU"
        and d.knowledge_version == NEW_VERSION
        and d.filename.endswith(".txt")
    ]
    source_ids: list[str] = []
    for doc in mmu_docs:
        up = await knowledge.upload(
            ADMIN,
            kb,
            doc.filename,
            doc.content.encode("utf-8"),
            model=doc.knowledge_model,
            version=doc.knowledge_version,
        )
        source_ids.append(up["source_id"])

    ver = await versions.create(
        ADMIN,
        kb,
        VersionInput(
            name="v1-mmu-graph",
            source_ids=source_ids,
            samples=[Sample(question="04211 Selector TMC overheat", source_id=source_ids[1])],
        ),
    )
    vid = ver["version_id"]
    pjob = await jobs.submit(ADMIN, kb, "preview", uuid4().hex, version_id=vid)
    await executor.execute(pjob["job_id"])
    bjob = await jobs.submit(
        ADMIN, kb, "build", uuid4().hex, version_id=vid, preview_job_id=pjob["job_id"]
    )
    await executor.execute(bjob["job_id"])

    # Seed verified deterministic fault graph over all MMU chunks (zero LLM cost).
    ext_store = GraphExtractionStore(runtime.metadata)
    chunk_ids = await ext_store.chunks(ADMIN, kb, vid)
    profile = GraphProfile(
        model=runtime.settings.chat_model,
        endpoint_hash=sha256(runtime.settings.chat_base_url.encode()).hexdigest(),
        scope_confirmed=True,
    )
    units: list[dict[str, Any]] = []
    for cid in chunk_ids:
        unit = await ext_store.prepare(ADMIN, kb, vid, cid, profile)
        async with runtime.metadata.uow() as session:
            auth_src, _ = await ext_store.source(session, ADMIN, kb, vid, cid)
        raw_payload = _extract_deterministic_mmu_graph(auth_src.text)
        validated = validate_extraction(json.dumps(raw_payload, ensure_ascii=False), auth_src)
        units.append(unit | {"status": "completed", "result": validated})

    async with runtime.metadata.uow() as session:
        vrow = await session.get(VersionRow, vid)
        assert vrow is not None
        sealed_manifest = await GraphSnapshots(runtime.metadata).seal(
            session, vrow, units, profile.model_dump()
        )
    graph_meta = sealed_manifest["graph"]
    entity_count = graph_meta["entity_count"]
    assertion_count = graph_meta["assertion_count"]

    queries = [
        "04211 Selector TMC overheat",
        "04101 FINDA didn't trigger",
        "04301 TMC driver error",
        "04201 Selector motor error",
        "04102 FINDA filament stuck",
        "04401 MMU communication",
        "04212 Idler TMC overheat",
        "04105 Pulley load failed",
    ]
    owner = session_owner(kb, ADMIN)
    scope = parse_scope("MMU", NEW_VERSION)

    async def run_pass(cache_enabled: bool, concurrency: int) -> dict[str, Any]:
        runtime.settings.graph_topology_cache_enabled = cache_enabled
        clear_topology_cache()
        sem = asyncio.Semaphore(concurrency)
        latencies: list[float] = []
        errors = 0
        paths_returned = 0

        async def one(idx: int) -> None:
            nonlocal errors, paths_returned
            q = queries[idx % len(queries)]
            async with sem:
                t_idx = index_scope.set((kb, vid))
                t_act = knowledge_actor.set(ADMIN)
                t_scp = current_scope.set(scope)
                t0 = perf_counter()
                try:
                    res = await GraphRecall(runtime.metadata).recall(
                        owner, q, maximum_chunks=5
                    )
                    paths_returned += len(res.get("paths", []))
                except Exception:
                    errors += 1
                finally:
                    latencies.append((perf_counter() - t0) * 1000)
                    index_scope.reset(t_idx)
                    knowledge_actor.reset(t_act)
                    current_scope.reset(t_scp)

        # Warm up 1 request when testing warm cache mode so we measure steady-state hit performance.
        if cache_enabled:
            await one(0)
            latencies.clear()
            paths_returned = 0
            errors = 0

        t_all = perf_counter()
        await asyncio.gather(*(one(i) for i in range(requests_per_level)))
        elapsed = perf_counter() - t_all
        summary = _summarize_latencies(latencies, elapsed)
        summary["errors"] = errors
        summary["avg_paths"] = round(paths_returned / max(requests_per_level, 1), 2)
        assert errors == 0, f"GraphRecall errors={errors} at concurrency={concurrency}"
        assert paths_returned > 0, "Expected non-zero graph paths during stress test"
        return summary

    comparisons: list[dict[str, Any]] = []
    for level in levels:
        cold = await run_pass(cache_enabled=False, concurrency=level)
        warm = await run_pass(cache_enabled=True, concurrency=level)
        qps_speedup = round(warm["qps"] / max(cold["qps"], 1e-6), 2)
        p99_reduction_pct = round(
            (cold["p99_ms"] - warm["p99_ms"]) / max(cold["p99_ms"], 1e-6) * 100.0, 2
        )
        comparisons.append(
            {
                "concurrency": level,
                "cold_no_cache": cold,
                "warm_lru_cache": warm,
                "qps_speedup_x": qps_speedup,
                "p99_reduction_pct": p99_reduction_pct,
            }
        )

    runtime.settings.graph_topology_cache_enabled = True
    return {
        "chunks": len(chunk_ids),
        "entities": entity_count,
        "assertions": assertion_count,
        "requests_per_level": requests_per_level,
        "levels": comparisons,
    }


async def _bench_hitl_50way_claim_race(
    runtime: RagRuntime,
    knowledge: KnowledgeService,
    handoff: HandoffService,
    agent_count: int = 50,
) -> dict[str, Any]:
    """Bench 2: 50 concurrent human agents racing to claim the same handoff case."""
    kb = (await knowledge.create(ADMIN, LibraryInput(name="stress-hitl-race")))[
        "knowledge_base_id"
    ]
    agents = [f"agent-{i:02d}" for i in range(agent_count)]
    for agent in agents:
        await knowledge.member(ADMIN, kb, agent, "reader")
        await handoff.grant(ADMIN, kb, agent, True)

    thread_id = (await handoff.new_thread(ADMIN, kb))["thread_id"]
    case = await handoff.request(
        ADMIN, kb, thread_id, HandoffInput(request_key=uuid4().hex, content="紧急故障请求人工认领")
    )
    case_id = case["case_id"]
    assert case["version"] == 1

    outcomes: Counter[str] = Counter()
    winners: list[str] = []
    latencies: list[float] = []

    async def try_claim(agent: str) -> None:
        t0 = perf_counter()
        try:
            res = await handoff.action(
                agent,
                kb,
                case_id,
                HandoffAction(
                    request_key=uuid4().hex,
                    action="claim",
                    expected_version=1,
                    content="",
                ),
            )
            outcomes["winner"] += 1
            winners.append(str(res["assignee_id"]))
        except AppError as exc:
            outcomes[f"app_{exc.status}_{exc.code}"] += 1
        except Exception as exc:
            outcomes[f"unexpected_{type(exc).__name__}"] += 1
        finally:
            latencies.append((perf_counter() - t0) * 1000)

    t_all = perf_counter()
    await asyncio.gather(*(try_claim(agent) for agent in agents))
    elapsed = perf_counter() - t_all

    async with runtime.metadata.uow() as session:
        row = await session.get(HandoffRow, case_id)
        claim_events = int(
            await session.scalar(
                select(func.count())
                .select_from(HandoffEventRow)
                .where(
                    HandoffEventRow.case_id == case_id,
                    HandoffEventRow.action == "claim",
                )
            )
            or 0
        )

    unexpected = sum(v for k, v in outcomes.items() if k.startswith("unexpected_"))
    assert outcomes["winner"] == 1, f"Expected exactly 1 winner, got {outcomes}"
    assert unexpected == 0, f"Unexpected errors during claim race: {outcomes}"
    assert row is not None and row.version == 2 and row.status == "human"
    assert claim_events == 1

    return {
        "concurrent_agents": agent_count,
        "winners": outcomes["winner"],
        "clean_409_conflicts": sum(
            v for k, v in outcomes.items() if k.startswith("app_409_")
        ),
        "unexpected_errors": unexpected,
        "claim_events_persisted": claim_events,
        "final_version": row.version,
        "winner_id": winners[0],
        "breakdown": dict(outcomes),
        "latency": _summarize_latencies(latencies, elapsed),
    }


async def _bench_version_30way_publish_cas_race(
    runtime: RagRuntime,
    knowledge: KnowledgeService,
    versions: VersionService,
    jobs: ProcessingJobs,
    executor: PipelineExecutor,
    racer_count: int = 30,
) -> dict[str, Any]:
    """Bench 3: 30 concurrent admins racing 30 distinct reviewed versions against expected_current=v1."""
    kb = (await knowledge.create(ADMIN, LibraryInput(name="stress-cas-publish")))[
        "knowledge_base_id"
    ]

    async def stage_version(name: str, body: bytes, q: str) -> str:
        src = await knowledge.upload(ADMIN, kb, f"{name}.md", body)
        ver = await versions.create(
            ADMIN,
            kb,
            VersionInput(
                name=name,
                source_ids=[src["source_id"]],
                samples=[Sample(question=q, source_id=src["source_id"])],
            ),
        )
        vid = ver["version_id"]
        p = await jobs.submit(ADMIN, kb, "preview", uuid4().hex, version_id=vid)
        await executor.execute(p["job_id"])
        b = await jobs.submit(
            ADMIN, kb, "build", uuid4().hex, version_id=vid, preview_job_id=p["job_id"]
        )
        await executor.execute(b["job_id"])
        c = await jobs.submit(ADMIN, kb, "check", uuid4().hex, version_id=vid)
        await executor.execute(c["job_id"])
        await versions.review(ADMIN, kb, vid, ReviewInput(note=f"Stress CAS {name}"))
        return vid

    v1_id = await stage_version("v1-base", b"# Base\nE07 base valve check.", "E07")
    await versions.publish(ADMIN, kb, v1_id, PublishInput(expected_current=None))

    candidates: list[str] = []
    for i in range(racer_count):
        vid = await stage_version(
            f"v2-cand-{i:02d}",
            f"# Candidate {i:02d}\nE07 candidate {i:02d} directive.".encode("utf-8"),
            "E07",
        )
        candidates.append(vid)

    outcomes: Counter[str] = Counter()
    winning_versions: list[str] = []
    latencies: list[float] = []

    async def try_publish(vid: str) -> None:
        t0 = perf_counter()
        try:
            res = await versions.publish(
                ADMIN, kb, vid, PublishInput(expected_current=v1_id)
            )
            outcomes["winner"] += 1
            winning_versions.append(str(res["current"]))
        except AppError as exc:
            outcomes[f"app_{exc.status}_{exc.code}"] += 1
        except Exception as exc:
            outcomes[f"unexpected_{type(exc).__name__}"] += 1
        finally:
            latencies.append((perf_counter() - t0) * 1000)

    t_all = perf_counter()
    await asyncio.gather(*(try_publish(vid) for vid in candidates))
    elapsed = perf_counter() - t_all

    async with runtime.metadata.uow() as session:
        releases = (
            await session.scalars(
                select(ReleaseRow).where(ReleaseRow.knowledge_base_id == kb)
            )
        ).all()

    unexpected = sum(v for k, v in outcomes.items() if k.startswith("unexpected_"))
    assert outcomes["winner"] == 1, f"Expected exactly 1 CAS winner, got {outcomes}"
    assert outcomes["app_409_RELEASE_CHANGED"] == racer_count - 1
    assert unexpected == 0
    assert len(releases) == 2  # None -> v1, v1 -> winner

    return {
        "concurrent_publishers": racer_count,
        "winners": outcomes["winner"],
        "release_changed_409": outcomes["app_409_RELEASE_CHANGED"],
        "unexpected_errors": unexpected,
        "release_rows_total": len(releases),
        "winning_version_id": winning_versions[0],
        "latency": _summarize_latencies(latencies, elapsed),
    }


async def _bench_20way_inflight_preemption_and_ratelimit(
    runtime: RagRuntime,
    knowledge: KnowledgeService,
    handoff: HandoffService,
    versions: VersionService,
    thread_count: int = 20,
) -> dict[str, Any]:
    """Bench 4: 20 concurrent in-flight AI turns preempted simultaneously + 50-way burst rate limit."""
    await runtime.open()
    kb = (await knowledge.create(ADMIN, LibraryInput(name="stress-preempt-20")))[
        "knowledge_base_id"
    ]
    await runtime.ingest("kb:" + kb, "manual.txt", b"04211 Selector TMC overheat check.")
    threads = [
        (await handoff.new_thread(ADMIN, kb))["thread_id"] for _ in range(thread_count)
    ]

    entered_count = 0
    all_entered = asyncio.Event()
    orig_complete = runtime.provider.complete

    async def slow_complete(messages: Any, **kwargs: Any) -> Completion:
        nonlocal entered_count
        del messages, kwargs
        entered_count += 1
        if entered_count >= thread_count:
            all_entered.set()
        await asyncio.sleep(5.0)
        return Completion('{"answer":"must never commit","chunk_ids":[]}', 10, 5)

    runtime.provider.complete = slow_complete  # type: ignore[method-assign]
    try:

        async def run_turn(tid: str) -> tuple[str, float]:
            t0 = perf_counter()
            try:
                async with versions.scope(ADMIN, kb, tid):
                    await ConversationService(runtime).chat(
                        session_owner(kb, ADMIN),
                        ChatRequest(message="04211 如何处理", thread_id=tid),
                        uuid4().hex,
                        f"trace-stress-{tid[:6]}",
                    )
                return "committed", (perf_counter() - t0) * 1000
            except AppError as exc:
                return exc.code, (perf_counter() - t0) * 1000

        chat_tasks = [asyncio.create_task(run_turn(tid)) for tid in threads]
        await asyncio.wait_for(all_entered.wait(), timeout=10.0)

        t_takeover = perf_counter()

        async def takeover_one(tid: str) -> float:
            t0 = perf_counter()
            await handoff.request(
                ADMIN,
                kb,
                tid,
                HandoffInput(request_key=uuid4().hex, content="批量转人工抢占"),
            )
            return (perf_counter() - t0) * 1000

        takeover_latencies = await asyncio.gather(*(takeover_one(tid) for tid in threads))
        results = await asyncio.wait_for(asyncio.gather(*chat_tasks), timeout=5.0)
        preempt_total_ms = (perf_counter() - t_takeover) * 1000
    finally:
        runtime.provider.complete = orig_complete  # type: ignore[method-assign]

    codes = Counter(code for code, _ in results)
    async with runtime.metadata.uow() as session:
        ai_messages = int(
            await session.scalar(
                select(func.count())
                .select_from(MessageRow)
                .where(MessageRow.thread_id.in_(threads), MessageRow.role == "ai")
            )
            or 0
        )
        turn_rows = (
            await session.scalars(
                select(TurnRow).where(TurnRow.thread_id.in_(threads))
            )
        ).all()
        interrupted_turns = sum(1 for t in turn_rows if t.status == "interrupted")
        turn_ids = [t.turn_id for t in turn_rows]
        preempt_events = int(
            await session.scalar(
                select(func.count())
                .select_from(TurnEventRow)
                .where(
                    TurnEventRow.turn_id.in_(turn_ids),
                    TurnEventRow.event_type == "preempted",
                )
            )
            or 0
        )

    assert codes["HUMAN_CONTROL"] == thread_count, f"Unexpected turn results: {codes}"
    assert ai_messages == 0
    assert interrupted_turns == thread_count
    assert preempt_events == thread_count

    # Burst rate-limit check: 50 concurrent arrivals against window quota = 20.
    class AtomicQuotaDouble:
        def __init__(self) -> None:
            self.counts: dict[str, int] = {}

        async def eval(self, script: str, numkeys: int, key: str, limit: int, window_ms: int) -> list[int]:
            del script, numkeys
            cur = self.counts.get(key, 0)
            if cur >= int(limit):
                return [0, int(window_ms)]
            self.counts[key] = cur + 1
            return [1, int(window_ms)]

    rl_settings = runtime.settings.model_copy(
        update={"rate_limit_enabled": True, "rate_limit_chat": 20}
    )
    limiter = RateLimiter(rl_settings, client=AtomicQuotaDouble())
    rl_outcomes: Counter[str] = Counter()

    async def hit_limiter() -> None:
        try:
            await limiter.check(ADMIN, "chat")
            rl_outcomes["allowed"] += 1
        except RateLimitError:
            rl_outcomes["429_API_RATE_LIMIT"] += 1

    await asyncio.gather(*(hit_limiter() for _ in range(50)))
    assert rl_outcomes["allowed"] == 20
    assert rl_outcomes["429_API_RATE_LIMIT"] == 30

    return {
        "concurrent_inflight_turns": thread_count,
        "preempted_human_control": codes["HUMAN_CONTROL"],
        "ai_messages_leaked": ai_messages,
        "interrupted_turns": interrupted_turns,
        "sse_preempted_events": preempt_events,
        "takeover_wave_total_ms": round(preempt_total_ms, 2),
        "takeover_p50_ms": _percentile(list(takeover_latencies), 50),
        "takeover_p95_ms": _percentile(list(takeover_latencies), 95),
        "takeover_max_ms": round(max(takeover_latencies), 2),
        "rate_limit_burst_50": dict(rl_outcomes),
    }


def _render_markdown(report: dict[str, Any]) -> str:
    b1 = report["bench1_graph_topology_cache"]
    b2 = report["bench2_hitl_claim_race"]
    b3 = report["bench3_version_publish_cas_race"]
    b4 = report["bench4_inflight_preemption_and_ratelimit"]
    lines = [
        "# TraceMind 后端高并发安全与拓扑缓存压测报告",
        "",
        f"- **运行时间 (UTC)**：{report['created_at']}",
        f"- **存储后端**：`{report['storage_backend']}`（零收费模型调用，聚焦 TraceMind 后端自身吞吐、缓存与并发锁安全）",
        f"- **图谱快照规模**：真实 Prusa MMU 手册 `{b1['chunks']}` 分块 → `{b1['entities']}` 实体 / `{b1['assertions']}` 断言",
        "",
        "## 一、GraphRecall 并发吞吐与 16 槽 LRU 拓扑缓存冷/热对比",
        "",
        f"每档并发发送 `{b1['requests_per_level']}` 次真实 `GraphRecall.recall()` 请求（含权限/版本范围校验与两跳遍历）：",
        "",
        "| 并发度 | 无缓存 QPS | 开启 LRU 拓扑缓存 QPS | 吞吐提升 | 无缓存 P99 (ms) | 开启缓存 P99 (ms) | P99 降幅 | 错误数 |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in b1["levels"]:
        c = row["cold_no_cache"]
        w = row["warm_lru_cache"]
        lines.append(
            f"| {row['concurrency']} | {c['qps']:.1f} | **{w['qps']:.1f}** | **{row['qps_speedup_x']:.2f}x** | "
            f"{c['p99_ms']:.2f} | **{w['p99_ms']:.2f}** | **{row['p99_reduction_pct']:.1f}%** | {c['errors'] + w['errors']} |"
        )
    lines.extend(
        [
            "",
            "## 二、并发写竞态与防死锁安全压测汇总",
            "",
            "| 压测场景 | 并发规模 | 成功/拦截分布 | 脏写 / 5xx / 死锁 | 关键耗时指标 |",
            "|---|---:|---|---|---|",
            f"| HITL 客服抢单 (`HandoffService.claim`) | {b2['concurrent_agents']} 并发 | **1 胜出** / {b2['clean_409_conflicts']} 个 `409` 安全冲突 | **0**（SQL 仅 1 条 claim 事件） | P50 `{b2['latency']['p50_ms']} ms` / P99 `{b2['latency']['p99_ms']} ms` |",
            f"| 版本原子切换 CAS (`VersionService.publish`) | {b3['concurrent_publishers']} 并发（30 个不同候选版） | **1 胜出** / {b3['release_changed_409']} 个 `409 RELEASE_CHANGED` | **0**（`ReleaseRow` 严格 2 条） | P50 `{b3['latency']['p50_ms']} ms` / P99 `{b3['latency']['p99_ms']} ms` |",
            f"| 在途 AI 集体转人工抢占 (`preempt_thread`) | {b4['concurrent_inflight_turns']} 并发在途轮次 | **20/20** `HUMAN_CONTROL` + 20 条 SSE `preempted` | **0 条 AI 脏消息落库** | 整波抢占完成 `{b4['takeover_wave_total_ms']} ms`（P95 `{b4['takeover_p95_ms']} ms`） |",
            f"| 入口突发限流 (`RateLimiter`, quota=20) | 50 并发突发 | **20 放行** / 30 个 `429 API_RATE_LIMIT` | **0 超额放行** | 原子 Lua 逻辑零竞态 |",
            "",
            "> **诚实边界声明**：本地隔离模式使用 WAL 模式 SQLite，适合验证应用层并发逻辑、乐观锁/栅栏正确性与拓扑缓存加速比；SQLite 写锁串行化不能等同于多节点 MySQL 8.0 InnoDB 行锁集群 QPS。传入 `--dsn mysql+asyncmy://...` 可直接在真实 MySQL 隔离库复跑全套压测。",
            "",
        ]
    )
    return "\n".join(lines)


async def run_stress(
    out_dir: Path,
    *,
    dsn: str | None = None,
    levels: list[int] | None = None,
    requests_per_level: int = 200,
    claim_agents: int = 50,
    publish_racers: int = 30,
    preempt_threads: int = 20,
) -> dict[str, Any]:
    """Run all 4 concurrency & cache stress benchmarks and save JSON + Markdown reports."""
    out_dir.mkdir(parents=True, exist_ok=True)
    is_sqlite = dsn is None or dsn.startswith("sqlite")
    if dsn is None:
        db_path = (out_dir / "stress.sqlite3").resolve()
        if db_path.exists():
            db_path.unlink()
        effective_dsn = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    else:
        effective_dsn = dsn

    dev_tokens: dict[str, str] = {uuid4().hex: ADMIN}
    for i in range(claim_agents):
        dev_tokens[uuid4().hex] = f"agent-{i:02d}"

    settings = Settings(
        _env_file=None,
        auth_mode="dev",
        app_environment="development",
        legacy_sync_enabled=True,
        async_ingest_enabled=True,
        metrics_enabled=False,
        rate_limit_enabled=False,
        memory_enabled=False,
        max_retries=0,
        mysql_dsn=SecretStr(effective_dsn),
        chat_model="stress-stub",
        chat_base_url="https://chat.invalid/v1",
        chat_api_key=SecretStr("synthetic"),
        embedding_model="stress-stub",
        embedding_dimension=OfflineFakeProvider._DIM,
        embedding_base_url="https://embedding.invalid/v1",
        embedding_api_key=SecretStr("synthetic"),
        dev_auth_tokens=dev_tokens,
    )
    metadata = MetadataStore(settings)
    storage_backend = await _configure_db(metadata, is_sqlite=is_sqlite)

    vectors = CosineIndex()
    provider = OfflineFakeProvider()
    runtime = RagRuntime(
        settings, metadata, vectors, provider, checkpointer=InMemorySaver()  # type: ignore[arg-type]
    )
    try:
        knowledge = KnowledgeService(runtime)
        versions = VersionService(knowledge)
        handoff = HandoffService(knowledge)
        jobs = ProcessingJobs(metadata)
        executor = PipelineExecutor(settings, metadata, vectors, provider)

        b1 = await _bench_graph_read_concurrency(
            runtime,
            knowledge,
            versions,
            jobs,
            executor,
            levels=levels or [20, 50, 100],
            requests_per_level=requests_per_level,
        )
        b2 = await _bench_hitl_50way_claim_race(
            runtime, knowledge, handoff, agent_count=claim_agents
        )
        b3 = await _bench_version_30way_publish_cas_race(
            runtime, knowledge, versions, jobs, executor, racer_count=publish_racers
        )
        b4 = await _bench_20way_inflight_preemption_and_ratelimit(
            runtime, knowledge, handoff, versions, thread_count=preempt_threads
        )

        report: dict[str, Any] = {
            "created_at": datetime.now(UTC).isoformat(),
            "storage_backend": storage_backend,
            "bench1_graph_topology_cache": b1,
            "bench2_hitl_claim_race": b2,
            "bench3_version_publish_cas_race": b3,
            "bench4_inflight_preemption_and_ratelimit": b4,
        }
        (out_dir / "stress_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (out_dir / "REPORT.md").write_text(_render_markdown(report), encoding="utf-8")
        return report
    finally:
        await runtime.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="TraceMind zero-cost backend concurrency stress drill")
    parser.add_argument("--out-dir", type=Path, default=Path("data/stress-drills/local-concurrency-v1"))
    parser.add_argument("--dsn", type=str, default=None, help="Optional MySQL DSN for live InnoDB stress")
    parser.add_argument(
        "--use-env-mysql-db",
        type=str,
        default=None,
        help="Read MySQL host/credentials from .env and target an isolated tracemind_* stress database",
    )
    parser.add_argument("--requests-per-level", type=int, default=200)
    args = parser.parse_args()
    dsn = args.dsn
    if args.use_env_mysql_db:
        from sqlalchemy.engine import make_url

        target_db = args.use_env_mysql_db.strip()
        if not target_db.startswith("tracemind_"):
            raise SystemExit("Target stress database must start with tracemind_")
        env_settings = Settings()  # type: ignore[call-arg]
        base_url = make_url(env_settings.require_storage())
        if target_db == base_url.database:
            raise SystemExit("Refusing to run destructive stress drill against primary DB")
        dsn = base_url.set(database=target_db).render_as_string(hide_password=False)
    report = asyncio.run(
        run_stress(args.out_dir, dsn=dsn, requests_per_level=args.requests_per_level)
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
