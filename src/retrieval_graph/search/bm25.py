"""Deterministic small-corpus BM25 with versioned Chinese tokenization."""

import math
import re
from collections import Counter

from langchain_core.documents import Document

from retrieval_graph.search.models import SearchHit


def terms(text: str) -> list[str]:
    """Extract Latin words and Han unigrams/bigrams (han-bigram-v1)."""
    output: list[str] = []
    for match in re.finditer(r"[a-zA-Z0-9_]+|[\u3400-\u9fff]+", text.lower()):
        token = match.group()
        if "\u3400" <= token[0] <= "\u9fff":
            output.extend(token)
            output.extend(token[i : i + 2] for i in range(len(token) - 1))
        else:
            output.append(token)
    return output


def rank(query: str, documents: list[Document], k: int) -> list[SearchHit]:
    """Rank only this caller's complete, bounded SQL corpus."""
    query_terms = list(dict.fromkeys(terms(query)))[:64]
    if not documents or not query_terms:
        return []
    counts = [Counter(terms(d.page_content)) for d in documents]
    lengths = [sum(c.values()) for c in counts]
    average = sum(lengths) / len(counts) or 1
    df = Counter(t for c in counts for t in query_terms if c[t])
    hits = []
    for doc, count, length in zip(documents, counts, lengths):
        score = 0.0
        for term in query_terms:
            tf = count[term]
            if tf:
                idf = math.log1p((len(counts) - df[term] + 0.5) / (df[term] + 0.5))
                score += idf * tf * 2.5 / (tf + 1.5 * (0.25 + 0.75 * length / average))
        if score > 0:
            hits.append(
                SearchHit(
                    str(doc.metadata["chunk_id"]),
                    str(doc.metadata["generation"]),
                    score,
                )
            )
    return sorted(hits, key=lambda h: (-h.score, h.chunk_id))[:k]
