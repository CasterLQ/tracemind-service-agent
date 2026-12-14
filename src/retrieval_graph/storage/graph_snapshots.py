"""Seal and read bounded graph snapshots under the existing library authorization."""

from copy import deepcopy
from uuid import uuid4

from sqlalchemy import select

from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_access import access
from retrieval_graph.storage.graph_models import (
    GraphAssertionRow,
    GraphEntityRow,
    GraphQualityRow,
    GraphSnapshotRow,
)
from retrieval_graph.storage.manifests import digest, verify_documents, verify_hash
from retrieval_graph.storage.models import DocumentRow
from retrieval_graph.storage.versions import VersionRow


def source_manifest(manifest):
    """Recover the original sealed source manifest without a graph hash cycle."""
    if manifest["schema_version"] == 2:
        return deepcopy(manifest)
    result = {k: deepcopy(v) for k, v in manifest.items() if k != "graph"}
    result["schema_version"] = 2
    result["revision"] = manifest["graph"]["source_revision"]
    return result


def graph_payload(source_hash, profile, entities, assertions):
    """Canonicalize the complete graph for immutable content hashing."""
    return {
        "source_hash": source_hash,
        "profile": profile,
        "entities": sorted(entities, key=lambda x: x["entity_id"]),
        "assertions": sorted(assertions, key=lambda x: x["assertion_id"]),
    }


async def verify_graph(session, version, *, include_facts=False):
    """Validate relational facts, report and frozen source binding before use."""
    manifest = verify_hash(version)
    graph = manifest.get("graph")
    if not graph:
        return None
    scopes = {s["source_id"]: s["profile"] for s in manifest["sources"]}
    for fact in manifest["documents"]:
        document = await session.get(DocumentRow, fact["document_id"])
        expected = scopes[fact["source_id"]]
        if (
            document is None
            or not document.knowledge_model
            or not document.knowledge_version
            or document.knowledge_model != expected.get("knowledge_model")
            or document.knowledge_version != expected.get("knowledge_version")
        ):
            raise AppError(
                "GRAPH_SOURCE_CHANGED", "图谱资料型号或版本范围已变化。", 409
            )
    snapshot = await session.get(GraphSnapshotRow, graph["snapshot_id"])
    report = await session.get(GraphQualityRow, graph["report_id"])
    if (
        snapshot is None
        or report is None
        or snapshot.knowledge_base_id != version.knowledge_base_id
        or snapshot.version_id != version.version_id
        or report.snapshot_id != snapshot.snapshot_id
        or snapshot.source_hash != graph["source_manifest_hash"]
        or digest(source_manifest(manifest)) != snapshot.source_hash
        or digest(snapshot.profile) != graph["profile_hash"]
        or digest(report.payload) != report.content_hash
        or report.content_hash != graph["report_hash"]
    ):
        raise AppError("GRAPH_SNAPSHOT_INVALID", "图谱快照或质量报告校验失败。", 409)
    entities = list(
        await session.scalars(
            select(GraphEntityRow)
            .where(GraphEntityRow.snapshot_id == snapshot.snapshot_id)
            .order_by(GraphEntityRow.entity_id)
        )
    )
    assertions = list(
        await session.scalars(
            select(GraphAssertionRow)
            .where(GraphAssertionRow.snapshot_id == snapshot.snapshot_id)
            .order_by(GraphAssertionRow.assertion_id)
        )
    )
    for entity in entities:
        source = entity.payload["occurrences"][0]["source"]
        if (
            entity.entity_id != entity.payload["entity_id"]
            or entity.entity_type != entity.payload["type"]
            or entity.knowledge_model != source["knowledge_model"]
            or entity.knowledge_version != source["knowledge_version"]
        ):
            raise AppError("GRAPH_SNAPSHOT_INVALID", "图谱实体索引校验失败。", 409)
    for assertion in assertions:
        source = assertion.payload["source"]
        if (
            assertion.assertion_id != assertion.payload["assertion_id"]
            or assertion.predicate != assertion.payload["predicate"]
            or assertion.knowledge_model != source["knowledge_model"]
            or assertion.knowledge_version != source["knowledge_version"]
        ):
            raise AppError("GRAPH_SNAPSHOT_INVALID", "图谱断言索引校验失败。", 409)
    payload = graph_payload(
        snapshot.source_hash,
        snapshot.profile,
        [e.payload for e in entities],
        [a.payload for a in assertions],
    )
    if (
        digest(payload) != snapshot.content_hash
        or snapshot.content_hash != graph["content_hash"]
        or len(entities) != snapshot.entity_count
        or len(assertions) != snapshot.assertion_count
        or len(entities) != graph["entity_count"]
        or len(assertions) != graph["assertion_count"]
    ):
        raise AppError("GRAPH_SNAPSHOT_INVALID", "图谱实体或断言内容校验失败。", 409)
    if include_facts:
        return snapshot, report, entities, assertions
    return snapshot, report


class GraphSnapshots:
    """Expose immutable graph facts after current library and version checks."""

    def __init__(self, metadata):
        """Borrow the shared transactional metadata lifecycle."""
        self.metadata = metadata

    async def version(self, session, user, kb, version_id, *, lock=False):
        """Resolve a currently authorized version and verify its original chunks."""
        await access(session, user, kb, lock=lock)
        version = await session.get(VersionRow, version_id)
        if version is None or version.knowledge_base_id != kb:
            raise AppError("NOT_FOUND", "知识版本不存在或不可访问。", 404)
        if version.manifest is not None:
            await verify_documents(session, verify_hash(version), lock=lock)
        return version

    async def summary(self, user, kb, version_id):
        """Return graph availability and the verified manifest reference."""
        async with self.metadata.uow() as session:
            version = await self.version(session, user, kb, version_id)
            verified = (
                await verify_graph(session, version) if version.manifest else None
            )
            return {
                "enabled": bool(verified),
                "version_id": version_id,
                "graph": version.manifest.get("graph") if verified else None,
            }

    async def listing(
        self,
        user,
        kb,
        version_id,
        kind,
        *,
        offset=0,
        limit=50,
        entity_type=None,
        predicate=None,
        model=None,
        knowledge_version=None,
    ):
        """Page stable identities using server-owned equality predicates."""
        if (
            kind not in {"entities", "assertions"}
            or not 0 <= offset <= 100000
            or not 1 <= limit <= 100
        ):
            raise AppError("INVALID_GRAPH_QUERY", "图谱列表参数无效。", 422)
        async with self.metadata.uow() as session:
            version = await self.version(session, user, kb, version_id)
            verified = (
                await verify_graph(session, version) if version.manifest else None
            )
            if verified is None:
                return {"items": [], "offset": offset, "next_offset": None}
            snapshot, _ = verified
            row_type = GraphEntityRow if kind == "entities" else GraphAssertionRow
            identity = (
                row_type.entity_id if kind == "entities" else row_type.assertion_id
            )
            query = select(row_type).where(row_type.snapshot_id == snapshot.snapshot_id)
            if model:
                query = query.where(row_type.knowledge_model == model)
            if knowledge_version:
                query = query.where(row_type.knowledge_version == knowledge_version)
            if kind == "entities" and entity_type:
                query = query.where(row_type.entity_type == entity_type)
            if kind == "assertions" and predicate:
                query = query.where(row_type.predicate == predicate)
            rows = list(
                await session.scalars(
                    query.order_by(identity).offset(offset).limit(limit + 1)
                )
            )
            return {
                "items": [r.payload for r in rows[:limit]],
                "offset": offset,
                "next_offset": offset + limit if len(rows) > limit else None,
            }

    async def quality(self, user, kb, version_id):
        """Expose measured structural evidence and separately recorded human review."""
        async with self.metadata.uow() as session:
            version = await self.version(session, user, kb, version_id)
            verified = (
                await verify_graph(session, version) if version.manifest else None
            )
            if verified is None:
                raise AppError("GRAPH_NOT_READY", "本版本尚无图谱快照。", 409)
            _, report = verified
            return {
                "report_id": report.report_id,
                "report_hash": report.content_hash,
                "report": report.payload,
                "human_review": {
                    "reviewer_id": version.reviewer_id,
                    "note": version.review_note,
                    "manifest_hash": version.review_manifest_hash,
                    "reviewed_at": version.reviewed_at.isoformat() + "Z"
                    if version.reviewed_at
                    else None,
                }
                if version.review_note
                else None,
            }

    async def seal(self, session, version, units, profile):
        """Write graph rows and the new manifest in the caller's guarded transaction."""
        base = source_manifest(verify_hash(version))
        source_hash = digest(base)
        await verify_documents(session, base)
        planned = {c["chunk_id"] for d in base["documents"] for c in d["chunks"]}
        if (
            not planned
            or len(units) != len(planned)
            or {u["chunk_id"] for u in units} != planned
        ):
            raise AppError("GRAPH_COVERAGE_INVALID", "图谱须覆盖本版本全部分块。", 409)
        entities, assertions = {}, {}
        for unit in units:
            result = unit["result"]
            if (
                unit["status"] != "completed"
                or unit["profile"] != profile
                or not result
                or unit["source"]["manifest_hash"] != source_hash
                or unit["source"]["version_id"] != version.version_id
                or unit["source"]["knowledge_base_id"] != version.knowledge_base_id
                or result["source"]
                != {k: v for k, v in unit["source"].items() if k != "text"}
                or digest({k: v for k, v in result.items() if k != "content_hash"})
                != result["content_hash"]
            ):
                raise AppError(
                    "GRAPH_OUTPUT_INVALID", "图谱候选内容或来源校验失败。", 409
                )
            for entity in result["entities"]:
                occurrence = {
                    "source": entity["source"],
                    "mentions": entity["mentions"],
                }
                merged = entities.setdefault(
                    entity["entity_id"],
                    {
                        k: deepcopy(v)
                        for k, v in entity.items()
                        if k not in {"source", "mentions"}
                    }
                    | {"occurrences": []},
                )
                if occurrence not in merged["occurrences"]:
                    merged["occurrences"].append(occurrence)
            for assertion in result["assertions"]:
                assertions[assertion["assertion_id"]] = deepcopy(assertion)
        for entity in entities.values():
            entity["occurrences"].sort(
                key=lambda x: (x["source"]["chunk_id"], digest(x))
            )
        if any(
            a["subject"] not in entities or a["object"] not in entities
            for a in assertions.values()
        ):
            raise AppError("GRAPH_OUTPUT_INVALID", "图谱断言端点缺失。", 409)
        payload = graph_payload(
            source_hash, profile, list(entities.values()), list(assertions.values())
        )
        sid, rid = uuid4().hex, uuid4().hex
        content_hash = digest(payload)
        snapshot = GraphSnapshotRow(
            snapshot_id=sid,
            knowledge_base_id=version.knowledge_base_id,
            version_id=version.version_id,
            source_hash=source_hash,
            content_hash=content_hash,
            profile=profile,
            unit_ids=[u["unit_id"] for u in units],
            entity_count=len(entities),
            assertion_count=len(assertions),
        )
        session.add(snapshot)
        await session.flush()
        for entity in payload["entities"]:
            source = entity["occurrences"][0]["source"]
            session.add(
                GraphEntityRow(
                    snapshot_id=sid,
                    entity_id=entity["entity_id"],
                    entity_type=entity["type"],
                    knowledge_model=source["knowledge_model"],
                    knowledge_version=source["knowledge_version"],
                    payload=entity,
                )
            )
        for assertion in payload["assertions"]:
            source = assertion["source"]
            session.add(
                GraphAssertionRow(
                    snapshot_id=sid,
                    assertion_id=assertion["assertion_id"],
                    predicate=assertion["predicate"],
                    knowledge_model=source["knowledge_model"],
                    knowledge_version=source["knowledge_version"],
                    payload=assertion,
                )
            )
        report = {
            "schema_version": 1,
            "snapshot_id": sid,
            "content_hash": content_hash,
            "source_manifest_hash": source_hash,
            "profile_hash": digest(profile),
            "covered_chunks": len(units),
            "planned_chunks": len(planned),
            "entity_count": len(entities),
            "assertion_count": len(assertions),
            "structural_passed": True,
            "http_calls": sum(u["http_calls"] for u in units),
            "semantic_review": None,
            "entity_precision": None,
            "entity_recall": None,
            "relation_precision": None,
            "relation_recall": None,
        }
        session.add(
            GraphQualityRow(
                report_id=rid,
                snapshot_id=sid,
                content_hash=digest(report),
                payload=report,
            )
        )
        manifest = deepcopy(base)
        manifest.update(
            schema_version=3,
            revision=version.manifest_revision + 1,
            graph={
                "enabled": True,
                "snapshot_id": sid,
                "content_hash": content_hash,
                "source_manifest_hash": source_hash,
                "source_revision": base["revision"],
                "profile_hash": digest(profile),
                "entity_count": len(entities),
                "assertion_count": len(assertions),
                "report_id": rid,
                "report_hash": digest(report),
            },
        )
        version.manifest, version.manifest_hash, version.manifest_revision = (
            manifest,
            digest(manifest),
            manifest["revision"],
        )
        version.check = {"passed": False}
        (
            version.review_note,
            version.reviewer_id,
            version.review_manifest_hash,
            version.reviewed_at,
        ) = "", None, None, None
        await session.flush()
        return manifest
