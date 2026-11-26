"""Run bounded real R5 acceptance against the retained candidate, keeping human labels pending."""

import argparse
import asyncio
import hashlib
import json
import math
import sys
from pathlib import Path
from time import perf_counter, time
from uuid import uuid4

import httpx

from eval.r5_baseline import (
    AttemptBudget,
    BudgetedProvider,
    build_candidate,
    evaluate,
    originals,
    write_json,
)
from eval.r5_compare import comparison_settings, digest, query_profile, summarize
from eval.run_public_benchmark import dataset
from eval.runner import source_fingerprint
from retrieval_graph.api.app import create_app
from retrieval_graph.providers.observations import current_observations
from retrieval_graph.services import RagRuntime
from retrieval_graph.settings import Settings
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.sql import MetadataStore

BASELINE = Path("private-evidence/r5-baseline-20261114/live-02")
COMPARISON = Path("private-evidence/r5-comparison-20261114/run-01")
FINAL = Path("private-evidence/r5-final-20261114")
PROTOCOL = Path("private-evidence/r5-comparison-20261114/protocol-frozen.json")
CANDIDATES = Path("private-evidence/r5-20261114/acceptance-candidates.json")


def previous_attempts():
    """Charge historical and every retained new batch before allocating remaining budget."""
    total = {"chat": 826, "embedding": 284}
    for path in FINAL.glob("*/budget.json"):
        budget = json.loads(path.read_text(encoding="utf-8"))
        for kind in total:
            total[kind] += budget["attempts"][kind]
    return total


def previous_seconds():
    """Charge retained run time, reconstructing older receipts from Windows file timestamps."""
    total = 0.0
    paths = {BASELINE / "receipt.json", COMPARISON / "receipt.json"}
    paths.update(FINAL.glob("*/receipt.json"))
    paths.update(path.parent / "receipt.json" for path in FINAL.glob("*/budget.json"))
    for path in paths:
        if path.exists():
            receipt = json.loads(path.read_text(encoding="utf-8"))
            if "elapsed_seconds" in receipt:
                total += receipt["elapsed_seconds"]
                continue
            end = time() if receipt.get("status") == "running" else path.stat().st_mtime
        else:
            end = time()
        if path.parent.exists():
            total += max(0, end - path.parent.stat().st_ctime)
    return math.ceil(total)


def review_packet(folder, rows, gold):
    """Keep actual responses, expected drafts and source text together for real review."""
    items = []
    lines = [
        "# R5 最终16题人工审阅材料",
        "",
        "题目和预期答案为冻结的来源推导草稿。请逐题核对题意、必要条件、引用支持和拒答/澄清。人工字段待填。",
        "",
    ]
    for row, question in zip(rows, gold):
        item = {
            "id": row["id"],
            "question": row["question"],
            "expected_answer_draft": question["expected_answer_draft"],
            "actual": row.get("answer"),
            "source_references": question["source_references"],
            "actual_source_blocks": row.get("source_blocks", []),
            "human_review": {
                "question_valid": None,
                "correct_answer": None,
                "conditions_complete": None,
                "claims": [],
                "correct_boundary_or_clarification": None,
                "reviewer": None,
                "reviewed_at": None,
            },
        }
        items.append(item)
        lines.extend(
            [
                f"## {row['id']}",
                "",
                row["question"],
                "",
                "预期答案草稿",
                "",
                question["expected_answer_draft"],
                "",
                "实际输出",
                "",
                row.get("answer", {}).get("answer", row.get("error_code", "missing")),
                "",
            ]
        )
        lines.extend(
            [
                f"运行状态 `{row['status']}`，返回原因 `{row.get('answer', {}).get('reason')}`。",
                "",
                "冻结的原文依据",
                "",
            ]
        )
        for ref in question["source_references"]:
            lines.extend(
                [
                    f"资料版本{ref['version']}，原件第{ref['line_start']}至{ref['line_end']}行。",
                    "",
                    "```text",
                    ref["quote"],
                    "```",
                    "",
                ]
            )
        lines.extend(["实际引用原文", ""])
        for block in row.get("source_blocks", []):
            lines.extend(["```text", block["text"], "```", ""])
        lines.extend(
            [
                "人工结论待填。逐条事实断言记录原文支持和必要条件，汇总支持断言数/全部实质事实断言数。",
                "",
            ]
        )
    write_json(folder / "human-review.json", items)
    (folder / "human-review.md").write_text("\n".join(lines), encoding="utf-8")


async def run(phase, folder, *, profile_name="original", candidate_path=None):
    """Use one frozen profile and pre-send caps, retaining every failure."""
    receipt = json.loads((BASELINE / "receipt.json").read_text(encoding="utf-8"))
    candidate = json.loads((BASELINE / "candidate.json").read_text(encoding="utf-8"))
    if candidate_path is not None:
        candidate = json.loads(candidate_path.read_text(encoding="utf-8"))
    protocol = json.loads(PROTOCOL.read_text(encoding="utf-8"))
    verified = originals(Path("private-evidence/r5-20261114/originals"))
    assert {s["filename"]: s["sha256"] for s in verified} == receipt["source_sha256"]
    assert (
        hashlib.sha256(CANDIDATES.read_bytes()).hexdigest()
        == protocol["acceptance_candidates_sha256"]
    )
    gold = json.loads(CANDIDATES.read_text(encoding="utf-8"))["questions"]
    cases = dataset()[0]["questions"]
    if phase == "holdout":
        cases = [
            dict(
                q,
                kind="answer"
                if int(q["id"][1:]) <= 12
                else "clarification"
                if q["id"] == "H15"
                else "insufficient",
            )
            for q in gold
        ]
    consumed = previous_attempts()
    elapsed_before = previous_seconds()
    seconds = min(
        1200,
        protocol["cumulative_caps"]["seconds"]
        - elapsed_before
        - (0 if phase == "holdout" else 1200),
    )
    reserve = (
        {"chat": 0, "embedding": 0}
        if phase == "holdout"
        else {"chat": 96, "embedding": 32}
    )
    limits = {
        kind: min(
            cap, protocol["cumulative_caps"][kind] - consumed[kind] - reserve[kind]
        )
        for kind, cap in (
            ("chat", 96 if phase == "holdout" else 150),
            ("embedding", 32 if phase == "holdout" else 64),
        )
    }
    folder = folder.resolve()
    if not folder.is_relative_to((Path.cwd() / FINAL).resolve()):
        raise ValueError("Use a new directory under private-evidence/r5-final-20261114")
    folder.mkdir(parents=True, exist_ok=False)
    budget = AttemptBudget(folder, **limits, seconds=seconds)
    started = perf_counter()
    token = uuid4().hex
    settings = comparison_settings(Settings(), receipt, candidate, token)
    if profile_name == "conditions-v2":
        settings = settings.model_copy(
            update={
                "chunk_size": 2000,
                "chunk_overlap": 300,
                "retrieval_top_k": 10,
                "max_context_tokens": 16384,
                "agent_max_chat_calls": 8,
            }
        )
    if profile_name == "expanded-context":
        settings = settings.model_copy(
            update={
                "retrieval_top_k": 10,
                "max_context_tokens": 16384,
                "agent_max_chat_calls": 8,
            }
        )
    provider = BudgetedProvider(settings, budget)
    runtime = RagRuntime(
        settings, MetadataStore(settings), MilvusStore(settings), provider
    )
    profile = query_profile(settings)
    report = {
        "status": "running",
        "phase": phase,
        "mode": "dense",
        "profile_name": profile_name,
        "selection": "Dense selected from repeated mechanical diagnostics. conditions-v2 uses development source spans: single-chunk preservation8/8 versus2/8, expanded context improves dev recall7/8 versus6/8",
        "manifest_hash": candidate["manifest_hash"],
        "version_id": candidate["version_id"],
        "protocol_sha256": hashlib.sha256(PROTOCOL.read_bytes()).hexdigest(),
        "cases_sha256": digest(cases),
        "source_fingerprint": source_fingerprint(),
        "profile": profile,
        "profile_sha256": digest(profile),
        "models": receipt["models"],
        "previous_attempts": consumed,
        "execution": "in-process candidate query service, real storage and models",
        "human_semantic_result": None,
        "cost_amount": None,
    }
    write_json(folder / "receipt.json", report)
    report["evidence_role"] = "same-case post-fix regression, original holdout attempt retained" if phase == "holdout" and any(FINAL.glob("holdout-*/results.json")) else "development" if phase == "development" else "first holdout attempt"
    report.update(
        previous_seconds=elapsed_before,
        seconds_cap=seconds,
        historical_time_accounting="elapsed_seconds where available, older run directory creation to final receipt write timestamps",
    )
    write_json(folder / "cases-frozen.json", cases)
    observations = []
    context = current_observations.set(observations)
    rows = []
    try:
        async with asyncio.timeout(seconds):
            app = create_app(runtime=runtime)
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://r5-final",
                    headers={"Authorization": "Bearer " + token},
                ) as client:
                    if profile_name == "conditions-v2" and candidate_path is None:
                        if phase != "development":
                            raise ValueError(
                                "Build and verify the new profile on development cases first"
                            )
                        candidate = await build_candidate(
                            client,
                            runtime,
                            candidate["owner"],
                            verified,
                            cases,
                            folder,
                            recipe={
                                "chunk_strategy": "structure",
                                "chunk_size": 2000,
                                "chunk_overlap": 300,
                            },
                        )
                        report.update(
                            manifest_hash=candidate["manifest_hash"],
                            version_id=candidate["version_id"],
                        )
                        write_json(folder / "receipt.json", report)
                    rows = await evaluate(client, runtime, candidate, cases, folder)
        report["status"] = (
            "completed"
            if len(rows) == len(cases) and all(r["status"] == "success" for r in rows)
            else "partial"
        )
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
        if (folder / "results.json").exists():
            rows = json.loads((folder / "results.json").read_text(encoding="utf-8"))
        report.update(
            attempts=budget.attempts,
            elapsed_seconds=round(perf_counter() - started, 3),
            **summarize(rows, observations),
        )
        write_json(folder / "receipt.json", report)
        write_json(folder / "usage.json", observations)
        if phase == "holdout":
            review_packet(folder, rows, gold)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--phase", choices=("development", "holdout"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--profile",
        choices=("original", "conditions-v2", "expanded-context"),
        default="original",
    )
    parser.add_argument("--candidate", type=Path)
    args = parser.parse_args()
    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=factory) as runner:
        report = runner.run(
            run(
                args.phase,
                args.output,
                profile_name=args.profile,
                candidate_path=args.candidate,
            )
        )
    print(
        json.dumps(
            {
                k: report.get(k)
                for k in (
                    "status",
                    "phase",
                    "questions_attempted",
                    "normal_responses",
                    "expected_source_hits",
                    "attempts",
                    "errors",
                )
            }
        ),
        flush=True,
    )
    if report["status"] != "completed":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
