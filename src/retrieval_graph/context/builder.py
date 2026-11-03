"""Build bounded chat messages without changing retained conversation records."""

import json
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from langchain_core.documents import Document

from retrieval_graph.errors import AppError


def encode(value: Any) -> str:
    """Use a stable serialization for both transmission and estimation."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def estimate(messages: list[dict[str, str]]) -> int:
    """Return conservative byte units, not a vendor tokenizer's exact count."""
    return len(encode(messages).encode("utf-8")) + 64 + 32 * len(messages)


@dataclass
class BuiltContext:
    """A projection and its safe accounting report."""

    messages: list[dict[str, str]]
    report: dict[str, Any]
    included_chunk_ids: list[str]


class ContextBuilder:
    """Keep required input intact, selecting optional content by whole items."""

    def __init__(self, limit: int, output: int) -> None:
        """Include the output reservation in the declared context envelope."""
        self.limit, self.output = limit, output

    def build(
        self,
        *,
        stage: str,
        system: str,
        question: str,
        history: list[dict[str, str]] | None = None,
        documents: list[Document] | None = None,
        tool_results: list[dict[str, Any]] | None = None,
        extra: dict[str, Any] | None = None,
        memories: list[dict[str, Any]] | None = None,
    ) -> BuiltContext:
        """Produce a fresh projection; evidence and history remain untrusted data."""
        selected: list[dict[str, str]] = []
        data: dict[str, Any] = {
            "question": question,
            **(extra or {}),
            "history": [],
            "tool_results": [],
            "summary": None,
            "memories": [],
        }

        def messages() -> list[dict[str, str]]:
            evidence = "证据：" + encode(selected) if selected else ""
            return [
                {"role": "system", "content": system + evidence},
                {"role": "user", "content": encode(data)},
            ]

        def fits() -> bool:
            return estimate(messages()) + self.output <= self.limit

        if not fits():
            raise AppError(
                "CONTEXT_LIMIT", "规则和当前请求已超过上下文预算，请缩短问题。", 413
            )
        for doc in documents or []:
            item = {"chunk_id": str(doc.metadata["chunk_id"]), "text": doc.page_content}
            if stage == "adaptive_verify":
                item["generation"] = str(doc.metadata["generation"])
            if any(d["chunk_id"] == item["chunk_id"] for d in selected):
                continue
            selected.append(item)
            if not fits():
                selected.pop()
        for tool in tool_results or []:
            data["tool_results"].append(tool)
            if not fits():
                data["tool_results"].pop()
        for memory in memories or []:
            data["memories"].append(memory)
            if len(encode(data["memories"]).encode("utf-8")) > 512 or not fits():
                data["memories"].pop()
        source = history or []
        kept = 0
        # Reserve space for a provenance-bearing excerpt when old history is omitted.
        history_ceiling = max(0, (self.limit - self.output - estimate(messages())) // 2)
        history_bytes = 0
        groups: list[list[dict[str, str]]] = []
        for item in source:
            if item.get("role") == "user" or not groups:
                groups.append([])
            groups[-1].append(dict(item))
        for group in reversed(groups):
            size = len(encode(group).encode("utf-8"))
            if size + history_bytes > history_ceiling:
                break
            data["history"] = group + data["history"]
            if not fits():
                data["history"] = data["history"][len(group) :]
                break
            history_bytes += size
            kept += len(group)
        omitted = source[: len(source) - kept]
        if omitted:
            entries = omitted[-2:]
            data["summary"] = {
                "version": "extractive-v1",
                "source_ids": [
                    m.get("id") or sha256(encode(m).encode()).hexdigest()[:16]
                    for m in entries
                ],
                "source_hash": sha256(encode(entries).encode()).hexdigest(),
                "text": "\n".join(m.get("content", "")[:60] for m in entries),
                "authority": "history_only",
            }
            if not fits():
                data["summary"] = None
        result = messages()
        report = {
            "stage": stage,
            "counter": "utf8-upper-v1",
            "estimated": True,
            "input_units": estimate(result),
            "output_reserved": self.output,
            "limit": self.limit,
            "dropped_documents": len(documents or []) - len(selected),
            "dropped_history": len(omitted),
            "summary_used": data["summary"] is not None,
            "dropped_memories": len(memories or []) - len(data["memories"]),
            "memory_units": len(encode(data["memories"]).encode("utf-8")),
        }
        return BuiltContext(result, report, [d["chunk_id"] for d in selected])
