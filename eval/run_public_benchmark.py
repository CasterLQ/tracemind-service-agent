"""Evaluate 25 source-pinned public questions without inventing semantic labels."""

import argparse
import asyncio
import hashlib
import json
import re
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import uuid4


def dataset() -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate packaged excerpts against their committed manifest."""
    root = Path(__file__).parent
    questions = json.loads((root / "public_questions.json").read_text(encoding="utf-8"))
    sources = json.loads((root / "public_sources.json").read_text(encoding="utf-8"))
    assert len(questions["questions"]) == 25
    assert len({q["id"] for q in questions["questions"]}) == 25
    for source in sources["sources"]:
        assert (
            hashlib.sha256(
                (root / "public_corpus" / source["filename"]).read_bytes()
            ).hexdigest()
            == source["corpus_sha256"]
        )
    return questions, sources


async def run(folder: Path) -> None:
    """Use isolated test SQL ownership and a random collection, then clean exactly those."""
    import httpx
    from alembic import command
    from alembic.config import Config
    from pydantic import SecretStr
    from sqlalchemy import delete, select
    from sqlalchemy.engine import make_url

    from retrieval_graph.api.app import create_app
    from retrieval_graph.providers.compatible import CompatibleProvider
    from retrieval_graph.providers.observations import current_observations
    from retrieval_graph.services import RagRuntime
    from retrieval_graph.settings import Settings
    from retrieval_graph.storage.milvus import MilvusStore
    from retrieval_graph.storage.models import (
        ChunkRow,
        ConversationRow,
        DocumentRow,
        MessageRow,
        TurnEventRow,
        TurnRow,
    )
    from retrieval_graph.storage.sql import MetadataStore

    questions, sources = dataset()
    folder = folder.resolve()
    assert folder.is_relative_to(Path("private-evidence").resolve())
    folder.mkdir(parents=True, exist_ok=False)
    suffix = uuid4().hex[:12]
    user, other = "public_eval_" + suffix, "public_eval_other_" + suffix
    token, other_token = uuid4().hex, uuid4().hex
    base = Settings()
    options = base.model_copy(
        update={
            "mysql_dsn": SecretStr(
                make_url(base.require_storage())
                .set(database="tracemind_rag_test")
                .render_as_string(hide_password=False)
            ),
            "milvus_collection": "tracemind_public_" + suffix,
            "dev_auth_tokens": {token: user, other_token: other},
            "agent_policy": "adaptive",
            "agent_max_chat_calls": 6,
            "max_retries": 0,
            "chunk_strategy": "structure",
            "chunk_size": 1000,
            "chunk_overlap": 150,
            "metrics_enabled": False,
            "observability_enabled": False,
            "support_agent_enabled": False,
            "async_ingest_enabled": False,
            "memory_enabled": False,
            "rate_limit_enabled": False,
            "mcp_read_enabled": False,
        }
    )
    observations: list[dict[str, Any]] = []

    class BoundedProvider(CompatibleProvider):
        counts = {"chat": 0, "embedding": 0}

        async def _send(
            self, kind: str, url: str, key: str, payload: dict[str, Any]
        ) -> Any:
            if self.counts[kind] >= {"chat": 150, "embedding": 45}[kind]:
                raise RuntimeError("PUBLIC_EVAL_CALL_BUDGET")
            self.counts[kind] += 1
            return await super()._send(kind, url, key, payload)

    runtime = RagRuntime(
        options, MetadataStore(options), MilvusStore(options), BoundedProvider(options)
    )
    # Alembic reuses this private test connection; never selects or migrates main SQL.
    async with runtime.metadata.engine.begin() as connection:

        def migrate(sync: Any) -> None:
            config = Config("alembic.ini")
            config.attributes["connection"] = sync
            command.upgrade(config, "head")

        await connection.run_sync(migrate)
    app = create_app(options, runtime)
    environment_hash = hashlib.sha256(Path(".env").read_bytes()).hexdigest()
    report: dict[str, Any] = {
        "status": "running",
        "scope": "official public Redis configuration excerpts; not customer acceptance",
        "policy": "adaptive-v1",
        "retrieval_mode": "dense",
        "semantic_correctness": None,
        "claim_support_rate": None,
        "semantic_refusal_rate": None,
        "human_review": "pending",
        "gold_status": questions["gold_status"],
    }
    results: list[dict[str, Any]] = []
    owned_threads: set[str] = set()
    observation_token = current_observations.set(observations)
    try:
        async with asyncio.timeout(900), app.router.lifespan_context(app):
            for source in sources["sources"]:
                await runtime.ingest(
                    user,
                    source["filename"],
                    (
                        Path(__file__).parent / "public_corpus" / source["filename"]
                    ).read_bytes(),
                    knowledge_model=source["knowledge_model"],
                    knowledge_version=source["knowledge_version"],
                )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://public-eval",
                headers={"Authorization": "Bearer " + token},
                timeout=150,
            ) as client:
                incomplete = await client.post(
                    "/api/chat",
                    json={"message": "配置值是什么？", "knowledge_model": "redis"},
                )
                assert incomplete.status_code == 422
                report["partial_scope_status"] = incomplete.status_code
                for question in questions["questions"]:
                    started = perf_counter()
                    before = len(observations)
                    response = await client.post(
                        "/api/chat",
                        headers={"Idempotency-Key": uuid4().hex},
                        json={
                            "message": question["question"],
                            "memory_enabled": False,
                            "knowledge_model": question["knowledge_model"],
                            "knowledge_version": question["knowledge_version"],
                        },
                    )
                    row: dict[str, Any] = {
                        "id": question["id"],
                        "question": question["question"],
                        "kind": question["kind"],
                        "expected_fragments": question["expected_fragments"],
                        "expected_source": question["expected_source"],
                        "http_status": response.status_code,
                        "latency_seconds": round(perf_counter() - started, 3),
                        "attempts": observations[before:],
                        "human_review": {
                            "correct_answer": None,
                            "all_claims_supported": None,
                            "correct_refusal": None,
                        },
                    }
                    if response.status_code == 200:
                        answer = response.json()
                        owned_threads.add(answer["thread_id"])
                        row["answer"] = answer
                        row["scope_correct"] = all(
                            c.get("knowledge_model") == question["knowledge_model"]
                            and c.get("knowledge_version")
                            == question["knowledge_version"]
                            for c in answer["citations"]
                        )
                        assert row["scope_correct"], "CROSS_SCOPE_CITATION"
                        row["expected_source_hit"] = (
                            any(
                                c["filename"] == question["expected_source"]
                                for c in answer["citations"]
                            )
                            if question["kind"] == "answer"
                            else None
                        )
                        row["diagnostic_literal_presence"] = (
                            all(
                                re.search(
                                    r"(?<!\w)"
                                    + re.escape(value.strip('"'))
                                    + r"(?!\w)",
                                    answer["answer"],
                                    re.I,
                                )
                                for value in question["expected_fragments"]
                            )
                            if question["kind"] == "answer"
                            else None
                        )
                        row["citations_readable"] = True
                        row["source_blocks"] = []
                        for citation in answer["citations"]:
                            original = await client.get(
                                f"/api/conversations/{answer['thread_id']}/turns/{answer['turn_id']}/citations/{citation['chunk_id']}"
                            )
                            row["citations_readable"] &= original.status_code == 200
                            if original.status_code == 200:
                                row["source_blocks"].append(original.json())
                        row["required_directives_covered"] = (
                            all(
                                any(
                                    key in block["text"]
                                    for block in row["source_blocks"]
                                )
                                for key in question["required_directives"]
                            )
                            if question["kind"] == "answer"
                            else None
                        )
                    else:
                        row["error_code"] = (
                            response.json().get("error", {}).get("code", "UNKNOWN")
                        )
                    results.append(row)
                    (folder / "results.json").write_text(
                        json.dumps(results, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                latencies = sorted(row["latency_seconds"] for row in results)
                report.update(
                    status="complete"
                    if len(results) == 25
                    and all(row["http_status"] == 200 for row in results)
                    else "partial",
                    questions_completed=len(results),
                    http_successes=sum(row["http_status"] == 200 for row in results),
                    expected_source_hits=sum(
                        row.get("expected_source_hit") is True for row in results
                    ),
                    answerable_questions=23,
                    citation_scope_violations=sum(
                        row.get("scope_correct") is False for row in results
                    ),
                    p50_seconds=latencies[len(latencies) // 2],
                    p95_seconds=latencies[
                        min(len(latencies) - 1, int(len(latencies) * 0.95))
                    ],
                    attempts=runtime.provider.counts,
                )
    except Exception as exc:
        report.update(status="failed", error_type=type(exc).__name__)
    finally:
        cleanup = RagRuntime(
            options,
            MetadataStore(options),
            MilvusStore(options),
            CompatibleProvider(options),
        )
        from retrieval_graph.conversation_service import ConversationService
        from retrieval_graph.storage.models import MemorySettingsRow

        try:
            await cleanup.open()
            async with cleanup.metadata.session() as db:
                owned_threads.update(
                    await db.scalars(
                        select(ConversationRow.thread_id).where(
                            ConversationRow.user_id == user
                        )
                    )
                )
            for thread in owned_threads:
                await ConversationService(cleanup).delete(user, thread)
            for doc in await cleanup.metadata.list_documents(user):
                await cleanup.delete_document(user, doc["document_id"])
            async with cleanup.metadata.session() as db:
                turns = select(TurnRow.turn_id).where(TurnRow.user_id == user)
                await db.execute(
                    delete(TurnEventRow).where(TurnEventRow.turn_id.in_(turns))
                )
                for model in (
                    MessageRow,
                    TurnRow,
                    ConversationRow,
                    MemorySettingsRow,
                    ChunkRow,
                    DocumentRow,
                ):
                    await db.execute(delete(model).where(model.user_id == user))
            assert options.milvus_collection == "tracemind_public_" + suffix
            await cleanup.vectors._call(
                "drop_collection", collection_name=options.milvus_collection
            )
            report["owned_resources_cleaned"] = True
        except Exception:
            report["owned_resources_cleaned"] = False
        finally:
            await cleanup.close()
        current_observations.reset(observation_token)
        report["env_unchanged"] = (
            hashlib.sha256(Path(".env").read_bytes()).hexdigest() == environment_hash
        )
        report["known_usage"] = {
            "tokens_in": sum(
                item["tokens_in"]
                for item in observations
                if isinstance(item.get("tokens_in"), int)
            ),
            "tokens_out": sum(
                item["tokens_out"]
                for item in observations
                if isinstance(item.get("tokens_out"), int)
            ),
            "usage_missing_attempts": sum(
                item.get("tokens_in") is None for item in observations
            ),
        }
        (folder / "usage.json").write_text(
            json.dumps(observations, indent=2), encoding="utf-8"
        )
        (folder / "receipt.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        review = [
            "# 公开资料25题答案审阅",
            "\n自动检查不等于语义正确率。逐题查看答案、来源和拒答；原始完整来源块见results.json。\n",
        ]
        for row in results:
            review.extend(
                [
                    "## " + row["id"],
                    row["question"],
                    "\n期望值：" + ", ".join(row["expected_fragments"]),
                    "\n生成答案："
                    + row.get("answer", {}).get("answer", row.get("error_code", "")),
                    "\n人工结论：待审阅\n",
                ]
            )
        (folder / "ANSWERS_REVIEW.md").write_text("\n\n".join(review), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=True))  # noqa: T201
    if report["status"] != "complete" or not report.get("owned_resources_cleaned"):
        raise SystemExit(1)


def main() -> None:
    """Require explicit live authorization, otherwise validate only."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--folder", type=Path)
    args = parser.parse_args()
    if args.live:
        if args.folder is None:
            parser.error("--live requires a new --folder under private-evidence")
        asyncio.run(run(args.folder))
    else:
        questions, sources = dataset()
        print(  # noqa: T201
            json.dumps(
                {
                    "status": "validated",
                    "questions": len(questions["questions"]),
                    "sources": len(sources["sources"]),
                    "model_calls": 0,
                }
            )
        )  # noqa: T201


if __name__ == "__main__":
    main()
