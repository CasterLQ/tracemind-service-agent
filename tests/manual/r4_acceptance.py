"""Rehearse R4 on dedicated real SQL/Milvus/Redis with explicit synthetic models."""

import asyncio
import concurrent.futures
import getpass
import json
import os
import secrets
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from uuid import uuid4

import httpx
import paramiko
from sqlalchemy import inspect, select, text
from sqlalchemy.engine import make_url

from r3_acceptance import post_job, wait_job
from r3_fixture_server import fixture_settings
from scripts.storage_roles import grants
from retrieval_graph.storage.checkpoints import CheckpointAdapter
from retrieval_graph.storage.models import ConversationRow, MessageRow, TurnRow
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.storage.versions import ReleaseRow

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "private-evidence/r4-20261113"
CONFIG = OUT / "real-services/fixture-config.json"


def save(name, value):
    (OUT / name).write_text(
        json.dumps(value, indent=2, ensure_ascii=False, default=str), encoding="utf-8"
    )


async def prepare_roles():
    settings = fixture_settings(CONFIG)
    checkpoint = await CheckpointAdapter.open(settings, setup=True)
    await checkpoint.close()
    metadata = MetadataStore(settings)
    url = make_url(settings.require_storage())
    setup = json.loads((OUT / "real-services/setup.json").read_text())
    values = json.loads(CONFIG.read_text())
    values["turn_lease_seconds"] = 4
    try:
        async with metadata.engine.begin() as connection:
            tables = await connection.run_sync(lambda c: inspect(c).get_table_names())
            for role in ("query", "knowledge", "worker"):
                username = "tm_r4_" + setup["identity"][:8] + "_" + role
                path = OUT / (role + "-config.json")
                existing = json.loads(path.read_text()) if path.exists() else None
                password = (
                    make_url(existing["mysql_dsn"]).password
                    if existing
                    else secrets.token_hex(20)
                )
                # All identifiers/passwords originate from bounded synthetic fixtures.
                await connection.execute(
                    text(
                        f"CREATE USER IF NOT EXISTS '{username}'@'%' IDENTIFIED BY '{password}'"
                    )
                )
                for statement in grants(url.database, username, role, tables):
                    await connection.execute(text(statement))
                config = dict(
                    values,
                    mysql_dsn=url.set(
                        username=username, password=password
                    ).render_as_string(hide_password=False),
                )
                path.write_text(json.dumps(config), encoding="utf-8")
                os.chmod(path, 0o600)
        save(
            "role-grants.json",
            {
                "database_scoped": True,
                "runtime_ddl": False,
                "query_index_writes": False,
                "worker_release_writes": False,
                "shared_row_filtering": "application authorization still required",
                "tables": tables,
            },
        )
    finally:
        await metadata.close()


async def audit(ids, resumed_key=None):
    metadata = MetadataStore(fixture_settings(CONFIG))
    try:
        async with metadata.uow() as session:
            releases = list(
                await session.scalars(
                    select(ReleaseRow).where(ReleaseRow.knowledge_base_id == ids["kb"])
                )
            )
            assert len(releases) == 3 and all(
                r.manifest_hash == r.review["manifest_hash"] for r in releases
            )
            bindings = {
                r.thread_id: r.index_namespace
                for r in await session.scalars(
                    select(ConversationRow).where(
                        ConversationRow.thread_id.in_(
                            [ids["old_thread"], ids["winner_thread"]]
                        )
                    )
                )
            }
            assert (
                bindings[ids["old_thread"]] == ids["kb"]
                and bindings[ids["winner_thread"]] == ids["winner"]
            )
            messages = list(
                await session.scalars(
                    select(MessageRow).where(
                        MessageRow.turn_id == ids["concurrent_turn"]
                    )
                )
            )
            assert len(messages) == 2
            if resumed_key:
                turns = list(
                    await session.scalars(
                        select(TurnRow).where(TurnRow.request_key == resumed_key)
                    )
                )
                assert len(turns) == 1 and turns[0].status == "completed"
            return {
                "releases": len(releases),
                "bindings": bindings,
                "concurrent_turn_messages": len(messages),
                "persistent_checkpoint": True,
            }
    finally:
        await metadata.close()


def main():
    setup = json.loads((OUT / "real-services/setup.json").read_text())
    remote = setup["remote_directory"]
    assert remote.startswith("/home/lqtoday/tracemind-r3-test-")
    asyncio.run(prepare_roles())
    print("Dedicated runtime role grants prepared", flush=True)
    ssh = paramiko.SSHClient()
    ssh.load_system_host_keys()
    password = getpass.getpass("SSH password: ")
    ssh.connect(
        "192.168.88.128",
        username="lqtoday",
        password=password,
        timeout=8,
        look_for_keys=False,
        allow_agent=False,
    )
    del password
    container = "tracemind-r4-" + setup["identity"] + "-worker-" + uuid4().hex[:6]
    processes = {}
    logs = []
    clients = []

    def command(value, timeout=35):
        _, out, err = ssh.exec_command(value, timeout=timeout)
        body = out.read().decode()
        if out.channel.recv_exit_status() != 0:
            raise RuntimeError(
                "Dedicated VM command failed: " + err.read().decode()[-400:]
            )
        return body

    def start(role):
        log = (OUT / (role + ".log")).open("a", encoding="utf-8")
        logs.append(log)
        if role.startswith("query"):
            args = [
                sys.executable,
                "tests/manual/r3_fixture_server.py",
                "--role",
                "query",
                "--config",
                str(OUT / "query-config.json"),
                "--log",
                str(OUT / (role + "-http.jsonl")),
                "--port",
                "18081" if role == "query1" else "18083",
                "--persistent-checkpoint",
            ]
        elif role == "knowledge":
            args = [
                sys.executable,
                "tests/manual/r3_fixture_server.py",
                "--role",
                "knowledge",
                "--config",
                str(OUT / "knowledge-config.json"),
                "--log",
                str(OUT / "knowledge-http.jsonl"),
                "--port",
                "18082",
            ]
        else:
            args = [
                sys.executable,
                "tests/manual/r3_fixture_dispatcher.py",
                "--config",
                str(OUT / "worker-config.json"),
            ]
        processes[role] = subprocess.Popen(
            args,
            cwd=ROOT,
            stdout=log,
            stderr=log,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )

    def stop(role, kill=False):
        process = processes.pop(role, None)
        if process:
            (process.kill if kill else process.terminate)()
            process.wait(timeout=15)

    def ready(port):
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            try:
                if (
                    httpx.get(f"http://127.0.0.1:{port}/docs", timeout=1).status_code
                    == 200
                ):
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        raise AssertionError("Fixture startup failed; inspect protected role log")

    def checked(client, kb, sid, label):
        response = client.post(
            f"/api/knowledge-bases/{kb}/versions",
            json={
                "name": label,
                "source_ids": [sid],
                "samples": [{"question": "E07 filter", "source_id": sid}],
            },
        )
        response.raise_for_status()
        vid = response.json()["version_id"]
        prefix = f"/api/v2/knowledge-bases/{kb}/versions/{vid}"
        preview = post_job(client, prefix + "/preview-jobs")
        wait_job(client, kb, preview["job_id"])
        build = post_job(
            client, prefix + "/build-jobs", {"preview_job_id": preview["job_id"]}
        )
        wait_job(client, kb, build["job_id"])
        check = post_job(client, prefix + "/check-jobs")
        wait_job(client, kb, check["job_id"])
        review = client.post(
            f"/api/knowledge-bases/{kb}/versions/{vid}/review",
            json={
                "note": "Synthetic publication gate fixture; not human semantic quality review."
            },
        )
        review.raise_for_status()
        assert review.json()["manifest_hash"] == review.json()["review_manifest_hash"]
        return vid

    def chat(client, kb, message, thread=None, key=None):
        body = {"message": message}
        if thread:
            body["thread_id"] = thread
        return client.post(
            f"/api/knowledge-bases/{kb}/chat",
            json=body,
            headers={"Idempotency-Key": key or uuid4().hex},
        )

    try:
        command("mkdir -p " + remote + "/evidence")
        names = (
            subprocess.check_output(
                ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
                cwd=ROOT,
            )
            .decode()
            .splitlines()
        )
        with zipfile.ZipFile(
            OUT / "vm-source.zip", "w", zipfile.ZIP_DEFLATED
        ) as archive:
            for name in names:
                if (ROOT / name).is_file():
                    archive.write(ROOT / name, name)
        with ssh.open_sftp() as sftp:
            sftp.put(str(OUT / "vm-source.zip"), remote + "/source.zip")
            sftp.put(str(OUT / "worker-config.json"), remote + "/worker-config.json")
            sftp.chmod(remote + "/worker-config.json", 0o600)
        command(
            "python3 -c \"import zipfile;zipfile.ZipFile('"
            + remote
            + "/source.zip').extractall('"
            + remote
            + "')\""
        )
        command(
            "docker run -d --name "
            + container
            + " --label tracemind.acceptance=r4 --user 1000:1000 --network host --memory 1g --cpus 1 --pids-limit 128 --cap-drop ALL --security-opt no-new-privileges:true -e PYTHONPATH=/r3/src -e PYTHONDONTWRITEBYTECODE=1 -v "
            + remote
            + ":/r3:ro -v "
            + remote
            + "/evidence:/evidence --entrypoint /app/.venv/bin/python tracemind-ingest:20261102-k2 -u /r3/tests/manual/r3_fixture_worker.py --config /r3/worker-config.json --report /evidence/embedding.json"
        )
        for role in ("query1", "query2", "knowledge", "dispatcher"):
            start(role)
        for port in (18081, 18083, 18082):
            ready(port)
        management = httpx.Client(base_url="http://127.0.0.1:18082", timeout=35)
        clients.append(management)
        response = management.post(
            "/api/auth/login",
            json={"username": "r3_demo", "password": "R3-Synthetic-Only-2026!"},
        )
        response.raise_for_status()
        token = "Bearer " + response.json()["access_token"]
        for port in (18081, 18083):
            client = httpx.Client(
                base_url=f"http://127.0.0.1:{port}",
                timeout=35,
                headers={"Authorization": token},
            )
            clients.append(client)
        management.headers["Authorization"] = token
        q1, q2 = clients[1:]
        response = management.post(
            "/api/knowledge-bases",
            json={"name": "R4 real-service publication rehearsal"},
        )
        response.raise_for_status()
        kb = response.json()["knowledge_base_id"]
        response = management.post(
            f"/api/knowledge-bases/{kb}/sources",
            files={
                "file": (
                    "r4.md",
                    b"# Synthetic R4\nE07 filter blocked; stop the pump before inspection.",
                    "text/markdown",
                )
            },
        )
        response.raise_for_status()
        sid = response.json()["source_id"]
        prefix = f"/api/v2/knowledge-bases/{kb}"
        preview = post_job(management, prefix + f"/sources/{sid}/preview-jobs")
        wait_job(management, kb, preview["job_id"])
        build = post_job(
            management,
            prefix + f"/sources/{sid}/build-jobs",
            {"preview_job_id": preview["job_id"]},
        )
        wait_job(management, kb, build["job_id"])
        old = chat(q1, kb, "E07 filter?")
        old.raise_for_status()
        ids = {
            "kb": kb,
            "source": sid,
            "old_thread": old.json()["thread_id"],
            "old_citation": old.json()["citations"][0],
        }
        a = checked(management, kb, sid, "A")
        b = checked(management, kb, sid, "B")
        print("Real Linux worker built and checked both candidates", flush=True)

        def publish(vid, current):
            return management.post(
                f"/api/knowledge-bases/{kb}/versions/{vid}/publish",
                json={"expected_current": current},
            )

        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(publish, vid, None) for vid in (a, b)]
            responses = [f.result() for f in futures]
        assert sorted(r.status_code for r in responses) == [200, 409], [
            (r.status_code, r.text) for r in responses
        ]
        winner = (a, b)[
            next(i for i, r in enumerate(responses) if r.status_code == 200)
        ]
        loser = b if winner == a else a
        ids.update(winner=winner, other=loser)
        save("real-ids-progress.json", ids)
        fresh = chat(q2, kb, "E07 filter?")
        fresh.raise_for_status()
        ids["winner_thread"] = fresh.json()["thread_id"]
        pinned = chat(q2, kb, "E07 again?", ids["old_thread"])
        pinned.raise_for_status()
        assert (
            pinned.json()["citations"][0]["document_id"]
            == ids["old_citation"]["document_id"]
        )
        assert publish(loser, winner).status_code == 200
        assert publish(winner, loser).status_code == 200
        key = uuid4().hex
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            first = pool.submit(
                chat, q1, kb, "R4_SLOW_QUERY E07", ids["winner_thread"], key
            )
            time.sleep(0.4)
            second = chat(q2, kb, "R4_SLOW_QUERY E07", ids["winner_thread"], key)
            completed = first.result()
        assert completed.status_code == 200 and second.status_code == 409, (
            completed.text,
            second.text,
        )
        replay = chat(q2, kb, "R4_SLOW_QUERY E07", ids["winner_thread"], key)
        assert replay.status_code == 200 and replay.json() == completed.json()
        ids["concurrent_turn"] = completed.json()["turn_id"]
        save("real-ids-progress.json", ids)
        resume_key = uuid4().hex
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            future = pool.submit(
                chat,
                q1,
                kb,
                "R4_SLOW_QUERY E07 recover",
                ids["winner_thread"],
                resume_key,
            )
            time.sleep(0.6)
            stop("query1", kill=True)
            try:
                future.result()
            except httpx.HTTPError:
                pass
        time.sleep(4.3)
        recovered = chat(
            q2, kb, "R4_SLOW_QUERY E07 recover", ids["winner_thread"], resume_key
        )
        recovered.raise_for_status()
        print(
            "Competing publication and cross-process idempotency/recovery passed",
            flush=True,
        )
        save("real-ids.json", ids)
        save(
            "real-result.json",
            {
                "status": "passed",
                "storage": "real MySQL0015/Milvus/Redis",
                "worker": "real Linux Celery",
                "models": "explicit synthetic fixtures",
                "runtime_accounts": "three restricted SQL roles",
                "publish_competition": [r.status_code for r in responses],
                "hard_kill_resume": True,
                "audit": asyncio.run(audit(ids, resume_key)),
            },
        )
    finally:
        for client in clients:
            client.close()
        for role in list(processes):
            stop(role)
        try:
            (OUT / "worker.log").write_text(
                command("docker logs " + container + " 2>&1"), encoding="utf-8"
            )
            command("docker stop -t 10 " + container)
        finally:
            ssh.close()
            for log in logs:
                log.close()


if __name__ == "__main__":
    main()
