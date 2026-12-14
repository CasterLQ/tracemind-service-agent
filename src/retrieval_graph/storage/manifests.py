"""Seal content-addressed index facts while retaining unknown legacy fields."""

import json
from hashlib import sha256

from sqlalchemy import select

from retrieval_graph.errors import AppError
from retrieval_graph.storage.models import ChunkRow, DocumentRow, IngestJobRow


def digest(value):
    """Hash the same canonical JSON representation as durable processing jobs."""
    return sha256(
        json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


def active_config(settings):
    """Identify the configured index without copying endpoint URLs or credentials."""
    return {
        "embedding_version": settings.embedding_version,
        "dimension": settings.embedding_dimension,
        "vector_target": sha256(
            f"{settings.milvus_uri}|{settings.milvus_collection}".encode()
        ).hexdigest()[:24],
    }


async def document_facts(session, owner, document_id, *, lock=True):
    """Read ready document/chunk identities, optionally under row locks."""
    doc_query = select(DocumentRow).where(DocumentRow.document_id == document_id)
    if lock:
        doc_query = doc_query.with_for_update().execution_options(
            populate_existing=True
        )
    doc = await session.scalar(doc_query)
    if doc is None or doc.user_id != owner or doc.status != "ready":
        raise AppError("VERSION_NOT_READY", "候选索引未就绪。", 409)
    chunk_query = (
        select(ChunkRow)
        .where(
            ChunkRow.document_id == doc.document_id,
            ChunkRow.user_id == owner,
            ChunkRow.generation == doc.generation,
        )
        .order_by(ChunkRow.chunk_id)
    )
    if lock:
        chunk_query = chunk_query.with_for_update()
    chunks = list(await session.scalars(chunk_query))
    if not chunks:
        raise AppError("VERSION_NOT_READY", "候选索引没有可核验分块。", 409)
    return {
        "document_id": doc.document_id,
        "generation": doc.generation,
        "embedding_version": doc.embedding_version,
        "sha256": doc.sha256,
        "chunk_count": len(chunks),
        "chunks": [
            {
                "chunk_id": chunk.chunk_id,
                "sha256": digest(
                    {
                        "text": chunk.text,
                        "metadata": chunk.info,
                        "page": chunk.page_number,
                        "index": chunk.chunk_index,
                    }
                ),
            }
            for chunk in chunks
        ],
    }


async def build_manifest(
    session, namespace, sources, settings, *, revision=1, legacy=False, documents=None
):
    """Describe actual retained SQL facts without inventing historical quality."""
    facts = []
    for item in sources:
        if documents is not None:
            doc_id = next(
                (
                    d["document_id"]
                    for d in documents
                    if d["source_id"] == item["source_id"]
                ),
                None,
            )
        else:
            job = (
                await session.get(IngestJobRow, item.get("job_id"))
                if item.get("job_id")
                else None
            )
            doc_id = job.document_id if job and job.status == "completed" else None
        if doc_id is None:
            raise AppError("VERSION_NOT_READY", "全部原件须有完成的构建记录。", 409)
        fact = await document_facts(session, "kb:" + namespace, doc_id)
        if fact["sha256"] != item["sha256"]:
            raise AppError("SOURCE_CHANGED", "构建与冻结原件不一致。", 409)
        fact.update(source_id=item["source_id"], job_id=item.get("job_id"))
        facts.append(fact)
    profiles = [
        {
            "source_id": s["source_id"],
            "sha256": s["sha256"],
            "filename": s["filename"],
            "profile": s.get("profile"),
            "parser": None
            if legacy
            else (
                "pypdf-text-v1"
                if s.get("profile", {}).get("source_type") == "pdf"
                else "utf8-text-v1"
            ),
            "cleaner": None if legacy else "basic-v1",
        }
        for s in sources
    ]
    config = active_config(settings)
    if any(d["embedding_version"] != config["embedding_version"] for d in facts) or any(
        not s.get("profile")
        or s["profile"].get("embedding_version") != config["embedding_version"]
        or s["profile"].get("vector_target") != config["vector_target"]
        for s in sources
    ):
        if not legacy:
            raise AppError(
                "VERSION_CONFIGURATION_UNAVAILABLE",
                "候选索引配置与当前服务不匹配。",
                409,
            )
        config = {"embedding_version": None, "dimension": None, "vector_target": None}
    return {
        "schema_version": 2,
        "origin": "legacy_sql_snapshot" if legacy else "processing_v2",
        "namespace": namespace,
        "revision": revision,
        "sealed": True,
        "sources": profiles,
        "sources_fingerprint": digest(
            [{k: v for k, v in s.items() if k != "job_id"} for s in sources]
        ),
        "config": config,
        "documents": facts,
        "document_count": len(facts),
        "chunk_count": sum(d["chunk_count"] for d in facts),
    }


def verify_hash(row):
    """Reject damaged, mismatched or unsupported sealed version metadata."""
    if (
        row.manifest is None
        or row.manifest.get("schema_version") not in (2, 3)
        or row.manifest.get("sealed") is not True
        or row.manifest_hash != digest(row.manifest)
        or row.manifest.get("namespace") != row.version_id
        or row.manifest.get("revision") != row.manifest_revision
    ):
        raise AppError("MANIFEST_INVALID", "版本清单校验失败。", 409)
    if row.manifest["schema_version"] == 3:
        graph = row.manifest.get("graph")
        required = {"enabled", "snapshot_id", "content_hash", "source_manifest_hash", "source_revision", "profile_hash", "entity_count", "assertion_count", "report_id", "report_hash"}
        if not isinstance(graph, dict) or set(graph) != required or graph.get("enabled") is not True:
            raise AppError("MANIFEST_INVALID", "图谱清单结构校验失败。", 409)
    return row.manifest


async def verify_documents(session, manifest, *, lock=True):
    """Require each pinned SQL generation and chunk hash to still match."""
    present_query = select(DocumentRow.document_id).where(
        DocumentRow.user_id == "kb:" + manifest["namespace"],
        DocumentRow.status == "ready",
    )
    if lock:
        present_query = present_query.with_for_update()
    present = set(await session.scalars(present_query))
    if present != {item["document_id"] for item in manifest["documents"]}:
        raise AppError("CHECK_CHANGED", "索引文档集合与封存清单不同。", 409)
    for item in manifest["documents"]:
        facts = await document_facts(
            session, "kb:" + manifest["namespace"], item["document_id"], lock=lock
        )
        if any(facts[key] != item[key] for key in facts):
            raise AppError("CHECK_CHANGED", "已封存的文档或分块发生变化。", 409)


def require_configuration(manifest, settings):
    """Resolve the installed configuration registry or fail before model calls."""
    if "snapshot_hash" in manifest or "sources" not in manifest:
        expected_hash = digest(
            {key: value for key, value in manifest.items() if key != "snapshot_hash"}
        )
        if manifest.get("snapshot_hash") != expected_hash:
            raise AppError("MANIFEST_INVALID", "兼容快照校验失败。", 409)
    expected = active_config(settings)
    config = manifest.get("config", {})
    if config != expected or any(
        item["embedding_version"] != expected["embedding_version"]
        for item in manifest.get("documents", [])
    ):
        raise AppError(
            "VERSION_CONFIGURATION_UNAVAILABLE",
            "当前查询服务不支持此版本的Embedding或索引配置。",
            409,
        )


async def ensure_legacy_manifest(session, row, settings, *, persist=True):
    """Map actual old explicit versions without fabricating reports or reviews."""
    if row.manifest is None:
        from retrieval_graph.storage.processing_models import (
            ArtifactRow,
            ProcessingJobRow,
        )

        built = await session.scalar(
            select(ProcessingJobRow)
            .where(
                ProcessingJobRow.knowledge_base_id == row.knowledge_base_id,
                ProcessingJobRow.kind == "build",
                ProcessingJobRow.status == "completed",
                ProcessingJobRow.input_data["version_id"].as_string() == row.version_id,
            )
            .order_by(ProcessingJobRow.created_at.desc())
            .limit(1)
        )
        artifact = (
            await session.get(ArtifactRow, built.result_id)
            if built and built.result_id
            else None
        )
        documents = None
        if artifact is not None:
            if (
                digest(artifact.payload) != artifact.sha256
                or artifact.input_fingerprint != built.input_fingerprint
            ):
                raise AppError("ARTIFACT_INVALID", "旧构建产物校验失败。", 409)
            documents = artifact.payload.get("documents")
        manifest = await build_manifest(
            session,
            row.version_id,
            row.sources,
            settings,
            legacy=True,
            revision=(row.manifest_revision or 0) + 1,
            documents=documents,
        )
        if not persist:
            return manifest
        row.manifest, row.manifest_hash, row.manifest_revision = (
            manifest,
            digest(manifest),
            manifest["revision"],
        )
    return verify_hash(row)


async def freeze_initial(session, library, settings):
    """Freeze initial SQL facts once, refusing to race an in-flight old build."""
    if library.legacy_manifest is not None:
        return library.legacy_manifest
    from retrieval_graph.storage.processing_models import ProcessingJobRow

    kb = library.knowledge_base_id
    active = await session.scalar(
        select(ProcessingJobRow.job_id)
        .where(
            ProcessingJobRow.knowledge_base_id == kb,
            ProcessingJobRow.kind == "build",
            ProcessingJobRow.status.in_(["queued", "running"]),
        )
        .with_for_update()
        .limit(1)
    )
    old = await session.scalar(
        select(IngestJobRow.job_id)
        .where(
            IngestJobRow.user_id == "kb:" + kb,
            IngestJobRow.status.in_(["queued", "running"]),
        )
        .with_for_update()
        .limit(1)
    )
    if active or old:
        raise AppError("BUILD_ACTIVE", "请等待初始索引构建结束，再冻结首个版本。", 409)
    ids = list(
        await session.scalars(
            select(DocumentRow.document_id)
            .where(DocumentRow.user_id == "kb:" + kb, DocumentRow.status == "ready")
            .order_by(DocumentRow.document_id)
            .with_for_update()
        )
    )
    facts = [
        await document_facts(session, "kb:" + kb, document_id) for document_id in ids
    ]
    profiles = {}
    for document_id in ids:
        job = await session.scalar(
            select(IngestJobRow)
            .where(
                IngestJobRow.user_id == "kb:" + kb,
                IngestJobRow.document_id == document_id,
                IngestJobRow.status == "completed",
            )
            .with_for_update()
            .limit(1)
        )
        profiles[document_id] = job.ingest_profile if job else None
    config = active_config(settings)
    known = all(
        p
        and p.get("vector_target") == config["vector_target"]
        and p.get("embedding_version") == config["embedding_version"]
        for p in profiles.values()
    ) and all(d["embedding_version"] == settings.embedding_version for d in facts)
    library.legacy_manifest = {
        "schema_version": 2,
        "origin": "legacy_sql_snapshot",
        "namespace": kb,
        "revision": 1,
        "sealed": True,
        "config": config
        if known
        else {"embedding_version": None, "dimension": None, "vector_target": None},
        "profiles": profiles,
        "documents": facts,
        "document_count": len(facts),
        "chunk_count": sum(d["chunk_count"] for d in facts),
        "parser": None,
        "cleaner": None,
        "quality_report": None,
        "human_review": None,
    }
    library.legacy_manifest = dict(
        library.legacy_manifest, snapshot_hash=digest(library.legacy_manifest)
    )
    return library.legacy_manifest


async def validate_index(session, owner, settings):
    """Apply configuration gates to chat, business retrieval and evidence alike."""
    if not owner.startswith("kb:"):
        return
    from retrieval_graph.storage.knowledge import LibraryRow
    from retrieval_graph.storage.versions import VersionRow

    namespace = owner[3:]
    version = await session.get(VersionRow, namespace)
    if version is not None:
        if version.manifest is not None:
            require_configuration(verify_hash(version), settings)
            return version.manifest
        manifest = await ensure_legacy_manifest(
            session, version, settings, persist=False
        )
        require_configuration(manifest, settings)
        return manifest
    else:
        library = await session.get(LibraryRow, namespace)
        if library is not None and library.legacy_manifest is not None:
            require_configuration(library.legacy_manifest, settings)
            return library.legacy_manifest
    documents = list(
        await session.scalars(
            select(DocumentRow).where(
                DocumentRow.user_id == owner, DocumentRow.status == "ready"
            )
        )
    )
    for doc in documents:
        target = doc.vector_target
        if target is None:
            job = await session.scalar(
                select(IngestJobRow)
                .where(
                    IngestJobRow.document_id == doc.document_id,
                    IngestJobRow.user_id == owner,
                    IngestJobRow.status == "completed",
                )
                .limit(1)
            )
            target = (
                job.ingest_profile.get("vector_target")
                if job and job.ingest_profile
                else None
            )
        if (
            doc.embedding_version != settings.embedding_version
            or target != active_config(settings)["vector_target"]
        ):
            raise AppError(
                "VERSION_CONFIGURATION_UNAVAILABLE", "旧索引配置不受当前服务支持。", 409
            )


async def index_conditions(session, owner, settings):
    """Restrict retained indexes to the exact pinned documents and generations."""
    from sqlalchemy import and_, false, or_

    manifest = await validate_index(session, owner, settings)
    if manifest is None:
        return []
    pinned = [
        and_(
            DocumentRow.document_id == item["document_id"],
            DocumentRow.generation == item["generation"],
        )
        for item in manifest["documents"]
    ]
    return [or_(*pinned) if pinned else false()]


async def protect_namespace(
    session,
    owner,
    *,
    deletion=False,
    document_id=None,
    processing_lease=None,
    metadata=None,
):
    """Lock library before version/document for all writers and cleanup callers."""
    authorized_build = False
    if processing_lease is not None:
        from retrieval_graph.storage.processing import ProcessingJobs

        parent = await ProcessingJobs(metadata).guard(session, processing_lease)
        expected_owner = "kb:" + (
            parent.input_data.get("version_id") or parent.knowledge_base_id
        )
        if parent.kind != "build" or owner != expected_owner:
            raise AppError("JOB_FENCED", "构建授权与目标索引不一致。", 409)
        authorized_build = True
    if not owner.startswith("kb:"):
        return
    from retrieval_graph.storage.knowledge import LibraryRow
    from retrieval_graph.storage.versions import ReleaseRow, VersionRow

    namespace = owner[3:]
    version_kb = await session.scalar(
        select(VersionRow.knowledge_base_id).where(VersionRow.version_id == namespace)
    )
    kb = version_kb or namespace
    library = await session.scalar(
        select(LibraryRow)
        .where(LibraryRow.knowledge_base_id == kb)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if library is None:
        return
    version = await session.scalar(
        select(VersionRow)
        .where(VersionRow.version_id == namespace)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if deletion:
        if (
            version
            or library.published_index
            or library.legacy_manifest is not None
            and (
                document_id is None
                or any(
                    d["document_id"] == document_id
                    for d in library.legacy_manifest["documents"]
                )
            )
        ):
            raise AppError(
                "VERSION_RETAINED", "候选、发布或历史引用版本保留期间禁止清理。", 409
            )
        return
    if version:
        released = await session.scalar(
            select(ReleaseRow.release_id)
            .where(ReleaseRow.target_id == namespace)
            .with_for_update()
            .limit(1)
        )
        if (
            version.review_note
            or released
            or library.published_index == namespace
            or version.manifest is not None
            and not authorized_build
        ):
            raise AppError("VERSION_SEALED", "已审阅或发布版本禁止原地写入。", 409)
    elif library.legacy_manifest is not None or await session.scalar(
        select(VersionRow.version_id)
        .where(VersionRow.knowledge_base_id == kb)
        .with_for_update()
        .limit(1)
    ):
        raise AppError("VERSION_SEALED", "初始namespace已冻结，请创建显式版本。", 409)
