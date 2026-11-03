"""Exercise an actual bounded graph with controlled model and search outputs."""

import json

import pytest

from retrieval_graph.providers.base import Completion
from retrieval_graph.search.models import SearchResult

pytestmark = pytest.mark.anyio


async def test_two_hop_queries_use_validated_source(client, runtime, monkeypatch):
    runtime.settings.agent_policy = "adaptive"
    await runtime.ingest("alice", "service.txt", b"Atlas uses strategy B.")
    await runtime.ingest("alice", "recovery.txt", b"Strategy B RTO is 90 minutes.")
    docs = await runtime.retrieve("alice", "all")
    service = next(d for d in docs if d.metadata["filename"] == "service.txt")
    recovery = next(d for d in docs if d.metadata["filename"] == "recovery.txt")
    queries = []

    async def search(self, user, query, mode):
        queries.append(query)
        return SearchResult([service if len(queries) == 1 else recovery], mode, mode)

    async def complete(messages, **kwargs):
        system = messages[0]["content"]
        if "adaptive_plan" in system:
            payload = {
                "objectives": [
                    {"id": "a", "question": "Atlas backup strategy"},
                    {"id": "b", "question": "recovery RTO", "depends_on": ["a"]},
                ]
            }
        elif "adaptive_query" in system:
            assert "strategy B" in json.dumps(messages)
            payload = {"query": "strategy B recovery RTO"}
        elif "adaptive_verify" in system:
            doc, oid = (service, "a") if len(queries) == 1 else (recovery, "b")
            assert doc.metadata["generation"] in system
            payload = {
                "objective_id": oid,
                "satisfied": True,
                "evidence_refs": [
                    {
                        "chunk_id": doc.metadata["chunk_id"],
                        "generation": doc.metadata["generation"],
                        "quote": doc.page_content,
                    }
                ],
            }
        else:
            payload = {
                "answer": "Atlas uses strategy B; its RTO is 90 minutes.",
                "chunk_ids": [d.metadata["chunk_id"] for d in docs],
            }
        return Completion(json.dumps(payload), 1, 1)

    monkeypatch.setattr("retrieval_graph.search.hybrid.SearchService.search", search)
    monkeypatch.setattr(runtime.provider, "complete", complete)
    response = await client.post(
        "/api/chat",
        json={"message": "How is Atlas recovered and how long does it take?"},
    )
    assert response.status_code == 200, response.text
    assert len(queries) == 2 and "strategy B" in queries[1]
    assert response.json()["outcome"] == "answered"
    assert len(response.json()["citations"]) == 2


@pytest.mark.parametrize("scenario", ["empty", "forged", "clarify"])
async def test_adaptive_terminal_paths(client, runtime, monkeypatch, scenario):
    runtime.settings.agent_policy = "adaptive"
    if scenario != "empty":
        await runtime.ingest("alice", "source.txt", b"Known facts only.")
    calls = []

    async def complete(messages, **kwargs):
        system = messages[0]["content"]
        calls.append(system)
        if "adaptive_plan" in system:
            payload = {"objectives": [{"id": "a", "question": "service port"}]}
        elif "adaptive_rewrite" in system:
            payload = {"query": "alternative port wording"}
        elif scenario == "clarify":
            payload = {
                "objective_id": "a",
                "satisfied": False,
                "clarification": "Which service do you mean?",
            }
        else:
            payload = {
                "objective_id": "a",
                "satisfied": True,
                "evidence_refs": [
                    {
                        "chunk_id": "a" * 32,
                        "generation": "b" * 32,
                        "quote": "forged fact",
                    }
                ],
            }
        return Completion(json.dumps(payload), 1, 1)

    monkeypatch.setattr(runtime.provider, "complete", complete)
    response = await client.post("/api/chat", json={"message": "What is the port?"})
    assert response.status_code == 200, response.text
    result = response.json()
    assert not result["citations"]
    assert result["outcome"] == (
        "needs_clarification" if scenario == "clarify" else "insufficient_evidence"
    )
    if scenario == "empty":
        assert result["agent_steps"] == 2
        assert sum("adaptive_rewrite" in s for s in calls) == 1
