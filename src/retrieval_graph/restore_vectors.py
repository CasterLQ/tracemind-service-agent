"""Rebuild restored SQL evidence into a separate, explicitly named vector collection."""

import argparse
import asyncio
import json
import re
from collections import defaultdict
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.engine import make_url

from retrieval_graph.errors import AppError
from retrieval_graph.providers.compatible import CompatibleProvider
from retrieval_graph.settings import Settings
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.models import ChunkRow, DocumentRow
from retrieval_graph.storage.sql import MetadataStore


async def rebuild(metadata: MetadataStore, provider: Any, vectors: Any, *, execute: bool, limit: int) -> dict[str,Any]:
    """Retain original chunk IDs and generations, and never mutate SQL readiness."""
    conditions=(DocumentRow.status == 'ready',ChunkRow.generation == DocumentRow.generation)
    async with metadata.session() as session:
        mismatch=await session.scalar(select(func.count()).select_from(DocumentRow).where(DocumentRow.status == 'ready',DocumentRow.embedding_version != metadata.settings.embedding_version))
        total=await session.scalar(select(func.count()).select_from(ChunkRow).join(DocumentRow).where(*conditions))
    if mismatch:
        raise AppError('EMBEDDING_MISMATCH','恢复必须使用原Embedding配置；不能静默混合向量版本。',409)
    if total is None or total > limit:
        raise AppError('RESTORE_LIMIT','块数量超过本次明确设置的限制。',409)
    receipt: dict[str,Any]={'eligible_chunks':total,'executed':execute,'rebuilt':0,'sql_modified':False}
    if not execute:
        return receipt
    await vectors.ensure()
    after=''
    while True:
        async with metadata.session() as session:
            page=(await session.execute(select(ChunkRow.chunk_id,ChunkRow.user_id).join(DocumentRow).where(*conditions,ChunkRow.chunk_id > after).order_by(ChunkRow.chunk_id).limit(metadata.settings.embedding_batch_size))).all()
        if not page:
            break
        groups: dict[str,list[str]]=defaultdict(list)
        for cid,owner in page:
            groups[owner].append(cid)
        for owner,ids in groups.items():
            docs=await metadata.evidence(owner,ids)
            if len(docs) != len(ids):
                raise AppError('RESTORE_CHANGED','恢复期间SQL证据发生变化，请保持停写并重试。',409)
            embeddings=await provider.embed([d.page_content for d in docs])
            await vectors.upsert(docs,embeddings)
            receipt['rebuilt']+=len(docs)
        after=page[-1][0]
    receipt['vector_health']=await vectors.health()
    if receipt['rebuilt'] != total:
        raise AppError('RESTORE_CHANGED','重建数量与停写快照不符。',409)
    return receipt


def main() -> None:
    """Require separate recovery namespaces and explicit paid embedding execution."""
    parser=argparse.ArgumentParser(description='Rebuild an isolated recovery collection. Default: SQL counts only; --execute incurs Embedding calls.')
    parser.add_argument('--database',required=True)
    parser.add_argument('--collection',required=True)
    parser.add_argument('--limit',type=int,default=10000)
    parser.add_argument('--execute',action='store_true')
    args=parser.parse_args()
    if not all(re.fullmatch(r'tracemind_restore_[a-z0-9_]{1,40}',x) for x in (args.database,args.collection)) or not 1 <= args.limit <= 100000:
        raise SystemExit('Use separate tracemind_restore_* namespaces and a bounded chunk limit.')
    async def run() -> None:
        settings=Settings()
        source_url=make_url(settings.require_storage())
        if source_url.database == args.database or settings.milvus_collection == args.collection:
            raise SystemExit('Recovery must not target the configured serving database or collection.')
        settings=Settings.model_validate({**settings.model_dump(),'mysql_dsn':source_url.set(database=args.database).render_as_string(hide_password=False),'milvus_collection':args.collection})
        metadata=MetadataStore(settings)
        provider=CompatibleProvider(settings) if args.execute else None
        vectors=MilvusStore(settings) if args.execute else None
        try:
            print(json.dumps(await rebuild(metadata,provider,vectors,execute=args.execute,limit=args.limit),ensure_ascii=False))  # noqa: T201
        except Exception as exc:
            raise SystemExit(getattr(exc,'code','RECOVERY_FAILED')+': recovery failed; connection details hidden.') from None
        finally:
            await metadata.engine.dispose()
            if provider:
                await provider.close()
            if vectors:
                await vectors.close()
    asyncio.run(run())


if __name__ == '__main__':
    main()
