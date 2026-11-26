"""Run independent R3 fixture HTTP processes against real SQL and Milvus.

Chat and query embeddings are explicit synthetic fixtures. Linux worker
embeddings use the separately recorded loopback fixture HTTP endpoint.
"""

import argparse
import asyncio
import json
import os
from pathlib import Path

from retrieval_graph.settings import Settings


def fixture_settings(path):
    """Load one protected acceptance configuration without deployment inheritance."""
    for name in Settings.model_fields:
        os.environ.pop(name.upper(), None)
    Settings.model_config["env_file"] = None
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    return Settings.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))


class SyntheticProvider:
    """Generate deterministic fixture output without external model calls."""

    async def embed(self, texts):
        if any("R4_SLOW_QUERY" in item for item in texts):
            await asyncio.sleep(3)
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

    async def complete(self, messages, *, json_output=False, max_output_tokens=None):
        from retrieval_graph.providers.base import Completion

        system = messages[0]["content"]
        if "阶段 verify" in system:
            return Completion('{"sufficient":true,"next_action":null}', 0, 0)
        if "阶段 plan" in system:
            if "R4_SLOW_QUERY" in json.dumps(messages):
                await asyncio.sleep(3)
            return Completion(json.dumps({"queries": [json.loads(messages[-1]["content"])["question"]]}), 0, 0)
        if "证据：" not in system:
            return Completion(messages[-1]["content"], 1, 1)
        evidence = json.loads(system.split("证据：", 1)[1])
        if "阶段 rerank" in system:
            return Completion(json.dumps({"chunk_ids": [item["chunk_id"] for item in evidence]}), 0, 0)
        return Completion(json.dumps({"answer": "合成验收回答：" + evidence[0]["text"][:300], "chunk_ids": [evidence[0]["chunk_id"]]}, ensure_ascii=False), 1, 1)

    async def close(self):
        pass


async def serve(args):
    import uvicorn

    from retrieval_graph.api.app import create_app
    from retrieval_graph.apps.management import ManagementRuntime

    settings = fixture_settings(args.config)
    if args.role == "query":
        from langgraph.checkpoint.memory import InMemorySaver

        from retrieval_graph.online.query import QueryService
        from retrieval_graph.storage.milvus import MilvusStore
        from retrieval_graph.storage.sql import MetadataStore

        runtime = QueryService(settings, MetadataStore(settings), MilvusStore(settings), SyntheticProvider(), checkpointer=None if args.persistent_checkpoint else InMemorySaver())
    else:
        runtime = ManagementRuntime(settings)
    app = create_app(runtime=runtime, role=args.role)

    class Observed:
        async def __call__(self, scope, receive, send):
            async def record(message):
                if scope["type"] == "http" and message["type"] == "http.response.start":
                    record = {"method": scope["method"], "path": scope["path"], "status": message["status"], "trace_id": scope.get("state", {}).get("trace_id")}
                    with args.log.open("a", encoding="utf-8") as output:
                        output.write(json.dumps(record) + "\n")
                await send(message)
            await app(scope, receive, record)

    await uvicorn.Server(uvicorn.Config(Observed(), host="127.0.0.1", port=args.port, access_log=False, log_level="warning")).serve()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", choices=["query", "knowledge"], required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--persistent-checkpoint", action="store_true")
    asyncio.run(serve(parser.parse_args()))
