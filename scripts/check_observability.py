"""Send a source-free diagnostic span and query that exact trace from Jaeger v3."""

import argparse
import asyncio
import json
import sys

import httpx

from retrieval_graph.observability import Observer, current_trace_id, span
from retrieval_graph.settings import Settings


async def check(endpoint: str, query_url: str) -> dict[str, object]:
    """Make no model calls and never read source documents or authentication tokens."""
    options = Settings(
        _env_file=None, observability_enabled=True, observability_endpoint=endpoint
    )
    observer = Observer(options)
    with observer.activate(), span("diagnostic", attributes={"stage": "verify"}):
        identifier = current_trace_id()
    await observer.close()
    async with httpx.AsyncClient(
        timeout=2, trust_env=False, follow_redirects=False
    ) as client:
        for _ in range(20):
            response = await client.get(
                query_url.rstrip("/") + "/api/v3/traces/" + str(identifier)
            )
            if response.status_code == 200 and "resourceSpans" in response.text:
                return {"status": "passed", "trace_id": identifier, "model_calls": 0}
            if response.status_code != 404:
                break
            await asyncio.sleep(0.25)
    return {"status": "unavailable", "model_calls": 0}


def main() -> None:
    """Use explicit local endpoints and output only safe diagnostic status."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", default="http://127.0.0.1:4318/v1/traces")
    parser.add_argument("--query-url", default="http://127.0.0.1:16686")
    args = parser.parse_args()
    try:
        result = asyncio.run(check(args.endpoint, args.query_url))
    except Exception:
        result = {"status": "unavailable", "model_calls": 0}
    sys.stdout.write(json.dumps(result) + "\n")
    if result["status"] != "passed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
