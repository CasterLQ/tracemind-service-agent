"""Read bounded same-scope graph paths and immutable original evidence."""

from collections import OrderedDict, defaultdict
from hashlib import sha256

from sqlalchemy import func, select

from retrieval_graph.contracts.graph_query import (
    MAX_SNAPSHOT_ASSERTIONS,
    MAX_SNAPSHOT_ENTITIES,
)
from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_access import access
from retrieval_graph.storage.graph_extractions import GraphExtractionStore
from retrieval_graph.storage.graph_models import GraphSnapshotRow
from retrieval_graph.storage.graph_snapshots import GraphSnapshots, verify_graph
from retrieval_graph.storage.models import ChunkRow, DocumentRow

PREDICATE_PRIORITY: dict[str, int] = {
    "REQUIRES_ACTION": 70,
    "RECOMMENDS_ACTION": 60,
    "TARGETS": 50,
    "HAS_SYMPTOM": 45,
    "INVOLVES_COMPONENT": 40,
    "DEFINES_FAULT": 20,
    "HAS_COMPONENT": 10,
}

CERTAINTY_PRIORITY: dict[str, int] = {
    "stated": 3,
    "conditional": 2,
    "possible": 1,
}

TOPOLOGY_CACHE_MAX_ENTRIES = 16
_TOPOLOGY_CACHE: OrderedDict[tuple[str, ...], tuple[object, dict, list]] = OrderedDict()


def clear_topology_cache() -> None:
    """Clear the process-local verified graph topology cache."""
    _TOPOLOGY_CACHE.clear()


def _edge_sort_key(item: tuple[dict, str, str]) -> tuple[int, int, str, str, str]:
    """Prioritize actionable fault-troubleshooting relations deterministically."""
    assertion, target, direction = item
    return (
        -PREDICATE_PRIORITY.get(str(assertion.get("predicate") or ""), 0),
        -CERTAINTY_PRIORITY.get(str(assertion.get("certainty") or "stated"), 0),
        str(assertion["assertion_id"]),
        str(target),
        str(direction),
    )


def scope_matches(source, request):
    """Compare authoritative equipment and manual identities exactly."""
    return (
        source["knowledge_model"] == request.knowledge_model
        and source["knowledge_version"] == request.knowledge_version
    )


def conflicts(assertions):
    """Expose opposite polarity under identical fact/condition keys without adjudication."""
    groups = defaultdict(list)
    for assertion in assertions:
        key = (
            assertion["subject"],
            assertion["predicate"],
            assertion["object"],
            tuple(sorted(c["quote"] for c in assertion["conditions"])),
        )
        groups[key].append(assertion)
    result = []
    for (subject, predicate, target, conditions), facts in groups.items():
        if {fact["polarity"] for fact in facts} == {"positive", "negative"}:
            result.append(
                {
                    "subject": subject,
                    "predicate": predicate,
                    "object": target,
                    "conditions": list(conditions),
                    "assertion_ids": sorted(f["assertion_id"] for f in facts),
                    "resolution": "unresolved",
                }
            )
    return result


def traverse(nodes, assertions, seed, request, *, max_fanout_per_node=None):
    """Expand deterministic weighted simple paths while enforcing fan-out and output budgets."""
    adjacency = defaultdict(list)
    for assertion in assertions:
        if assertion["predicate"] not in request.predicates:
            continue
        if request.direction in ("out", "both"):
            adjacency[assertion["subject"]].append(
                (assertion, assertion["object"], "forward")
            )
        if request.direction in ("in", "both"):
            adjacency[assertion["object"]].append(
                (assertion, assertion["subject"], "reverse")
            )
    for candidates in adjacency.values():
        candidates.sort(key=_edge_sort_key)
    selected_nodes = {seed["entity_id"]: seed}
    selected_assertions = {}
    paths, frontier = [], [([seed["entity_id"]], [])]
    reasons = []
    for _ in range(request.max_hops):
        following = []
        for path_nodes, hops in frontier:
            edges = adjacency[path_nodes[-1]]
            if max_fanout_per_node is not None and len(edges) > max_fanout_per_node:
                reasons.append("fanout_limit")
                edges = edges[:max_fanout_per_node]
            hard_stop = False
            for assertion, target, direction in edges:
                if target in path_nodes:
                    continue
                assertion_id = assertion["assertion_id"]
                step_limits = []
                if (
                    target not in selected_nodes
                    and len(selected_nodes) >= request.max_nodes
                ):
                    step_limits.append("node_limit")
                if (
                    assertion_id not in selected_assertions
                    and len(selected_assertions) >= request.max_assertions
                ):
                    step_limits.append("assertion_limit")
                if len(paths) >= request.max_paths:
                    step_limits.append("path_limit")
                if step_limits:
                    reasons.extend(step_limits)
                    hard_stop = True
                    break
                selected_nodes[target] = nodes[target]
                selected_assertions[assertion_id] = assertion
                next_nodes = path_nodes + [target]
                next_hops = hops + [
                    {
                        "assertion_id": assertion_id,
                        "from": path_nodes[-1],
                        "to": target,
                        "traversal": direction,
                    }
                ]
                paths.append({"nodes": next_nodes, "hops": next_hops})
                following.append((next_nodes, next_hops))
            if hard_stop:
                break
        if any(r in ("node_limit", "assertion_limit", "path_limit") for r in reasons):
            break
        frontier = following
    facts = list(selected_assertions.values())
    return {
        "nodes": list(selected_nodes.values()),
        "assertions": facts,
        "paths": paths,
        "conflicts": conflicts(facts),
        "conflict_check": "returned_assertions_only",
        "truncated": bool(reasons),
        "truncation_reasons": sorted(set(reasons)),
        "hint": "请缩小关系类型、查询深度或实体范围。" if reasons else None,
    }


class GraphReader:
    """Borrow SQL authorization and sealed-snapshot validation for query-role reads."""

    def __init__(self, metadata):
        """Share the query application's transactional metadata lifecycle."""
        self.metadata = metadata

    async def _cache_key(self, session, version, graph, request):
        """Build a live SQL freshness fingerprint before serving any cached topology."""
        snapshot = await session.get(GraphSnapshotRow, graph["snapshot_id"])
        if snapshot is None or snapshot.content_hash != graph.get("content_hash"):
            return None
        doc_ids = [fact["document_id"] for fact in version.manifest.get("documents", [])]
        if not doc_ids:
            return None
        doc_rows = list(
            await session.execute(
                select(
                    DocumentRow.document_id,
                    DocumentRow.knowledge_model,
                    DocumentRow.knowledge_version,
                    DocumentRow.generation,
                )
                .where(DocumentRow.document_id.in_(doc_ids))
                .order_by(DocumentRow.document_id)
            )
        )
        chunk_stats = (
            await session.execute(
                select(
                    func.count(ChunkRow.chunk_id),
                    func.coalesce(func.sum(func.length(ChunkRow.text)), 0),
                ).where(ChunkRow.user_id == "kb:" + version.version_id)
            )
        ).one()
        doc_sig = sha256(
            "|".join(
                f"{did}:{model}:{ver}:{gen}" for did, model, ver, gen in doc_rows
            ).encode("utf-8")
        ).hexdigest()[:16]
        return (
            version.knowledge_base_id,
            version.version_id,
            str(version.manifest_hash or ""),
            snapshot.snapshot_id,
            snapshot.content_hash,
            request.knowledge_model,
            request.knowledge_version,
            str(chunk_stats[0]),
            str(chunk_stats[1]),
            doc_sig,
        )

    async def read_facts(self, session, user, kb, version_id, request):
        """Return already validated same-scope facts to bounded query consumers."""
        version = await GraphSnapshots(self.metadata).version(
            session, user, kb, version_id
        )
        graph = version.manifest.get("graph") if version.manifest else None
        if not graph:
            raise AppError("GRAPH_NOT_READY", "本版本尚无可读取的图谱快照。", 409)
        if graph["snapshot_id"] != request.snapshot_id:
            raise AppError(
                "GRAPH_SNAPSHOT_CHANGED", "图谱快照已变化，请刷新后重试。", 409
            )
        if (
            graph["entity_count"] > MAX_SNAPSHOT_ENTITIES
            or graph["assertion_count"] > MAX_SNAPSHOT_ASSERTIONS
        ):
            raise AppError(
                "GRAPH_CAPACITY_LIMIT", "图谱超过当前读取容量，请缩小知识版本。", 413
            )
        use_cache = bool(
            getattr(getattr(self.metadata, "settings", None), "graph_topology_cache_enabled", True)
        )
        cache_key = (
            await self._cache_key(session, version, graph, request)
            if use_cache
            else None
        )
        if cache_key is not None and cache_key in _TOPOLOGY_CACHE:
            _TOPOLOGY_CACHE.move_to_end(cache_key)
            snapshot_meta, cached_nodes, cached_assertions = _TOPOLOGY_CACHE[cache_key]
            return version, snapshot_meta, cached_nodes, cached_assertions

        snapshot, _, entity_rows, assertion_rows = await verify_graph(
            session, version, include_facts=True
        )
        nodes = {}
        for row in entity_rows:
            occurrences = row.payload["occurrences"]
            if scope_matches(occurrences[0]["source"], request):
                if any(
                    not scope_matches(occurrence["source"], request)
                    for occurrence in occurrences
                ):
                    raise AppError(
                        "GRAPH_SNAPSHOT_INVALID", "实体出现位置跨越资料范围。", 409
                    )
                nodes[row.entity_id] = row.payload
        assertions = []
        for row in assertion_rows:
            if scope_matches(row.payload["source"], request):
                if (
                    row.payload["subject"] not in nodes
                    or row.payload["object"] not in nodes
                ):
                    raise AppError(
                        "GRAPH_SNAPSHOT_INVALID", "关系端点不属于同一资料范围。", 409
                    )
                assertions.append(row.payload)
        if cache_key is not None:
            snapshot_meta = type(
                "CachedSnapshot",
                (),
                {
                    "snapshot_id": snapshot.snapshot_id,
                    "content_hash": snapshot.content_hash,
                },
            )()
            _TOPOLOGY_CACHE[cache_key] = (snapshot_meta, nodes, assertions)
            while len(_TOPOLOGY_CACHE) > TOPOLOGY_CACHE_MAX_ENTRIES:
                _TOPOLOGY_CACHE.popitem(last=False)
        return version, snapshot, nodes, assertions

    async def query(self, user, kb, version_id, request):
        """Locate a scoped seed and return provenance-preserving bounded paths."""
        async with self.metadata.uow() as session:
            version, snapshot, nodes, assertions = await self.read_facts(
                session, user, kb, version_id, request
            )
            candidates = [
                node
                for node in nodes.values()
                if (
                    node["entity_id"] == request.entity_id
                    if request.entity_id
                    else node["name"] == request.entity_name
                )
                and (request.entity_type is None or node["type"] == request.entity_type)
            ]
            if not candidates:
                raise AppError("NOT_FOUND", "实体不存在或不属于指定资料范围。", 404)
            if len(candidates) > 1:
                raise AppError(
                    "GRAPH_ENTITY_AMBIGUOUS",
                    "实体名称存在歧义，请指定类型或实体ID。",
                    409,
                )
            seed = candidates[0]
            result = traverse(nodes, assertions, seed, request)
            await access(session, user, kb, lock=True)
            return {
                "schema_version": 1,
                "version_id": version_id,
                "manifest_hash": version.manifest_hash,
                "snapshot_id": snapshot.snapshot_id,
                "content_hash": snapshot.content_hash,
                "scope": {
                    "knowledge_model": request.knowledge_model,
                    "knowledge_version": request.knowledge_version,
                },
                "seed_id": seed["entity_id"],
                "max_hops": request.max_hops,
                "reviewed": bool(
                    version.review_note
                    and version.review_manifest_hash == version.manifest_hash
                ),
                **result,
            }

    async def evidence(self, user, kb, version_id, request):
        """Resolve a fact-owned chunk and verify exact spans before showing its text."""
        async with self.metadata.uow() as session:
            version, snapshot, nodes, assertions = await self.read_facts(
                session, user, kb, version_id, request
            )
            if request.assertion_id:
                assertion = next(
                    (
                        a
                        for a in assertions
                        if a["assertion_id"] == request.assertion_id
                    ),
                    None,
                )
                occurrences = (
                    [
                        {
                            "source": assertion["source"],
                            "spans": assertion["evidence"] + assertion["conditions"],
                        }
                    ]
                    if assertion
                    else []
                )
            else:
                entity = nodes.get(request.entity_id)
                occurrences = (
                    [
                        {"source": o["source"], "spans": o["mentions"]}
                        for o in entity["occurrences"]
                    ]
                    if entity
                    else []
                )
            if request.chunk_id:
                occurrences = [
                    o
                    for o in occurrences
                    if o["source"]["chunk_id"] == request.chunk_id
                ]
            if not occurrences:
                raise AppError("NOT_FOUND", "图谱证据不存在或不属于指定资料范围。", 404)
            if len(occurrences) > 1:
                raise AppError(
                    "GRAPH_EVIDENCE_AMBIGUOUS",
                    "实体有多个原文位置，请指定chunk_id。",
                    409,
                )
            occurrence = occurrences[0]
            source, _ = await GraphExtractionStore(self.metadata).source(
                session, user, kb, version_id, occurrence["source"]["chunk_id"], "read"
            )
            if source.model_dump(exclude={"text"}) != occurrence["source"] or any(
                source.text[s["start"] : s["end"]] != s["quote"]
                for s in occurrence["spans"]
            ):
                raise AppError(
                    "GRAPH_SOURCE_CHANGED", "图谱证据或原文跨度校验失败。", 409
                )
            await access(session, user, kb, lock=True)
            return {
                "snapshot_id": snapshot.snapshot_id,
                "manifest_hash": version.manifest_hash,
                "source": source.model_dump(),
                "spans": occurrence["spans"],
            }
