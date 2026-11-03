"""Seed explicit synthetic support data for one existing development identity."""

import argparse
import asyncio
import json

from retrieval_graph.providers.compatible import CompatibleProvider
from retrieval_graph.services import RagRuntime
from retrieval_graph.settings import Settings
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.support.service import SupportService

DEMO_MANUAL = "适用型号：TracePump-Demo；资料版本：demo-v1。合成演示手册：TracePump-Demo型号设备报E07表示进水滤网堵塞。处理建议：由有资质的维修人员按手册断电检查滤网，必要时更换滤网。未确认前不安排真实维修。"


async def seed(user: str, with_manual: bool = False) -> None:
    """Create an owned demo asset without overwriting any existing records."""
    settings = Settings()
    if user not in settings.dev_auth_tokens.values():
        raise ValueError("Choose an existing DEV_AUTH_TOKENS user value")
    store = MetadataStore(settings)
    try:
        device = await SupportService(store).seed(user)
        if with_manual:
            runtime = RagRuntime(
                settings, store, MilvusStore(settings), CompatibleProvider(settings)
            )
            try:
                await runtime.ingest(
                    user, "TracePump-Demo合成故障手册.txt", DEMO_MANUAL.encode(), knowledge_model="TracePump-Demo", knowledge_version="demo-v1"
                )
            finally:
                await runtime.close()
        print(  # noqa: T201
            json.dumps(
                {
                    "status": "seeded",
                    "asset_code": device["asset_code"],
                    "synthetic": True,
                }
            )
        )  # noqa: T201
    finally:
        await store.engine.dispose()


def main() -> None:
    """Require explicit user selection; never print development tokens."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user", required=True)
    parser.add_argument(
        "--with-manual",
        action="store_true",
        help="Import the synthetic manual; may call Embedding",
    )
    args = parser.parse_args()
    asyncio.run(seed(args.user, args.with_manual))


if __name__ == "__main__":
    main()
