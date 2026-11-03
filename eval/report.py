"""Prepare human answer review and recompute semantic metrics without model calls."""

import argparse
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from eval.metrics import summarize
from eval.models import digest_json
from eval.validate import human_metadata

IMMUTABLE = (
    "sample_id",
    "category",
    "status",
    "question",
    "answer",
    "citations",
    "relevant_sources",
    "expected_answer",
    "expected_behavior",
)


class Claim(BaseModel):
    """Require human decisions for assertion coverage and exact cited support IDs."""

    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=20000)
    supported_by_citation: StrictBool | None = None
    supporting_chunk_ids: list[str] = Field(default_factory=list, max_length=50)


def read_run(folder: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Refuse changed results before interpreting mutable human annotations."""
    raw = (folder / "results.json").read_bytes()
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    if hashlib.sha256(raw).hexdigest() != manifest["results_sha256"]:
        raise ValueError("RESULTS_CHANGED")
    rows = json.loads(raw)
    if len({r["sample_id"] for r in rows}) != len(rows):
        raise ValueError("DUPLICATE_SAMPLES")
    return rows, manifest


def validate_reviews(rows: list[dict[str, Any]], reviews: list[dict[str, Any]]) -> None:
    """Bind every reviewed assertion to the frozen answer and valid cited chunks."""
    expected = {r["sample_id"]: r for r in rows}
    if len(reviews) != len(expected) or {r["sample_id"] for r in reviews} != set(
        expected
    ):
        raise ValueError("REVIEW_SAMPLE_MISMATCH")
    if len({r["sample_id"] for r in reviews}) != len(reviews):
        raise ValueError("REVIEW_DUPLICATE")
    for review in reviews:
        row = expected[review["sample_id"]]
        frozen = {k: row[k] for k in IMMUTABLE}
        if review["sample_sha256"] != digest_json(frozen) or any(
            review[k] != frozen[k] for k in IMMUTABLE
        ):
            raise ValueError("REVIEW_ANSWER_CHANGED")
        if review["review_status"] == "draft":
            continue
        at = (
            datetime.fromisoformat(review["reviewed_at"])
            if isinstance(review.get("reviewed_at"), str)
            else None
        )
        if review["review_status"] != "human_approved" or not human_metadata(
            review.get("reviewed_by"), at
        ):
            raise ValueError("REVIEW_HUMAN_REQUIRED")
        claims = [Claim.model_validate(c) for c in review["claims"]]
        if row["status"] == "failed" and (
            review.get("correct_refusal") is True
            or review.get("correct_clarification") is True
        ):
            raise ValueError("FAILED_SAMPLE_CANNOT_BE_CORRECT")
        if len({c.text.strip() for c in claims}) != len(claims):
            raise ValueError("DUPLICATE_CLAIMS")
        valid = {c["chunk_id"] for c in row["citations"] if c.get("valid")}
        for claim in claims:
            if claim.supported_by_citation is None:
                raise ValueError("CLAIM_NOT_REVIEWED")
            if any(i not in valid for i in claim.supporting_chunk_ids):
                raise ValueError("CLAIM_SUPPORT_NOT_CITED")
            if claim.supported_by_citation and not claim.supporting_chunk_ids:
                raise ValueError("CLAIM_SUPPORT_EMPTY")
        if row["status"] != "not_run":
            if (
                row["category"] in {"single_hop", "multi_hop"}
                and not claims
                and review.get("no_factual_assertions") is not True
            ):
                raise ValueError("CLAIM_ENUMERATION_REQUIRED")
            for category, field in (
                ("no_answer", "correct_refusal"),
                ("ambiguous", "correct_clarification"),
            ):
                if row["category"] == category and type(review.get(field)) is not bool:
                    raise ValueError("BEHAVIOR_REVIEW_REQUIRED")


def prepare_review(folder: Path) -> Path:
    """Create sentence suggestions only; never decide their semantic correctness."""
    rows, manifest = read_run(folder)
    reviews = [
        json.loads(line)
        for line in (folder / "answers_review.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    validate_reviews(rows, reviews)
    by_id = {r["sample_id"]: r for r in reviews}
    for row in rows:
        review = by_id[row["sample_id"]]
        if review["review_status"] == "draft":
            review.setdefault("no_factual_assertions", None)
            if (
                not review["claims"]
                and row["category"] in {"single_hop", "multi_hop"}
                and row["answer"]
            ):
                pieces = list(
                    dict.fromkeys(
                        p.strip()
                        for p in re.split(r"[。；;\n]+", row["answer"])
                        if p.strip()
                    )
                )
                review["claims"] = [
                    {
                        "text": p,
                        "supported_by_citation": None,
                        "supporting_chunk_ids": [
                            c["chunk_id"] for c in row["citations"] if c.get("valid")
                        ],
                    }
                    for p in pieces
                ]
    (folder / "answers_review.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in reviews),
        encoding="utf-8",
    )
    lines = [
        "# C4 生成答案人工审阅",
        "",
        f"运行：`{folder.name}`；协议：`{manifest['protocol']}`；证据类型：`{manifest['evidence_kind']}`。",
        "",
        "数据集题目已审阅不等于下面的生成答案已经正确。请逐项核对断言及来源；自动分句只是草稿，需要把含多个事实的句子拆开，并补全遗漏断言。支持 ID 也只是当前引用的候选集合，需人工确认。",
        "",
        "在 answers_review.jsonl 中为每个实际尝试的样本填写 review_status=human_approved、reviewed_by、带时区的 reviewed_at。逐条填写 claims.supported_by_citation=true/false；true 必须有实际支持的 cited chunk ID。回答没有事实断言时清空 claims 并设 no_factual_assertions=true。无答案题填写 correct_refusal，模糊题填写 correct_clarification。",
        "",
        "也可在聊天中按样本 ID 与断言序号逐项给出修改/判断，由助手登记；不得只因引用 ID 合法就判定事实受支持。失败样本不能标为正确拒答或澄清。审阅完成后运行 python -m eval.report --run-dir <目录>。",
        "",
    ]
    previous = None
    for row in rows:
        if row["id"] != previous:
            lines += [
                f"## {row['id']} · {row['category']}",
                "",
                row["question"],
                "",
                "人工确认的期望：" + row["expected_answer"],
                "",
            ]
            previous = row["id"]
        lines += [
            f"### {row['sample_id']}",
            "",
            f"执行：{row['status']}；reason={row['reason']}；实际模式={row['effective_mode']}",
            "",
            "> " + str(row["answer"]).replace("\n", "\n> "),
            "",
        ]
        for index, claim in enumerate(by_id[row["sample_id"]]["claims"], 1):
            lines += [f"断言草稿 {index}：{claim['text']}", ""]
        for citation in row["citations"]:
            lines += [
                f"引用 `{citation['chunk_id']}`：{citation['filename']} / 块 {citation['chunk_index']}，结构有效={citation.get('valid')}",
                "",
                "> " + citation["snippet"].replace("\n", "\n> "),
                "",
            ]
    target = folder / "ANSWERS_REVIEW.md"
    target.write_text("\n".join(lines), encoding="utf-8")
    return target


def report(folder: Path) -> dict[str, Any]:
    """Write a new reviewed report, preserving the original automatic metrics."""
    rows, manifest = read_run(folder)
    reviews = [
        json.loads(line)
        for line in (folder / "answers_review.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    validate_reviews(rows, reviews)
    result = {
        "protocol": manifest["protocol"],
        "evidence_kind": manifest["evidence_kind"],
        "formal": manifest["formal"],
        "results_sha256": manifest["results_sha256"],
        "reviews_sha256": hashlib.sha256(
            (folder / "answers_review.jsonl").read_bytes()
        ).hexdigest(),
        **summarize(rows, manifest["modes"], reviews),
    }
    (folder / "metrics-reviewed.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return result


def main() -> None:
    """Prepare review material or calculate declared human-reviewed semantic metrics."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--prepare-review", action="store_true")
    args = parser.parse_args()
    try:
        if args.prepare_review:
            path = prepare_review(args.run_dir)
            print(str(path))  # noqa: T201
        else:
            result = report(args.run_dir)
            print(  # noqa: T201
                json.dumps(
                    {
                        "scope": result["scope"],
                        "reviewed": {
                            m: result["modes"][m]["reviewed_samples"]
                            for m in result["modes"]
                        },
                    }
                )
            )  # noqa: T201
    except (ValueError, KeyError, OSError):
        parser.exit(
            1,
            "Review invalid or stale; verify sample hashes, attribution and claim support.\n",
        )


if __name__ == "__main__":
    main()
