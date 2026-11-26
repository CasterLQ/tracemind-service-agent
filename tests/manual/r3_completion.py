"""Rehearse R3 cutover, revocation, tracing and recovery on isolated resources.

Requires the protected config produced by r3_setup.py. SSH credentials are read
from the terminal only. Synthetic models are explicit; production is untouched.
"""

import asyncio
import getpass
import json
import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from uuid import uuid4

import httpx
import paramiko
from alembic import command as alembic_command
from alembic.config import Config
from prometheus_client import generate_latest
from r3_acceptance import post_job, wait_job
from r3_fixture_server import fixture_settings
from sqlalchemy import func, select

from retrieval_graph.storage.processing_models import ArtifactRow, ProcessingJobRow
from retrieval_graph.storage.sql import MetadataStore

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "private-evidence/r3-completion-20261113"
OLD = ROOT / "private-evidence/r3-20261113/real-services"


async def migrate(config):
    metadata = MetadataStore(fixture_settings(config))
    try:
        async with metadata.engine.begin() as connection:
            def upgrade(sync):
                cfg = Config(str(ROOT / "alembic.ini"))
                cfg.attributes["connection"] = sync
                alembic_command.upgrade(cfg, "head")
            await connection.run_sync(upgrade)
    finally:
        await metadata.close()


async def sql_audit(config, kb, failed, recovered):
    from retrieval_graph.storage.milvus import MilvusStore
    from retrieval_graph.storage.models import DocumentRow

    settings = fixture_settings(config)
    metadata, vectors = MetadataStore(settings), MilvusStore(settings)
    try:
        async with metadata.uow() as session:
            revoked = await session.get(ProcessingJobRow, failed)
            resumed = await session.get(ProcessingJobRow, recovered)
            docs = list(await session.scalars(select(DocumentRow).where(DocumentRow.user_id == "kb:" + kb)))
            failed_artifacts = await session.scalar(select(func.count()).select_from(ArtifactRow).where(ArtifactRow.job_id == failed))
            resumed_artifacts = await session.scalar(select(func.count()).select_from(ArtifactRow).where(ArtifactRow.job_id == recovered))
            assert revoked.status == "failed" and revoked.last_error == "TASK_AUTHORIZATION_REVOKED"
            assert not failed_artifacts and resumed.status == "completed" and resumed.attempts == 2 and resumed_artifacts == 1
            assert docs and all(d.status != "ready" for d in docs)
        await vectors.ensure()
        remaining = await vectors._call("query", collection_name=settings.milvus_collection,
            filter="user_id == {owner}", filter_params={"owner": "kb:" + kb}, output_fields=["id"], consistency_level="Strong")
        assert not remaining, "Revoked generation left vectors in the dedicated namespace"
        return {"revoked_status": revoked.status, "revoked_error": revoked.last_error, "revoked_artifacts": failed_artifacts,
                "revoked_ready_documents": 0, "revoked_remaining_vectors": len(remaining),
                "recovered_attempts": resumed.attempts, "recovered_artifacts": resumed_artifacts}
    finally:
        await vectors.close()
        await metadata.close()


async def inspect_roles(config):
    from retrieval_graph.metrics_exporter import Exporter
    from retrieval_graph.processing_health import probe

    settings = fixture_settings(config)
    health = {role: await probe(settings, role) for role in ("dispatcher", "worker")}
    assert all(value == "HEALTHY" for value in health.values()), health
    exporter = Exporter(settings)
    try:
        await exporter.refresh()
        body = generate_latest(exporter.registry).decode()
        assert 'tracemind_processing_jobs{kind="preview",status="completed"}' in body
        assert 'tracemind_processing_broker_queue_messages ' in body
        for role in ("query-api", "knowledge-api", "dispatcher"):
            assert f'tracemind_component_up{{component="{role}"}} 1.0' in body, role
        assert 'tracemind_processing_worker_up 1.0' in body
        (OUT / "metrics.prom").write_text(body, encoding="utf-8")
        return health
    finally:
        await exporter.close()


async def retain_old_queue(config):
    from redis.asyncio import Redis

    from retrieval_graph.celery_app import make_celery
    from retrieval_graph.ingestion.profiles import IngestProfile
    from retrieval_graph.storage.jobs import JobStore

    settings = fixture_settings(config)
    metadata = MetadataStore(settings)
    broker = make_celery(settings)
    redis = Redis.from_url(settings.require_redis())
    try:
        profile = IngestProfile.capture(settings, None, None, "md").model_dump()
        task = await JobStore(metadata).submit("r3-cutover-retained", "retained.md", b"# Isolated retained old task", profile)
        broker.send_task("tracemind.ingest", args=[task["job_id"]], queue=settings.ingest_delivery_queue, expires=600)
        await asyncio.sleep(2)
        count = await redis.llen(settings.ingest_redis_prefix + settings.ingest_delivery_queue)
        assert count >= 1 and settings.ingest_delivery_queue != settings.processing_queue
        return {"legacy_job_id": task["job_id"], "legacy_status": task["status"], "retained_messages": count,
                "legacy_queue": settings.ingest_delivery_queue, "v2_queue": settings.processing_queue,
                "legacy_dispatcher": "single test publish then closed; production unchanged"}
    finally:
        broker.close()
        await redis.aclose()
        await metadata.close()


def main():
    OUT.mkdir(exist_ok=True)
    setup = json.loads((OLD / "setup.json").read_text())
    remote = setup["remote_directory"]
    config = OUT / "fixture-config.json"
    values = json.loads((OLD / "fixture-config.json").read_text())
    # The legacy queue is isolated too; no old production consumer sees this task.
    values.update(observability_enabled=True, observability_sample_ratio=1.0,
                  observability_endpoint="http://192.168.88.128:18188/v1/traces",
                  ingest_queue="tracemind_r3_" + setup["identity"] + "_legacy")
    config.write_text(json.dumps(values), encoding="utf-8")
    os.chmod(config, 0o600)
    asyncio.run(migrate(config))
    ssh = paramiko.SSHClient()
    ssh.load_system_host_keys()
    password = getpass.getpass("SSH password: ")
    ssh.connect("192.168.88.128", username="lqtoday", password=password, timeout=8, look_for_keys=False, allow_agent=False)
    del password
    container = "tracemind-r3-" + setup["identity"] + "-completion"
    processes, logs = {}, []
    result = {"status": "running", "models": "explicit synthetic Chat and 4D HTTP embedding fixtures"}

    def command(value, timeout=35):
        _, output, error = ssh.exec_command(value, timeout=timeout)
        body, err = output.read().decode(), error.read().decode()
        if output.channel.recv_exit_status() != 0:
            raise RuntimeError("Isolated VM command failed: " + err[-500:])
        return body

    def save_config(enabled):
        values["processing_submissions_enabled"] = enabled
        config.write_text(json.dumps(values), encoding="utf-8")

    def start(role):
        log = (OUT / (role + ".log")).open("a", encoding="utf-8")
        logs.append(log)
        env = dict(os.environ)
        if role in {"query", "knowledge"}:
            args = [sys.executable, "tests/manual/r3_fixture_server.py", "--role", role, "--config", str(config), "--log", str(OUT / ("http-" + role + ".jsonl")), "--port", "18081" if role == "query" else "18082"]
        elif role == "dispatcher":
            args = [sys.executable, "tests/manual/r3_fixture_dispatcher.py", "--config", str(config)]
        else:
            args = ["node", "frontend/server.mjs"]
            env.update(WEB_PORT="15173", WEB_API_UPSTREAM="http://127.0.0.1:18082", WEB_QUERY_UPSTREAM="http://127.0.0.1:18081")
        processes[role] = subprocess.Popen(args, cwd=ROOT, env=env, stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)

    def stop(role):
        process = processes.pop(role, None)
        if process:
            process.terminate()
            process.wait(timeout=15)

    def ready(port, path):
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            try:
                if httpx.get(f"http://127.0.0.1:{port}" + path, timeout=1).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(.2)
        raise AssertionError("Fixture did not become ready")

    def login(username, password):
        client = httpx.Client(base_url="http://127.0.0.1:15173", timeout=30)
        response = client.post("/api/auth/login", json={"username": username, "password": password})
        response.raise_for_status()
        client.headers["Authorization"] = "Bearer " + response.json()["access_token"]
        return client, response.json()["user_id"]

    def slow_build(client, kb, label):
        previous = json.loads(command("if test -f " + remote + "/evidence/completion-embedding.json; then cat " + remote + "/evidence/completion-embedding.json; else printf '{\"calls\":[]}'; fi"))
        baseline = len(previous["calls"])
        source = client.post(f"/api/knowledge-bases/{kb}/sources", files={"file": (label + ".md", b"# Synthetic\nR3_SLOW_BUILD E07 filter: stop the pump before inspection.", "text/markdown")})
        source.raise_for_status()
        sid = source.json()["source_id"]
        prefix = f"/api/v2/knowledge-bases/{kb}"
        preview = post_job(client, prefix + f"/sources/{sid}/preview-jobs")
        wait_job(client, kb, preview["job_id"])
        build = post_job(client, prefix + f"/sources/{sid}/build-jobs", {"preview_job_id": preview["job_id"]})
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            job = client.get(prefix + "/jobs/" + build["job_id"]).json()
            if job["stage"] == "embedding":
                # Verify actual model request, not merely the preceding SQL stage.
                calls = json.loads(command("if test -f " + remote + "/evidence/completion-embedding.json; then cat " + remote + "/evidence/completion-embedding.json; else printf '{\"calls\":[]}'; fi"))["calls"]
                if len(calls) > baseline:
                    return build["job_id"]
            assert job["status"] not in {"completed", "failed", "expired"}, job
            time.sleep(.1)
        raise AssertionError("Slow build did not reach model wait")

    try:
        # Snapshot upload excludes ignored configuration and all private evidence.
        files = subprocess.check_output(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT).decode().splitlines()
        archive = OUT / "vm-source.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
            for name in files:
                path = ROOT / name
                if path.is_file():
                    bundle.write(path, name)
        with ssh.open_sftp() as sftp:
            sftp.put(str(archive), remote + "/completion-source.zip")
            sftp.put(str(config), remote + "/completion-config.json")
            sftp.chmod(remote + "/completion-config.json", 0o600)
        command("python3 -c \"import zipfile; zipfile.ZipFile('" + remote + "/completion-source.zip').extractall('" + remote + "')\"")
        # SDK dependencies are a dedicated optional target installed beforehand.
        worker_config = dict(values, observability_endpoint="http://127.0.0.1:18188/v1/traces")
        worker_path = OUT / "worker-config.json"
        worker_path.write_text(json.dumps(worker_config), encoding="utf-8")
        os.chmod(worker_path, 0o600)
        with ssh.open_sftp() as sftp:
            sftp.put(str(worker_path), remote + "/completion-worker-config.json")
            sftp.chmod(remote + "/completion-worker-config.json", 0o600)
        entry = "/app/.venv/bin/python -u /r3/tests/manual/r3_trace_collector.py --output /evidence/otel-spans.jsonl & exec /app/.venv/bin/python -u /r3/tests/manual/r3_fixture_worker.py --config /r3/completion-worker-config.json --report /evidence/completion-embedding.json"
        command("docker run -d --name " + container + " --label tracemind.acceptance=r3-completion --user 1000:1000 --network host --memory 1g --cpus 1 --pids-limit 128 --cap-drop ALL --security-opt no-new-privileges:true -e PYTHONPATH=/r3/src:/r3/otel -e PYTHONDONTWRITEBYTECODE=1 -v " + remote + ":/r3:ro -v " + remote + "/evidence:/evidence --entrypoint /bin/sh tracemind-ingest:20261102-k2 -c '" + entry + "'")
        for role in ("query", "knowledge", "web", "dispatcher"):
            start(role)
        ready(18082, "/api/auth/config")
        ready(18081, "/docs")
        ready(15173, "/")
        client, _ = login("r3_demo", "R3-Synthetic-Only-2026!")
        reader, reader_id = login("r3_reader", "R3-Synthetic-Reader-2026!")
        ids = json.loads((OLD / "initial-ids.json").read_text())
        kb, sid = ids["kb"], ids["source_id"]
        # Close writes while preserving reads and the existing query index.
        stop("knowledge")
        save_config(False)
        start("knowledge")
        ready(18082, "/api/auth/config")
        prefix = f"/api/v2/knowledge-bases/{kb}"
        blocked = client.post(prefix + f"/sources/{sid}/preview-jobs", headers={"Idempotency-Key": uuid4().hex})
        assert blocked.status_code == 503 and blocked.json()["error"]["code"] == "PROCESSING_MAINTENANCE", blocked.text
        assert client.get(prefix + "/jobs").status_code == 200
        assert client.post(f"/api/knowledge-bases/{kb}/chat", json={"message": "E07 filter"}).json()["citations"]
        result["cutover"] = asyncio.run(retain_old_queue(config))
        result["cutover"].update(maintenance_rejects_new_tasks=True, read_and_query_available=True)
        stop("knowledge")
        save_config(True)
        start("knowledge")
        ready(18082, "/api/auth/config")
        traced = post_job(client, prefix + f"/sources/{sid}/preview-jobs")
        wait_job(client, kb, traced["job_id"])
        result["cutover"]["reenabled_v2_completed"] = traced["job_id"]
        # Revoke during an actual embedding request; final guard must clean Milvus.
        revoke_kb = client.post("/api/knowledge-bases", json={"name": "R3 revoked-generation fixture"}).json()["knowledge_base_id"]
        response = client.put(f"/api/knowledge-bases/{revoke_kb}/members", json={"user_id": reader_id, "role": "editor"})
        response.raise_for_status()
        failed = slow_build(reader, revoke_kb, "revoked")
        response = client.delete(f"/api/knowledge-bases/{revoke_kb}/members/{reader_id}")
        response.raise_for_status()
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            failed_state = client.get(f"/api/v2/knowledge-bases/{revoke_kb}/jobs/{failed}").json()
            if failed_state["status"] == "failed":
                break
            time.sleep(.2)
        assert failed_state["last_error"] == "TASK_AUTHORIZATION_REVOKED", failed_state
        for suffix in ("", "/result", "/retry"):
            path = f"/api/v2/knowledge-bases/{revoke_kb}/jobs/{failed}" + suffix
            response = reader.post(path) if suffix == "/retry" else reader.get(path)
            assert response.status_code in {403, 404}
        # SIGKILL the bounded worker container while embedding is in flight.
        recovery_kb = client.post("/api/knowledge-bases", json={"name": "R3 killed-worker fixture"}).json()["knowledge_base_id"]
        recovered = slow_build(client, recovery_kb, "killed")
        result["resource_limits"] = json.loads(command("docker inspect --format '{{json .HostConfig}}' " + container))
        result["resource_limits"] = {key: result["resource_limits"][key] for key in ("Memory", "NanoCpus", "PidsLimit")}
        command("docker kill --signal KILL " + container)
        state = client.get(f"/api/v2/knowledge-bases/{recovery_kb}/jobs/{recovered}").json()
        assert state["status"] == "running"
        assert client.post(f"/api/knowledge-bases/{kb}/chat", json={"message": "E07 filter"}).json()["citations"]
        command("docker start " + container)
        sys.stdout.write(json.dumps({"stage": "waiting for real lease expiry", "job_id": recovered}) + "\n")
        sys.stdout.flush()
        wait_job(client, recovery_kb, recovered, timeout=180)
        result["sql_and_milvus"] = asyncio.run(sql_audit(config, revoke_kb, failed, recovered))
        time.sleep(12)
        result["health"] = asyncio.run(inspect_roles(config))
        command("docker logs " + container + " > " + remote + "/evidence/completion-worker.log 2>&1")
        with ssh.open_sftp() as sftp:
            sftp.get(remote + "/evidence/otel-spans.jsonl", str(OUT / "otel-spans.jsonl"))
            sftp.get(remote + "/evidence/completion-worker.log", str(OUT / "worker.log"))
            sftp.get(remote + "/evidence/completion-embedding.json", str(OUT / "embedding-calls.json"))
        spans = [json.loads(line) for line in (OUT / "otel-spans.jsonl").read_text().splitlines()]
        requests = {span["span_id"]: span for span in spans if span["name"] == "request"}
        matched = [span for span in spans if span["name"] == "processing.execute" and span["service"] == "tracemind-ingestion-worker" and span["parent_span_id"] in requests and span["trace_id"] == requests[span["parent_span_id"]]["trace_id"]]
        assert matched, "No exported HTTP-to-worker parentage"
        result["distributed_trace"] = {"matched_worker_spans": len(matched), "evidence": [{key: s[key] for key in ("trace_id", "span_id", "parent_span_id")} for s in matched]}
        result["status"] = "passed"
        (OUT / "completion-result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        sys.stdout.write(json.dumps({"stage": "backend passed; browser fixture available", "kb": kb, "web": "http://127.0.0.1:15173"}) + "\n")
        sys.stdout.flush()
        input("Press Enter after browser acceptance to stop owned fixtures: ")
        for current in (client, reader):
            current.post("/api/auth/logout")
            current.close()
    except BaseException as exc:
        (OUT / "completion-failure.json").write_text(json.dumps({"exception": type(exc).__name__, "message": str(exc)[-1200:]}), encoding="utf-8")
        raise
    finally:
        for role in list(processes):
            stop(role)
        for log in logs:
            log.close()
        try:
            command("docker stop --timeout 15 " + container)
        finally:
            ssh.close()


if __name__ == "__main__":
    main()
