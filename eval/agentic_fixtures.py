"""Exercise policy control flow with an explicit deterministic offline substitute."""

import hashlib
import json
import math
import re
from typing import Any

from langchain_core.documents import Document

from retrieval_graph.providers.base import Completion

STOP = frozenset(
    "what which is are the a an of does do to for by used has should i use correct this environment in that have it its how long according minutes days".split()
)


def terms(text: str) -> set[str]:
    """Use only runtime input text, never the case's expected labels."""
    return {t for t in re.findall(r"[a-z0-9]+", text.lower()) if t not in STOP}


def vector(text: str) -> list[float]:
    """Hash lexical features into a deterministic synthetic 256-dimensional vector."""
    values = [0.0] * 256
    for word in terms(text):
        index = int(hashlib.sha256(word.encode()).hexdigest()[:8], 16) % len(values)
        values[index] += 1
    norm = math.sqrt(sum(x * x for x in values)) or 1
    return [x / norm for x in values]


class AgenticVectors:
    """Emulate scoped dense recall without a network or access to gold labels."""

    def __init__(self) -> None:
        """Start with no sources or vectors."""
        self.records: dict[str, tuple[Document, list[float]]] = {}

    async def ensure(self) -> None:
        """Keep schema creation in memory only."""

    async def health(self) -> str:
        """Identify the synthetic boundary explicitly."""
        return "agentic-fixture"

    async def upsert(self, docs: list[Document], vectors: list[list[float]]) -> None:
        """Store the exact documents provided by normal ingestion."""
        for doc, embedding in zip(docs, vectors):
            self.records[doc.metadata["chunk_id"]] = doc, embedding

    async def search(
        self, user: str, query: list[float], generations: list[str], k: int
    ) -> list[tuple[str, float]]:
        """Filter owner/generation and discard weak synthetic lexical matches."""
        scored = [
            (cid, sum(a * b for a, b in zip(query, emb)))
            for cid, (doc, emb) in self.records.items()
            if doc.metadata["user_id"] == user
            and doc.metadata["generation"] in generations
        ]
        return sorted((s for s in scored if s[1] >= 0.45), key=lambda pair: -pair[1])[
            :k
        ]

    async def delete(self, user: str, document_id: str, generation: str) -> None:
        """Delete only this user's exact source generation."""
        self.records = {
            cid: item
            for cid, item in self.records.items()
            if not (
                item[0].metadata["user_id"] == user
                and item[0].metadata["document_id"] == document_id
                and item[0].metadata["generation"] == generation
            )
        }

    async def close(self) -> None:
        """Own no network resources."""


def select_evidence(docs: list[dict[str, Any]], question: str) -> list[dict[str, Any]]:
    """Follow a backup alias only when the currently provided text contains it."""
    used_by = re.search(r"used by (\w+)", question, re.I)
    if used_by:
        source = next(
            (
                d
                for d in docs
                if used_by[1].lower() in d["text"].lower()
                and "uses backup" in d["text"].lower()
            ),
            None,
        )
        if source:
            alias = re.search(r"strategy (\w+)", source["text"], re.I)
            follow = next(
                (
                    d
                    for d in docs
                    if alias
                    and re.search(
                        r"strategy " + re.escape(alias[1]) + r"\b", d["text"], re.I
                    )
                    and "RTO" in d["text"]
                ),
                None,
            )
            return [source, follow] if follow else [source]
    ranked = sorted(docs, key=lambda d: -len(terms(question) & terms(d["text"])))
    if not ranked:
        return []
    subject = ranked[0]["text"].split()[0].lower()
    related = [d for d in ranked if d["text"].split()[0].lower() == subject]
    return related or ranked[:1]


class AgenticProvider:
    """Return deterministic decisions from supplied prompts; never load expectations."""

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Encode only the actual ingestion/search text."""
        return [vector(text) for text in texts]

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        json_output: bool = False,
        max_output_tokens: int | None = None,
    ) -> Completion:
        """Exercise the same plan, verify, rewrite and answer JSON boundaries."""
        system = messages[0]["content"]
        data = json.loads(messages[-1]["content"])
        question = data["question"]
        original = data.get("original_question", question)
        docs = json.loads(system.split("证据：", 1)[1]) if "证据：" in system else []
        if "adaptive_plan" in system:
            match = re.search(r"used by (\w+)", question, re.I)
            goals = (
                [
                    {
                        "id": "a",
                        "question": f"Which backup strategy does {match[1]} use?",
                    },
                    {"id": "b", "question": question, "depends_on": ["a"]},
                ]
                if match
                else [{"id": "a", "question": question}]
            )
            result: dict[str, Any] = {"objectives": goals}
        elif "adaptive_query" in system:
            text = " ".join(f["quote"] for f in data.get("dependency_facts", []))
            match = re.search(r"strategy (\w+)", text, re.I)
            result = {"query": f"Backup strategy {match[1]} RTO" if match else question}
        elif "adaptive_rewrite" in system:
            result = {"query": question.replace("listen socket", "ingress port")}
        elif "adaptive_verify" in system:
            ambiguous = "port" in question.lower() and any(
                phrase in question.lower()
                for phrase in ("should i", "is correct", "this environment")
            )
            selected = select_evidence(docs, original)
            dependency = re.search(r"used by (\w+)", original, re.I)
            if data["objective_id"] == "a" and dependency is not None:
                selected = [
                    d
                    for d in docs
                    if "uses backup" in d["text"]
                    and dependency[1].lower() in d["text"].lower()
                ][:1]
            conflict = len(selected) > 1 and all(
                "uses backup" not in d["text"] for d in selected
            )
            result = {
                "objective_id": data["objective_id"],
                "satisfied": bool(selected) and not ambiguous and not conflict,
                "evidence_refs": [
                    {
                        "chunk_id": d["chunk_id"],
                        "generation": d["generation"],
                        "quote": d["text"][:512],
                    }
                    for d in selected
                ],
                "conflict": conflict,
                "clarification": "Which service and environment do you mean?"
                if ambiguous
                else None,
            }
        elif "阶段 verify" in system:
            result = {"sufficient": bool(docs), "next_action": None}
        elif "阶段 rerank" in system:
            result = {"chunk_ids": [d["chunk_id"] for d in docs]}
        elif docs:
            selected = select_evidence(docs, question)
            result = {
                "answer": " ".join(d["text"] for d in selected),
                "chunk_ids": [d["chunk_id"] for d in selected],
            }
        else:
            return Completion(question, None, None)
        return Completion(json.dumps(result), None, None)

    async def close(self) -> None:
        """Own no supplier transport."""
