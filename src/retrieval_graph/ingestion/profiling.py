"""Describe explicitly selected local files without models, indexing or body export."""

from collections import Counter
from hashlib import sha256
from math import ceil
from pathlib import Path
from typing import Any

from retrieval_graph.errors import AppError
from retrieval_graph.ingestion.loaders import load_pages, make_chunks, validate_file
from retrieval_graph.settings import Settings


def distribution(values: list[int]) -> dict[str, int | float | None]:
    """Report deterministic nearest-rank quantiles with explicit empty values."""
    ordered = sorted(values)
    return {
        "count": len(values),
        "min": min(values) if values else None,
        "max": max(values) if values else None,
        "mean": round(sum(values) / len(values), 2) if values else None,
        **{
            f"p{p}": ordered[max(0, ceil(len(ordered) * p / 100) - 1)]
            if ordered
            else None
            for p in (50, 90, 95)
        },
    }


def profile_files(
    paths: list[Path], settings: Settings, *, include_text: bool = False
) -> dict[str, Any]:
    """Inspect bounded files; compare strategies under the same configured budgets."""
    if not paths or len(paths) > 100:
        raise ValueError("Select between 1 and 100 files")
    files: list[dict[str, Any]] = []
    hashes: set[str] = set()
    total_bytes = 0
    for path in paths:
        row: dict[str, Any] = {
            "filename": path.name,
            "format": path.suffix.lower().lstrip("."),
            "warnings": [],
        }
        files.append(row)
        try:
            size = path.stat().st_size
            if size > settings.max_file_bytes:
                raise AppError("FILE_TOO_LARGE", "文件超过画像大小限制。", 413)
            total_bytes += size
            if total_bytes > 50 * 1024 * 1024:
                raise ValueError(
                    "Selected file bytes exceed 50 MiB; profile smaller batches"
                )
            with path.open("rb") as source:
                content = source.read(settings.max_file_bytes + 1)
            name, kind = validate_file(path.name, content, settings)
            signature = sha256(content).hexdigest()
            row.update(
                bytes=len(content), sha256=signature, duplicate=signature in hashes
            )
            hashes.add(signature)
            pages = load_pages(content, kind, settings)
            text = "\n".join(value for _, value in pages)
            row.update(
                status="parsed",
                pages=len(pages),
                empty_pages=sum(not value for _, value in pages),
                characters=len(text),
                utf8_bytes=len(text.encode()),
                replacement_characters=text.count("\ufffd"),
                control_characters=sum(
                    ord(char) < 32 and char not in "\n\r\t" for char in text
                ),
                strategies={},
            )
            if row["empty_pages"]:
                row["warnings"].append("EMPTY_PAGES")
            if row["replacement_characters"] or row["control_characters"]:
                row["warnings"].append("SUSPICIOUS_CHARACTERS")
            for strategy in ("chars", "structure"):
                options = settings.model_copy(
                    update={"chunk_strategy": strategy, "async_ingest_enabled": False}
                )
                try:
                    chunks = make_chunks(
                        pages, "0" * 32, "local_profile", name, "1" * 32, options
                    )
                    result: dict[str, Any] = {
                        "status": "ok",
                        "chunking_version": options.chunking_version_for(kind),
                        "chunk_count": len(chunks),
                        "characters": distribution(
                            [len(chunk.page_content) for chunk in chunks]
                        ),
                        "utf8_bytes": distribution(
                            [len(chunk.page_content.encode()) for chunk in chunks]
                        ),
                        "total_chunk_characters": sum(
                            len(chunk.page_content) for chunk in chunks
                        ),
                        "section_count": len(
                            {
                                tuple(chunk.metadata.get("section_path", []))
                                for chunk in chunks
                                if chunk.metadata.get("section_path")
                            }
                        ),
                    }
                    if include_text:
                        result["chunks"] = [
                            {
                                "chunk_index": chunk.metadata["chunk_index"],
                                "page_number": chunk.metadata["page_number"],
                                "section_path": chunk.metadata.get("section_path", []),
                                "text": chunk.page_content,
                            }
                            for chunk in chunks
                        ]
                    row["strategies"][strategy] = result
                except AppError as exc:
                    row["strategies"][strategy] = {
                        "status": "rejected",
                        "error": exc.code,
                    }
        except AppError as exc:
            row.update(status="rejected", error=exc.code)
        except OSError:
            row.update(status="rejected", error="FILE_UNREADABLE")
    parsed = [row for row in files if row.get("status") == "parsed"]
    return {
        "schema_version": 1,
        "scope": "local_file_profile_not_retrieval_quality_evaluation",
        "model_calls": 0,
        "database_writes": 0,
        "contains_source_text": include_text,
        "parameters": {
            "chunk_size_characters": settings.chunk_size,
            "requested_overlap_characters": settings.chunk_overlap,
            "embedding_max_input_bytes": settings.embedding_max_input_bytes,
        },
        "summary": {
            "selected_files": len(files),
            "parsed_files": len(parsed),
            "rejected_files": len(files) - len(parsed),
            "duplicate_files": sum(bool(row.get("duplicate")) for row in files),
            "format_counts": dict(Counter(row["format"] for row in files)),
            "characters": distribution([row["characters"] for row in parsed]),
        },
        "files": files,
    }
