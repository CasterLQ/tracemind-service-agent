"""Run the existing C1/C2 and C3 live acceptances as a bounded release check."""

import argparse
import asyncio
import importlib.metadata
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from scripts import live_c3, live_c12
from scripts.verify_release import release_fingerprint


def context_audit(folder: Path) -> dict:
    """Verify actual process logs respect declared context and memory envelopes."""
    contexts = []
    attempts = 0
    for log in folder.rglob("*.log"):
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if value.get("event") == "context_built":
                assert value["input_units"] + value["output_reserved"] <= value["limit"]
                assert value.get("memory_units", 0) <= 512
                assert value["counter"] == "utf8-upper-v1"
                contexts.append(value)
            if value.get("event") == "model_attempt" and value.get("kind") == "chat":
                attempts += 1
    assert contexts and any(c["stage"] == "answer" for c in contexts)
    return {
        "contexts_checked": len(contexts),
        "maximum_input_plus_output": max(
            c["input_units"] + c["output_reserved"] for c in contexts
        ),
        "maximum_memory_units": max(c.get("memory_units", 0) for c in contexts),
        "observed_chat_http_attempts": attempts,
        "counter": "utf8-upper-v1",
    }


async def run() -> dict:
    """Preserve previous receipts and mark C4 semantic review independently."""
    identifier = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:10]
    folder = Path("private-evidence") / ("c5-live-" + identifier)
    folder.mkdir(parents=True, exist_ok=False)
    report = {
        "status": "not_completed",
        "scope": "C5 engineering acceptance; C4 semantic review remains pending",
        "started_at": datetime.now(UTC).isoformat(),
        "source_sha256": release_fingerprint(Path.cwd())[0],
        "source_fingerprint_scope": "release_files including launch, CI, code, tests and documentation",
        "components": {
            name: importlib.metadata.version(name)
            for name in (
                "tracemind-rag",
                "langgraph",
                "langgraph-checkpoint",
                "langgraph-checkpoint-mysql",
                "SQLAlchemy",
                "asyncmy",
                "pymilvus",
            )
        },
        "receipt_dir": str(folder),
        "checks": [],
    }
    try:
        async with asyncio.timeout(600):
            c12 = await live_c12.run(folder / "c12")
            assert (
                c12["status"] == "passed"
                and c12["sql_checkpoint_cleanup"]
                == c12["collection_cleanup"]
                == "completed"
            )
            report["c12"] = c12
            report["checks"].extend(c12["checks"])
            c3 = await live_c3.run(folder / "c3")
            assert (
                c3["status"] == "passed"
                and c3["sql_checkpoint_cleanup"]
                == c3["collection_cleanup"]
                == "completed"
            )
            report["c3"] = c3
            report["checks"].extend(c3["checks"])
            report["context_audit"] = context_audit(folder)
            report["status"] = "passed"
    except BaseException as exc:
        report["failure_code"] = getattr(exc, "code", type(exc).__name__)
        raise
    finally:
        report["finished_at"] = datetime.now(UTC).isoformat()
        (folder / "acceptance.json").write_text(
            json.dumps(report, ensure_ascii=True, indent=2), encoding="utf-8"
        )
    return report


def main() -> None:
    """Require explicit live execution; never silently consume supplier calls."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.parse_args()
    try:
        report = asyncio.run(run())
    except Exception as exc:
        sys.stdout.write(
            json.dumps(
                {
                    "status": "not_completed",
                    "code": getattr(exc, "code", type(exc).__name__),
                }
            )
            + "\n"
        )
        raise SystemExit(1) from None
    sys.stdout.write(json.dumps(report, ensure_ascii=True) + "\n")


if __name__ == "__main__":
    main()
