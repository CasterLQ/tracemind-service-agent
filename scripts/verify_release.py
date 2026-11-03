"""Audit local release contents, locked CI and documentation without live services."""

import argparse
import hashlib
import json
import re
import sys
import tomllib
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import yaml

from eval.models import digest_json
from eval.validate import load_dataset

ROOT_FILES = (
    "pyproject.toml",
    "uv.lock",
    "langgraph.json",
    "alembic.ini",
    ".env.example",
    ".gitignore",
    ".gitattributes",
    "LICENSE",
    "README.md",
)


def release_files(root: Path) -> list[Path]:
    """Select source delivery files without user data, credentials or build caches."""
    files = {root / name for name in ROOT_FILES}
    for base in (
        "src",
        "eval",
        "scripts",
        "tests",
        "migrations",
        "docs",
        "deploy",
        "frontend",
        ".github/workflows",
    ):
        for path in (root / base).rglob("*"):
            if base == "eval":
                allowed = (
                    path.parent == root / "eval"
                    and (
                        path.suffix == ".py"
                        or path.name
                        in {
                            "dataset.jsonl",
                            "agentic_cases.jsonl",
                            "corpus_manifest.json",
                            "gold_review_receipt.json",
                            "GOLD_REVIEW.md",
                            "public_questions.json",
                            "public_sources.json",
                        }
                    )
                ) or (path.parent == root / "eval/corpus" and path.suffix == ".md") or (path.parent == root / "eval/public_corpus" and (path.suffix == ".md" or path.name == "REDIS_COPYING"))
                if not allowed:
                    continue
            if (
                path.is_file()
                and path.suffix != ".env"
                and not (path.name.startswith(".env") and path.name != ".env.example")
                and not any(
                    part in {"__pycache__", ".pytest_cache", "node_modules", "dist"}
                    or part.endswith(".egg-info")
                    for part in path.parts
                )
                and path.suffix not in {".pyc", ".pyo"}
            ):
                files.add(path)
    return sorted(files)


def release_fingerprint(root: Path) -> tuple[str, dict[str, str]]:
    """Bind launcher, CI, production code, tests, gold and documentation together."""
    hashes = {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in release_files(root)
    }
    return digest_json(hashes), hashes


def audit_ci(root: Path) -> dict[str, Any]:
    """Check that default jobs have no storage services, supplier keys or live gate."""
    names = ("unit-tests.yml", "integration-tests.yml")
    workflows = {}
    for name in names:
        raw = (root / ".github/workflows" / name).read_text(encoding="utf-8-sig")
        value = yaml.load(raw, Loader=yaml.BaseLoader)
        assert "schedule" not in value["on"]
        for job in value["jobs"].values():
            assert "services" not in job
            for step in job["steps"]:
                if "uses" in step:
                    assert re.fullmatch(
                        r"actions/(?:checkout|setup-python)@[a-f0-9]{40}", step["uses"]
                    )
                command = step.get("run", "")
                if "uv sync" in command or "uv run" in command:
                    assert "--locked" in command
                assert "pip install -" not in command and "curl" not in command
        workflows[name] = value
    offline = workflows["unit-tests.yml"]
    assert {"push", "pull_request", "workflow_dispatch"} <= set(offline["on"])
    assert "secrets." not in (root / ".github/workflows/unit-tests.yml").read_text(
        encoding="utf-8-sig"
    )
    settings = offline["jobs"]["offline"]["env"]
    assert all(
        settings[k] == "0"
        for k in (
            "TRACEMIND_RUN_INTEGRATION",
            "TRACEMIND_RUN_CHECKPOINT_INTEGRATION",
            "TRACEMIND_RUN_LEGACY_INTEGRATION",
        )
    )
    live = workflows["integration-tests.yml"]
    assert set(live["on"]) == {"workflow_dispatch"}
    assert (
        live["on"]["workflow_dispatch"]["inputs"]["run_storage_tests"]["default"]
        == "false"
    )
    assert live["jobs"]["storage"]["runs-on"] == ["self-hosted", "tracemind-test"]
    assert live["jobs"]["storage"]["if"] == "${{ inputs.run_storage_tests }}"
    assert all("API_KEY" not in key for key in live["jobs"]["storage"]["env"])
    return {
        "default": "offline",
        "real_storage": "manual_only",
        "action_references": "commit_pinned",
    }


def audit_docs(root: Path) -> int:
    """Check UTF-8, balanced fences and local paths/anchors, excluding upstream archive."""
    links = 0
    for path in [
        root / "README.md",
        *sorted((root / "docs").glob("*.md")),
        root / "eval/GOLD_REVIEW.md",
    ]:
        if path.name == "21-上游模板说明原文存档.md":
            continue
        content = path.read_text(encoding="utf-8-sig")
        assert "\ufffd" not in content and content.count("```") % 2 == 0, path.name
        for target in re.findall(r"\]\(([^)]+)\)", content):
            if re.match(r"[a-z]+://", target) or target.startswith("mailto:"):
                continue
            link, _, anchor = unquote(target.strip("<>")).partition("#")
            dest = (path.parent / link).resolve() if link else path
            assert dest.exists(), (path.name, target)
            if anchor and dest.suffix == ".md":
                anchors = {
                    re.sub(r"\s", "-", re.sub(r"[^\w\s-]", "", title.strip().lower()))
                    for title in re.findall(
                        r"^#+\s+(.+)$", dest.read_text(encoding="utf-8-sig"), re.M
                    )
                }
                assert anchor in anchors, (path.name, target)
            links += 1
    return links


def audit_wheel(root: Path, wheel: Path | None = None) -> dict[str, Any]:
    """Compare every canonical module/data byte and reject private build contents."""
    wheel = wheel or max((root / "dist").glob("*.whl"), key=lambda p: p.stat().st_mtime)
    production = sorted((root / "src/retrieval_graph").rglob("*.py"))
    other = sorted((root / "eval").glob("*.py")) + sorted(
        (root / "scripts").glob("*.py")
    )
    with zipfile.ZipFile(wheel) as archive:
        for path in production + other:
            name = (
                path.relative_to(root / "src").as_posix()
                if path in production
                else path.relative_to(root).as_posix()
            )
            assert archive.read(name) == path.read_bytes(), name
        data = [
            *sorted((root / "eval/public_corpus").glob("*")),
            root / "eval/public_questions.json",
            root / "eval/public_sources.json",
            *sorted((root / "eval/corpus").glob("*.md")),
            *(
                root / "eval" / name
                for name in (
                    "dataset.jsonl",
                    "agentic_cases.jsonl",
                    "corpus_manifest.json",
                    "gold_review_receipt.json",
                    "GOLD_REVIEW.md",
                )
            ),
            root / "scripts/start_demo.ps1",
        ]
        for path in sorted((root / "src/retrieval_graph/web").glob("*")):
            if path.is_file() and path.suffix in {
                ".html",
                ".css",
                ".js",
                ".mjs",
                ".svg",
            }:
                data.append(path)
        for path in data:
            name = (
                path.relative_to(root / "src").as_posix()
                if path.is_relative_to(root / "src")
                else path.relative_to(root).as_posix()
            )
            assert archive.read(name) == path.read_bytes()
        assert not any(
            any(
                p in {".env", "private-evidence", "eval-results", "__pycache__"}
                for p in Path(name).parts
            )
            for name in archive.namelist()
        )
    return {
        "wheel": wheel.name,
        "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
        "modules_matched": len(production + other),
        "data_files_matched": len(data),
    }


def audit(root: Path, wheel: Path | None = None) -> dict[str, Any]:
    """Run independent local integrity checks without equating them with cloud CI."""
    config = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert {"eval", "scripts", "retrieval_graph.storage"} <= set(
        config["tool"]["setuptools"]["packages"]
    )
    assert (
        hashlib.sha256((root / "LICENSE").read_bytes()).hexdigest()
        == "a01dcffdc1291b4043f2a81d249a9f3e45c9036f2308c9cdfeefe18371371e80"
    )
    assert (
        hashlib.sha256((root / "docs/21-上游模板说明原文存档.md").read_bytes()).hexdigest()
        == "b5c9939022b4d190865b3340eb8d04013a44710c32c08380bda312416ff6209b"
    )
    bundle = load_dataset(root / "eval/dataset.jsonl", require_human=True)
    assert bundle.manifest["synthetic_only"] is True
    fingerprint, hashes = release_fingerprint(root)
    return {
        "status": "passed",
        "release_sha256": fingerprint,
        "file_hashes": hashes,
        "gold_questions": len(bundle.cases),
        "ci": audit_ci(root),
        "local_document_links": audit_docs(root),
        "package": audit_wheel(root, wheel),
        "cloud_ci_executed": False,
        "c4_semantic_review": "pending",
    }


def source_zip(root: Path, report: dict[str, Any]) -> Path:
    """Create a new shareable source archive with no environment or private evidence."""
    name = (
        "tracemind-rag-source-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + ".zip"
    )
    target = root / "dist" / name
    with zipfile.ZipFile(target, "x", zipfile.ZIP_DEFLATED) as archive:
        for path in release_files(root):
            archive.write(path, path.relative_to(root).as_posix())
        archive.writestr(
            "RELEASE_MANIFEST.json", json.dumps(report, ensure_ascii=True, indent=2)
        )
    return target


def main() -> None:
    """Audit only by default; create an optional source zip without overwriting one."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-zip", action="store_true")
    parser.add_argument("--wheel", type=Path)
    args = parser.parse_args()
    try:
        report = audit(Path.cwd(), args.wheel)
        if args.source_zip:
            report["source_zip"] = str(source_zip(Path.cwd(), report))
    except Exception:
        sys.stdout.write('{"status":"failed","code":"RELEASE_AUDIT_FAILED"}\n')
        raise SystemExit(1) from None
    sys.stdout.write(json.dumps(report, ensure_ascii=True, indent=2) + "\n")


if __name__ == "__main__":
    main()
