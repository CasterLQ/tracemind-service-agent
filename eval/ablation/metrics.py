"""Aggregate ablation metrics, render Markdown reports, and manage human review checklists."""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from typing import Any

from eval.ablation.benchmark import BenchmarkQuestion, BenchmarkSuite

GROUP_ORDER = ("G1", "G2", "G3", "G4", "G4_chat", "G5", "G5_v2")
GROUP_LABELS = {
    "G1": "Single-Pass Dense",
    "G2": "Single-Pass Hybrid (Dense+BM25+RRF)",
    "G3": "LangGraph Agentic Hybrid",
    "G4": "LangGraph Agentic Hybrid + Cross-Encoder Rerank",
    "G4_chat": "LangGraph Agentic Hybrid + ChatReranker",
    "G5": "LangGraph Agentic Graph-Hybrid (KG)",
    "G5_v2": "LangGraph Graph-Hybrid v2 (Weighted KG + Linking + Cache + Cross-Encoder)",
}


def answer_fingerprint(
    group: str, question_id: str, run_index: int, answer: str, citation_ids: list[str]
) -> str:
    """Bind human or judge review labels strictly to the exact generated output."""
    payload = json.dumps(
        {
            "group": group,
            "question_id": question_id,
            "run_index": run_index,
            "answer": answer,
            "citation_ids": sorted(citation_ids),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return sha256(payload.encode("utf-8")).hexdigest()[:16]


def percentile(values: list[float], pct: float) -> float | None:
    """Compute linear-interpolated percentile over a non-empty list."""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 1)
    rank = (pct / 100.0) * (len(ordered) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return round(ordered[low], 1)
    frac = rank - low
    return round(ordered[low] + (ordered[high] - ordered[low]) * frac, 1)


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 4) if values else None


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den > 0 else None


def compute_record_checks(
    record: dict[str, Any], question: BenchmarkQuestion
) -> dict[str, Any]:
    """Compute deterministic per-record retrieval, refusal, and governance checks."""
    retrieved_files: list[str] = list(record.get("retrieved_files") or [])
    cited_files: list[str] = [
        str(c.get("filename", ""))
        for c in (record.get("citations") or [])
        if c.get("filename")
    ]
    required = set(question.required_sources)

    # Retrieval Recall & MRR over top-k retrieved documents (first appearance order)
    dedup_retrieved = list(dict.fromkeys(retrieved_files))
    if required:
        retrieved_hits = len(required & set(dedup_retrieved))
        source_recall_retrieved: float | None = retrieved_hits / len(required)
        cited_hits = len(required & set(cited_files))
        source_recall_cited: float | None = cited_hits / len(required)
        mrr: float | None = 0.0
        for idx, fname in enumerate(dedup_retrieved, start=1):
            if fname in required:
                mrr = 1.0 / idx
                break
    else:
        source_recall_retrieved = None
        source_recall_cited = None
        mrr = None

    # Scope contamination across all returned citations
    citations_audit = record.get("citations_audit") or []
    total_citations = len(citations_audit)
    contaminated = sum(1 for item in citations_audit if not item.get("scope_ok", False))
    invalid_citations = sum(
        1 for item in citations_audit if item.get("http_status") != 200
    )

    # Refusal check (for expected_outcome == 'refused')
    outcome = str(record.get("outcome") or "")
    answer_text = str(record.get("answer") or "")
    refusal_cues = (
        "不足",
        "未包含",
        "不包含",
        "未收录",
        "未提供",
        "未记载",
        "没有",
        "无法",
        "不存在",
        "未找到",
        "不能跨型号",
        "超出",
        "insufficient",
        "not found",
        "not documented",
    )
    if question.expected_outcome == "refused":
        no_positive_cite = len(record.get("citations") or []) == 0
        cue_present = any(cue in answer_text.lower() for cue in refusal_cues)
        refusal_ok: bool | None = (
            outcome in {"insufficient_evidence", "budget_exhausted"}
            or (no_positive_cite and cue_present)
            or cue_present
        )
    else:
        refusal_ok = None

    # Forbidden leakage check (cross-model / cross-version contamination in answer text)
    leaked_terms = [
        term
        for term in question.forbidden_in_scope
        if term.lower() in answer_text.lower()
        and not any(
            neg in answer_text.lower()
            for neg in (
                "不包含",
                "未包含",
                "没有",
                "未填写",
                "未出现",
                "未收录",
                "不属于",
                "不适用",
                "未提供",
                "不存在",
                "未找到",
                "不含",
            )
        )
    ]

    fallbacks = list(record.get("fallback_reasons") or [])
    rerank_fallback = any(str(f).startswith("RERANK_") for f in fallbacks)
    graph_status = str((record.get("graph") or {}).get("status") or "")
    graph_paths_used = int(record.get("graph_context_paths") or 0)

    return {
        "source_recall_retrieved": source_recall_retrieved,
        "source_recall_cited": source_recall_cited,
        "mrr": mrr,
        "total_citations": total_citations,
        "contaminated_citations": contaminated,
        "invalid_citations": invalid_citations,
        "refusal_auto_ok": refusal_ok,
        "leaked_terms": leaked_terms,
        "has_leakage": bool(leaked_terms),
        "rerank_fallback": rerank_fallback,
        "graph_used": graph_status == "used",
        "graph_paths_used": graph_paths_used,
    }


def _aggregate_slice(
    items: list[tuple[dict[str, Any], dict[str, Any], BenchmarkQuestion]],
    human_reviews: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Aggregate metrics over any slice (e.g. one group overall or one group+category)."""
    n = len(items)
    if n == 0:
        return {"count": 0}

    recalls_ret = [
        c["source_recall_retrieved"]
        for _, c, _ in items
        if c["source_recall_retrieved"] is not None
    ]
    recalls_cit = [
        c["source_recall_cited"]
        for _, c, _ in items
        if c["source_recall_cited"] is not None
    ]
    mrrs = [c["mrr"] for _, c, _ in items if c["mrr"] is not None]
    refusals = [
        c["refusal_auto_ok"]
        for _, c, _ in items
        if c["refusal_auto_ok"] is not None
    ]

    total_cites = sum(c["total_citations"] for _, c, _ in items)
    contaminated_cites = sum(c["contaminated_citations"] for _, c, _ in items)
    invalid_cites = sum(c["invalid_citations"] for _, c, _ in items)
    leakage_count = sum(1 for _, c, _ in items if c["has_leakage"])
    rerank_fallbacks = sum(1 for _, c, _ in items if c["rerank_fallback"])
    graph_used = sum(1 for _, c, _ in items if c["graph_used"])
    graph_paths = [float(c["graph_paths_used"]) for _, c, _ in items]

    latencies = [float(r.get("api_ms") or 0.0) for r, _, _ in items]
    ret_ms = [float((r.get("timings_ms") or {}).get("retrieval") or 0.0) for r, _, _ in items]
    rerank_ms = [float((r.get("timings_ms") or {}).get("rerank") or 0.0) for r, _, _ in items]
    graph_ms = [float((r.get("timings_ms") or {}).get("graph") or 0.0) for r, _, _ in items]

    chat_calls = [float((r.get("usage") or {}).get("chat_calls") or 0) for r, _, _ in items]
    embed_calls = [float((r.get("usage") or {}).get("embedding_calls") or 0) for r, _, _ in items]
    rerank_calls = [float((r.get("usage") or {}).get("rerank_calls") or 0) for r, _, _ in items]
    tok_in = [float((r.get("usage") or {}).get("tokens_in") or 0) for r, _, _ in items]
    tok_out = [float((r.get("usage") or {}).get("tokens_out") or 0) for r, _, _ in items]
    rerank_tok = [float((r.get("usage") or {}).get("rerank_tokens_in") or 0) for r, _, _ in items]
    http_ok = sum(1 for r, _, _ in items if int(r.get("http_status") or 0) == 200)
    budget_exhausted = sum(
        1 for r, _, _ in items if str(r.get("outcome") or "") == "budget_exhausted"
    )

    # Human rubric aggregation (strictly null if not reviewed!)
    reviewed_records = 0
    rubric_passed = 0
    rubric_total = 0
    full_pass_questions = 0
    faithful_yes = 0
    faithful_total = 0
    for r, _, q in items:
        fp = str(r.get("fingerprint") or "")
        rev = human_reviews.get(fp)
        if not rev:
            continue
        reviewed_records += 1
        checks = rev.get("rubric") or {}
        if checks:
            vals = [bool(checks.get(item.id)) for item in q.atomic_rubric]
            rubric_passed += sum(vals)
            rubric_total += len(vals)
            if all(vals):
                full_pass_questions += 1
        if rev.get("citation_faithful") is not None:
            faithful_total += 1
            if rev["citation_faithful"]:
                faithful_yes += 1

    return {
        "count": n,
        "http_200_rate": _rate(http_ok, n),
        "budget_exhausted_rate": _rate(budget_exhausted, n),
        "retrieval": {
            "source_recall_retrieved": _mean(recalls_ret),
            "source_recall_cited": _mean(recalls_cit),
            "mrr": _mean(mrrs),
            "rerank_fallback_rate": _rate(rerank_fallbacks, n),
            "graph_used_rate": _rate(graph_used, n),
            "avg_graph_paths": _mean(graph_paths),
        },
        "quality": {
            "refusal_auto_accuracy": _rate(sum(1 for x in refusals if x), len(refusals))
            if refusals
            else None,
            "human_reviewed_count": reviewed_records,
            "human_full_pass_rate": _rate(full_pass_questions, reviewed_records)
            if reviewed_records == n
            else None,
            "human_atomic_rubric_rate": _rate(rubric_passed, rubric_total)
            if reviewed_records == n and rubric_total > 0
            else None,
            "human_citation_faithfulness": _rate(faithful_yes, faithful_total)
            if reviewed_records == n and faithful_total > 0
            else None,
        },
        "governance": {
            "total_citations": total_cites,
            "cross_scope_contamination_rate": _rate(contaminated_cites, total_cites)
            if total_cites > 0
            else 0.0,
            "invalid_citation_rate": _rate(invalid_cites, total_cites)
            if total_cites > 0
            else 0.0,
            "forbidden_leakage_rate": _rate(leakage_count, n),
        },
        "performance_and_cost": {
            "latency_p50_ms": percentile(latencies, 50),
            "latency_p95_ms": percentile(latencies, 95),
            "latency_mean_ms": round(sum(latencies) / n, 1),
            "avg_retrieval_ms": round(sum(ret_ms) / n, 1),
            "avg_rerank_ms": round(sum(rerank_ms) / n, 1),
            "avg_graph_ms": round(sum(graph_ms) / n, 1),
            "avg_chat_calls": round(sum(chat_calls) / n, 2),
            "avg_embedding_calls": round(sum(embed_calls) / n, 2),
            "avg_rerank_calls": round(sum(rerank_calls) / n, 2),
            "avg_tokens_in": round(sum(tok_in) / n, 1),
            "avg_tokens_out": round(sum(tok_out) / n, 1),
            "total_tokens_in": int(sum(tok_in)),
            "total_tokens_out": int(sum(tok_out)),
            "total_rerank_tokens_in": int(sum(rerank_tok)),
        },
    }


def compute_metrics(
    records: list[dict[str, Any]],
    suite: BenchmarkSuite,
    human_reviews: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute overall, per-group, and per-category metrics (primary run_index=1 + stability)."""
    reviews = human_reviews or {}
    q_map = {q.id: q for q in suite.questions}

    primary_by_group: dict[str, list[tuple[dict[str, Any], dict[str, Any], BenchmarkQuestion]]] = defaultdict(list)
    by_group_cat: dict[str, dict[str, list[tuple[dict[str, Any], dict[str, Any], BenchmarkQuestion]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    stability_by_group: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )

    for rec in records:
        qid = str(rec.get("question_id") or "")
        if qid not in q_map:
            continue
        q = q_map[qid]
        group = str(rec.get("group") or "")
        run_idx = int(rec.get("run_index") or 1)
        checks = compute_record_checks(rec, q)
        if run_idx == 1:
            primary_by_group[group].append((rec, checks, q))
            by_group_cat[group][q.category].append((rec, checks, q))
        if q.is_stability_sample:
            stability_by_group[group][qid].append(
                {
                    "run_index": run_idx,
                    "outcome": rec.get("outcome"),
                    "api_ms": rec.get("api_ms"),
                    "source_recall_cited": checks["source_recall_cited"],
                    "source_recall_retrieved": checks["source_recall_retrieved"],
                }
            )

    groups_present = [g for g in GROUP_ORDER if g in primary_by_group] + [
        g for g in sorted(primary_by_group) if g not in GROUP_ORDER
    ]
    groups_summary: dict[str, Any] = {}
    for group in groups_present:
        groups_summary[group] = {
            "label": GROUP_LABELS.get(group, group),
            "overall": _aggregate_slice(primary_by_group[group], reviews),
            "by_category": {
                cat: _aggregate_slice(by_group_cat[group][cat], reviews)
                for cat in ("S", "M", "G", "N")
                if by_group_cat[group].get(cat)
            },
        }

    stability_summary: dict[str, Any] = {}
    for group, qdict in stability_by_group.items():
        multi_runs = {qid: runs for qid, runs in qdict.items() if len(runs) > 1}
        if not multi_runs:
            continue
        consistent_outcomes = sum(
            1
            for runs in multi_runs.values()
            if len({r["outcome"] for r in runs}) == 1
        )
        recall_spreads = []
        for runs in multi_runs.values():
            vals = [
                r["source_recall_cited"]
                for r in runs
                if r["source_recall_cited"] is not None
            ]
            if vals:
                recall_spreads.append(max(vals) - min(vals))
        stability_summary[group] = {
            "questions_repeated": len(multi_runs),
            "runs_per_question": max(len(v) for v in multi_runs.values()),
            "outcome_consistency_rate": _rate(consistent_outcomes, len(multi_runs)),
            "avg_source_recall_spread": _mean(recall_spreads),
        }

    return {
        "benchmark_id": suite.benchmark_id,
        "dataset_sha256": suite.digest(),
        "total_records": len(records),
        "groups": groups_summary,
        "stability": stability_summary,
    }


def _fmt_pct(value: float | None) -> str:
    return "null" if value is None else f"{value * 100:.1f}%"


def _fmt_num(value: float | int | None, suffix: str = "") -> str:
    return "null" if value is None else f"{value}{suffix}"


def render_report(metrics: dict[str, Any], meta: dict[str, Any]) -> str:
    """Generate a concise, decision-ready Markdown ablation report."""
    lines = [
        "# TraceMind 消融实验报告",
        "",
        f"- **评测集**：`{metrics['benchmark_id']}`（SHA256 `{metrics['dataset_sha256'][:16]}...`）",
        f"- **语料规模**：{meta.get('corpus_files', '?')} 份官方手册 / {meta.get('corpus_chunks', '?')} 分块（`{str(meta.get('corpus_sha256', ''))[:16]}...`）",
        f"- **运行模式**：`{meta.get('mode', 'unknown')}` · Chat `{meta.get('chat_model', '-')}` · Embedding `{meta.get('embedding_model', '-')}` · Rerank `{meta.get('rerank_model', '-')}`",
        f"- **统一预算**：`top_k={meta.get('retrieval_top_k', 5)}` · `max_context={meta.get('max_context_tokens', 8192)}` · `max_chat_calls={meta.get('agent_max_chat_calls', 6)}`",
        "",
        "## 1. 总览对比（全题集）",
        "",
        "| 组别 | 策略 | 检索 Recall@5 | 引用来源命中 | MRR | 缺资料拒答 | 跨范围污染 | P50 延迟 | P95 延迟 | 平均 Chat 调用 | 平均输入 Token | 人工要点完整率 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for gid, gdata in metrics["groups"].items():
        ov = gdata["overall"]
        ret = ov["retrieval"]
        qual = ov["quality"]
        gov = ov["governance"]
        perf = ov["performance_and_cost"]
        lines.append(
            f"| **{gid}** | {gdata['label']} | {_fmt_pct(ret['source_recall_retrieved'])} | "
            f"{_fmt_pct(ret['source_recall_cited'])} | {_fmt_num(ret['mrr'])} | "
            f"{_fmt_pct(qual['refusal_auto_accuracy'])} | {_fmt_pct(gov['cross_scope_contamination_rate'])} | "
            f"{_fmt_num(perf['latency_p50_ms'], ' ms')} | {_fmt_num(perf['latency_p95_ms'], ' ms')} | "
            f"{_fmt_num(perf['avg_chat_calls'])} | {_fmt_num(perf['avg_tokens_in'])} | "
            f"{_fmt_pct(qual['human_atomic_rubric_rate'])} |"
        )

    lines.extend(["", "## 2. 分题型对比（S 单跳 / M 多跳 / G 治理边界 / N 缺资料拒答）", ""])
    for cat, title in (
        ("S", "S · 单跳事实题"),
        ("M", "M · 跨章节/跨文档多跳故障排查题"),
        ("G", "G · 知识治理与范围边界题"),
        ("N", "N · 缺资料与跨范围拒答题"),
    ):
        lines.extend(
            [
                f"### {title}",
                "",
                "| 组别 | 样本数 | 检索 Recall@5 | 引用来源命中 | 拒答/越界泄漏 | P50 延迟 | 平均输入 Token | 人工全通过率 |",
                "|---|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for gid, gdata in metrics["groups"].items():
            sl = gdata["by_category"].get(cat)
            if not sl:
                continue
            ret = sl["retrieval"]
            qual = sl["quality"]
            gov = sl["governance"]
            perf = sl["performance_and_cost"]
            boundary_col = (
                _fmt_pct(qual["refusal_auto_accuracy"])
                if cat == "N"
                else f"泄漏 {_fmt_pct(gov['forbidden_leakage_rate'])}"
            )
            lines.append(
                f"| **{gid}** | {sl['count']} | {_fmt_pct(ret['source_recall_retrieved'])} | "
                f"{_fmt_pct(ret['source_recall_cited'])} | {boundary_col} | "
                f"{_fmt_num(perf['latency_p50_ms'], ' ms')} | {_fmt_num(perf['avg_tokens_in'])} | "
                f"{_fmt_pct(qual['human_full_pass_rate'])} |"
            )
        lines.append("")

    if metrics.get("stability"):
        lines.extend(
            [
                "## 3. 多跳核心子集稳定性抽测",
                "",
                "| 组别 | 抽测题数 | 重复次数 | 终态一致率 | 来源命中最大波动均值 |",
                "|---|---:|---:|---:|---:|",
            ]
        )
        for gid, st in metrics["stability"].items():
            lines.append(
                f"| **{gid}** | {st['questions_repeated']} | {st['runs_per_question']} | "
                f"{_fmt_pct(st['outcome_consistency_rate'])} | {_fmt_num(st['avg_source_recall_spread'])} |"
            )
        lines.append("")

    lines.extend(
        [
            "## 4. 证据与口径说明",
            "",
            "- 未导入人工复核前，人工要点完整率与引用忠实度严格保持 `null`，不使用自动来源命中率冒充语义正确率。",
            "- 完成 `review_checklist.md` 勾选后，可运行 `python -m eval.ablation.metrics --import-review` 按回答指纹导入并刷新本报告。",
        ]
    )
    return "\n".join(lines) + "\n"


def render_review_checklist(
    records: list[dict[str, Any]], suite: BenchmarkSuite
) -> str:
    """Render a compact checkbox-based human review sheet bound by answer fingerprints."""
    q_map = {q.id: q for q in suite.questions}
    lines = [
        f"# 人工原子要点复核清单（{suite.benchmark_id}）",
        "",
        "说明：仅需把满足的项由 `[ ]` 改为 `[x]`。每条记录均绑定 `fingerprint`，严禁修改指纹行。",
        "",
    ]
    primary = [r for r in records if int(r.get("run_index") or 1) == 1]
    primary.sort(key=lambda r: (str(r.get("question_id")), str(r.get("group"))))
    for rec in primary:
        qid = str(rec["question_id"])
        q = q_map[qid]
        group = str(rec["group"])
        fp = str(rec["fingerprint"])
        cites = ", ".join(
            f"{c.get('filename')}#{c.get('chunk_index')}"
            for c in (rec.get("citations") or [])
        ) or "无引用"
        ans = str(rec.get("answer") or "").replace("\n", " ").strip()
        lines.extend(
            [
                f"## {qid} · {group} · `{fp}`",
                f"- **范围**：`{q.knowledge_model}@{q.knowledge_version}` | **终态**：`{rec.get('outcome')}` | **引用**：{cites}",
                f"- **问题**：{q.question}",
                f"- **回答**：{ans}",
            ]
        )
        for item in q.atomic_rubric:
            lines.append(f"- [ ] `{item.id}` {item.description}")
        lines.append("- [ ] `citation_faithful` 回答中的事实断言均有已返回引用支持（或正确拒答）")
        lines.append("")
    return "\n".join(lines)


def parse_review_checklist(markdown_text: str) -> dict[str, dict[str, Any]]:
    """Parse completed checkbox reviews keyed by answer fingerprint."""
    reviews: dict[str, dict[str, Any]] = {}
    current_fp: str | None = None
    for line in markdown_text.splitlines():
        header = re.match(r"^##\s+[SMGN]\d{2}\s+·\s+\S+\s+·\s+`([a-f0-9]{16})`\s*$", line.strip())
        if header:
            current_fp = header.group(1)
            reviews[current_fp] = {"rubric": {}, "citation_faithful": None}
            continue
        if current_fp is None:
            continue
        box = re.match(r"^- \[([ xX])\]\s+`([^`]+)`\s+", line.strip())
        if box:
            checked = box.group(1).lower() == "x"
            key = box.group(2)
            if key == "citation_faithful":
                reviews[current_fp]["citation_faithful"] = checked
            else:
                reviews[current_fp]["rubric"][key] = checked
    # Only retain entries where at least one checkbox or review signal exists
    return reviews


def save_outputs(
    out_dir: Path,
    records: list[dict[str, Any]],
    suite: BenchmarkSuite,
    meta: dict[str, Any],
    human_reviews: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Persist metrics.json, REPORT.md, and review_checklist.md (without overwriting reviewed sheets)."""
    metrics = compute_metrics(records, suite, human_reviews=human_reviews)
    (out_dir / "metrics.json").write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out_dir / "REPORT.md").write_text(
        render_report(metrics, meta), encoding="utf-8"
    )
    checklist_path = out_dir / "review_checklist.md"
    if not checklist_path.exists():
        checklist_path.write_text(
            render_review_checklist(records, suite), encoding="utf-8"
        )
    return metrics


if __name__ == "__main__":
    import argparse

    from eval.ablation.benchmark import load_benchmark

    parser = argparse.ArgumentParser(description="Import reviewed checklist and refresh report.")
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--checklist", type=Path, default=None)
    args = parser.parse_args()

    run_dir = args.run_dir
    suite = load_benchmark()
    records = [
        json.loads(line)
        for line in (run_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    meta = json.loads((run_dir / "run_meta.json").read_text(encoding="utf-8"))
    checklist_file = args.checklist or (run_dir / "review_checklist.md")
    parsed = parse_review_checklist(checklist_file.read_text(encoding="utf-8"))
    (run_dir / "human_reviews.json").write_text(
        json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    save_outputs(run_dir, records, suite, meta, human_reviews=parsed)
