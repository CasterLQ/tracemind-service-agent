"""Record completed user review and smoke-test release within the dedicated R5 test library."""

import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import httpx
from sqlalchemy import func, select

from eval.r5_baseline import AttemptBudget, BudgetedProvider, request_json, write_json
from eval.r5_compare import comparison_settings, digest, query_profile
from eval.run_public_benchmark import dataset
from eval.runner import source_fingerprint
from retrieval_graph.api.app import create_app
from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_service import KnowledgeService
from retrieval_graph.providers.observations import current_observations
from retrieval_graph.services import RagRuntime
from retrieval_graph.settings import Settings
from retrieval_graph.storage.knowledge import LibraryRow
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.storage.versions import ReleaseRow, VersionRow
from retrieval_graph.version_service import ReviewInput, VersionService
from r5_final import BASELINE, FINAL, previous_attempts, previous_seconds


def bind_reviewed_run(receipt, candidate, settings):
    """Reject a different version, manifest or effective profile before any mutation."""
    if (
        receipt["version_id"] != candidate["version_id"]
        or receipt["manifest_hash"] != candidate["manifest_hash"]
    ):
        raise ValueError("REVIEWED_MANIFEST_CHANGED")
    if receipt["profile_sha256"] != digest(query_profile(settings)):
        raise ValueError("REVIEWED_PROFILE_CHANGED")
    if receipt["source_fingerprint"] != source_fingerprint():
        raise ValueError("REVIEWED_SOURCE_CHANGED")


async def register_review(runtime, candidate, note):
    """Pin the expected manifest and register review under the same library/version locks."""
    versions = VersionService(KnowledgeService(runtime))
    expected = candidate["manifest_hash"]
    async with runtime.metadata.uow() as session:
        row = await versions.row(
            session,
            candidate["owner"],
            candidate["kb"],
            candidate["version_id"],
            "admin",
        )
        if row.manifest_hash != expected:
            raise AppError("CHECK_CHANGED", "候选清单与已人工审阅内容不一致。", 409)
        result = await versions.review(
            candidate["owner"],
            candidate["kb"],
            candidate["version_id"],
            ReviewInput(note=note),
        )
        if (
            result["manifest_hash"] != expected
            or result["review_manifest_hash"] != expected
        ):
            raise AppError("CHECK_CHANGED", "人工审阅未绑定预期清单。", 409)
    return result


async def smoke_case(client, kb, question, credentials, role, folder, answers):
    """Preserve the active case and raw response even when later assertions fail."""
    item = {
        "id": question["id"],
        "role": role,
        "status": "running",
        "answer": None,
        "source_blocks": [],
    }
    answers.append(item)
    write_json(folder / "normal-entry-results.json", answers)
    try:
        answer = await request_json(
            client,
            "POST",
            f"/api/knowledge-bases/{kb}/chat",
            json={
                "message": question["question"],
                "knowledge_model": "redis",
                "knowledge_version": question["knowledge_version"],
                "retrieval_mode": "dense",
                "memory_enabled": False,
            },
            headers={
                "Authorization": "Bearer " + credentials,
                "Idempotency-Key": uuid4().hex,
            },
        )
        item["answer"] = answer
        write_json(folder / "normal-entry-results.json", answers)
        if question["kind"] == "answer":
            assert answer["outcome"] == "answered" and answer["citations"]
            for citation in answer["citations"]:
                assert citation["knowledge_version"] == question["knowledge_version"]
                item["source_blocks"].append(
                    await request_json(
                        client,
                        "GET",
                        f"/api/knowledge-bases/{kb}/conversations/{answer['thread_id']}/turns/{answer['turn_id']}/citations/{citation['chunk_id']}",
                        headers={"Authorization": "Bearer " + credentials},
                    )
                )
        else:
            assert (
                answer["outcome"] in {"insufficient_evidence", "needs_clarification"}
                and not answer["citations"]
            )
        item["status"] = "completed"
    except BaseException as exc:
        item.update(
            status="failed", error_code=getattr(exc, "code", type(exc).__name__)
        )
        raise
    finally:
        write_json(folder / "normal-entry-results.json", answers)


async def run(folder):
    review_path = FINAL / "final-human-review-result.json"
    review = json.loads(review_path.read_text(encoding="utf-8"))
    if review["quality_status"] != "passed":
        raise ValueError("Actual human review must pass the frozen thresholds")
    annotated = FINAL / "final-human-review.md"
    if (
        hashlib.sha256(annotated.read_bytes()).hexdigest()
        != review["user_annotation_sha256"]
    ):
        raise ValueError("Human annotation changed after importing the verdicts")
    baseline = json.loads((BASELINE / "receipt.json").read_text(encoding="utf-8"))
    candidate = json.loads((BASELINE / "candidate.json").read_text(encoding="utf-8"))
    consumed, elapsed = previous_attempts(), previous_seconds()
    folder = folder.resolve()
    if not folder.is_relative_to((Path.cwd() / FINAL).resolve()):
        raise ValueError("Use a new owned private R5 output directory")
    folder.mkdir(exist_ok=False)
    token, reader_token, outsider_token = uuid4().hex, uuid4().hex, uuid4().hex
    reader = "r5_release_reader_" + uuid4().hex[:10]
    settings = comparison_settings(Settings(), baseline, candidate, token)
    settings = settings.model_copy(
        update={
            "retrieval_top_k": 10,
            "max_context_tokens": 16384,
            "agent_max_chat_calls": 8,
        }
    )
    reviewed_path = (FINAL / review["run"] / "receipt.json").resolve()
    if not reviewed_path.is_relative_to(FINAL.resolve()):
        raise ValueError("Reviewed receipt must stay inside the R5 evidence directory")
    bind_reviewed_run(
        json.loads(reviewed_path.read_text(encoding="utf-8")), candidate, settings
    )
    settings.dev_auth_tokens.update(
        {reader_token: reader, outsider_token: "r5_release_outsider"}
    )
    seconds = min(300, 19200 - elapsed)
    budget = AttemptBudget(
        folder,
        chat=min(32, 1600 - consumed["chat"]),
        embedding=min(12, 700 - consumed["embedding"]),
        seconds=seconds,
    )
    provider = BudgetedProvider(settings, budget)
    runtime = RagRuntime(
        settings, MetadataStore(settings), MilvusStore(settings), provider
    )
    observations = []
    context = current_observations.set(observations)
    started = perf_counter()
    report = {
        "status": "running",
        "scope": "dedicated R5 evaluation schema/collection and library only",
        "manifest_hash": candidate["manifest_hash"],
        "kb": candidate["kb"],
        "version_id": candidate["version_id"],
        "profile": query_profile(settings),
        "source_fingerprint": source_fingerprint(),
        "human_review_file_sha256": hashlib.sha256(
            review_path.read_bytes()
        ).hexdigest(),
        "human_reviewer_attribution": "User performed review in this conversation and annotated the local packet. The existing evaluation administrator records that decision through the API.",
        "previous_attempts": consumed,
        "previous_seconds": elapsed,
        "checks": {},
    }
    write_json(folder / "receipt.json", report)
    try:
        async with asyncio.timeout(seconds):
            app = create_app(runtime=runtime)
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://r5-release",
                    headers={"Authorization": "Bearer " + token},
                ) as client:
                    kb, vid = candidate["kb"], candidate["version_id"]
                    note = f"用户于当前对话实际完成最终人工审阅，文件final-human-review.md SHA256={review['user_annotation_sha256']}。冻结门槛r5-quality-v1，正确且条件完整11/12、事实断言39/39受引用支持、H13/H14/H16边界及H15澄清通过。H11保留失败。本条由既有隔离评估管理员代录，manifest={candidate['manifest_hash']}。最新运行属于修复后同题回归。"
                    registered = await register_review(runtime, candidate, note)
                    write_json(folder / "review-registration.json", registered)
                    released = await request_json(
                        client,
                        "POST",
                        f"/api/knowledge-bases/{kb}/versions/{vid}/publish",
                        json={"expected_current": None},
                    )
                    assert released["current"] == vid
                    replayed = await request_json(
                        client,
                        "POST",
                        f"/api/knowledge-bases/{kb}/versions/{vid}/publish",
                        json={"expected_current": None},
                    )
                    assert replayed["current"] == vid
                    report["checks"]["published_version"] = vid
                    await request_json(
                        client,
                        "PUT",
                        f"/api/knowledge-bases/{kb}/members",
                        json={"user_id": reader, "role": "reader"},
                    )
                    cases = dataset()[0]["questions"]
                    answers = []
                    for ident, credentials in (
                        ("S01", token),
                        ("M01", reader_token),
                        ("N01", reader_token),
                    ):
                        question = next(q for q in cases if q["id"] == ident)
                        await smoke_case(
                            client,
                            kb,
                            question,
                            credentials,
                            "admin" if credentials == token else "reader",
                            folder,
                            answers,
                        )
                    before = budget.attempts.copy()
                    denied = await client.post(
                        f"/api/knowledge-bases/{kb}/chat",
                        json={
                            "message": "port?",
                            "knowledge_model": "redis",
                            "knowledge_version": "6.2.16",
                        },
                        headers={"Authorization": "Bearer " + outsider_token},
                    )
                    assert denied.status_code == 404 and budget.attempts == before
                    async with runtime.metadata.uow() as session:
                        row = await session.get(VersionRow, vid)
                        library = await session.get(LibraryRow, kb)
                        releases = await session.scalar(
                            select(func.count())
                            .select_from(ReleaseRow)
                            .where(ReleaseRow.knowledge_base_id == kb)
                        )
                        assert (
                            releases == 1
                            and row.review_manifest_hash
                            == row.manifest_hash
                            == candidate["manifest_hash"]
                        )
                        assert (
                            row.reviewer_id == candidate["owner"]
                            and row.reviewed_at is not None
                        )
                        assert library.published_index == vid
                    report["checks"].update(
                        normal_http_cases=3,
                        role_cases=["admin", "reader"],
                        citations_readable=True,
                        unauthorized_query_status=404,
                        unauthorized_model_calls=0,
                        release_count=1,
                        repeat_publish_created_no_additional_release=True,
                        reviewer_actor=candidate["owner"],
                        review_binds_same_manifest=True,
                    )
                    report["status"] = "completed"
    except asyncio.CancelledError:
        report.update(status="partial", error_code="EVAL_CANCELLED")
        raise
    except Exception as exc:
        report.update(
            status="partial", error_code=getattr(exc, "code", type(exc).__name__)
        )
    finally:
        await runtime.close()
        current_observations.reset(context)
        report.update(
            attempts=budget.attempts, elapsed_seconds=round(perf_counter() - started, 3)
        )
        write_json(folder / "receipt.json", report)
        write_json(folder / "usage.json", observations)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with asyncio.Runner(
        loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None
    ) as runner:
        report = runner.run(run(args.output))
    print(
        json.dumps(
            {
                "status": report["status"],
                "checks": report["checks"],
                "attempts": report["attempts"],
                "error": report.get("error_code"),
            }
        ),
        flush=True,
    )
    if report["status"] != "completed":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
