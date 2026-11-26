"""Inventory technical manuals and operator-declared scope before graph extraction."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from retrieval_graph.contracts.files import validate_file
from retrieval_graph.errors import AppError
from retrieval_graph.ingestion.loaders import load_pages
from retrieval_graph.knowledge_scope import parse_scope
from retrieval_graph.settings import Settings


class ManualMetadata(BaseModel):
    """Record actual operator declarations without assigning semantic quality labels."""

    model_config = ConfigDict(extra="forbid", strict=True)
    knowledge_model: str = Field(min_length=1, max_length=128)
    knowledge_version: str = Field(min_length=1, max_length=64)
    source: str = Field(min_length=1, max_length=2000)
    permission_note: str = Field(min_length=1, max_length=2000)
    permission_confirmed: bool
    scope_confirmed: bool


def inventory(directory: Path):
    """Use bounded local originals, byte hashes and the existing parser to describe readiness."""
    directory = directory.resolve()
    if not directory.is_dir():
        raise ValueError("Manual directory does not exist")
    settings = Settings(_env_file=None)
    files = []
    for path in sorted(directory.iterdir()):
        if (
            not path.is_file()
            or path.name == "README.md"
            or path.name.endswith(".metadata.json")
        ):
            continue
        item = {"filename": path.name, "status": "pending", "semantic_review": None}
        files.append(item)
        if len(files) > 100:
            raise ValueError("First corpus inventory supports at most 100 files")
        try:
            if not path.resolve().is_relative_to(directory):
                raise AppError(
                    "SOURCE_OUTSIDE_DIRECTORY", "原件链接位于接收目录外。", 422
                )
            with path.open("rb") as stream:
                content = stream.read(settings.max_file_bytes + 1)
            name, kind = validate_file(path.name, content, settings)
            item.update(
                filename=name,
                sha256=sha256(content).hexdigest(),
                bytes=len(content),
                format=kind,
            )
            pages = load_pages(content, kind, settings)
            item.update(
                pages=len(pages),
                parsed_characters=sum(len(text) for _, text in pages),
                parser="existing_text_loader",
                empty_parsed_pages=sum(not text.strip() for _, text in pages),
            )
            metadata_path = path.with_name(path.name + ".metadata.json")
            if not metadata_path.is_file():
                item["status"] = "pending_metadata"
                continue
            if (
                not metadata_path.resolve().is_relative_to(directory)
                or metadata_path.stat().st_size > 16384
            ):
                raise ValueError("Invalid metadata file")
            metadata = ManualMetadata.model_validate_json(
                metadata_path.read_text(encoding="utf-8-sig")
            )
            parse_scope(metadata.knowledge_model, metadata.knowledge_version)
            item.update(
                metadata=metadata.model_dump(),
                metadata_sha256=sha256(metadata_path.read_bytes()).hexdigest(),
                status="operator_confirmed"
                if metadata.permission_confirmed and metadata.scope_confirmed
                else "pending_permission_or_scope",
            )
        except AppError as exc:
            item.update(status="blocked", error_code=exc.code)
        except (OSError, ValueError, ValidationError):
            item.update(status="blocked", error_code="CORPUS_METADATA_INVALID")
    return {
        "directory": str(directory),
        "corpus_kind": "technical_manuals",
        "files": files,
        "file_count": len(files),
        "operator_confirmed_files": sum(
            item["status"] == "operator_confirmed" for item in files
        ),
        "semantic_quality": None,
        "entity_and_relation_gold": "pending",
        "status": "awaiting_manuals" if not files else "intake_inventoried",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--directory", type=Path, default=Path("data/knowledge-graph/manuals")
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = inventory(args.directory)
    if args.output:
        output = args.output.resolve()
        if not output.is_relative_to(Path.cwd().resolve() / "private-evidence"):
            parser.error("Use private-evidence for the private corpus inventory")
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_suffix(output.suffix + ".tmp")
        temporary.write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        temporary.replace(output)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
