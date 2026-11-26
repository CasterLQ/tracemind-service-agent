import json
import shutil
import socket
import subprocess
from pathlib import Path

import pytest
from pydantic import SecretStr

from retrieval_graph.settings import Settings


def test_missing_configuration_is_specific_without_exposing_values():
    from retrieval_graph.delivery import configuration_report

    options = {"_env_file": None}
    result = configuration_report(Settings(**options))
    assert result["status"] == "not_ready"
    assert {
        "DB_USER or MYSQL_DSN",
        "CHAT_API_KEY",
        "EMBEDDING_API_KEY",
        "DEV_AUTH_TOKENS",
    } <= set(result["missing_fields"])
    encoded = json.dumps(result)
    assert "mysql+asyncmy://" not in encoded


@pytest.mark.anyio
async def test_valid_configuration_and_occupied_port_do_not_connect_to_services(
    runtime,
):
    from retrieval_graph.delivery import configuration_report, port_available

    result = configuration_report(runtime.settings)
    assert result["missing_fields"] == [] and result["memory_enabled"] is False
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        assert not port_available("127.0.0.1", listener.getsockname()[1])
        assert listener.fileno() >= 0


@pytest.mark.anyio
async def test_private_credentials_are_never_in_preflight_report(runtime):
    from retrieval_graph.delivery import configuration_report

    runtime.settings.chat_api_key = SecretStr("a-private-chat-key")
    runtime.settings.embedding_api_key = SecretStr("a-private-embedding-key")
    result = configuration_report(runtime.settings)
    assert "a-private" not in json.dumps(result)


@pytest.mark.skipif(
    not (shutil.which("pwsh") or shutil.which("powershell")),
    reason="PowerShell unavailable",
)
def test_powershell_start_refuses_busy_port_without_killing_owner():
    shell = shutil.which("pwsh") or shutil.which("powershell")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        command = [
            shell,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(Path("scripts/start_demo.ps1").resolve()),
            "-Port",
            str(listener.getsockname()[1]),
            "-CheckOnly",
        ]
        completed = subprocess.run(
            command,
            capture_output=True,
            timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert completed.returncode != 0
        assert b"PORT_IN_USE" in completed.stdout + completed.stderr
        with socket.create_connection(listener.getsockname(), timeout=1):
            pass


def test_release_audit_and_live_aggregate_require_explicit_execution(
    tmp_path, monkeypatch
):
    from scripts.live_batch_c import main

    monkeypatch.setattr("sys.argv", ["live_batch_c"])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code != 0


@pytest.mark.parametrize("mutation", ["schedule", "secret"])
def test_offline_ci_audit_rejects_scheduled_or_secret_backed_jobs(tmp_path, mutation):
    from scripts.verify_release import audit_ci

    target = tmp_path / ".github/workflows"
    target.mkdir(parents=True)
    for name in ("unit-tests.yml", "integration-tests.yml"):
        source = Path(".github/workflows") / name
        if not source.is_file():
            source = Path(".github/workflow-templates") / name
        shutil.copyfile(source, target / name)
    path = target / "unit-tests.yml"
    text = path.read_text(encoding="utf-8-sig")
    if mutation == "schedule":
        text = text.replace("on:\n", "on:\n  schedule: []\n", 1)
    else:
        text = text.replace(
            'LANGSMITH_TRACING: "false"', 'LANGSMITH_TRACING: "${{ secrets.BAD_KEY }}"'
        )
    path.write_text(text, encoding="utf-8")
    with pytest.raises(AssertionError):
        audit_ci(tmp_path)


def test_context_audit_rejects_over_budget_log(tmp_path):
    from scripts.live_batch_c import context_audit

    (tmp_path / "worker.log").write_text(
        json.dumps(
            {
                "event": "context_built",
                "stage": "answer",
                "input_units": 9000,
                "output_reserved": 1536,
                "limit": 8192,
                "counter": "utf8-upper-v1",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(AssertionError):
        context_audit(tmp_path)


def test_source_delivery_excludes_overridden_evaluation_output_and_environment(
    tmp_path,
):
    from scripts.verify_release import release_files

    (tmp_path / "eval/custom-output").mkdir(parents=True)
    (tmp_path / "eval/custom-output/results.json").write_text(
        "private answer", encoding="utf-8"
    )
    (tmp_path / ".env").write_text("CHAT_API_KEY=synthetic-private", encoding="utf-8")
    (tmp_path / "eval/models.py").write_text("# public module", encoding="utf-8")
    names = {p.relative_to(tmp_path).as_posix() for p in release_files(tmp_path)}
    assert "eval/models.py" in names
    assert ".env" not in names and "eval/custom-output/results.json" not in names
