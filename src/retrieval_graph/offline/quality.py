"""Evaluate retrieval source hits without an online query runtime."""

from retrieval_graph.knowledge_scope import current_scope, parse_scope


class QualityChecker:
    """Reuse retrieval ports while keeping truth/semantic review separate."""

    def __init__(self, search):
        self.search = search

    async def check(self, owner, sources, samples, documents):
        results = []
        for sample in samples:
            profile = next(
                item["profile"]
                for item in sources
                if item["source_id"] == sample["source_id"]
            )
            token = current_scope.set(
                parse_scope(
                    profile.get("knowledge_model"), profile.get("knowledge_version")
                )
            )
            try:
                found = await self.search.search(owner, sample["question"], "dense")
            finally:
                current_scope.reset(token)
            results.append(
                {
                    "question": sample["question"],
                    "source_id": sample["source_id"],
                    "hit": any(
                        d.metadata["document_id"] == documents[sample["source_id"]]
                        for d in found.documents
                    ),
                }
            )
        return results
