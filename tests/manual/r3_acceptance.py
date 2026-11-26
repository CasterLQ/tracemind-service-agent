"""Exercise R3 HTTP task flow using dedicated real-service fixture resources."""

import argparse
import asyncio
import json
import time
from pathlib import Path
from uuid import uuid4

import httpx
from r3_fixture_server import fixture_settings
from sqlalchemy import func, select

from retrieval_graph.storage.processing import ArtifactRow, ProcessingJobRow
from retrieval_graph.storage.sql import MetadataStore


def wait_job(client, kb, job_id, timeout=75):
    """Poll only the read endpoint until a durable terminal state appears."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/v2/knowledge-bases/{kb}/jobs/{job_id}")
        response.raise_for_status()
        state = response.json()
        if state["status"] in {"completed", "failed", "expired"}:
            assert state["status"] == "completed", state
            return state
        time.sleep(0.5)
    raise AssertionError("Task did not reach a terminal state within the acceptance deadline")


def post_job(client, path, body=None, key=None):
    response = client.post(path, json=body, headers={"Idempotency-Key": key or uuid4().hex})
    assert response.status_code == 202, (response.status_code, response.text)
    return response.json()


async def audit(config, ids, output):
    metadata = MetadataStore(fixture_settings(config))
    try:
        async with metadata.uow() as session:
            rows = list(await session.scalars(select(ProcessingJobRow).where(ProcessingJobRow.knowledge_base_id == ids["kb"])))
            count = await session.scalar(select(func.count()).select_from(ArtifactRow).where(ArtifactRow.job_id.in_([row.job_id for row in rows])))
            assert all(row.status == "completed" for row in rows)
            assert count == len(rows)
            result = {"tasks": len(rows), "artifacts": count, "task_attempts": {row.job_id: row.attempts for row in rows}, "trace_ids": {row.job_id: row.trace_id for row in rows}}
        (output / "initial-sql-audit.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        return result
    finally:
        await metadata.close()


def initial(args):
    """Run the source and explicit-version workflows through the split gateway."""
    output = args.output.resolve()
    with httpx.Client(base_url="http://127.0.0.1:15173", timeout=30) as client:
        login = client.post("/api/auth/login", json={"username": "r3_demo", "password": "R3-Synthetic-Only-2026!"})
        assert login.status_code == 200
        client.headers["Authorization"] = "Bearer " + login.json()["access_token"]
        try:
            library = client.post("/api/knowledge-bases", json={"name": "R3 Linux Worker acceptance"})
            assert library.status_code == 201
            kb = library.json()["knowledge_base_id"]
            content = b"# R3 Synthetic Manual\nE07 indicates a blocked filter. Stop the pump before inspection.\n"
            source = client.post(f"/api/knowledge-bases/{kb}/sources", files={"file": ("r3-manual.md", content, "text/markdown")})
            assert source.status_code == 201
            sid = source.json()["source_id"]
            prefix = f"/api/v2/knowledge-bases/{kb}"
            preview = post_job(client, prefix + f"/sources/{sid}/preview-jobs")
            wait_job(client, kb, preview["job_id"])
            result = client.get(prefix + f"/jobs/{preview['job_id']}/result")
            assert result.status_code == 200 and result.json()["chunk_count"] == 1
            assert "prepared_chunks" not in result.json()
            build = post_job(client, prefix + f"/sources/{sid}/build-jobs", {"preview_job_id": preview["job_id"]})
            wait_job(client, kb, build["job_id"])
            answer = client.post(f"/api/knowledge-bases/{kb}/chat", json={"message": "What does E07 mean?"}, headers={"Idempotency-Key": uuid4().hex})
            assert answer.status_code == 200 and len(answer.json()["citations"]) == 1
            version = client.post(f"/api/knowledge-bases/{kb}/versions", json={"name": "R3 candidate", "source_ids": [sid], "samples": [{"question": "E07 filter", "source_id": sid}]})
            assert version.status_code == 201
            vid = version.json()["version_id"]
            vpreview = post_job(client, prefix + f"/versions/{vid}/preview-jobs")
            wait_job(client, kb, vpreview["job_id"])
            vbuild = post_job(client, prefix + f"/versions/{vid}/build-jobs", {"preview_job_id": vpreview["job_id"]})
            wait_job(client, kb, vbuild["job_id"])
            check = post_job(client, prefix + f"/versions/{vid}/check-jobs")
            wait_job(client, kb, check["job_id"])
            report = client.get(prefix + f"/jobs/{check['job_id']}/result").json()
            assert report["check"]["passed"] and report["check"]["manifest_hash"]
            ids = {"kb": kb, "source_id": sid, "version_id": vid, "preview_job_id": preview["job_id"], "build_job_id": build["job_id"], "version_build_job_id": vbuild["job_id"], "check_job_id": check["job_id"], "thread_id": answer.json()["thread_id"]}
            (output / "initial-ids.json").write_text(json.dumps(ids, indent=2), encoding="utf-8")
            sql = asyncio.run(audit(args.config, ids, output))
            result = {"status": "passed", "http": "real split Web/query-api/knowledge-api", "worker": "real Linux Celery + dedicated Redis queue", "storage": "real MySQL0013 and Milvus", "models": "explicit synthetic fixtures", "source_preview_build_query": True, "version_preview_build_check": True, "sql": sql}
            (output / "initial-result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
            print(json.dumps({"status": "passed", "tasks": sql["tasks"], "artifacts": sql["artifacts"]}))
        finally:
            client.post("/api/auth/logout")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    initial(parser.parse_args())
