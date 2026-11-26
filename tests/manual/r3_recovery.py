"""Verify isolated Linux-worker recovery while owning local fixture processes."""

import asyncio
import getpass
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import httpx
import paramiko
from r3_acceptance import post_job, wait_job
from r3_fixture_server import fixture_settings
from sqlalchemy import func, select

from retrieval_graph.storage.processing import ArtifactRow, ProcessingJobRow
from retrieval_graph.storage.sql import MetadataStore


def main():
    root = Path(__file__).resolve().parents[2]
    out = root / "private-evidence/r3-20261113/real-services"
    config = out / "fixture-config.json"
    setup = json.loads((out / "setup.json").read_text())
    settings = fixture_settings(config)
    remote = setup["remote_directory"]
    container = "tracemind-r3-" + setup["identity"] + "-worker"
    ssh = paramiko.SSHClient()
    ssh.load_system_host_keys()
    password = getpass.getpass("SSH password: ")
    ssh.connect("192.168.88.128", username="lqtoday", password=password, timeout=8, look_for_keys=False, allow_agent=False)
    del password
    processes, logs = {}, []
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

    def command(value):
        _, output, error = ssh.exec_command(value, timeout=30)
        result = output.read().decode()
        assert output.channel.recv_exit_status() == 0, error.read().decode()[-1000:]
        return result

    def start(role):
        log = (out / ("recovery-" + role + ".log")).open("a", encoding="utf-8")
        logs.append(log)
        env = dict(os.environ)
        if role in {"query", "knowledge"}:
            args = [sys.executable, "tests/manual/r3_fixture_server.py", "--role", role, "--config", str(config), "--log", str(out / ("recovery-http-" + role + ".jsonl")), "--port", "18081" if role == "query" else "18082"]
        elif role == "dispatcher":
            args = [sys.executable, "tests/manual/r3_fixture_dispatcher.py", "--config", str(config)]
        else:
            args = ["node", "frontend/server.mjs"]
            env.update(WEB_PORT="15173", WEB_API_UPSTREAM="http://127.0.0.1:18082", WEB_QUERY_UPSTREAM="http://127.0.0.1:18081")
        processes[role] = subprocess.Popen(args, cwd=root, env=env, stdout=log, stderr=log, creationflags=flags)

    def stop(role):
        process = processes.pop(role, None)
        if process:
            process.terminate()
            process.wait(timeout=15)

    def wait_http(url):
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            try:
                if httpx.get(url, timeout=1).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(.2)
        raise AssertionError("Fixture HTTP process did not become ready")

    def stage(client, kb, job):
        deadline = time.monotonic() + 70
        while time.monotonic() < deadline:
            value = client.get(f"/api/v2/knowledge-bases/{kb}/jobs/{job}").json()
            if value["stage"] == "embedding":
                return
            assert value["status"] not in {"failed", "expired", "completed"}, value
            time.sleep(.1)
        raise AssertionError("Build did not start embedding")

    result = {}
    try:
        command("docker stop --timeout 15 " + container)
        with ssh.open_sftp() as sftp:
            sftp.put(str(root / "tests/manual/r3_fixture_worker.py"), remote + "/tests/manual/r3_fixture_worker.py")
        command("docker start " + container)
        for role in ["knowledge", "query", "web"]:
            start(role)
        wait_http("http://127.0.0.1:18082/api/auth/config")
        wait_http("http://127.0.0.1:18081/docs")
        wait_http("http://127.0.0.1:15173/")
        with httpx.Client(base_url="http://127.0.0.1:15173", timeout=30) as client:
            login = client.post("/api/auth/login", json={"username": "r3_demo", "password": "R3-Synthetic-Only-2026!"})
            client.headers["Authorization"] = "Bearer " + login.json()["access_token"]
            kb = json.loads((out / "initial-ids.json").read_text())["kb"]
            prefix = f"/api/v2/knowledge-bases/{kb}"
            # A durable accepted task survives having no dispatcher or worker.
            command("docker stop --timeout 15 " + container)
            source_id = json.loads((out / "initial-ids.json").read_text())["source_id"]
            queued = post_job(client, prefix + f"/sources/{source_id}/preview-jobs")
            state = client.get(prefix + "/jobs/" + queued["job_id"]).json()
            assert state["status"] == "queued"
            answer = client.post(f"/api/knowledge-bases/{kb}/chat", json={"message": "E07 filter"})
            assert answer.status_code == 200 and answer.json()["citations"]
            result["worker_stopped_query_available"] = True
            command("docker start " + container)
            start("dispatcher")
            wait_job(client, kb, queued["job_id"])
            result["dispatcher_restart_replays_durable_task"] = True
            # Restart the actual query process while an independent Worker is busy.
            source = client.post(f"/api/knowledge-bases/{kb}/sources", files={"file": ("recovery.md", b"# Recovery\nR3_SLOW_BUILD filter must be checked after stopping the pump.", "text/markdown")}).json()
            version = client.post(f"/api/knowledge-bases/{kb}/versions", json={"name": "restart-" + uuid4().hex[:6], "source_ids": [source["source_id"]], "samples": [{"question": "filter", "source_id": source["source_id"]}]}).json()
            preview = post_job(client, prefix + f"/versions/{version['version_id']}/preview-jobs")
            wait_job(client, kb, preview["job_id"])
            build = post_job(client, prefix + f"/versions/{version['version_id']}/build-jobs", {"preview_job_id": preview["job_id"]})
            stage(client, kb, build["job_id"])
            stop("query")
            completed = wait_job(client, kb, build["job_id"])
            start("query")
            wait_http("http://127.0.0.1:18081/docs")
            result["query_process_restart_does_not_interrupt_build"] = completed["status"] == "completed"
            # Broker duplicates cannot claim completed tasks again.
            from retrieval_graph.processing_dispatcher import ProcessingDispatcher
            from retrieval_graph.storage.processing import ProcessingJobs
            metadata = MetadataStore(settings)
            dispatcher = ProcessingDispatcher(settings, ProcessingJobs(metadata))
            try:
                dispatcher.publish(build["job_id"])
                dispatcher.publish(build["job_id"])
            finally:
                asyncio.run(dispatcher.close())
                asyncio.run(metadata.close())
            time.sleep(1)

            async def audit():
                metadata = MetadataStore(settings)
                try:
                    async with metadata.uow() as session:
                        row = await session.get(ProcessingJobRow, build["job_id"])
                        count = await session.scalar(select(func.count()).select_from(ArtifactRow).where(ArtifactRow.job_id == build["job_id"]))
                        assert row.attempts == 1 and count == 1
                        return {"job_id": row.job_id, "attempts": row.attempts, "artifacts": count}
                finally:
                    await metadata.close()

            result["duplicate_broker_delivery"] = asyncio.run(audit())
            result["merged_openapi"] = "/api/chat" in client.get("/openapi.json").json()["paths"] and any(path.startswith("/api/v2/") for path in client.get("/openapi.json").json()["paths"])
            assert client.post("/api/auth/logout").status_code == 200
        result["status"] = "passed"
        (out / "recovery-result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result), flush=True)
    finally:
        for role in list(processes):
            stop(role)
        for log in logs:
            log.close()
        command("docker stop --timeout 15 " + container)
        ssh.close()


if __name__ == "__main__":
    main()
