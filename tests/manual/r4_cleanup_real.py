"""Verify SQL-hidden async deletion and stale citations with the real Linux worker."""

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
from r3_fixture_server import fixture_settings
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.storage.models import DocumentRow
from retrieval_graph.storage.milvus import MilvusStore

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "private-evidence/r4-20261113"


async def state(identity):
    metadata = MetadataStore(
        fixture_settings(OUT / "real-services/fixture-config.json")
    )
    vectors = MilvusStore(metadata.settings)
    try:
        async with metadata.uow() as session:
            row = await session.get(DocumentRow, identity)
        count = await vectors._call(
            "query",
            collection_name=metadata.settings.milvus_collection,
            filter="user_id == {owner} and document_id == {doc} and generation == {generation}",
            filter_params={
                "owner": row.user_id,
                "doc": identity,
                "generation": row.generation,
            },
            output_fields=["count(*)"],
        )
        return row.status, count[0]["count(*)"]
    finally:
        await vectors.close()
        await metadata.close()


def main():
    setup = json.loads((OUT / "real-services/setup.json").read_text())
    remote = setup["remote_directory"]
    assert remote.startswith("/home/lqtoday/tracemind-r3-test-")
    ssh = paramiko.SSHClient()
    ssh.load_system_host_keys()
    password = getpass.getpass("SSH password: ")
    ssh.connect(
        "192.168.88.128",
        username="lqtoday",
        password=password,
        look_for_keys=False,
        allow_agent=False,
        timeout=8,
    )
    del password
    processes = []
    logs = []
    container = "tracemind-r4-" + setup["identity"] + "-cleanup-" + uuid4().hex[:6]

    def command(value):
        _, out, err = ssh.exec_command(value, timeout=30)
        body = out.read().decode()
        assert out.channel.recv_exit_status() == 0, err.read().decode()[-200:]
        return body

    def start(args, name):
        log = (OUT / (name + ".log")).open("a", encoding="utf-8")
        logs.append(log)
        processes.append(
            subprocess.Popen(
                [sys.executable, *args],
                cwd=ROOT,
                stdout=log,
                stderr=log,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        )

    try:
        names = (
            subprocess.check_output(
                ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
                cwd=ROOT,
            )
            .decode()
            .splitlines()
        )
        with zipfile.ZipFile(
            OUT / "cleanup-source.zip", "w", zipfile.ZIP_DEFLATED
        ) as archive:
            for name in names:
                if (ROOT / name).is_file():
                    archive.write(ROOT / name, name)
        with ssh.open_sftp() as sftp:
            sftp.put(str(OUT / "cleanup-source.zip"), remote + "/cleanup-source.zip")
        command(
            "python3 -c \"import zipfile;zipfile.ZipFile('"
            + remote
            + "/cleanup-source.zip').extractall('"
            + remote
            + "')\""
        )
        for role, port in (("knowledge", 18082), ("query", 18081)):
            args = [
                "tests/manual/r3_fixture_server.py",
                "--role",
                role,
                "--config",
                str(OUT / (role + "-config.json")),
                "--log",
                str(OUT / ("cleanup-" + role + "-http.jsonl")),
                "--port",
                str(port),
            ]
            if role == "query":
                args.append("--persistent-checkpoint")
            start(args, "cleanup-" + role)
        with (
            httpx.Client(base_url="http://127.0.0.1:18082", timeout=30) as management,
            httpx.Client(base_url="http://127.0.0.1:18081", timeout=30) as query,
        ):
            for port in (18082, 18081):
                deadline = time.monotonic() + 30
                while True:
                    try:
                        if (
                            httpx.get(
                                f"http://127.0.0.1:{port}/docs", timeout=1
                            ).status_code
                            == 200
                        ):
                            break
                    except httpx.HTTPError:
                        pass
                    assert time.monotonic() < deadline
                    time.sleep(0.2)
            login = management.post(
                "/api/auth/login",
                json={"username": "r3_demo", "password": "R3-Synthetic-Only-2026!"},
            )
            login.raise_for_status()
            for client in (management, query):
                client.headers["Authorization"] = (
                    "Bearer " + login.json()["access_token"]
                )
            key = uuid4().hex
            body = {"message": "E07 private historical filter?"}
            response = query.post(
                "/api/chat", json=body, headers={"Idempotency-Key": key}
            )
            response.raise_for_status()
            answer = response.json()
            citation = answer["citations"][0]
            identity = citation["document_id"]
            deleted = management.delete("/api/documents/" + identity)
            assert deleted.status_code == 202, deleted.text
            assert asyncio.run(state(identity))[0] == "deleting"
            assert asyncio.run(state(identity))[1] > 0
            replay = query.post(
                "/api/chat", json=body, headers={"Idempotency-Key": key}
            )
            assert (
                replay.status_code == 409
                and replay.json()["error"]["code"] == "RESULT_STALE"
            )
            stale = query.get(
                f"/api/conversations/{answer['thread_id']}/turns/{answer['turn_id']}/citations/{citation['chunk_id']}"
            )
            assert (
                stale.status_code == 409
                and stale.json()["error"]["code"] == "CITATION_STALE"
            )
            command(
                "docker run -d --name "
                + container
                + " --label tracemind.acceptance=r4-cleanup --user 1000:1000 --network host --memory 1g --cpus 1 --pids-limit 128 --cap-drop ALL --security-opt no-new-privileges:true -e PYTHONPATH=/r3/src -e PYTHONDONTWRITEBYTECODE=1 -v "
                + remote
                + ":/r3:ro -v "
                + remote
                + "/evidence:/evidence --entrypoint /app/.venv/bin/python tracemind-ingest:20261102-k2 -u /r3/tests/manual/r3_fixture_worker.py --config /r3/worker-config.json --report /evidence/cleanup-embeddings.json"
            )
            start(
                [
                    "tests/manual/r3_fixture_dispatcher.py",
                    "--config",
                    str(OUT / "worker-config.json"),
                ],
                "cleanup-dispatcher",
            )
            deadline = time.monotonic() + 60
            while True:
                final = asyncio.run(state(identity))
                if final == ("deleted", 0):
                    break
                assert time.monotonic() < deadline, final
                time.sleep(0.5)
            assert (
                command(
                    "test ! -f " + remote + "/evidence/cleanup-embeddings.json; echo $?"
                ).strip()
                == "0"
            )
            management.post("/api/auth/logout")
            result = {
                "status": "passed",
                "delete_http": 202,
                "sql_hidden_before_worker": True,
                "vector_present_until_worker": True,
                "stale_replay": "RESULT_STALE",
                "stale_citation": "CITATION_STALE",
                "final_sql": "deleted",
                "final_vectors": 0,
                "embedding_calls": 0,
                "worker": "real Linux Celery with restricted SQL role",
            }
            (OUT / "cleanup-real-result.json").write_text(
                json.dumps(result, indent=2), encoding="utf-8"
            )
            print(json.dumps(result))
    finally:
        for process in processes:
            process.terminate()
            process.wait(timeout=15)
        try:
            (OUT / "cleanup-worker.log").write_text(
                command("docker logs " + container + " 2>&1"), encoding="utf-8"
            )
            command("docker stop -t 10 " + container)
        finally:
            for log in logs:
                log.close()
            ssh.close()


if __name__ == "__main__":
    main()
