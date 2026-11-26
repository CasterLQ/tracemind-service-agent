"""Read bounded same-scope graph paths and immutable original evidence."""

from collections import defaultdict

from retrieval_graph.contracts.graph_query import (
    MAX_SNAPSHOT_ASSERTIONS,
    MAX_SNAPSHOT_ENTITIES,
)
from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_access import access
from retrieval_graph.storage.graph_extractions import GraphExtractionStore
from retrieval_graph.storage.graph_snapshots import GraphSnapshots, verify_graph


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


def traverse(nodes, assertions, seed, request):
    """Expand deterministic simple paths while enforcing every output budget."""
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
        candidates.sort(key=lambda item: (item[0]["assertion_id"], item[1], item[2]))
    selected_nodes = {seed["entity_id"]: seed}
    selected_assertions = {}
    paths, frontier = [], [([seed["entity_id"]], [])]
    reasons = []
    for _ in range(request.max_hops):
        following = []
        for path_nodes, hops in frontier:
            for assertion, target, direction in adjacency[path_nodes[-1]]:
                if target in path_nodes:
                    continue
                assertion_id = assertion["assertion_id"]
                if (
                    target not in selected_nodes
                    and len(selected_nodes) >= request.max_nodes
                ):
                    reasons.append("node_limit")
                if (
                    assertion_id not in selected_assertions
                    and len(selected_assertions) >= request.max_assertions
                ):
                    reasons.append("assertion_limit")
                if len(paths) >= request.max_paths:
                    reasons.append("path_limit")
                if reasons:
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
            if reasons:
                break
        if reasons:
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
