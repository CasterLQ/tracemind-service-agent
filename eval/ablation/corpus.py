"""Build the deterministic multi-model, multi-version Prusa manual corpus."""

from __future__ import annotations

import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from retrieval_graph.ingestion.loaders import make_chunks
from retrieval_graph.settings import Settings

NEW_COMMIT = "731cf8f46ab4c07a0c0d2578236628b9697db9f1"
OLD_COMMIT = "4d9bab2eb968bf80145ed49b515aaaac833f8486"
NEW_VERSION = "docs-" + NEW_COMMIT[:12]
OLD_VERSION = "docs-" + OLD_COMMIT[:12]

UPSTREAM_REPO = "https://github.com/prusa3d/Prusa-Error-Codes"
SOURCES_ROOT = Path("data/knowledge-graph/manuals/sources")


@dataclass(frozen=True)
class CorpusDocument:
    """One scoped manual document derived deterministically from a pinned upstream file."""

    filename: str
    knowledge_model: str
    knowledge_version: str
    content: str
    upstream_url: str
    original_path: str
    original_sha256: str
    license_name: str = "GPL-3.0"

    @property
    def content_sha256(self) -> str:
        """Return the SHA256 digest of the exact uploaded UTF-8 bytes."""
        return sha256(self.content.encode("utf-8")).hexdigest()


def _read_source(commit_dir: str, rel_name: str, commit_sha: str, root: Path) -> tuple[str, str, str, str]:
    """Read a pinned local original and verify it exists alongside its license."""
    base = root / commit_dir
    license_file = base / "LICENSE"
    if not license_file.exists():
        raise FileNotFoundError(f"Missing GPLv3 LICENSE in {base}")
    target = base / rel_name
    raw = target.read_bytes()
    upstream_rel = f"yaml/{rel_name}" if rel_name.endswith(".yaml") else rel_name
    url = f"https://raw.githubusercontent.com/prusa3d/Prusa-Error-Codes/{commit_sha}/{upstream_rel}"
    return raw.decode("utf-8"), url, str(target.as_posix()), sha256(raw).hexdigest()


def _slice_between(text: str, start: str, end: str | None = None) -> str:
    """Slice a YAML section verbatim between two exact markers."""
    left = text.index(start)
    if end is None:
        return text[left:]
    return text[left : text.index(end, left + len(start))]


def _filter_buddy_entries(text: str, model: str) -> list[str]:
    """Select all Buddy entries applicable to a specific printer firmware flavor."""
    entries = re.split(r"(?m)(?=^  - code: )", text)[1:]
    matched: list[str] = []
    for entry in entries:
        match = re.search(r"(?m)^    printers:\s*\[([^\]]+)\]", entry)
        if match is None or re.search(rf"\b{re.escape(model)}\b", match.group(1)):
            matched.append(entry)
    return matched


def _split_buddy_categories(entries: list[str]) -> dict[str, list[str]]:
    """Group Buddy entries into subsystem manuals by Prusa error-code category digit."""
    cats: dict[str, list[str]] = {
        "mechanical": [],
        "temperature": [],
        "electrical": [],
        "connectivity": [],
        "system": [],
    }
    for entry in entries:
        match = re.search(r'code:\s*"([^"]+)"', entry)
        code = match.group(1) if match else ""
        digit = code[2] if len(code) >= 3 else "9"
        if digit == "1":
            cats["mechanical"].append(entry)
        elif digit == "2":
            cats["temperature"].append(entry)
        elif digit == "3":
            cats["electrical"].append(entry)
        elif digit in {"4", "8"}:
            cats["connectivity"].append(entry)
        else:
            cats["system"].append(entry)
    return cats


def build_corpus(root: Path = SOURCES_ROOT) -> list[CorpusDocument]:
    """Construct the 34-file multi-model, multi-version official Prusa corpus (~194 chunks)."""
    mmu_new, mmu_new_url, mmu_new_path, mmu_new_sha = _read_source(
        "prusa-731cf8f46ab4", "mmu-error-codes.yaml", NEW_COMMIT, root
    )
    mmu_old, mmu_old_url, mmu_old_path, mmu_old_sha = _read_source(
        "prusa-4d9bab2eb968", "mmu-error-codes.yaml", OLD_COMMIT, root
    )
    buddy_new, buddy_new_url, buddy_new_path, buddy_new_sha = _read_source(
        "prusa-731cf8f46ab4", "buddy-error-codes.yaml", NEW_COMMIT, root
    )
    buddy_old, buddy_old_url, buddy_old_path, buddy_old_sha = _read_source(
        "prusa-4d9bab2eb968", "buddy-error-codes.yaml", OLD_COMMIT, root
    )
    readme, readme_url, readme_path, readme_sha = _read_source(
        "prusa-731cf8f46ab4", "README.md", NEW_COMMIT, root
    )

    docs: list[CorpusDocument] = []

    # 1. MMU new (docs-731cf8f46ab4)
    mmu_slices_new = [
        ("mmu-mechanical.txt", _slice_between(mmu_new, "# MECHANICAL", '- code: "04201"')),
        ("mmu-thermal.txt", _slice_between(mmu_new, '- code: "04201"', '- code: "04301"')),
        ("mmu-electrical.txt", _slice_between(mmu_new, '- code: "04301"', '- code: "04401"')),
        ("mmu-system.txt", _slice_between(mmu_new, '- code: "04401"', None)),
    ]
    for filename, text in mmu_slices_new:
        docs.append(
            CorpusDocument(
                filename=filename,
                knowledge_model="MMU",
                knowledge_version=NEW_VERSION,
                content=text,
                upstream_url=mmu_new_url,
                original_path=mmu_new_path,
                original_sha256=mmu_new_sha,
            )
        )
    docs.append(
        CorpusDocument(
            filename="mmu-code-format.md",
            knowledge_model="MMU",
            knowledge_version=NEW_VERSION,
            content=readme.split("## YAML files structure")[0],
            upstream_url=readme_url,
            original_path=readme_path,
            original_sha256=readme_sha,
        )
    )

    # 2. MMU old (docs-4d9bab2eb968)
    mmu_slices_old = [
        ("mmu-mechanical-old.txt", _slice_between(mmu_old, "# MECHANICAL", '- code: "04201"')),
        ("mmu-thermal-old.txt", _slice_between(mmu_old, '- code: "04201"', '- code: "04301"')),
        ("mmu-electrical-old.txt", _slice_between(mmu_old, '- code: "04301"', '- code: "04401"')),
        ("mmu-system-old.txt", _slice_between(mmu_old, '- code: "04401"', None)),
    ]
    for filename, text in mmu_slices_old:
        docs.append(
            CorpusDocument(
                filename=filename,
                knowledge_model="MMU",
                knowledge_version=OLD_VERSION,
                content=text,
                upstream_url=mmu_old_url,
                original_path=mmu_old_path,
                original_sha256=mmu_old_sha,
            )
        )

    # 3. Buddy NEW (MK4, XL, MINI) and OLD (MK4, XL)
    buddy_specs = [
        ("MK4", NEW_VERSION, "", buddy_new, buddy_new_url, buddy_new_path, buddy_new_sha),
        ("MK4", OLD_VERSION, "-old", buddy_old, buddy_old_url, buddy_old_path, buddy_old_sha),
        ("XL", NEW_VERSION, "", buddy_new, buddy_new_url, buddy_new_path, buddy_new_sha),
        ("XL", OLD_VERSION, "-old", buddy_old, buddy_old_url, buddy_old_path, buddy_old_sha),
        ("MINI", NEW_VERSION, "", buddy_new, buddy_new_url, buddy_new_path, buddy_new_sha),
    ]
    for model, version, suffix, raw_text, url, path_str, orig_sha in buddy_specs:
        entries = _filter_buddy_entries(raw_text, model)
        cats = _split_buddy_categories(entries)
        prefix = model.lower()
        for cat, cat_entries in cats.items():
            if not cat_entries:
                continue
            header = f"# Prusa {model} Error Codes ({cat}, {version})\n"
            docs.append(
                CorpusDocument(
                    filename=f"{prefix}-{cat}{suffix}.txt",
                    knowledge_model=model,
                    knowledge_version=version,
                    content=header + "".join(cat_entries),
                    upstream_url=url,
                    original_path=path_str,
                    original_sha256=orig_sha,
                )
            )
    return docs


def summarize_corpus(
    docs: list[CorpusDocument], settings: Settings | None = None
) -> dict[str, Any]:
    """Compute deterministic chunk counts and digests for audit and manifest freezing."""
    cfg = settings or Settings(_env_file=None)  # type: ignore[call-arg]
    by_scope: dict[str, dict[str, int]] = {}
    total_chunks = 0
    files: list[dict[str, Any]] = []
    for doc in docs:
        chunks = make_chunks(
            [(None, doc.content)], "doc", "eval", doc.filename, "gen", cfg
        )
        count = len(chunks)
        total_chunks += count
        scope_key = f"{doc.knowledge_model}@{doc.knowledge_version}"
        bucket = by_scope.setdefault(scope_key, {"files": 0, "chunks": 0, "chars": 0})
        bucket["files"] += 1
        bucket["chunks"] += count
        bucket["chars"] += len(doc.content)
        files.append(
            {
                "filename": doc.filename,
                "knowledge_model": doc.knowledge_model,
                "knowledge_version": doc.knowledge_version,
                "chars": len(doc.content),
                "chunks": count,
                "content_sha256": doc.content_sha256,
                "original_sha256": doc.original_sha256,
                "upstream_url": doc.upstream_url,
            }
        )
    digest_input = "|".join(f"{f['filename']}:{f['content_sha256']}" for f in files)
    return {
        "upstream_repo": UPSTREAM_REPO,
        "commits": {"new": NEW_COMMIT, "old": OLD_COMMIT},
        "total_files": len(docs),
        "total_chunks": total_chunks,
        "chunk_size": cfg.chunk_size,
        "chunk_overlap": cfg.chunk_overlap,
        "by_scope": by_scope,
        "corpus_sha256": sha256(digest_input.encode("utf-8")).hexdigest(),
        "files": files,
    }
