"""Map retained SQL indexes without rewriting content, IDs or historical gates."""

import argparse
import asyncio
import json

from sqlalchemy import select

from retrieval_graph.errors import AppError
from retrieval_graph.settings import Settings
from retrieval_graph.storage.knowledge import LibraryRow
from retrieval_graph.storage.manifests import ensure_legacy_manifest, freeze_initial
from retrieval_graph.storage.models import DocumentRow
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.storage.versions import VersionRow


async def backfill(metadata, *, apply=False):
    """Freeze ready legacy namespaces per library; leave incomplete ones pending."""
    async with metadata.uow() as session:
        libraries = list(
            await session.scalars(
                select(LibraryRow.knowledge_base_id).order_by(
                    LibraryRow.knowledge_base_id
                )
            )
        )
    result = {"apply": apply, "mapped": [], "pending": [], "existing": []}
    for kb in libraries:
        async with metadata.uow() as session:
            library = await session.scalar(
                select(LibraryRow)
                .where(LibraryRow.knowledge_base_id == kb)
                .with_for_update()
            )
            versions = list(
                await session.scalars(
                    select(VersionRow)
                    .where(VersionRow.knowledge_base_id == kb)
                    .with_for_update()
                )
            )
            initial = await session.scalar(
                select(DocumentRow.document_id)
                .where(DocumentRow.user_id == "kb:" + kb, DocumentRow.status == "ready")
                .limit(1)
            )
            if library.legacy_manifest is None and (initial or versions):
                if apply:
                    try:
                        await freeze_initial(session, library, metadata.settings)
                    except AppError as exc:
                        result["pending"].append({"namespace": kb, "reason": exc.code})
                    else:
                        result["mapped"].append(kb)
                else:
                    result["pending"].append(
                        {"namespace": kb, "reason": "APPLY_REQUIRED"}
                    )
            for version in versions:
                if version.manifest is not None:
                    result["existing"].append(version.version_id)
                elif not apply:
                    result["pending"].append(
                        {"namespace": version.version_id, "reason": "APPLY_REQUIRED"}
                    )
                else:
                    try:
                        await ensure_legacy_manifest(
                            session, version, metadata.settings
                        )
                    except AppError as exc:
                        result["pending"].append(
                            {"namespace": version.version_id, "reason": exc.code}
                        )
                    else:
                        result["mapped"].append(version.version_id)
    return result


async def main():
    """Default to an inventory; require explicit apply to store compatibility facts."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    metadata = MetadataStore(Settings())
    try:
        print(json.dumps(await backfill(metadata, apply=args.apply)))
    finally:
        await metadata.close()


if __name__ == "__main__":
    asyncio.run(main())
