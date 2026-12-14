"""Recall source-complete graph paths under trusted conversation identity and scope."""

from retrieval_graph.contracts.graph_query import GraphQueryInput, GraphScope
from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_access import access
from retrieval_graph.knowledge_identity import (
    index_scope,
    knowledge_actor,
    session_owner,
)
from retrieval_graph.knowledge_scope import current_scope
from retrieval_graph.search.entity_linking import link_entities, matches_term
from retrieval_graph.storage.graph_reader import (
    PREDICATE_PRIORITY,
    GraphReader,
    traverse,
)
from retrieval_graph.storage.manifests import verify_hash
from retrieval_graph.storage.versions import VersionRow

RECOVERABLE = {
    "GRAPH_CONTEXT_REQUIRED",
    "GRAPH_SCOPE_REQUIRED",
    "GRAPH_NOT_READY",
    "GRAPH_ENTITY_NOT_FOUND",
    "GRAPH_ENTITY_AMBIGUOUS",
    "GRAPH_CAPACITY_LIMIT",
    "GRAPH_SNAPSHOT_INVALID",
    "GRAPH_SOURCE_CHANGED",
    "GRAPH_RECALL_TIMEOUT",
    "STORAGE_UNAVAILABLE",
}


def matches_name(name, query):
    """Match exact names without allowing a short code inside another identifier."""
    return matches_term(name, query)


class GraphRecall:
    """Reuse a validated graph once per retrieval or provenance recheck."""

    def __init__(self, metadata):
        """Borrow the query application's protected SQL lifecycle."""
        self.metadata = metadata

    async def _facts(self, session, user):
        binding, actor, scope = (
            index_scope.get(),
            knowledge_actor.get(),
            current_scope.get(),
        )
        if binding is None or actor is None or session_owner(binding[0], actor) != user:
            raise AppError("GRAPH_CONTEXT_REQUIRED", "图谱增强需要知识库会话。", 409)
        if scope is None:
            raise AppError(
                "GRAPH_SCOPE_REQUIRED", "图谱增强需要明确的型号和手册版本。", 409
            )
        kb, version_id = binding
        await access(session, actor, kb, lock=True)
        version = await session.get(VersionRow, version_id)
        if (
            version is None
            or version.knowledge_base_id != kb
            or version.manifest is None
        ):
            raise AppError("GRAPH_NOT_READY", "会话固定版本尚无图谱。", 409)
        graph = verify_hash(version).get("graph")
        if not graph:
            raise AppError("GRAPH_NOT_READY", "会话固定版本尚无图谱。", 409)
        request = GraphScope(snapshot_id=graph["snapshot_id"], **scope.model_dump())
        facts = await GraphReader(self.metadata).read_facts(
            session, actor, kb, version_id, request
        )
        return actor, kb, request, facts

    async def recall(self, user, query, *, maximum_chunks):
        """Select complete paths before consuming the existing evidence-count budget."""
        async with self.metadata.uow() as session:
            (
                actor,
                kb,
                scope,
                (version, snapshot, nodes, assertions),
            ) = await self._facts(session, user)
            linked_seeds, disambiguated = link_entities(query, nodes, max_seeds=2)
            if not linked_seeds:
                raise AppError(
                    "GRAPH_ENTITY_NOT_FOUND", "问题未匹配到图谱实体。", 409
                )
            by_id = {a["assertion_id"]: a for a in assertions}
            max_fanout = getattr(
                getattr(self.metadata, "settings", None),
                "graph_max_fanout_per_node",
                8,
            )
            proposed = []
            seen = set()
            fanout_truncated = False
            for linked in linked_seeds:
                seed = linked.node
                request = GraphQueryInput(
                    **scope.model_dump(),
                    entity_id=seed["entity_id"],
                    max_nodes=24,
                    max_assertions=32,
                    max_paths=16,
                )
                expanded = traverse(
                    nodes,
                    assertions,
                    seed,
                    request,
                    max_fanout_per_node=max_fanout,
                )
                if "fanout_limit" in expanded["truncation_reasons"]:
                    fanout_truncated = True
                for path in expanded["paths"]:
                    identity = tuple(h["assertion_id"] for h in path["hops"])
                    if identity in seen:
                        continue
                    seen.add(identity)
                    facts = [by_id[h["assertion_id"]] for h in path["hops"]]
                    chunks = list(dict.fromkeys(a["source"]["chunk_id"] for a in facts))
                    weight = sum(
                        PREDICATE_PRIORITY.get(str(a.get("predicate") or ""), 0)
                        for a in facts
                    )
                    proposed.append(
                        {
                            "snapshot_id": snapshot.snapshot_id,
                            "content_hash": snapshot.content_hash,
                            "version_id": version.version_id,
                            **scope.model_dump(exclude={"snapshot_id"}),
                            "nodes": [
                                {
                                    "entity_id": nid,
                                    "name": nodes[nid]["name"],
                                    "type": nodes[nid]["type"],
                                }
                                for nid in path["nodes"]
                            ],
                            "hops": path["hops"],
                            "assertions": facts,
                            "chunk_ids": chunks,
                            "_weight": weight,
                        }
                    )
            proposed.sort(
                key=lambda path: (
                    -len(path["hops"]),
                    -path["_weight"],
                    tuple(h["assertion_id"] for h in path["hops"]),
                )
            )
            paths, chunk_ids = [], []
            for path in proposed:
                union = list(dict.fromkeys([*chunk_ids, *path["chunk_ids"]]))
                if len(union) > maximum_chunks:
                    continue
                clean_path = {k: v for k, v in path.items() if k != "_weight"}
                paths.append(clean_path)
                chunk_ids = union
                if len(paths) == 4:
                    break
            await access(session, actor, kb, lock=True)
            return {
                "paths": paths,
                "chunk_ids": chunk_ids,
                "matched_entities": len(linked_seeds),
                "seed_links": [
                    {
                        "entity_id": item.node["entity_id"],
                        "name": item.node["name"],
                        "type": item.node["type"],
                        "match_kind": item.match_kind,
                        "matched_term": item.matched_term,
                    }
                    for item in linked_seeds
                ],
                "disambiguated": disambiguated,
                "fanout_truncated": fanout_truncated,
                "truncated": len(paths) < len(proposed) or fanout_truncated,
                "snapshot_id": snapshot.snapshot_id,
                "content_hash": snapshot.content_hash,
            }

    async def revalidate(self, user, paths):
        """Reject stale or altered serialized paths before or after model generation."""
        if not paths:
            return
        async with self.metadata.uow() as session:
            (
                actor,
                kb,
                scope,
                (version, snapshot, nodes, assertions),
            ) = await self._facts(session, user)
            by_id = {a["assertion_id"]: a for a in assertions}
            for path in paths:
                if (
                    path["snapshot_id"] != snapshot.snapshot_id
                    or path["content_hash"] != snapshot.content_hash
                    or path["version_id"] != version.version_id
                    or path["knowledge_model"] != scope.knowledge_model
                    or path["knowledge_version"] != scope.knowledge_version
                    or any(
                        by_id.get(a["assertion_id"]) != a for a in path["assertions"]
                    )
                    or any(
                        {
                            key: nodes.get(n["entity_id"], {}).get(key)
                            for key in ("entity_id", "name", "type")
                        }
                        != n
                        for n in path["nodes"]
                    )
                ):
                    raise AppError(
                        "GRAPH_EVIDENCE_CHANGED", "图谱路径已变化，需重新检索。", 409
                    )
                node_ids = [n["entity_id"] for n in path["nodes"]]
                if (
                    not 1 <= len(path["assertions"]) <= 2
                    or len(path["hops"]) != len(path["assertions"])
                    or len(node_ids) != len(path["hops"]) + 1
                    or len(set(node_ids)) != len(node_ids)
                    or path["chunk_ids"]
                    != list(
                        dict.fromkeys(
                            a["source"]["chunk_id"] for a in path["assertions"]
                        )
                    )
                ):
                    raise AppError(
                        "GRAPH_EVIDENCE_CHANGED", "图谱路径结构已变化。", 409
                    )
                for index, (hop, assertion) in enumerate(
                    zip(path["hops"], path["assertions"], strict=True)
                ):
                    pair = node_ids[index : index + 2]
                    directions = {
                        (assertion["subject"], assertion["object"]): "forward",
                        (assertion["object"], assertion["subject"]): "reverse",
                    }
                    direction = directions.get(tuple(pair))
                    if (
                        hop
                        != {
                            "assertion_id": assertion["assertion_id"],
                            "from": pair[0],
                            "to": pair[1],
                            "traversal": direction,
                        }
                        or direction is None
                    ):
                        raise AppError(
                            "GRAPH_EVIDENCE_CHANGED", "图谱路径方向已变化。", 409
                        )
            await access(session, actor, kb, lock=True)


def tool_paths(tools):
    """Select only server-recorded graph paths from persisted tool observations."""
    return [path for tool in tools or [] for path in tool.get("graph_paths", [])]
