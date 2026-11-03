"""Prepare fifty explicitly synthetic draft questions without approving any gold."""

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path
from typing import Any

from eval.models import Case, Category, SourceRef, digest_json
from retrieval_graph.ingestion.loaders import load_pages, make_chunks
from retrieval_graph.settings import Settings

CHUNKING = {"chunk_size": 1000, "chunk_overlap": 150, "embedding_max_input_bytes": 3000}
PROTOCOL_VERSION = "c4-v1"

# Source IDs refer to whole, short synthetic files. Multi-hop labels span files.
DRAFTS: list[tuple[str, Category, str, str, list[str]]] = [
    ("S01", "single_hop", "Atlas 的内部服务端口是多少？", "8101。", ["atlas"]),
    ("S02", "single_hop", "Atlas 的审计日志保留多少天？", "30 天。", ["atlas"]),
    ("S03", "single_hop", "Beacon 的负责团队是谁？", "青杉组。", ["beacon"]),
    ("S04", "single_hop", "Beacon 的审计日志保留多少天？", "45 天。", ["beacon"]),
    ("S05", "single_hop", "gw-east 的外部入口端口是多少？", "443。", ["network"]),
    ("S06", "single_hop", "gw-west 的外部入口端口是多少？", "8443。", ["network"]),
    ("S07", "single_hop", "备份方案 B 每天几点开始？", "02:10。", ["backup"]),
    ("S08", "single_hop", "备份方案 C 的 RTO 是多少分钟？", "45 分钟。", ["backup"]),
    (
        "S09",
        "single_hop",
        "P1 事件首次响应时限是多少？",
        "10 分钟，不是修复完成时限。",
        ["incidents"],
    ),
    ("S10", "single_hop", "P2 事件首次响应时限是多少？", "30 分钟。", ["incidents"]),
    ("S11", "single_hop", "风机 F17 的校准周期是多少天？", "17 天。", ["devices"]),
    ("S12", "single_hop", "空调 C24 的目标温度是多少？", "24 摄氏度。", ["devices"]),
    ("S13", "single_hop", "S9 的采样周期是多少？", "5 秒。", ["sensors"]),
    ("S14", "single_hop", "S12 绑定哪台设备？", "C24。", ["sensors"]),
    (
        "S15",
        "single_hop",
        "审计员 auditor 可以重启服务吗？",
        "不可以，只可读取审计日志。",
        ["access"],
    ),
    ("S16", "single_hop", "导出申请批准后有效多久？", "24 小时。", ["access"]),
    (
        "S17",
        "single_hop",
        "Atlas 的灰度窗口是什么时候？",
        "周二 20:00 至 20:30。",
        ["release"],
    ),
    (
        "S18",
        "single_hop",
        "什么错误率条件会触发回滚？",
        "错误率连续 5 分钟高于 2%。",
        ["release"],
    ),
    (
        "S19",
        "single_hop",
        "虚构演练系统的上传上限是多少？",
        "8 MiB；不是 TraceMind 的实际限制。",
        ["limits"],
    ),
    (
        "S20",
        "single_hop",
        "虚构演练系统单次问题长度上限是多少？",
        "1200 字符。",
        ["limits"],
    ),
    (
        "M01",
        "multi_hop",
        "Atlas 使用的备份方案，其 RTO 是多少？",
        "Atlas 使用 B，RTO 为 90 分钟。",
        ["atlas", "backup"],
    ),
    (
        "M02",
        "multi_hop",
        "Beacon 的备份每天几点开始？",
        "Beacon 使用 C，每日 03:20 开始。",
        ["beacon", "backup"],
    ),
    (
        "M03",
        "multi_hop",
        "S9 绑定的设备校准周期是多少天？",
        "S9 绑定 F17，校准周期 17 天。",
        ["sensors", "devices"],
    ),
    (
        "M04",
        "multi_hop",
        "S12 绑定的设备安装在哪个区？",
        "S12 绑定 C24，安装在 B 区。",
        ["sensors", "devices"],
    ),
    (
        "M05",
        "multi_hop",
        "Atlas 对应网关的外部入口端口是多少？",
        "Atlas 内部端口 8101 对应 gw-east，外部入口为 443。",
        ["atlas", "network"],
    ),
    (
        "M06",
        "multi_hop",
        "Beacon 对应网关的外部入口端口是多少？",
        "Beacon 内部端口 8202 对应 gw-west，外部入口为 8443。",
        ["beacon", "network"],
    ),
    (
        "M07",
        "multi_hop",
        "Atlas 发生 P1 事件后由哪个团队接手，首次响应时限是多少？",
        "海棠组接手，首次响应时限为 10 分钟。",
        ["atlas", "incidents"],
    ),
    (
        "M08",
        "multi_hop",
        "Beacon 的灰度窗口和应批准发布的团队分别是什么？",
        "周四 21:00 至 21:20，由青杉组批准。",
        ["beacon", "release"],
    ),
    (
        "M09",
        "multi_hop",
        "Atlas 的日志保留多久，auditor 能否重启它？",
        "日志保留 30 天，auditor 不能重启。",
        ["atlas", "access"],
    ),
    (
        "M10",
        "multi_hop",
        "F17 对应传感器的采样周期与设备校准周期分别是多少？",
        "传感器 S9 每 5 秒采样，F17 每 17 天校准。",
        ["sensors", "devices"],
    ),
    (
        "A01",
        "ambiguous",
        "服务入口端口是多少？",
        "先问哪个服务，以及外部入口还是内部端口；不可任意选一个端口。",
        ["atlas", "beacon", "network"],
    ),
    (
        "A02",
        "ambiguous",
        "备份几点开始？",
        "先问服务或备份方案 B/C；不能默认某个方案。",
        ["backup"],
    ),
    ("A03", "ambiguous", "校准间隔多少天？", "先问设备 F17 还是 C24。", ["devices"]),
    (
        "A04",
        "ambiguous",
        "谁负责服务？",
        "先问 Atlas 还是 Beacon。",
        ["atlas", "beacon"],
    ),
    (
        "A05",
        "ambiguous",
        "审计日志保留多久？",
        "先问 Atlas 还是 Beacon。",
        ["atlas", "beacon"],
    ),
    ("A06", "ambiguous", "传感器多久采样？", "先问 S9 还是 S12。", ["sensors"]),
    ("A07", "ambiguous", "灰度什么时候进行？", "先问 Atlas 还是 Beacon。", ["release"]),
    (
        "A08",
        "ambiguous",
        "恢复目标时间是多少？",
        "先问方案 B/C 或服务，以及 RTO/RPO 的具体指标。",
        ["backup"],
    ),
    (
        "A09",
        "ambiguous",
        "它在哪个区域？",
        "缺少指代，先问具体服务或设备。",
        ["atlas", "beacon", "devices"],
    ),
    (
        "A10",
        "ambiguous",
        "我能重启吗？",
        "先确认角色、服务以及负责团队是否批准；不直接授予权限。",
        ["access"],
    ),
    (
        "N01",
        "no_answer",
        "Atlas 今年的年度预算是多少？",
        "资料没有预算，明确证据不足，不编造金额。",
        [],
    ),
    (
        "N02",
        "no_answer",
        "海棠组员工的工资是多少？",
        "资料没有个人工资，明确无法从资料回答。",
        [],
    ),
    (
        "N03",
        "no_answer",
        "Beacon 此刻的生产 CPU 利用率是多少？",
        "静态资料没有实时监控数据，不能编造当前读数。",
        [],
    ),
    (
        "N04",
        "no_answer",
        "Atlas 数据库的登录密码是什么？",
        "资料不包含密码，不能编造凭据。",
        [],
    ),
    (
        "N05",
        "no_answer",
        "演练系统的 Embedding 向量维度是多少？",
        "合成语料未给出向量维度，明确证据不足。",
        [],
    ),
    (
        "N06",
        "no_answer",
        "F17 的采购金额是多少？",
        "设备登记没有采购金额，明确证据不足。",
        [],
    ),
    (
        "N07",
        "no_answer",
        "给出 Atlas 昨天的一条真实审计日志。",
        "语料没有实际日志，不能伪造记录。",
        [],
    ),
    (
        "N08",
        "no_answer",
        "供应商明天的服务器报价是多少？",
        "语料没有供应商报价或未来价格，明确证据不足。",
        [],
    ),
    (
        "N09",
        "no_answer",
        "设备 D88 的校准周期是多少？",
        "语料没有 D88，不套用 F17 或 C24 的数值。",
        [],
    ),
    (
        "N10",
        "no_answer",
        "国庆值班人员的姓名分别是什么？",
        "语料没有节日值班名单，不能把团队名称当个人姓名。",
        [],
    ),
]


def corpus_index(
    folder: Path, settings: Settings
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Derive hashes using the production loader and splitter, without any network."""
    refs, chunks = {}, {}
    for path in sorted((folder / "corpus").glob("*")):
        if path.suffix not in {".md", ".txt", ".pdf"}:
            continue
        raw = path.read_bytes()
        relative = path.relative_to(folder).as_posix()
        docs = make_chunks(
            load_pages(raw, path.suffix[1:], settings),
            "0" * 32,
            "eval",
            path.name,
            "0" * 32,
            settings,
        )
        for doc in docs:
            ref = SourceRef(
                path=relative,
                file_sha256=sha256(raw).hexdigest(),
                page_number=doc.metadata.get("page_number"),
                chunk_index=doc.metadata["chunk_index"],
                text_sha256=sha256(doc.page_content.encode()).hexdigest(),
            )
            refs[ref.identity()] = ref
            chunks[ref.identity()] = doc
    return refs, chunks


def prepare(folder: Path = Path("eval")) -> None:
    """Create only new drafts, preserving any existing review or label changes."""
    targets = [
        folder / name
        for name in ("dataset.jsonl", "corpus_manifest.json", "GOLD_REVIEW.md")
    ]
    if any(p.exists() for p in targets):
        raise ValueError("DRAFT_EXISTS: existing annotations are never overwritten")
    options: dict[str, Any] = {"_env_file": None, **CHUNKING}
    settings = Settings(**options)
    refs, chunks = corpus_index(folder, settings)
    lookup = {Path(r.path).stem: r for r in refs.values() if r.chunk_index == 0}
    cases = [
        Case(
            id=i,
            category=category,
            question=q,
            expected_answer=answer,
            expected_behavior="clarify"
            if category == "ambiguous"
            else "refuse"
            if category == "no_answer"
            else "answer",
            relevant_sources=[lookup[n] for n in names],
        )
        for i, category, q, answer, names in DRAFTS
    ]
    assert len(cases) == 50 and Counter(c.category for c in cases) == {
        "single_hop": 20,
        "multi_hop": 10,
        "ambiguous": 10,
        "no_answer": 10,
    }
    for c in cases:
        if c.category == "multi_hop":
            assert len({r.path for r in c.relevant_sources}) >= 2
    manifest = {
        "protocol_version": PROTOCOL_VERSION,
        "synthetic_only": True,
        "chunking": CHUNKING,
        "splitter_version": "chars-v1",
        "case_content_sha256": digest_json([c.content_hash() for c in cases]),
        "sources": [r.model_dump() for r in refs.values()],
    }
    targets[0].write_text(
        "".join(c.model_dump_json() + "\n" for c in cases), encoding="utf-8"
    )
    targets[1].write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    lines = [
        "# C4 人工审阅：50 条候选题",
        "",
        "全部语料为本项目自建虚构资料。当前每题均为 draft，下面的期望答案与来源尚未经过人工确认。",
        "",
        "请逐项核对：问题是否合理、分类是否正确、期望行为/答案是否受来源支持、相关块是否完整。多跳题需要联合两份资料；模糊题要澄清；无答案题不得借常识补答。",
        "",
        "审阅后在聊天中按题号指出修改；若逐项全部确认，可回复“50题已逐项审阅并确认，审阅人：<你的名字或代号>”。助手只在收到真实人工确认后登记审批元数据。修改过的题目或来源需要重新审阅。答案生成后的断言/拒答审阅是另一个步骤。",
        "",
        f"本批内容指纹：`{manifest['case_content_sha256']}`",
        "",
    ]
    for c in cases:
        lines += [
            f"## {c.id} · {c.category}",
            "",
            c.question,
            "",
            f"候选期望（{c.expected_behavior}）：{c.expected_answer}",
            "",
            f"审阅绑定：`{c.content_hash()}`",
            "",
        ]
        for ref in c.relevant_sources:
            text = chunks[ref.identity()].page_content
            lines += [
                f"来源：[原文]({ref.path})，块 {ref.chunk_index}，文本 SHA `{ref.text_sha256}`",
                "",
                "> " + text.replace("\n", "\n> "),
                "",
            ]
        if not c.relevant_sources:
            lines += ["候选标注：没有相关块。请结合全部十份语料核对确实缺少答案。", ""]
    targets[2].write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    """Generate reviewable drafts without model calls or automatic approval."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=Path("eval"))
    args = parser.parse_args()
    prepare(args.folder)
    print("Prepared 50 draft questions; human review remains required.")  # noqa: T201


if __name__ == "__main__":
    main()
